"""Bind trusted identity to a graph call without serializing credentials in AgentState."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from time import perf_counter
from uuid import UUID, uuid4

from app.services.audit.models import safe_trace
from app.services.auth.resource_scope import ResourceAuthorization
from app.services.auth.tenant_scope import TenantContext
from app.services.onboarding.governance.identity import Principal

from .gateway import QueryGateway, QuerySource, configured_source
from .grants import RestrictedGrantStore
from .masking import denied, redact_text


@dataclass(frozen=True, repr=False)
class AgentAccess:
    principal: Principal
    grants: RestrictedGrantStore
    resolver: Callable[[TenantContext], QuerySource] = field(default=configured_source)

    @classmethod
    def from_request(cls, request, principal: Principal) -> AgentAccess:
        app_state = request.app.state
        return cls(
            principal, app_state.auth_service.restricted_grants(),
            getattr(app_state, "bayan_query_source", configured_source),
        )

    def _context(self):
        ctx = copy_context()
        ctx.run(_current.set, self)
        ctx.run(_request_id.set, uuid4())
        return ctx

    def _record(self, event, decision, request_id, started, steps=(), count=0):
        self.grants.audit.record(
            TenantContext.from_principal(self.principal), event, decision,
            request_id=request_id, started=started, agent_trace=tuple(steps), rows_count=count,
        )

    def invoke(self, graph, state):
        started = perf_counter()
        ctx = self._context()
        try:
            result = ctx.run(graph.invoke, state)
        except Exception:
            self._record("chat.invoke", "failed", ctx[_request_id], started)
            raise
        steps = safe_trace(result.get("agent_trace"))
        self._record(
            "chat.invoke", _outcome(steps), ctx[_request_id], started, steps,
            len(result.get("query_results") or []),
        )
        return result

    def stream(self, graph, state, config):
        # Enter the private context on each next(), even when SSE changes worker.
        started = perf_counter()
        ctx = self._context()
        steps = []
        count = 0
        outcome = "failed"
        iterator = None
        try:
            iterator = ctx.run(graph.stream, state, config=config)
            while True:
                update = ctx.run(next, iterator, None)
                if update is None:
                    outcome = _outcome(steps)
                    break
                for node in update.values():
                    if isinstance(node, dict):
                        steps.extend(safe_trace(node.get("agent_trace"))[:64 - len(steps)])
                        if "query_results" in node:
                            count = len(node["query_results"] or [])
                yield update
        except GeneratorExit:
            outcome = "cancelled"
            raise
        finally:
            try:
                if hasattr(iterator, "close"):
                    ctx.run(iterator.close)
            finally:
                self._record("chat.stream", outcome, ctx[_request_id], started, steps, count)


def _outcome(steps):
    if any(step.status == "denied" for step in steps):
        return "denied"
    return "failed" if any(step.status == "failed" for step in steps) else "allowed"


_current: ContextVar[AgentAccess | None] = ContextVar("bayan_access", default=None)
_request_id: ContextVar[UUID | None] = ContextVar("bayan_request", default=None)


def query_gateway(tenant_id: str) -> QueryGateway:
    access = _current.get()
    if access is None:
        raise denied()
    started = perf_counter()
    try:
        if access.principal.tenant_id != tenant_id:
            raise denied()
        return QueryGateway(
            access.principal, access.grants, access.resolver, request_id=_request_id.get(),
        )
    except PermissionError:
        access._record("sql.query", "denied", _request_id.get(), started)
        raise


def check_document_access(tenant_id: str) -> None:
    access = _current.get()
    if access is not None:
        started = perf_counter()
        try:
            context = ResourceAuthorization().require_document(
                access.principal, tenant_id=tenant_id,
            )
            access.grants.require_live(context)
        except Exception:
            access._record("document.read", "denied", _request_id.get(), started)
            raise
        access._record("document.read", "allowed", _request_id.get(), started)


def safe_history(turns) -> list[dict]:
    return [{"role": turn.role, "content": redact_text(turn.content)} for turn in turns]
