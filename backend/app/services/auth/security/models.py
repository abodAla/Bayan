"""Internal data-tier contracts for FR-29.

A declaration describes a trusted catalog resource, not an access grant.
Neither these models nor a positive decision authenticate a user or execute SQL.
Keep them out of client payloads, model prompts and the frozen agent contracts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from app.services.auth.tenant_scope import _valid_identifier
from app.services.onboarding.indexing.models import SemanticEntry


class SecurityTier(str, Enum):
    PUBLIC = "public"
    MASKED = "masked"
    RESTRICTED = "restricted"
    BLACKLIST = "blacklist"

    @classmethod
    def parse(cls, value: object) -> SecurityTier:
        # Never substitute PUBLIC for absent or malformed classifications.
        if not isinstance(value, str) or value != value.strip():
            raise ValueError("Invalid data classification")
        try:
            return cls(value.lower())
        except ValueError:
            raise ValueError("Unknown data classification") from None


class PolicyEffect(str, Enum):
    DENY = "deny"
    ALLOW = "allow"
    MASK_REQUIRED = "mask_required"


class DecisionReason(str, Enum):
    PUBLIC_ALLOWED = "public_allowed"
    MASK_REQUIRED = "mask_required"
    RESTRICTED_GRANT_REQUIRED = "restricted_grant_required"
    RESTRICTED_GRANTED = "restricted_granted"
    DEPENDENCY_DENIED = "dependency_denied"
    FIELD_DENIED = "field_denied"
    BLACKLIST_DENIED = "blacklist_denied"
    IDENTITY_REQUIRED = "identity_required"
    TENANT_DENIED = "tenant_access_denied"
    SOURCE_DENIED = "source_access_denied"
    PERMISSION_DENIED = "permission_denied"
    VIEW_DENIED = "view_access_denied"
    INVALID_POLICY = "invalid_policy"
    RESOURCE_DENIED = "resource_access_denied"


@dataclass(frozen=True)
class ResourcePolicy:
    """Exact resource identity and classification from authoritative storage."""

    tenant_id: str
    source_id: str
    schema_name: str
    resource_name: str
    resource_type: str
    tier: SecurityTier
    metadata_fingerprint: str = ""
    # None means discovery did not report lineage. Only () certifies a leaf.
    dependencies: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if not all(
            _valid_identifier(value) and len(value) <= 255
            for value in (self.tenant_id, self.source_id, self.schema_name, self.resource_name)
        ):
            raise ValueError("Invalid resource identity")
        # The qualified-name contract is schema.name, not an SQL expression.
        if not self.schema_name.isidentifier() or not self.resource_name.isidentifier():
            raise ValueError("Ambiguous resource identity")
        if self.dependencies is not None and (
            not isinstance(self.dependencies, tuple) or any(
                not isinstance(name, str) or name.count(".") != 1
                or not all(part.isidentifier() for part in name.split("."))
                for name in self.dependencies
            )
        ):
            raise ValueError("Invalid dependency identity")
        if self.resource_type not in ("view", "table") or not isinstance(
            self.tier, SecurityTier
        ):
            raise ValueError("Invalid resource policy")

    @property
    def qualified_name(self) -> str:
        return f"{self.schema_name}.{self.resource_name}"

    @classmethod
    def from_entry(cls, entry: SemanticEntry) -> ResourcePolicy:
        if not isinstance(entry, SemanticEntry) or entry.indexing_state != "indexed":
            raise ValueError("Resource is not an active catalog entry")
        payload = entry.metadata_payload
        if not isinstance(payload, Mapping):
            raise ValueError("Invalid resource metadata")
        for key, expected in (
            ("schema", entry.schema_name), ("name", entry.technical_name),
            ("schema_qualified_name", entry.schema_qualified_name),
            ("object_type", entry.entry_type),
            ("classification", entry.classification),
        ):
            if payload.get(key, expected) != expected:
                raise ValueError("Inconsistent resource metadata")
        dependencies = payload.get("dependencies")
        if "dependencies" in payload and not isinstance(dependencies, (tuple, list)):
            raise ValueError("Invalid resource dependencies")
        policy = cls(
            tenant_id=entry.tenant_id, source_id=entry.source_id,
            schema_name=entry.schema_name, resource_name=entry.technical_name,
            resource_type=entry.entry_type, tier=SecurityTier.parse(entry.classification),
            metadata_fingerprint=entry.metadata_fingerprint,
            dependencies=tuple(dependencies) if dependencies is not None else None,
        )
        if entry.schema_qualified_name != policy.qualified_name or entry.object_ref not in (
            policy.qualified_name,
            # Connector scanner and normalized discovery use different separators.
            f"{entry.source_id}::{policy.qualified_name}",
            f"{entry.source_id}::{entry.schema_name}::{entry.technical_name}",
        ):
            raise ValueError("Inconsistent catalog resource identity")
        return policy


@dataclass(frozen=True)
class SecurityDecision:
    """Safe reason codes, without values or credentials.

    MASK_REQUIRED is a non-release outcome. It must not be interpreted as
    permission to return raw rows, or as a substitute for a masking pipeline.
    """

    effect: PolicyEffect
    reason: DecisionReason
    tier: SecurityTier | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.effect, PolicyEffect) or not isinstance(
            self.reason, DecisionReason
        ) or (self.tier is not None and not isinstance(self.tier, SecurityTier)):
            raise ValueError("Invalid security decision")
        if self.effect is PolicyEffect.ALLOW and (self.tier, self.reason) not in (
            (SecurityTier.PUBLIC, DecisionReason.PUBLIC_ALLOWED),
            (SecurityTier.RESTRICTED, DecisionReason.RESTRICTED_GRANTED),
        ):
            raise ValueError("Invalid raw release decision")
        if self.effect is PolicyEffect.MASK_REQUIRED and (
            self.tier is not SecurityTier.MASKED
            or self.reason is not DecisionReason.MASK_REQUIRED
        ):
            raise ValueError("Invalid masking decision")
        if self.effect is PolicyEffect.DENY and self.reason in (
            DecisionReason.PUBLIC_ALLOWED, DecisionReason.RESTRICTED_GRANTED,
            DecisionReason.MASK_REQUIRED,
        ):
            raise ValueError("Invalid denial reason")

    @property
    def allows_raw(self) -> bool:
        return self.effect is PolicyEffect.ALLOW

    @property
    def requires_masking(self) -> bool:
        return self.effect is PolicyEffect.MASK_REQUIRED

    def __bool__(self) -> bool:
        # A nonempty object or a mask obligation must not pass "if decision".
        raise TypeError("Inspect the explicit security decision outcome")
