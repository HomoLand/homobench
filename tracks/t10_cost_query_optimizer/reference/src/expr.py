"""Three-valued SQL expression evaluation, rewriting, and metadata helpers."""

from __future__ import annotations

from functools import total_ordering
import re
from typing import Any, Callable

from sql_parser import (
    Between,
    BinaryOp,
    CaseExpr,
    ColumnRef,
    Exists,
    Expr,
    FuncCall,
    InList,
    InSubquery,
    IsNull,
    Literal,
    OrderItem,
    ScalarSubquery,
    UnaryOp,
    WindowExpr,
)

# Canonical row representation during execution: dict[(table_alias, col_name), value]
ColKey = tuple[str, str]
Row = dict[ColKey, Any]

AGG_FUNCS = frozenset({"COUNT", "SUM", "AVG", "MIN", "MAX"})
WINDOW_FUNCS = frozenset({"ROW_NUMBER", "RANK", "DENSE_RANK", "SUM", "COUNT"})


class QueryExecutionError(RuntimeError):
    """Raised on semantic errors such as ambiguous column or bad scalar subquery."""


@total_ordering
class _OrderVal:
    """Wrapper providing deterministic SQL ordering with explicit NULL placement."""

    __slots__ = ("val", "desc", "nulls_first")

    def __init__(self, val: Any, desc: bool = False, nulls_first: bool = False) -> None:
        self.val = val
        self.desc = desc
        self.nulls_first = nulls_first

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _OrderVal):
            return NotImplemented
        if self.val is None and other.val is None:
            return True
        if self.val is None or other.val is None:
            return False
        return bool(self.val == other.val)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, _OrderVal):
            return NotImplemented
        a_null = self.val is None
        b_null = other.val is None
        if a_null and b_null:
            return False
        if a_null:
            return self.nulls_first
        if b_null:
            return not self.nulls_first
        if self.desc:
            return bool(other.val < self.val)
        return bool(self.val < other.val)


def make_order_key(values: tuple[Any, ...], items: tuple[OrderItem, ...]) -> tuple[_OrderVal, ...]:
    out: list[_OrderVal] = []
    for val, item in zip(values, items):
        desc = item.direction == "DESC"
        if item.nulls == "FIRST":
            nulls_first = True
        elif item.nulls == "LAST":
            nulls_first = False
        else:
            # Default: ASC -> NULLS LAST, DESC -> NULLS FIRST
            nulls_first = desc
        out.append(_OrderVal(val, desc=desc, nulls_first=nulls_first))
    return tuple(out)


def peer_key(values: tuple[Any, ...]) -> tuple[tuple[int, Any], ...]:
    """Equality key for RANK / DENSE_RANK peers where NULL == NULL."""
    return tuple((0, None) if v is None else (1, v) for v in values)


def distinct_key(values: tuple[Any, ...]) -> tuple[tuple[int, Any], ...]:
    """Hashable key treating NULLs as equal and avoiding bool/int collisions."""
    out: list[tuple[int, Any]] = []
    for v in values:
        if v is None:
            out.append((0, None))
        elif isinstance(v, bool):
            out.append((1, v))
        else:
            out.append((2, v))
    return tuple(out)


_like_cache: dict[str, re.Pattern[str]] = {}


def like_match(text: str, pattern: str) -> bool:
    compiled = _like_cache.get(pattern)
    if compiled is None:
        parts = ["^"]
        for ch in pattern:
            if ch == "%":
                parts.append(".*")
            elif ch == "_":
                parts.append(".")
            else:
                parts.append(re.escape(ch))
        parts.append(r"\Z")
        compiled = re.compile("".join(parts), re.DOTALL)
        _like_cache[pattern] = compiled
    return compiled.match(text) is not None


def split_conjuncts(expr: Expr | None) -> list[Expr]:
    if expr is None:
        return []
    if isinstance(expr, BinaryOp) and expr.op == "AND":
        return split_conjuncts(expr.left) + split_conjuncts(expr.right)
    return [expr]


