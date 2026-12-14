"""A deliberately narrow SQL validation profile for institutional integration.

Only a single explicitly qualified granted view and a bounded SELECT are
accepted. Unlike the legacy demo guard, there is no unqualified name or CTE
alias exception. Joins, subqueries, arbitrary functions and set operations are
deferred. This is not an executor or a replacement for database privileges.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import sqlglot
from sqlglot import exp

from app.agents.contracts import ColumnKind, ColumnMeta, DatasetMeta
from app.agents.scoped_resources import ScopedCatalog, safe_identifier
from app.schemas.analytics import Coverage

MAX_SQL_CHARS = 12_000
MAX_AST_NODES = 500
MAX_RESULT_ROWS = 1000
_ALLOWED = frozenset({
    "Select", "From", "Table", "TableAlias", "Identifier", "Column", "Alias",
    "Where", "Group", "Having", "Order", "Ordered", "Limit", "Literal", "Null",
    "Boolean", "Star", "Count", "Sum", "Avg", "Min", "Max", "Distinct",
    "And", "Or", "Not", "EQ", "NEQ", "GT", "GTE", "LT", "LTE", "Is", "In",
    "Between", "Like", "ILike", "Paren", "Add", "Sub", "Mul", "Div", "Neg",
})


@dataclass(frozen=True, slots=True)
class ScopedQuery:
    sql: str
    source_id: str
    resource_ids: tuple[str, ...]
    max_rows: int
    output_names: tuple[str, ...]
    aggregate_expression: bool


def _reject() -> ValueError:
    return ValueError("الاستعلام خارج ملف القراءة المؤسسي المقيد.")


def validate_scoped_select(
    sql: str, catalog: ScopedCatalog, *, max_rows: int = MAX_RESULT_ROWS,
) -> ScopedQuery:
    """Validate a narrow AST and return a bound query, never execute it.

    Use only with a trusted source connector, a transaction in READ ONLY mode
    and an audited search_path/role. No raw model SQL is passed to a connector.
    """
    if not isinstance(sql, str) or not sql.strip() or len(sql) > MAX_SQL_CHARS:
        raise _reject()
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_RESULT_ROWS:
        raise _reject()
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except (ValueError, sqlglot.errors.SqlglotError) as exc:
        raise _reject() from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise _reject()
    stmt = statements[0]
    nodes = list(stmt.walk())
    if len(nodes) > MAX_AST_NODES or any(type(node).__name__ not in _ALLOWED for node in nodes):
        raise _reject()
    if sum(isinstance(node, exp.Select) for node in nodes) != 1:
        raise _reject()
    if any(
        value for key, value in stmt.args.items()
        if key not in ("expressions", "from", "from_", "where", "group", "having",
                       "order", "limit", "distinct")
    ):
        raise _reject()
    for node in stmt.find_all(exp.Identifier):
        if not safe_identifier(node.name):
            raise _reject()
    tables = list(stmt.find_all(exp.Table))
    if len(tables) != 1:
        raise _reject()
    table = tables[0]
    if (
        not isinstance(table.this, exp.Identifier)
        or not isinstance(table.args.get("db"), exp.Identifier)
        or table.catalog
        or any(value for key, value in table.args.items() if key not in ("this", "db", "alias"))
    ):
        raise _reject()
    qualified = f"{table.db}.{table.name}"
    matching = [view for view in catalog.views if view.qualified_name == qualified]
    if len(matching) != 1:
        raise _reject()
    view = matching[0]
    if view.grant.source_id != catalog.source_id or view.catalog.view != qualified:
        raise _reject()
    alias = table.alias
    table_alias = table.args.get("alias")
    if table_alias and table_alias.args.get("columns"):
        raise _reject()
    columns = {column.name for column in view.catalog.columns}
    aliases = {item.alias for item in stmt.selects if isinstance(item, exp.Alias)}
    for column in stmt.find_all(exp.Column):
        if column.is_star or column.catalog:
            raise _reject()
        if column.db and (
            alias or column.db != table.db or column.table != table.name
        ):
            raise _reject()
        if column.table and column.table != (alias or table.name):
            raise _reject()
        if column.name not in columns:
            if (
                column.table or column.db or column.name not in aliases
                or column.find_ancestor(exp.Order) is None
            ):
                raise _reject()
    for star in stmt.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count) or star.parent.this is not star:
            raise _reject()
        if any(star.args.values()):
            raise _reject()
    # Unique output keys are necessary for a row-dictionary representation.
    outputs = [selection.alias_or_name for selection in stmt.selects]
    if (
        not outputs or any(not safe_identifier(output) for output in outputs)
        or len(set(outputs)) != len(outputs)
    ):
        raise _reject()
    # A non-column expression must carry an explicit stable output alias.
    if any(not isinstance(item, (exp.Column, exp.Alias)) for item in stmt.selects):
        raise _reject()
    limit = stmt.args.get("limit")
    requested = max_rows
    if limit is not None:
        literal = limit.expression
        if not isinstance(literal, exp.Literal) or literal.is_string or not literal.is_int:
            raise _reject()
        requested = int(literal.this)
        if not 1 <= requested <= max_rows:
            raise _reject()
        if any(value for key, value in limit.args.items() if key != "expression"):
            raise _reject()
    else:
        stmt = stmt.limit(max_rows)
    return ScopedQuery(
        stmt.sql(dialect="postgres"), catalog.source_id, (view.grant.entry_id,),
        requested, tuple(outputs), stmt.find(exp.AggFunc) is not None,
    )


def _observed_kind(values: list[Any]) -> ColumnKind:
    present = [value for value in values if value is not None]
    if not present:
        return "unknown"
    if all(type(value) is bool for value in present):
        return "boolean"
    if all(type(value) in (int, float, Decimal) for value in present):
        return "decimal" if any(isinstance(value, Decimal) for value in present) else "number"
    if all(isinstance(value, datetime) for value in present):
        return "datetime"
    if all(type(value) is date for value in present):
        return "date"
    if all(isinstance(value, str) for value in present):
        return "text"
    return "unknown"


def describe_scoped_rows(
    query: ScopedQuery, rows: list[dict[str, Any]], *,
    returned_columns: tuple[str, ...], rows_truncated: bool | None,
) -> DatasetMeta:
    """Bind actual cursor output to the validated query's resource provenance.

    The future trusted connector supplies actual column names and the execution
    sentinel. No units, business dimensions, or underlying view grain are inferred.
    This helper does not establish freshness or revalidate resource grants.
    """
    if returned_columns != query.output_names or len(rows) > query.max_rows:
        raise _reject()
    if any(not isinstance(row, dict) or set(row) != set(returned_columns) for row in rows):
        raise _reject()
    if rows_truncated is not None and type(rows_truncated) is not bool:
        raise _reject()
    coverage: Coverage = (
        "truncated" if rows_truncated is True
        else "complete_for_query" if rows_truncated is False else "unknown"
    )
    return DatasetMeta(
        source_id=query.source_id, resource_ids=list(query.resource_ids),
        columns=[
            ColumnMeta(name=name, label=name, kind=_observed_kind([row[name] for row in rows]))
            for name in returned_columns
        ],
        returned_rows=len(rows), coverage=coverage,
        scope_description="صفوف الاستعلام المقيد فقط، لا إجمالي المؤسسة",
        # Absence of a query aggregate does not prove a raw source view.
        is_aggregated=True if query.aggregate_expression else None,
    )
