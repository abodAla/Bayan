"""AK-02/03 security regressions against both auth and semantic repositories."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.services.auth import AuthService, InMemoryAuthRepository, PostgresAuthRepository
from app.services.auth.passwords import hash_password

PASSWORD = "FixturePass2026"


@pytest.fixture(params=["memory", "postgres"])
def auth_repo(request):
    """Keep PostgreSQL auth tables in a unique, disposable test schema."""
    if request.param == "memory":
        yield InMemoryAuthRepository()
        return

    import psycopg
    from psycopg import sql

    dsn = request.getfixturevalue("pg_dsn")
    schema = "auth_test_" + uuid4().hex
    with psycopg.connect(dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

    def connect(url):
        return psycopg.connect(url, options=f"-c search_path={schema}")

    try:
        repo = PostgresAuthRepository(database_url=dsn, connect_fn=connect)
        repo.ensure_schema()
        yield repo
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def _account(repo, tenant="tenant-a"):
    return repo.create_user(
        email=f"{uuid4().hex}@example.test",
        password_hash=hash_password(PASSWORD, iterations=1000),
        display_name="Test member",
        tenant_id=tenant,
    )


def _expire(repo, token):
    past = datetime.now(timezone.utc) - timedelta(seconds=1)
    if isinstance(repo, InMemoryAuthRepository):
        repo._sessions[token]["expires_at"] = past
    else:
        from app.services.auth.repository import _token_hash

        with repo._connect() as conn:
            conn.execute(
                "UPDATE bay_sessions SET expires_at = %s WHERE token_hash = %s",
                (past, _token_hash(token)),
            )


def test_session_revocation_and_expiration(auth_repo):
    user = _account(auth_repo)
    service = AuthService(repository=auth_repo)
    first = service.login(email=user["email"], password=PASSWORD)["token"]
    second = service.login(email=user["email"], password=PASSWORD)["token"]
    assert service.validate_token(first) is not None
    assert service.logout(first)
    assert service.validate_token(first) is None
    assert not service.logout(first)
    assert service.validate_token(second) is not None
    _expire(auth_repo, second)
    assert service.validate_token(second) is None


@pytest.mark.parametrize("token", ["", "bad token", "not-ascii-\u0639", "x" * 129])
def test_malformed_session_token_rejected(auth_repo, token):
    service = AuthService(repository=auth_repo)
    assert service.validate_token(token) is None
    assert not service.logout(token)


def test_disabled_account_cannot_use_existing_session(auth_repo):
    user = _account(auth_repo)
    service = AuthService(repository=auth_repo)
    token = service.login(email=user["email"], password=PASSWORD)["token"]
    if isinstance(auth_repo, InMemoryAuthRepository):
        auth_repo._users[user["user_id"]]["is_active"] = False
    else:
        with auth_repo._connect() as conn:
            conn.execute(
                "UPDATE bay_users SET is_active = FALSE WHERE user_id = %s",
                (user["user_id"],),
            )
    assert service.validate_token(token) is None


def _update_membership(repo, user, *, active=True, roles=None, views=None):
    roles = ["viewer"] if roles is None else roles
    views = ["v_student_profile"] if views is None else views
    if isinstance(repo, InMemoryAuthRepository):
        repo._memberships[user["user_id"]].update(
            is_active=active, roles=roles, allowed_views=views
        )
    else:
        from psycopg.types.json import Jsonb

        with repo._connect() as conn:
            conn.execute(
                """
                UPDATE bay_memberships SET is_active = %s, roles = %s, allowed_views = %s
                WHERE membership_id = %s AND tenant_id = %s
                """,
                (active, Jsonb(roles), Jsonb(views), user["membership_id"], user["tenant_id"]),
            )


def _add_membership(repo, user, tenant, role="owner"):
    member = "mem_" + uuid4().hex
    if isinstance(repo, InMemoryAuthRepository):
        repo._memberships[member] = {
            "membership_id": member,
            "user_id": user["user_id"],
            "tenant_id": tenant,
            "is_active": True,
            "roles": [role],
            "allowed_views": [],
        }
    else:
        from psycopg.types.json import Jsonb

        with repo._connect() as conn:
            conn.execute(
                """
                INSERT INTO bay_memberships (membership_id, user_id, tenant_id, roles)
                VALUES (%s, %s, %s, %s)
                """,
                (member, user["user_id"], tenant, Jsonb([role])),
            )
    return member


def test_session_pins_membership_and_preserves_allowed_views(auth_repo):
    from app.services.auth import AuthenticationError

    user = _account(auth_repo)
    _update_membership(auth_repo, user)
    service = AuthService(repository=auth_repo)
    login = service.login(email=user["email"], password=PASSWORD)
    token = login["token"]
    assert login["principal"].allowed_views == ("v_student_profile",)
    _add_membership(auth_repo, user, "tenant-b")
    principal = service.validate_token(token)
    assert principal.tenant_id == "tenant-a"
    assert principal.membership_id == user["membership_id"]
    assert principal.roles == frozenset({"viewer"})
    assert principal.allowed_views == ("v_student_profile",)
    assert "members.manage" not in principal.permissions
    # No tenant selector on the existing login API: ambiguity fails closed.
    with pytest.raises(AuthenticationError):
        service.login(email=user["email"], password=PASSWORD)
    _update_membership(auth_repo, user, active=False)
    assert service.validate_token(token) is None


def test_session_creation_rejects_wrong_tenant_or_membership(auth_repo):
    from app.services.auth.repository import SessionBindingError

    user = _account(auth_repo)
    with pytest.raises(SessionBindingError):
        auth_repo.create_session(user_id=user["user_id"], tenant_id="other", ttl_minutes=5)
    with pytest.raises(SessionBindingError):
        auth_repo.create_session(
            user_id=user["user_id"], tenant_id=user["tenant_id"], ttl_minutes=5,
            membership_id="wrong-membership",
        )


def test_duplicate_membership_in_same_tenant_rejected(auth_repo):
    user = _account(auth_repo)
    service = AuthService(repository=auth_repo)
    token = service.login(email=user["email"], password=PASSWORD)["token"]
    if isinstance(auth_repo, InMemoryAuthRepository):
        # Corrupt in-memory state to exercise defense against legacy duplicates.
        _add_membership(auth_repo, user, user["tenant_id"])
        assert service.validate_token(token) is None
    else:
        from psycopg.errors import UniqueViolation

        with pytest.raises(UniqueViolation):
            _add_membership(auth_repo, user, user["tenant_id"])
        assert service.validate_token(token) is not None


def test_old_unbound_session_requires_login(auth_repo):
    user = _account(auth_repo)
    service = AuthService(repository=auth_repo)
    token = service.login(email=user["email"], password=PASSWORD)["token"]
    if isinstance(auth_repo, InMemoryAuthRepository):
        auth_repo._sessions[token].pop("membership_id")
    else:
        from app.services.auth.repository import _token_hash

        with auth_repo._connect() as conn:
            conn.execute(
                "UPDATE bay_sessions SET membership_id = NULL WHERE token_hash = %s",
                (_token_hash(token),),
            )
    assert service.validate_token(token) is None


def test_malformed_membership_does_not_grant_roles(auth_repo):
    user = _account(auth_repo)
    service = AuthService(repository=auth_repo)
    token = service.login(email=user["email"], password=PASSWORD)["token"]
    if isinstance(auth_repo, InMemoryAuthRepository):
        _update_membership(auth_repo, user, roles={"owner": True})
        assert service.validate_token(token) is None
    else:
        from psycopg.errors import CheckViolation

        with pytest.raises(CheckViolation):
            _update_membership(auth_repo, user, roles={"owner": True})
        assert service.validate_token(token) is not None


def test_tenant_context_is_immutable_and_bound_to_verified_identity(auth_repo):
    from dataclasses import FrozenInstanceError

    from app.services.auth.tenant_scope import TenantContext
    from app.services.onboarding.governance.identity import AuthorizationError

    user = _account(auth_repo)
    _update_membership(auth_repo, user)
    service = AuthService(repository=auth_repo)
    principal = service.login(email=user["email"], password=PASSWORD)["principal"]
    context = TenantContext.from_principal(principal)
    assert context.tenant_id == user["tenant_id"]
    assert context.user_id == user["user_id"]
    assert context.membership_id == user["membership_id"]
    assert context.session_id == principal.session_id
    assert context.roles == frozenset({"viewer"})
    assert context.allowed_views == ("v_student_profile",)
    assert context.permissions == principal.permissions
    context.require_tenant("tenant-a")
    for other in ("tenant-b", "", " tenant-a", "university-demo"):
        with pytest.raises(AuthorizationError) as denied:
            context.require_tenant(other)
        assert denied.value.code == "tenant_access_denied"
    with pytest.raises(FrozenInstanceError):
        context.principal = principal


def test_tenant_context_rejects_incomplete_or_untrusted_identity():
    from dataclasses import replace

    from app.services.auth.service import build_principal
    from app.services.auth.tenant_scope import TenantContext
    from app.services.onboarding.governance.identity import AuthorizationError

    principal = build_principal({
        "user_id": "user-a", "tenant_id": "tenant-a", "membership_id": "member-a",
        "session_id": "session-a", "roles": ["viewer"],
    })
    for invalid in (
        None,
        {"tenant_id": "tenant-a"},
        replace(principal, tenant_id=""),
        replace(principal, user_id=" "),
        replace(principal, membership_id=""),
        replace(principal, session_id=""),
        replace(principal, roles=frozenset()),
        replace(principal, permissions={"chat.use"}),
        replace(principal, allowed_views=(" ",)),
    ):
        with pytest.raises(AuthorizationError) as denied:
            TenantContext.from_principal(invalid)
        assert denied.value.code == "identity_required"


@pytest.mark.parametrize(
    ("role", "permission", "permitted"),
    [
        ("owner", "members.manage", True),
        ("admin", "members.manage", True),
        ("analyst", "members.manage", False),
        ("viewer", "members.manage", False),
        ("analyst", "conversations.export", True),
        ("viewer", "conversations.export", False),
        ("viewer", "chat.use", True),
        ("owner", "org.delete", True),
        ("admin", "org.delete", False),
        ("platform_admin", "members.manage", False),
        ("platform_admin", "onboarding.admin", True),
        ("onboarding_operator", "onboarding.catalog.read", True),
        ("onboarding_operator", "onboarding.admin", False),
        ("owner", "not.a.permission", False),
        ("owner", "", False),
    ],
)
def test_authorization_requires_explicit_role_permission(role, permission, permitted):
    from app.services.auth.authorization import AuthorizationEngine
    from app.services.auth.service import build_principal
    from app.services.onboarding.governance.identity import AuthorizationError

    principal = build_principal({
        "user_id": "user-a", "tenant_id": "tenant-a", "membership_id": "member-a",
        "session_id": "session-a", "roles": [role],
    })
    engine = AuthorizationEngine()
    if permitted:
        assert engine.require(principal, "tenant-a", permission).tenant_id == "tenant-a"
    else:
        with pytest.raises(AuthorizationError) as denied:
            engine.require(principal, "tenant-a", permission)
        assert denied.value.code == "permission_denied"

    # Even the owner or a technical administrator cannot cross the tenant boundary.
    with pytest.raises(AuthorizationError) as denied:
        engine.require(principal, "tenant-b", permission)
    assert denied.value.code == "tenant_access_denied"


def test_authorization_rejects_missing_identity_and_forged_permissions():
    from dataclasses import replace

    from app.services.auth.authorization import AuthorizationEngine
    from app.services.auth.service import build_principal
    from app.services.onboarding.governance.identity import AuthorizationError

    principal = build_principal({
        "user_id": "user-a", "tenant_id": "tenant-a", "membership_id": "member-a",
        "session_id": "session-a", "roles": ["viewer"],
    })
    engine = AuthorizationEngine()
    with pytest.raises(AuthorizationError) as denied:
        engine.require(None, "tenant-a", "chat.use")
    assert denied.value.code == "identity_required"
    forged = replace(principal, permissions=frozenset({"members.manage"}))
    with pytest.raises(AuthorizationError) as denied:
        engine.require_member_access(forged, "tenant-a")
    assert denied.value.code == "permission_denied"
    unknown_role = replace(principal, roles=frozenset({"viewer", "unknown"}))
    with pytest.raises(AuthorizationError):
        engine.require(unknown_role, "tenant-a", "chat.use")
    without_permission = replace(principal, permissions=frozenset())
    with pytest.raises(AuthorizationError):
        engine.require(without_permission, "tenant-a", "chat.use")


def test_authorization_uses_current_membership_not_previous_role(auth_repo):
    from app.services.auth.authorization import AuthorizationEngine
    from app.services.onboarding.governance.identity import AuthorizationError

    user = _account(auth_repo)
    _update_membership(auth_repo, user, roles=["admin"])
    service = AuthService(repository=auth_repo)
    token = service.login(email=user["email"], password=PASSWORD)["token"]
    engine = AuthorizationEngine()
    assert engine.require_member_access(
        service.validate_token(token), "tenant-a"
    ).tenant_id == "tenant-a"
    _update_membership(auth_repo, user, roles=["viewer"])
    with pytest.raises(AuthorizationError) as denied:
        engine.require_member_access(service.validate_token(token), "tenant-a")
    assert denied.value.code == "permission_denied"


@pytest.mark.parametrize("tenant", [" tenant-a", "tenant-a ", "", " "])
def test_session_issuance_rejects_noncanonical_tenant(auth_repo, tenant):
    from app.services.auth.repository import SessionBindingError

    # New malformed memberships are refused, and invalid session scopes remain denied.
    with pytest.raises(SessionBindingError):
        _account(auth_repo, tenant=tenant)
    user = _account(auth_repo)
    with pytest.raises(SessionBindingError):
        auth_repo.create_session(
            user_id=user["user_id"], tenant_id=tenant, ttl_minutes=5,
            membership_id=user["membership_id"],
        )


def test_persisted_session_with_wrong_tenant_is_rejected(auth_repo):
    user = _account(auth_repo)
    service = AuthService(repository=auth_repo)
    token = service.login(email=user["email"], password=PASSWORD)["token"]
    if isinstance(auth_repo, InMemoryAuthRepository):
        auth_repo._sessions[token]["tenant_id"] = " tenant-a"
        assert service.validate_token(token) is None
    else:
        from psycopg.errors import IntegrityError

        from app.services.auth.repository import _token_hash

        with pytest.raises(IntegrityError), auth_repo._connect() as conn:
            conn.execute(
                "UPDATE bay_sessions SET tenant_id = %s WHERE token_hash = %s",
                (" tenant-a", _token_hash(token)),
            )
        assert service.validate_token(token) is not None


# AK-02.05–07: scoped persistence, schema integrity and cross-tenant regressions.

def _manager(repo, tenant="tenant-a", role="owner"):
    from app.services.auth.tenant_scope import TenantContext

    user = _account(repo, tenant)
    _update_membership(repo, user, roles=[role], views=[])
    service = AuthService(repository=repo)
    login = service.login(email=user["email"], password=PASSWORD)
    return user, TenantContext.from_principal(login["principal"]), login["token"]


def _new_member(members, context, *, email=None, role="viewer", views=("v_student_profile",)):
    return members.create_member(
        context, email=email or f"{uuid4().hex}@example.test", display_name="Member",
        password_hash=hash_password(PASSWORD), role=role, allowed_views=views,
    )


def test_member_repository_isolates_reads_and_writes(auth_repo):
    from dataclasses import asdict

    from app.services.auth.member_repository import TenantMemberRepository

    a, ctx_a, _ = _manager(auth_repo)
    b, ctx_b, _ = _manager(auth_repo, "tenant-b")
    members = TenantMemberRepository(auth_repo)
    member_a = _new_member(members, ctx_a)
    member_b = _new_member(members, ctx_b)
    assert {m.user_id for m in members.list_members(ctx_a)} == {a["user_id"], member_a.user_id}
    assert {m.user_id for m in members.list_members(ctx_b)} == {b["user_id"], member_b.user_id}
    page = members.list_members(ctx_a, limit=1)
    assert len(page) == 1
    assert len(members.list_members(ctx_a, limit=1, offset=1)) == 1
    assert not members.list_members(ctx_a, limit=1, offset=2)
    assert members.get_member(ctx_a, member_a.user_id) == member_a
    assert members.get_member(ctx_a, member_b.user_id) is None
    assert members.get_member(ctx_a, "nonexistent-user") is None
    assert members.update_member(ctx_a, member_b.user_id, is_active=False) is None
    assert members.update_member(ctx_a, "nonexistent-user", is_active=False) is None
    assert members.get_member(ctx_b, member_b.user_id) == member_b
    changed = members.update_member(
        ctx_a, member_a.user_id, role="analyst", allowed_views=("v_fees_summary",),
    )
    assert changed.roles == ("analyst",)
    assert changed.tenant_id == "tenant-a"
    assert changed.allowed_views == ("v_fees_summary",)
    assert not {"password", "password_hash", "token", "token_hash"}.intersection(asdict(changed))
    assert members.get_member(ctx_a, member_a.user_id) == changed
    assert members.get_member(ctx_b, member_b.user_id) == member_b


def test_member_repository_rejects_cross_tenant_email_attachment(auth_repo):
    from app.services.auth.member_repository import MemberConflictError, TenantMemberRepository

    _, ctx_a, _ = _manager(auth_repo)
    _, ctx_b, _ = _manager(auth_repo, "tenant-b")
    members = TenantMemberRepository(auth_repo)
    member_a = _new_member(members, ctx_a, email="shared@example.test")
    before = auth_repo.count_users()
    with pytest.raises(MemberConflictError):
        _new_member(members, ctx_b, email="SHARED@example.test")
    assert auth_repo.count_users() == before
    assert members.get_member(ctx_b, member_a.user_id) is None
    assert members.get_member(ctx_a, member_a.user_id) == member_a


def test_member_repository_revalidates_revoked_stale_and_forged_contexts(auth_repo):
    from dataclasses import replace

    from app.services.auth.member_repository import TenantMemberRepository
    from app.services.auth.tenant_scope import TenantContext
    from app.services.onboarding.governance.identity import AuthorizationError

    user, ctx, token = _manager(auth_repo)
    _, other, _ = _manager(auth_repo, "tenant-b")
    members = TenantMemberRepository(auth_repo)
    assert len(members.list_members(ctx)) == 1
    for principal in (
        replace(ctx.principal, tenant_id=other.tenant_id),
        replace(ctx.principal, user_id=other.user_id),
        replace(ctx.principal, membership_id=other.membership_id),
        replace(ctx.principal, session_id=other.session_id),
    ):
        with pytest.raises(AuthorizationError):
            members.list_members(TenantContext.from_principal(principal))
    with pytest.raises(AuthorizationError):
        members.list_members(None)
    _update_membership(auth_repo, user, roles=["viewer"])
    with pytest.raises(AuthorizationError):
        members.list_members(ctx)
    _update_membership(auth_repo, user, roles=["owner"], views=[])
    assert AuthService(repository=auth_repo).logout(token)
    with pytest.raises(AuthorizationError):
        members.list_members(ctx)


def test_member_repository_preserves_other_membership_and_session(auth_repo):
    from app.services.auth.member_repository import TenantMemberRepository

    _, ctx_a, _ = _manager(auth_repo)
    _, ctx_b, _ = _manager(auth_repo, "tenant-b")
    members = TenantMemberRepository(auth_repo)
    member = _new_member(members, ctx_a)
    service = AuthService(repository=auth_repo)
    token_a = service.login(email=member.email, password=PASSWORD)["token"]
    user = {"user_id": member.user_id, "membership_id": member.membership_id}
    membership_b = _add_membership(auth_repo, user, "tenant-b", role="viewer")
    token_b = auth_repo.create_session(
        user_id=member.user_id, tenant_id="tenant-b", membership_id=membership_b,
        ttl_minutes=30,
    )["token"]
    other = members.get_member(ctx_b, member.user_id)
    assert other.membership_id == membership_b
    assert service.validate_token(token_b) is not None
    assert members.update_member(ctx_a, member.user_id, role="viewer") == member
    assert service.validate_token(token_a) is not None  # no-op is not a revocation
    disabled = members.update_member(ctx_a, member.user_id, is_active=False)
    assert not disabled.is_active
    assert disabled.account_active
    assert service.validate_token(token_a) is None
    assert service.validate_token(token_b).membership_id == membership_b
    assert members.get_member(ctx_b, member.user_id) == other
    reenabled = members.update_member(ctx_a, member.user_id, is_active=True)
    assert reenabled.is_active
    assert service.validate_token(token_a) is None  # old token never resurrected
    assert service.validate_token(token_b) is not None


def test_member_repository_conservative_mutation_guards(auth_repo):
    from app.services.auth.member_repository import TenantMemberRepository
    from app.services.onboarding.governance.identity import AuthorizationError

    owner, owner_ctx, _ = _manager(auth_repo)
    admin, admin_ctx, _ = _manager(auth_repo, role="admin")
    _, viewer_ctx, _ = _manager(auth_repo, role="viewer")
    members = TenantMemberRepository(auth_repo)
    with pytest.raises(AuthorizationError):
        members.list_members(viewer_ctx)
    with pytest.raises(AuthorizationError):
        members.update_member(owner_ctx, owner["user_id"], is_active=False)
    with pytest.raises(AuthorizationError):
        members.update_member(admin_ctx, owner["user_id"], role="viewer")
    with pytest.raises(AuthorizationError):
        _new_member(members, admin_ctx, role="owner")
    with pytest.raises(AuthorizationError):
        _new_member(members, owner_ctx, role="platform_admin")
    no_grants = _new_member(members, owner_ctx, views=())
    assert no_grants.allowed_views == ()
    assert members.get_member(owner_ctx, admin["user_id"]).is_active


def test_concurrent_member_writes_do_not_remove_all_administrators(auth_repo):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.services.auth.member_repository import TenantMemberRepository
    from app.services.onboarding.governance.identity import AuthorizationError

    a, ctx_a, token_a = _manager(auth_repo, role="admin")
    b, ctx_b, token_b = _manager(auth_repo, role="admin")
    members = TenantMemberRepository(auth_repo)
    barrier = Barrier(2)

    def demote(ctx, target):
        barrier.wait(timeout=5)
        try:
            changed = members.update_member(
                ctx, target, role="viewer", allowed_views=("v_student_profile",),
            )
            return changed is not None
        except AuthorizationError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(demote, ctx_a, b["user_id"])
        second = pool.submit(demote, ctx_b, a["user_id"])
        assert sorted([first.result(timeout=15), second.result(timeout=15)]) == [False, True]
    service = AuthService(repository=auth_repo)
    valid = [service.validate_token(token) for token in (token_a, token_b)]
    remaining = [p for p in valid if p is not None]
    assert len(remaining) == 1
    assert remaining[0].roles == frozenset({"admin"})


def test_postgres_composite_foreign_key_rejects_cross_tenant_session(pg_dsn):
    # Isolate this direct constraint test from shared platform tables.
    import psycopg
    from psycopg import sql
    from psycopg.errors import ForeignKeyViolation

    schema = "auth_fk_" + uuid4().hex
    with psycopg.connect(pg_dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    repo = PostgresAuthRepository(
        database_url=pg_dsn,
        connect_fn=lambda url: psycopg.connect(url, options=f"-c search_path={schema}"),
    )
    try:
        first = _account(repo)
        other = _account(repo, "tenant-b")
        session = repo.create_session(
            user_id=first["user_id"], tenant_id="tenant-a", ttl_minutes=5,
        )
        with pytest.raises(ForeignKeyViolation), repo._connect() as conn:
            conn.execute(
                "UPDATE bay_sessions SET tenant_id = %s, membership_id = %s WHERE session_id = %s",
                ("tenant-b", other["membership_id"], session["session_id"]),
            )
        assert repo.find_valid_session(session["token"])["tenant_id"] == "tenant-a"
        with pytest.raises(ForeignKeyViolation), repo._connect() as conn:
            conn.execute(
                """
                INSERT INTO bay_memberships (membership_id, user_id, tenant_id)
                VALUES ('orphan-member', 'missing-user', 'tenant-a')
                """
            )
    finally:
        with psycopg.connect(pg_dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def legacy_auth_repo(pg_dsn):
    import psycopg
    from psycopg import sql

    from app.services.auth.repository import _CREATE_SQL

    schema = "auth_legacy_" + uuid4().hex
    with psycopg.connect(pg_dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    repo = PostgresAuthRepository(
        database_url=pg_dsn,
        connect_fn=lambda url: psycopg.connect(url, options=f"-c search_path={schema}"),
    )
    try:
        # Recreate the phase-one schema before the integrity migration.
        with repo._connect() as conn:
            conn.execute(_CREATE_SQL)
        yield repo
    finally:
        with psycopg.connect(pg_dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def _legacy_account(repo):
    from app.services.auth.repository import _token_hash

    with repo._connect() as conn:
        conn.execute(
            """
            INSERT INTO bay_users (user_id, email, display_name, password_hash)
            VALUES ('legacy-user', 'legacy@example.test', 'Legacy', %s)
            """,
            (hash_password(PASSWORD, iterations=1000),),
        )
        conn.execute(
            """
            INSERT INTO bay_memberships (membership_id, user_id, tenant_id, roles)
            VALUES ('legacy-member', 'legacy-user', 'tenant-a', '["owner"]'::jsonb)
            """
        )
        conn.execute(
            """
            INSERT INTO bay_sessions (session_id, user_id, tenant_id, token_hash, expires_at)
            VALUES ('legacy-session', 'legacy-user', 'tenant-a', %s, NOW() + INTERVAL '1 hour')
            """,
            (_token_hash("legacy-token"),),
        )


def test_integrity_migration_preserves_legacy_rows_and_rejects_unbound_sessions(legacy_auth_repo):
    repo = legacy_auth_repo
    _legacy_account(repo)
    repo.ensure_schema()
    assert repo.count_users() == 1
    with repo._connect() as conn:
        assert conn.execute("SELECT count(*) FROM bay_memberships").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM bay_sessions").fetchone()[0] == 1
    assert repo.find_valid_session("legacy-token") is None
    service = AuthService(repository=repo)
    token = service.login(email="legacy@example.test", password=PASSWORD)["token"]
    assert service.validate_token(token).membership_id == "legacy-member"
    # A separate process/repository can initialize the same schema again.
    another = PostgresAuthRepository(database_url=repo._database_url, connect_fn=repo._connect_fn)
    another.ensure_schema()
    assert another.count_users() == 1


def test_integrity_migration_refuses_legacy_duplicates_without_deleting(legacy_auth_repo):
    from app.services.auth.repository import AuthSchemaConflictError

    repo = legacy_auth_repo
    _legacy_account(repo)
    with repo._connect() as conn:
        conn.execute(
            """
            INSERT INTO bay_memberships (membership_id, user_id, tenant_id, roles)
            VALUES ('duplicate-member', 'legacy-user', 'tenant-a', '["viewer"]'::jsonb)
            """
        )
    with pytest.raises(AuthSchemaConflictError):
        repo.ensure_schema()
    with repo._connect() as conn:
        assert conn.execute("SELECT count(*) FROM bay_memberships").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM bay_users").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM bay_sessions").fetchone()[0] == 1


# AK-02.08–12: role policy, real HTTP endpoints and membership lifecycle.

@pytest.mark.parametrize(
    ("actor_role", "assignable"),
    [
        ("owner", {"owner", "admin", "analyst", "viewer"}),
        ("admin", {"admin", "analyst", "viewer"}),
        ("analyst", set()),
        ("viewer", set()),
        ("platform_admin", set()),
        ("onboarding_operator", set()),
    ],
)
def test_org_role_assignment_matrix(actor_role, assignable):
    from app.services.auth.roles import assignable_org_roles

    assert assignable_org_roles(frozenset({actor_role})) == assignable
    assert not assignable_org_roles(frozenset({"owner", "platform_admin"}))


@pytest.fixture
def member_api(auth_repo, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.auth import members

    catalogs = {
        "tenant-a": {"v_student_profile", "v_fees_summary"},
        "tenant-b": {"v_other"},
    }

    def validate(tenant, views):
        if not set(views).issubset(catalogs.get(tenant, set())):
            raise ValueError("Out-of-scope view")

    monkeypatch.setattr(members, "validate_catalog_grants", validate)
    app = create_app()
    app.state.auth_service = AuthService(repository=auth_repo)
    with TestClient(app) as client:
        yield client, app.state.auth_service


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _member_payload(**overrides):
    return {
        "email": f"{uuid4().hex}@example.test",
        "display_name": "Institution member",
        "password": PASSWORD,
        "role": "viewer",
        "allowed_views": ["v_student_profile"],
        **overrides,
    }


def test_member_api_lifecycle_and_tenant_isolation(auth_repo, member_api):
    client, service = member_api
    _, _, token_a = _manager(auth_repo)
    _, _, token_b = _manager(auth_repo, "tenant-b")
    a, b = _bearer(token_a), _bearer(token_b)
    base = "/api/v1/users"
    assert client.get(base).status_code == 401
    payload = _member_payload()
    response = client.post(base, headers=a, json=payload)
    assert response.status_code == 201, response.text
    member = response.json()
    assert member["tenant_id"] == "tenant-a"
    assert member["role"] == "viewer" and member["is_active"] is True
    assert member["allowed_views"] == ["v_student_profile"]
    assert not {"password", "password_hash", "token", "token_hash"}.intersection(member)
    assert PASSWORD not in response.text
    target = base + "/" + member["user_id"]

    assert client.get(base, headers=a).status_code == 200
    assert len(client.get(base, headers=a, params={"limit": 1}).json()) == 1
    assert member["user_id"] in {m["user_id"] for m in client.get(base, headers=a).json()}
    assert member["user_id"] not in {m["user_id"] for m in client.get(base, headers=b).json()}
    foreign = client.patch(target, headers=b, json={"is_active": False})
    absent = client.patch(base + "/not-found", headers=b, json={"is_active": False})
    assert foreign.status_code == absent.status_code == 404
    assert foreign.json() == absent.json()

    # Exercise the public login endpoint and the real password hash.
    login = client.post("/api/v1/auth/login", json={
        "email": payload["email"], "password": PASSWORD,
    })
    assert login.status_code == 200, login.text
    old_token = login.json()["token"]
    viewer = _bearer(old_token)
    assert client.get(base, headers=viewer).status_code == 403
    assert client.post(base, headers=viewer, json=_member_payload()).status_code == 403
    assert client.patch(target, headers=viewer, json={"role": "owner"}).status_code == 403
    assert client.patch(target, headers=a, json={"role": "viewer"}).status_code == 200
    assert service.validate_token(old_token) is not None

    changed = client.patch(target, headers=a, json={
        "role": "analyst", "allowed_views": ["v_fees_summary"],
    })
    assert changed.status_code == 200, changed.text
    assert changed.json()["role"] == "analyst"
    assert client.get("/api/v1/auth/me", headers=viewer).status_code == 401
    fresh = service.login(email=payload["email"], password=PASSWORD)["token"]
    principal = service.validate_token(fresh)
    assert principal.roles == frozenset({"analyst"})
    assert principal.allowed_views == ("v_fees_summary",)

    disabled = client.patch(target, headers=a, json={"is_active": False})
    assert disabled.status_code == 200 and disabled.json()["is_active"] is False
    assert disabled.json()["account_active"] is True
    assert service.validate_token(fresh) is None
    assert client.post("/api/v1/auth/login", json={
        "email": payload["email"], "password": PASSWORD,
    }).status_code == 401
    enabled = client.patch(target, headers=a, json={"is_active": True})
    assert enabled.status_code == 200 and enabled.json()["is_active"] is True
    assert service.validate_token(old_token) is None
    assert service.validate_token(fresh) is None
    assert service.login(email=payload["email"], password=PASSWORD)["principal"].roles == {
        "analyst",
    }
    assert client.get(base, headers=b).status_code == 200


def test_member_api_rejects_escalation_scope_and_unsafe_inputs(auth_repo, member_api):
    client, _ = member_api
    owner, _, owner_token = _manager(auth_repo)
    admin, _, admin_token = _manager(auth_repo, role="admin")
    a, b = _bearer(owner_token), _bearer(admin_token)
    base = "/api/v1/users"
    before = auth_repo.count_users()
    assert client.get(base, headers={**a, "X-Bayan-Tenant-ID": "tenant-b"}).status_code == 403
    assert client.post(base, headers=b, json=_member_payload(role="owner")).status_code == 403
    assert client.patch(
        base + "/" + owner["user_id"], headers=b, json={"role": "viewer"},
    ).status_code == 403
    assert client.patch(
        base + "/" + owner["user_id"], headers=a, json={"is_active": False},
    ).status_code == 403
    assert client.patch(
        base + "/" + admin["user_id"], headers=b, json={"role": "owner"},
    ).status_code == 403
    for extra in (
        {"role": "platform_admin"}, {"tenant_id": "tenant-b"}, {"roles": ["owner"]},
        {"permissions": ["members.manage"]}, {"password_hash": "not-a-hash"},
        {"allowed_views": ["v_other"]},
        {"allowed_views": ["unknown_view"]}, {"password": "private"},
        {"password": {"value": "private"}},
    ):
        payload = _member_payload(**extra)
        result = client.post(base, headers=a, json=payload)
        assert result.status_code == 422, (extra, result.text)
        assert PASSWORD not in result.text and "private" not in result.text
    assert auth_repo.count_users() == before
    target = base + "/" + admin["user_id"]
    for payload in (
        {}, {"role": None}, {"is_active": "false"}, {"allowed_views": None},
        {"tenant_id": "tenant-b"}, {"user_id": "someone"}, {"role": "platform_admin"},
    ):
        assert client.patch(target, headers=a, json=payload).status_code == 422
    assert client.get(base, headers=a, params={"limit": 201}).status_code == 422
    assert client.get(base, headers=a, params={"offset": -1}).status_code == 422


def test_member_api_duplicate_email_and_unavailable_catalog(auth_repo, member_api, monkeypatch):
    from app.services.auth import members

    client, _ = member_api
    _, _, token = _manager(auth_repo)
    _, _, token_b = _manager(auth_repo, "tenant-b")
    a, b = _bearer(token), _bearer(token_b)
    base = "/api/v1/users"
    payload = _member_payload()
    result = client.post(base, headers=a, json=payload)
    assert result.status_code == 201
    user_id = result.json()["user_id"]
    before = auth_repo.count_users()
    duplicate = client.post(
        base, headers=b, json=_member_payload(
            email=payload["email"].upper(), allowed_views=["v_other"],
        ),
    )
    assert duplicate.status_code == 409
    assert user_id not in duplicate.text and payload["email"] not in duplicate.text
    assert auth_repo.count_users() == before

    def unavailable(tenant, views):
        raise members.CatalogScopeUnavailable("private diagnostic")

    monkeypatch.setattr(members, "validate_catalog_grants", unavailable)
    rejected = client.post(base, headers=a, json=_member_payload())
    assert rejected.status_code == 503
    assert "private diagnostic" not in rejected.text
    assert auth_repo.count_users() == before
    target = base + "/" + user_id
    # Emergency disable does not need a working grant catalog.
    assert client.patch(target, headers=a, json={"is_active": False}).status_code == 200
    assert client.patch(target, headers=a, json={"is_active": True}).status_code == 503


def test_member_grant_validation_never_falls_back_to_another_catalog(monkeypatch):
    from types import SimpleNamespace

    from app.core.config import get_settings
    from app.services.auth.members import CatalogScopeUnavailable, validate_catalog_grants
    from app.services.onboarding import indexing

    cfg = get_settings()
    monkeypatch.setattr(cfg, "catalog_source", "static_v1")
    monkeypatch.setattr(cfg, "catalog_tenant_id", "university-demo")
    validate_catalog_grants("university-demo", ("v_student_profile",))
    with pytest.raises(CatalogScopeUnavailable):
        validate_catalog_grants("tenant-a", ("v_student_profile",))

    monkeypatch.setattr(cfg, "catalog_source", "auto")
    seen = []

    def entry(name, tenant="tenant-a", classification="public"):
        return SimpleNamespace(
            technical_name=name, tenant_id=tenant, entry_type="view",
            indexing_state="indexed", classification=classification,
        )

    entries = [
        entry("allowed"), entry("secret", classification="blacklist"),
        entry("foreign", tenant="tenant-b"), entry("duplicate"), entry("duplicate"),
    ]

    class FakeCatalog:
        def list_active_views(self, **kwargs):
            seen.append(kwargs)
            return entries

    monkeypatch.setattr(indexing, "PgVectorSemanticRepository", FakeCatalog)
    validate_catalog_grants("tenant-a", ("allowed",))
    assert seen[0]["tenant_id"] == "tenant-a"
    for name in ("foreign", "secret", "duplicate", "unknown", "v_student_profile"):
        with pytest.raises(ValueError):
            validate_catalog_grants("tenant-a", (name,))

    class BrokenCatalog:
        def list_active_views(self, **kwargs):
            raise RuntimeError("unavailable")

    monkeypatch.setattr(indexing, "PgVectorSemanticRepository", BrokenCatalog)
    with pytest.raises(CatalogScopeUnavailable):
        validate_catalog_grants("tenant-a", ("v_student_profile",))


def test_explicit_owner_bootstrap_is_tenant_scoped_and_not_repeatable(legacy_auth_repo):
    from app.services.auth.bootstrap_owner import OwnerBootstrapError, provision_first_owner

    repo = legacy_auth_repo
    account = _account(repo, "tenant-a")
    other = _account(repo, "tenant-b")
    service = AuthService(repository=repo)
    original = service.login(email=account["email"], password=PASSWORD)["token"]
    other_token = service.login(email=other["email"], password=PASSWORD)["token"]
    assert service.validate_token(original).roles == frozenset({"platform_admin"})
    with pytest.raises(OwnerBootstrapError):
        provision_first_owner(repo, tenant_id="tenant-b", user_id=account["user_id"])
    assert provision_first_owner(
        repo, tenant_id="tenant-a", user_id=account["user_id"],
    ) == account["membership_id"]
    assert service.validate_token(original) is None
    assert service.validate_token(other_token).roles == frozenset({"platform_admin"})
    assert service.login(email=account["email"], password=PASSWORD)["principal"].roles == {
        "owner",
    }
    with pytest.raises(OwnerBootstrapError):
        provision_first_owner(repo, tenant_id="tenant-a", user_id=account["user_id"])


# AK-02.13: empty/malformed grants never become a wildcard.

@pytest.mark.parametrize(
    ("roles", "views", "expected"),
    [
        (["owner"], [], None),
        (["admin"], (), None),
        (["viewer"], [], []),
        (["analyst"], None, []),
        (["viewer"], ["v_one", "v_one", " v_two "], ["v_one", "v_two"]),
        (["analyst"], ["v_one"], ["v_one"]),
        (["platform_admin"], [], []),
        (["onboarding_operator"], ["v_one"], []),
        ([], ["v_one"], []),
        (["owner", "unknown"], ["v_one"], []),
        (["owner", "viewer"], [], []),
        ("owner", [], []),
        (["viewer"], "v_one", []),
        (["viewer"], ["v_one", 3], []),
        (["admin"], {"v_one": True}, []),
        (["viewer"], ["v_one", ""], []),
        (["viewer"], ["v_one", "bad\nname"], []),
    ],
)
def test_fail_closed_view_entitlements(roles, views, expected):
    from app.services.auth.roles import resolve_allowed_views

    assert resolve_allowed_views(roles, views) == expected


def test_empty_member_view_grants_are_valid_and_deny_all_sql_views(auth_repo, member_api):
    from app.agents.sql_catalog import get_catalog
    from app.services.auth.roles import resolve_allowed_views

    client, service = member_api
    _, _, token = _manager(auth_repo)
    payload = _member_payload(allowed_views=[])
    result = client.post("/api/v1/users", headers=_bearer(token), json=payload)
    assert result.status_code == 201, result.text
    principal = service.login(email=payload["email"], password=PASSWORD)["principal"]
    allowed = resolve_allowed_views(principal.roles, principal.allowed_views)
    assert allowed == []
    assert get_catalog(allowed_views=allowed, tenant_id=principal.tenant_id) == []


# AK-02.14–15: resource boundaries, actual semantic repositories and API wiring.

def _resource_principal(role, *, tenant="tenant-a", views=()):
    from app.services.auth.service import build_principal

    return build_principal({
        "user_id": "resource-user", "tenant_id": tenant, "membership_id": "resource-member",
        "session_id": "resource-session", "roles": [role], "allowed_views": list(views),
    })


@pytest.fixture(params=["memory", "postgres"])
def scoped_semantic_repo(request):
    from app.services.onboarding.indexing import InMemorySemanticRepository

    if request.param == "memory":
        yield InMemorySemanticRepository(dimensions=3)
        return
    import psycopg
    from psycopg import sql

    from app.services.onboarding.indexing import PgVectorSemanticRepository

    dsn = request.getfixturevalue("pg_dsn")
    schema = "auth_catalog_" + uuid4().hex
    with psycopg.connect(dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    repo = PgVectorSemanticRepository(
        database_url=dsn, dimensions=3,
        connect_fn=lambda url: psycopg.connect(url, options=f"-c search_path={schema},public"),
    )
    try:
        repo.ensure_schema()
        yield repo
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def _indexed_view(name, *, tenant="tenant-a", source="source-a", schema="public", level="public"):
    from app.services.onboarding.indexing.models import IndexedRecord, SemanticEntry

    qualified = f"{schema}.{name}"
    return IndexedRecord(
        entry=SemanticEntry(
            entry_id=uuid4().hex, tenant_id=tenant, source_id=source, schema_name=schema,
            schema_qualified_name=qualified, object_ref=qualified, entry_type="view",
            technical_name=name, label_ar=name, description_ar="Public metric",
            description_source="fixture", classification=level, concepts=(name,), synonyms=(),
            searchable_text=name, metadata_payload={
                "dependencies": [],
                "columns": [{"name": "total", "data_type": "integer"}],
            },
            metadata_fingerprint="fixture", content_hash="fixture",
            embedding_config_id="mock", catalog_version="1", rules_version="1",
        ),
        embedding=(1.0, 0.0, 0.0),
    )


@pytest.mark.parametrize("role", ["owner", "admin", "analyst", "viewer"])
def test_resource_permissions_and_ownership(role):
    from app.services.auth.resource_scope import ResourceAuthorization
    from app.services.onboarding.governance.identity import AuthorizationError

    principal = _resource_principal(role)
    policy = ResourceAuthorization()
    assert policy.require_chat(principal).tenant_id == "tenant-a"
    assert policy.require_document(principal, tenant_id="tenant-a").tenant_id == "tenant-a"
    assert policy.require_conversation(
        principal, tenant_id="tenant-a", user_id=principal.user_id,
    ).user_id == principal.user_id
    if role == "viewer":
        with pytest.raises(AuthorizationError):
            policy.require_document(principal, tenant_id="tenant-a", upload=True)
        with pytest.raises(AuthorizationError):
            policy.require_report(
                principal, tenant_id="tenant-a", user_id=principal.user_id,
            )
    else:
        assert policy.require_document(
            principal, tenant_id="tenant-a", upload=True,
        ).tenant_id == "tenant-a"
        assert policy.require_report(
            principal, tenant_id="tenant-a", user_id=principal.user_id,
        ).user_id == principal.user_id
    for tenant in ("tenant-b", "", None):
        with pytest.raises(AuthorizationError):
            policy.require_document(principal, tenant_id=tenant)
    for method in (policy.require_conversation, policy.require_report):
        with pytest.raises(AuthorizationError):
            method(principal, tenant_id="tenant-a", user_id="different-user")
        with pytest.raises(AuthorizationError):
            method(principal, tenant_id="tenant-b", user_id=principal.user_id)


def test_resource_policy_rejects_noninstitutional_and_unverified_identities():
    from dataclasses import replace

    from app.services.auth.resource_scope import ResourceAuthorization
    from app.services.onboarding.governance.identity import AuthorizationError

    policy = ResourceAuthorization()
    principal = _resource_principal("owner")
    for invalid in (
        None, _resource_principal("platform_admin"),
        _resource_principal("onboarding_operator"),
        replace(principal, roles=frozenset({"owner", "viewer"})),
        replace(principal, permissions=frozenset()),
        replace(principal, membership_id=""),
    ):
        with pytest.raises(AuthorizationError):
            policy.require_chat(invalid)


def test_source_scoped_query_catalog_is_fail_closed(scoped_semantic_repo):
    from app.services.auth.resource_scope import resolve_query_scope
    from app.services.onboarding.governance.identity import AuthorizationError

    repo = scoped_semantic_repo
    retired = _indexed_view("v_retired")
    repo.apply_changes(
        tenant_id="tenant-a", source_id="source-a",
        upserts=[
            _indexed_view("v_public"), _indexed_view("v_totals"),
            _indexed_view("v_masked", level="masked"),
            _indexed_view("v_restricted", level="restricted"),
            _indexed_view("v_blacklist", level="blacklist"),
            _indexed_view("v_ambiguous"),
            _indexed_view("v_ambiguous", schema="other"),
            retired,
        ], retire_ids=[],
    )
    repo.apply_changes(
        tenant_id="tenant-a", source_id="source-a", upserts=[],
        retire_ids=[retired.entry.entry_id],
    )
    repo.apply_changes(
        tenant_id="tenant-a", source_id="source-b",
        upserts=[_indexed_view("v_other_source", source="source-b")], retire_ids=[],
    )
    repo.apply_changes(
        tenant_id="tenant-b", source_id="source-a",
        upserts=[_indexed_view("v_foreign", tenant="tenant-b")], retire_ids=[],
    )
    owner = _resource_principal("owner")
    scope = resolve_query_scope(owner, source_id="source-a", repository=repo)
    assert scope.allowed_views == ("v_public", "v_totals")
    assert scope.qualified_views == ("public.v_public", "public.v_totals")
    scope.require_views(["public.v_public", "public.v_totals"])
    for denied in (
        [], ["v_public"], ["other.v_public"], ["public.v_masked"],
        ["public.v_restricted"], ["public.v_blacklist"], ["public.v_retired"],
        ["public.v_ambiguous"], ["public.v_foreign"], ["public.v_other_source"],
        ["public.v_public", "public.v_foreign"],
    ):
        with pytest.raises(AuthorizationError):
            scope.require_views(denied)
    viewer = _resource_principal(
        "viewer", views=("v_public", "v_foreign", "v_restricted", "v_other_source"),
    )
    limited = resolve_query_scope(viewer, source_id="source-a", repository=repo)
    assert limited.allowed_views == ("v_public",)
    with pytest.raises(AuthorizationError):
        limited.require_views(["public.v_totals"])
    assert resolve_query_scope(
        viewer, source_id="missing-source", repository=repo,
    ).allowed_views == ()
    assert resolve_query_scope(
        _resource_principal("owner", tenant="tenant-b"),
        source_id="source-a", repository=repo,
    ).allowed_views == ("v_foreign",)


def test_query_scope_does_not_fallback_or_trust_foreign_rows():
    from unittest.mock import patch

    from app.services.auth.resource_scope import resolve_query_scope
    from app.services.auth.security import catalog_guard
    from app.services.onboarding.governance.identity import AuthorizationError
    from app.services.onboarding.indexing import InMemorySemanticRepository

    repo = InMemorySemanticRepository(dimensions=3)
    owner = _resource_principal("owner")
    failure = RuntimeError("private connection details")
    with patch.object(catalog_guard, "_relations", side_effect=failure) as read:
        with pytest.raises(AuthorizationError) as unavailable:
            resolve_query_scope(owner, source_id="source-a", repository=repo)
        empty = resolve_query_scope(
            _resource_principal("viewer"), source_id="source-a", repository=repo,
        )
        read.assert_called_once_with(repo, "tenant-a", "source-a")
    assert unavailable.value.code == "catalog_unavailable"
    assert "private connection details" not in str(unavailable.value)
    assert empty.allowed_views == ()
    with pytest.raises(AuthorizationError):
        empty.require_views([])

    for wrong in (
        _indexed_view("v_public", tenant="tenant-b"),
        _indexed_view("v_public", source="source-b"),
    ):
        with (
            patch.object(catalog_guard, "_relations", return_value=[wrong.entry]),
            pytest.raises(AuthorizationError) as rejected,
        ):
            resolve_query_scope(owner, source_id="source-a", repository=repo)
        assert rejected.value.code == "catalog_scope_invalid"


def test_rest_and_sse_forward_server_identity_and_exact_view_grants(
    auth_repo, member_api, monkeypatch,
):
    """Test actual HTTP authentication and graph-boundary state, not a fake login."""
    from app.api.v1.endpoints import chat, stream

    client, service = member_api
    _, _, owner_token = _manager(auth_repo)
    payload = _member_payload(allowed_views=[])
    created = client.post("/api/v1/users", headers=_bearer(owner_token), json=payload)
    assert created.status_code == 201, created.text
    captured = []

    class CaptureGraph:
        def invoke(self, state):
            captured.append(state)
            return {"answer": "Scope checked", "route": "rag_agent", "agent_trace": []}

        def stream(self, state, config=None):
            captured.append(state)
            yield {"rag_agent": {"answer": "Scope checked", "route": "rag_agent"}}

    graph = CaptureGraph()
    monkeypatch.setattr(chat, "bayan_graph", graph)
    monkeypatch.setattr(stream, "bayan_graph", graph)
    body = {
        "question": "كم عدد الطلاب؟",
        "tenant_id": "tenant-b", "allowed_views": ["v_other"], "role": "owner",
    }
    user = created.json()
    for grants in ([], ["v_student_profile"]):
        if grants:
            changed = client.patch(
                "/api/v1/users/" + user["user_id"], headers=_bearer(owner_token),
                json={"allowed_views": grants},
            )
            assert changed.status_code == 200, changed.text
        token = service.login(email=payload["email"], password=PASSWORD)["token"]
        rest = client.post("/api/v1/chat", headers=_bearer(token), json=body)
        assert rest.status_code == 200, rest.text
        sse = client.post("/api/v1/chat/stream", headers=_bearer(token), json=body)
        assert sse.status_code == 200 and "event: final" in sse.text
        assert captured[-2]["tenant_id"] == captured[-1]["tenant_id"] == user["tenant_id"]
        assert captured[-2]["allowed_views"] == captured[-1]["allowed_views"] == grants


# AK-03.01–03: strict tier declarations, RBAC decisions and field discovery.

@pytest.mark.parametrize("value", ["public", "Masked", "RESTRICTED", "blacklist"])
def test_security_tier_accepts_explicit_declaration(value):
    from app.services.auth.security import SecurityTier

    assert SecurityTier.parse(value).value == value.lower()


@pytest.mark.parametrize("value", [None, "", "unknown", " public", "Public ", {}, 1, True])
def test_security_tier_never_defaults_to_public(value):
    from app.services.auth.security import SecurityTier

    with pytest.raises(ValueError):
        SecurityTier.parse(value)


def test_security_policy_and_decision_models_are_immutable():
    from dataclasses import FrozenInstanceError, replace

    from app.services.auth.security import (
        DecisionReason,
        PolicyEffect,
        ResourcePolicy,
        SecurityDecision,
        SecurityTier,
    )

    entry = _indexed_view("v_public").entry
    policy = ResourcePolicy.from_entry(entry)
    assert policy.qualified_name == "public.v_public"
    assert policy.tier is SecurityTier.PUBLIC
    with pytest.raises(FrozenInstanceError):
        policy.tenant_id = "tenant-b"
    for wrong in (
        replace(entry, tenant_id=""),
        replace(entry, source_id=" source-a"),
        replace(entry, schema_qualified_name="other.v_public"),
        replace(entry, classification="unknown"),
        replace(entry, indexing_state="retired"),
        replace(entry, entry_type="column"),
        replace(entry, schema_name="public.extra"),
    ):
        with pytest.raises(ValueError):
            ResourcePolicy.from_entry(wrong)

    decision = SecurityDecision(PolicyEffect.ALLOW, DecisionReason.PUBLIC_ALLOWED, policy.tier)
    assert decision.allows_raw and not decision.requires_masking
    with pytest.raises(TypeError):
        bool(decision)
    with pytest.raises(FrozenInstanceError):
        decision.effect = PolicyEffect.DENY
    for tier in (SecurityTier.BLACKLIST, SecurityTier.MASKED, SecurityTier.RESTRICTED, None):
        with pytest.raises(ValueError):
            SecurityDecision(PolicyEffect.ALLOW, DecisionReason.PUBLIC_ALLOWED, tier)


@pytest.mark.parametrize("role", ["owner", "admin", "analyst", "viewer"])
@pytest.mark.parametrize(
    ("tier", "effect", "reason"),
    [
        ("public", "allow", "public_allowed"),
        ("masked", "mask_required", "mask_required"),
        ("restricted", "deny", "restricted_grant_required"),
        ("blacklist", "deny", "blacklist_denied"),
    ],
)
def test_security_policy_matrix_never_releases_raw_nonpublic_data(role, tier, effect, reason):
    from app.services.auth.security import SecurityPolicyEngine
    from app.services.onboarding.governance.identity import AuthorizationError

    engine = SecurityPolicyEngine()
    principal = _resource_principal(role, views=("v_data",))
    result = engine.evaluate_entry(
        principal, source_id="source-a", entry=_indexed_view("v_data", level=tier).entry,
    )
    assert result.effect.value == effect
    assert result.reason.value == reason
    assert result.allows_raw is (tier == "public")
    assert result.requires_masking is (tier == "masked")
    if tier == "public":
        engine.require_raw(result)
    else:
        with pytest.raises(AuthorizationError) as denied:
            engine.require_raw(result)
        assert denied.value.code == "data_access_denied"


def test_security_policy_denies_invalid_identity_scope_and_grants():
    from dataclasses import replace

    from app.services.auth.security import SecurityPolicyEngine

    engine = SecurityPolicyEngine()
    owner = _resource_principal("owner")
    entry = _indexed_view("v_public").entry
    cases = [
        (None, "source-a", entry, "identity_required"),
        (_resource_principal("platform_admin"), "source-a", entry, "permission_denied"),
        (_resource_principal("onboarding_operator"), "source-a", entry, "permission_denied"),
        (replace(owner, permissions=frozenset()), "source-a", entry, "permission_denied"),
        (replace(owner, membership_id=""), "source-a", entry, "identity_required"),
        (replace(owner, roles=frozenset({"owner", "viewer"})), "source-a", entry,
         "permission_denied"),
        (_resource_principal("owner", tenant="tenant-b"), "source-a", entry,
         "tenant_access_denied"),
        (owner, "source-b", entry, "source_access_denied"),
        (owner, "", entry, "source_access_denied"),
        (_resource_principal("viewer"), "source-a", entry, "view_access_denied"),
        (_resource_principal("analyst", views=("v_other",)), "source-a", entry,
         "view_access_denied"),
        (owner, "source-a", replace(entry, classification="unclassified"), "invalid_policy"),
        (owner, "source-a", replace(entry, entry_type="table"), "resource_access_denied"),
        (owner, "source-a", replace(entry, indexing_state="retired"), "invalid_policy"),
        (owner, "source-a", replace(entry, schema_qualified_name="other.v_public"),
         "invalid_policy"),
        (owner, "source-a", None, "invalid_policy"),
    ]
    for principal, source, resource, reason in cases:
        result = engine.evaluate_entry(principal, source_id=source, entry=resource)
        assert result.effect.value == "deny"
        assert result.reason.value == reason
        assert not result.allows_raw and not result.requires_masking


@pytest.mark.parametrize(
    ("metadata", "kind", "evidence", "handling"),
    [
        ({"name": "emailAddress"}, "email", "technical_name", "protect"),
        ({"name": "employeeID"}, "personal_identifier", "technical_name", "protect"),
        ({"name": "roll_number"}, "personal_identifier", "technical_name", "protect"),
        ({"name": "student_name"}, "person_name", "technical_name", "protect"),
        ({"name": "رقم_الهاتف"}, "phone", "technical_name", "protect"),
        ({"name": "opaque", "label_ar": "البَرِيد الإلكتروني"}, "email",
         "semantic_metadata", "protect"),
        ({"name": "opaque", "description_ar": "الاسم الكامل للطالب"}, "person_name",
         "semantic_metadata", "protect"),
        ({"name": "opaque", "semantic_type": "foreign_key"}, "personal_identifier",
         "semantic_metadata", "protect"),
        ({"name": "opaque", "primary_key": True}, "personal_identifier",
         "key_metadata", "protect"),
        ({"name": "opaque", "data_type": "uuid"}, "personal_identifier",
         "type_metadata", "protect"),
        ({"name": "opaque", "data_type": "inet"}, "sensitive", "type_metadata", "protect"),
        ({"name": "APIKey"}, "secret", "technical_name", "block"),
        ({"name": "email_password"}, "secret", "technical_name", "block"),
        ({"name": "salary"}, "sensitive", "technical_name", "protect"),
        ({"name": "opaque", "categorical_values": ["fixture@example.test"]},
         "email", "sample_pattern", "protect"),
        ({"name": "opaque", "categorical_values": ["+1 202 555 0101"]},
         "phone", "sample_pattern", "protect"),
        ({"name": "total", "data_type": "integer"}, "unclassified", "no_evidence", "review"),
        ({"name": "program_name"}, "unclassified", "no_evidence", "review"),
        ({"name": "student_count"}, "unclassified", "no_evidence", "review"),
        ({"name": "metric", "categorical_values": ["123456789"]},
         "unclassified", "no_evidence", "review"),
    ],
)
def test_sensitive_field_discovery_uses_metadata_without_repeating_values(
    metadata, kind, evidence, handling,
):
    from app.services.auth.security import classify_field

    finding = classify_field(metadata)
    assert finding.column == metadata["name"]
    assert finding.kind.value == kind
    assert finding.evidence.value == evidence
    assert finding.handling.value == handling
    for sample in metadata.get("categorical_values", []):
        assert sample not in repr(finding)


@pytest.mark.parametrize(
    "metadata",
    [
        None, {}, {"name": ""}, {"name": " bad"}, {"name": "bad\nname"},
        {"name": "ok", "primary_key": "false"},
        {"name": "ok", "foreign_key": 1},
        {"name": "ok", "label_ar": ["email"]},
        {"name": "ok", "categorical_values": "test@example.test"},
        {"name": "ok", "categorical_values": [42]},
        {"name": "ok", "categorical_values": ["x" * 513]},
        {"name": "ok", "categorical_values": ["x"] * 201},
    ],
)
def test_malformed_field_metadata_fails_closed(metadata):
    from app.services.auth.security import classify_field

    with pytest.raises(ValueError):
        classify_field(metadata)


def test_field_discovery_rejects_incomplete_or_ambiguous_catalog_columns():
    from dataclasses import replace

    from app.services.auth.security import classify_entry_fields

    entry = _indexed_view("v_public").entry
    for columns in (
        None, [], [{"name": "email"}, {"name": "EMAIL"}],
        [{"name": "employee_id"}, {"name": "employeeID"}],
        [{"name": "ok"}, {}], [{"name": f"col{i}"} for i in range(513)],
    ):
        with pytest.raises(ValueError):
            classify_entry_fields(replace(entry, metadata_payload={"columns": columns}))


def test_security_engine_uses_authenticated_roles_and_actual_index_metadata(
    auth_repo, scoped_semantic_repo,
):
    from dataclasses import replace

    from app.services.auth.resource_scope import resolve_query_scope
    from app.services.auth.security import SecurityPolicyEngine, classify_entry_fields

    user = _account(auth_repo)
    _update_membership(auth_repo, user, roles=["viewer"], views=["v_contacts", "v_totals"])
    service = AuthService(repository=auth_repo)
    token = service.login(email=user["email"], password=PASSWORD)["token"]
    principal = service.validate_token(token)
    record = _indexed_view("v_contacts", level="masked")
    contact_entry = replace(record.entry, metadata_payload={
        "columns": [
            {"name": "student_id", "data_type": "integer", "primary_key": True},
            {"name": "email", "data_type": "text", "categorical_values": [
                "sample@example.test",
            ]},
            {"name": "phone", "data_type": "text"},
        ],
    })
    repo = scoped_semantic_repo
    repo.apply_changes(
        tenant_id="tenant-a", source_id="source-a",
        upserts=[replace(record, entry=contact_entry), _indexed_view("v_totals")],
        retire_ids=[],
    )
    entries = {e.technical_name: e for e in repo.list_active_views(
        tenant_id="tenant-a", source_id="source-a",
    )}
    fields = classify_entry_fields(entries["v_contacts"])
    assert [field.kind.value for field in fields] == ["personal_identifier", "email", "phone"]
    assert "sample@example.test" not in repr(fields)
    engine = SecurityPolicyEngine()
    decision = engine.evaluate_entry(
        principal, source_id="source-a", entry=entries["v_contacts"],
    )
    assert decision.requires_masking and not decision.allows_raw
    scope = resolve_query_scope(principal, source_id="source-a", repository=repo)
    assert scope.allowed_views == ("v_totals",)
    assert service.logout(token)
    denied = engine.evaluate_entry(
        service.validate_token(token), source_id="source-a", entry=entries["v_totals"],
    )
    assert denied.reason.value == "identity_required"


# AK-03.04–06: exact Restricted approvals and dependency-aware catalog filtering.


def _relation(name, *, dependencies=(), kind="view", **kwargs):
    from dataclasses import replace

    record = _indexed_view(name, **kwargs)
    entry = record.entry
    payload = {
        **entry.metadata_payload, "dependencies": list(dependencies),
        "schema": entry.schema_name, "name": name, "object_type": kind,
        "schema_qualified_name": entry.schema_qualified_name,
    }
    return replace(record, entry=replace(
        entry, entry_type=kind, metadata_payload=payload,
        object_ref=f"{entry.source_id}::{entry.schema_name}::{entry.technical_name}",
    ))


def test_phase_two_blocks_unsafe_lineage_and_preserves_independent_views(scoped_semantic_repo):
    from app.services.auth.resource_scope import resolve_query_scope
    from app.services.auth.security import SecurityPolicyEngine
    from app.services.onboarding.governance.identity import AuthorizationError

    records = [
        _relation("base", kind="table"),
        _relation("v_safe", dependencies=["public.base"]),
        _relation("v_summary", dependencies=["public.v_safe"]),
        _relation("secrets", kind="table", level="blacklist"),
        _relation("v_private", level="BlackList"),
        _relation("v_alias", dependencies=["public.secrets"]),
        _relation("v_nested", dependencies=["public.v_alias"]),
        _relation("v_join", dependencies=["public.v_safe", "public.v_private"]),
        _relation("v_missing", dependencies=["public.absent"]),
        _relation("v_invalid", dependencies=["base"]),
        _relation("v_cycle_a", dependencies=["public.v_cycle_b"]),
        _relation("v_cycle_b", dependencies=["public.v_cycle_a"]),
        _relation("v_cycle_alias", dependencies=["public.v_cycle_a"]),
        _relation("v_twin"), _relation("v_twin", schema="other", level="blacklist"),
        _relation("v_masked", level="masked"),
        _relation("v_masked_alias", dependencies=["public.v_masked"]),
        _relation("v_locked", level="restricted"),
        _relation("v_locked_alias", dependencies=["public.v_locked"]),
        _relation("v_unknown", level="legacy"),
    ]
    repo = scoped_semantic_repo
    repo.apply_changes(tenant_id="tenant-a", source_id="source-a", upserts=records, retire_ids=[])
    principal = _resource_principal("owner")
    scope = resolve_query_scope(principal, source_id="source-a", repository=repo)
    assert scope.allowed_views == ("v_safe", "v_summary")
    assert scope.restricted_views == ()
    scope.require_views(["public.v_safe", "public.v_summary"])
    for name in ("public.base", "public.v_nested", "public.v_twin", "public.v_private"):
        with pytest.raises(AuthorizationError):
            scope.require_views(["public.v_safe", name])
    # A standalone decision cannot establish transitive authorization.
    result = SecurityPolicyEngine().evaluate_entry(
        principal, source_id="source-a", entry=records[2].entry,
    )
    assert result.reason.value == "dependency_denied"
    limited = _resource_principal("analyst", views=("v_summary",))
    assert resolve_query_scope(limited, source_id="source-a", repository=repo).catalog == ()


def test_phase_two_resolves_discovery_dependencies_when_blacklist_is_not_indexed(
    scoped_semantic_repo,
):
    from app.services.auth.resource_scope import resolve_query_scope
    from app.services.onboarding.discovery import (
        build_arabic_discovery_report,
        normalize_discovered_objects,
    )
    from app.services.onboarding.indexing import IndexedRecord, SemanticEntryBuilder

    raw = [
        {"name": "sales", "object_type": "table"},
        {"name": "excluded", "object_type": "table"},
        {"name": "v_daily", "object_type": "view", "dependencies": ["public.sales"]},
        {"name": "v_other", "object_type": "view", "dependencies": ["public.excluded"]},
    ]
    for row in raw:
        row["columns"] = [{"name": "amount", "data_type": "numeric"}]
    normalized = normalize_discovered_objects(
        raw, source_id="source-a", source_name="Demo", catalog_alias="demo",
    )
    entries = SemanticEntryBuilder().build_from_report(
        build_arabic_discovery_report(normalized, source_summary={}),
        tenant_id="tenant-a", source_id="source-a", embedding_config_id="mock",
        approved_semantics={"public.excluded": {"classification": "blacklist"}},
    )
    assert not any(entry.schema_qualified_name == "public.excluded" for entry in entries)
    scoped_semantic_repo.apply_changes(
        tenant_id="tenant-a", source_id="source-a", retire_ids=[],
        upserts=[IndexedRecord(entry=entry, embedding=(1.0, 0.0, 0.0)) for entry in entries],
    )
    scope = resolve_query_scope(
        _resource_principal("owner"), source_id="source-a", repository=scoped_semantic_repo,
    )
    assert scope.qualified_views == ("public.v_daily",)


def test_phase_two_projection_excludes_samples_free_text_and_unsafe_columns(scoped_semantic_repo):
    from dataclasses import replace

    from app.services.auth.resource_scope import resolve_query_scope

    def with_metadata(name, payload):
        record = _indexed_view(name)
        return replace(record, entry=replace(
            record.entry, label_ar="hidden", description_ar="hidden", concepts=("hidden",),
            synonyms=("hidden",), metadata_payload=payload,
        ))

    column = {
        "name": "metric", "data_type": "integer", "categorical_values": ["hidden"],
        "description_ar": "hidden", "label_ar": "hidden", "ar_type": "hidden",
    }
    records = [
        with_metadata("v_safe", {"columns": [column], "dependencies": []}),
        with_metadata("v_legacy", {"columns": [column]}),
        with_metadata("v_malformed", {"columns": [column], "dependencies": None}),
        with_metadata("v_conflict", {"columns": [column], "dependencies": [], "name": "other"}),
    ]
    for index, unsafe in enumerate((
        {"name": "password"}, {"name": "email"}, {"name": "x", "classification": "Blacklist"},
        {"name": "x", "categorical_values": ["private@example.test"]},
        {"name": "x", "classification": "Restricted"}, {"name": "amount + 1"},
    )):
        records.append(with_metadata(
            f"v_unsafe_{index}", {"columns": [column, unsafe], "dependencies": []},
        ))
    repo = scoped_semantic_repo
    repo.apply_changes(tenant_id="tenant-a", source_id="source-a", upserts=records, retire_ids=[])
    scope = resolve_query_scope(_resource_principal("admin"), source_id="source-a", repository=repo)
    assert scope.allowed_views == ("v_safe",)
    assert scope.catalog[0].columns[0].type == "رقم"
    assert scope.catalog[0].source == "semantic_v2"
    assert "hidden" not in repr(scope.catalog)
    assert "private@example.test" not in repr(scope.catalog)
    assert records[0].entry.metadata_payload["columns"][0]["categorical_values"] == ["hidden"]


@pytest.mark.parametrize("role", ["owner", "admin", "analyst", "viewer"])
def test_phase_two_restricted_requires_an_exact_approval_for_every_role(auth_repo, role):
    from dataclasses import replace

    from app.services.auth.security import (
        ResourcePolicy,
        RestrictedGrantStore,
        SecurityPolicyEngine,
    )
    from app.services.auth.tenant_scope import TenantContext

    _, actor, _ = _manager(auth_repo)
    user = _account(auth_repo)
    _update_membership(auth_repo, user, roles=[role], views=["v_budget", "v_other"])
    service = AuthService(repository=auth_repo)
    principal = service.login(email=user["email"], password=PASSWORD)["principal"]
    context = TenantContext.from_principal(principal)
    store = RestrictedGrantStore(auth_repo)
    entry = _relation("v_budget", level="restricted").entry

    def evaluate(engine, resource=entry, subject=principal):
        return engine.evaluate_entry(subject, source_id=resource.source_id, entry=resource)

    def current_engine():
        return SecurityPolicyEngine(access=store.load(context, source_id="source-a"))

    assert not evaluate(current_engine()).allows_raw
    for _ in range(2):
        store.grant(actor.principal, user_id=user["user_id"], entry=entry)
    engine = current_engine()
    assert evaluate(engine).reason.value == "restricted_granted"
    engine.require_raw(evaluate(engine))
    assert not evaluate(SecurityPolicyEngine()).allows_raw
    for changed in (
        replace(entry, metadata_fingerprint="changed"),
        replace(entry, classification="blacklist"),
        replace(entry, classification="masked"),
        _relation("v_budget", level="restricted", schema="other").entry,
        _relation("v_budget", level="restricted", source="source-b").entry,
        _relation("v_other", level="restricted").entry,
    ):
        assert not evaluate(engine, changed).allows_raw
    for other in (
        replace(principal, membership_id="another"),
        replace(principal, user_id="another"),
        replace(principal, tenant_id="tenant-b"),
    ):
        assert not evaluate(engine, subject=other).allows_raw
    if role in ("viewer", "analyst"):
        assert not evaluate(engine, subject=replace(principal, allowed_views=())).allows_raw
    for _ in range(2):
        store.revoke(
            actor.principal, user_id=user["user_id"], policy=ResourcePolicy.from_entry(entry),
        )
    assert not evaluate(current_engine()).allows_raw


def test_phase_two_enforces_live_member_grants_in_catalog(auth_repo, scoped_semantic_repo):
    from dataclasses import replace

    from app.services.auth.member_repository import TenantMemberRepository
    from app.services.auth.resource_scope import resolve_query_scope
    from app.services.auth.security import RestrictedGrantStore
    from app.services.onboarding.governance.identity import AuthorizationError

    _, actor, _ = _manager(auth_repo)
    members = TenantMemberRepository(auth_repo)
    viewer = _new_member(members, actor, views=("v_budget", "v_rollup", "v_general"))
    service = AuthService(repository=auth_repo)
    principal = service.login(email=viewer.email, password=PASSWORD)["principal"]
    store = RestrictedGrantStore(auth_repo)
    budget = _relation("v_budget", level="restricted")
    repo = scoped_semantic_repo
    repo.apply_changes(
        tenant_id="tenant-a", source_id="source-a", retire_ids=[],
        upserts=[budget, _relation("v_rollup", dependencies=["public.v_budget"]),
                 _relation("v_general")],
    )

    def resolve(subject):
        return resolve_query_scope(
            subject, source_id="source-a", repository=repo, grant_store=store,
        )

    assert resolve(principal).allowed_views == ("v_general",)
    store.grant(actor.principal, user_id=viewer.user_id, entry=budget.entry)
    assert resolve_query_scope(
        principal, source_id="source-a", repository=repo,
    ).allowed_views == ("v_general",)
    scope = resolve(principal)
    assert scope.allowed_views == ("v_budget", "v_general", "v_rollup")
    assert scope.restricted_views == ("public.v_budget", "public.v_rollup")
    scope.require_views(["public.v_rollup", "public.v_budget"])
    for changed in (
        replace(budget.entry, classification="blacklist"),
        replace(budget.entry, metadata_fingerprint="new-structure"),
    ):
        repo.apply_changes(
            tenant_id="tenant-a", source_id="source-a", retire_ids=[],
            upserts=[replace(budget, entry=changed)],
        )
        assert resolve(principal).allowed_views == ("v_general",)
    repo.apply_changes(tenant_id="tenant-a", source_id="source-a", upserts=[budget], retire_ids=[])
    members.update_member(actor, viewer.user_id, is_active=False)
    with pytest.raises(AuthorizationError):
        resolve(principal)
    members.update_member(actor, viewer.user_id, is_active=True)
    fresh = service.login(email=viewer.email, password=PASSWORD)["principal"]
    assert resolve(fresh).allowed_views == ("v_general",)


def test_phase_two_grant_management_denies_self_foreign_ineligible_and_stale_actor(auth_repo):
    from app.services.auth.member_repository import TenantMemberRepository
    from app.services.auth.security import RestrictedGrantStore
    from app.services.onboarding.governance.identity import AuthorizationError

    admin, actor, token = _manager(auth_repo, role="admin")
    owner, _, _ = _manager(auth_repo)
    foreign, _, _ = _manager(auth_repo, tenant="tenant-b")
    members = TenantMemberRepository(auth_repo)
    viewer = _new_member(members, actor, views=("v_budget",))
    service = AuthService(repository=auth_repo)
    principal = service.login(email=viewer.email, password=PASSWORD)["principal"]
    store = RestrictedGrantStore(auth_repo)
    entry = _relation("v_budget", level="restricted").entry
    for user in (admin, owner, foreign):
        with pytest.raises(AuthorizationError):
            store.grant(actor.principal, user_id=user["user_id"], entry=entry)
    with pytest.raises(AuthorizationError):
        store.grant(principal, user_id=admin["user_id"], entry=entry)
    for wrong in (
        _relation("v_other", level="restricted"),
        _relation("v_budget", level="restricted", tenant="tenant-b"),
    ):
        with pytest.raises(AuthorizationError):
            store.grant(actor.principal, user_id=viewer.user_id, entry=wrong.entry)
    for level in ("blacklist", "masked", "public"):
        with pytest.raises(ValueError):
            store.grant(
                actor.principal, user_id=viewer.user_id,
                entry=_relation("v_budget", level=level).entry,
            )
    assert service.logout(token)
    with pytest.raises(AuthorizationError):
        store.grant(actor.principal, user_id=viewer.user_id, entry=entry)


def test_phase_two_grant_failure_never_falls_back():
    from app.services.auth.resource_scope import resolve_query_scope
    from app.services.onboarding.governance.identity import AuthorizationError
    from app.services.onboarding.indexing import InMemorySemanticRepository

    class UnavailableGrants:
        def load(self, *args, **kwargs):
            raise RuntimeError("private details")

    with pytest.raises(AuthorizationError) as denied:
        resolve_query_scope(
            _resource_principal("owner"), source_id="source-a",
            repository=InMemorySemanticRepository(), grant_store=UnavailableGrants(),
        )
    assert denied.value.code == "catalog_unavailable"
    assert "private details" not in str(denied.value)


def test_phase_two_rejects_partial_catalog_even_when_it_returns_a_public_view(
    scoped_semantic_repo,
):
    from app.services.auth.resource_scope import resolve_query_scope
    from app.services.onboarding.governance.identity import AuthorizationError

    repo = scoped_semantic_repo
    repo.apply_changes(
        tenant_id="tenant-a", source_id="source-a", retire_ids=[],
        upserts=[
            _relation("v_summary"), _relation("v_summary", schema="other", level="blacklist"),
        ],
    )
    owner = _resource_principal("owner")
    assert resolve_query_scope(owner, source_id="source-a", repository=repo).catalog == ()

    class ViewsOnly:
        def list_active_views(self, **kwargs):
            return repo.list_active_views(**kwargs)

    partial = ViewsOnly()
    visible = partial.list_active_views(tenant_id="tenant-a", source_id="source-a")
    assert [e.schema_qualified_name for e in visible] == ["public.v_summary"]
    with pytest.raises(AuthorizationError) as denied:
        resolve_query_scope(owner, source_id="source-a", repository=partial)
    assert denied.value.code == "catalog_unavailable"


def test_phase_two_missing_dependencies_never_authorize_a_standalone_policy():
    from dataclasses import replace

    from app.services.auth.security import ResourcePolicy, SecurityPolicyEngine

    engine = SecurityPolicyEngine()
    owner = _resource_principal("owner")
    entry = _relation("v_summary").entry
    legacy = replace(entry, metadata_payload={"columns": entry.metadata_payload["columns"]})
    for record, expected in ((entry, True), (legacy, False)):
        policy = ResourcePolicy.from_entry(record)
        direct = engine.evaluate(owner, source_id="source-a", policy=policy)
        indexed = engine.evaluate_entry(owner, source_id="source-a", entry=record)
        assert direct.allows_raw is expected
        assert indexed.allows_raw is expected


def test_phase_two_restricted_approval_requires_declared_dependencies(auth_repo):
    from dataclasses import replace

    from app.services.auth.member_repository import TenantMemberRepository
    from app.services.auth.security import ResourcePolicy, RestrictedGrantStore
    from app.services.auth.tenant_scope import TenantContext

    _, actor, _ = _manager(auth_repo)
    viewer = _new_member(TenantMemberRepository(auth_repo), actor, views=("v_budget",))
    entry = _relation("v_budget", level="restricted").entry
    legacy = replace(entry, metadata_payload={"columns": entry.metadata_payload["columns"]})
    store = RestrictedGrantStore(auth_repo)
    with pytest.raises(ValueError):
        store.grant(actor.principal, user_id=viewer.user_id, entry=legacy)

    service = AuthService(repository=auth_repo)
    principal = service.login(email=viewer.email, password=PASSWORD)["principal"]
    context = TenantContext.from_principal(principal)
    store.grant(actor.principal, user_id=viewer.user_id, entry=entry)
    access = store.load(context, source_id="source-a")
    assert access.permits(context, ResourcePolicy.from_entry(entry))
    assert not access.permits(context, ResourcePolicy.from_entry(legacy))


# AK-03.07–12: protect values before publication, prompting, state and streaming.


@pytest.mark.parametrize(("kind", "raw", "safe"), [
    ("phone", "+967 777 123 456", "*******56"),
    ("phone", "٧٧٧١٢٣٤٥٦", "*******٥٦"),
    ("phone", "123", "***"),
    ("email", "user@example.test", "u***@***"),
    ("email", "broken", "***"),
    ("personal_identifier", "EMP-2026-1234", "********1234"),
    ("personal_identifier", 371, "***"),
    ("person_name", "أحمد محمد", "أ*** م***"),
    ("person_name", "A", "***"),
    ("sensitive", 100, "***"),
    ("sensitive", None, None),
    ("unclassified", 45, 45),
    ("unclassified", "التواصل عبر user@example.test", "التواصل عبر ***"),
])
def test_release_masks_before_serialization(kind, raw, safe):
    from app.services.auth.security import DataMaskingEngine, FieldKind

    assert DataMaskingEngine.mask(raw, FieldKind(kind)) == safe


def test_release_fails_closed_on_mismatched_results_and_structured_values():
    from app.services.auth.security import DataMaskingEngine, FieldKind, OutputField
    from app.services.onboarding.governance.identity import AuthorizationError

    fields = (OutputField("name", FieldKind.PERSON_NAME),)
    for names, rows in [
        (("other",), []), (("name",), [(1, 2)]), (("name",), [{"name": "raw"}]),
    ]:
        with pytest.raises(AuthorizationError):
            DataMaskingEngine.release(fields, names, rows)
    for value, kind in [
        ({"secret": "private"}, FieldKind.UNCLASSIFIED),
        ("private", FieldKind.SECRET), ("private", None),
    ]:
        with pytest.raises(AuthorizationError):
            DataMaskingEngine.mask(value, kind)


def _contacts(schema="public", level="public"):
    from dataclasses import replace

    record = _relation("v_contacts", schema=schema, level=level)
    metadata = dict(record.entry.metadata_payload, columns=[
        {"name": "email", "data_type": "text"},
        {"name": "phone", "data_type": "text"},
        {"name": "student_name", "data_type": "text"},
        {"name": "amount", "data_type": "integer"},
        {"name": "city", "data_type": "text", "categorical_values": ["hidden-sample"]},
    ])
    return replace(record, entry=replace(record.entry, metadata_payload=metadata))


def _publish(repo, *records):
    repo.apply_changes(
        tenant_id="tenant-a", source_id="source-a", upserts=records, retire_ids=[],
    )


@pytest.fixture
def guarded_views():
    from app.services.auth.security import SecurityPolicyEngine
    from app.services.auth.security.catalog_guard import guarded_catalog
    from app.services.auth.tenant_scope import TenantContext
    from app.services.onboarding.indexing import InMemorySemanticRepository

    repo = InMemorySemanticRepository(dimensions=3)
    _publish(
        repo, _contacts(), _relation("v_counts"), _relation("v_block", level="blacklist"),
        _relation("v_restricted", level="restricted"), _relation("v_masked", level="masked"),
        _relation("v_rollup", dependencies=["public.v_masked"]),
        _relation("v_indirect", dependencies=["public.v_contacts"]),
        _relation("v_other", dependencies=["public.v_block"]),
    )
    return guarded_catalog(
        TenantContext.from_principal(_resource_principal("owner")),
        repository=repo, source_id="source-a", engine=SecurityPolicyEngine(), masking=True,
    )


@pytest.mark.parametrize("statement", [
    "SELECT email FROM other.v_contacts",
    "SELECT email FROM v_block",
    "SELECT total FROM v_other",
    "SELECT total FROM v_restricted",
    "SELECT unknown FROM v_contacts",
    "SELECT email AS x, phone AS x FROM v_contacts",
    "SELECT email FROM v_contacts WHERE phone = '42'",
    "SELECT COUNT(*) FROM v_contacts GROUP BY email",
    "SELECT phone AS x FROM v_contacts ORDER BY x",
    "SELECT phone AS x FROM v_contacts ORDER BY 1",
    "SELECT amount FROM v_contacts JOIN v_counts ON email = total",
    "SELECT total FROM v_counts a JOIN v_counts b ON a.total = b.total",
    "SELECT COUNT(*) FROM v_contacts t(a,b,c,d,e)",
    "SELECT * FROM (SELECT email FROM v_contacts) t",
    "WITH t AS (SELECT email FROM v_contacts) SELECT * FROM t WHERE email IS NULL",
    "WITH t AS (SELECT email AS x FROM v_contacts) SELECT x FROM t ORDER BY x",
    "WITH t AS (SELECT total FROM v_block) SELECT total FROM v_counts",
    "WITH t AS (DELETE FROM v_counts RETURNING total) SELECT * FROM t",
    "WITH RECURSIVE t AS (SELECT total FROM v_counts) SELECT * FROM t",
    "WITH t AS (SELECT total FROM t) SELECT * FROM t",
    "WITH t AS (SELECT total FROM v_counts) SELECT * FROM other.t",
    "WITH v_counts AS (SELECT amount FROM v_contacts) SELECT * FROM v_counts",
    "WITH t(a) AS (SELECT amount FROM v_contacts) SELECT * FROM t",
    "WITH t AS (SELECT amount FROM v_contacts) SELECT * FROM t UNION SELECT * FROM v_block",
    "SELECT city FROM v_contacts UNION ALL SELECT email FROM v_contacts ORDER BY city",
    "SELECT city FROM v_contacts UNION ALL SELECT amount, email FROM v_contacts",
    "SELECT city FROM v_contacts UNION ALL SELECT total FROM v_restricted",
    "SELECT total FROM v_counts EXCEPT SELECT amount FROM v_contacts",
    "SELECT total FROM v_counts UNION SELECT amount FROM v_contacts ORDER BY 1",
    "SELECT total FROM v_counts UNION SELECT amount FROM v_contacts LIMIT -1",
    "SELECT email FROM v_contacts UNION SELECT phone FROM v_contacts",
    "SELECT amount FROM v_contacts FOR UPDATE",
    "SELECT amount FROM v_contacts; SELECT total FROM v_counts",
    "SELECT amount INTO temp FROM v_contacts",
    "SELECT custom_function(amount) FROM v_contacts",
    "SELECT city FROM v_contacts LIMIT -1",
])
def test_projection_rejects_unresolved_or_protected_operations(guarded_views, statement):
    from app.services.auth.security.sql_projection import plan_projection
    from app.services.onboarding.governance.identity import AuthorizationError

    with pytest.raises(AuthorizationError):
        plan_projection(statement, guarded_views, 50)


def test_compound_projection_preserves_lineage_and_global_limit(guarded_views):
    from app.services.auth.security import DataMaskingEngine, FieldKind
    from app.services.auth.security.sql_projection import plan_projection

    plan = plan_projection(
        "WITH t AS (SELECT email AS x FROM v_contacts WHERE city = 'fixture-city'), "
        "u AS (SELECT * FROM t) SELECT x AS label FROM u", guarded_views, 5,
    )
    assert plan.fields[0].kind is FieldKind.EMAIL
    assert plan.relations == ("public.v_contacts",)
    assert "fixture-city" not in plan.preview
    assert plan.statement.count("LIMIT") == 1 and plan.statement.endswith("LIMIT 6")
    mixed = plan_projection(
        "WITH t AS (SELECT city AS x FROM v_contacts UNION ALL SELECT email FROM v_contacts) "
        "SELECT x AS city FROM t", guarded_views, 5,
    )
    assert DataMaskingEngine.release(mixed.fields, ("city",), [("a@example.test",)]) == [
        {"city": "***"},
    ]
    union = plan_projection(
        "SELECT total FROM v_counts UNION SELECT amount FROM v_contacts ORDER BY total LIMIT 2",
        guarded_views, 5,
    )
    assert union.relations == ("public.v_counts", "public.v_contacts")
    assert union.statement.endswith("LIMIT 2")


def test_projection_tracks_aliases_expressions_and_upstream_masking(guarded_views):
    from app.services.auth.security import DataMaskingEngine, FieldKind
    from app.services.auth.security.sql_projection import plan_projection

    plan = plan_projection(
        "SELECT c.email AS total, LOWER(c.email) AS label, c.phone AS metric, "
        "c.amount + 2 AS price, c.student_name AS client FROM v_contacts c "
        "WHERE c.city = 'synthetic-place' LIMIT 9000", guarded_views, 15,
    )
    assert plan.relations == ("public.v_contacts",)
    assert '"public"."v_contacts"' in plan.statement and "LIMIT 16" in plan.statement
    assert "synthetic-place" not in repr(plan) and "synthetic-place" not in plan.preview
    raw = [("sample@example.test", "sample@example.test", "777123456", 12, "أحمد محمد")]
    safe = DataMaskingEngine.release(
        plan.fields, ("total", "label", "metric", "price", "client"), raw,
    )
    assert safe == [{
        "total": "s***@***", "label": "***", "metric": "*******56",
        "price": 12, "client": "أ*** م***",
    }]
    assert raw[0][0] == "sample@example.test"
    for name in ("v_masked", "v_rollup", "v_indirect"):
        plan = plan_projection(f"SELECT * FROM {name}", guarded_views, 10)
        assert plan.fields[0].kind is FieldKind.SENSITIVE
        assert "*" not in plan.statement
    plan = plan_projection(
        "SELECT c.email AS label, v.total FROM v_contacts c "
        "JOIN v_counts v ON v.total = c.amount", guarded_views, 12,
    )
    assert [f.kind.value for f in plan.fields] == ["email", "unclassified"]


def test_index_privacy_filters_before_embedding_and_hashes_safe_metadata(scoped_semantic_repo):
    from app.services.auth.security import FieldKind, classify_entry_fields
    from app.services.onboarding.discovery import (
        build_arabic_discovery_report,
        normalize_discovered_objects,
    )
    from app.services.onboarding.indexing import SemanticIndexer

    seen = []

    class Recorder:
        config_id = "test"

        def embed_texts(self, texts):
            seen.extend(texts)
            return [(1.0, 0.0, 0.0)] * len(texts)

    def report(email):
        raw = [
            {"object_type": "view", "name": "v_contacts", "columns": [
                {"name": "contact", "data_type": "text", "categorical_values": [email]},
                {"name": "full_name", "data_type": "text", "categorical_values": ["اسم خاص"]},
                {"name": "city", "data_type": "text", "categorical_values": ["تعز"]},
            ]},
            {"object_type": "view", "name": "v_keys",
             "columns": [{"name": "password", "data_type": "text"}]},
            {"object_type": "view", "name": "v_hidden", "dependencies": ["public.v_keys"],
             "columns": [{"name": "total", "data_type": "integer"}]},
        ]
        objects = normalize_discovered_objects(
            raw, source_id="source-a", source_name="Test", catalog_alias="test",
        )
        return build_arabic_discovery_report(objects, source_summary={})

    repo = scoped_semantic_repo
    indexer = SemanticIndexer(repository=repo, embedder=Recorder())

    def publish(email):
        return indexer.index_report(
            report(email), tenant_id="tenant-a", source_id="source-a",
            approved_semantics={"public.v_contacts": {
                "description_ar": "للتواصل contact@example.test",
                "synonyms": ["+967777123456"],
            }},
        )

    assert publish("first@example.test").inserted > 0
    assert publish("next@example.test").embedded_count == 0
    views = repo.list_active_views(tenant_id="tenant-a", source_id="source-a")
    assert [v.technical_name for v in views] == ["v_contacts"]
    assert {f.column: f.kind for f in classify_entry_fields(views[0])}["contact"] is FieldKind.EMAIL
    for value in ("@example.test", "اسم خاص", "777123456", "v_keys", "v_hidden"):
        assert value not in repr((views, seen))
    assert "تعز" in repr(seen)


class _Reader:
    """Disposable cursor contract used to inspect the real agent and HTTP boundaries."""

    def __init__(self, on_read=None):
        from types import SimpleNamespace

        self.description = [SimpleNamespace(name=n) for n in ("metric", "extra", "amount")]
        self.statements = []
        self.on_read = on_read

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def cursor(self):
        return self

    def execute(self, sql, params=()):
        self.statements.append(sql)

    def fetchone(self):
        return ("v",)

    def fetchmany(self, size):
        if self.on_read:
            self.on_read()
        return [("sample@example.test", "777123456", 25)]


_CHECKED_SQL = (
    "SELECT email AS metric, phone AS extra, amount FROM v_contacts "
    "WHERE city = 'fixture-city'"
)


def test_access_rechecked_before_release_and_no_fallback(auth_repo, monkeypatch):
    from app.services.auth.security import RestrictedGrantStore
    from app.services.auth.security.gateway import QueryGateway, QuerySource
    from app.services.onboarding.governance.identity import AuthorizationError
    from app.services.onboarding.indexing import InMemorySemanticRepository

    _, actor, token = _manager(auth_repo)
    repo = InMemorySemanticRepository(dimensions=3)
    _publish(repo, _contacts())
    store = RestrictedGrantStore(auth_repo)
    reader = _Reader(on_read=lambda: auth_repo.revoke_session(token))

    def source(tenant):
        return QuerySource(tenant, "source-a", repo, lambda: reader)

    for key in ("BAYAN_QUERY_TENANT_ID", "BAYAN_QUERY_SOURCE_ID", "BAYAN_QUERY_READER_DSN"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(AuthorizationError):
        QueryGateway(actor.principal, store).execute(_CHECKED_SQL, 10)
    with pytest.raises(AuthorizationError):
        QueryGateway(actor.principal, store, lambda ctx: source("tenant-b")).execute(
            _CHECKED_SQL, 10,
        )
    assert not reader.statements
    gateway = QueryGateway(actor.principal, store, lambda ctx: source(ctx.tenant_id))
    with pytest.raises(AuthorizationError):
        gateway.execute(_CHECKED_SQL, 10)
    assert reader.statements[0] == "SET TRANSACTION READ ONLY"
    assert '"public"."v_contacts"' in reader.statements[-1]
    with pytest.raises(AuthorizationError):
        gateway.prompt("question", 10)


def test_guarded_rest_and_stream_keep_values_out_of_agents_and_logs(
    auth_repo, member_api, monkeypatch, caplog,
):
    import logging

    from app.agents import sql_agent
    from app.api.v1.endpoints import chat, stream
    from app.services.auth.security.agent_access import query_gateway
    from app.services.auth.security.gateway import QuerySource
    from app.services.onboarding.governance.identity import AuthorizationError
    from app.services.onboarding.indexing import InMemorySemanticRepository

    client, _ = member_api
    _, _, token = _manager(auth_repo)
    repo = InMemorySemanticRepository(dimensions=3)
    _publish(repo, _contacts(), _relation("v_denied", level="blacklist"))
    reader = _Reader()
    joined = []
    history = []

    class Model:
        def invoke(self, messages):
            joined.append(str(messages))
            return _CHECKED_SQL

    def source(context):
        return QuerySource(context.tenant_id, "source-a", repo, lambda: reader)

    client.app.state.bayan_query_source = source
    monkeypatch.setattr(sql_agent, "get_llm", lambda role: Model())
    monkeypatch.setattr(sql_agent, "effective_instructions", lambda role: "")
    for module in (chat, stream):
        monkeypatch.setattr(module, "_persist_history", lambda **kw: history.append(kw))
    caplog.set_level(logging.INFO)
    payload = {
        "question": "قارن عدد الطلاب user@example.test",
        "history": [{"role": "user", "content": "رقم الهاتف 777123456"}],
        "tenant_id": "tenant-b", "source_id": "source-b",
    }
    for path in ("/api/v1/chat", "/api/v1/chat/stream"):
        resp = client.post(path, json=payload, headers=_bearer(token))
        assert resp.status_code == 200
        assert "s***@***" in resp.text and "*******56" in resp.text
        assert "analyst_agent" in resp.text and "reporter_agent" in resp.text
        if path.endswith("stream"):
            assert "event: final" in resp.text
        else:
            assert resp.json()["table"]["rows"] == [["s***@***", "*******56", 25]]
        for value in (
            "@example.test", "777123456", "fixture-city", "hidden-sample", "v_denied",
        ):
            assert value not in repr((joined, history, resp.text, caplog.text))
        with pytest.raises(AuthorizationError):
            query_gateway("tenant-a")
    assert len(history) == len(joined) == 2
    assert "public.v_contacts" in joined[0]
    assert "decision=allowed" in caplog.text
    audit = client.get("/api/v1/audit", headers=_bearer(token))
    assert audit.status_code == 200
    for event in ("chat.invoke", "chat.stream"):
        [summary] = [r for r in audit.json() if r["event_type"] == event]
        assert "sql_agent" in [step["agent"] for step in summary["agent_trace"]]
        assert summary["rows_count"] == 1
        [query] = [
            r for r in audit.json() if r["event_type"] == "sql.query"
            and r["request_id"] == summary["request_id"]
        ]
        assert "SELECT" in query["sql_query"] and query["decision"] == "allowed"
    assert "fixture-city" not in audit.text and "user@example.test" not in audit.text


def test_agent_never_echoes_driver_errors_or_untrusted_sql(monkeypatch):
    from types import SimpleNamespace

    from app.agents import sql_agent
    from app.services.auth.security import RestrictedGrantStore
    from app.services.auth.security.agent_access import AgentAccess
    from app.services.auth.security.gateway import QuerySource
    from app.services.onboarding.indexing import InMemorySemanticRepository

    repo = InMemoryAuthRepository()
    _, actor, _ = _manager(repo)
    index = InMemorySemanticRepository(dimensions=3)
    _publish(index, _contacts())
    messages = []

    def fail():
        raise RuntimeError("private driver detail sample@example.test")

    def generate(prompt):
        messages.append(str(prompt))
        if len(messages) == 1:
            return "SELECT unknown FROM v_denied /* private note */"
        return _CHECKED_SQL

    access = AgentAccess(
        actor.principal, RestrictedGrantStore(repo),
        lambda ctx: QuerySource(ctx.tenant_id, "source-a", index, fail),
    )
    monkeypatch.setattr(sql_agent, "get_llm", lambda role: SimpleNamespace(invoke=generate))
    monkeypatch.setattr(sql_agent, "effective_instructions", lambda role: "")
    state = {"question": "كم عدد الطلاب؟", "tenant_id": "tenant-a"}
    assert sql_agent.sql_agent_node(state)["query_results"] == [] and not messages
    result = access.invoke(SimpleNamespace(invoke=sql_agent.sql_agent_node), state)
    assert len(messages) == 2 and not result["query_results"] and not result["sql_query"]
    for value in ("private", "sample@example.test", "fixture-city", "v_denied"):
        assert value not in repr((messages, result))


def test_rag_redacts_before_model_citations_and_policy_context(monkeypatch):
    from types import SimpleNamespace

    from app.agents import rag_agent
    from app.services.ingestion.models import SearchHit

    prompts = []
    hits = [
        SearchHit(point_id=str(i), score=0.9, payload={
            "tenant_id": tenant, "security_level": level, "document_id": f"d{i}",
            "content": text, "title": "اللائحة user@example.test",
        })
        for i, (tenant, level, text) in enumerate([
            ("tenant-a", "عام", "شرط القبول 36 ساعة. للاستفسار 777123456"),
            ("tenant-b", "عام", "foreign-value"), ("tenant-a", "سري", "other-value"),
        ])
    ]
    monkeypatch.setattr(rag_agent, "_retrieve_policy_hits", lambda *a, **kw: (hits, None))
    monkeypatch.setattr(rag_agent, "effective_instructions", lambda role: "")

    def invoke(messages):
        prompts.append(str(messages))
        return "الإجابة user@example.test"

    monkeypatch.setattr(rag_agent, "get_llm", lambda role: SimpleNamespace(invoke=invoke))
    result = rag_agent.rag_agent_node({
        "tenant_id": "tenant-a", "question": "ما شرط القبول؟ user@example.test",
    })
    assert len(result["citations"]) == len(prompts) == 1
    assert "36" in result["citations"][0]["excerpt"]
    for value in ("@example.test", "777123456", "other-value", "foreign-value"):
        assert value not in repr((prompts, result))


def test_live_guarded_sql_postgres(pg_dsn, auth_repo, scoped_semantic_repo):
    """Real view, cursor labels, pgvector catalog, revocation and bounded fetch."""
    import psycopg
    from psycopg import sql

    from app.services.auth.security import ResourcePolicy, RestrictedGrantStore
    from app.services.auth.security.gateway import ProjectionRejected, QueryGateway, QuerySource

    schema = "release_" + uuid4().hex[:12]
    repo = scoped_semantic_repo
    user, owner, _ = _manager(auth_repo)
    _, manager, _ = _manager(auth_repo)
    store = RestrictedGrantStore(auth_repo)
    entry = _contacts(schema=schema, level="restricted")
    _publish(repo, entry)
    gateway = QueryGateway(
        owner.principal, store,
        lambda ctx: QuerySource(ctx.tenant_id, "source-a", repo, lambda: psycopg.connect(pg_dsn)),
    )
    with psycopg.connect(pg_dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("""
            CREATE VIEW {}.v_contacts AS
            SELECT 'sample@example.test'::text AS email, '777123456'::text AS phone,
                   'أحمد محمد'::text AS student_name, 25 AS amount, 'fixture-city'::text AS city
            FROM generate_series(1, 2)
        """).format(sql.Identifier(schema)))
    try:
        store.grant(manager.principal, user_id=user["user_id"], entry=entry.entry)
        result = gateway.execute(_CHECKED_SQL, 1)
        assert result.truncated
        assert result.rows == [{"metric": "s***@***", "extra": "*******56", "amount": 25}]
        derived = gateway.execute(
            "SELECT lower(email) AS label, student_name AS person FROM v_contacts", 10,
        )
        assert derived.rows == [{"label": "***", "person": "أ*** م***"}] * 2
        compound = gateway.execute(
            "WITH t AS (SELECT email FROM v_contacts) SELECT * FROM t "
            "UNION ALL SELECT email FROM v_contacts", 3,
        )
        assert compound.rows == [{"email": "s***@***"}] * 3 and compound.truncated
        assert gateway.execute(
            "WITH t AS (SELECT amount FROM v_contacts) SELECT SUM(amount) AS total FROM t "
            "UNION SELECT amount FROM v_contacts ORDER BY total", 1,
        ).rows == [{"total": 25}]
        with pytest.raises(ProjectionRejected):
            gateway.execute("SELECT amount FROM public.v_contacts", 10)
        store.revoke(
            manager.principal, user_id=user["user_id"],
            policy=ResourcePolicy.from_entry(entry.entry),
        )
        with pytest.raises(PermissionError):
            gateway.execute(_CHECKED_SQL, 1)
    finally:
        with psycopg.connect(pg_dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def _approved_org():
    return {
        "id": "tenant-a", "tenant_id": "tenant-a", "status": "active",
        "data_sources": [{"id": "source-a", "name": "Synthetic", "read_only": True}],
        "physical_catalog": [{
            "name": "v_contacts", "schema": "public", "source_id": "source-a",
            "object_type": "view", "object_ref": "source-a::public.v_contacts",
            "schema_qualified_name": "public.v_contacts", "dependencies": [],
            "columns": [
                {"name": "email", "data_type": "text",
                 "categorical_values": ["legacy@example.test"]},
                {"name": "amount", "data_type": "integer"},
            ],
        }],
        "concepts": [{
            "physical_ref": "source-a::public.v_contacts", "status": "approved",
            "classification": "masked", "name_ar": "تواصل",
        }],
    }


def test_scoped_legacy_reindex_preview_repeat_and_reader_probe(scoped_semantic_repo):
    from types import SimpleNamespace

    from app.services.audit.models import AuditFilters
    from app.services.auth.security.gateway import QuerySource

    auth = InMemoryAuthRepository()
    _, actor, _ = _manager(auth)
    repo = scoped_semantic_repo
    scope = {"tenant_id": "tenant-a", "source_id": "source-a"}
    old = _relation("v_legacy")
    _publish(repo, old)
    separate = [
        {"tenant_id": "tenant-b", "source_id": "source-a"},
        {"tenant_id": "tenant-a", "source_id": "source-b"},
    ]
    for ids in separate:
        row = _relation("v_untouched", tenant=ids["tenant_id"], source=ids["source_id"])
        repo.apply_changes(**ids, upserts=[row], retire_ids=[])
    others = [repo.fetch_existing_states(**ids) for ids in separate]
    seen = []

    class Embedder:
        config_id = "fixture"

        def embed_texts(self, texts):
            seen.extend(texts)
            return [(1.0, 0.0, 0.0)] * len(texts)

    class Probe(_Reader):
        permitted = True

        def fetchone(self):
            return (self.permitted,)

        def fetchmany(self, size):
            pytest.fail("Maintenance must not fetch business rows")

    probe = Probe()
    probe.description = [SimpleNamespace(name=n) for n in ("email", "amount")]

    def resolver(context):
        return QuerySource(context.tenant_id, "source-a", repo, lambda: probe)

    service = AuthService(repository=auth)
    tools = service.source_maintenance(resolver=resolver)
    workflow = SimpleNamespace(get_organization=lambda key: _approved_org())
    preview = tools.reindex(actor.principal, workflow, embedder=Embedder())
    assert preview.retire == 1 and preview.rebuild > 0 and not preview.applied
    assert not seen and not probe.statements
    assert repo.fetch_existing_states(**scope)[old.entry.entry_id].indexing_state == "indexed"
    result = tools.reindex(actor.principal, workflow, embedder=Embedder(), apply=True)
    assert result.applied and result.rebuild == preview.rebuild and result.retire == 1
    assert repo.fetch_existing_states(**scope)[old.entry.entry_id].indexing_state == "retired"
    active = repo.list_active_views(**scope)
    assert [v.technical_name for v in active] == ["v_contacts"]
    assert "legacy@example.test" not in repr((seen, active))
    repeat = tools.reindex(actor.principal, workflow, embedder=Embedder(), apply=True)
    assert repeat.rebuild == repeat.retire == 0
    assert [repo.fetch_existing_states(**ids) for ids in separate] == others
    assert tools.check(actor.principal) == 1
    assert probe.statements[0] == "SET TRANSACTION READ ONLY"
    assert "LIMIT 0" in str(probe.statements[-1])
    probe.permitted = False
    with pytest.raises(PermissionError):
        tools.check(actor.principal)
    rows, _ = service.audit_service().read(actor.principal, AuditFilters())
    assert {(e.event_type, e.decision) for e in rows} == {
        ("catalog.preview", "allowed"), ("catalog.reindex", "allowed"),
        ("source.check", "allowed"), ("source.check", "denied"),
    }


def test_source_maintenance_refuses_untrusted_or_incomplete_inputs():
    from types import SimpleNamespace

    from app.services.auth.security.gateway import QuerySource
    from app.services.onboarding.indexing import InMemorySemanticRepository

    auth = InMemoryAuthRepository()
    _, actor, token = _manager(auth)
    _, viewer, _ = _manager(auth, role="viewer")
    service = AuthService(repository=auth)
    repo = InMemorySemanticRepository(dimensions=3)
    org = _approved_org()
    workflow = SimpleNamespace(get_organization=lambda key: org)

    def check_source(tenant="tenant-a", source="source-a"):
        def resolver(ctx):
            return QuerySource(tenant, source, repo, lambda: pytest.fail("Unexpected read"))

        return service.source_maintenance(resolver=resolver)

    tools = check_source()
    for rejected in (check_source(tenant="tenant-b"), check_source(source="static_v1")):
        with pytest.raises(PermissionError):
            rejected.reindex(actor.principal, workflow, apply=True)
    with pytest.raises(PermissionError):
        tools.reindex(viewer.principal, workflow, apply=True)
    for change in (
        {"status": "pending"}, {"tenant_id": "tenant-b"}, {"physical_catalog": []},
        {"schema_changes": [{"status": "pending"}]}, {"concepts": []},
    ):
        org = {**_approved_org(), **change}
        with pytest.raises(PermissionError):
            tools.reindex(actor.principal, workflow, apply=True)
    org = _approved_org()
    del org["physical_catalog"][0]["dependencies"]
    with pytest.raises(PermissionError):
        tools.reindex(actor.principal, workflow, apply=True)
    org = _approved_org()
    org["physical_catalog"][0]["object_ref"] = "source-b::public.v_contacts"
    org["concepts"][0]["physical_ref"] = "source-b::public.v_contacts"
    with pytest.raises(PermissionError):
        tools.reindex(actor.principal, workflow, apply=True)
    org = _approved_org()
    org["data_sources"][0]["read_only"] = False
    with pytest.raises(PermissionError):
        tools.reindex(actor.principal, workflow, apply=True)
    org = _approved_org()
    auth.revoke_session(token)
    with pytest.raises(PermissionError):
        tools.reindex(actor.principal, workflow, apply=True)
    assert not repo.snapshot_all()


@pytest.mark.parametrize("auth_repo", ["postgres"], indirect=True)
@pytest.mark.parametrize("scoped_semantic_repo", ["postgres"], indirect=True)
def test_live_university_reader_discovery_reindex_and_masking(
    auth_repo, scoped_semantic_repo, pg_dsn, monkeypatch,
):
    """Use the seeded university reader and a separate, isolated platform catalog."""
    import os

    import psycopg
    from psycopg.conninfo import make_conninfo

    from app.core.config import get_settings
    from app.services.audit.models import AuditFilters
    from app.services.auth.security.gateway import QueryGateway
    from app.services.onboarding.connectors import scan_source_metadata
    from app.services.onboarding.indexing import OfficialEmbeddingService
    from app.services.onboarding.persistence import InMemoryOnboardingStateRepository
    from app.services.onboarding.workflow import OnboardingWorkflowService

    if not (os.getenv("GITHUB_ACTIONS") == "true" or os.getenv("BAYAN_TEST_UNIVERSITY") == "1"):
        pytest.skip("Requires the seeded local university demo and its read-only account")

    source_id = "university-fixture"
    source = {
        "id": source_id, "name": "University demo", "engine": "postgresql",
        "database": "university", "host": "127.0.0.1", "port": 5433, "schema": "public",
        "username": "bayan_reader", "read_only": True,
    }
    reader_password = os.environ["ODOO_DB_PASSWORD"]
    reader = make_conninfo(
        dbname=source["database"], host=source["host"], port=source["port"],
        user=source["username"], password=reader_password, connect_timeout=3,
    )
    catalog = scan_source_metadata(source, reader_password)
    profile = next(row for row in catalog if row["name"] == "v_student_profile")
    dependencies = set(profile["dependencies"])
    assert dependencies == {
        "public.op_student", "public.res_partner", "public.op_course", "public.op_batch",
    }
    tested_names = dependencies | {profile["schema_qualified_name"]}
    objects = [row for row in catalog if row["schema_qualified_name"] in tested_names]
    assert len(objects) == len(tested_names)
    # These classifications belong only to the synthetic seed in this test.
    for row in objects:
        row["classification"] = "masked" if row is profile else "public"

    _, actor, _ = _manager(auth_repo)
    org = {
        "id": "university-fixture-org", "tenant_id": actor.tenant_id, "status": "active",
        "data_sources": [source], "physical_catalog": objects,
    }
    workflow = OnboardingWorkflowService(repository=InMemoryOnboardingStateRepository(
        {"organizations": {org["id"]: org}},
    ))
    with scoped_semantic_repo._connect() as conn:
        schema = conn.execute("SELECT current_schema()").fetchone()[0]
    cfg = get_settings()
    platform = make_conninfo(pg_dsn, options=f"-c search_path={schema},public")
    monkeypatch.setattr(cfg, "database_url", platform)
    monkeypatch.setattr(cfg, "embedding_dimensions", scoped_semantic_repo.dimensions)
    monkeypatch.setattr(cfg, "catalog_source", "semantic_v2")
    monkeypatch.setenv("BAYAN_QUERY_TENANT_ID", actor.tenant_id)
    monkeypatch.setenv("BAYAN_QUERY_SOURCE_ID", source_id)
    monkeypatch.setenv("BAYAN_QUERY_READER_DSN", reader)
    embedder = OfficialEmbeddingService(
        app_settings=cfg, embed_fn=lambda texts: [[1.0, 0.0, 0.0] for _ in texts],
    )
    service = AuthService(repository=auth_repo)
    maintenance = service.source_maintenance()
    args = {"organization_id": org["id"], "embedder": embedder}
    preview = maintenance.reindex(actor.principal, workflow, **args)
    assert preview.rebuild > 0 and not preview.applied
    applied = maintenance.reindex(actor.principal, workflow, apply=True, **args)
    assert applied.applied and applied.rebuild == preview.rebuild
    repeat = maintenance.reindex(actor.principal, workflow, **args)
    assert repeat.rebuild == repeat.retire == 0
    assert maintenance.check(actor.principal) == 1

    with psycopg.connect(reader) as conn:
        expected = conn.execute("SELECT count(*) FROM public.v_student_profile").fetchone()[0]
    assert expected > 400
    gateway = QueryGateway(actor.principal, service.restricted_grants())
    assert gateway.execute(
        "WITH cohort AS (SELECT student_id FROM v_student_profile) "
        "SELECT COUNT(*) AS n FROM cohort",
        1,
    ).rows == [{"n": expected}]
    rows = gateway.execute("SELECT email, phone FROM v_student_profile", 5)
    assert rows.truncated and len(rows.rows) == 5
    for column in ("email", "phone"):
        values = [row[column] for row in rows.rows if row[column] is not None]
        assert values and all("***" in value for value in values)
    events, _ = service.audit_service().read(actor.principal, AuditFilters(event_type="sql.query"))
    assert sorted((e.decision, e.rows_count) for e in events) == [("allowed", 1), ("allowed", 5)]
