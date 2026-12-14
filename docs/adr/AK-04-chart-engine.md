# AK-04 — data-only chart generation (review draft)

This backend engine generates the existing ChartPayload contract. It does not
render a browser widget, execute arbitrary chart configuration, or call an LLM
or database. The frontend owner still needs to bind, render and persist the
existing analysis.charts field using the approved UI library.

## Selection and numerical policy

- Explicit Arabic/English chart intent routes through SQL and Analyst. Supported
  types: line, bar, pie, scatter, histogram. Explicit multiple chart types require
  a more specific request; no arbitrary first-choice fallback.
- Suitable temporal comparisons automatically get a chronological line; a gap
  in the actual period sequence changes an automatic choice to ordered bars.
  Explicit line requests with gaps are not silently transformed.
- Suitable category comparisons receive a bar chart; categories must be unique
  and known, with no varying additional unidentified dimensions. Null values
  stay null. No invented axis labels, aggregation or zero imputation.
- Pie uses only verified direct SUM/COUNT over a single GROUP BY column, with
  complete-for-query coverage, no missing or negative values, positive total
  and at most 12 categories. It describes returned groups, not a population.
- Scatter requires exactly two eligible numeric columns and 2–200 valid paired
  observations. Pairing follows the same SQL row; incomplete pairs are excluded
  and warned. This is not a computed correlation coefficient.
- Histogram uses all eligible values, not the displayed table or a sample.
  Deterministic 2/4/8/16 equal-width bins (approximately square-root rule,
  capped at 16). Intervals are left-closed/right-open except the last, which
  includes the maximum. Constant input gives one bin. Decimal boundaries and
  counts are derived in the bounded high-precision arithmetic context.
- A generic explicit chart request without a verified dimension may receive a
  histogram; an explicit requested type is not replaced with another.
- Up to four charts with one measure per categorical chart, avoiding unrelated
  units on one axis. Maximum 200 plotted points; do not silently sample data.
  Existing input/column caps and explicit mixed-unit rejection still apply.
- Display coordinates must be finite, within the safe JSON number range and
  round-trip to the original Decimal using the shortest float representation.
  Even then they are display approximations. Exact MetricItem strings remain
  authoritative. Unsafe numbers are not clipped. No executable JS/HTML from
  SQL or a model. Reject markup-like axis/category values and control characters;
  frontend must escape text.
- Optional automatic charts do not alter success status if a chart cannot be
  produced. Explicit requests with unmet chart requirements produce warnings
  and partial status, preserving the available numerical results.
- Complete-for-query is not institutional coverage. Charts describe returned
  rows. Raw SQL/type-name heuristics cannot prove business comparability,
  permissions or semantic correctness.

## Integration and remaining work

Uses shared comparison dimension/group validation and existing REST/SSE
projection. No schema expansion or dependency addition. The deterministic
Reporter preserves exact calculated values. Tests cover all five types,
sorting, missing values, denominator, precision, limits, interval boundaries,
intent routing and REST/SSE parity. Inputs are synthetic.

Interactive rendering, accessibility, chart download, report/export, semantic
resource authorization, verified metric definitions and real cloud-model
quality evaluation remain separate work. No merge or production deployment.
