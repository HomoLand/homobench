"""Query executor over the instrumented columnar storage engine."""

from __future__ import annotations

import heapq
import math
from typing import Any

from sql_parser import (
    BinaryOp,
    ColumnRef,
    Exists,
    Expr,
    FrameBound,
    FuncCall,
    InSubquery,
    OrderItem,
    QualifiedStar,
    ScalarSubquery,
    SelectStmt,
    Star,
    WindowExpr,
)
from storage import Catalog, QueryResult

from .expr import (
    AGG_FUNCS,
    ColKey,
    QueryExecutionError,
    Row,
    collect_aggs,
    collect_col_refs,
    collect_windows,
    contains_agg,
    contains_subquery,
    default_item_name,
    distinct_key,
    eval_expr,
    expr_tables,
    make_order_key,
    peer_key,
    split_conjuncts,
)
from .planner import (
    IndexInPlan,
    IndexRangePlan,
    JoinPlan,
    PlanNode,
    ScopeInfo,
    SeqScanPlan,
    plan_from_where,
    plan_tables,
)


class _ColumnResolver:
    """Resolves ColumnRef against the current scope (and optional outer correlated row)."""

    def __init__(
        self,
        scope: ScopeInfo,
        outer_row: Row | None = None,
        outer_resolver: _ColumnResolver | None = None,
    ) -> None:
        self.scope = scope
        self.outer_row = outer_row
        self.outer_resolver = outer_resolver
        self._col_to_aliases: dict[str, list[str]] = {}
        for alias in scope.alias_order:
            for col in scope.alias_to_table[alias].columns:
                self._col_to_aliases.setdefault(col, []).append(alias)

    def resolve_table(self, ref: ColumnRef) -> str | None:
        if ref.table is not None:
            t = ref.table.lower()
            if t in self.scope.alias_to_table:
                if ref.name in self.scope.alias_to_table[t].columns:
                    return t
                raise QueryExecutionError(f"Unknown column {ref.table}.{ref.name}")
            return None
        matches = self._col_to_aliases.get(ref.name, [])
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise QueryExecutionError(f"Ambiguous column reference: {ref.name}")
        return None

    def get_value(self, ref: ColumnRef, row: Row) -> Any:
        t = self.resolve_table(ref)
        if t is not None:
            return row.get((t, ref.name))
        if self.outer_resolver is not None and self.outer_row is not None:
            return self.outer_resolver.get_value(ref, self.outer_row)
        raise QueryExecutionError(f"Unknown column reference: {ref}")


