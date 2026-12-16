"""Internal tenant-scoped member persistence for AK-02.

Only authenticated, server-created TenantContext objects may enter this layer.
The member service supplies a tenant-specific grant validator for public API
writes. Legacy bootstrap methods are separate.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter

from app.services.audit.repository import AuditRepository
from app.services.auth.authorization import AuthorizationEngine
from app.services.auth.passwords import DEFAULT_ITERATIONS
from app.services.auth.repository import (
    InMemoryAuthRepository,
    PostgresAuthRepository,
    SessionBindingError,
)
from app.services.auth.roles import ORG_ADMIN_ROLES, PERMISSION_MEMBERS_MANAGE
from app.services.auth.service import build_principal
from app.services.auth.tenant_scope import TenantContext
from app.services.onboarding.governance.identity import AuthorizationError

_MAX_VIEWS = 200


class MemberConflictError(ValueError):
    """Generic conflict, intentionally not revealing another tenant's account."""


class MemberIntegrityError(RuntimeError):
    """Stored member data is ambiguous or malformed."""


@dataclass(frozen=True)
class MemberRecord:
    user_id: str
    membership_id: str
    tenant_id: str
    email: str
    display_name: str
    roles: tuple[str, ...]
    allowed_views: tuple[str, ...]
    account_active: bool
    membership_active: bool

    @property
    def is_active(self) -> bool:
        return self.account_active and self.membership_active


def _text(value, *, limit=200):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and value == value.strip()
        and value.isprintable()
    )


def _stored_strings(value) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or any(not _text(v) for v in value):
        raise MemberIntegrityError("Invalid member metadata")
    return tuple(value)


def _views(value) -> tuple[str, ...]:
    if (
        not isinstance(value, (tuple, list))
        or len(value) > _MAX_VIEWS
        or any(not _text(v) for v in value)
    ):
        raise ValueError("Invalid view scope")
    return tuple(dict.fromkeys(value))


def _validate_password_hash(value: str) -> None:
    """Accept only an already hashed credential from a trusted service."""
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("Invalid password hash")
    try:
        algorithm, rounds, salt, digest = value.split("$")
        if (
            algorithm == "pbkdf2_sha256"
            and DEFAULT_ITERATIONS <= int(rounds) <= 2_000_000
            and 16 <= len(base64.b64decode(salt, validate=True)) <= 64
            and len(base64.b64decode(digest, validate=True)) == 32
        ):
            return
    except (ValueError, binascii.Error):
        pass
    raise ValueError("Invalid password hash")


_SELECT_MEMBERS = """
SELECT u.user_id, m.membership_id, m.tenant_id, u.email, u.display_name,
       m.roles, m.allowed_views, u.is_active, m.is_active
FROM bay_memberships m JOIN bay_users u ON u.user_id = m.user_id
WHERE m.tenant_id = %s
"""


def _from_row(row) -> MemberRecord:
    if not all(_text(row[i]) for i in (0, 1, 2)):
        raise MemberIntegrityError("Invalid member identity")
    return MemberRecord(
        user_id=row[0], membership_id=row[1], tenant_id=row[2],
        email=row[3], display_name=row[4],
        roles=_stored_strings(row[5]), allowed_views=_stored_strings(row[6]),
        account_active=row[7], membership_active=row[8],
    )


def _live_context(context: TenantContext, session: dict | None, permission: str) -> TenantContext:
    if session is None:
        raise AuthorizationError("identity_required", "الجلسة غير صالحة.")
    try:
        principal = build_principal(session)
    except SessionBindingError as exc:
        raise AuthorizationError("identity_required", "هوية الجلسة غير صالحة.") from exc
    live = AuthorizationEngine().require(principal, context.tenant_id, permission)
    if (
        live.user_id != context.user_id
        or live.membership_id != context.membership_id
        or live.session_id != context.session_id
        or live.roles != context.roles
        or live.allowed_views != context.allowed_views
        or live.permissions != context.permissions
    ):
        raise AuthorizationError("permission_denied", "تغير نطاق صلاحيات الجلسة.")
    if permission == PERMISSION_MEMBERS_MANAGE and (
        len(live.roles) != 1 or not live.roles.issubset(ORG_ADMIN_ROLES)
    ):
        raise AuthorizationError("permission_denied", "إدارة الأعضاء تتطلب دوراً إدارياً.")
    return live


