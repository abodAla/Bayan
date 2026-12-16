"""مستودع بيانات المصادقة الحقيقي — مستخدمون وعضويات وجلسات في قاعدة المنصة.

ثلاثة جداول في قاعدة بيانات المنصة (DATABASE_URL) فقط — لا تلمس قواعد العملاء:
  bay_users        حسابات الدخول (بريد + تجزئة PBKDF2)
  bay_memberships  ربط المستخدم بنطاق مستأجر وأدواره
  bay_sessions     جلسات حقيقية قابلة للإبطال — التوكن يُخزن مُلبَّداً (SHA-256)

نفس النمط المعتمد في مستودع حالة التهيئة: psycopg كسول + DDL مرة واحدة +
مهلة اتصال قصيرة. الجلسات قابلة للإبطال عمداً بدل JWT (قصة حوكمة أقوى:
تسجيل الخروج وإدارة الجلسات فوريان فعلياً).
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import uuid
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Protocol
from urllib.parse import urlparse

DEFAULT_TENANT_ID = "university-demo"
TOKEN_BYTES = 32


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _valid_session_token(token: str) -> bool:
    """Reject malformed credentials before hashing or accessing storage."""
    return (
        isinstance(token, str)
        and 0 < len(token) <= 128
        and token.isascii()
        and all(c.isalnum() or c in "-_" for c in token)
    )


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def generate_session_token() -> str:
    """توكن عشوائي 256-bit يُعاد للمستخدم مرة واحدة ويُخزن مُلبَّداً فقط."""
    return secrets.token_urlsafe(TOKEN_BYTES)


class SessionBindingError(ValueError):
    """No unambiguous active membership for the requested session."""


class AuthSchemaConflictError(RuntimeError):
    """Legacy duplicates require explicit remediation, never automatic deletion."""


def _valid_identity_id(value: Any) -> bool:
    return (
        isinstance(value, str) and bool(value) and value == value.strip()
        and value.isprintable()
    )


class AuthRepository(Protocol):
    """منفذ تخزين المصادقة — يسمح بإبدال Postgres بذاكرة في الاختبارات."""

    def ensure_schema(self) -> None: ...

    def count_users(self) -> int: ...

    def find_user_by_email(self, email: str) -> Optional[dict[str, Any]]: ...

    def find_user_by_id(self, user_id: str) -> Optional[dict[str, Any]]: ...

    def create_user(
        self, *, email: str, password_hash: str, display_name: str, tenant_id: str
    ) -> dict[str, Any]: ...

    def update_password(self, user_id: str, password_hash: str) -> None: ...

    def create_session(
        self, *, user_id: str, tenant_id: str, ttl_minutes: int,
        membership_id: str | None = None,
    ) -> dict[str, Any]: ...

    def find_valid_session(self, token: str) -> Optional[dict[str, Any]]: ...

    def touch_session(self, session_id: str) -> None: ...

    def revoke_session(self, token: str) -> bool: ...

    def revoke_user_sessions(self, user_id: str, *, keep_session_id: str = "") -> int: ...


_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS bay_users (
    user_id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS bay_memberships (
    membership_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    roles JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- فتحة الأدوار RBAC (توصية الفصل الثامن): مشاهد العضو المسموحة حصراً
ALTER TABLE bay_memberships
    ADD COLUMN IF NOT EXISTS allowed_views JSONB NOT NULL DEFAULT '[]'::jsonb;
CREATE INDEX IF NOT EXISTS idx_bay_memberships_user ON bay_memberships (user_id);
CREATE TABLE IF NOT EXISTS bay_sessions (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMPTZ
);
-- Additive migration: old unbound sessions are intentionally not trusted.
ALTER TABLE bay_sessions ADD COLUMN IF NOT EXISTS membership_id TEXT;
CREATE INDEX IF NOT EXISTS idx_bay_sessions_token ON bay_sessions (token_hash);
"""

