"""Server-only Restricted approvals. Never accept a grant or policy from a client."""

from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter

from app.services.audit.repository import AuditRepository
from app.services.auth.authorization import AuthorizationEngine
from app.services.auth.member_repository import TenantMemberRepository
from app.services.auth.repository import InMemoryAuthRepository, PostgresAuthRepository
from app.services.auth.roles import PERMISSION_CHAT_USE, resolve_allowed_views
from app.services.auth.tenant_scope import TenantContext, _valid_identifier
from app.services.onboarding.governance.identity import AuthorizationError, Principal
from app.services.onboarding.indexing.models import SemanticEntry

from .models import ResourcePolicy, SecurityTier


def _eligible_for_approval(policy: ResourcePolicy) -> bool:
    return (
        policy.resource_type == "view"
        and policy.tier is SecurityTier.RESTRICTED
        and policy.dependencies is not None
        and _valid_identifier(policy.metadata_fingerprint)
    )


@dataclass(frozen=True)
class RestrictedAccess:
    """One request's approvals, bound to the member, source and view structure."""

    tenant_id: str
    user_id: str
    membership_id: str
    source_id: str
    approvals: frozenset[tuple[str, str, str]]

    def permits(self, context: TenantContext, policy: ResourcePolicy) -> bool:
        return (
            self.tenant_id == context.tenant_id == policy.tenant_id
            and self.user_id == context.user_id
            and self.membership_id == context.membership_id
            and self.source_id == policy.source_id
            and _eligible_for_approval(policy)
            and (policy.schema_name, policy.resource_name, policy.metadata_fingerprint)
            in self.approvals
        )


class RestrictedGrantStore:
    """Use the same live session checks and per-tenant write lock as member edits."""

    def __init__(self, auth: PostgresAuthRepository | InMemoryAuthRepository):
        self._auth = auth
        self.audit = AuditRepository(auth)
        self._members = TenantMemberRepository(auth)

    def require_live(self, context: TenantContext) -> None:
        """Revalidate the authenticated chat session without reading SQL grants."""
        with self._members._transaction(context, permission=PERMISSION_CHAT_USE):
            pass

    def load(self, context: TenantContext, *, source_id: str) -> RestrictedAccess:
        if not _valid_identifier(source_id):
            raise ValueError("Invalid grant source")
        with self._members._transaction(context, permission=PERMISSION_CHAT_USE) as (cur, actor):
            binding = (actor.tenant_id, actor.user_id, actor.membership_id)
            if cur is None:
                stored = self._auth._restricted_grants.get(binding, {})
                approvals = frozenset(
                    (schema, name, fingerprint)
                    for (source, schema, name), fingerprint in stored.items()
                    if source == source_id
                )
            else:
                cur.execute(
                    """
                    SELECT schema_name, view_name, metadata_fingerprint
                    FROM bay_restricted_view_grants
                    WHERE tenant_id = %s AND user_id = %s AND membership_id = %s
                        AND source_id = %s
                    """,
                    (*binding, source_id),
                )
                approvals = frozenset(cur.fetchall())
            return RestrictedAccess(*binding, source_id, approvals)

    def grant(self, principal: Principal, *, user_id: str, entry: SemanticEntry) -> None:
        """Approve a server-resolved active Restricted view for an eligible member."""
        policy = ResourcePolicy.from_entry(entry)
        if not _eligible_for_approval(policy):
            raise ValueError("Expected a versioned Restricted view with declared dependencies")
        self._change(principal, user_id, policy, approve=True)

    def revoke(self, principal: Principal, *, user_id: str, policy: ResourcePolicy) -> None:
        """Revoke by exact identity even if the original view has since been retired."""
        self._change(principal, user_id, policy, approve=False)

    def _change(
        self, principal: Principal, user_id: str, policy: ResourcePolicy, *, approve: bool,
    ) -> None:
        started = perf_counter()
        event = "grant.approve" if approve else "grant.revoke"
        try:
            self._apply(principal, user_id, policy, approve, started)
        except AuthorizationError:
            context = AuthorizationEngine().require_identity(principal)
            self.audit.record(context, event, "denied", started=started)
            raise

    def _apply(self, principal, user_id, policy, approve, started):
        engine = AuthorizationEngine()
        context = engine.require_member_access(principal, policy.tenant_id)
        if not _valid_identifier(user_id) or policy.resource_type != "view":
            raise ValueError("Invalid Restricted grant target")
        with self._members._transaction(context, write=True) as (cur, actor):
            member = self._members._get(cur, actor.tenant_id, user_id, write=True)
            if member is None:
                raise AuthorizationError("permission_denied", "العضوية غير متاحة.")
            engine.require_member_mutation(actor, user_id=member.user_id, roles=member.roles)
            views = resolve_allowed_views(member.roles, member.allowed_views)
            if approve and (
                not member.is_active or (views is not None and policy.resource_name not in views)
            ):
                raise AuthorizationError("view_access_denied", "المشهد خارج صلاحيات العضوية.")
            binding = (actor.tenant_id, member.user_id, member.membership_id)
            key = (policy.source_id, policy.schema_name, policy.resource_name)
            self.audit.record(
                actor, "grant.approve" if approve else "grant.revoke", "allowed",
                cursor=cur, target_user_id=member.user_id, started=started,
            )
            if cur is None:
                if approve:
                    grants = self._auth._restricted_grants.setdefault(binding, {})
                    grants[key] = policy.metadata_fingerprint
                else:
                    self._auth._restricted_grants.get(binding, {}).pop(key, None)
            elif approve:
                cur.execute(
                    """
                    INSERT INTO bay_restricted_view_grants
                        (tenant_id, user_id, membership_id, source_id, schema_name,
                         view_name, metadata_fingerprint)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, membership_id, source_id, schema_name, view_name)
                    DO UPDATE SET metadata_fingerprint = EXCLUDED.metadata_fingerprint
                    """,
                    (*binding, *key, policy.metadata_fingerprint),
                )
            else:
                cur.execute(
                    """
                    DELETE FROM bay_restricted_view_grants
                    WHERE tenant_id = %s AND user_id = %s AND membership_id = %s
                        AND source_id = %s AND schema_name = %s AND view_name = %s
                    """,
                    (*binding, *key),
                )