class TenantMemberRepository:
    """Scoped CRUD for members; every mutation is atomic and tenant-qualified.

    Do not expose directly to clients. No global account edit/attach/reset path
    exists here. The caller must supply a verified request context.
    """

    def __init__(
        self, auth: PostgresAuthRepository | InMemoryAuthRepository,
        *, grant_validator: Callable[[str, tuple[str, ...]], None] | None = None,
    ):
        if not isinstance(auth, (PostgresAuthRepository, InMemoryAuthRepository)):
            raise TypeError("Unsupported auth repository")
        self._auth = auth
        self._audit = AuditRepository(auth)
        self._grant_validator = grant_validator

    @contextmanager
    def _transaction(
        self, context: TenantContext, *, write=False, permission=PERMISSION_MEMBERS_MANAGE,
    ):
        if not isinstance(context, TenantContext):
            raise AuthorizationError("identity_required", "هوية موثقة مطلوبة.")
        if write and permission != PERMISSION_MEMBERS_MANAGE:
            raise AuthorizationError("permission_denied", "إدارة الأعضاء تتطلب دوراً إدارياً.")
        AuthorizationEngine().require(context.principal, context.tenant_id, permission)
        auth = self._auth
        if isinstance(auth, InMemoryAuthRepository):
            with auth._lock:
                matches = [
                    token for token, session in auth._sessions.items()
                    if session.get("session_id") == context.session_id
                ]
                session = auth.find_valid_session(matches[0]) if len(matches) == 1 else None
                yield None, _live_context(context, session, permission)
            return
        auth.ensure_schema()
        with auth._connect() as conn, conn.cursor() as cur:
            if write:
                # Serialize member writes in each tenant across application workers.
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    ("bayan:members:" + context.tenant_id,),
                )
            cur.execute(
                """
                SELECT s.session_id, s.user_id, s.tenant_id, m.membership_id,
                       u.display_name, m.roles, m.allowed_views
                FROM bay_sessions s
                JOIN bay_users u ON u.user_id = s.user_id
                JOIN bay_memberships m ON m.membership_id = s.membership_id
                    AND m.user_id = s.user_id AND m.tenant_id = s.tenant_id
                WHERE s.session_id = %s AND s.user_id = %s AND s.tenant_id = %s
                    AND s.membership_id = %s AND s.revoked_at IS NULL
                    AND s.expires_at > clock_timestamp() AND u.is_active AND m.is_active
                    AND NOT EXISTS (
                        SELECT 1 FROM bay_memberships other
                        WHERE other.tenant_id = m.tenant_id AND other.user_id = m.user_id
                            AND other.is_active AND other.membership_id <> m.membership_id
                    )
                FOR SHARE OF s, u, m
                """,
                (context.session_id, context.user_id, context.tenant_id, context.membership_id),
            )
            row = cur.fetchone()
            session = None if row is None else dict(zip(
                ("session_id", "user_id", "tenant_id", "membership_id",
                 "display_name", "roles", "allowed_views"), row, strict=True,
            ))
            yield cur, _live_context(context, session, permission)

    def _memory_records(self, tenant_id: str) -> list[MemberRecord]:
        auth = self._auth
        records = []
        seen = set()
        for membership in auth._memberships.values():
            if membership.get("tenant_id") != tenant_id:
                continue
            user = auth._users.get(membership.get("user_id"))
            if user is None or user["user_id"] in seen:
                raise MemberIntegrityError("Ambiguous member record")
            seen.add(user["user_id"])
            records.append(_from_row((
                user["user_id"], membership["membership_id"], tenant_id,
                user["email"], user["display_name"], membership.get("roles"),
                membership.get("allowed_views"), user["is_active"], membership["is_active"],
            )))
        return sorted(records, key=lambda member: member.user_id)

    def _get(
        self, cur, tenant_id: str, user_id: str, *, write=False,
    ) -> MemberRecord | None:
        if cur is None:
            return next(
                (m for m in self._memory_records(tenant_id) if m.user_id == user_id), None,
            )
        cur.execute(
            _SELECT_MEMBERS + " AND m.user_id = %s LIMIT 2"
            + (" FOR UPDATE OF m FOR SHARE OF u" if write else ""),
            (tenant_id, user_id),
        )
        rows = cur.fetchall()
        if len(rows) > 1:
            raise MemberIntegrityError("Ambiguous member record")
        return _from_row(rows[0]) if rows else None

    def list_members(
        self, context: TenantContext, *, limit: int = 50, offset: int = 0,
    ) -> list[MemberRecord]:
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Invalid page size")
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("Invalid page offset")
        started = perf_counter()
        with self._transaction(context) as (cur, actor):
            if cur is None:
                page = self._memory_records(actor.tenant_id)[offset:offset + limit]
            else:
                cur.execute(
                    _SELECT_MEMBERS + " ORDER BY m.user_id LIMIT %s OFFSET %s",
                    (actor.tenant_id, limit, offset),
                )
                page = [_from_row(row) for row in cur.fetchall()]
            self._audit.record(
                actor, "member.list", "allowed", cursor=cur, rows_count=len(page), started=started,
            )
            return page

    def get_member(self, context: TenantContext, user_id: str) -> MemberRecord | None:
        if not _text(user_id):
            raise ValueError("Invalid user identifier")
        with self._transaction(context) as (cur, actor):
            return self._get(cur, actor.tenant_id, user_id)

    def create_member(
        self, context: TenantContext, *, email: str, display_name: str,
        password_hash: str, role: str, allowed_views: tuple[str, ...],
    ) -> MemberRecord:
        """Create a new account and one membership; never attach existing accounts."""
        if not isinstance(email, str):
            raise ValueError("Invalid email")
        email = email.strip().lower()
        if not _text(email, limit=160) or email.count("@") != 1 or any(
            c.isspace() for c in email
        ) or not all(email.split("@")):
            raise ValueError("Invalid email")
        if not _text(display_name):
            raise ValueError("Invalid display name")
        _validate_password_hash(password_hash)
        views = _views(allowed_views)
        user_id = "usr_" + uuid.uuid4().hex
        member_id = "mem_" + uuid.uuid4().hex
        started = perf_counter()
        with self._transaction(context, write=True) as (cur, actor):
            AuthorizationEngine().require_role_assignment(actor, role)
            if self._grant_validator is not None and views:
                self._grant_validator(actor.tenant_id, views)
            tenant = actor.tenant_id
            record = MemberRecord(
                user_id, member_id, tenant, email, display_name, (role,), views, True, True,
            )
            if cur is None:
                auth = self._auth
                if any(u["email"].lower() == email for u in auth._users.values()):
                    raise MemberConflictError("Account cannot be created")
                self._audit.record(
                    actor, "member.create", "allowed", target_user_id=user_id, started=started,
                )
                auth._users[user_id] = {
                    "user_id": user_id, "email": email, "display_name": display_name,
                    "password_hash": password_hash, "is_active": True,
                }
                auth._memberships[user_id] = {
                    "membership_id": member_id, "user_id": user_id, "tenant_id": tenant,
                    "roles": [role], "allowed_views": list(views), "is_active": True,
                }
            else:
                from psycopg.errors import UniqueViolation
                from psycopg.types.json import Jsonb

                try:
                    cur.execute(
                        """
                        INSERT INTO bay_users (user_id, email, display_name, password_hash)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (user_id, email, display_name, password_hash),
                    )
                    cur.execute(
                        """
                        INSERT INTO bay_memberships
                            (membership_id, user_id, tenant_id, roles, allowed_views)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (member_id, user_id, tenant, Jsonb([role]), Jsonb(list(views))),
                    )
                except UniqueViolation as exc:
                    raise MemberConflictError("Account cannot be created") from exc
                self._audit.record(
                    actor, "member.create", "allowed", cursor=cur,
                    target_user_id=user_id, started=started,
                )
            return record

    def update_member(
        self, context: TenantContext, user_id: str, *, role: str | None = None,
        allowed_views: tuple[str, ...] | None = None, is_active: bool | None = None,
    ) -> MemberRecord | None:
        """Update membership only; a missing/foreign member has the same result."""
        if not _text(user_id) or (is_active is not None and type(is_active) is not bool):
            raise ValueError("Invalid member update")
        views = None if allowed_views is None else _views(allowed_views)
        started = perf_counter()
        with self._transaction(context, write=True) as (cur, actor):
            current = self._get(cur, actor.tenant_id, user_id, write=True)
            if current is None:
                return None
            engine = AuthorizationEngine()
            engine.require_member_mutation(
                actor, user_id=current.user_id, roles=current.roles,
            )
            new_role = current.roles[0] if role is None else role
            engine.require_role_assignment(actor, new_role)
            new_views = current.allowed_views if views is None else views
            active = current.membership_active if is_active is None else is_active
            if ((new_role,), new_views, active) == (
                current.roles, current.allowed_views, current.membership_active,
            ):
                return current
            # Validate effective grants on activation or scope/role changes, not
            # on disable (a security operation must work without the catalog).
            if self._grant_validator is not None and new_views and (active or views is not None):
                self._grant_validator(actor.tenant_id, new_views)
            # Actor remains an active admin/owner, cannot mutate self, and tenant
            # writes are serialized. This preserves at least one administrator.
            # Never revive old Restricted approvals after reactivation or a role/scope edit.
            binding = (actor.tenant_id, user_id, current.membership_id)
            self._audit.record(
                actor, "member.update", "allowed", cursor=cur,
                target_user_id=current.user_id, started=started,
            )
            if cur is None:
                auth = self._auth
                auth._restricted_grants.pop(binding, None)
                for member in auth._memberships.values():
                    if (
                        member["tenant_id"] == actor.tenant_id
                        and member["user_id"] == user_id
                        and member["membership_id"] == current.membership_id
                    ):
                        member.update(
                            roles=[new_role], allowed_views=list(new_views), is_active=active,
                        )
                for session in auth._sessions.values():
                    if (
                        session.get("tenant_id") == actor.tenant_id
                        and session.get("user_id") == user_id
                        and session.get("membership_id") == current.membership_id
                    ):
                        session["revoked"] = True
            else:
                from psycopg.types.json import Jsonb

                cur.execute(
                    """
                    UPDATE bay_memberships
                    SET roles = %s, allowed_views = %s, is_active = %s
                    WHERE tenant_id = %s AND user_id = %s AND membership_id = %s
                    """,
                    (Jsonb([new_role]), Jsonb(list(new_views)), active,
                     actor.tenant_id, user_id, current.membership_id),
                )
                if cur.rowcount != 1:
                    raise MemberIntegrityError("Membership update conflict")
                cur.execute(
                    """
                    DELETE FROM bay_restricted_view_grants
                    WHERE tenant_id = %s AND user_id = %s AND membership_id = %s
                    """,
                    binding,
                )
                cur.execute(
                    """
                    UPDATE bay_sessions SET revoked_at = NOW()
                    WHERE tenant_id = %s AND user_id = %s AND membership_id = %s
                        AND revoked_at IS NULL
                    """,
                    (actor.tenant_id, user_id, current.membership_id),
                )
            return MemberRecord(
                current.user_id, current.membership_id, current.tenant_id,
                current.email, current.display_name, (new_role,), new_views,
                current.account_active, active,
            )
