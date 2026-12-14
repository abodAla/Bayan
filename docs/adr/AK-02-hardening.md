# AK-02 — Supervisor and orchestration hardening (review draft)

## Implemented

- A finite allowlist of seven execution plans and a single step budget for both transports.
- Typed, immutable planning with explicit intent and requested format; no model-defined
  tool name, transition, SQL, or privilege is accepted from routing output.
- Arabic normalization for classification, institutional intent rules, explicit write
  refusal, ambiguous-question clarification, and cross-sector regression coverage.
- Follow-ups can re-query using earlier user wording; previous assistant claims never
  become retrieved evidence. A reference to a stored result requires clarification
  until an authorized result store exists.
- The routing model receives only bounded user-turn history and supplemental
  instructions. Its free-form rationale is not exposed in the public trace.
- Per-agent state ownership, validated outputs, exception isolation and safe partial
  results. No automatic orchestration retries (SQL retains its existing bounded repair).
- Hybrid SQL requires an actual numeric clause in a validated retrieved citation.
  This is only a provenance gate, not a complete policy-condition interpreter.
- Fixed the Reporter model factory role. Explicit report/export intent does not claim
  to have generated a report or file before that service is implemented.
- Shared REST/SSE step limit; raw question logging removed from chat entry points.

## Integration boundaries

The graph still uses the Sprint 2 demo SQL/catalog and RAG implementations. It does
not yet enforce the resource-grant service, so a request with AuthorizationContext
is explicitly stopped before specialist access. This is intentional fail-closed
behavior for scoped requests, not a claim that legacy routes are production-secure.
No sensitive institutional deployment is supported by this draft.

Analyst computations, actual report rendering/export, complete structured policy
conditions, authorized result persistence, per-source SQL execution, and end-to-end
real-model accuracy/latency still need implementation and verification. A recursion
limit is not a hard wall-clock timeout. The existing S2 simple SQL/RAG → Reporter
paths remain for compatibility. Approval of ADR-009 by the project lead is pending.

## Tests

Run the existing CI plus test_orchestration_safety.py. The latter includes the current
Golden Dataset routing categories (not execution accuracy), cross-sector examples,
malformed plans, unsupported scope, provenance, state ownership and partial failures.
