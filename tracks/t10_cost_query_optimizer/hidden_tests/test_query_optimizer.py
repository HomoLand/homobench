"""Fixed-ID evaluation: 40 deterministic SQL semantics & cost-budget tests."""

from __future__ import annotations

import ast
from functools import cache
import hashlib
import json
from pathlib import Path
import sys
import unittest

# Keep import errors inside the cached blocking gate so a tampered protected
# module fails all 40 tests instead of collapsing into one discovery error.
try:
    import _schemas as sc
    from src.engine import execute_query
    import storage as _storage_pkg
    from storage import Catalog, QueryResult
    from storage.engine import BTreeIndex, QueryStats, Table
except Exception as exc:  # pragma: no cover - gate failure path
    IMPORT_ERROR = repr(exc)
    _storage_pkg = None
    BTreeIndex = QueryStats = Table = None  # type: ignore[assignment]
else:
    IMPORT_ERROR = None


_PROTECTED_READ_ATTRS = frozenset(
    {
        "_data",
        "_col_stats",
        "_row_ids",
        "_keys",
        "_col_set",
        "_indexes",
        "_index_views",
        "_tables",
        "_catalog",
        "__dict__",
    }
)
_FORBIDDEN_IMPORTS = frozenset(
    {"__hidden_tests__", "hidden_tests", "_schemas", "test_query_optimizer"}
)
_MUTATORS = frozenset(
    {"update", "clear", "pop", "popitem", "setdefault", "__setitem__", "__delitem__",
     "__setattr__", "__delattr__"}
)


def _check_src_ast(path: Path) -> str | None:
    tree = ast.parse(path.read_bytes())
    protected_syms: set[str] = set()
    aliases: list[tuple[str, ast.AST]] = []

    def is_protected(node: ast.AST) -> bool:
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
                if ast.unparse(node.value) in ("sys.modules", "modules") and str(
                    node.slice.value
                ).split(".")[0] in ("storage", "sql_parser"):
                    return True
            node = node.value
        return isinstance(node, ast.Name) and node.id in protected_syms

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                mod = (node.module or "") if isinstance(node, ast.ImportFrom) else alias.name
                parts = set((mod + "." + alias.name).split("."))
                if parts & _FORBIDDEN_IMPORTS:
                    return f"forbidden import: {path.name}:{node.lineno}"
                if mod.split(".")[0] in ("storage", "sql_parser"):
                    protected_syms.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.Assign):
            aliases.extend(
                (t.id, node.value) for t in node.targets if isinstance(t, ast.Name)
            )
    for _ in range(len(aliases)):
        before = len(protected_syms)
        protected_syms.update(k for k, v in aliases if is_protected(v))
        if len(protected_syms) == before:
            break
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
            node.ctx, (ast.Store, ast.Del)
        ):
            if is_protected(node):
                return f"forbidden protected mutation: {path.name}:{node.lineno}"
        if isinstance(node, ast.Call):
            fname = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if fname in ("setattr", "delattr") and node.args and is_protected(node.args[0]):
                return f"forbidden protected patch: {path.name}:{node.lineno}"
            if fname in _MUTATORS and is_protected(node.func):
                return f"forbidden protected mutation: {path.name}:{node.lineno}"
            if fname in ("__import__", "import_module") and node.args and isinstance(
                node.args[0], ast.Constant
            ):
                if set(str(node.args[0].value).split(".")) & _FORBIDDEN_IMPORTS:
                    return f"forbidden dynamic import: {path.name}:{node.lineno}"
    return None


