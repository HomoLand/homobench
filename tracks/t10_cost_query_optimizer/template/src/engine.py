"""Starter entry points for the cost-based SQL query optimizer and executor."""

from __future__ import annotations

from typing import Any

from storage import Catalog, QueryResult


def execute_query(catalog: Catalog, sql: str) -> QueryResult:
    """Parse, plan, optimize, and execute a SQL SELECT statement against catalog."""
    raise NotImplementedError("Implement execute_query in src/engine.py")


def explain_plan(catalog: Catalog, sql: str) -> dict[str, Any]:
    """Return a structured description of the chosen physical plan (optional)."""
    raise NotImplementedError("Implement explain_plan in src/engine.py")