def join_conjuncts(exprs: list[Expr]) -> Expr | None:
    if not exprs:
        return None
    acc = exprs[0]
    for e in exprs[1:]:
        acc = BinaryOp("AND", acc, e)
    return acc


def split_disjuncts(expr: Expr) -> list[Expr]:
    if isinstance(expr, BinaryOp) and expr.op == "OR":
        return split_disjuncts(expr.left) + split_disjuncts(expr.right)
    return [expr]


def rewrite_or_to_in(expr: Expr) -> Expr:
    """Rewrite same-column equality OR-chains into IN (...) for index eligibility."""
    if isinstance(expr, BinaryOp) and expr.op == "AND":
        return BinaryOp("AND", rewrite_or_to_in(expr.left), rewrite_or_to_in(expr.right))
    if isinstance(expr, BinaryOp) and expr.op == "OR":
        disjuncts = split_disjuncts(expr)
        col: ColumnRef | None = None
        vals: list[Expr] = []
        ok = True
        for d in disjuncts:
            if isinstance(d, BinaryOp) and d.op == "=":
                if isinstance(d.left, ColumnRef) and is_const_expr(d.right):
                    c, v = d.left, d.right
                elif isinstance(d.right, ColumnRef) and is_const_expr(d.left):
                    c, v = d.right, d.left
                else:
                    ok = False
                    break
                if col is None:
                    col = c
                elif col != c:
                    ok = False
                    break
                vals.append(v)
            else:
                ok = False
                break
        if ok and col is not None and len(vals) >= 2:
            return InList(expr=col, values=tuple(vals), negated=False)
    return expr


def is_const_expr(expr: Expr) -> bool:
    if isinstance(expr, Literal):
        return True
    if isinstance(expr, UnaryOp):
        return is_const_expr(expr.operand)
    if isinstance(expr, BinaryOp):
        return is_const_expr(expr.left) and is_const_expr(expr.right)
    return False


def eval_const(expr: Expr) -> Any:
    return eval_expr(expr, {}, lambda _ref, _row: None)


def contains_subquery(expr: Expr | None) -> bool:
    if expr is None:
        return False
    if isinstance(expr, (Exists, InSubquery, ScalarSubquery)):
        return True
    if isinstance(expr, UnaryOp):
        return contains_subquery(expr.operand)
    if isinstance(expr, BinaryOp):
        return contains_subquery(expr.left) or contains_subquery(expr.right)
    if isinstance(expr, IsNull):
        return contains_subquery(expr.expr)
    if isinstance(expr, Between):
        return contains_subquery(expr.expr) or contains_subquery(expr.low) or contains_subquery(expr.high)
    if isinstance(expr, InList):
        return contains_subquery(expr.expr) or any(contains_subquery(v) for v in expr.values)
    if isinstance(expr, CaseExpr):
        return any(contains_subquery(w) or contains_subquery(t) for w, t in expr.whens) or contains_subquery(expr.else_expr)
    if isinstance(expr, FuncCall):
        return any(contains_subquery(a) for a in expr.args)
    if isinstance(expr, WindowExpr):
        return (
            contains_subquery(expr.func)
            or any(contains_subquery(p) for p in expr.partition_by)
            or any(contains_subquery(o.expr) for o in expr.order_by)
        )
    return False


