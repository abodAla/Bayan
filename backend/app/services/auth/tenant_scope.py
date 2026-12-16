"""Immutable request-scoped tenant context derived from a trusted Principal.

Only use a Principal supplied by the authentication middleware/service. This
context checks structural integrity and scope; it does not authenticate tokens.
Never construct it from a request body, headers, LLM output or a default tenant.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.services.onboarding.governance.identity import AuthorizationError, Principal


def _valid_identifier(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value == value.strip()
        and value.isprintable()
    )


@dataclass(frozen=True)
class TenantContext:
    """Internal immutable view of the identity contract; never serialized to an LLM."""

    principal: Principal = field(repr=False)

    def __post_init__(self) -> None:
        principal = self.principal
        if not isinstance(principal, Principal) or not all(
            _valid_identifier(value) for value in (
                principal.user_id, principal.tenant_id,
                principal.membership_id, principal.session_id,
            )
        ):
            raise AuthorizationError("identity_required", "هوية المستخدم الموثقة مطلوبة.")
        if (
            not isinstance(principal.roles, frozenset)
            or not principal.roles
            or not all(_valid_identifier(role) for role in principal.roles)
            or not isinstance(principal.permissions, frozenset)
            or not all(_valid_identifier(p) for p in principal.permissions)
            or not isinstance(principal.allowed_views, tuple)
            or not all(_valid_identifier(view) for view in principal.allowed_views)
        ):
            raise AuthorizationError("identity_required", "نطاق الهوية غير صالح.")

    @classmethod
    def from_principal(cls, principal: Principal | None) -> TenantContext:
        if not isinstance(principal, Principal):
            raise AuthorizationError("identity_required", "هوية المستخدم الموثقة مطلوبة.")
        return cls(principal=principal)

    @property
    def tenant_id(self) -> str:
        return self.principal.tenant_id

    @property
    def user_id(self) -> str:
        return self.principal.user_id

    @property
    def membership_id(self) -> str:
        return self.principal.membership_id

    @property
    def session_id(self) -> str:
        return self.principal.session_id

    @property
    def roles(self) -> frozenset[str]:
        return self.principal.roles

    @property
    def permissions(self) -> frozenset[str]:
        return self.principal.permissions

    @property
    def allowed_views(self) -> tuple[str, ...]:
        return self.principal.allowed_views

    def require_tenant(self, tenant_id: str) -> None:
        """A resource's authoritative tenant must exactly match the session."""
        if not _valid_identifier(tenant_id) or tenant_id != self.tenant_id:
            raise AuthorizationError(
                "tenant_access_denied",
                "لا تملك الهوية صلاحية الوصول إلى نطاق هذه المؤسسة.",
            )
