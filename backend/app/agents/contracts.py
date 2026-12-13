"""Internal request contracts; constructing a scope never grants permissions.

The central authorization service must resolve active tenant/source/resource
grants before constructing AuthorizationContext. Do not persist this context,
expose it in API responses, or pass it to a model.
"""

from dataclasses import dataclass
from typing import Literal, Self

from pydantic import Field, model_validator

from app.schemas.analytics import ContractModel, Coverage, Text
from app.services.ingestion.models import SUPPORTED_SECURITY_LEVELS
from app.services.onboarding.governance.identity import Principal

Intent = Literal[
    "general", "query", "knowledge", "analysis", "policy_query", "policy_analysis",
    "report", "followup", "clarification", "refusal",
]
OutputFormat = Literal["chat", "pdf", "xlsx", "csv"]
ColumnKind = Literal[
    "number", "decimal", "date", "datetime", "category", "text", "boolean", "unknown"
]


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


@dataclass(frozen=True, slots=True)
class ViewGrant:
    entry_id: str
    source_id: str
    schema_name: str
    view_name: str
    classification: Literal["public", "masked", "restricted"]

    def __post_init__(self) -> None:
        if not all(
            _nonblank(value)
            for value in (self.entry_id, self.source_id, self.schema_name, self.view_name)
        ):
            raise ValueError("A view grant requires explicit resource and source identity")
        if self.classification not in ("public", "masked", "restricted"):
            raise ValueError("Blacklisted or unknown classification cannot be granted")


@dataclass(frozen=True, slots=True)
class AuthorizationContext:
    principal: Principal
    views: tuple[ViewGrant, ...]
    document_ids: frozenset[str]
    document_security_levels: frozenset[str]

    def __post_init__(self) -> None:
        if not isinstance(self.principal, Principal) or not all(
            _nonblank(value)
            for value in (
                self.principal.user_id,
                self.principal.tenant_id,
                self.principal.membership_id,
                self.principal.session_id,
            )
        ):
            raise ValueError("A verified identity is required")
        if not isinstance(self.views, tuple) or not all(
            isinstance(view, ViewGrant) for view in self.views
        ):
            raise ValueError("View grants must be an explicit immutable tuple")
        if not isinstance(self.document_ids, frozenset) or not all(
            _nonblank(doc_id) for doc_id in self.document_ids
        ):
            raise ValueError("Document IDs must be an explicit immutable set")
        if (
            not isinstance(self.document_security_levels, frozenset)
            or not self.document_security_levels <= SUPPORTED_SECURITY_LEVELS
            or (self.document_ids and not self.document_security_levels)
        ):
            raise ValueError("Document grants require supported security levels")
        if len({view.entry_id for view in self.views}) != len(self.views):
            raise ValueError("Duplicate semantic resource IDs")


class ColumnMeta(ContractModel):
    name: Text
    label: Text
    kind: ColumnKind
    unit: Text | None = None


class DatasetMeta(ContractModel):
    source_id: Text
    resource_ids: list[Text] = Field(min_length=1)
    columns: list[ColumnMeta]
    returned_rows: int = Field(ge=0)
    coverage: Coverage
    scope_description: Text
    is_aggregated: bool | None = None

    @model_validator(mode="after")
    def validate_metadata(self) -> Self:
        names = [column.name for column in self.columns]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate dataset columns")
        if len(self.resource_ids) != len(set(self.resource_ids)):
            raise ValueError("Duplicate dataset resource IDs")
        return self