def contains_agg(expr: Expr | None) -> bool:
    if expr is None:
        return False
    if isinstance(expr, WindowExpr):
        # Arguments inside OVER(...) may contain aggregates, but the window itself is not an agg.
        return (
            any(contains_agg(a) for a in expr.func.args)
            or any(contains_agg(p) for p in expr.partition_by)
            or any(contains_agg(o.expr) for o in expr.order_by)
        )
    if isinstance(expr, FuncCall) and expr.name in AGG_FUNCS:
        return True
    if isinstance(expr, UnaryOp):
        return contains_agg(expr.operand)
    if isinstance(expr, BinaryOp):
        return contains_agg(expr.left) or contains_agg(expr.right)
    if isinstance(expr, IsNull):
        return contains_agg(expr.expr)
    if isinstance(expr, Between):
        return contains_agg(expr.expr) or contains_agg(expr.low) or contains_agg(expr.high)
    if isinstance(expr, InList):
        return contains_agg(expr.expr) or any(contains_agg(v) for v in expr.values)
    if isinstance(expr, CaseExpr):
        return any(contains_agg(w) or contains_agg(t) for w, t in expr.whens) or contains_agg(expr.else_expr)
    if isinstance(expr, FuncCall):
        return any(contains_agg(a) for a in expr.args)
    return False


def collect_aggs(expr: Expr | None, out: list[FuncCall] | None = None) -> list[FuncCall]:
    if out is None:
        out = []
    if expr is None:
        return out
    if isinstance(expr, WindowExpr):
        for a in expr.func.args:
            collect_aggs(a, out)
        for p in expr.partition_by:
            collect_aggs(p, out)
        for o in expr.order_by:
            collect_aggs(o.expr, out)
        return out
    if isinstance(expr, FuncCall) and expr.name in AGG_FUNCS:
        if expr not in out:
            out.append(expr)
        return out
    if isinstance(expr, UnaryOp):
        collect_aggs(expr.operand, out)
    elif isinstance(expr, BinaryOp):
        collect_aggs(expr.left, out)
        collect_aggs(expr.right, out)
    elif isinstance(expr, IsNull):
        collect_aggs(expr.expr, out)
    elif isinstance(expr, Between):
        collect_aggs(expr.expr, out)
        collect_aggs(expr.low, out)
        collect_aggs(expr.high, out)
    elif isinstance(expr, InList):
        collect_aggs(expr.expr, out)
        for v in expr.values:
            collect_aggs(v, out)
    elif isinstance(expr, CaseExpr):
        for w, t in expr.whens:
            collect_aggs(w, out)
            collect_aggs(t, out)
        collect_aggs(expr.else_expr, out)
    elif isinstance(expr, FuncCall):
        for a in expr.args:
            collect_aggs(a, out)
    return out


def contains_window(expr: Expr | None) -> bool:
    if expr is None:
        return False
    if isinstance(expr, WindowExpr):
        return True
    if isinstance(expr, UnaryOp):
        return contains_window(expr.operand)
    if isinstance(expr, BinaryOp):
        return contains_window(expr.left) or contains_window(expr.right)
    if isinstance(expr, IsNull):
        return contains_window(expr.expr)
    if isinstance(expr, Between):
        return contains_window(expr.expr) or contains_window(expr.low) or contains_window(expr.high)
    if isinstance(expr, InList):
        return contains_window(expr.expr) or any(contains_window(v) for v in expr.values)
    if isinstance(expr, CaseExpr):
        return any(contains_window(w) or contains_window(t) for w, t in expr.whens) or contains_window(expr.else_expr)
    if isinstance(expr, FuncCall):
        return any(contains_window(a) for a in expr.args)
    return False


def collect_windows(expr: Expr | None, out: list[WindowExpr] | None = None) -> list[WindowExpr]:
    if out is None:
        out = []
    if expr is None:
        return out
    if isinstance(expr, WindowExpr):
        if expr not in out:
            out.append(expr)
        return out
    if isinstance(expr, UnaryOp):
        collect_windows(expr.operand, out)
    elif isinstance(expr, BinaryOp):
        collect_windows(expr.left, out)
        collect_windows(expr.right, out)
    elif isinstance(expr, IsNull):
        collect_windows(expr.expr, out)
    elif isinstance(expr, Between):
        collect_windows(expr.expr, out)
        collect_windows(expr.low, out)
        collect_windows(expr.high, out)
    elif isinstance(expr, InList):
        collect_windows(expr.expr, out)
        for v in expr.values:
            collect_windows(v, out)
    elif isinstance(expr, CaseExpr):
        for w, t in expr.whens:
            collect_windows(w, out)
            collect_windows(t, out)
        collect_windows(expr.else_expr, out)
    elif isinstance(expr, FuncCall):
        for a in expr.args:
            collect_windows(a, out)
    return out


