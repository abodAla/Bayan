# AK-03 — deterministic descriptive statistics (review draft)

Scope: the first Analyst implementation, replacing the previous placeholder.
No change to the configured cloud provider, no model call for arithmetic,
no new dependency, no database call from Analyst, and no client-side calculations.

## Input and numerical policy

- Read only acquired SQL rows; accept native int, Decimal and finite float, never
  booleans or numeric-looking strings. A float is interpreted using its shortest
  decimal representation; the original DB precision cannot be recovered from it.
- Decimal inputs: up to 80 digits, exponent and adjusted magnitude bounded to
  ±100. Reject nonfinite or larger values. Maximum 10,000 rows, 64 columns and
  12 numeric candidate columns; never silently sample rows.
- Counts, sums, extrema, even/odd median and range are exact for bounded inputs.
  Internal Decimal context: precision 512, HALF_EVEN. Derived mean and population
  stddev (ddof=0) are rounded to 28 significant digits. No floating-point arithmetic
  for metrics, no NaN/Infinity, exponent notation, or implicit zero imputation.
- Numeric identifiers, date codes, booleans and category columns are not measures.
  Use existing DatasetMeta when supplied; reject mismatched metadata rather than
  create fictitious source/resource IDs. Fallback type/name inference is conservative.
- SQL expression inspection recognizes simple output expressions. Suppress sums
  and unweighted means of known ratios, rates, averaged/distinct/complex aggregates.
  Sum only known additive-looking measures or direct SUM/COUNT output; never claim
  an institutional total or infer a global mean from groups. Unknown expression
  provenance suppresses sum/mean. Column-name heuristics are not a semantic proof
  of additivity; production integration requires reviewed source/metric metadata.
- Count means returned rows or valid/missing/invalid observations, never inferred
  entity counts. Standard deviation is descriptive of observed values, not a
  population estimate. Range is max minus min, not a time trend or group-specific
  causal difference.
- Existing SQL sentinel indicates completeness for the query only; an explicit
  LIMIT may still describe a subset. Unknown/truncated coverage and missing or
  invalid data produce warnings and partial status. Display cap of 50 rows does
  not cap computation.

## Integration

Analyst emits validated AnalysisPayload and MetricItem values as decimal strings,
plus a deterministic Arabic summary, through the existing REST/SSE projection.
Reporter preserves the computed summary rather than asking a model to rewrite
numbers. Nonfinite legacy table values serialize as null. Existing finite Decimal
table cells remain legacy floats (may be rounded); precise metrics are authoritative.

## Boundaries

No claimed completion of charts, IQR/outliers, correlation, causal reasoning,
weighted means, percentages requiring a denominator, verified temporal comparisons,
semantic metric selection, report generation/export or resource-grant enforcement.
Requests explicitly asking for these pending operations receive partial results
with warnings instead of invented conclusions. Metadata-aware hooks consume
DatasetMeta when available; SQL/RAG authorization and semantic source integration
remain separate tasks. Do not deploy against sensitive institutional data yet.

Unit tests cover exact reference vectors, decimal precision, null/nonfinite input,
mixed data, metadata/coverage, aggregate restrictions, row cap and graph/REST/SSE
integration. The current code is a draft on the personal fork pending CI and review.
