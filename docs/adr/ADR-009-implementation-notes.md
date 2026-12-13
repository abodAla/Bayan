# ADR-009 — AK-01 implementation draft

This branch implements additive contracts for review only. ADR-009 remains proposed.

- New analytical schemas and internal scope/data metadata.
- Optional REST/SSE result fields share one Pydantic base; matching frontend types.
- Shared JSON fixture and targeted contract tests.
- No existing graph edges, identity middleware, catalog behavior, or API request
  schema changed. New execution fields are not populated by agents yet.
- The new types do not authorize access or validate actual tenant/source ownership.
  The central authorization service must resolve and revalidate grants.
- Current document classification constants include عام / داخلي / سري; no
  classification implicitly grants access to a document.
- Draft schema validation covers structure, not provenance or whether numerical
  claims, chart categories, time ordering, or labels are factually correct.
- Open: leader and Waleed review; final result projection from graph state;
  context storage, policy evidence, rendering/export and actual agent execution.
- CI's existing push/PR workflow targets main/dev. Run the tests before merging:

  `cd backend && python -m pytest tests/test_sprint3_contracts.py tests/test_events.py tests/test_table_payload.py -v`

  `cd frontend && npm run test -- --run src/lib/chat/__tests__/sprint3-contracts.test.ts && npm run lint`

No new dependencies are required by this draft.