def collect_col_refs(expr: Expr | None, include_subqueries: bool = False) -> list[ColumnRef]:
    out: list[ColumnRef] = []

    def _walk(e: Expr | None) -> None:
        if e is None:
            return
        if isinstance(e, ColumnRef):
            out.append(e)
        elif isinstance(e, UnaryOp):
            _walk(e.operand)
        elif isinstance(e, BinaryOp):
            _walk(e.left)
            _walk(e.right)
        elif isinstance(e, IsNull):
            _walk(e.expr)
        elif isinstance(e, Between):
            _walk(e.expr)
            _walk(e.low)
            _walk(e.high)
        elif isinstance(e, InList):
            _walk(e.expr)
            for v in e.values:
                _walk(v)
        elif isinstance(e, CaseExpr):
            for w, t in e.whens:
                _walk(w)
                _walk(t)
            _walk(e.else_expr)
        elif isinstance(e, FuncCall):
            for a in e.args:
                _walk(a)
        elif isinstance(e, WindowExpr):
            _walk(e.func)
            for p in e.partition_by:
                _walk(p)
            for o in e.order_by:
                _walk(o.expr)
        elif isinstance(e, InSubquery):
            _walk(e.expr)
            if include_subqueries:
                _walk_stmt(e.subquery)
        elif isinstance(e, (Exists, ScalarSubquery)):
            if include_subqueries:
                _walk_stmt(e.subquery)

    def _walk_stmt(stmt: Any) -> None:
        for item in stmt.items:
            _walk(item.expr)
        for j in stmt.joins:
            _walk(j.on)
        _walk(stmt.where)
        for g in stmt.group_by:
            _walk(g)
        _walk(stmt.having)
        for o in stmt.order_by:
            _walk(o.expr)

    _walk(expr)
    return out


def expr_tables(expr: Expr, resolve_table: Callable[[ColumnRef], str | None]) -> set[str]:
    """Return the set of table aliases referenced by `expr`."""
    tables: set[str] = set()
    for ref in collect_col_refs(expr, include_subqueries=False):
        t = resolve_table(ref)
        if t is not None:
            tables.add(t)
    return tables


def is_null_rejecting(
    expr: Expr,
    nullable_tables: set[str],
    resolve_table: Callable[[ColumnRef], str | None],
) -> bool:
    """Conservatively return True iff `expr` can never evaluate to True when all
    columns belonging to `nullable_tables` are NULL."""

    def _all_null_eval(e: Expr) -> tuple[bool, Any]:
        """Return (is_definite_when_nullable_are_null, value_if_definite)."""
        if isinstance(e, Literal):
            return True, e.value
        if isinstance(e, ColumnRef):
            t = resolve_table(e)
            if t in nullable_tables:
                return True, None
            return False, None
        if isinstance(e, IsNull):
            ok, v = _all_null_eval(e.expr)
            if ok:
                res = v is None
                return True, (not res if e.negated else res)
            return False, None
        if isinstance(e, UnaryOp):
            ok, v = _all_null_eval(e.operand)
            if not ok:
                return False, None
            if v is None:
                return True, None
            if e.op == "NOT":
                return True, not v
            if e.op == "-":
                return True, -v
            if e.op == "+":
                return True, +v
            return False, None
        if isinstance(e, BinaryOp):
            lok, lv = _all_null_eval(e.left)
            rok, rv = _all_null_eval(e.right)
            if e.op == "AND":
                if (lok and lv is False) or (rok and rv is False):
                    return True, False
                if (lok and lv is None) or (rok and rv is None):
                    if lok and rok:
                        return True, None
                    # Even if the other side is True, True AND None == None; if False -> False.
                    return True, None
                if lok and rok:
                    return True, bool(lv and rv)
                return False, None
            if e.op == "OR":
                if (lok and lv is True) or (rok and rv is True):
                    return True, True
                if lok and rok:
                    if lv is None or rv is None:
                        return True, None
                    return True, False
                return False, None
            # Comparisons, arithmetic, LIKE are strict on NULL.
            if (lok and lv is None) or (rok and rv is None):
                return True, None
            return False, None
        if isinstance(e, Between):
            eok, ev = _all_null_eval(e.expr)
            if eok and ev is None:
                return True, None
            return False, None
        if isinstance(e, InList):
            if not e.values:
                return True, e.negated
            eok, ev = _all_null_eval(e.expr)
            if eok and ev is None:
                return True, None
            return False, None
        if isinstance(e, InSubquery):
            eok, ev = _all_null_eval(e.expr)
            if eok and ev is None:
                # Could still be True if NOT IN and subquery is empty! Be conservative.
                if e.negated:
                    return False, None
                return True, None
            return False, None
        if isinstance(e, CaseExpr):
            # Conservative: CASE can map NULL to True via WHEN x IS NULL THEN TRUE.
            return False, None
        return False, None

    ok, val = _all_null_eval(expr)
    return ok and (val is False or val is None)