# New writes are constrained; NOT VALID foreign keys/checks preserve legacy rows.
# Unique indexes cannot be installed over duplicates: fail the migration
# atomically and require an explicit, backed-up administrator remediation.
_AUTH_INTEGRITY_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS uq_bay_memberships_tenant_user
    ON bay_memberships (tenant_id, user_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_bay_memberships_binding
    ON bay_memberships (membership_id, user_id, tenant_id);
CREATE TABLE IF NOT EXISTS bay_restricted_view_grants (
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    membership_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    schema_name TEXT NOT NULL,
    view_name TEXT NOT NULL,
    metadata_fingerprint TEXT NOT NULL,
    PRIMARY KEY (tenant_id, membership_id, source_id, schema_name, view_name),
    FOREIGN KEY (membership_id, user_id, tenant_id)
        REFERENCES bay_memberships (membership_id, user_id, tenant_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_bay_users_email_lower ON bay_users (lower(email));
CREATE INDEX IF NOT EXISTS idx_bay_memberships_tenant_active
    ON bay_memberships (tenant_id, is_active, user_id);
CREATE INDEX IF NOT EXISTS idx_bay_sessions_member_active
    ON bay_sessions (tenant_id, user_id, membership_id) WHERE revoked_at IS NULL;

DO $auth_integrity$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'bay_memberships'::regclass AND conname = 'fk_bay_member_user'
    ) THEN
        ALTER TABLE bay_memberships ADD CONSTRAINT fk_bay_member_user
            FOREIGN KEY (user_id) REFERENCES bay_users (user_id) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'bay_memberships'::regclass AND conname = 'ck_bay_member_shape'
    ) THEN
        ALTER TABLE bay_memberships ADD CONSTRAINT ck_bay_member_shape CHECK (
            tenant_id <> '' AND tenant_id = btrim(tenant_id)
            AND tenant_id !~ '[[:cntrl:]]'
            AND membership_id <> '' AND membership_id = btrim(membership_id)
            AND membership_id !~ '[[:cntrl:]]'
            AND jsonb_typeof(roles) = 'array'
            AND jsonb_typeof(allowed_views) = 'array'
        ) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'bay_sessions'::regclass AND conname = 'fk_bay_session_user'
    ) THEN
        ALTER TABLE bay_sessions ADD CONSTRAINT fk_bay_session_user
            FOREIGN KEY (user_id) REFERENCES bay_users (user_id) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'bay_sessions'::regclass AND conname = 'fk_bay_session_binding'
    ) THEN
        -- NULL membership_id is reserved for legacy unbound sessions.
        -- The auth service rejects all such sessions; non-NULL binds exactly.
        ALTER TABLE bay_sessions ADD CONSTRAINT fk_bay_session_binding
            FOREIGN KEY (membership_id, user_id, tenant_id)
            REFERENCES bay_memberships (membership_id, user_id, tenant_id) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'bay_sessions'::regclass AND conname = 'ck_bay_session_scope'
    ) THEN
        ALTER TABLE bay_sessions ADD CONSTRAINT ck_bay_session_scope CHECK (
            tenant_id <> '' AND tenant_id = btrim(tenant_id)
            AND tenant_id !~ '[[:cntrl:]]'
            AND (
                membership_id IS NULL OR (
                    membership_id <> '' AND membership_id = btrim(membership_id)
                    AND membership_id !~ '[[:cntrl:]]'
                )
            )
        ) NOT VALID;
    END IF;
