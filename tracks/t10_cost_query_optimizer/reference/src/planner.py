"""Cost-based SQL query planner with selectivity estimation, DP join ordering, and index selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sql_parser import (
    Between,
    BinaryOp,
    ColumnRef,
    Expr,
    InList,
    IsNull,
    JoinClause,
    SelectStmt,
    UnaryOp,
)
from storage import Catalog, ColumnStats, Table

from .expr import (
    QueryExecutionError,
    contains_subquery,
    eval_const,
    expr_tables,
    is_const_expr,
    is_null_rejecting,
    rewrite_or_to_in,
    split_conjuncts,
)


# ---------------------------------------------------------------------------
# Physical plan nodes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SeqScanPlan:
    table_name: str
    alias: str
    columns: tuple[str, ...]
    filter_exprs: tuple[Expr, ...]
    est_rows: float
    est_cost: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "SeqScan",
            "table": self.table_name,
            "alias": self.alias,
            "columns": list(self.columns),
            "filters": len(self.filter_exprs),
            "est_rows": round(self.est_rows, 2),
            "est_cost": round(self.est_cost, 2),
        }


@dataclass(frozen=True)
class IndexRangePlan:
    table_name: str
    alias: str
    index_name: str
    index_columns: tuple[str, ...]
    lo: tuple[Any, ...] | None
    hi: tuple[Any, ...] | None
    lo_inclusive: bool
    hi_inclusive: bool
    covering: bool
    columns: tuple[str, ...]
    residual_filters: tuple[Expr, ...]
    est_rows: float
    est_cost: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "IndexCoveringScan" if self.covering else "IndexRangeScan",
            "table": self.table_name,
            "alias": self.alias,
            "index": self.index_name,
            "lo": list(self.lo) if self.lo is not None else None,
            "hi": list(self.hi) if self.hi is not None else None,
            "lo_inclusive": self.lo_inclusive,
            "hi_inclusive": self.hi_inclusive,
            "covering": self.covering,
            "columns": list(self.columns),
            "residual_filters": len(self.residual_filters),
            "est_rows": round(self.est_rows, 2),
            "est_cost": round(self.est_cost, 2),
        }


@dataclass(frozen=True)
class IndexInPlan:
    table_name: str
    alias: str
    index_name: str
    index_columns: tuple[str, ...]
    key_tuples: tuple[tuple[Any, ...], ...]
    covering: bool
    columns: tuple[str, ...]
    residual_filters: tuple[Expr, ...]
    est_rows: float
    est_cost: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "IndexInScan",
            "table": self.table_name,
            "alias": self.alias,
            "index": self.index_name,
            "probes": len(self.key_tuples),
            "covering": self.covering,
            "columns": list(self.columns),
            "residual_filters": len(self.residual_filters),
            "est_rows": round(self.est_rows, 2),
            "est_cost": round(self.est_cost, 2),
        }


ScanPlan = SeqScanPlan | IndexRangePlan | IndexInPlan


@dataclass(frozen=True)
class JoinPlan:
    join_type: str  # "INNER" or "LEFT"
    left: PlanNode
    right: PlanNode
    equi_pairs: tuple[tuple[Expr, Expr], ...]  # (left_expr, right_expr)
    residual_on: tuple[Expr, ...]
    build_side: str  # "left", "right", or "inlj"
    est_rows: float
    est_cost: float
    inlj_index: str | None = None
    inlj_key_exprs: tuple[Expr, ...] = ()
    inlj_right_filter: tuple[Expr, ...] = ()
    inlj_covering: bool = False

    def to_dict(self) -> dict[str, Any]:
        op = "IndexNestedLoopJoin" if self.build_side == "inlj" else ("HashJoin" if self.equi_pairs else "NestedLoopJoin")
        d: dict[str, Any] = {
            "op": op,
            "join_type": self.join_type,
            "build_side": self.build_side,
            "equi_keys": len(self.equi_pairs),
            "residual_on": len(self.residual_on),
            "est_rows": round(self.est_rows, 2),
            "est_cost": round(self.est_cost, 2),
            "left": self.left.to_dict(),
            "right": self.right.to_dict(),
        }
        if self.inlj_index is not None:
            d["inlj_index"] = self.inlj_index
        return d


PlanNode = ScanPlan | JoinPlan


def plan_tables(node: PlanNode) -> set[str]:
    if isinstance(node, JoinPlan):
        return plan_tables(node.left) | plan_tables(node.right)
    return {node.alias}


# ---------------------------------------------------------------------------
# Scope resolver helper
# ---------------------------------------------------------------------------


class ScopeInfo:
    """Maps table aliases in a SELECT block to their Catalog Table objects."""

    def __init__(self, alias_to_table: dict[str, Table], alias_order: list[str]) -> None:
        self.alias_to_table = alias_to_table
        self.alias_order = alias_order
        self._col_to_aliases: dict[str, list[str]] = {}
        for alias in alias_order:
            for col in alias_to_table[alias].columns:
                self._col_to_aliases.setdefault(col, []).append(alias)

    def resolve_table(self, ref: ColumnRef) -> str | None:
        if ref.table is not None:
            t = ref.table.lower()
            if t in self.alias_to_table:
                tbl = self.alias_to_table[t]
                if ref.name in tbl.columns:
                    return t
                raise QueryExecutionError(f"Unknown column {ref.table}.{ref.name}")
            return None  # Might be correlated outer reference
        matches = self._col_to_aliases.get(ref.name, [])
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise QueryExecutionError(f"Ambiguous column reference: {ref.name}")
        return None  # Might be correlated outer reference

    def has_local_ref(self, ref: ColumnRef) -> bool:
        return self.resolve_table(ref) is not None


# ---------------------------------------------------------------------------
# Selectivity & cardinality estimation using ColumnStats
# ---------------------------------------------------------------------------


def _clamp_sel(sel: float) -> float:
    if sel < 0.0:
        return 0.0
    if sel > 1.0:
        return 1.0
    return sel


def estimate_eq_selectivity(stats: ColumnStats, value: Any) -> float:
    if stats.row_count == 0:
        return 0.0
    if value is None:
        return 0.0  # SQL `col = NULL` is always UNKNOWN
    non_null_frac = 1.0 - stats.null_fraction
    if stats.ndv == 0 or non_null_frac <= 0.0:
        return 0.0

    # Check MCV list first for exact frequency on skewed columns!
    mcv_mass = 0.0
    for mval, mcnt in stats.mcv:
        if mval == value:
            return _clamp_sel(mcnt / stats.row_count)
        mcv_mass += mcnt / stats.row_count

    # Outside min/max domain => very low (0 rows in exact snapshot, small epsilon guard).
    if stats.min_val is not None and stats.max_val is not None:
        try:
            if value < stats.min_val or value > stats.max_val:
                return 0.0
        except TypeError:
            return 0.0

    rem_ndv = max(1, stats.ndv - len(stats.mcv))
    rem_mass = max(0.0, non_null_frac - mcv_mass)
    if rem_mass <= 0.0:
        return 1.0 / stats.row_count
    return _clamp_sel(max(1.0 / stats.row_count, rem_mass / rem_ndv))


def _bucket_fraction(lo_b: Any, hi_b: Any, lo: Any, hi: Any, lo_inc: bool, hi_inc: bool) -> float:
    """Fraction of a histogram bucket [lo_b, hi_b] overlapping the requested range."""
    try:
        if lo is not None:
            if lo_b > lo or (lo_b == lo and lo_inc):
                pass
            elif hi_b < lo or (hi_b == lo and not lo_inc):
                return 0.0
        if hi is not None:
            if hi_b < hi or (hi_b == hi and hi_inc):
                pass
            elif lo_b > hi or (lo_b == hi and not hi_inc):
                return 0.0

        # If bucket is numeric, linearly interpolate overlap.
        if isinstance(lo_b, (int, float)) and isinstance(hi_b, (int, float)):
            if lo_b == hi_b:
                if lo is not None and (lo_b < lo or (lo_b == lo and not lo_inc)):
                    return 0.0
                if hi is not None and (hi_b > hi or (hi_b == hi and not hi_inc)):
                    return 0.0
                return 1.0
            eff_lo = lo_b
            eff_hi = hi_b
            if lo is not None and isinstance(lo, (int, float)):
                eff_lo = max(eff_lo, lo)
            if hi is not None and isinstance(hi, (int, float)):
                eff_hi = min(eff_hi, hi)
            if eff_hi < eff_lo:
                return 0.0
            span = hi_b - lo_b
            return _clamp_sel((eff_hi - eff_lo) / span)
        # Non-numeric bucket: approximate overlap.
        return 0.5
    except TypeError:
        return 0.5


def estimate_range_selectivity(
    stats: ColumnStats,
    lo: Any = None,
    hi: Any = None,
    lo_inc: bool = True,
    hi_inc: bool = True,
) -> float:
    if stats.row_count == 0 or stats.ndv == 0:
        return 0.0
    if lo is None and hi is None:
        return 1.0 - stats.null_fraction
    try:
        if lo is not None and hi is not None:
            if lo > hi:
                return 0.0
            if lo == hi:
                return estimate_eq_selectivity(stats, lo) if (lo_inc and hi_inc) else 0.0
    except TypeError:
        return 0.25

    if not stats.histogram:
        return 0.25

    matched = 0.0
    for b_lo, b_hi, b_cnt in stats.histogram:
        # Exact single-value bucket check
        if b_lo == b_hi:
            try:
                ok_lo = lo is None or (b_lo >= lo if lo_inc else b_lo > lo)
                ok_hi = hi is None or (b_hi <= hi if hi_inc else b_hi < hi)
                if ok_lo and ok_hi:
                    matched += b_cnt
            except TypeError:
                matched += b_cnt * 0.5
        else:
            matched += b_cnt * _bucket_fraction(b_lo, b_hi, lo, hi, lo_inc, hi_inc)

    return _clamp_sel(matched / stats.row_count)


def estimate_predicate_selectivity(
    expr: Expr,
    table: Table,
    alias: str,
    resolve_table: Any,
) -> float:
    if isinstance(expr, IsNull):
        if isinstance(expr.expr, ColumnRef) and resolve_table(expr.expr) == alias:
            st = table.column_stats(expr.expr.name)
            return (1.0 - st.null_fraction) if expr.negated else st.null_fraction
        return 0.9 if expr.negated else 0.1

    if isinstance(expr, Between):
        if (
            isinstance(expr.expr, ColumnRef)
            and resolve_table(expr.expr) == alias
            and is_const_expr(expr.low)
            and is_const_expr(expr.high)
        ):
            st = table.column_stats(expr.expr.name)
            lo_v = eval_const(expr.low)
            hi_v = eval_const(expr.high)
            if lo_v is None or hi_v is None:
                return 0.0
            sel = estimate_range_selectivity(st, lo_v, hi_v, True, True)
            return (1.0 - st.null_fraction - sel) if expr.negated else sel
        return 0.25

    if isinstance(expr, InList):
        if not expr.values:
            return 1.0 if expr.negated else 0.0
        if (
            isinstance(expr.expr, ColumnRef)
            and resolve_table(expr.expr) == alias
            and all(is_const_expr(v) for v in expr.values)
        ):
            st = table.column_stats(expr.expr.name)
            vals = [eval_const(v) for v in expr.values]
            has_null = any(v is None for v in vals)
            uniq = []
            seen = set()
            for v in vals:
                if v is not None and v not in seen:
                    seen.add(v)
                    uniq.append(v)
            sel = _clamp_sel(sum(estimate_eq_selectivity(st, v) for v in uniq))
            if expr.negated:
                return 0.0 if has_null else max(0.0, 1.0 - st.null_fraction - sel)
            return sel
        return 0.2

    if isinstance(expr, UnaryOp) and expr.op == "NOT":
        inner = estimate_predicate_selectivity(expr.operand, table, alias, resolve_table)
        return _clamp_sel(1.0 - inner)

    if isinstance(expr, BinaryOp):
        op = expr.op
        if op == "AND":
            return _clamp_sel(
                estimate_predicate_selectivity(expr.left, table, alias, resolve_table)
                * estimate_predicate_selectivity(expr.right, table, alias, resolve_table)
            )
        if op == "OR":
            p1 = estimate_predicate_selectivity(expr.left, table, alias, resolve_table)
            p2 = estimate_predicate_selectivity(expr.right, table, alias, resolve_table)
            return _clamp_sel(p1 + p2 - p1 * p2)
        if op in ("=", "!=", "<", "<=", ">", ">="):
            col_ref: ColumnRef | None = None
            val_expr: Expr | None = None
            eff_op = op
            if isinstance(expr.left, ColumnRef) and resolve_table(expr.left) == alias and is_const_expr(expr.right):
                col_ref, val_expr = expr.left, expr.right
            elif isinstance(expr.right, ColumnRef) and resolve_table(expr.right) == alias and is_const_expr(expr.left):
                col_ref, val_expr = expr.right, expr.left
                eff_op = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(op, op)
            if col_ref is not None and val_expr is not None:
                st = table.column_stats(col_ref.name)
                val = eval_const(val_expr)
                if val is None:
                    return 0.0
                if eff_op == "=":
                    return estimate_eq_selectivity(st, val)
                if eff_op == "!=":
                    return _clamp_sel(1.0 - st.null_fraction - estimate_eq_selectivity(st, val))
                if eff_op == ">":
                    return estimate_range_selectivity(st, lo=val, hi=None, lo_inc=False)
                if eff_op == ">=":
                    return estimate_range_selectivity(st, lo=val, hi=None, lo_inc=True)
                if eff_op == "<":
                    return estimate_range_selectivity(st, lo=None, hi=val, hi_inc=False)
                if eff_op == "<=":
                    return estimate_range_selectivity(st, lo=None, hi=val, hi_inc=True)
        if op in ("LIKE", "NOT LIKE"):
            return 0.15 if op == "LIKE" else 0.85

    return 0.35


# ---------------------------------------------------------------------------
# Index extraction & access path selection
# ---------------------------------------------------------------------------


def _extract_col_bounds(
    predicates: list[Expr],
    alias: str,
    resolve_table: Any,
) -> tuple[
    dict[str, Any],
    dict[str, tuple[Any, bool]],
    dict[str, tuple[Any, bool]],
    dict[str, tuple[Any, ...]],
    set[str],
]:
    """Extract constant equality, lower/upper range, and IN-list bounds per column."""
    eq_bounds: dict[str, Any] = {}
    lo_bounds: dict[str, tuple[Any, bool]] = {}
    hi_bounds: dict[str, tuple[Any, bool]] = {}
    in_bounds: dict[str, tuple[Any, ...]] = {}
    impossible_cols: set[str] = set()

    def _tighten_lo(col: str, val: Any, inc: bool) -> None:
        if val is None:
            impossible_cols.add(col)
            return
        cur = lo_bounds.get(col)
        if cur is None:
            lo_bounds[col] = (val, inc)
            return
        cv, cinc = cur
        try:
            if val > cv or (val == cv and not inc and cinc):
                lo_bounds[col] = (val, inc)
        except TypeError:
            pass

    def _tighten_hi(col: str, val: Any, inc: bool) -> None:
        if val is None:
            impossible_cols.add(col)
            return
        cur = hi_bounds.get(col)
        if cur is None:
            hi_bounds[col] = (val, inc)
            return
        cv, cinc = cur
        try:
            if val < cv or (val == cv and not inc and cinc):
                hi_bounds[col] = (val, inc)
        except TypeError:
            pass

    for raw in predicates:
        pred = rewrite_or_to_in(raw)
        if isinstance(pred, BinaryOp) and pred.op in ("=", "<", "<=", ">", ">="):
            col_ref: ColumnRef | None = None
            val_expr: Expr | None = None
            op = pred.op
            if isinstance(pred.left, ColumnRef) and resolve_table(pred.left) == alias and is_const_expr(pred.right):
                col_ref, val_expr = pred.left, pred.right
            elif isinstance(pred.right, ColumnRef) and resolve_table(pred.right) == alias and is_const_expr(pred.left):
                col_ref, val_expr = pred.right, pred.left
                op = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(op, op)
            if col_ref is not None and val_expr is not None:
                val = eval_const(val_expr)
                col = col_ref.name
                if val is None:
                    impossible_cols.add(col)
                elif op == "=":
                    if col in eq_bounds and eq_bounds[col] != val:
                        impossible_cols.add(col)
                    else:
                        eq_bounds[col] = val
                elif op == ">=":
                    _tighten_lo(col, val, True)
                elif op == ">":
                    _tighten_lo(col, val, False)
                elif op == "<=":
                    _tighten_hi(col, val, True)
                elif op == "<":
                    _tighten_hi(col, val, False)
        elif isinstance(pred, Between) and not pred.negated:
            if (
                isinstance(pred.expr, ColumnRef)
                and resolve_table(pred.expr) == alias
                and is_const_expr(pred.low)
                and is_const_expr(pred.high)
            ):
                col = pred.expr.name
                _tighten_lo(col, eval_const(pred.low), True)
                _tighten_hi(col, eval_const(pred.high), True)
        elif isinstance(pred, InList) and not pred.negated:
            if (
                isinstance(pred.expr, ColumnRef)
                and resolve_table(pred.expr) == alias
                and pred.values
                and all(is_const_expr(v) for v in pred.values)
            ):
                col = pred.expr.name
                vals = []
                seen = set()
                for ve in pred.values:
                    v = eval_const(ve)
                    if v is not None and v not in seen:
                        seen.add(v)
                        vals.append(v)
                if not vals:
                    impossible_cols.add(col)
                elif col not in in_bounds or len(vals) < len(in_bounds[col]):
                    in_bounds[col] = tuple(vals)

    return eq_bounds, lo_bounds, hi_bounds, in_bounds, impossible_cols


def choose_access_path(
    table: Table,
    alias: str,
    predicates: list[Expr],
    needed_cols: set[str],
    resolve_table: Any,
) -> ScanPlan:
    # Ensure rewritten OR-to-IN expressions are evaluated cleanly without losing semantics.
    rewritten_preds = [rewrite_or_to_in(p) for p in predicates]
    cols = tuple(sorted(c for c in needed_cols if c in table.columns))
    col_set = set(cols)

    # Estimate overall post-filter selectivity.
    total_sel = 1.0
    for p in rewritten_preds:
        total_sel *= estimate_predicate_selectivity(p, table, alias, resolve_table)
    est_filtered_rows = max(0.0, table.row_count * total_sel)

    # Base sequential scan cost.
    seq_cost = float(table.row_count) + 0.02 * table.row_count * len(cols)
    best: ScanPlan = SeqScanPlan(
        table_name=table.name,
        alias=alias,
        columns=cols,
        filter_exprs=tuple(rewritten_preds),
        est_rows=est_filtered_rows,
        est_cost=seq_cost,
    )

    if table.row_count == 0 or not table.indexes:
        return best

    eq_bounds, lo_bounds, hi_bounds, in_bounds, impossible_cols = _extract_col_bounds(
        rewritten_preds, alias, resolve_table
    )

    # If a single-column constant predicate is contradictory (e.g. x = 1 AND x = 2),
    # return a zero-row index lookup on any index (or cheap empty seq plan).
    if impossible_cols:
        first_idx = next(iter(table.indexes.values()))
        covering = col_set.issubset(first_idx.columns)
        return IndexRangePlan(
            table_name=table.name,
            alias=alias,
            index_name=first_idx.name,
            index_columns=first_idx.columns,
            lo=(None,),
            hi=(None,),
            lo_inclusive=True,
            hi_inclusive=True,
            covering=covering,
            columns=cols,
            residual_filters=tuple(rewritten_preds),
            est_rows=0.0,
            est_cost=1.0,
        )

    for idx in table.indexes.values():
        idx_cols = idx.columns
        covering = col_set.issubset(idx_cols)

        # Case 1: Covering index with no predicates (avoids table_fetches, matches scan cost cleanly).
        # Prefer covering index scan only when there are predicates OR full coverage helps.
        # Case 2: Prefix equality + optional range bound on next column.
        eq_prefix: list[Any] = []
        range_col: str | None = None
        for col in idx_cols:
            if col in eq_bounds:
                eq_prefix.append(eq_bounds[col])
            elif col in lo_bounds or col in hi_bounds:
                range_col = col
                break
            else:
                break

        if eq_prefix or range_col is not None:
            # Estimate rows yielded by the index lookup itself (before residual filters).
            idx_sel = 1.0
            for i, val in enumerate(eq_prefix):
                st = table.column_stats(idx_cols[i])
                idx_sel *= estimate_eq_selectivity(st, val)

            lo_tup: tuple[Any, ...] | None
            hi_tup: tuple[Any, ...] | None
            lo_inc = True
            hi_inc = True

            if range_col is not None:
                lo_info = lo_bounds.get(range_col)
                hi_info = hi_bounds.get(range_col)
                st = table.column_stats(range_col)
                lo_v = lo_info[0] if lo_info else None
                lo_inc = lo_info[1] if lo_info else True
                hi_v = hi_info[0] if hi_info else None
                hi_inc = hi_info[1] if hi_info else True
                idx_sel *= estimate_range_selectivity(st, lo_v, hi_v, lo_inc, hi_inc)

                lo_tup = tuple(eq_prefix + [lo_v]) if lo_v is not None else (tuple(eq_prefix) if eq_prefix else None)
                hi_tup = tuple(eq_prefix + [hi_v]) if hi_v is not None else (tuple(eq_prefix) if eq_prefix else None)
            else:
                lo_tup = tuple(eq_prefix)
                hi_tup = tuple(eq_prefix)

            est_idx_rows = table.row_count * _clamp_sel(idx_sel)
            # Only choose index when selective (avoid thrashing on unselective >40% filters).
            # Covering indexes have zero table_fetches so allow slightly higher threshold.
            sel_limit = 0.55 if covering else 0.40
            if (est_idx_rows / table.row_count) <= sel_limit:
                fetch_factor = 1.0 if covering else 1.85
                col_factor = 0.02 * len(cols)
                cost = 1.0 + est_idx_rows * (fetch_factor + col_factor)
                # Tiny tie-break preference for covering index and longer prefix match.
                if covering:
                    cost -= 0.1
                cost -= 0.01 * (len(eq_prefix) + (1 if range_col else 0))

                # Always keep predicates as residual filters? Even safer for correctness;
                # Wait: make sure residual columns are in `cols`! They already are because
                # projection pruning collects every column referenced in WHERE.
                if cost < best.est_cost:
                    best = IndexRangePlan(
                        table_name=table.name,
                        alias=alias,
                        index_name=idx.name,
                        index_columns=idx_cols,
                        lo=lo_tup,
                        hi=hi_tup,
                        lo_inclusive=lo_inc,
                        hi_inclusive=hi_inc,
                        covering=covering,
                        columns=cols,
                        residual_filters=tuple(rewritten_preds),
                        est_rows=min(est_filtered_rows, est_idx_rows),
                        est_cost=cost,
                    )

        # Case 3: IN (const_list) on leading column (or right after equality prefix!)
        next_pos = len(eq_prefix)
        if next_pos < len(idx_cols) and idx_cols[next_pos] in in_bounds:
            in_col = idx_cols[next_pos]
            in_vals = in_bounds[in_col]
            prefix_sel = 1.0
            for i, val in enumerate(eq_prefix):
                prefix_sel *= estimate_eq_selectivity(table.column_stats(idx_cols[i]), val)
            st_in = table.column_stats(in_col)
            in_sel = _clamp_sel(sum(estimate_eq_selectivity(st_in, v) for v in in_vals))
            est_idx_rows = table.row_count * prefix_sel * in_sel
            sel_limit = 0.50 if covering else 0.35
            if (est_idx_rows / table.row_count) <= sel_limit and len(in_vals) <= 64:
                fetch_factor = 1.0 if covering else 1.85
                cost = float(len(in_vals)) + est_idx_rows * (fetch_factor + 0.02 * len(cols))
                if covering:
                    cost -= 0.1
                if cost < best.est_cost:
                    key_tuples = tuple(tuple(eq_prefix + [v]) for v in in_vals)
                    best = IndexInPlan(
                        table_name=table.name,
                        alias=alias,
                        index_name=idx.name,
                        index_columns=idx_cols,
                        key_tuples=key_tuples,
                        covering=covering,
                        columns=cols,
                        residual_filters=tuple(rewritten_preds),
                        est_rows=min(est_filtered_rows, est_idx_rows),
                        est_cost=cost,
                    )

        # Case 4: Full covering index scan when no predicates beat seq scan and index covers all needed cols
        # (only saves if we want covering read; scan() has table_fetches=0 too, so keep seq scan
        # as default for full-table reads).

    return best


# ---------------------------------------------------------------------------
# Join cardinality & DP join ordering
# ---------------------------------------------------------------------------


def _extract_equi_pairs(
    exprs: list[Expr],
    left_tables: set[str],
    right_tables: set[str],
    resolve_table: Any,
) -> tuple[list[tuple[Expr, Expr]], list[Expr]]:
    equi: list[tuple[Expr, Expr]] = []
    residual: list[Expr] = []
    for e in exprs:
        if isinstance(e, BinaryOp) and e.op == "=" and not contains_subquery(e):
            lt = expr_tables(e.left, resolve_table)
            rt = expr_tables(e.right, resolve_table)
            if lt and rt and lt <= left_tables and rt <= right_tables:
                equi.append((e.left, e.right))
                continue
            if lt and rt and rt <= left_tables and lt <= right_tables:
                equi.append((e.right, e.left))
                continue
        residual.append(e)
    return equi, residual


def _estimate_join_rows(
    left_rows: float,
    right_rows: float,
    equi_pairs: list[tuple[Expr, Expr]],
    residual: list[Expr],
    scope: ScopeInfo,
    is_left_outer: bool = False,
) -> float:
    if left_rows == 0.0 or right_rows == 0.0:
        return left_rows if is_left_outer else 0.0
    if not equi_pairs:
        est = left_rows * right_rows
        if residual:
            est *= 0.35 ** min(len(residual), 3)
        return max(left_rows, est) if is_left_outer else est

    # Take the most selective equi-join key to avoid under-estimating correlated FK joins.
    best_denom = 1.0
    null_survival = 1.0
    for le, re_ in equi_pairs:
        l_ndv = 1
        r_ndv = 1
        l_nn = 1.0
        r_nn = 1.0
        if isinstance(le, ColumnRef):
            lt = scope.resolve_table(le)
            if lt is not None:
                st = scope.alias_to_table[lt].column_stats(le.name)
                l_ndv = max(1, st.ndv)
                l_nn = 1.0 - st.null_fraction
        if isinstance(re_, ColumnRef):
            rt = scope.resolve_table(re_)
            if rt is not None:
                st = scope.alias_to_table[rt].column_stats(re_.name)
                r_ndv = max(1, st.ndv)
                r_nn = 1.0 - st.null_fraction
        denom = float(max(l_ndv, r_ndv))
        if denom > best_denom:
            best_denom = denom
            null_survival = l_nn * r_nn

    est = (left_rows * right_rows * null_survival) / best_denom
    if residual:
        est *= 0.35 ** min(len(residual), 3)
    if is_left_outer:
        return max(left_rows, est)
    return max(0.0, est)


def _hash_join_cost(
    left: PlanNode,
    right: PlanNode,
    equi_pairs: list[tuple[Expr, Expr]],
    est_rows: float,
    force_right_build: bool = False,
) -> tuple[float, str]:
    if not equi_pairs:
        # Nested-loop join penalty! Strongly discourages Cartesian products.
        cost = left.est_cost + right.est_cost + left.est_rows * right.est_rows * 2.0
        return cost, "right"

    if force_right_build:
        build_side = "right"
        build_rows = right.est_rows
        probe_rows = left.est_rows
    elif left.est_rows <= right.est_rows:
        build_side = "left"
        build_rows = left.est_rows
        probe_rows = right.est_rows
    else:
        build_side = "right"
        build_rows = right.est_rows
        probe_rows = left.est_rows

    # Build hash table + probe + emit output.
    cost = left.est_cost + right.est_cost + build_rows * 1.4 + probe_rows * 1.0 + est_rows * 0.25
    return cost, build_side


def _best_inlj_option(
    outer: PlanNode,
    inner: PlanNode,
    equi_pairs: list[tuple[Expr, Expr]],
    residual: list[Expr],
    scope: ScopeInfo,
    join_type: str,
    est_rows: float,
) -> JoinPlan | None:
    """If `inner` is a base table with an index matching equi-join key prefix and
    estimated index probes beat scanning `inner`, return an INLJ JoinPlan."""
    if not equi_pairs or not isinstance(inner, (SeqScanPlan, IndexRangePlan, IndexInPlan)):
        return None
    if outer.est_rows > 2500:
        # Large outer driving side: HashJoin scanning inner once is generally better.
        return None

    inner_tbl = scope.alias_to_table[inner.alias]
    if not inner_tbl.indexes or inner_tbl.row_count == 0:
        return None

    # Map inner column name -> outer lookup expression
    col_to_outer: dict[str, Expr] = {}
    for le, re_ in equi_pairs:
        if isinstance(re_, ColumnRef) and scope.resolve_table(re_) == inner.alias:
            col_to_outer.setdefault(re_.name, le)
    if not col_to_outer:
        return None

    inner_cols = set(inner.columns)
    inner_filters = list(inner.filter_exprs) if isinstance(inner, SeqScanPlan) else list(inner.residual_filters)
    best: JoinPlan | None = None

    for idx in inner_tbl.indexes.values():
        key_exprs: list[Expr] = []
        matched_cols: list[str] = []
        for ic in idx.columns:
            if ic in col_to_outer:
                key_exprs.append(col_to_outer[ic])
                matched_cols.append(ic)
            else:
                break
        if not key_exprs:
            continue

        # Estimate rows fetched per outer probe.
        if idx.unique and len(matched_cols) == len(idx.columns):
            matches_per_probe = 1.0
        else:
            sel = 1.0
            for mc in matched_cols:
                st = inner_tbl.column_stats(mc)
                ndv = max(1, st.ndv)
                sel *= (1.0 - st.null_fraction) / ndv
            matches_per_probe = max(1.0, inner_tbl.row_count * sel)

        covering = inner_cols.issubset(idx.columns)
        total_probe_rows = outer.est_rows * matches_per_probe
        # Only choose INLJ when probes scan substantially fewer rows than `inner`'s own scan plan.
        if total_probe_rows >= inner_tbl.row_count * 0.45 and total_probe_rows >= inner.est_cost * 0.7:
            continue

        fetch_factor = 1.0 if covering else 1.85
        # Cost replaces inner.est_cost with outer.est_rows index probes.
        cost = (
            outer.est_cost
            + outer.est_rows * (1.0 + matches_per_probe * (fetch_factor + 0.02 * len(inner_cols)))
            + est_rows * 0.15
        )
        if covering:
            cost -= 0.05
        # Keep non-equi residual plus any equi-pairs not covered by the index prefix.
        covered_set = set(matched_cols)
        extra_resid = list(residual)
        for le, re_ in equi_pairs:
            if not (isinstance(re_, ColumnRef) and scope.resolve_table(re_) == inner.alias and re_.name in covered_set):
                extra_resid.append(BinaryOp("=", le, re_))

        cand = JoinPlan(
            join_type=join_type,
            left=outer,
            right=inner,
            equi_pairs=tuple(equi_pairs),
            residual_on=tuple(extra_resid),
            build_side="inlj",
            est_rows=est_rows,
            est_cost=cost,
            inlj_index=idx.name,
            inlj_key_exprs=tuple(key_exprs),
            inlj_right_filter=tuple(inner_filters),
            inlj_covering=covering,
        )
        if best is None or cand.est_cost < best.est_cost:
            best = cand

    return best


def _choose_join_plan(
    left: PlanNode,
    right: PlanNode,
    equi_pairs: list[tuple[Expr, Expr]],
    residual: list[Expr],
    scope: ScopeInfo,
    join_type: str = "INNER",
) -> JoinPlan:
    is_left = join_type == "LEFT"
    est = _estimate_join_rows(left.est_rows, right.est_rows, equi_pairs, residual, scope, is_left_outer=is_left)
    hj_cost, bside = _hash_join_cost(left, right, equi_pairs, est, force_right_build=is_left)
    best = JoinPlan(join_type, left, right, tuple(equi_pairs), tuple(residual), bside, est, hj_cost)

    inlj_lr = _best_inlj_option(left, right, equi_pairs, residual, scope, join_type, est)
    if inlj_lr is not None and inlj_lr.est_cost < best.est_cost:
        best = inlj_lr

    if not is_left:
        flipped_equi = [(r, l) for l, r in equi_pairs]
        inlj_rl = _best_inlj_option(right, left, flipped_equi, residual, scope, "INNER", est)
        if inlj_rl is not None and inlj_rl.est_cost < best.est_cost:
            best = inlj_rl

    return best


def _order_inner_joins_dp(
    scans: list[ScanPlan],
    join_preds: list[Expr],
    scope: ScopeInfo,
) -> PlanNode:
    """System-R style subset DP join ordering for a connected group of INNER-joined tables."""
    n = len(scans)
    if n == 1:
        return scans[0]

    # Fallback greedy order if more than 8 tables in one inner-join block.
    if n > 8:
        cur: PlanNode = scans[0]
        remaining = list(scans[1:])
        while remaining:
            cur_tbls = plan_tables(cur)
            best_i = 0
            best_node: JoinPlan | None = None
            for i, cand in enumerate(remaining):
                cand_tbls = {cand.alias}
                rel_preds = [
                    p for p in join_preds
                    if expr_tables(p, scope.resolve_table) <= (cur_tbls | cand_tbls)
                    and not (expr_tables(p, scope.resolve_table) <= cur_tbls)
                    and not (expr_tables(p, scope.resolve_table) <= cand_tbls)
                ]
                equi, resid = _extract_equi_pairs(rel_preds, cur_tbls, cand_tbls, scope.resolve_table)
                node = _choose_join_plan(cur, cand, equi, resid, scope, "INNER")
                if best_node is None or node.est_cost < best_node.est_cost:
                    best_node = node
                    best_i = i
            assert best_node is not None
            cur = best_node
            remaining.pop(best_i)
        return cur

    # Subset DP over bitmasks 1..(1<<n)-1
    dp: dict[int, PlanNode] = {}
    table_bits = {s.alias: (1 << i) for i, s in enumerate(scans)}
    for i, s in enumerate(scans):
        dp[1 << i] = s

    # Precompute bitmask of each predicate
    pred_masks: list[tuple[int, Expr]] = []
    for p in join_preds:
        ts = expr_tables(p, scope.resolve_table)
        mask = 0
        for t in ts:
            if t in table_bits:
                mask |= table_bits[t]
        if mask:
            pred_masks.append((mask, p))

    # Group masks by popcount for clean bottom-up DP.
    full = (1 << n) - 1
    by_size: list[list[int]] = [[] for _ in range(n + 1)]
    for m in range(1, full + 1):
        by_size[m.bit_count()].append(m)

    for size in range(2, n + 1):
        for mask in by_size[size]:
            best_plan: JoinPlan | None = None
            # Enumerate non-empty proper subsets; avoid symmetric duplicates by fixing lowest bit in left.
            sub = (mask - 1) & mask
            low_bit = mask & -mask
            while sub > 0:
                if (sub & low_bit) != 0:
                    other = mask ^ sub
                    left = dp.get(sub)
                    right = dp.get(other)
                    if left is not None and right is not None:
                        rel_preds = [
                            p for pmask, p in pred_masks
                            if (pmask & mask) == pmask
                            and (pmask & sub) != 0
                            and (pmask & other) != 0
                        ]
                        lt = plan_tables(left)
                        rt = plan_tables(right)
                        equi, resid = _extract_equi_pairs(rel_preds, lt, rt, scope.resolve_table)
                        cand = _choose_join_plan(left, right, equi, resid, scope, "INNER")
                        if best_plan is None or cand.est_cost < best_plan.est_cost:
                            best_plan = cand
                sub = (sub - 1) & mask
            if best_plan is not None:
                dp[mask] = best_plan

    return dp[full]


# ---------------------------------------------------------------------------
# Top-level FROM / JOIN / WHERE planning for a SelectStmt
# ---------------------------------------------------------------------------


@dataclass
class PlannedFrom:
    root: PlanNode
    scope: ScopeInfo
    post_where: list[Expr]  # Remaining WHERE conjuncts (multi-table, subqueries, or outer-join-unsafe)
    table_aliases: list[str]
    needed_cols: dict[str, set[str]]


def plan_from_where(
    stmt: SelectStmt,
    catalog: Catalog,
    needed_cols_by_alias: dict[str, set[str]],
    extra_where_conjuncts: list[Expr] | None = None,
) -> PlannedFrom:
    if stmt.from_table is None:
        raise QueryExecutionError("FROM clause required")

    # Build table list and normalize RIGHT JOIN -> flipped LEFT JOIN
    base_alias = stmt.from_table.effective_name.lower()
    base_tbl = catalog.get_table(stmt.from_table.name)
    alias_to_table: dict[str, Table] = {base_alias: base_tbl}
    alias_order: list[str] = [base_alias]

    # Represents a linear join sequence: left_items[0] JOIN_1 item_1 JOIN_2 item_2 ...
    # If a RIGHT JOIN appears, swap the accumulated left side with the new right table as a LEFT JOIN!
    steps: list[tuple[str, str, list[Expr]]] = []  # (join_type, right_alias, on_conjuncts)
    # Wait: if RIGHT JOIN flips a whole prefix, keep a tree of logical join nodes instead.
    @dataclass
    class _LNode:
        alias: str | None = None  # leaf
        join_type: str | None = None  # "INNER" | "LEFT"
        left: _LNode | None = None
        right: _LNode | None = None
        on_preds: list[Expr] | None = None

        def tables(self) -> set[str]:
            if self.alias is not None:
                return {self.alias}
            assert self.left is not None and self.right is not None
            return self.left.tables() | self.right.tables()

    tree = _LNode(alias=base_alias)
    for j in stmt.joins:
        ja = j.table.effective_name.lower()
        if ja in alias_to_table:
            raise QueryExecutionError(f"Duplicate table alias: {ja}")
        alias_to_table[ja] = catalog.get_table(j.table.name)
        alias_order.append(ja)
        on_list = split_conjuncts(j.on)
        leaf = _LNode(alias=ja)
        if j.join_type == "RIGHT":
            tree = _LNode(join_type="LEFT", left=leaf, right=tree, on_preds=on_list)
        else:
            tree = _LNode(join_type=j.join_type, left=tree, right=leaf, on_preds=on_list)

    scope = ScopeInfo(alias_to_table, alias_order)

    where_conjuncts = split_conjuncts(stmt.where)
    if extra_where_conjuncts:
        where_conjuncts.extend(extra_where_conjuncts)

    # Fixed-point outer-join simplification: LEFT JOIN -> INNER JOIN when WHERE is null-rejecting
    # on any table in the nullable (right) subtree!
    def _simplify_left_joins(node: _LNode, preds: list[Expr]) -> bool:
        if node.alias is not None:
            return False
        assert node.left is not None and node.right is not None
        changed = False
        if node.join_type == "LEFT":
            rtables = node.right.tables()
            for p in preds:
                if not contains_subquery(p) and is_null_rejecting(p, rtables, scope.resolve_table):
                    node.join_type = "INNER"
                    changed = True
                    break
        # Recurse: predicates in `on_preds` of an INNER join can simplify nested LEFT joins too!
        inner_preds = preds if node.join_type == "LEFT" else preds + (node.on_preds or [])
        if _simplify_left_joins(node.left, inner_preds):
            changed = True
        if _simplify_left_joins(node.right, inner_preds):
            changed = True
        return changed

    while _simplify_left_joins(tree, where_conjuncts):
        pass

    # Partition WHERE conjuncts into pushable (non-subquery, non-correlated) vs post_where.
    # For any remaining LEFT JOIN, tables on the nullable (right) side MUST NOT receive WHERE filters!
    nullable_tables: set[str] = set()

    def _collect_nullable(node: _LNode) -> None:
        if node.alias is not None:
            return
        assert node.left is not None and node.right is not None
        if node.join_type == "LEFT":
            nullable_tables.update(node.right.tables())
        _collect_nullable(node.left)
        _collect_nullable(node.right)

    _collect_nullable(tree)

    push_by_table: dict[str, list[Expr]] = {a: [] for a in alias_order}
    inner_join_preds: list[Expr] = []
    post_where: list[Expr] = []

    for p in where_conjuncts:
        if contains_subquery(p):
            post_where.append(p)
            continue
        ts = expr_tables(p, scope.resolve_table)
        if not ts:
            # Constant predicate (e.g. 1 = 0)
            post_where.append(p)
            continue
        # Only push if predicate touches NO nullable table of any remaining LEFT JOIN.
        if ts & nullable_tables:
            post_where.append(p)
        elif len(ts) == 1:
            t = next(iter(ts))
            push_by_table[t].append(p)
        else:
            inner_join_preds.append(p)

    # Also collect all columns referenced by pushed/ON/post_where predicates for projection pruning.
    needed_cols: dict[str, set[str]] = {a: set(needed_cols_by_alias.get(a, ())) for a in alias_order}

    def _mark_cols(expr: Expr) -> None:
        from .expr import collect_col_refs

        for ref in collect_col_refs(expr, include_subqueries=False):
            t = scope.resolve_table(ref)
            if t is not None:
                needed_cols[t].add(ref.name)

    for p in where_conjuncts:
        _mark_cols(p)

    def _mark_on_cols(node: _LNode) -> None:
        if node.alias is not None:
            return
        for p in node.on_preds or []:
            _mark_cols(p)
        assert node.left is not None and node.right is not None
        _mark_on_cols(node.left)
        _mark_on_cols(node.right)

    _mark_on_cols(tree)

    # Collect contiguous inner-join runs so DP orders multi-way inner joins globally!
    def _build_plan(node: _LNode, extra_right_on_preds: list[Expr]) -> PlanNode:
        if node.alias is not None:
            tbl = alias_to_table[node.alias]
            preds = list(push_by_table[node.alias]) + list(extra_right_on_preds)
            return choose_access_path(tbl, node.alias, preds, needed_cols[node.alias], scope.resolve_table)

        assert node.left is not None and node.right is not None
        if node.join_type == "INNER":
            # Flatten maximal INNER-join cluster (whose leaves are base tables or LEFT-join subtrees).
            members: list[PlanNode] = []
            cluster_preds: list[Expr] = list(extra_right_on_preds)

            def _flatten(cur: _LNode) -> None:
                if cur.alias is None and cur.join_type == "INNER":
                    assert cur.left is not None and cur.right is not None
                    cluster_preds.extend(cur.on_preds or [])
                    _flatten(cur.left)
                    _flatten(cur.right)
                else:
                    members.append(_build_plan(cur, []))

            _flatten(node)
            # Attach multi-table WHERE predicates whose tables lie completely within this cluster.
            all_t: set[str] = set()
            for m in members:
                all_t |= plan_tables(m)
            cluster_join_preds: list[Expr] = []
            for p in cluster_preds:
                ts = expr_tables(p, scope.resolve_table)
                if len(ts) == 1:
                    t = next(iter(ts))
                    # Push down to single-table leaf if possible (replan leaf with extra predicate).
                    pushed = False
                    for idx, m in enumerate(members):
                        if isinstance(m, (SeqScanPlan, IndexRangePlan, IndexInPlan)) and m.alias == t:
                            old_preds = list(m.filter_exprs) if isinstance(m, SeqScanPlan) else list(m.residual_filters)
                            old_preds.append(p)
                            members[idx] = choose_access_path(
                                alias_to_table[t], t, old_preds, needed_cols[t], scope.resolve_table
                            )
                            pushed = True
                            break
                    if not pushed:
                        cluster_join_preds.append(p)
                else:
                    cluster_join_preds.append(p)

            remaining_where: list[Expr] = []
            for p in inner_join_preds:
                ts = expr_tables(p, scope.resolve_table)
                if ts <= all_t:
                    cluster_join_preds.append(p)
                else:
                    remaining_where.append(p)
            # Avoid double-attaching in outer scopes by replacing global list only for top-level.
            # Since any multi-table predicate inside a nested INNER under LEFT only touches left tables,
            # removing it here is safe!
            inner_join_preds[:] = remaining_where

            # DP over the cluster members (which are ScanPlan or outer-join PlanNodes).
            if all(isinstance(m, (SeqScanPlan, IndexRangePlan, IndexInPlan)) for m in members):
                return _order_inner_joins_dp(members, cluster_join_preds, scope)  # type: ignore[arg-type]
            return _order_mixed_joins_dp(members, cluster_join_preds, scope)

        # LEFT JOIN: push single-table ON predicates referencing ONLY right subtree down to right scan!
        rtables = node.right.tables()
        left_on_push: list[Expr] = []
        right_on_push: list[Expr] = []
        remaining_on: list[Expr] = []
        for p in node.on_preds or []:
            ts = expr_tables(p, scope.resolve_table)
            if not contains_subquery(p) and len(ts) == 1 and ts <= rtables and node.right.alias is not None:
                right_on_push.append(p)
            else:
                remaining_on.append(p)

        left_plan = _build_plan(node.left, [])
        right_plan = _build_plan(node.right, right_on_push)
        lt = plan_tables(left_plan)
        rt = plan_tables(right_plan)
        equi, resid = _extract_equi_pairs(remaining_on, lt, rt, scope.resolve_table)
        return _choose_join_plan(left_plan, right_plan, equi, resid, scope, "LEFT")

    def _order_mixed_joins_dp(
        members: list[PlanNode],
        join_preds: list[Expr],
        scope: ScopeInfo,
    ) -> PlanNode:
        n = len(members)
        if n == 1:
            return members[0]
        cur = members[0]
        remaining = list(members[1:])
        while remaining:
            ct = plan_tables(cur)
            best_i = 0
            best_node: JoinPlan | None = None
            for i, cand in enumerate(remaining):
                rt = plan_tables(cand)
                rel = [
                    p for p in join_preds
                    if expr_tables(p, scope.resolve_table) <= (ct | rt)
                    and not (expr_tables(p, scope.resolve_table) <= ct)
                    and not (expr_tables(p, scope.resolve_table) <= rt)
                ]
                equi, resid = _extract_equi_pairs(rel, ct, rt, scope.resolve_table)
                node = _choose_join_plan(cur, cand, equi, resid, scope, "INNER")
                if best_node is None or node.est_cost < best_node.est_cost:
                    best_node = node
                    best_i = i
            assert best_node is not None
            cur = best_node
            remaining.pop(best_i)
        return cur

    root = _build_plan(tree, [])
    # Any unattached multi-table inner_join_preds go to post_where
    post_where.extend(inner_join_preds)

    return PlannedFrom(
        root=root,
        scope=scope,
        post_where=post_where,
        table_aliases=alias_order,
        needed_cols=needed_cols,
    )
