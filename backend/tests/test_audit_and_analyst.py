"""AK-04. Real FastAPI routes and isolated memory / PostgreSQL repositories."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.services.audit.models import AuditEvent, AuditFilters
from app.services.audit.repository import AuditRepository, AuditUnavailable
from app.services.audit.service import AuditService, export_csv
from app.services.auth import PostgresAuthRepository
from app.services.auth.security import ResourcePolicy, RestrictedGrantStore
from app.services.auth.security.agent_access import AgentAccess, query_gateway
from app.services.auth.security.gateway import ProjectionRejected, QuerySource
from app.services.onboarding.governance.identity import AuthorizationError
from app.services.onboarding.indexing import InMemorySemanticRepository
from tests.test_rbac_security_tiers import (
    _CHECKED_SQL,
    PASSWORD,
    _bearer,
    _contacts,
    _manager,
    _member_payload,
    _publish,
    _Reader,
    _relation,
    _update_membership,
)
from tests.test_rbac_security_tiers import auth_repo as auth_repo
from tests.test_rbac_security_tiers import member_api as member_api

AUDIT = "/api/v1/audit"
EXPORT = AUDIT + "/export.csv"
USERS = "/api/v1/users"


def test_audit_http_scope_filters_export_and_persistence(auth_repo, member_api):
    client, _ = member_api
    user, ctx, token = _manager(auth_repo)
    _, _, other = _manager(auth_repo, tenant="tenant-b")
    _, _, admin = _manager(auth_repo, role="admin")
    payload = _member_payload()
    headers = _bearer(token)
    created = client.post(USERS, headers=headers, json=payload)
    assert created.status_code == 201
    target = created.json()["user_id"]
    assert client.patch(
        f"{USERS}/{target}", headers=headers, json={"is_active": False},
    ).status_code == 200
    assert client.get(USERS, headers=_bearer(other)).status_code == 200
    assert client.get(AUDIT, headers=_bearer(other), params={"user_id": ctx.user_id}).json() == []
    assert target not in client.get(EXPORT, headers=_bearer(other)).text
    today = datetime.now(timezone.utc).date()
    params = {
        "user_id": user["user_id"], "event_type": "member.create", "decision": "allowed",
        "date_from": str(today - timedelta(days=1)), "date_to": str(today),
    }
    response = client.get(AUDIT, params=params, headers=_bearer(admin))
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    [row] = response.json()
    assert row["actor"] == ctx.user_id and row["tenant_id"] == "tenant-a"
    assert row["target_user_id"] == target and row["duration_ms"] >= 0
    exported = client.get(EXPORT, params=params, headers=headers)
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    assert exported.content.startswith(b"\xef\xbb\xbf")
    [csv_row] = csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig")))
    assert csv_row["event_id"] == row["event_id"]
    for value in (token, other, PASSWORD, payload["email"], "tenant-b", payload["display_name"]):
        assert value not in response.text + exported.text
    yesterday = str(today - timedelta(days=1))
    assert client.get(AUDIT, params={"date_to": yesterday}, headers=headers).json() == []
    repo = auth_repo
    if isinstance(repo, PostgresAuthRepository):
        repo = PostgresAuthRepository(database_url=repo._database_url, connect_fn=repo._connect_fn)
    events, _ = AuditService(repo).read(ctx.principal, AuditFilters())
    assert {"member.create", "member.update", "audit.export", "audit.read"} <= {
        event.event_type for event in events
    }
    assert all(event.tenant_id == ctx.tenant_id for event in events)


@pytest.mark.parametrize("role", ["viewer", "analyst", "platform_admin", "onboarding_operator"])
def test_audit_denials_are_scoped_to_authenticated_actor(auth_repo, member_api, role):
    client, _ = member_api
    _, _, owner = _manager(auth_repo)
    _, subject, token = _manager(auth_repo, role=role)
    for path in (AUDIT, EXPORT, USERS):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=_bearer(token)).status_code == 403
    denied = client.get(
        AUDIT, headers=_bearer(owner), params={"decision": "denied", "user_id": subject.user_id},
    )
    assert denied.status_code == 200
    assert {e["event_type"] for e in denied.json()} == {"audit.read", "audit.export", "member.list"}
    assert all(e["tenant_id"] == "tenant-a" for e in denied.json())


def test_audit_rejects_other_tenants_stale_sessions_and_invalid_filters(auth_repo, member_api):
    client, service = member_api
    user, owner, token = _manager(auth_repo)
    headers = _bearer(token)
    for path in (AUDIT, EXPORT):
        spoof = {**headers, "X-Bayan-Tenant-Id": "tenant-b"}
        assert client.get(path, headers=spoof).status_code == 403
        for invalid in (
            {"tenant_id": "tenant-b"}, {"event_type": "private-value"}, {"limit": 1001},
            {"date_from": "2025-02-01", "date_to": "2025-01-01"}, {"as_of": "2025-01-01"},
        ):
            response = client.get(path, headers=headers, params=invalid)
            assert response.status_code == 422 and "private-value" not in response.text
    _update_membership(auth_repo, user, roles=["viewer"])
    with pytest.raises(AuthorizationError):
        service.audit_service().read(owner.principal, AuditFilters())
    assert client.get(EXPORT, headers=headers).status_code == 403
    auth_repo.revoke_session(token)
    assert client.get(AUDIT, headers=headers).status_code == 401


def test_audit_page_is_stable_while_reads_add_events(auth_repo, member_api):
    client, _ = member_api
    _, _, token = _manager(auth_repo)
    headers = _bearer(token)
    for _ in range(2):
        assert client.get(USERS, headers=headers).status_code == 200
    first = client.get(AUDIT, headers=headers, params={"limit": 1})
    boundary = first.headers["X-Audit-As-Of"]
    second = client.get(AUDIT, headers=headers, params={"as_of": boundary, "limit": 1, "offset": 1})
    assert first.json()[0]["event_id"] != second.json()[0]["event_id"]
    assert client.get(AUDIT, headers=headers, params={"as_of": boundary}).json() == (
        first.json() + second.json()
    )


def test_audit_write_failure_prevents_member_change(auth_repo, member_api, monkeypatch):
    client, _ = member_api
    _, _, token = _manager(auth_repo)
    payload = _member_payload()

    def unavailable(*args, **kwargs):
        raise AuditUnavailable("internal database diagnostic")

    monkeypatch.setattr(AuditRepository, "record", unavailable)
    result = client.post(USERS, headers=_bearer(token), json=payload)
    assert result.status_code == 503
    assert "diagnostic" not in result.text
    assert auth_repo.find_user_by_email(payload["email"]) is None
    assert client.get(EXPORT, headers=_bearer(token)).status_code == 503


def test_restricted_approvals_audit_target_and_denials(auth_repo):
    _, owner, _ = _manager(auth_repo)
    user, other, _ = _manager(auth_repo, role="admin")
    store = RestrictedGrantStore(auth_repo)
    view = _relation("v_totals", level="restricted").entry
    store.grant(owner.principal, user_id=user["user_id"], entry=view)
    store.revoke(
        owner.principal, user_id=user["user_id"], policy=ResourcePolicy.from_entry(view),
    )
    with pytest.raises(AuthorizationError):
        store.grant(other.principal, user_id=user["user_id"], entry=view)
    rows, _ = AuditService(auth_repo).read(owner.principal, AuditFilters())
    assert {(e.event_type, e.decision, e.target_user_id) for e in rows} == {
        ("grant.approve", "allowed", other.user_id),
        ("grant.revoke", "allowed", other.user_id),
        ("grant.approve", "denied", None),
    }


def test_query_and_graph_share_request_ids_without_sensitive_data(auth_repo):
    _, owner, token = _manager(auth_repo)
    index = InMemorySemanticRepository(dimensions=3)
    _publish(index, _contacts())
    access = AgentAccess(
        owner.principal, RestrictedGrantStore(auth_repo),
        lambda ctx: QuerySource(ctx.tenant_id, "source-a", index, _Reader),
    )

    def invoke(state):
        gateway = query_gateway(owner.tenant_id)
        with pytest.raises(ProjectionRejected):
            gateway.execute("SELECT private_field FROM unauthorized", 20)
        result = gateway.execute(_CHECKED_SQL + " /* private-note */", 20)
        return {
            "query_results": result.rows, "answer": PASSWORD, "agent_trace": [
                {"agent": "sql_agent", "status": "done", "sql": _CHECKED_SQL,
                 "duration_ms": 9, "note": token},
                {"agent": "private-agent", "status": PASSWORD},
            ],
        }

    def stream(state, config):
        yield {"sql_agent": invoke(state)}

    graph = SimpleNamespace(invoke=invoke, stream=stream)
    access.invoke(graph, {})
    list(access.stream(graph, {}, {}))
    rows, _ = AuditService(auth_repo).read(owner.principal, AuditFilters())
    assert len(rows) == 6
    assert len({e.request_id for e in rows}) == 2
    for flow in ("chat.invoke", "chat.stream"):
        [summary] = [e for e in rows if e.event_type == flow]
        assert summary.rows_count == 1 and summary.request_id
        assert [s.model_dump() for s in summary.agent_trace] == [
            {"agent": "sql_agent", "status": "done", "duration_ms": 9},
        ]
        linked = [
            e for e in rows if e.event_type == "sql.query" and e.request_id == summary.request_id
        ]
        assert {e.decision for e in linked} == {"allowed", "rejected"}
        [accepted] = [e for e in linked if e.decision == "allowed"]
        assert accepted.rows_count == 1 and "SELECT" in accepted.sql_query
        assert all(e.sql_query is None for e in linked if e.decision == "rejected")
    for secret in (
        "sample@", "777123456", "fixture-city", "v_contacts", "unauthorized", "private",
        token, PASSWORD, "s***@***",
    ):
        assert secret not in repr(rows) and secret not in export_csv(rows).decode()


def test_aborted_and_failed_streams_record_one_safe_event_each(auth_repo):
    _, owner, _ = _manager(auth_repo)
    access = AgentAccess(owner.principal, RestrictedGrantStore(auth_repo))

    def stream(state, config):
        yield {"rag_agent": {"agent_trace": [{"agent": "rag_agent", "status": "done"}]}}
        raise RuntimeError("private failure")

    graph = SimpleNamespace(stream=stream)
    iterator = access.stream(graph, {}, {})
    next(iterator)
    iterator.close()
    with pytest.raises(RuntimeError):
        list(access.stream(graph, {}, {}))
    rows, _ = AuditService(auth_repo).read(owner.principal, AuditFilters())
    assert sorted(e.decision for e in rows) == ["cancelled", "failed"]
    assert "private failure" not in repr(rows)


def test_csv_neutralizes_formulas_and_quotes_multiline_cells():
    event = AuditEvent(
        tenant_id="=formula", actor="@actor", target_user_id=' +value,\n"quoted"',
        event_type="member.create", decision="allowed",
    )
    [row] = csv.DictReader(io.StringIO(export_csv([event]).decode("utf-8-sig")))
    assert row["tenant_id"] == "'=formula" and row["actor"] == "'@actor"
    assert row["target_user_id"] == "' " + '+value,\n"quoted"'
