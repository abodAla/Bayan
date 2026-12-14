"""Validated routing plans: the LLM classifies, Python owns execution."""

from dataclasses import dataclass
from typing import Literal

from app.agents.contracts import Intent, OutputFormat

MAX_GRAPH_STEPS = 10
DIRECT = "supervisor"
REFUSAL = "refusal"
SQL = "sql_agent"
RAG = "rag_agent"
ANALYST = "analyst_agent"
REPORTER = "reporter_agent"

# The only complete routes accepted by the graph. No model-supplied edges.
ALLOWED_PLANS = frozenset({
    (DIRECT,),
    (REFUSAL,),
    (SQL, REPORTER),
    (RAG, REPORTER),
    (SQL, ANALYST, REPORTER),
    (RAG, SQL, REPORTER),
    (RAG, SQL, ANALYST, REPORTER),
})


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    intent: Intent
    steps: tuple[str, ...]
    output_format: OutputFormat = "chat"

    def __post_init__(self) -> None:
        if self.steps not in ALLOWED_PLANS:
            raise ValueError("Unsupported execution plan")
        if self.intent in ("general", "clarification") and self.steps != (DIRECT,):
            raise ValueError("Direct intent requires a direct plan")
        if (self.intent == "refusal") != (self.steps == (REFUSAL,)):
            raise ValueError("Refusal intent and route must agree")
        if self.output_format not in ("chat", "pdf", "xlsx", "csv"):
            raise ValueError("Unsupported output format")
        if self.steps == (DIRECT,) and self.intent not in ("general", "clarification"):
            raise ValueError("Direct plans cannot claim specialist execution")

    @property
    def route(self) -> str:
        return self.steps[0]


@dataclass(frozen=True, slots=True)
class PlanningOutcome:
    """Internal planner diagnostics; never serialized as part of a chat response."""

    plan: ExecutionPlan
    reason: str
    effective_question: str | None
    source: Literal["gate", "rules", "model", "fallback"]
    fallback_error: str | None = None


def valid_plan(route: object, steps: object) -> bool:
    if not isinstance(steps, (tuple, list)) or not all(
        isinstance(step, str) for step in steps
    ):
        return False
    return bool(steps) and route == steps[0] and tuple(steps) in ALLOWED_PLANS


def next_step(route: object, steps: object, completed: str) -> str | None:
    if not valid_plan(route, steps) or completed not in steps:
        return None
    index = steps.index(completed) + 1
    return steps[index] if index < len(steps) else None
