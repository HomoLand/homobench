"""Immutable syntax. Local names are unique within a function; globals start with @."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class Expr:
    # int, var, call, mem, neg, !, or binary operator spelling
    op: str
    args: tuple[Expr, ...] = ()
    value: str | int | None = None


@dataclass(frozen=True)
class Stmt:
    # set, expr, return, if, while, break, continue
    op: str
    expr: Expr | None = None
    target: Expr | None = None
    body: tuple[Stmt, ...] = ()
    otherwise: tuple[Stmt, ...] = ()


@dataclass(frozen=True)
class Function:
    name: str
    params: tuple[str, ...]
    body: tuple[Stmt, ...]


@dataclass(frozen=True)
class Program:
    globals: dict[str, int]
    functions: dict[str, Function]
