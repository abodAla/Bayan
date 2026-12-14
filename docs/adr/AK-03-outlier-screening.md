# AK-03 — IQR outlier screening (review draft)

This is a deterministic, univariate screening method for observations returned
by SQL. It does not establish fraud, data errors, regulatory violations, causality
or a population-wide threshold. No model or database is called by the engine.

## Numerical method and scope

- Quartiles: linear interpolation (Hyndman-Fan type 7), sorted values,
  h=(n-1)p with zero-based indexing for p=0.25 and 0.75. Decimal arithmetic
  at precision 512 over the existing bounded input representation.
- IQR=Q3-Q1. Lower fence=Q1-1.5*IQR; upper fence=Q3+1.5*IQR. Only strictly
  outside values are flagged. Equality at a fence is not an outlier.
- Proposed project minimum: eight valid observations per measure, not a
  statistically validated sample-size guarantee. Missing or invalid values
  are excluded, not zero-filled; the original returned row number is preserved.
- Constant series: zero flags. Nonconstant series with zero IQR: inconclusive
  (null count/undefined), no guessed alternative thresholds.
- Unknown or truncated query coverage blocks screening. Complete-for-query
  does not imply population coverage, especially for an explicit SQL LIMIT.
- Only comparable raw or additive-looking measures already accepted by the
  descriptive engine are screened. Unknown/nonadditive measure provenance
  produces a warning; rates, AVG outputs and other aggregate semantics need
  reviewed metadata. Mixed explicit currencies/units are already blocked.
  Name/AST heuristics cannot establish full business comparability.
- Evaluate only on an explicit outlier request. Scan every valid observation
  within the existing input cap; calculate all flagged counts. Maximum 50
  OutlierItem details across all columns, in column order then returned-row
  order. Emit a warning if details are capped. No identifiers or raw record
  labels in anomaly details; "row number" refers only to the SQL result order,
  not a persistent source record or a guarantee that it appears in the first
  50 table rows.

## Contracts and tests

Keep the existing AnalysisPayload.outliers and MetricItem contracts (no public
schema expansion). Q1, Q3, IQR width and fences use operation "other";
flagged-observation counts use operation "count". The output contains exact
decimal strings, actual fences, the screening method and a bounded explanation.
The existing deterministic Reporter preserves these figures; REST and SSE
share the same projection.

Tests cover exact reference vectors, both tails, inclusive fences, decimal
precision, insufficient/constant/degenerate samples, invalid data and row
identity, coverage, nonadditive provenance, output caps, no raw personal
labels, routing synonyms, and transport parity. All test inputs are synthetic.

## Remaining boundaries

No automatic remediation, multivariate anomaly detection, seasonality-adjusted
baselines, anomaly severity classification, trend forecast, or production
resource authorization. Semantic integration must precede sensitive deployments.
Chart payload generation and reports/export are separate tasks. This policy
and its minimum sample size require team review.