END;
$auth_integrity$;
"""


# جدول الأدوار المؤسسية — يُزرع مرة واحدة (idempotent) من تعريفات roles.py
_ROLES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS bay_roles (
    role_key TEXT PRIMARY KEY,
    label_ar TEXT NOT NULL,
    description_ar TEXT NOT NULL,
    permissions JSONB NOT NULL,
    is_system BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


class PostgresAuthRepository:
    """مستودع PostgreSQL الرسمي للمصادقة — جداول متوافقة مع نفس نمط التهيئة."""

    def __init__(
        self,
        *,
        database_url: str,
        connect_fn: Optional[Callable[..., Any]] = None,
    ):
        if not str(database_url or "").strip():
            raise ValueError("database_url مطلوب لمستودع المصادقة الرسمي.")
        parsed = urlparse(database_url)
        if parsed.scheme.split("+")[0] not in {"postgres", "postgresql"}:
            raise ValueError("مستودع المصادقة يتطلب رابط PostgreSQL صالحاً في DATABASE_URL.")
        self._database_url = database_url
        self._connect_fn = connect_fn
        self._schema_ready = False
        self._lock = threading.RLock()

    def _connect(self):
        if self._connect_fn is not None:
            return self._connect_fn(self._database_url)
        import psycopg

        return psycopg.connect(self._database_url, connect_timeout=5)

    def ensure_schema(self) -> None:
        with self._lock:
            if self._schema_ready:
                return
            from app.services.audit.repository import AUDIT_SCHEMA
            from app.services.auth.roles import ROLE_DEFINITIONS

            with self._connect() as conn:
                with conn.cursor() as cur:
                    # Multiple application workers may initialize the same schema.
                    cur.execute(
                        "SELECT pg_advisory_xact_lock("
                        "hashtextextended('bayan:auth-schema:' || current_schema(), 0))"
                    )
                    cur.execute(_CREATE_SQL)
                    try:
                        cur.execute(_AUTH_INTEGRITY_SQL)
                    except Exception as exc:
                        from psycopg.errors import UniqueViolation

                        if isinstance(exc, UniqueViolation):
                            raise AuthSchemaConflictError(
                                "Auth schema has duplicate memberships or email identities; "
                                "review and remediate the existing records before migration."
                            ) from exc
                        raise
                    cur.execute(_ROLES_TABLE_SQL)
                    cur.execute(AUDIT_SCHEMA)
                    # زرع الأدوار النظامية (idempotent) — التعريف البرمجي مصدر الحقيقة
                    for role_key, definition in ROLE_DEFINITIONS.items():
                        cur.execute(
                            """
                            INSERT INTO bay_roles
                                (role_key, label_ar, description_ar, permissions)
                            VALUES (%s, %s, %s, %s::jsonb)
                            ON CONFLICT (role_key) DO UPDATE
                                SET label_ar = EXCLUDED.label_ar,
                                    description_ar = EXCLUDED.description_ar,
                                    permissions = EXCLUDED.permissions
                            """,
                            (
                                role_key,
                                definition["label_ar"],
                                definition["description_ar"],
                                __import__("json").dumps(
                                    definition["permissions"], ensure_ascii=False
                                ),
                            ),
                        )
                conn.commit()
            self._schema_ready = True

    def count_users(self) -> int:
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM bay_users")
                return int(cur.fetchone()[0])

    def find_user_by_email(self, email: str) -> Optional[dict[str, Any]]:
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.user_id, u.email, u.display_name, u.password_hash,
                           u.is_active, m.membership_id, m.tenant_id, m.roles,
                           m.allowed_views
                    FROM bay_users u
                    JOIN bay_memberships m
                        ON m.user_id = u.user_id AND m.is_active
                    WHERE lower(u.email) = lower(%s)
                    LIMIT 2
                    """,
                    (email,),
                )
                rows = cur.fetchall()
        # Login has no tenant selector yet. Never guess between memberships.
        if len(rows) != 1:
            return None
        row = rows[0]
        return {
            "user_id": row[0],
            "email": row[1],
            "display_name": row[2],
            "password_hash": row[3],
            "is_active": row[4],
            "membership_id": row[5],
            "tenant_id": row[6],
            "roles": row[7],
            "allowed_views": row[8],
        }

    def find_user_by_id(self, user_id: str) -> Optional[dict[str, Any]]:
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.user_id, u.email, u.display_name, u.password_hash,
                           u.is_active, m.membership_id, m.tenant_id, m.roles,
                           m.allowed_views
                    FROM bay_users u
                    JOIN bay_memberships m
                        ON m.user_id = u.user_id AND m.is_active
                    WHERE u.user_id = %s
                    LIMIT 2
                    """,
                    (user_id,),
                )
                rows = cur.fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        return {
            "user_id": row[0],
            "email": row[1],
            "display_name": row[2],
            "password_hash": row[3],
            "is_active": row[4],
            "membership_id": row[5],
            "tenant_id": row[6],
            "roles": row[7],
            "allowed_views": row[8],
        }

    def create_user(
        self, *, email: str, password_hash: str, display_name: str, tenant_id: str
    ) -> dict[str, Any]:
        if not _valid_identity_id(tenant_id):
            raise SessionBindingError("Invalid tenant identity")
        self.ensure_schema()
        user_id = f"usr_{uuid.uuid4().hex}"
        membership_id = f"mem_{uuid.uuid4().hex}"
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO bay_users (user_id, email, display_name, password_hash)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (user_id, email, display_name, password_hash),
                )
                cur.execute(
                    """
                    INSERT INTO bay_memberships (membership_id, user_id, tenant_id, roles)
                    VALUES (%s, %s, %s, %s::jsonb)
                    """,
                    (membership_id, user_id, tenant_id, '["platform_admin"]'),
                )
            conn.commit()
        return {
            "user_id": user_id,
            "email": email,
            "display_name": display_name,
            "membership_id": membership_id,
            "tenant_id": tenant_id,
            "roles": ["platform_admin"],
        }

    def update_password(self, user_id: str, password_hash: str) -> None:
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE bay_users
                    SET password_hash = %s, updated_at = NOW()
                    WHERE user_id = %s
                    """,
                    (password_hash, user_id),
                )
            conn.commit()

    def create_session(
        self, *, user_id: str, tenant_id: str, ttl_minutes: int,
        membership_id: str | None = None,
    ) -> dict[str, Any]:
        if not _valid_identity_id(user_id) or not _valid_identity_id(tenant_id):
            raise SessionBindingError("Invalid session scope")
        if membership_id is not None and not _valid_identity_id(membership_id):
            raise SessionBindingError("Invalid membership")
        self.ensure_schema()
        session_id = f"ses_{uuid.uuid4().hex}"
        token = generate_session_token()
        expires_at = _utcnow() + timedelta(minutes=max(1, int(ttl_minutes)))
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO bay_sessions
                        (session_id, user_id, token_hash, tenant_id, expires_at, membership_id)
                    SELECT %s, u.user_id, %s, m.tenant_id, %s, m.membership_id
                    FROM bay_users u
                    JOIN bay_memberships m ON m.user_id = u.user_id
                    WHERE u.user_id = %s AND u.is_active AND m.is_active
                      AND m.tenant_id = %s AND btrim(m.membership_id) <> ''
                      AND (%s::text IS NULL OR m.membership_id = %s)
                      AND NOT EXISTS (
                          SELECT 1 FROM bay_memberships other
                          WHERE other.user_id = m.user_id AND other.tenant_id = m.tenant_id
                            AND other.is_active AND other.membership_id <> m.membership_id
                      )
                    FOR SHARE OF u, m
                    RETURNING membership_id
                    """,
                    (
                        session_id, _token_hash(token), expires_at, user_id, tenant_id,
                        membership_id, membership_id,
                    ),
                )
                rows = cur.fetchall()
                if len(rows) != 1:
                    raise SessionBindingError("No unique active membership")
            conn.commit()
        return {
            "session_id": session_id, "token": token, "expires_at": expires_at,
            "membership_id": rows[0][0],
        }

    def find_valid_session(self, token: str) -> Optional[dict[str, Any]]:
        if not _valid_session_token(token):
            return None
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT s.session_id, s.user_id, s.tenant_id, s.expires_at,
                           u.email, u.display_name, u.is_active,
                           m.membership_id, m.roles, m.allowed_views
                    FROM bay_sessions s
                    JOIN bay_users u ON u.user_id = s.user_id
                    JOIN bay_memberships m
                        ON m.membership_id = s.membership_id
                        AND m.user_id = s.user_id AND m.tenant_id = s.tenant_id
                        AND m.is_active
                    WHERE s.token_hash = %s AND s.revoked_at IS NULL
                      AND s.expires_at > NOW() AND u.is_active
                      AND btrim(s.tenant_id) <> '' AND btrim(s.membership_id) <> ''
                      AND NOT EXISTS (
                          SELECT 1 FROM bay_memberships other
                          WHERE other.user_id = m.user_id AND other.tenant_id = m.tenant_id
                            AND other.is_active AND other.membership_id <> m.membership_id
                      )
                    """,
                    (_token_hash(token),),
                )
                row = cur.fetchone()
        if row is None:
            return None
        expires_at = row[3]
        if row[6] is not True or expires_at is None or _utcnow() >= expires_at:
            return None
        return {
            "session_id": row[0],
            "user_id": row[1],
            "tenant_id": row[2],
            "expires_at": expires_at,
            "email": row[4],
            "display_name": row[5] or "",
            "membership_id": row[7],
            "roles": row[8],
            "allowed_views": row[9],
        }

    def touch_session(self, session_id: str) -> None:
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE bay_sessions SET last_seen_at = NOW()
                    WHERE session_id = %s AND revoked_at IS NULL AND expires_at > NOW()
                    """,
                    (session_id,),
                )
            conn.commit()

    def revoke_session(self, token: str) -> bool:
        if not _valid_session_token(token):
            return False
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE bay_sessions
                    SET revoked_at = NOW()
                    WHERE token_hash = %s AND revoked_at IS NULL
                    """,
                    (_token_hash(token),),
                )
                revoked = cur.rowcount > 0
            conn.commit()
        return revoked

    def revoke_user_sessions(self, user_id: str, *, keep_session_id: str = "") -> int:
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE bay_sessions
                    SET revoked_at = NOW()
                    WHERE user_id = %s AND revoked_at IS NULL
                      AND (%s = '' OR session_id <> %s)
                    """,
                    (user_id, keep_session_id, keep_session_id),
                )
                count = cur.rowcount
            conn.commit()
        return count


class InMemoryAuthRepository:
    """مستودع ذاكرة للاختبارات المعزولة — نفس عقد Postgres تماماً."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._users: dict[str, dict[str, Any]] = {}
        self._memberships: dict[str, dict[str, Any]] = {}
        # (tenant, user, membership) -> (source, schema, view) -> approved structure.
        self._restricted_grants: dict[tuple[str, str, str], dict[tuple[str, str, str], str]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        self._audit_logs: list = []

    def ensure_schema(self) -> None:
        return None

    def count_users(self) -> int:
        with self._lock:
            return len(self._users)

    def _active_memberships(self, user_id: str, tenant_id: str | None = None):
        return [
            membership for membership in self._memberships.values()
            if membership.get("user_id") == user_id
            and membership.get("is_active") is True
            and (tenant_id is None or membership.get("tenant_id") == tenant_id)
        ]

    def _user_with_membership(self, user: dict[str, Any]) -> Optional[dict[str, Any]]:
        memberships = self._active_memberships(user["user_id"])
        if len(memberships) != 1:
            return None
        membership = memberships[0]
        return {
            **user,
            "membership_id": membership.get("membership_id"),
            "tenant_id": membership.get("tenant_id"),
            "roles": deepcopy(membership.get("roles")),
            "allowed_views": deepcopy(membership.get("allowed_views")),
        }

    def find_user_by_email(self, email: str) -> Optional[dict[str, Any]]:
        with self._lock:
            users = [u for u in self._users.values() if u["email"].lower() == email.lower()]
            return self._user_with_membership(users[0]) if len(users) == 1 else None

    def find_user_by_id(self, user_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            user = self._users.get(user_id)
            return self._user_with_membership(user) if user is not None else None

    def create_user(
        self, *, email: str, password_hash: str, display_name: str, tenant_id: str
    ) -> dict[str, Any]:
        if not _valid_identity_id(tenant_id):
            raise SessionBindingError("Invalid tenant identity")
        user_id = f"usr_{uuid.uuid4().hex}"
        membership_id = f"mem_{uuid.uuid4().hex}"
        with self._lock:
            if any(u["email"].lower() == email.lower() for u in self._users.values()):
                raise ValueError("Account already exists")
            self._users[user_id] = {
                "user_id": user_id,
                "email": email,
                "display_name": display_name,
                "password_hash": password_hash,
                "is_active": True,
            }
            self._memberships[user_id] = {
                "membership_id": membership_id,
                "user_id": user_id,
                "tenant_id": tenant_id,
                "roles": ["platform_admin"],
                "allowed_views": [],
                "is_active": True,
            }
        return {
            "user_id": user_id,
            "email": email,
            "display_name": display_name,
            "membership_id": membership_id,
            "tenant_id": tenant_id,
            "roles": ["platform_admin"],
        }

    def update_password(self, user_id: str, password_hash: str) -> None:
        with self._lock:
            self._users[user_id]["password_hash"] = password_hash

    def create_session(
        self, *, user_id: str, tenant_id: str, ttl_minutes: int,
        membership_id: str | None = None,
    ) -> dict[str, Any]:
        session_id = f"ses_{uuid.uuid4().hex}"
        token = generate_session_token()
        expires_at = _utcnow() + timedelta(minutes=max(1, int(ttl_minutes)))
        if not _valid_identity_id(user_id) or not _valid_identity_id(tenant_id):
            raise SessionBindingError("Invalid session scope")
        with self._lock:
            user = self._users.get(user_id, {})
            memberships = self._active_memberships(user_id, tenant_id)
            if user.get("is_active") is not True or len(memberships) != 1:
                raise SessionBindingError("No unique active membership")
            bound_id = memberships[0].get("membership_id")
            if not _valid_identity_id(bound_id) or (
                membership_id is not None and membership_id != bound_id
            ):
                raise SessionBindingError("Invalid membership")
            self._sessions[token] = {
                "session_id": session_id,
                "user_id": user_id,
                "tenant_id": tenant_id,
                "membership_id": bound_id,
                "expires_at": expires_at,
                "revoked": False,
            }
        return {
            "session_id": session_id, "token": token, "expires_at": expires_at,
            "membership_id": bound_id,
        }

    def find_valid_session(self, token: str) -> Optional[dict[str, Any]]:
        if not _valid_session_token(token):
            return None
        with self._lock:
            session = self._sessions.get(token)
            if session is None or session["revoked"]:
                return None
            if _utcnow() >= session["expires_at"]:
                return None
            user = self._users.get(session["user_id"], {})
            if user.get("is_active") is not True:
                return None
            if not _valid_identity_id(session.get("tenant_id")):
                return None
            memberships = self._active_memberships(session["user_id"], session["tenant_id"])
            if len(memberships) != 1:
                return None
            membership = memberships[0]
            if not _valid_identity_id(session.get("membership_id")) or (
                membership.get("membership_id") != session["membership_id"]
            ):
                return None
            return {
                "session_id": session["session_id"],
                "user_id": session["user_id"],
                "tenant_id": session["tenant_id"],
                "expires_at": session["expires_at"],
                "email": user.get("email", ""),
                "display_name": user.get("display_name", ""),
                "membership_id": membership["membership_id"],
                "roles": deepcopy(membership.get("roles")),
                "allowed_views": deepcopy(membership.get("allowed_views")),
            }

    def touch_session(self, session_id: str) -> None:
        return None

    def revoke_session(self, token: str) -> bool:
        if not _valid_session_token(token):
            return False
        with self._lock:
            session = self._sessions.get(token)
            if session is None or session["revoked"]:
                return False
            session["revoked"] = True
        return True

    def revoke_user_sessions(self, user_id: str, *, keep_session_id: str = "") -> int:
        count = 0
        with self._lock:
            for session in self._sessions.values():
                if (
                    session["user_id"] == user_id
                    and not session["revoked"]
                    and session["session_id"] != keep_session_id
                ):
                    session["revoked"] = True
                    count += 1
        return count
