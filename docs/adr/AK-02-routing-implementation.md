# AK-02 — Sprint 3 orchestration draft

Status: implementation for review in the personal fork. ADR-009 is still proposed.

- Supervisor creates allowlisted, acyclic plans rather than executing model-supplied
  paths. The legacy decide_route classification helper remains compatible.
- Comparison/analysis: SQL → Analyst → Reporter. Reports acquire SQL or RAG
  evidence first. Explicit hybrid analysis: RAG → SQL → Analyst → Reporter.
- The existing hybrid path requires citations AND nonempty policy_context, and
  no upstream error. This is a minimum evidence gate, not proof of a complete
  structured policy condition or authorization.
- Missing/failed SQL rows skip Analyst. Unspecified report/analysis requests ask
  for clarification. Prompt Studio supervisor guidance now reaches LLM routing.
- REST and SSE share final-result projection; explicit empty updates replace old
  rows. Partial results include warnings. SSE exceptions no longer expose raw
  exception messages.
- Analyst remains deliberately a temporary boundary: it retains actual SQL
  output and marks analysis as partial instead of inventing statistical results.
- The analytical engine, report generation/export, scoped SQL/RAG authorization,
  trusted conversation context and complete policy evidence are subsequent work.
- Existing source/tenant defaults and security limitations remain unchanged.
  Do not use this branch with real sensitive institutional data.
- Targeted mock tests are included; the existing CI workflow checks regressions.
