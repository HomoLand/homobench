"""Query optimizer and executor package."""

from .engine import execute_query, explain_plan

__all__ = ["execute_query", "explain_plan"]
