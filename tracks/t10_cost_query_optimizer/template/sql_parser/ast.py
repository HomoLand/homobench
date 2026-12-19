"""Frozen SQL AST node definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Expr:
    """Base class for all SQL expressions."""


@dataclass(frozen=True)
class Literal(Expr):
    value: Any  # int, float, str, bool, or None


@dataclass(frozen=True)
class Star(Expr):
    """Unqualified '*' (e.g., SELECT *)."""


@dataclass(frozen=True)
class QualifiedStar(Expr):
    """Qualified 't.*' (e.g., SELECT t.*)."""

    table: str


@dataclass(frozen=True)
class ColumnRef(Expr):
    name: str
    table: str | None = None


@dataclass(frozen=True)
class UnaryOp(Expr):
    op: str  # "-", "+", "NOT"
    operand: Expr


@dataclass(frozen=True)
class BinaryOp(Expr):
    op: str  # "+", "-", "*", "/", "=", "!=", "<", "<=", ">", ">=", "AND", "OR", "LIKE", "NOT LIKE"
    left: Expr
    right: Expr


@dataclass(frozen=True)
class IsNull(Expr):
    expr: Expr
    negated: bool = False


@dataclass(frozen=True)
class Between(Expr):
    expr: Expr
    low: Expr
    high: Expr
    negated: bool = False


@dataclass(frozen=True)
class InList(Expr):
    expr: Expr
    values: tuple[Expr, ...]
    negated: bool = False


@dataclass(frozen=True)
class InSubquery(Expr):
    expr: Expr
    subquery: SelectStmt
    negated: bool = False


@dataclass(frozen=True)
class Exists(Expr):
    subquery: SelectStmt
    negated: bool = False


@dataclass(frozen=True)
class ScalarSubquery(Expr):
    subquery: SelectStmt


@dataclass(frozen=True)
class CaseExpr(Expr):
    whens: tuple[tuple[Expr, Expr], ...]
    else_expr: Expr | None = None


@dataclass(frozen=True)
class FuncCall(Expr):
    name: str  # uppercase, e.g. "COUNT", "SUM", "AVG", "MIN", "MAX", "COALESCE", "ROW_NUMBER"
    args: tuple[Expr, ...] = ()
    distinct: bool = False
    star: bool = False


@dataclass(frozen=True)
class FrameBound:
    kind: str  # "UNBOUNDED_PRECEDING", "PRECEDING", "CURRENT_ROW", "FOLLOWING", "UNBOUNDED_FOLLOWING"
    offset: int | None = None


@dataclass(frozen=True)
class WindowFrame:
    kind: str  # "ROWS"
    start: FrameBound
    end: FrameBound


@dataclass(frozen=True)
class OrderItem:
    expr: Expr
    direction: str = "ASC"  # "ASC" or "DESC"
    nulls: str | None = None  # None, "FIRST", or "LAST"


@dataclass(frozen=True)
class WindowExpr(Expr):
    func: FuncCall
    partition_by: tuple[Expr, ...] = ()
    order_by: tuple[OrderItem, ...] = ()
    frame: WindowFrame | None = None


@dataclass(frozen=True)
class SelectItem:
    expr: Expr
    alias: str | None = None


@dataclass(frozen=True)
class TableRef:
    name: str
    alias: str | None = None

    @property
    def effective_name(self) -> str:
        return self.alias if self.alias is not None else self.name


@dataclass(frozen=True)
class JoinClause:
    join_type: str  # "INNER", "LEFT", "RIGHT"
    table: TableRef
    on: Expr


@dataclass(frozen=True)
class SelectStmt:
    distinct: bool
    items: tuple[SelectItem, ...]
    from_table: TableRef | None = None
    joins: tuple[JoinClause, ...] = ()
    where: Expr | None = None
    group_by: tuple[Expr, ...] = ()
    having: Expr | None = None
    order_by: tuple[OrderItem, ...] = ()
    limit: int | None = None
    offset: int = 0