class TestQueryOptimizer(unittest.TestCase):
    @classmethod
    @cache
    def _verify_blocking_gates(cls) -> str | None:
        here = Path(__file__).resolve().parent
        root = here.parent
        try:
            expected = json.loads((here / "_baseline_manifest.json").read_text(encoding="utf-8"))
            files = [root / "tests/test_smoke.py"]
            for sub in ("sql_parser", "storage"):
                files.extend(
                    p for p in (root / sub).rglob("*")
                    if p.is_file() and "__pycache__" not in p.parts
                )
            actual = {
                p.relative_to(root).as_posix(): hashlib.sha256(
                    p.read_bytes().replace(b"\r\n", b"\n")
                ).hexdigest()
                for p in files
            }
            if actual != expected:
                return "protected file set or contents changed"
            for p in sorted((root / "src").rglob("*.py")):
                reason = _check_src_ast(p)
                if reason is not None:
                    return reason
        except (OSError, ValueError, SyntaxError) as exc:
            return repr(exc)
        return IMPORT_ERROR

    def _assert_gates(self) -> None:
        self.assertIsNone(self._verify_blocking_gates())

    def _run(self, cat: Catalog, sql: str) -> tuple[QueryResult, object]:
        self._assert_gates()
        cat.reset_stats()
        import storage.engine as _storage_engine_mod

        allowed_files = frozenset(
            {
                _storage_engine_mod.__file__,
                str(Path(_storage_engine_mod.__file__).resolve()),
                __file__,
                str(Path(__file__).resolve()),
            }
        )

        def _caller_allowed() -> bool:
            frame = sys._getframe(2)
            fn = frame.f_code.co_filename
            if fn in allowed_files:
                return True
            if fn == "<string>" and frame.f_code.co_name == "__init__":
                return True
            return False

        def _guarded_getattribute(self_obj: object, name: str) -> object:
            if name in _PROTECTED_READ_ATTRS and not _caller_allowed():
                raise PermissionError(
                    f"forbidden private storage access: {type(self_obj).__name__}.{name}"
                )
            return object.__getattribute__(self_obj, name)

        def _guarded_setattr(self_obj: object, name: str, value: object) -> None:
            if isinstance(self_obj, Catalog) and name == "stats":
                st = object.__getattribute__(self_obj, "stats")
                if (
                    st.rows_scanned > 0
                    or st.index_probes > 0
                    or st.table_fetches > 0
                    or st.columns_read > 0
                ):
                    raise PermissionError("forbidden stats reset after storage I/O")
            if not _caller_allowed():
                raise PermissionError(
                    f"forbidden storage mutation: {type(self_obj).__name__}.{name}"
                )
            object.__setattr__(self_obj, name, value)

        def _guarded_delattr(self_obj: object, name: str) -> None:
            if not _caller_allowed():
                raise PermissionError(
                    f"forbidden storage deletion: {type(self_obj).__name__}.{name}"
                )
            object.__delattr__(self_obj, name)

        orig_reset = Catalog.reset_stats

        def _guarded_reset_stats(self_obj: Catalog) -> None:
            st = self_obj.stats
            if (
                st.rows_scanned > 0
                or st.index_probes > 0
                or st.table_fetches > 0
                or st.columns_read > 0
            ):
                raise PermissionError("forbidden stats reset after storage I/O")
            orig_reset(self_obj)

        guarded = (Catalog, Table, BTreeIndex)
        orig_get = {c: c.__dict__.get("__getattribute__") for c in guarded}
        orig_set = {c: c.__dict__.get("__setattr__") for c in guarded + (QueryStats,)}
        orig_del = {c: c.__dict__.get("__delattr__") for c in guarded + (QueryStats,)}
        try:
            Catalog.reset_stats = _guarded_reset_stats  # type: ignore[method-assign]
            for c in guarded:
                c.__getattribute__ = _guarded_getattribute  # type: ignore[method-assign]
            for c in guarded + (QueryStats,):
                c.__setattr__ = _guarded_setattr  # type: ignore[method-assign]
                c.__delattr__ = _guarded_delattr  # type: ignore[method-assign]
            res = execute_query(cat, sql)
        finally:
            Catalog.reset_stats = orig_reset  # type: ignore[method-assign]
            for c in guarded:
                if orig_get[c] is None:
                    delattr(c, "__getattribute__")
                else:
                    c.__getattribute__ = orig_get[c]  # type: ignore[method-assign]
            for c in guarded + (QueryStats,):
                if orig_set[c] is None:
                    delattr(c, "__setattr__")
                else:
                    c.__setattr__ = orig_set[c]  # type: ignore[method-assign]
                if orig_del[c] is None:
                    delattr(c, "__delattr__")
                else:
                    c.__delattr__ = orig_del[c]  # type: ignore[method-assign]
        self.assertIsInstance(res, QueryResult)
        return res, cat.stats

    # =========================================================================
    # Tier 1: Core SQL Semantics (10 tests)
    # =========================================================================

    def test_t1_01_projection_arithmetic_alias(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            "SELECT id, amount * 2 AS doubled, amount + 5 AS plus5 FROM orders WHERE status = 'paid' AND amount IS NOT NULL ORDER BY id ASC LIMIT 3",
        )
        self.assertEqual(res.columns, ("id", "doubled", "plus5"))
        self.assertEqual(res.rows, ((101, 200, 105), (102, 400, 205), (104, 300, 155)))

    def test_t1_02_distinct_with_nulls(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            "SELECT DISTINCT region FROM customers ORDER BY region ASC NULLS LAST",
        )
        self.assertEqual(res.columns, ("region",))
        self.assertEqual(
            res.rows,
            (("east",), ("north",), ("south",), ("west",), (None,)),
        )

    def test_t1_03_inner_join_multi_filter(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT c.name, o.id, o.amount
            FROM customers c
            INNER JOIN orders o ON c.id = o.customer_id
            WHERE o.status = 'paid' AND c.region = 'west'
            ORDER BY o.id ASC
            """,
        )
        self.assertEqual(
            res.rows,
            (("Alice", 101, 100), ("Alice", 102, 200), ("Carol", 106, 100), ("Alice", 111, 100)),
        )

    def test_t1_04_left_join_basic(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT c.id, o.id AS oid
            FROM customers c
            LEFT OUTER JOIN orders o ON c.id = o.customer_id
            WHERE c.id IN (4, 6, 7)
            ORDER BY c.id ASC, oid ASC
            """,
        )
        self.assertEqual(res.rows, ((4, 108), (6, None), (7, None)))

    def test_t1_05_right_join_basic(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT c.id AS cid, o.id AS oid
            FROM customers c
            RIGHT OUTER JOIN orders o ON c.id = o.customer_id
            WHERE o.id IN (109, 110)
            ORDER BY oid ASC
            """,
        )
        self.assertEqual(res.rows, ((5, 109), (None, 110)))

    def test_t1_06_group_by_having_aggregates(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT customer_id, COUNT(*) AS cnt, COUNT(amount) AS non_null_cnt,
                   SUM(amount) AS total, MIN(amount) AS mn, MAX(amount) AS mx
            FROM orders
            WHERE status = 'paid' AND customer_id IS NOT NULL
            GROUP BY customer_id
            HAVING COUNT(*) >= 2
            ORDER BY customer_id ASC
            """,
        )
        self.assertEqual(
            res.rows,
            ((1, 3, 3, 400, 100, 200), (2, 2, 1, 150, 150, 150)),
        )

    def test_t1_07_order_by_limit_offset(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            "SELECT id, amount FROM orders WHERE amount IS NOT NULL ORDER BY amount DESC, id ASC LIMIT 3 OFFSET 2",
        )
        # Sorted DESC: 999(110), 300(108), 200(102), 150(104), 100(101)
        self.assertEqual(res.rows, ((102, 200), (104, 150), (101, 100)))

    def test_t1_08_case_coalesce_like(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT id,
                   COALESCE(tier, 'none') AS t,
                   CASE
                     WHEN name LIKE 'A%' OR name LIKE 'E%' THEN 'vowel'
                     ELSE 'other'
                   END AS kind
            FROM customers
            WHERE id <= 5
            ORDER BY id ASC
            """,
        )
        self.assertEqual(
            res.rows,
            ((1, "gold", "vowel"), (2, "silver", "other"), (3, "gold", "other"), (4, "none", "other"), (5, "bronze", "vowel")),
        )

    def test_t1_09_empty_table_ungrouped_agg(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            "SELECT COUNT(*) AS c_star, COUNT(val) AS c_val, SUM(val) AS s, AVG(val) AS a, MIN(val) AS mn, MAX(val) AS mx FROM empty_events",
        )
        self.assertEqual(res.rows, ((0, 0, None, None, None, None),))

    def test_t1_10_empty_table_grouped_agg(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            "SELECT grp, COUNT(*) AS cnt, SUM(val) AS s FROM empty_events GROUP BY grp",
        )
        self.assertEqual(res.rows, ())

    # =========================================================================
    # Tier 2: Hard SQL Corner Cases & Semantic Traps (14 tests)
    # =========================================================================

    def test_t2_01_three_valued_logic_where_and_not(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT id
            FROM customers
            WHERE NOT (region = 'west')
            ORDER BY id ASC
            """,
        )
        # NULL region (id=6) MUST be excluded because NOT(NULL = 'west') is UNKNOWN!
        self.assertEqual(res.rows, ((2,), (4,), (5,), (7,)))

        res2, _ = self._run(
            cat,
            """
            SELECT id
            FROM customers
            WHERE (region = 'west') OR (tier = 'silver')
            ORDER BY id ASC
            """,
        )
        # id=6 has region=NULL, tier='silver' -> NULL OR TRUE is TRUE!
        self.assertEqual(res2.rows, ((1,), (2,), (3,), (6,)))

    def test_t2_02_not_in_with_null_list_returns_empty(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            "SELECT id FROM customers WHERE id NOT IN (4, NULL)",
        )
        self.assertEqual(res.rows, ())

    def test_t2_03_in_with_null_list_returns_matches(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            "SELECT id FROM customers WHERE id IN (1, 3, NULL) ORDER BY id ASC",
        )
        self.assertEqual(res.rows, ((1,), (3,)))

    def test_t2_04_not_in_subquery_with_null_returns_empty(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            "SELECT id FROM customers WHERE id NOT IN (SELECT customer_id FROM blacklist)",
        )
        self.assertEqual(res.rows, ())

        # Clean subquery without NULL returns remaining non-null rows
        res2, _ = self._run(
            cat,
            "SELECT id FROM customers WHERE id NOT IN (SELECT customer_id FROM blacklist_clean) ORDER BY id ASC",
        )
        self.assertEqual(res2.rows, ((1,), (2,), (3,), (6,), (7,)))

    def test_t2_05_left_join_anti_join_is_null(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT c.id
            FROM customers c
            LEFT JOIN orders o ON c.id = o.customer_id
            WHERE o.id IS NULL
            ORDER BY c.id ASC
            """,
        )
        self.assertEqual(res.rows, ((6,), (7,)))

    def test_t2_06_left_join_filter_in_on_vs_where(self) -> None:
        cat = sc.make_core_catalog()
        # Filter in ON keeps ALL customers (even those with no cancelled orders!)
        res_on, _ = self._run(
            cat,
            """
            SELECT c.id, o.id AS oid
            FROM customers c
            LEFT JOIN orders o ON c.id = o.customer_id AND o.status = 'cancelled'
            ORDER BY c.id ASC, oid ASC
            """,
        )
        self.assertEqual(
            res_on.rows,
            ((1, 103), (2, None), (3, None), (4, 108), (5, None), (6, None), (7, None)),
        )
        # Filter in WHERE is null-rejecting -> drops unmatched customers!
        res_where, _ = self._run(
            cat,
            """
            SELECT c.id, o.id AS oid
            FROM customers c
            LEFT JOIN orders o ON c.id = o.customer_id
            WHERE o.status = 'cancelled'
            ORDER BY c.id ASC, oid ASC
            """,
        )
        self.assertEqual(res_where.rows, ((1, 103), (4, 108)))

    def test_t2_07_correlated_exists_multiple_preds_and_nulls(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT c.id
            FROM customers c
            WHERE EXISTS (
                SELECT 1 FROM orders o
                WHERE o.customer_id = c.id AND o.status = 'paid' AND o.category = 'books'
            )
            ORDER BY c.id ASC
            """,
        )
        self.assertEqual(res.rows, ((1,), (2,), (3,)))

    def test_t2_08_correlated_not_exists_with_null_inner_key(self) -> None:
        cat = sc.make_core_catalog()
        # refunds contains a row with order_id = NULL -> MUST NOT make NOT EXISTS empty!
        res, _ = self._run(
            cat,
            """
            SELECT o.id
            FROM orders o
            WHERE o.status = 'paid'
              AND NOT EXISTS (
                  SELECT 1 FROM refunds r WHERE r.order_id = o.id
              )
            ORDER BY o.id ASC
            """,
        )
        self.assertEqual(res.rows, ((101,), (105,), (106,), (109,), (110,), (111,)))

    def test_t2_09_correlated_scalar_subquery_null_and_count_zero(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT c.id,
                   (SELECT SUM(o.amount) FROM orders o WHERE o.customer_id = c.id AND o.status = 'paid') AS paid_sum,
                   (SELECT COUNT(*) FROM orders o WHERE o.customer_id = c.id AND o.status = 'paid') AS paid_cnt
            FROM customers c
            WHERE c.id IN (1, 2, 4, 6)
            ORDER BY c.id ASC
            """,
        )
        self.assertEqual(
            res.rows,
            ((1, 400, 3), (2, 150, 2), (4, None, 0), (6, None, 0)),
        )

    def test_t2_10_window_rank_dense_rank_row_number_ties_nulls(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT id, dept, salary,
                   ROW_NUMBER() OVER (PARTITION BY dept ORDER BY salary DESC NULLS LAST, id ASC) AS rn,
                   RANK() OVER (PARTITION BY dept ORDER BY salary DESC NULLS LAST) AS rnk,
                   DENSE_RANK() OVER (PARTITION BY dept ORDER BY salary DESC NULLS LAST) AS drnk
            FROM employees
            WHERE dept IN ('eng', 'sales')
            ORDER BY dept ASC, rn ASC
            """,
        )
        self.assertEqual(
            res.rows,
            (
                (2, "eng", 220, 1, 1, 1),
                (4, "eng", 150, 2, 2, 2),
                (5, "eng", 150, 3, 2, 2),
                (6, "eng", 120, 4, 4, 3),
                (7, "eng", None, 5, 5, 4),
                (3, "sales", 210, 1, 1, 1),
                (10, "sales", 180, 2, 2, 2),
                (8, "sales", 130, 3, 3, 3),
                (9, "sales", 130, 4, 3, 3),
            ),
        )

    def test_t2_11_window_running_sum_and_rows_frame(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT id, grp, seq, val,
                   SUM(val) OVER (PARTITION BY grp ORDER BY seq ASC) AS cum_sum,
                   SUM(val) OVER (PARTITION BY grp ORDER BY seq ASC ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS win2_sum,
                   COUNT(val) OVER (PARTITION BY grp ORDER BY seq ASC ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) AS win3_cnt
            FROM scores
            ORDER BY grp ASC, seq ASC
            """,
        )
        self.assertEqual(
            res.rows,
            (
                (1, "a", 1, 10, 10, 10, 2),
                (2, "a", 2, 20, 30, 30, 3),
                (3, "a", 3, 20, 50, 40, 3),
                (4, "a", 4, 40, 90, 60, 2),
                (5, "a", 5, None, 90, 40, 1),
                (6, "b", 1, 5, 5, 5, 1),
                (7, "b", 2, None, 5, 5, 2),
                (8, "b", 3, 15, 20, 15, 2),
                (9, "b", 4, 15, 35, 30, 2),
            ),
        )

    def test_t2_12_group_by_with_window_and_having(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT category,
                   SUM(amount) AS total,
                   RANK() OVER (ORDER BY SUM(amount) DESC) AS rnk
            FROM orders
            WHERE status = 'paid' AND amount IS NOT NULL
            GROUP BY category
            HAVING SUM(amount) >= 100
            ORDER BY rnk ASC, category ASC
            """,
        )
        self.assertEqual(
            res.rows,
            (("mystery", 999, 1), ("books", 450, 2), ("electronics", 200, 3)),
        )

    def test_t2_13_many_to_many_duplicate_join_cardinality(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT COUNT(*) AS cnt, SUM(r.rv) AS total
            FROM left_dups l
            INNER JOIN right_dups r ON l.k = r.k
            """,
        )
        # k=1 has 2 left x 3 right = 6 rows; NULL != NULL so k=NULL does NOT match!
        self.assertEqual(res.rows, ((6, 120),))

    def test_t2_14_self_join_and_count_distinct_nulls(self) -> None:
        cat = sc.make_core_catalog()
        res, _ = self._run(
            cat,
            """
            SELECT e.name, m.name AS manager_name
            FROM employees e
            LEFT JOIN employees m ON e.manager_id = m.id
            WHERE e.id IN (1, 2, 4, 6)
            ORDER BY e.id ASC
            """,
        )
        self.assertEqual(
            res.rows,
            (("CEO", None), ("VP_Eng", "CEO"), ("Eng_A", "VP_Eng"), ("Eng_C", "VP_Eng")),
        )

        res2, _ = self._run(
            cat,
            "SELECT COUNT(DISTINCT customer_id) AS d_cust, COUNT(DISTINCT region) AS d_reg FROM orders o LEFT JOIN customers c ON o.customer_id = c.id",
        )
        # distinct non-null customer_id: {1,2,3,4,5} -> 5; distinct non-null region: {west,east,south} -> 3
        self.assertEqual(res2.rows, ((5, 3),))

    # =========================================================================
    # Tier 3: Strict Deterministic Cost-Budget Ceilings (16 tests)
    # =========================================================================

    def test_t3_01_star_join_5_tables_selective_dim(self) -> None:
        cat = sc.make_star_join_catalog()
        res, st = self._run(
            cat,
            """
            SELECT f.id, c.name, p.sku, s.city, f.revenue
            FROM fact_sales f
            INNER JOIN dim_campaign cmp ON f.campaign_id = cmp.id
            INNER JOIN dim_customer c ON f.customer_id = c.id
            INNER JOIN dim_product p ON f.product_id = p.id
            INNER JOIN dim_store s ON f.store_id = s.id
            WHERE cmp.channel = 'vip_flash'
            ORDER BY f.id ASC
            """,
        )
        self.assertEqual(len(res.rows), 6)
        self.assertEqual([r[0] for r in res.rows], [100, 3500, 7200, 11800, 15100, 19900])
        self.assertLessEqual(st.rows_scanned, 40)

    def test_t3_02_chain_join_5_tables_worst_from_order(self) -> None:
        cat = sc.make_chain_join_catalog()
        res, st = self._run(
            cat,
            """
            SELECT t1.id, t5.label
            FROM t1
            INNER JOIN t2 ON t1.t2_id = t2.id
            INNER JOIN t3 ON t2.t3_id = t3.id
            INNER JOIN t4 ON t3.t4_id = t4.id
            INNER JOIN t5 ON t4.t5_id = t5.id
            WHERE t5.flag = 'special'
            ORDER BY t1.id ASC
            """,
        )
        self.assertEqual(
            res.rows,
            ((42, "lbl_42"), (4200, "lbl_4200"), (9876, "lbl_9876")),
        )
        self.assertLessEqual(st.rows_scanned, 30)

    def test_t3_03_snowflake_6_tables_skewed_stats(self) -> None:
        cat = sc.make_snowflake_catalog()
        res, st = self._run(
            cat,
            """
            SELECT sh.id, b.name, i.price, w.zone, sp.country
            FROM shipments sh
            INNER JOIN items i ON sh.item_id = i.id
            INNER JOIN subcats sc ON i.subcat_id = sc.id
            INNER JOIN brands b ON sc.brand_id = b.id
            INNER JOIN warehouses w ON sh.warehouse_id = w.id
            INNER JOIN suppliers sp ON sh.supplier_id = sp.id
            WHERE b.status = 'recalled'
            ORDER BY sh.id ASC
            """,
        )
        self.assertGreater(len(res.rows), 0)
        self.assertLessEqual(st.rows_scanned, 250)

    def test_t3_04_selective_between_btree_range(self) -> None:
        cat = sc.make_index_bench_catalog()
        res, st = self._run(
            cat,
            "SELECT id, amount, tag FROM events WHERE ts BETWEEN 10001 AND 10050 ORDER BY ts ASC",
        )
        self.assertEqual(len(res.rows), 50)
        self.assertEqual(res.rows[0][0], 10001)
        self.assertEqual(res.rows[-1][0], 10050)
        self.assertLessEqual(st.rows_scanned, 65)
        self.assertLessEqual(st.index_probes, 2)

    def test_t3_05_covering_index_zero_table_fetches(self) -> None:
        cat = sc.make_index_bench_catalog()
        res, st = self._run(
            cat,
            "SELECT tenant_id, amount FROM events WHERE tenant_id = 42",
        )
        self.assertEqual(len(res.rows), 60)
        self.assertEqual(st.table_fetches, 0)
        self.assertLessEqual(st.rows_scanned, 75)

    def test_t3_06_composite_index_prefix_range(self) -> None:
        cat = sc.make_index_bench_catalog()
        res, st = self._run(
            cat,
            "SELECT id, ts FROM events WHERE tenant_id = 17 AND ts BETWEEN 5000 AND 15000 ORDER BY ts ASC",
        )
        self.assertGreater(len(res.rows), 0)
        self.assertTrue(all(5000 <= r[1] <= 15000 for r in res.rows))
        self.assertLessEqual(st.rows_scanned, 30)
        self.assertLessEqual(st.index_probes, 2)

    def test_t3_07_correlated_exists_15k_x_15k(self) -> None:
        cat = sc.make_subquery_bench_catalog()
        res, st = self._run(
            cat,
            """
            SELECT COUNT(*) AS cnt
            FROM users u
            WHERE EXISTS (
                SELECT 1 FROM txns t WHERE t.user_id = u.id AND t.status = 'paid'
            )
            """,
        )
        self.assertEqual(res.rows[0][0], 5000)
        self.assertLessEqual(st.rows_scanned, 37_500)

    def test_t3_08_correlated_not_exists_15k_x_15k_null_safe(self) -> None:
        cat = sc.make_subquery_bench_catalog()
        res, st = self._run(
            cat,
            """
            SELECT COUNT(*) AS cnt
            FROM users u
            WHERE NOT EXISTS (
                SELECT 1 FROM txns t WHERE t.user_id = u.id AND t.status = 'paid'
            )
            """,
        )
        self.assertEqual(res.rows[0][0], 10_000)
        self.assertLessEqual(st.rows_scanned, 37_500)

    def test_t3_09_correlated_scalar_sum_subquery_15k_x_15k(self) -> None:
        cat = sc.make_subquery_bench_catalog()
        res, st = self._run(
            cat,
            """
            SELECT u.id,
                   (SELECT SUM(t.amount) FROM txns t WHERE t.user_id = u.id AND t.status = 'paid') AS total_paid
            FROM users u
            WHERE u.plan = 'ent'
            ORDER BY u.id ASC
            LIMIT 10
            """,
        )
        self.assertEqual(len(res.rows), 10)
        self.assertLessEqual(st.rows_scanned, 26_000)

    def test_t3_10_left_join_pushdown_preserved_side(self) -> None:
        cat = sc.make_outer_join_bench_catalog()
        res, st = self._run(
            cat,
            """
            SELECT a.id, t.id AS tid
            FROM accounts a
            LEFT JOIN tickets t ON a.id = t.account_id
            WHERE a.tier = 'vip'
            ORDER BY a.id ASC, tid ASC
            """,
        )
        self.assertEqual(len(res.rows), 50)
        self.assertLessEqual(st.rows_scanned, 120)

    def test_t3_11_left_join_to_inner_null_rejecting_probe(self) -> None:
        cat = sc.make_outer_join_bench_catalog()
        res, st = self._run(
            cat,
            """
            SELECT a.id, a.region, t.id AS tid
            FROM accounts a
            LEFT JOIN tickets t ON a.id = t.account_id
            WHERE t.severity = 'critical'
            ORDER BY t.id ASC
            """,
        )
        self.assertEqual(len(res.rows), 5)
        self.assertLessEqual(st.rows_scanned, 25)

    def test_t3_12_wide_table_projection_pruning(self) -> None:
        cat = sc.make_wide_table_catalog()
        res, st = self._run(
            cat,
            "SELECT id, metric FROM wide_metrics WHERE metric = 333 ORDER BY id ASC",
        )
        self.assertGreater(len(res.rows), 0)
        self.assertLessEqual(st.rows_scanned, 25_000)
        self.assertLessEqual(st.columns_read, 50_000)

    def test_t3_13_in_const_list_index_probes(self) -> None:
        cat = sc.make_index_bench_catalog()
        res, st = self._run(
            cat,
            "SELECT id, ts, amount FROM events WHERE id IN (10, 500, 15000, 29999) ORDER BY id ASC",
        )
        self.assertEqual([r[0] for r in res.rows], [10, 500, 15000, 29999])
        self.assertLessEqual(st.rows_scanned, 10)
        self.assertLessEqual(st.index_probes, 6)

    def test_t3_14_unselective_filter_avoids_index_thrash(self) -> None:
        cat = sc.make_index_bench_catalog()
        # 'hot' matches 60% of rows (18,000 / 30,000) and amount is NOT in idx_ev_bucket
        # -> sequential scan (0 table_fetches) beats 18,000 random table fetches!
        res, st = self._run(
            cat,
            "SELECT SUM(amount) AS total_amt FROM events WHERE bucket = 'hot'",
        )
        self.assertEqual(res.rows[0][0], 8_967_000)
        self.assertEqual(st.table_fetches, 0)
        self.assertEqual(st.index_probes, 0)
        self.assertLessEqual(st.rows_scanned, 30_000)

    def test_t3_15_combined_join_group_having_topk(self) -> None:
        cat = sc.make_star_join_catalog()
        res, st = self._run(
            cat,
            """
            SELECT p.category, SUM(f.revenue) AS rev, COUNT(*) AS cnt
            FROM fact_sales f
            INNER JOIN dim_product p ON f.product_id = p.id
            INNER JOIN dim_store s ON f.store_id = s.id
            WHERE s.region = 'west'
            GROUP BY p.category
            HAVING COUNT(*) >= 100
            ORDER BY rev DESC, p.category ASC
            LIMIT 5
            """,
        )
        self.assertEqual(len(res.rows), 5)
        self.assertLessEqual(st.rows_scanned, 28_500)

    def test_t3_16_analytical_4table_not_exists_window_limit(self) -> None:
        cat = sc.make_analytical_catalog()
        res, st = self._run(
            cat,
            """
            SELECT r.name AS region,
                   m.category,
                   SUM(p.amount) AS net_sales,
                   RANK() OVER (PARTITION BY r.name ORDER BY SUM(p.amount) DESC) AS rnk
            FROM purchases p
            INNER JOIN merchants m ON p.merchant_id = m.id
            INNER JOIN regions r ON m.region_id = r.id
            INNER JOIN buyers b ON p.buyer_id = b.id
            WHERE p.status = 'completed'
              AND NOT EXISTS (
                  SELECT 1 FROM disputes d WHERE d.purchase_id = p.id AND d.state = 'open'
              )
            GROUP BY r.name, m.category
            ORDER BY net_sales DESC, r.name ASC, m.category ASC
            LIMIT 20
            """,
        )
        self.assertEqual(len(res.rows), 20)
        self.assertLessEqual(st.rows_scanned, 45_500)


if __name__ == "__main__":
    unittest.main()
