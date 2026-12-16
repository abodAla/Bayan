"""Institutional member management use cases (UC-04, FR-02/04).

No tenant, role or permission is taken from an HTTP header/body as identity.
The repository revalidates the authenticated session inside its transaction.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable

from app.services.auth.authorization import AuthorizationEngine
from app.services.auth.member_repository import MemberRecord, TenantMemberRepository
from app.services.auth.passwords import hash_password, validate_password_policy
from app.services.auth.repository import (
    DEFAULT_TENANT_ID,
    InMemoryAuthRepository,
    PostgresAuthRepository,
)
from app.services.auth.tenant_scope import TenantContext
from app.services.onboarding.governance.identity import Principal


class MemberNotFoundError(LookupError):
    """Identical result for an unknown member and a member in another tenant."""


class CatalogScopeUnavailable(RuntimeError):
    """The authoritative grant catalog cannot be checked safely."""


_ELIGIBLE_CLASSIFICATIONS = frozenset({"public", "masked", "restricted"})


def validate_catalog_grants(tenant_id: str, views: tuple[str, ...]) -> None:
    """Require exact, unambiguous view names from this tenant's active catalog.

    The general SQL catalog intentionally falls back to demo views on errors.
    Never use that fallback to authorize grants for an institutional tenant.
    A static demo catalog is usable only in explicitly configured demo mode.
    This validates membership grants, not the later data-tier enforcement.
    """
    if not views:
        return
    from app.core.config import get_settings

    try:
        cfg = get_settings()
        source = str(cfg.catalog_source).strip().lower()
        if source == "static_v1":
            if tenant_id != DEFAULT_TENANT_ID or tenant_id != cfg.catalog_tenant_id:
                raise CatalogScopeUnavailable("Static demo catalog is not tenant authority")
            from app.agents.sql_catalog import get_catalog

            names = Counter(entry.view for entry in get_catalog(tenant_id=tenant_id))
        elif source in {"auto", "semantic_v2"}:
            from app.services.onboarding.indexing import PgVectorSemanticRepository

            entries = PgVectorSemanticRepository().list_active_views(
                tenant_id=tenant_id,
                allowed_views=views,
                allowed_classifications=tuple(sorted(_ELIGIBLE_CLASSIFICATIONS)),
            )
            names = Counter(
                entry.technical_name for entry in entries
                if entry.tenant_id == tenant_id
                and entry.entry_type == "view"
                and entry.indexing_state == "indexed"
                and entry.classification.lower() in _ELIGIBLE_CLASSIFICATIONS
            )
        else:
            raise CatalogScopeUnavailable("Unknown catalog configuration")
    except CatalogScopeUnavailable:
        raise
    except Exception as exc:
        raise CatalogScopeUnavailable("Authoritative catalog unavailable") from exc
    if any(names[view] != 1 for view in views):
        raise ValueError("One or more view grants are unavailable or ambiguous")


class MemberService:
    def __init__(
        self,
        repository: PostgresAuthRepository | InMemoryAuthRepository,
        *,
        grant_validator: Callable[[str, tuple[str, ...]], None] | None = None,
    ):
        self._engine = AuthorizationEngine()
        self._members = TenantMemberRepository(
            repository, grant_validator=grant_validator or validate_catalog_grants,
        )

    def _context(self, principal: Principal | None) -> TenantContext:
        context = self._engine.require_identity(principal)
        return self._engine.require_member_access(context.principal, context.tenant_id)

    def list_members(
        self, principal: Principal | None, *, limit: int = 50, offset: int = 0,
    ) -> list[MemberRecord]:
        return self._members.list_members(self._context(principal), limit=limit, offset=offset)

    def create_member(
        self, principal: Principal | None, *, email: str, display_name: str,
        password: str, role: str, allowed_views: tuple[str, ...],
    ) -> MemberRecord:
        context = self._context(principal)
        self._engine.require_role_assignment(context, role)
        validate_password_policy(password)
        return self._members.create_member(
            context, email=email, display_name=display_name.strip(),
            password_hash=hash_password(password), role=role, allowed_views=allowed_views,
        )

    def update_member(
        self, principal: Principal | None, user_id: str, *, role: str | None = None,
        allowed_views: tuple[str, ...] | None = None, is_active: bool | None = None,
    ) -> MemberRecord:
        context = self._context(principal)
        if role is None and allowed_views is None and is_active is None:
            raise ValueError("Empty member update")
        changed = self._members.update_member(
            context, user_id, role=role, allowed_views=allowed_views, is_active=is_active,
        )
        if changed is None:
            raise MemberNotFoundError("Member not found")
        return changed
