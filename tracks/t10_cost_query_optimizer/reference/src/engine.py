"""Reference cost-based SQL query optimizer and executor entry points."""

from __future__ import annotations

from typing import Any

from sql_parser import parse_sql
from storage import Catalog, QueryResult

from .executor import _collect_needed_cols_for_stmt, _build_sub_scope, execute_select
from .planner import plan_from_where


def execute_query(catalog: Catalog, sql: str) -> QueryResult:
    """Parse, cost-optimize, and execute a SQL SELECT statement against catalog."""
    catalog.reset_stats()
    stmt = parse_sql(sql)
    plan_log: list[dict[str, Any]] = []
    columns, rows = execute_select(catalog, stmt, capture_plan=plan_log)
    return QueryResult(
        columns=columns,
        rows=tuple(rows),
        stats=catalog.stats.snapshot(),
        plan=plan_log[0] if plan_log else None,
    )


def explain_plan(catalog: Catalog, sql: str) -> dict[str, Any]:
    """Return a structured description of the chosen physical plan without executing."""
    stmt = parse_sql(sql)
    if stmt.from_table is None:
        return {"op": "Values"}
    scope_info = _build_sub_scope(stmt, catalog)
    scope_aliases = {a: t.columns for a, t in scope_info.alias_to_table.items()}
    needed = _collect_needed_cols_for_stmt(stmt, scope_aliases)
    planned = plan_from_where(stmt, catalog, needed)
    return planned.root.to_dict()
