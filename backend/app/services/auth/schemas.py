"""Strict request/response schemas for institutional membership APIs."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from app.services.auth.member_repository import MemberRecord

OrgRole = Literal["owner", "admin", "analyst", "viewer"]
ViewName = Annotated[str, Field(strict=True, min_length=1, max_length=200)]
ViewList = Annotated[list[ViewName], Field(max_length=200)]


class MemberCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    email: str = Field(min_length=3, max_length=160)
    display_name: str = Field(min_length=1, max_length=200)
    password: SecretStr = Field(min_length=8, max_length=128)
    role: OrgRole
    allowed_views: ViewList = Field(default_factory=list)


class MemberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: OrgRole | None = None
    allowed_views: ViewList | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def require_explicit_update(self) -> MemberUpdate:
        if not self.model_fields_set or any(
            getattr(self, name) is None for name in self.model_fields_set
        ):
            raise ValueError("Supply at least one non-null membership change")
        return self


class MemberResponse(BaseModel):
    user_id: str
    membership_id: str
    tenant_id: str
    email: str
    display_name: str
    role: OrgRole | None
    roles: list[str]
    allowed_views: list[str]
    is_active: bool
    membership_active: bool
    account_active: bool

    @classmethod
    def from_record(cls, member: MemberRecord) -> MemberResponse:
        role = member.roles[0] if len(member.roles) == 1 and member.roles[0] in {
            "owner", "admin", "analyst", "viewer",
        } else None
        return cls(
            user_id=member.user_id, membership_id=member.membership_id,
            tenant_id=member.tenant_id, email=member.email, display_name=member.display_name,
            role=role, roles=list(member.roles), allowed_views=list(member.allowed_views),
            is_active=member.is_active, membership_active=member.membership_active,
            account_active=member.account_active,
        )
