"""Explicit deployment-operator setup of the first institutional owner.

Not an API, not invoked during startup, and never an automatic promotion.
Run only after confirming the exact existing platform_admin account and tenant:

    python -m app.services.auth.bootstrap_owner --tenant-id T --user-id U --confirm

The process requires the trusted platform database credentials. It refuses
existing institutional managers, inactive accounts and technical role mixtures.
"""

from __future__ import annotations

import argparse
import sys

from app.services.auth.repository import PostgresAuthRepository, _valid_identity_id


class OwnerBootstrapError(ValueError):
    """Operator must review the existing institutional role assignments."""


def provision_first_owner(
    repository: PostgresAuthRepository, *, tenant_id: str, user_id: str,
) -> str:
    if not isinstance(repository, PostgresAuthRepository) or not (
        _valid_identity_id(tenant_id) and _valid_identity_id(user_id)
    ):
        raise OwnerBootstrapError("Invalid bootstrap target")
    repository.ensure_schema()
    with repository._connect() as conn, conn.cursor() as cur:
        # Same tenant lock as the ordinary member management write path.
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            ("bayan:members:" + tenant_id,),
        )
        cur.execute(
            """
            SELECT 1 FROM bay_memberships
            WHERE tenant_id = %s AND roles ?| ARRAY['owner', 'admin']
            LIMIT 1
            """,
            (tenant_id,),
        )
        if cur.fetchone() is not None:
            raise OwnerBootstrapError("Institutional manager already exists")
        cur.execute(
            """
            SELECT m.membership_id, m.roles
            FROM bay_memberships m JOIN bay_users u ON u.user_id = m.user_id
            WHERE m.tenant_id = %s AND m.user_id = %s AND m.is_active AND u.is_active
            FOR UPDATE OF m FOR SHARE OF u
            """,
            (tenant_id, user_id),
        )
        rows = cur.fetchall()
        if len(rows) != 1 or rows[0][1] != ["platform_admin"]:
            raise OwnerBootstrapError("No exact active bootstrap account")
        membership_id = rows[0][0]
        cur.execute(
            """
            UPDATE bay_memberships SET roles = '["owner"]'::jsonb, allowed_views = '[]'::jsonb
            WHERE tenant_id = %s AND user_id = %s AND membership_id = %s
            """,
            (tenant_id, user_id, membership_id),
        )
        if cur.rowcount != 1:
            raise OwnerBootstrapError("Bootstrap target changed")
        cur.execute(
            """
            UPDATE bay_sessions SET revoked_at = NOW()
            WHERE tenant_id = %s AND user_id = %s AND membership_id = %s
              AND revoked_at IS NULL
            """,
            (tenant_id, user_id, membership_id),
        )
        return membership_id


def main(argv: list[str] | None = None) -> int:
    from app.core.config import get_settings

    parser = argparse.ArgumentParser(description="Explicitly provision the first tenant owner.")
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--confirm", required=True, action="store_true")
    args = parser.parse_args(argv)
    try:
        repository = PostgresAuthRepository(database_url=get_settings().database_url)
        provision_first_owner(repository, tenant_id=args.tenant_id, user_id=args.user_id)
    except Exception:
        # Do not expose connection strings, account data or database diagnostics.
        print("Owner bootstrap refused or unavailable. Review the target and DB.", file=sys.stderr)
        return 1
    print("First institutional owner provisioned. Sign in again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