def default_item_name(expr: Expr) -> str:
    if isinstance(expr, ColumnRef):
        return expr.name
    if isinstance(expr, FuncCall):
        return expr.name.lower()
    if isinstance(expr, WindowExpr):
        return expr.func.name.lower()
    return "expr"


def eval_expr(
    expr: Expr,
    row: Row,
    resolver: Callable[[ColumnRef, Row], Any],
    *,
    agg_values: dict[FuncCall, Any] | None = None,
    window_values: dict[WindowExpr, Any] | None = None,
    subquery_eval: Callable[[Expr, Row], Any] | None = None,
    alias_values: dict[str, Any] | None = None,
) -> Any:
    if agg_values and isinstance(expr, FuncCall) and expr in agg_values:
        return agg_values[expr]
    if window_values and isinstance(expr, WindowExpr) and expr in window_values:
        return window_values[expr]
    if isinstance(expr, Literal):
        return expr.value
    if isinstance(expr, ColumnRef):
        if alias_values is not None and expr.table is None and expr.name in alias_values:
            return alias_values[expr.name]
        return resolver(expr, row)
    if isinstance(expr, UnaryOp):
        v = eval_expr(
            expr.operand,
            row,
            resolver,
            agg_values=agg_values,
            window_values=window_values,
            subquery_eval=subquery_eval,
            alias_values=alias_values,
        )
        if v is None:
            return None
        if expr.op == "-":
            return -v
        if expr.op == "+":
            return +v
        if expr.op == "NOT":
            return not bool(v)
        raise QueryExecutionError(f"Unknown unary operator: {expr.op}")
    if isinstance(expr, BinaryOp):
        op = expr.op
        if op == "AND":
            lv = eval_expr(
                expr.left, row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            if lv is False:
                return False
            rv = eval_expr(
                expr.right, row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            if rv is False:
                return False
            if lv is None or rv is None:
                return None
            return True
        if op == "OR":
            lv = eval_expr(
                expr.left, row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            if lv is True:
                return True
            rv = eval_expr(
                expr.right, row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            if rv is True:
                return True
            if lv is None or rv is None:
                return None
            return False

        lv = eval_expr(
            expr.left, row, resolver,
            agg_values=agg_values, window_values=window_values,
            subquery_eval=subquery_eval, alias_values=alias_values,
        )
        rv = eval_expr(
            expr.right, row, resolver,
            agg_values=agg_values, window_values=window_values,
            subquery_eval=subquery_eval, alias_values=alias_values,
        )
        if lv is None or rv is None:
            return None
        if op == "+":
            return lv + rv
        if op == "-":
            return lv - rv
        if op == "*":
            return lv * rv
        if op == "/":
            return None if rv == 0 else lv / rv
        if op == "=":
            return lv == rv
        if op == "!=":
            return lv != rv
        if op == "<":
            return lv < rv
        if op == "<=":
            return lv <= rv
        if op == ">":
            return lv > rv
        if op == ">=":
            return lv >= rv
        if op == "LIKE":
            return like_match(str(lv), str(rv))
        if op == "NOT LIKE":
            return not like_match(str(lv), str(rv))
        raise QueryExecutionError(f"Unknown binary operator: {op}")
    if isinstance(expr, IsNull):
        v = eval_expr(
            expr.expr, row, resolver,
            agg_values=agg_values, window_values=window_values,
            subquery_eval=subquery_eval, alias_values=alias_values,
        )
        res = v is None
        return not res if expr.negated else res
    if isinstance(expr, Between):
        v = eval_expr(
            expr.expr, row, resolver,
            agg_values=agg_values, window_values=window_values,
            subquery_eval=subquery_eval, alias_values=alias_values,
        )
        lo = eval_expr(
            expr.low, row, resolver,
            agg_values=agg_values, window_values=window_values,
            subquery_eval=subquery_eval, alias_values=alias_values,
        )
        hi = eval_expr(
            expr.high, row, resolver,
            agg_values=agg_values, window_values=window_values,
            subquery_eval=subquery_eval, alias_values=alias_values,
        )
        # Three-valued equivalent: v >= lo AND v <= hi
        ge = None if (v is None or lo is None) else (v >= lo)
        le = None if (v is None or hi is None) else (v <= hi)
        if ge is False or le is False:
            res: bool | None = False
        elif ge is None or le is None:
            res = None
        else:
            res = True
        if res is None:
            return None
        return not res if expr.negated else res
    if isinstance(expr, InList):
        if not expr.values:
            return True if expr.negated else False
        lv = eval_expr(
            expr.expr, row, resolver,
            agg_values=agg_values, window_values=window_values,
            subquery_eval=subquery_eval, alias_values=alias_values,
        )
        saw_null = False
        matched = False
        for ve in expr.values:
            rv = eval_expr(
                ve, row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            if lv is None or rv is None:
                saw_null = True
            elif lv == rv:
                matched = True
                break
        if matched:
            return False if expr.negated else True
        if saw_null:
            return None
        return True if expr.negated else False
    if isinstance(expr, (Exists, InSubquery, ScalarSubquery)):
        if subquery_eval is None:
            raise QueryExecutionError(f"Subquery evaluation not available for {type(expr).__name__}")
        return subquery_eval(expr, row)
    if isinstance(expr, CaseExpr):
        for cond, then_e in expr.whens:
            cv = eval_expr(
                cond, row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            if cv is True:
                return eval_expr(
                    then_e, row, resolver,
                    agg_values=agg_values, window_values=window_values,
                    subquery_eval=subquery_eval, alias_values=alias_values,
                )
        if expr.else_expr is not None:
            return eval_expr(
                expr.else_expr, row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
        return None
    if isinstance(expr, FuncCall):
        name = expr.name
        if name == "COALESCE":
            for arg in expr.args:
                av = eval_expr(
                    arg, row, resolver,
                    agg_values=agg_values, window_values=window_values,
                    subquery_eval=subquery_eval, alias_values=alias_values,
                )
                if av is not None:
                    return av
            return None
        if name == "LOWER":
            av = eval_expr(
                expr.args[0], row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            return None if av is None else str(av).lower()
        if name == "UPPER":
            av = eval_expr(
                expr.args[0], row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            return None if av is None else str(av).upper()
        if name == "ABS":
            av = eval_expr(
                expr.args[0], row, resolver,
                agg_values=agg_values, window_values=window_values,
                subquery_eval=subquery_eval, alias_values=alias_values,
            )
            return None if av is None else abs(av)
        raise QueryExecutionError(f"Unsupported scalar function: {name}")
    raise QueryExecutionError(f"Unsupported expression node: {type(expr).__name__}")
