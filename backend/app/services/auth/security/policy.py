"""Fail-closed data-tier decisions layered on the existing RBAC engine.

Both source_id and ResourcePolicy must come from server-selected resources and
trusted storage. The caller is responsible for authenticating the Principal,
binding the actual DB connection to that source, and enforcing the decision.
Only the authorized catalog can validate transitive dependencies.
"""

from __future__ import annotations

from app.services.auth.authorization import AuthorizationEngine
from app.services.auth.roles import ORG_ROLES, PERMISSION_CHAT_USE, resolve_allowed_views
from app.services.auth.tenant_scope import _valid_identifier
from app.services.onboarding.governance.identity import AuthorizationError, Principal
from app.services.onboarding.indexing.models import SemanticEntry

from .classification import FieldHandling, classify_entry_fields
from .grants import RestrictedAccess
from .models import DecisionReason, PolicyEffect, ResourcePolicy, SecurityDecision, SecurityTier


def _deny(reason: DecisionReason, tier: SecurityTier | None = None) -> SecurityDecision:
    return SecurityDecision(PolicyEffect.DENY, reason, tier)


class SecurityPolicyEngine:
    """Evaluate a single authoritative SQL resource against the authenticated scope."""

    def __init__(self, *, access: RestrictedAccess | None = None) -> None:
        self._authorization = AuthorizationEngine()
        self._access = access

    def evaluate(
        self, principal: Principal | None, *, source_id: str, policy: ResourcePolicy,
    ) -> SecurityDecision:
        """A single declaration cannot authorize unresolved upstream relations."""
        result = self._evaluate_direct(principal, source_id=source_id, policy=policy)
        if result.allows_raw and policy.dependencies != ():
            return _deny(DecisionReason.DEPENDENCY_DENIED, policy.tier)
        return result

    def _evaluate_direct(
        self, principal: Principal | None, *, source_id: str, policy: ResourcePolicy,
    ) -> SecurityDecision:
        try:
            context = self._authorization.require_identity(principal)
            if len(context.roles) != 1 or not context.roles.issubset(ORG_ROLES):
                return _deny(DecisionReason.PERMISSION_DENIED)
            self._authorization.require(
                context.principal, context.tenant_id, PERMISSION_CHAT_USE,
            )
        except AuthorizationError as exc:
            reason = (
                DecisionReason.IDENTITY_REQUIRED
                if exc.code == "identity_required" else DecisionReason.PERMISSION_DENIED
            )
            return _deny(reason)

        if not isinstance(policy, ResourcePolicy):
            return _deny(DecisionReason.INVALID_POLICY)
        if policy.tenant_id != context.tenant_id:
            return _deny(DecisionReason.TENANT_DENIED)
        if not _valid_identifier(source_id) or source_id != policy.source_id:
            return _deny(DecisionReason.SOURCE_DENIED)

        tier = policy.tier
        if tier is SecurityTier.BLACKLIST:
            return _deny(DecisionReason.BLACKLIST_DENIED, tier)
        if policy.resource_type != "view":
            return _deny(DecisionReason.RESOURCE_DENIED, tier)
        granted = resolve_allowed_views(context.roles, context.allowed_views)
        if granted is not None and policy.resource_name not in granted:
            return _deny(DecisionReason.VIEW_DENIED, tier)

        if tier is SecurityTier.PUBLIC:
            return SecurityDecision(PolicyEffect.ALLOW, DecisionReason.PUBLIC_ALLOWED, tier)
        if tier is SecurityTier.MASKED:
            return SecurityDecision(
                PolicyEffect.MASK_REQUIRED, DecisionReason.MASK_REQUIRED, tier,
            )
        if tier is SecurityTier.RESTRICTED:
            if isinstance(self._access, RestrictedAccess) and self._access.permits(context, policy):
                return SecurityDecision(PolicyEffect.ALLOW, DecisionReason.RESTRICTED_GRANTED, tier)
            return _deny(DecisionReason.RESTRICTED_GRANT_REQUIRED, tier)
        return _deny(DecisionReason.INVALID_POLICY)

    def evaluate_entry(
        self, principal: Principal | None, *, source_id: str, entry: SemanticEntry,
    ) -> SecurityDecision:
        """Reject missing, unknown, inconsistent or retired catalog declarations."""
        try:
            policy = ResourcePolicy.from_entry(entry)
        except (TypeError, ValueError):
            return _deny(DecisionReason.INVALID_POLICY)
        result = self.evaluate(principal, source_id=source_id, policy=policy)
        if result.allows_raw and not self._fields_allowed(entry):
            return _deny(DecisionReason.FIELD_DENIED, policy.tier)
        return result

    @staticmethod
    def _fields_allowed(entry: SemanticEntry) -> bool:
        """Block secrets throughout lineage and withhold sensitive output views."""
        try:
            fields = classify_entry_fields(entry)
            columns = entry.metadata_payload["columns"]
            for field, column in zip(fields, columns, strict=True):
                if not field.column.isidentifier() or field.handling is FieldHandling.BLOCK:
                    return False
                if entry.entry_type == "view" and field.handling is FieldHandling.PROTECT:
                    return False
                if "classification" in column:
                    if SecurityTier.parse(column["classification"]) is not SecurityTier.PUBLIC:
                        return False
            return True
        except (ValueError, TypeError):
            return False

    @staticmethod
    def require_raw(decision: SecurityDecision) -> None:
        """A masking obligation never permits raw release."""
        if not isinstance(decision, SecurityDecision) or not decision.allows_raw:
            raise AuthorizationError("data_access_denied", "الوصول إلى البيانات غير مصرح به.")