def _val_key(v: Any) -> tuple[int, Any] | None:
    """Hash key for equi-joins; returns None if value is NULL (never matches in SQL =)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return (1, v)
    return (2, v)


def _tuple_join_key(vals: tuple[Any, ...]) -> tuple[tuple[int, Any], ...] | None:
    out: list[tuple[int, Any]] = []
    for v in vals:
        k = _val_key(v)
        if k is None:
            return None
        out.append(k)
    return tuple(out)


def _group_val_key(v: Any) -> tuple[int, Any]:
    """Hash key for GROUP BY where NULL == NULL."""
    if v is None:
        return (0, None)
    if isinstance(v, bool):
        return (1, v)
    return (2, v)


def _eval_filters(
    filters: tuple[Expr, ...] | list[Expr],
    row: Row,
    resolver: _ColumnResolver,
    subquery_eval: Any = None,
) -> bool:
    for f in filters:
        v = eval_expr(f, row, resolver.get_value, subquery_eval=subquery_eval)
        if v is not True:
            return False
    return True


def _collect_needed_cols_for_stmt(
    stmt: SelectStmt,
    scope_aliases: dict[str, tuple[str, ...]],
) -> dict[str, set[str]]:
    """Collect every column referenced in SELECT, WHERE, ON, GROUP BY, HAVING, ORDER BY,
    WINDOW, and correlated subqueries."""
    needed: dict[str, set[str]] = {a: set() for a in scope_aliases}
    col_to_aliases: dict[str, list[str]] = {}
    for a, cols in scope_aliases.items():
        for c in cols:
            col_to_aliases.setdefault(c, []).append(a)

    def _add_ref(ref: ColumnRef) -> None:
        if ref.table is not None:
            t = ref.table.lower()
            if t in needed and ref.name in scope_aliases[t]:
                needed[t].add(ref.name)
        else:
            matches = col_to_aliases.get(ref.name, [])
            if len(matches) == 1:
                needed[matches[0]].add(ref.name)

    def _scan_expr(expr: Expr | None) -> None:
        if expr is None:
            return
        for ref in collect_col_refs(expr, include_subqueries=True):
            _add_ref(ref)

    for item in stmt.items:
        if isinstance(item.expr, Star):
            for a, cols in scope_aliases.items():
                needed[a].update(cols)
        elif isinstance(item.expr, QualifiedStar):
            t = item.expr.table.lower()
            if t in needed:
                needed[t].update(scope_aliases[t])
        else:
            _scan_expr(item.expr)

    for j in stmt.joins:
        _scan_expr(j.on)
    _scan_expr(stmt.where)
    for g in stmt.group_by:
        _scan_expr(g)
    _scan_expr(stmt.having)
    for o in stmt.order_by:
        _scan_expr(o.expr)
    return needed


# ---------------------------------------------------------------------------
# Subquery decorrelation helpers
# ---------------------------------------------------------------------------


def _split_correlated_predicates(
    sub_stmt: SelectStmt,
    sub_scope: ScopeInfo,
    outer_resolver: _ColumnResolver,
) -> tuple[list[tuple[Expr, Expr]], list[Expr], bool]:
    """Attempt to split subquery WHERE conjuncts into:
      - equi_corr: list of (outer_expr, inner_expr) equality pairs
      - local_preds: conjuncts referencing ONLY inner tables
      - ok: True if ALL correlation is captured in equi_corr
    """
    if sub_stmt.from_table is None:
        return [], [], False

    sub_res = _ColumnResolver(sub_scope)
    conjuncts = split_conjuncts(sub_stmt.where)
    equi_corr: list[tuple[Expr, Expr]] = []
    local_preds: list[Expr] = []

    def _classify_expr(e: Expr) -> str:
        """Return 'inner', 'outer', 'const', or 'mixed'."""
        refs = collect_col_refs(e, include_subqueries=False)
        if not refs:
            return "const"
        has_in = False
        has_out = False
        for r in refs:
            if sub_res.resolve_table(r) is not None:
                has_in = True
            elif outer_resolver.resolve_table(r) is not None:
                has_out = True
            else:
                return "mixed"
        if has_in and has_out:
            return "mixed"
        if has_in:
            return "inner"
        return "outer"

    for c in conjuncts:
        if contains_subquery(c):
            cls = _classify_expr(c)
            if cls == "inner":
                local_preds.append(c)
                continue
            return [], [], False
        cls = _classify_expr(c)
        if cls in ("inner", "const"):
            local_preds.append(c)
            continue
        if isinstance(c, BinaryOp) and c.op == "=":
            lcls = _classify_expr(c.left)
            rcls = _classify_expr(c.right)
            if lcls == "outer" and rcls == "inner":
                equi_corr.append((c.left, c.right))
                continue
            if lcls == "inner" and rcls == "outer":
                equi_corr.append((c.right, c.left))
                continue
        return [], [], False

    return equi_corr, local_preds, True


def _build_sub_scope(stmt: SelectStmt, catalog: Catalog) -> ScopeInfo:
    assert stmt.from_table is not None
    alias_to_table = {stmt.from_table.effective_name.lower(): catalog.get_table(stmt.from_table.name)}
    alias_order = [stmt.from_table.effective_name.lower()]
    for j in stmt.joins:
        ja = j.table.effective_name.lower()
        alias_to_table[ja] = catalog.get_table(j.table.name)
        alias_order.append(ja)
    return ScopeInfo(alias_to_table, alias_order)


# ---------------------------------------------------------------------------
# Aggregate evaluation
# ---------------------------------------------------------------------------


def _compute_agg(func: FuncCall, rows: list[Row], resolver: _ColumnResolver, subquery_eval: Any = None) -> Any:
    name = func.name
    if name == "COUNT":
        if func.star:
            return len(rows)
        arg = func.args[0]
        if func.distinct:
            seen = set()
            for r in rows:
                v = eval_expr(arg, r, resolver.get_value, subquery_eval=subquery_eval)
                if v is not None:
                    seen.add(_group_val_key(v))
            return len(seen)
        cnt = 0
        for r in rows:
            v = eval_expr(arg, r, resolver.get_value, subquery_eval=subquery_eval)
            if v is not None:
                cnt += 1
        return cnt

    arg = func.args[0]
    vals = []
    seen_d = set()
    for r in rows:
        v = eval_expr(arg, r, resolver.get_value, subquery_eval=subquery_eval)
        if v is None:
            continue
        if func.distinct:
            k = _group_val_key(v)
            if k in seen_d:
                continue
            seen_d.add(k)
        vals.append(v)

    if not vals:
        return None
    if name == "SUM":
        return sum(vals)
    if name == "AVG":
        return sum(vals) / len(vals)
    if name == "MIN":
        return min(vals)
    if name == "MAX":
        return max(vals)
    raise QueryExecutionError(f"Unsupported aggregate function: {name}")


# ---------------------------------------------------------------------------
# Window evaluation
# ---------------------------------------------------------------------------


def _eval_frame_bounds(frame: Any, i: int, n: int) -> tuple[int, int]:
    """Return inclusive [lo, hi] row index range clamped to [0, n - 1]."""

    def _bound(b: FrameBound) -> int:
        if b.kind == "UNBOUNDED_PRECEDING":
            return 0
        if b.kind == "UNBOUNDED_FOLLOWING":
            return n - 1
        if b.kind == "CURRENT_ROW":
            return i
        if b.kind == "PRECEDING":
            return i - (b.offset or 0)
        if b.kind == "FOLLOWING":
            return i + (b.offset or 0)
        raise QueryExecutionError(f"Unknown frame bound: {b.kind}")

    lo = max(0, _bound(frame.start))
    hi = min(n - 1, _bound(frame.end))
    return lo, hi


def _compute_windows(
    win_exprs: list[WindowExpr],
    group_records: list[tuple[Row, dict[FuncCall, Any]]],
    resolver: _ColumnResolver,
    subquery_eval: Any,
    catalog: Catalog,
) -> list[dict[WindowExpr, Any]]:
    """Compute all window functions for a list of (representative_row, agg_values) records."""
    n_total = len(group_records)
    results: list[dict[WindowExpr, Any]] = [{} for _ in range(n_total)]
    if n_total == 0 or not win_exprs:
        return results

    for w in win_exprs:
        # Partition rows
        partitions: dict[tuple[tuple[int, Any], ...], list[int]] = {}
        for idx, (row, aggs) in enumerate(group_records):
            pkey = tuple(
                _group_val_key(
                    eval_expr(pe, row, resolver.get_value, agg_values=aggs, subquery_eval=subquery_eval)
                )
                for pe in w.partition_by
            )
            partitions.setdefault(pkey, []).append(idx)

        func_name = w.func.name

        for part_indices in partitions.values():
            plen = len(part_indices)
            # Evaluate order_by keys if present and sort deterministically.
            order_vals: list[tuple[Any, ...]] = []
            if w.order_by:
                decorated = []
                for pos_i, orig_idx in enumerate(part_indices):
                    row, aggs = group_records[orig_idx]
                    ov = tuple(
                        eval_expr(oi.expr, row, resolver.get_value, agg_values=aggs, subquery_eval=subquery_eval)
                        for oi in w.order_by
                    )
                    okey = make_order_key(ov, w.order_by)
                    decorated.append((okey, pos_i, orig_idx, ov))
                decorated.sort(key=lambda t: (t[0], t[1]))
                if plen > 1:
                    catalog.stats.record_sort_comparisons(int(plen * math.log2(plen)))
                sorted_indices = [d[2] for d in decorated]
                order_vals = [d[3] for d in decorated]
            else:
                sorted_indices = list(part_indices)

            if func_name == "ROW_NUMBER":
                for pos, orig_idx in enumerate(sorted_indices):
                    results[orig_idx][w] = pos + 1
            elif func_name == "RANK":
                prev_pk = None
                rank = 0
                for pos, orig_idx in enumerate(sorted_indices):
                    pk = peer_key(order_vals[pos]) if w.order_by else ()
                    if pos == 0 or pk != prev_pk:
                        rank = pos + 1
                        prev_pk = pk
                    results[orig_idx][w] = rank
            elif func_name == "DENSE_RANK":
                prev_pk = None
                drank = 0
                for pos, orig_idx in enumerate(sorted_indices):
                    pk = peer_key(order_vals[pos]) if w.order_by else ()
                    if pos == 0 or pk != prev_pk:
                        drank += 1
                        prev_pk = pk
                    results[orig_idx][w] = drank
            elif func_name in ("SUM", "COUNT"):
                if func_name == "COUNT" and w.func.star:
                    raw_vals: list[Any] = [1] * plen
                else:
                    arg = w.func.args[0]
                    raw_vals = [
                        eval_expr(
                            arg,
                            group_records[orig_idx][0],
                            resolver.get_value,
                            agg_values=group_records[orig_idx][1],
                            subquery_eval=subquery_eval,
                        )
                        for orig_idx in sorted_indices
                    ]

                if w.frame is not None:
                    for pos, orig_idx in enumerate(sorted_indices):
                        lo, hi = _eval_frame_bounds(w.frame, pos, plen)
                        if lo > hi:
                            results[orig_idx][w] = 0 if func_name == "COUNT" else None
                            continue
                        if func_name == "COUNT":
                            results[orig_idx][w] = sum(1 for v in raw_vals[lo : hi + 1] if v is not None)
                        else:
                            non_null = [v for v in raw_vals[lo : hi + 1] if v is not None]
                            results[orig_idx][w] = sum(non_null) if non_null else None
                elif w.order_by:
                    # Default frame with ORDER BY: running cumulative from UNBOUNDED PRECEDING to CURRENT ROW.
                    running_sum: Any = None
                    running_cnt = 0
                    for pos, orig_idx in enumerate(sorted_indices):
                        v = raw_vals[pos]
                        if v is not None:
                            running_cnt += 1
                            running_sum = v if running_sum is None else running_sum + v
                        results[orig_idx][w] = running_cnt if func_name == "COUNT" else running_sum
                else:
                    # Whole partition frame.
                    if func_name == "COUNT":
                        total_c = sum(1 for v in raw_vals if v is not None)
                        for orig_idx in sorted_indices:
                            results[orig_idx][w] = total_c
                    else:
                        non_null = [v for v in raw_vals if v is not None]
                        total_s = sum(non_null) if non_null else None
                        for orig_idx in sorted_indices:
                            results[orig_idx][w] = total_s
            else:
                raise QueryExecutionError(f"Unsupported window function: {func_name}")

    return results


# ---------------------------------------------------------------------------
# Main physical executor
# ---------------------------------------------------------------------------


def execute_select(
    catalog: Catalog,
    stmt: SelectStmt,
    outer_row: Row | None = None,
    outer_resolver: _ColumnResolver | None = None,
    capture_plan: list[dict[str, Any]] | None = None,
) -> tuple[tuple[str, ...], list[tuple[Any, ...]]]:
    # Handle SELECT without FROM (e.g., SELECT 1 + 2, SELECT COALESCE(NULL, 5))
    if stmt.from_table is None:
        empty_scope = ScopeInfo({}, [])
        resolver = _ColumnResolver(empty_scope, outer_row, outer_resolver)
        row: Row = {}
        cols: list[str] = []
        vals: list[Any] = []
        sub_eval = _make_scalar_subquery_eval(catalog, resolver)
        for item in stmt.items:
            name = item.alias.lower() if item.alias else default_item_name(item.expr)
            cols.append(name)
            vals.append(eval_expr(item.expr, row, resolver.get_value, subquery_eval=sub_eval))
        return tuple(cols), [tuple(vals)]

    # Build initial scope info and collect needed columns (projection pruning!)
    sub_scope_info = _build_sub_scope(stmt, catalog)
    scope_aliases = {a: t.columns for a, t in sub_scope_info.alias_to_table.items()}
    needed_cols = _collect_needed_cols_for_stmt(stmt, scope_aliases)

    # Plan FROM / JOIN / WHERE
    planned = plan_from_where(stmt, catalog, needed_cols)
    if capture_plan is not None:
        capture_plan.append(planned.root.to_dict())

    resolver = _ColumnResolver(planned.scope, outer_row, outer_resolver)

    # Execute base scan/join tree
    rows = _exec_plan(planned.root, catalog, resolver)
    catalog.stats.record_intermediate(len(rows))

    # Apply remaining post_where conjuncts with subquery decorrelation!
    if planned.post_where:
        rows = _apply_post_where(rows, planned.post_where, catalog, resolver)
        catalog.stats.record_intermediate(len(rows))

    # Decorrelate scalar subqueries used in SELECT / GROUP BY / HAVING / ORDER BY / WINDOW
    sub_eval = _make_decorrelated_subquery_eval(catalog, stmt, rows, resolver)

    # Detect grouping / aggregation
    has_group_by = len(stmt.group_by) > 0
    all_select_aggs: list[FuncCall] = []
    for item in stmt.items:
        collect_aggs(item.expr, all_select_aggs)
    if stmt.having is not None:
        collect_aggs(stmt.having, all_select_aggs)
    for o in stmt.order_by:
        collect_aggs(o.expr, all_select_aggs)

    is_grouped = has_group_by or len(all_select_aggs) > 0 or stmt.having is not None

    group_records: list[tuple[Row, dict[FuncCall, Any]]] = []
    if is_grouped:
        if has_group_by:
            groups: dict[tuple[tuple[int, Any], ...], list[Row]] = {}
            for r in rows:
                gkey = tuple(
                    _group_val_key(eval_expr(ge, r, resolver.get_value, subquery_eval=sub_eval))
                    for ge in stmt.group_by
                )
                groups.setdefault(gkey, []).append(r)
            for grp_rows in groups.values():
                rep = grp_rows[0]
                agg_map = {agg: _compute_agg(agg, grp_rows, resolver, sub_eval) for agg in all_select_aggs}
                if stmt.having is not None:
                    hv = eval_expr(stmt.having, rep, resolver.get_value, agg_values=agg_map, subquery_eval=sub_eval)
                    if hv is not True:
                        continue
                group_records.append((rep, agg_map))
        else:
            # Ungrouped aggregate: ALWAYS 1 group (even when rows is empty!).
            rep = rows[0] if rows else {}
            agg_map = {agg: _compute_agg(agg, rows, resolver, sub_eval) for agg in all_select_aggs}
            if stmt.having is not None:
                hv = eval_expr(stmt.having, rep, resolver.get_value, agg_values=agg_map, subquery_eval=sub_eval)
                if hv is True:
                    group_records.append((rep, agg_map))
            else:
                group_records.append((rep, agg_map))
    else:
        group_records = [(r, {}) for r in rows]

    # Compute window functions (after GROUP BY / HAVING, before DISTINCT / ORDER BY / LIMIT)
    win_exprs: list[WindowExpr] = []
    for item in stmt.items:
        collect_windows(item.expr, win_exprs)
    for o in stmt.order_by:
        collect_windows(o.expr, win_exprs)
    win_values = _compute_windows(win_exprs, group_records, resolver, sub_eval, catalog)

    # Expand SELECT items (columns, *, t.*, expressions)
    out_cols: list[str] = []
    expanded_specs: list[tuple[str, Expr | tuple[str, str]]] = []
    for item in stmt.items:
        if isinstance(item.expr, Star):
            for alias in planned.table_aliases:
                tbl = planned.scope.alias_to_table[alias]
                for c in tbl.columns:
                    out_cols.append(c)
                    expanded_specs.append((c, (alias, c)))
        elif isinstance(item.expr, QualifiedStar):
            alias = item.expr.table.lower()
            tbl = planned.scope.alias_to_table[alias]
            for c in tbl.columns:
                out_cols.append(c)
                expanded_specs.append((c, (alias, c)))
        else:
            name = item.alias.lower() if item.alias else default_item_name(item.expr)
            out_cols.append(name)
            expanded_specs.append((name, item.expr))

    # Materialize projected rows (plus alias map for ORDER BY).
    projected: list[tuple[tuple[Any, ...], dict[str, Any], Row, dict[FuncCall, Any], dict[WindowExpr, Any]]] = []
    for idx, (rep, agg_map) in enumerate(group_records):
        wmap = win_values[idx] if win_values else {}
        vals: list[Any] = []
        alias_map: dict[str, Any] = {}
        for col_name, spec in expanded_specs:
            if isinstance(spec, tuple):
                v = rep.get(spec)
            else:
                v = eval_expr(
                    spec, rep, resolver.get_value,
                    agg_values=agg_map, window_values=wmap, subquery_eval=sub_eval,
                )
            vals.append(v)
            alias_map[col_name] = v
        projected.append((tuple(vals), alias_map, rep, agg_map, wmap))

    # DISTINCT (treats NULLs as equal; preserves deterministic first-occurrence order)
    if stmt.distinct:
        seen_rows = set()
        deduped = []
        for entry in projected:
            dk = distinct_key(entry[0])
            if dk not in seen_rows:
                seen_rows.add(dk)
                deduped.append(entry)
        projected = deduped

    # ORDER BY + OFFSET / LIMIT (Top-K heap when limit is small!)
    if stmt.order_by:
        def _sort_key_fn(item_tuple: Any) -> tuple[Any, ...]:
            _vals, alias_map, rep, agg_map, wmap = item_tuple
            ov = tuple(
                eval_expr(
                    oi.expr, rep, resolver.get_value,
                    agg_values=agg_map, window_values=wmap,
                    subquery_eval=sub_eval, alias_values=alias_map,
                )
                for oi in stmt.order_by
            )
            return make_order_key(ov, stmt.order_by)

        n_proj = len(projected)
        if stmt.limit is not None:
            k_total = stmt.offset + stmt.limit
            if k_total == 0:
                projected = []
            elif k_total < n_proj:
                projected = heapq.nsmallest(k_total, projected, key=_sort_key_fn)
                if n_proj > 1:
                    catalog.stats.record_sort_comparisons(int(n_proj * max(1.0, math.log2(k_total + 1))))
            else:
                projected.sort(key=_sort_key_fn)
                if n_proj > 1:
                    catalog.stats.record_sort_comparisons(int(n_proj * math.log2(n_proj)))
        else:
            projected.sort(key=_sort_key_fn)
            if n_proj > 1:
                catalog.stats.record_sort_comparisons(int(n_proj * math.log2(n_proj)))

    # Apply OFFSET / LIMIT
    start = stmt.offset
    if stmt.limit is not None:
        end = start + stmt.limit
        projected = projected[start:end]
    elif start:
        projected = projected[start:]

    return tuple(out_cols), [entry[0] for entry in projected]


# ---------------------------------------------------------------------------
# Physical scan / join operators
# ---------------------------------------------------------------------------


def _exec_plan(node: PlanNode, catalog: Catalog, resolver: _ColumnResolver) -> list[Row]:
    if isinstance(node, SeqScanPlan):
        tbl = catalog.get_table(node.table_name)
        alias = node.alias
        out: list[Row] = []
        for raw in tbl.scan(columns=node.columns):
            row: Row = {(alias, c): v for c, v in raw.items()}
            if not node.filter_exprs or _eval_filters(node.filter_exprs, row, resolver):
                out.append(row)
        return out

    if isinstance(node, IndexRangePlan):
        tbl = catalog.get_table(node.table_name)
        alias = node.alias
        out = []
        for raw in tbl.index_lookup(
            node.index_name,
            lo=node.lo,
            hi=node.hi,
            lo_inclusive=node.lo_inclusive,
            hi_inclusive=node.hi_inclusive,
            columns=node.columns,
        ):
            row = {(alias, c): v for c, v in raw.items()}
            if not node.residual_filters or _eval_filters(node.residual_filters, row, resolver):
                out.append(row)
        return out

    if isinstance(node, IndexInPlan):
        tbl = catalog.get_table(node.table_name)
        alias = node.alias
        out = []
        for kt in node.key_tuples:
            for raw in tbl.index_lookup(
                node.index_name,
                lo=kt,
                hi=kt,
                lo_inclusive=True,
                hi_inclusive=True,
                columns=node.columns,
            ):
                row = {(alias, c): v for c, v in raw.items()}
                if not node.residual_filters or _eval_filters(node.residual_filters, row, resolver):
                    out.append(row)
        return out

    assert isinstance(node, JoinPlan)
    if node.build_side == "inlj":
        return _exec_inlj(node, catalog, resolver)

    left_rows = _exec_plan(node.left, catalog, resolver)
    right_rows = _exec_plan(node.right, catalog, resolver)
    catalog.stats.record_intermediate(len(left_rows) + len(right_rows))

    right_tables = plan_tables(node.right)
    null_right: Row = {}
    if node.join_type == "LEFT":
        for alias in right_tables:
            for col in resolver.scope.alias_to_table[alias].columns:
                null_right[(alias, col)] = None

    # Nested-loop fallback (no equi-join keys)
    if not node.equi_pairs:
        out = []
        for lr in left_rows:
            matched = False
            for rr in right_rows:
                merged = lr | rr
                if not node.residual_on or _eval_filters(node.residual_on, merged, resolver):
                    out.append(merged)
                    matched = True
            if not matched and node.join_type == "LEFT":
                out.append(lr | null_right)
        return out

    left_key_exprs = [p[0] for p in node.equi_pairs]
    right_key_exprs = [p[1] for p in node.equi_pairs]

    if node.join_type == "LEFT":
        # Build hash table on right side (skipping NULL join keys), probe with left side.
        ht: dict[tuple[tuple[int, Any], ...], list[Row]] = {}
        for rr in right_rows:
            k = _tuple_join_key(tuple(eval_expr(e, rr, resolver.get_value) for e in right_key_exprs))
            if k is not None:
                ht.setdefault(k, []).append(rr)
        out = []
        for lr in left_rows:
            k = _tuple_join_key(tuple(eval_expr(e, lr, resolver.get_value) for e in left_key_exprs))
            matched = False
            if k is not None and k in ht:
                for rr in ht[k]:
                    merged = lr | rr
                    if not node.residual_on or _eval_filters(node.residual_on, merged, resolver):
                        out.append(merged)
                        matched = True
            if not matched:
                out.append(lr | null_right)
        return out

    # INNER JOIN: build on smaller side!
    if len(left_rows) <= len(right_rows):
        ht = {}
        for lr in left_rows:
            k = _tuple_join_key(tuple(eval_expr(e, lr, resolver.get_value) for e in left_key_exprs))
            if k is not None:
                ht.setdefault(k, []).append(lr)
        out = []
        for rr in right_rows:
            k = _tuple_join_key(tuple(eval_expr(e, rr, resolver.get_value) for e in right_key_exprs))
            if k is not None and k in ht:
                for lr in ht[k]:
                    merged = lr | rr
                    if not node.residual_on or _eval_filters(node.residual_on, merged, resolver):
                        out.append(merged)
        return out
    else:
        ht = {}
        for rr in right_rows:
            k = _tuple_join_key(tuple(eval_expr(e, rr, resolver.get_value) for e in right_key_exprs))
            if k is not None:
                ht.setdefault(k, []).append(rr)
        out = []
        for lr in left_rows:
            k = _tuple_join_key(tuple(eval_expr(e, lr, resolver.get_value) for e in left_key_exprs))
            if k is not None and k in ht:
                for rr in ht[k]:
                    merged = lr | rr
                    if not node.residual_on or _eval_filters(node.residual_on, merged, resolver):
                        out.append(merged)
        return out


def _exec_inlj(node: JoinPlan, catalog: Catalog, resolver: _ColumnResolver) -> list[Row]:
    """Execute Index Nested-Loop Join: materialize outer (left), probe right index per row."""
    assert node.inlj_index is not None
    assert isinstance(node.right, (SeqScanPlan, IndexRangePlan, IndexInPlan))

    outer_rows = _exec_plan(node.left, catalog, resolver)
    inner_tbl = catalog.get_table(node.right.table_name)
    inner_alias = node.right.alias
    inner_cols = node.right.columns
    null_right: Row = {(inner_alias, c): None for c in inner_tbl.columns} if node.join_type == "LEFT" else {}

    out: list[Row] = []
    for lr in outer_rows:
        key_vals = tuple(eval_expr(ke, lr, resolver.get_value) for ke in node.inlj_key_exprs)
        matched = False
        if not any(v is None for v in key_vals):
            for raw in inner_tbl.index_lookup(
                node.inlj_index,
                lo=key_vals,
                hi=key_vals,
                lo_inclusive=True,
                hi_inclusive=True,
                columns=inner_cols,
            ):
                rr: Row = {(inner_alias, c): v for c, v in raw.items()}
                if node.inlj_right_filter and not _eval_filters(node.inlj_right_filter, rr, resolver):
                    continue
                merged = lr | rr
                if not node.residual_on or _eval_filters(node.residual_on, merged, resolver):
                    out.append(merged)
                    matched = True
        if not matched and node.join_type == "LEFT":
            out.append(lr | null_right)
    return out


# ---------------------------------------------------------------------------
# Subquery decorrelation in WHERE & SELECT
# ---------------------------------------------------------------------------


def _apply_post_where(
    rows: list[Row],
    conjuncts: list[Expr],
    catalog: Catalog,
    resolver: _ColumnResolver,
) -> list[Row]:
    cur = rows
    for pred in conjuncts:
        if not cur:
            return []
        if isinstance(pred, Exists):
            cur = _exec_exists_filter(cur, pred, catalog, resolver)
        elif isinstance(pred, InSubquery):
            cur = _exec_in_subquery_filter(cur, pred, catalog, resolver)
        elif not contains_subquery(pred):
            cur = [r for r in cur if eval_expr(pred, r, resolver.get_value) is True]
        else:
            # Handle compound predicates containing subqueries (e.g., OR, NOT, scalar comparison)
            sub_eval = _make_decorrelated_subquery_eval_for_expr(catalog, pred, cur, resolver)
            cur = [r for r in cur if eval_expr(pred, r, resolver.get_value, subquery_eval=sub_eval) is True]
    return cur


def _exec_exists_filter(
    outer_rows: list[Row],
    expr: Exists,
    catalog: Catalog,
    outer_resolver: _ColumnResolver,
) -> list[Row]:
    sub = expr.subquery
    if sub.from_table is None:
        val = not expr.negated
        return outer_rows if val else []

    sub_scope = _build_sub_scope(sub, catalog)
    equi_corr, local_preds, ok = _split_correlated_predicates(sub, sub_scope, outer_resolver)

    if ok and not equi_corr:
        # Uncorrelated EXISTS: execute inner query once!
        _cols, srows = execute_select(catalog, sub)
        has_any = len(srows) > 0
        keep = (not has_any) if expr.negated else has_any
        return outer_rows if keep else []

    if ok and equi_corr and not sub.group_by and sub.having is None and sub.limit is None and sub.offset == 0:
        # Decorrelate into Hash Semi-Join / Anti-Join (or Index probe if outer is tiny!).
        outer_keys = [p[0] for p in equi_corr]
        inner_keys = [p[1] for p in equi_corr]

        # Build needed columns for inner tables (only correlation keys + local predicate cols!)
        scope_aliases = {a: t.columns for a, t in sub_scope.alias_to_table.items()}
        needed: dict[str, set[str]] = {a: set() for a in scope_aliases}
        sub_res = _ColumnResolver(sub_scope)
        for ie in inner_keys:
            for ref in collect_col_refs(ie, include_subqueries=False):
                t = sub_res.resolve_table(ref)
                if t is not None:
                    needed[t].add(ref.name)
        for lp in local_preds:
            for ref in collect_col_refs(lp, include_subqueries=True):
                t = sub_res.resolve_table(ref)
                if t is not None:
                    needed[t].add(ref.name)
        for j in sub.joins:
            for ref in collect_col_refs(j.on, include_subqueries=True):
                t = sub_res.resolve_table(ref)
                if t is not None:
                    needed[t].add(ref.name)

        inner_stmt = SelectStmt(
            distinct=False,
            items=(),
            from_table=sub.from_table,
            joins=sub.joins,
            where=None,
        )
        inner_plan = plan_from_where(inner_stmt, catalog, needed, extra_where_conjuncts=local_preds)

        # Check cost of Hash Semi/Anti-Join (1 scan of inner) vs Index probe per outer row.
        use_idx_probe = False
        probe_tbl = None
        probe_alias = ""
        probe_idx = ""
        probe_outer_exprs: list[Expr] = []
        if (
            not sub.joins
            and isinstance(inner_plan.root, (SeqScanPlan, IndexRangePlan, IndexInPlan))
            and len(outer_rows) <= 500
        ):
            tbl = catalog.get_table(sub.from_table.name)
            alias = sub.from_table.effective_name.lower()
            col_to_oe: dict[str, Expr] = {}
            for oe, ie in equi_corr:
                if isinstance(ie, ColumnRef) and sub_res.resolve_table(ie) == alias:
                    col_to_oe[ie.name] = oe
            for idx in tbl.indexes.values():
                matched_oe = []
                matched_cols = []
                for ic in idx.columns:
                    if ic in col_to_oe:
                        matched_oe.append(col_to_oe[ic])
                        matched_cols.append(ic)
                    else:
                        break
                if len(matched_cols) == len(equi_corr):
                    sel = 1.0
                    for mc in matched_cols:
                        st = tbl.column_stats(mc)
                        sel *= (1.0 - st.null_fraction) / max(1, st.ndv)
                    est_matches = max(1.0, tbl.row_count * sel)
                    if len(outer_rows) * est_matches < 0.35 * inner_plan.root.est_cost:
                        use_idx_probe = True
                        probe_tbl = tbl
                        probe_alias = alias
                        probe_idx = idx.name
                        probe_outer_exprs = matched_oe
                        break

        if use_idx_probe and probe_tbl is not None:
            pcols = tuple(sorted(needed[probe_alias]))
            out = []
            for r in outer_rows:
                kvs = tuple(eval_expr(oe, r, outer_resolver.get_value) for oe in probe_outer_exprs)
                found = False
                if not any(v is None for v in kvs):
                    for raw in probe_tbl.index_lookup(
                        probe_idx, lo=kvs, hi=kvs, lo_inclusive=True, hi_inclusive=True, columns=pcols
                    ):
                        ir = {(probe_alias, c): v for c, v in raw.items()}
                        if not local_preds or _eval_filters(local_preds, ir, sub_res):
                            found = True
                            break
                if (not found) if expr.negated else found:
                    out.append(r)
            return out

        # Default: Execute inner once, build hash set of non-null correlation keys!
        inner_rows = _exec_plan(inner_plan.root, catalog, sub_res)
        if inner_plan.post_where:
            inner_rows = _apply_post_where(inner_rows, inner_plan.post_where, catalog, sub_res)

        key_set: set[tuple[tuple[int, Any], ...]] = set()
        for ir in inner_rows:
            k = _tuple_join_key(tuple(eval_expr(ie, ir, sub_res.get_value) for ie in inner_keys))
            if k is not None:
                key_set.add(k)

        out = []
        for r in outer_rows:
            k = _tuple_join_key(tuple(eval_expr(oe, r, outer_resolver.get_value) for oe in outer_keys))
            found = (k is not None) and (k in key_set)
            if (not found) if expr.negated else found:
                out.append(r)
        return out

    # General fallback for non-equi correlated EXISTS / NOT EXISTS
    out = []
    for r in outer_rows:
        _cols, srows = execute_select(catalog, sub, outer_row=r, outer_resolver=outer_resolver)
        found = len(srows) > 0
        if (not found) if expr.negated else found:
            out.append(r)
    return out


def _exec_in_subquery_filter(
    outer_rows: list[Row],
    expr: InSubquery,
    catalog: Catalog,
    outer_resolver: _ColumnResolver,
) -> list[Row]:
    sub = expr.subquery
    if sub.from_table is None:
        return outer_rows if expr.negated else []

    sub_scope = _build_sub_scope(sub, catalog)
    equi_corr, _local_preds, ok = _split_correlated_predicates(sub, sub_scope, outer_resolver)

    if ok and not equi_corr:
        # Uncorrelated IN / NOT IN: execute subquery ONCE with exact SQL 3-valued NULL semantics!
        _cols, srows = execute_select(catalog, sub)
        if not srows:
            # Empty set: IN is False for all rows; NOT IN is True for all rows (even NULL!).
            return outer_rows if expr.negated else []
        inner_set: set[tuple[int, Any]] = set()
        saw_null = False
        for sr in srows:
            v = sr[0]
            if v is None:
                saw_null = True
            else:
                inner_set.add(_group_val_key(v))

        out = []
        for r in outer_rows:
            lv = eval_expr(expr.expr, r, outer_resolver.get_value)
            if lv is None:
                # NULL IN (non-empty) = UNKNOWN; NULL NOT IN (non-empty) = UNKNOWN.
                continue
            lk = _group_val_key(lv)
            if lk in inner_set:
                res: bool | None = False if expr.negated else True
            elif saw_null:
                res = None
            else:
                res = True if expr.negated else False
            if res is True:
                out.append(r)
        return out

    # Correlated IN / NOT IN fallback
    out = []
    for r in outer_rows:
        lv = eval_expr(expr.expr, r, outer_resolver.get_value)
        _cols, srows = execute_select(catalog, sub, outer_row=r, outer_resolver=outer_resolver)
        if not srows:
            if expr.negated:
                out.append(r)
            continue
        if lv is None:
            continue
        saw_null = False
        matched = False
        for sr in srows:
            rv = sr[0]
            if rv is None:
                saw_null = True
            elif lv == rv:
                matched = True
                break
        if matched:
            res = False if expr.negated else True
        elif saw_null:
            res = None
        else:
            res = True if expr.negated else False
        if res is True:
            out.append(r)
    return out


def _collect_subqueries_in_expr(expr: Expr | None, out: list[Expr]) -> None:
    if expr is None:
        return
    if isinstance(expr, (Exists, InSubquery, ScalarSubquery)):
        if expr not in out:
            out.append(expr)
        return
    from sql_parser import Between, CaseExpr, InList, IsNull, UnaryOp

    if isinstance(expr, UnaryOp):
        _collect_subqueries_in_expr(expr.operand, out)
    elif isinstance(expr, BinaryOp):
        _collect_subqueries_in_expr(expr.left, out)
        _collect_subqueries_in_expr(expr.right, out)
    elif isinstance(expr, IsNull):
        _collect_subqueries_in_expr(expr.expr, out)
    elif isinstance(expr, Between):
        _collect_subqueries_in_expr(expr.expr, out)
        _collect_subqueries_in_expr(expr.low, out)
        _collect_subqueries_in_expr(expr.high, out)
    elif isinstance(expr, InList):
        _collect_subqueries_in_expr(expr.expr, out)
        for v in expr.values:
            _collect_subqueries_in_expr(v, out)
    elif isinstance(expr, CaseExpr):
        for w, t in expr.whens:
            _collect_subqueries_in_expr(w, out)
            _collect_subqueries_in_expr(t, out)
        _collect_subqueries_in_expr(expr.else_expr, out)
    elif isinstance(expr, FuncCall):
        for a in expr.args:
            _collect_subqueries_in_expr(a, out)
    elif isinstance(expr, WindowExpr):
        _collect_subqueries_in_expr(expr.func, out)
        for p in expr.partition_by:
            _collect_subqueries_in_expr(p, out)
        for o in expr.order_by:
            _collect_subqueries_in_expr(o.expr, out)


def _try_decorrelate_scalar_agg(
    sub_expr: ScalarSubquery,
    outer_rows: list[Row],
    catalog: Catalog,
    outer_resolver: _ColumnResolver,
) -> tuple[bool, dict[int, Any]]:
    """Decorrelate `(SELECT AGG(x) FROM inner WHERE outer.k = inner.k AND local)` into a
    single-pass grouped scan + lookup map keyed by id(outer_row)."""
    sub = sub_expr.subquery
    if (
        sub.from_table is None
        or len(sub.items) != 1
        or sub.group_by
        or sub.having is not None
        or sub.distinct
        or sub.limit is not None
        or sub.offset != 0
    ):
        return False, {}

    agg_expr = sub.items[0].expr
    if not isinstance(agg_expr, FuncCall) or agg_expr.name not in AGG_FUNCS:
        return False, {}

    sub_scope = _build_sub_scope(sub, catalog)
    equi_corr, local_preds, ok = _split_correlated_predicates(sub, sub_scope, outer_resolver)
    if not ok:
        return False, {}

    # Uncorrelated scalar aggregate subquery: run once!
    if not equi_corr:
        _cols, srows = execute_select(catalog, sub)
        val = srows[0][0] if srows else None
        return True, {id(r): val for r in outer_rows}

    outer_keys = [p[0] for p in equi_corr]
    inner_keys = [p[1] for p in equi_corr]
    sub_res = _ColumnResolver(sub_scope)

    scope_aliases = {a: t.columns for a, t in sub_scope.alias_to_table.items()}
    needed: dict[str, set[str]] = {a: set() for a in scope_aliases}
    for ie in inner_keys:
        for ref in collect_col_refs(ie, include_subqueries=False):
            t = sub_res.resolve_table(ref)
            if t is not None:
                needed[t].add(ref.name)
    for a in agg_expr.args:
        for ref in collect_col_refs(a, include_subqueries=False):
            t = sub_res.resolve_table(ref)
            if t is not None:
                needed[t].add(ref.name)
    for lp in local_preds:
        for ref in collect_col_refs(lp, include_subqueries=True):
            t = sub_res.resolve_table(ref)
            if t is not None:
                needed[t].add(ref.name)
    for j in sub.joins:
        for ref in collect_col_refs(j.on, include_subqueries=True):
            t = sub_res.resolve_table(ref)
            if t is not None:
                needed[t].add(ref.name)

    inner_stmt = SelectStmt(
        distinct=False,
        items=(),
        from_table=sub.from_table,
        joins=sub.joins,
        where=None,
    )
    inner_plan = plan_from_where(inner_stmt, catalog, needed, extra_where_conjuncts=local_preds)
    inner_rows = _exec_plan(inner_plan.root, catalog, sub_res)
    if inner_plan.post_where:
        inner_rows = _apply_post_where(inner_rows, inner_plan.post_where, catalog, sub_res)

    groups: dict[tuple[tuple[int, Any], ...], list[Row]] = {}
    for ir in inner_rows:
        k = _tuple_join_key(tuple(eval_expr(ie, ir, sub_res.get_value) for ie in inner_keys))
        if k is not None:
            groups.setdefault(k, []).append(ir)

    agg_map: dict[tuple[tuple[int, Any], ...], Any] = {
        k: _compute_agg(agg_expr, gr, sub_res) for k, gr in groups.items()
    }
    default_val = 0 if agg_expr.name == "COUNT" else None

    row_map: dict[int, Any] = {}
    for r in outer_rows:
        k = _tuple_join_key(tuple(eval_expr(oe, r, outer_resolver.get_value) for oe in outer_keys))
        if k is None:
            row_map[id(r)] = default_val
        else:
            row_map[id(r)] = agg_map.get(k, default_val)
    return True, row_map


def _make_scalar_subquery_eval(catalog: Catalog, outer_resolver: _ColumnResolver) -> Any:
    def _eval(expr: Expr, row: Row) -> Any:
        if isinstance(expr, Exists):
            _c, srows = execute_select(catalog, expr.subquery, outer_row=row, outer_resolver=outer_resolver)
            found = len(srows) > 0
            return (not found) if expr.negated else found
        if isinstance(expr, InSubquery):
            lv = eval_expr(expr.expr, row, outer_resolver.get_value)
            _c, srows = execute_select(catalog, expr.subquery, outer_row=row, outer_resolver=outer_resolver)
            if not srows:
                return True if expr.negated else False
            if lv is None:
                return None
            saw_null = False
            matched = False
            for sr in srows:
                rv = sr[0]
                if rv is None:
                    saw_null = True
                elif lv == rv:
                    matched = True
                    break
            if matched:
                return False if expr.negated else True
            if saw_null:
                return None
            return True if expr.negated else False
        if isinstance(expr, ScalarSubquery):
            _c, srows = execute_select(catalog, expr.subquery, outer_row=row, outer_resolver=outer_resolver)
            if not srows:
                return None
            if len(srows) > 1:
                raise QueryExecutionError("Scalar subquery returned more than one row")
            return srows[0][0]
        raise QueryExecutionError(f"Unsupported subquery node: {type(expr).__name__}")

    return _eval


def _precompute_subquery_cache(
    sub_exprs: list[Expr],
    outer_rows: list[Row],
    catalog: Catalog,
    outer_resolver: _ColumnResolver,
) -> dict[tuple[Expr, int], Any]:
    cache: dict[tuple[Expr, int], Any] = {}
    for se in sub_exprs:
        if isinstance(se, ScalarSubquery):
            ok, row_map = _try_decorrelate_scalar_agg(se, outer_rows, catalog, outer_resolver)
            if ok:
                for rid, val in row_map.items():
                    cache[(se, rid)] = val
                continue
        elif isinstance(se, Exists):
            matched_rows = set(id(r) for r in _exec_exists_filter(outer_rows, se, catalog, outer_resolver))
            for r in outer_rows:
                cache[(se, id(r))] = id(r) in matched_rows
            continue
        elif isinstance(se, InSubquery):
            # Exact per-row three-valued evaluation via uncorrelated/materialized path
            sub = se.subquery
            if sub.from_table is not None:
                sub_scope = _build_sub_scope(sub, catalog)
                equi_corr, _lp, ok = _split_correlated_predicates(sub, sub_scope, outer_resolver)
                if ok and not equi_corr:
                    _c, srows = execute_select(catalog, sub)
                    if not srows:
                        val = True if se.negated else False
                        for r in outer_rows:
                            cache[(se, id(r))] = val
                        continue
                    inner_set = {_group_val_key(sr[0]) for sr in srows if sr[0] is not None}
                    saw_null = any(sr[0] is None for sr in srows)
                    for r in outer_rows:
                        lv = eval_expr(se.expr, r, outer_resolver.get_value)
                        if lv is None:
                            cache[(se, id(r))] = None
                        elif _group_val_key(lv) in inner_set:
                            cache[(se, id(r))] = False if se.negated else True
                        elif saw_null:
                            cache[(se, id(r))] = None
                        else:
                            cache[(se, id(r))] = True if se.negated else False
                    continue
    return cache


def _make_decorrelated_subquery_eval_for_expr(
    catalog: Catalog,
    expr: Expr,
    outer_rows: list[Row],
    outer_resolver: _ColumnResolver,
) -> Any:
    subs: list[Expr] = []
    _collect_subqueries_in_expr(expr, subs)
    if not subs:
        return None
    cache = _precompute_subquery_cache(subs, outer_rows, catalog, outer_resolver)
    fallback = _make_scalar_subquery_eval(catalog, outer_resolver)

    def _eval(se: Expr, row: Row) -> Any:
        key = (se, id(row))
        if key in cache:
            return cache[key]
        return fallback(se, row)

    return _eval


def _make_decorrelated_subquery_eval(
    catalog: Catalog,
    stmt: SelectStmt,
    outer_rows: list[Row],
    outer_resolver: _ColumnResolver,
) -> Any:
    subs: list[Expr] = []
    for item in stmt.items:
        _collect_subqueries_in_expr(item.expr, subs)
    for g in stmt.group_by:
        _collect_subqueries_in_expr(g, subs)
    _collect_subqueries_in_expr(stmt.having, subs)
    for o in stmt.order_by:
        _collect_subqueries_in_expr(o.expr, subs)
    if not subs:
        return None
    cache = _precompute_subquery_cache(subs, outer_rows, catalog, outer_resolver)
    fallback = _make_scalar_subquery_eval(catalog, outer_resolver)

    def _eval(se: Expr, row: Row) -> Any:
        key = (se, id(row))
        if key in cache:
            return cache[key]
        return fallback(se, row)

    return _eval
