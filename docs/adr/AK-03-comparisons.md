# AK-03 — labeled comparisons and percentages (review draft)

This extends the descriptive-statistics engine without changing REST/SSE schemas
or the configured cloud provider. All calculations use Decimal; no model or DB
call is made by the comparison engine.

- Recognize one unambiguous returned temporal dimension (native date or midnight
  naive datetime, integral year, YYYY, YYYY-MM, YYYY-Qn, YYYY-MM-DD). Sort labels, reject
  duplicates/mixed grains/ambiguous bare month numbers and month names. Never
  invent missing periods. The endpoints are first/last **returned** observations;
  gaps are explicitly warned, not zero-filled. Direction is descriptive only.
- Temporal absolute change = last minus first; relative change =
  (last minus first) / first × 100. Zero/negative starting values produce an
  undefined percentage with a null value, not infinity or a guessed number.
  Include actual endpoint labels and values in MetricComparison.
- Unordered category comparisons identify actual tied maxima/minima and their
  absolute gap; do not choose a previous/current period or relative baseline.
- Share = value / sum(returned group values) × 100. Restrict to one recognized
  GROUP BY column with direct SUM/COUNT, no DISTINCT, JOIN, HAVING, OFFSET,
  rollup or complex/nested expressions. Refuse negative values and zero totals.
  Even when a query has LIMIT, shares describe the returned groups only, never
  the institution as a whole. A generic request for percentages does not imply
  this denominator. Decimal rounding can make displayed shares sum
  to slightly less/more than 100; do not alter individual values to force a sum.
- Require complete-for-query coverage for temporal changes and shares; missing,
  repeated or multiple candidate dimensions block comparisons. Varying extra
  dimensions are not silently combined. Explicit mixed or missing currency/unit
  columns also block descriptive arithmetic across rows. Limit to 24 groups and
  four recognized measures, with explicit warnings. Existing descriptive
  metrics remain available when advanced comparisons cannot be calculated.
- This is deliberately conservative. Raw column names and SQL syntax cannot
  prove identical units, comparable business periods, or entity uniqueness;
  reviewed semantic metadata and authorization remain pending. Explicit
  period selection, weighted average/rate comparison, multi-dimensional
  grouping, outliers, charts and reports are separate work. No causal claims.

Tests cover exact decimal values, sorted periods, zero and negative baselines,
gaps, ties, shares and scope, truncation, ambiguous periods, mixed currencies,
and routing of share requests. No sensitive real data is used.
