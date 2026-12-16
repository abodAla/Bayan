"""Closed audit vocabulary. Model output, request bodies and exceptions stay out."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Literal, get_args
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

EventType = Literal[
    "member.create", "member.update", "member.list", "grant.approve", "grant.revoke",
    "audit.read", "audit.export", "sql.query", "chat.invoke", "chat.stream",
    "document.read", "source.check", "catalog.preview", "catalog.reindex",
]
Decision = Literal["allowed", "denied", "rejected", "failed", "cancelled"]
Agent = Literal["supervisor", "sql_agent", "rag_agent", "analyst_agent", "reporter_agent"]
Status = Literal["done", "failed", "skipped", "denied"]


class TraceStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    agent: Agent
    status: Status
    duration_ms: int = Field(ge=0, le=2_147_483_647, strict=True)


def safe_trace(entries) -> tuple[TraceStep, ...]:
    if not isinstance(entries, (list, tuple)):
        return ()
    steps = []
    for item in entries[:64]:
        if not isinstance(item, dict) or item.get("agent") not in get_args(Agent):
            continue
        status = item.get("status")
        duration = item.get("duration_ms")
        steps.append(TraceStep(
            agent=item["agent"],
            status=status if status in get_args(Status) else "failed",
            duration_ms=duration if type(duration) is int and 0 <= duration < 2**31 else 0,
        ))
    return tuple(steps)


class AuditEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    event_id: UUID = Field(default_factory=uuid4)
    occurred_at: AwareDatetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    tenant_id: str
    actor: str
    event_type: EventType
    decision: Decision
    request_id: UUID | None = None
    target_user_id: str | None = None
    sql_query: str | None = None
    rows_count: int = Field(default=0, ge=0, strict=True)
    duration_ms: int = Field(default=0, ge=0, strict=True)
    agent_trace: tuple[TraceStep, ...] = ()


class AuditFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    user_id: str | None = Field(default=None, min_length=1, max_length=200)
    event_type: EventType | None = None
    decision: Decision | None = None
    date_from: date | None = None
    date_to: date | None = None
    as_of: AwareDatetime | None = None
    limit: int = Field(default=100, ge=1, le=1000)
    offset: int = Field(default=0, ge=0, le=1_000_000)

    @model_validator(mode="after")
    def check_dates(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("Invalid date range")
        return self

    def bounds(self, now: datetime) -> tuple[datetime | None, datetime]:
        start = datetime.combine(self.date_from, time.min, timezone.utc) if self.date_from else None
        end = min(self.as_of, now) if self.as_of else now
        if self.date_to:
            end = min(end, datetime.combine(self.date_to, time.max, timezone.utc))
        return start, end
