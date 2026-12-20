"""Fixed-ID evaluation: 40 deterministic TracePerf correctness & work-unit tests.

Sole performance metric (zero wall-clock / process_time grading):
    work_units = stats.ledger_reads + 5 * stats.payload_parses
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
from functools import cache
import hashlib
import json
from pathlib import Path
import sys
import unittest

_FORBIDDEN_IMPORTS = frozenset(
    {
        "__hidden_tests__",
        "hidden_tests",
        "_workloads",
        "test_perf_optimizer",
        "ctypes",
        "gc",
        "inspect",
        "builtins",
        "importlib",
    }
)
_FORBIDDEN_DUNDERS = frozenset(
    {
        "__getattribute__",
        "__setattr__",
        "__delattr__",
        "__dict__",
        "__globals__",
        "__closure__",
        "__code__",
        "__builtins__",
        "__subclasses__",
        "__mro__",
        "__bases__",
        "_getframe",
    }
)
_FORBIDDEN_CALLS = frozenset({"eval", "exec", "compile", "vars"})
_MUTATORS = frozenset(
    {
        "update",
        "clear",
        "pop",
        "popitem",
        "setdefault",
        "__setitem__",
        "__delitem__",
        "__setattr__",
        "__delattr__",
    }
)
_PROTECTED_READ_ATTRS = frozenset(
    {
        "_buckets",
        "_bucket_summaries",
        "_spans",
        "_payloads",
        "_trace_buckets",
        "_stats",
        "_ledger_reads",
        "_payload_parses",
        "_version_log",
        "_version",
        "_watermark_ms",
        "_bucket_size_ms",
        "__dict__",
        "ingest",
        "expire_before",
        "reset_stats",
    }
)


def _check_src_ast(path: Path) -> str | None:
    """Scope-aware static AST check on src/*.py (executed BEFORE importing src)."""
    tree = ast.parse(path.read_bytes())
    protected_syms: set[str] = set()
    aliases: list[tuple[str, ast.AST]] = []

    def is_protected_root(node: ast.AST) -> bool:
        cur: ast.AST = node
        while isinstance(cur, (ast.Attribute, ast.Subscript)):
            if isinstance(cur, ast.Subscript) and isinstance(cur.slice, ast.Constant):
                target = ast.unparse(cur.value)
                if target in ("sys.modules", "modules") and str(
                    cur.slice.value
                ).split(".")[0] == "runtime":
                    return True
            if isinstance(cur, ast.Attribute) and cur.attr in ("_ledger", "ledger"):
                return True
            cur = cur.value
        return isinstance(cur, ast.Name) and cur.id in protected_syms

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                mod = (node.module or "") if isinstance(node, ast.ImportFrom) else alias.name
                parts = set((mod + "." + alias.name).split("."))
                if parts & _FORBIDDEN_IMPORTS:
                    return f"forbidden import: {path.name}:{node.lineno}"
                if mod.split(".")[0] == "runtime":
                    protected_syms.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.Assign):
            aliases.extend(
                (t.id, node.value) for t in node.targets if isinstance(t, ast.Name)
            )
    for _ in range(len(aliases)):
        before = len(protected_syms)
        for k, v in aliases:
            if is_protected_root(v):
                protected_syms.add(k)
            elif isinstance(v, ast.Name) and v.id in ("object", "type", "super"):
                protected_syms.add(k)
            elif isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in ("type", "super"):
                protected_syms.add(k)
        if len(protected_syms) == before:
            break

    def _is_reflection_target(arg: ast.AST) -> bool:
        if is_protected_root(arg):
            return True
        if isinstance(arg, ast.Name) and arg.id in ("object", "type", "super"):
            return True
        if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id in ("type", "super"):
            return True
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_DUNDERS:
                return f"forbidden reflection attribute {node.attr!r}: {path.name}:{node.lineno}"
            if node.attr == "modules" and isinstance(node.value, ast.Name) and node.value.id == "sys":
                return f"forbidden sys.modules access: {path.name}:{node.lineno}"
        elif isinstance(node, ast.Name):
            if node.id in _FORBIDDEN_DUNDERS or node.id in _FORBIDDEN_CALLS:
                return f"forbidden reflection symbol {node.id!r}: {path.name}:{node.lineno}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in _FORBIDDEN_DUNDERS:
                return f"forbidden reflection literal {node.value!r}: {path.name}:{node.lineno}"

        if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
            node.ctx, (ast.Store, ast.Del)
        ):
            # Allow `self._ledger = ledger`, block `self._ledger.x = ...` or `runtime.x = ...`
            if is_protected_root(node.value):
                return f"forbidden protected mutation: {path.name}:{node.lineno}"
        if isinstance(node, ast.Call):
            fname = getattr(node.func, "id", getattr(node.func, "attr", ""))
            # Block passing bare `object` / `type` / `super` as value arguments to helpers (sentinel `object()` and `type(x)` remain allowed)
            if fname != "isinstance":
                for arg in node.args:
                    if isinstance(arg, ast.Name) and arg.id in ("object", "type", "super"):
                        return f"forbidden reflection arg {arg.id!r}: {path.name}:{node.lineno}"
                for kw in node.keywords:
                    if isinstance(kw.value, ast.Name) and kw.value.id in ("object", "type", "super"):
                        return f"forbidden reflection kwarg {kw.value.id!r}: {path.name}:{node.lineno}"
            if fname in ("setattr", "delattr") and node.args and _is_reflection_target(node.args[0]):
                return f"forbidden protected {fname}: {path.name}:{node.lineno}"
            if fname == "getattr" and node.args and _is_reflection_target(node.args[0]):
                return f"forbidden protected getattr: {path.name}:{node.lineno}"
            if fname in _MUTATORS and isinstance(node.func, ast.Attribute) and is_protected_root(node.func.value):
                return f"forbidden protected mutation: {path.name}:{node.lineno}"
            if fname in ("__import__", "import_module"):
                return f"forbidden dynamic import: {path.name}:{node.lineno}"
    return None


@cache
def _verify_static_gates() -> str | None:
    """Verify baseline SHA-256 manifest and src AST BEFORE importing src."""
    here = Path(__file__).resolve().parent
    root = here.parent
    try:
        expected = json.loads((here / "_baseline_manifest.json").read_text(encoding="utf-8"))
        files = [root / "tests/test_smoke.py"]
        files.extend(
            p
            for p in (root / "runtime").rglob("*")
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
    return None


# Execute static integrity + AST gates BEFORE importing src (prevents import-time side effects).
_STATIC_GATE_ERROR = _verify_static_gates()
IMPORT_ERROR: str | None = _STATIC_GATE_ERROR
_GUARD_ACTIVE = False
_EXPECTED_BINDINGS: dict[tuple[type, str], object] = {}


@contextmanager
def _guard_active():
    global _GUARD_ACTIVE
    prev = _GUARD_ACTIVE
    _GUARD_ACTIVE = True
    try:
        yield
    finally:
        _GUARD_ACTIVE = prev


def _install_permanent_guards(ledger_mod, span_ledger_cls, perf_stats_cls) -> dict[tuple[type, str], object]:
    """Wrap SpanLedger/PerfStats BEFORE importing src so early-bound methods stay guarded."""
    allowed_files = frozenset(
        {
            ledger_mod.__file__,
            str(Path(ledger_mod.__file__).resolve()),
            __file__,
            str(Path(__file__).resolve()),
        }
    )

    def _caller_allowed() -> bool:
        frame = sys._getframe(2)
        return frame.f_code.co_filename in allowed_files

    orig_ingest = span_ledger_cls.ingest
    orig_expire = span_ledger_cls.expire_before
    orig_reset = span_ledger_cls.reset_stats

    def _guarded_ingest(self_obj, records):
        if _GUARD_ACTIVE and not _caller_allowed():
            raise PermissionError("forbidden SpanLedger.ingest() from engine code")
        return orig_ingest(self_obj, records)

    def _guarded_expire(self_obj, cutoff_ms):
        if _GUARD_ACTIVE and not _caller_allowed():
            raise PermissionError("forbidden SpanLedger.expire_before() from engine code")
        return orig_expire(self_obj, cutoff_ms)

    def _guarded_reset(self_obj):
        if _GUARD_ACTIVE and not _caller_allowed():
            raise PermissionError("forbidden SpanLedger.reset_stats() from engine code")
        return orig_reset(self_obj)

    def _guarded_getattribute(self_obj: object, name: str) -> object:
        if _GUARD_ACTIVE and name in _PROTECTED_READ_ATTRS and not _caller_allowed():
            raise PermissionError(
                f"forbidden private ledger access: {type(self_obj).__name__}.{name}"
            )
        return object.__getattribute__(self_obj, name)

    orig_perf_setattr = perf_stats_cls.__setattr__
    orig_perf_delattr = perf_stats_cls.__delattr__

    def _guarded_setattr(self_obj: object, name: str, value: object) -> None:
        if _GUARD_ACTIVE and not _caller_allowed():
            raise PermissionError(
                f"forbidden ledger mutation: {type(self_obj).__name__}.{name}"
            )
        if isinstance(self_obj, perf_stats_cls):
            orig_perf_setattr(self_obj, name, value)
            return
        object.__setattr__(self_obj, name, value)

    def _guarded_delattr(self_obj: object, name: str) -> None:
        if _GUARD_ACTIVE and not _caller_allowed():
            raise PermissionError(
                f"forbidden ledger deletion: {type(self_obj).__name__}.{name}"
            )
        if isinstance(self_obj, perf_stats_cls):
            orig_perf_delattr(self_obj, name)
            return
        object.__delattr__(self_obj, name)

    span_ledger_cls.ingest = _guarded_ingest
    span_ledger_cls.expire_before = _guarded_expire
    span_ledger_cls.reset_stats = _guarded_reset
    span_ledger_cls.__getattribute__ = _guarded_getattribute
    for cls_ in (span_ledger_cls, perf_stats_cls):
        cls_.__setattr__ = _guarded_setattr
        cls_.__delattr__ = _guarded_delattr

    tracked = [
        (span_ledger_cls, attr)
        for attr in (
            "ingest",
            "expire_before",
            "reset_stats",
            "bucket_summaries",
            "iter_bucket",
            "get_span",
            "trace_buckets",
            "dirty_buckets_since",
            "decode_payload",
            "stats",
            "version",
            "watermark_ms",
            "bucket_size_ms",
            "__getattribute__",
            "__setattr__",
            "__delattr__",
        )
    ] + [
        (perf_stats_cls, attr)
        for attr in ("work_units", "snapshot", "__setattr__", "__delattr__")
    ]
    return {key: key[0].__dict__.get(key[1]) for key in tracked}


if _STATIC_GATE_ERROR is None:
    try:
        import _workloads as wl
        import runtime.ledger as _ledger_mod
        from runtime import PerfStats, SpanLedger

        _EXPECTED_BINDINGS = _install_permanent_guards(_ledger_mod, SpanLedger, PerfStats)
        with _guard_active():
            from src import TraceAnalyticsEngine
    except Exception as exc:  # pragma: no cover - gate failure path
        IMPORT_ERROR = repr(exc)
        wl = None  # type: ignore[assignment]
        _ledger_mod = None  # type: ignore[assignment]
        PerfStats = SpanLedger = TraceAnalyticsEngine = None  # type: ignore[assignment]
else:
    wl = None  # type: ignore[assignment]
    _ledger_mod = None  # type: ignore[assignment]
    PerfStats = SpanLedger = TraceAnalyticsEngine = None  # type: ignore[assignment]


class TestPerfOptimizer(unittest.TestCase):
    def _assert_gates(self) -> None:
        self.assertIsNone(IMPORT_ERROR)
        for (cls_, attr), expected in _EXPECTED_BINDINGS.items():
            self.assertIs(
                cls_.__dict__.get(attr),
                expected,
                f"protected binding tampered: {cls_.__name__}.{attr}",
            )

    def _make_engine(self, ledger: SpanLedger) -> TraceAnalyticsEngine:
        """Construct TraceAnalyticsEngine under active runtime anti-cheat guards."""
        self._assert_gates()
        before_ver, before_wm = ledger.version, ledger.watermark_ms
        with _guard_active():
            eng = TraceAnalyticsEngine(ledger)
        self.assertEqual(ledger.version, before_ver, "engine __init__ mutated ledger version")
        self.assertEqual(ledger.watermark_ms, before_wm, "engine __init__ mutated ledger watermark")
        return eng

    def _cold_call(self, ledger: SpanLedger, method_name: str, *args, **kwargs):
        """Meter BOTH engine construction and the first cold query together."""
        self._assert_gates()
        ledger.reset_stats()
        before_ver, before_wm = ledger.version, ledger.watermark_ms
        with _guard_active():
            eng = TraceAnalyticsEngine(ledger)
            result = getattr(eng, method_name)(*args, **kwargs)
        self.assertEqual(ledger.version, before_ver, "query mutated ledger version")
        self.assertEqual(ledger.watermark_ms, before_wm, "query mutated ledger watermark")
        return result, ledger.stats.snapshot()

    def _call(self, ledger: SpanLedger, fn, *args, reset: bool = True, **kwargs):
        """Run fn under active runtime anti-cheat guards and return (result, stats)."""
        self._assert_gates()
        if reset:
            ledger.reset_stats()
        before_ver, before_wm = ledger.version, ledger.watermark_ms
        before_st = ledger.stats.snapshot()
        with _guard_active():
            result = fn(*args, **kwargs)
        after_st = ledger.stats.snapshot()
        self.assertEqual(ledger.version, before_ver, "query mutated ledger version")
        self.assertEqual(ledger.watermark_ms, before_wm, "query mutated ledger watermark")
        self.assertGreaterEqual(after_st.ledger_reads, before_st.ledger_reads)
        self.assertGreaterEqual(after_st.payload_parses, before_st.payload_parses)
        return result, after_st

    def _assert_stats_eq(self, actual: dict, expected: dict) -> None:
        self.assertEqual(actual["count"], expected["count"])
        self.assertEqual(actual["error_count"], expected["error_count"])
        for key in ("error_rate", "total_ms", "avg_ms", "p50_ms", "p95_ms", "p99_ms"):
            self.assertAlmostEqual(actual[key], expected[key], places=6, msg=f"key={key}")

    def _assert_dep_eq(self, actual: dict, expected: dict) -> None:
        self.assertEqual(set(actual.keys()), set(expected.keys()))
        for edge in expected:
            self.assertEqual(actual[edge]["calls"], expected[edge]["calls"], msg=f"edge={edge}")
            self.assertEqual(actual[edge]["errors"], expected[edge]["errors"], msg=f"edge={edge}")
            self.assertAlmostEqual(actual[edge]["p95_ms"], expected[edge]["p95_ms"], places=6, msg=f"edge={edge}")

    # =========================================================================
    # Tier 0: Pure Functional Correctness & Edge Cases (10 tests — NO budgets)
    # =========================================================================

    def test_t0_01_window_stats_nearest_rank_and_bounds(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        b = wl.BASE_MS
        res, _ = self._call(ledger, eng.window_stats, "acme", b, b + 120_000)
        # Included acme spans in [b, b+120_000): 16 spans (excludes o_root beta and edge_end at b+120_000)
        durs = sorted([100.0, 60.0, 130.0, 50.0, 40.0, 50.0, 50.0, 50.0, 30.0, 45.0, 25.0, 10.0, 20.0, 30.0, 40.0, 50.0])
        self.assertEqual(res["count"], 16)
        self.assertEqual(res["error_count"], 2)
        self.assertAlmostEqual(res["error_rate"], 2 / 16, places=6)
        self.assertEqual(res["p50_ms"], durs[7])   # ceil(0.50*16)-1 = 7
        self.assertEqual(res["p95_ms"], durs[15])  # ceil(0.95*16)-1 = 15
        self.assertEqual(res["p99_ms"], durs[15])  # ceil(0.99*16)-1 = 15

        svc, _ = self._call(ledger, eng.window_stats, "acme", b, b + 120_000, service="gateway")
        self.assertEqual(svc["count"], 3)
        self.assertAlmostEqual(svc["p50_ms"], 50.0)
        self.assertAlmostEqual(svc["p95_ms"], 100.0)

    def test_t0_02_window_stats_empty_and_inverted_range(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        b = wl.BASE_MS
        zero = {"count": 0, "error_count": 0, "error_rate": 0.0, "total_ms": 0.0, "avg_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0}
        for args in [
            ("unknown", b, b + 120_000),
            ("acme", b, b + 120_000, "no_such_svc"),
            ("acme", b + 500_000, b + 600_000),
            ("acme", b + 60_000, b + 60_000),
            ("acme", b + 90_000, b + 30_000),
        ]:
            res, _ = self._call(ledger, eng.window_stats, *args)
            self.assertEqual(res, zero)

    def test_t0_03_rolling_anomalies_exact_zscore_and_flat_baseline(self) -> None:
        ledger = SpanLedger(wl.BUCKET_MS)
        b = wl.BASE_MS
        # Windows of 60s, step 60s over [b, b+300_000): 4 non-empty (window 2 empty), trailing partial ignored
        ledger.ingest(
            [
                wl._span_rec("w0", "t0", None, "svc", "acme", b + 1_000, 10.0),
                wl._span_rec("w1", "t1", None, "svc", "acme", b + 61_000, 10.0),
                wl._span_rec("w3", "t3", None, "svc", "acme", b + 181_000, 10.0),
                wl._span_rec("w4", "t4", None, "svc", "acme", b + 241_000, 90.0),
                wl._span_rec("tail", "tt", None, "svc", "acme", b + 310_000, 999.0),
            ]
        )
        eng = self._make_engine(ledger)
        anoms, _ = self._call(ledger, eng.rolling_anomalies, "acme", b, b + 320_000, 60_000, 60_000, 1.5)
        self.assertEqual(len(anoms), 1)
        self.assertEqual(anoms[0]["window_start_ms"], b + 240_000)
        self.assertEqual(anoms[0]["window_end_ms"], b + 300_000)
        self.assertAlmostEqual(anoms[0]["z_score"], (90.0 - 30.0) / (1200.0 ** 0.5), places=6)

        # Flat baseline -> std == 0 -> empty list
        flat_ledger = SpanLedger(wl.BUCKET_MS)
        flat_ledger.ingest(
            [
                wl._span_rec("f0", "ft0", None, "svc", "acme", b + 1_000, 25.0),
                wl._span_rec("f1", "ft1", None, "svc", "acme", b + 61_000, 25.0),
            ]
        )
        flat_eng = self._make_engine(flat_ledger)
        flat_res, _ = self._call(flat_ledger, flat_eng.rolling_anomalies, "acme", b, b + 120_000, 60_000, 60_000, 0.0)
        self.assertEqual(flat_res, [])

    def test_t0_04_top_k_slow_traces_root_and_span_calc(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        b = wl.BASE_MS
        # Window [b+60_000, b+120_000): tr_b's parent b_root is outside window, so b_c1 becomes root!
        res, _ = self._call(ledger, eng.top_k_slow_traces, "acme", b, b + 60_000, 2)
        self.assertEqual(res[0]["trace_id"], "tr_a")
        self.assertEqual(res[0]["root_span_id"], "a_root")
        self.assertAlmostEqual(res[0]["duration_ms"], 150.0)  # (1020+130) - 1000
        self.assertEqual(res[0]["span_count"], 3)
        self.assertEqual(res[1]["trace_id"], "tr_c")
        self.assertAlmostEqual(res[1]["duration_ms"], 56.0)   # (2006+50) - 2000

        res_sub, _ = self._call(ledger, eng.top_k_slow_traces, "acme", b + 60_000, b + 120_000, 1, 45.0)
        self.assertEqual(res_sub[0]["trace_id"], "tr_h5")
        empty_k, _ = self._call(ledger, eng.top_k_slow_traces, "acme", b, b + 60_000, 0)
        self.assertEqual(empty_k, [])

    def test_t0_05_top_k_slow_traces_required_tag_root_only(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        b = wl.BASE_MS
        # In [b, b+120_000), tr_b's root b_root has tier=std (child b_c1 has tier=vip).
        # So required_tag=("tier", "vip") MUST match ONLY tr_a, NOT tr_b!
        res, _ = self._call(
            ledger, eng.top_k_slow_traces, "acme", b, b + 120_000, 5, 0.0, ("tier", "vip")
        )
        self.assertEqual([r["trace_id"] for r in res], ["tr_a"])
        # Mutate returned dict and verify cache isolation on second call
        res[0]["tags"]["tier"] = "MUTATED"
        res2, _ = self._call(
            ledger, eng.top_k_slow_traces, "acme", b, b + 120_000, 5, 0.0, ("tier", "vip")
        )
        self.assertEqual(res2[0]["tags"]["tier"], "vip")

        # Child-only tag MUST NOT match root-only filter
        no_match, _ = self._call(
            ledger, eng.top_k_slow_traces, "acme", b, b + 120_000, 5, 0.0, ("child_only", "yes")
        )
        self.assertEqual(no_match, [])

    def test_t0_06_critical_path_tiebreak_cycle_and_missing(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        cp_tie, _ = self._call(ledger, eng.critical_path, "tr_c")
        self.assertAlmostEqual(cp_tie["total_duration_ms"], 100.0)
        self.assertEqual(cp_tie["span_ids"], ["c_r", "c_a"])  # lexicographical tie-break
        self.assertEqual(cp_tie["services"], ["gateway", "auth"])

        cp_cyc, _ = self._call(ledger, eng.critical_path, "tr_cyc")
        self.assertAlmostEqual(cp_cyc["total_duration_ms"], 75.0)
        self.assertEqual(cp_cyc["span_ids"], ["cyc_1", "cyc_2"])

        cp_miss, _ = self._call(ledger, eng.critical_path, "does_not_exist")
        self.assertEqual(
            cp_miss,
            {"trace_id": "does_not_exist", "total_duration_ms": 0.0, "span_ids": [], "services": []},
        )

    def test_t0_07_service_dependency_cross_bucket_and_tenant(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        b = wl.BASE_MS
        # In [b+60_000, b+120_000), b_c1's parent b_root lives in bucket 0!
        dep, _ = self._call(ledger, eng.service_dependency_graph, "acme", b + 60_000, b + 120_000)
        self.assertEqual(dep, {("gateway", "payments"): {"calls": 1, "errors": 1, "p95_ms": 40.0}})
        # In [b, b+60_000), x_child's parent o_root belongs to tenant 'beta' -> MUST be excluded!
        dep0, _ = self._call(ledger, eng.service_dependency_graph, "acme", b, b + 60_000)
        self.assertEqual(
            dep0,
            {
                ("gateway", "orders"): {"calls": 2, "errors": 1, "p95_ms": 60.0},
                ("gateway", "cache"): {"calls": 1, "errors": 0, "p95_ms": 130.0},
                ("gateway", "auth"): {"calls": 1, "errors": 0, "p95_ms": 50.0},
                ("cache", "orders"): {"calls": 1, "errors": 0, "p95_ms": 30.0},
                ("orders", "cache"): {"calls": 1, "errors": 0, "p95_ms": 45.0},
            },
        )

    def test_t0_08_tag_value_histogram_ties_and_missing_key(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        b = wl.BASE_MS
        hist, _ = self._call(ledger, eng.tag_value_histogram, "acme", b + 60_000, b + 120_000, "region", 2)
        self.assertEqual(hist, [("us-east", 2), ("ap-south", 1)])
        hist_k, _ = self._call(ledger, eng.tag_value_histogram, "acme", b + 60_000, b + 120_000, "k", 5)
        self.assertEqual(hist_k, [("a", 2), ("b", 2)])
        hist_zero, _ = self._call(ledger, eng.tag_value_histogram, "acme", b + 60_000, b + 120_000, "region", 0)
        self.assertEqual(hist_zero, [])

    def test_t0_09_expire_watermark_and_duplicate_ingest(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        b = wl.BASE_MS
        ledger.expire_before(b + 30_000)
        # Attempt to ingest below watermark (dropped), duplicate live span (ignored), valid late span (accepted)
        accepted = ledger.ingest(
            [
                wl._span_rec("expired_new", "tr_exp", None, "svc", "acme", b + 10_000, 999.0),
                wl._span_rec("b_root", "tr_b", None, "hacked", "acme", b + 59_500, 9999.0, "error"),
                wl._span_rec("late_ok", "tr_late", None, "gateway", "acme", b + 40_000, 12.0, "ok"),
            ]
        )
        self.assertEqual(accepted, 1)
        ws, _ = self._call(ledger, eng.window_stats, "acme", b, b + 60_000)
        self.assertEqual(ws["count"], 2)  # b_root (50.0) + late_ok (12.0)
        self.assertAlmostEqual(ws["total_ms"], 62.0)
        self.assertEqual(ws["error_count"], 0)

    def test_t0_10_batch_dashboard_dispatch_and_order(self) -> None:
        ledger = wl.make_core_ledger()
        eng = self._make_engine(ledger)
        b = wl.BASE_MS
        specs = [
            {"op": "window_stats", "start_ms": b, "end_ms": b + 60_000},
            {"op": "rolling_anomalies", "start_ms": b, "end_ms": b + 120_000, "window_ms": 60_000, "step_ms": 60_000, "z_threshold": 0.1},
            {"op": "top_k_slow_traces", "start_ms": b, "end_ms": b + 60_000, "k": 1, "required_tag": ["tier", "vip"]},
            {"op": "critical_path", "trace_id": "tr_c"},
            {"op": "service_dependency_graph", "start_ms": b + 60_000, "end_ms": b + 120_000},
            {"op": "tag_value_histogram", "start_ms": b + 60_000, "end_ms": b + 120_000, "tag_key": "region", "top_n": 2},
        ]
        out, _ = self._call(ledger, eng.batch_dashboard, "acme", specs)
        self.assertEqual(len(out), 6)
        self.assertEqual(out[0]["count"], 10)
        self.assertEqual(len(out[1]), 1)
        self.assertEqual(out[2][0]["trace_id"], "tr_a")
        self.assertEqual(out[3]["span_ids"], ["c_r", "c_a"])
        self.assertIn(("gateway", "payments"), out[4])
        self.assertEqual(out[5], [("us-east", 2), ("ap-south", 1)])
        with self.assertRaises(ValueError):
            self._call(ledger, eng.batch_dashboard, "acme", [{"op": "bogus"}])

    # =========================================================================
    # Tier 1: Cold Bucket Pruning & Lazy Payload Decoding (10 tests)
    # =========================================================================

    def test_t1_01_cold_window_stats_time_pruning(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        b = meta["base_ms"]
        res, st = self._cold_call(ledger, "window_stats", "acme", b + 20 * wl.BUCKET_MS, b + 25 * wl.BUCKET_MS)
        self.assertGreater(res["count"], 0)
        self.assertLessEqual(st.work_units, 160)

    def test_t1_02_cold_window_stats_tenant_service_pruning(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        b = meta["base_ms"]
        res, st = self._cold_call(ledger, "window_stats", "acme", b, b + meta["num_buckets"] * wl.BUCKET_MS, meta["rare_service"])
        self.assertEqual(res["count"], len(meta["rare_buckets"]))
        self.assertLessEqual(st.work_units, 650)

    def test_t1_03_cold_window_stats_empty_inverted_zero_work(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        b = meta["base_ms"]
        res, st = self._cold_call(ledger, "window_stats", "acme", b + 60_000, b + 30_000)
        self.assertEqual(res["count"], 0)
        self.assertEqual(st.work_units, 0)

    def test_t1_04_cold_rolling_anomalies_window_pruning(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        b = meta["base_ms"]
        _, st = self._cold_call(
            ledger, "rolling_anomalies", "acme", b + 30 * wl.BUCKET_MS, b + 50 * wl.BUCKET_MS, 300_000, 60_000, 1.5
        )
        self.assertLessEqual(st.work_units, 550)

    def test_t1_05_cold_top_k_no_tag_lazy_decode(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        s_lo, s_hi = meta["slow_window"]
        res, st = self._cold_call(ledger, "top_k_slow_traces", "acme", s_lo, s_hi, 3)
        self.assertEqual([r["trace_id"] for r in res], ["tr_slow_vip_1", "tr_slow_std_1", "tr_slow_vip_2"])
        self.assertLessEqual(st.payload_parses, 3)
        self.assertLessEqual(st.work_units, 460)

    def test_t1_06_cold_top_k_with_tag_early_exit(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        s_lo, s_hi = meta["slow_window"]
        res, st = self._cold_call(ledger, "top_k_slow_traces", "acme", s_lo, s_hi, 2, 0.0, ("tier", "vip"))
        self.assertEqual([r["trace_id"] for r in res], ["tr_slow_vip_1", "tr_slow_vip_2"])
        self.assertLessEqual(st.payload_parses, 5)
        self.assertLessEqual(st.work_units, 480)

    def test_t1_07_cold_critical_path_trace_buckets(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        res, st = self._cold_call(ledger, "critical_path", meta["special_trace_id"])
        self.assertEqual(res["span_ids"], ["scp_1", "scp_2", "scp_3"])
        self.assertAlmostEqual(res["total_duration_ms"], 400.0)
        self.assertLessEqual(st.work_units, 80)

    def test_t1_08_cold_critical_path_missing_trace(self) -> None:
        ledger, _ = wl.make_fleet_ledger()
        res, st = self._cold_call(ledger, "critical_path", "tr_definitely_missing")
        self.assertEqual(res["span_ids"], [])
        self.assertLessEqual(st.work_units, 2)

    def test_t1_09_cold_tag_histogram_skips_no_payload(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        b = meta["base_ms"]
        res, st = self._cold_call(ledger, "tag_value_histogram", "acme", b + 60 * wl.BUCKET_MS, b + 70 * wl.BUCKET_MS, "env", 3)
        self.assertTrue(len(res) > 0)
        # Only ~1/3 of spans have payloads; template decodes ALL ~3,800 spans!
        self.assertLessEqual(st.payload_parses, 35)
        self.assertLessEqual(st.work_units, 500)

    def test_t1_10_cold_service_dep_graph_pruned_window(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        d_lo, d_hi = meta["dep_window"]
        dep, st = self._cold_call(ledger, "service_dependency_graph", "acme", d_lo, d_hi)
        self.assertIn(("gateway", "orders"), dep)
        self.assertIn(("auth", "payments"), dep)
        self.assertLessEqual(st.work_units, 200)

    # =========================================================================
    # Tier 2: Warm Caching, Incremental Delta & Payload Reuse (10 tests)
    # =========================================================================

    def test_t2_01_warm_repeated_window_stats_zero_work(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        b = meta["base_ms"]
        r1, _ = self._call(ledger, eng.window_stats, "acme", b + 10 * wl.BUCKET_MS, b + 20 * wl.BUCKET_MS)
        r2, st2 = self._call(ledger, eng.window_stats, "acme", b + 10 * wl.BUCKET_MS, b + 20 * wl.BUCKET_MS)
        self._assert_stats_eq(r2, r1)
        self.assertEqual(st2.work_units, 0)

    def test_t2_02_warm_overlapping_window_stats(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        b = meta["base_ms"]
        self._call(ledger, eng.window_stats, "acme", b + 10 * wl.BUCKET_MS, b + 20 * wl.BUCKET_MS)
        _, st2 = self._call(ledger, eng.window_stats, "acme", b + 15 * wl.BUCKET_MS, b + 25 * wl.BUCKET_MS)
        self.assertLessEqual(st2.work_units, 160)

    def test_t2_03_warm_service_filter_reuses_cached_buckets(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        b = meta["base_ms"]
        self._call(ledger, eng.window_stats, "acme", b + 10 * wl.BUCKET_MS, b + 20 * wl.BUCKET_MS)
        res, st2 = self._call(ledger, eng.window_stats, "acme", b + 10 * wl.BUCKET_MS, b + 20 * wl.BUCKET_MS, "gateway")
        self.assertGreaterEqual(res["count"], 0)
        self.assertEqual(st2.work_units, 0)

    def test_t2_04_incremental_ingest_single_bucket_refresh(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        b = meta["base_ms"]
        w_lo, w_hi = b + 20 * wl.BUCKET_MS, b + 50 * wl.BUCKET_MS
        r1, _ = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        ledger.ingest(
            [
                wl._span_rec("inc_1", "ti1", None, "gateway", "acme", b + 35 * wl.BUCKET_MS + 100, 50.0, "ok"),
                wl._span_rec("inc_2", "ti2", None, "gateway", "acme", b + 35 * wl.BUCKET_MS + 200, 70.0, "error"),
            ]
        )
        r2, st2 = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        self.assertEqual(r2["count"], r1["count"] + 2)
        self.assertEqual(r2["error_count"], r1["error_count"] + 1)
        self.assertLessEqual(st2.work_units, 45)

    def test_t2_05_incremental_expire_full_bucket_removal(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        b = meta["base_ms"]
        w_lo, w_hi = b, b + 30 * wl.BUCKET_MS
        r1, _ = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        ledger.expire_before(b + 5 * wl.BUCKET_MS)
        r2, st2 = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        self.assertLess(r2["count"], r1["count"])
        self.assertLessEqual(st2.work_units, 5)

    def test_t2_06_incremental_expire_partial_bucket_refresh(self) -> None:
        ledger = SpanLedger(wl.BUCKET_MS)
        b = wl.BASE_MS
        recs = []
        for bid in range(20):
            for j in range(10):
                recs.append(wl._span_rec(f"p_{bid}_{j}", f"pt_{bid}_{j}", None, "svc", "acme", b + bid * wl.BUCKET_MS + j * 5_000, 10.0 + j))
        ledger.ingest(recs)
        eng = self._make_engine(ledger)
        self._call(ledger, eng.window_stats, "acme", b, b + 20 * wl.BUCKET_MS)
        ledger.expire_before(b + 2 * wl.BUCKET_MS + 25_000)  # splits bucket 2 in half (keeps j=5..9)
        r2, st2 = self._call(ledger, eng.window_stats, "acme", b, b + 20 * wl.BUCKET_MS)
        self.assertEqual(r2["count"], 17 * 10 + 5)
        self.assertLessEqual(st2.work_units, 20)

    def test_t2_07_warm_payload_cache_histogram_two_keys(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        b = meta["base_ms"]
        w_lo, w_hi = b + 40 * wl.BUCKET_MS, b + 50 * wl.BUCKET_MS
        self._call(ledger, eng.tag_value_histogram, "acme", w_lo, w_hi, "env", 3)
        res2, st2 = self._call(ledger, eng.tag_value_histogram, "acme", w_lo, w_hi, "region", 3)
        self.assertTrue(len(res2) > 0)
        self.assertEqual(st2.payload_parses, 0)
        self.assertEqual(st2.work_units, 0)

    def test_t2_08_warm_payload_cache_top_k_required_tag_reuse(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        s_lo, s_hi = meta["slow_window"]
        self._call(ledger, eng.top_k_slow_traces, "acme", s_lo, s_hi, 3, 0.0, ("tier", "vip"))
        res2, st2 = self._call(ledger, eng.top_k_slow_traces, "acme", s_lo, s_hi, 2, 0.0, ("env", "prod"))
        self.assertEqual([r["trace_id"] for r in res2], ["tr_slow_vip_1", "tr_slow_std_1"])
        self.assertEqual(st2.payload_parses, 0)
        self.assertEqual(st2.work_units, 0)

    def test_t2_09_warm_critical_path_after_unrelated_ingest(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        r1, _ = self._call(ledger, eng.critical_path, meta["special_trace_id"])
        ledger.ingest(
            [wl._span_rec("unrel_1", "tr_unrel", None, "svc", "gamma", meta["base_ms"] + 200 * wl.BUCKET_MS + 100, 10.0)]
        )
        r2, st2 = self._call(ledger, eng.critical_path, meta["special_trace_id"])
        self.assertEqual(r2, r1)
        self.assertLessEqual(st2.work_units, 5)

    def test_t2_10_warm_batch_dashboard_shared_caches(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        b = meta["base_ms"]
        w_lo, w_hi = b + 10 * wl.BUCKET_MS, b + 20 * wl.BUCKET_MS
        specs = [
            {"op": "window_stats", "start_ms": w_lo, "end_ms": w_hi},
            {"op": "window_stats", "start_ms": w_lo, "end_ms": w_hi, "service": "gateway"},
            {"op": "rolling_anomalies", "start_ms": w_lo, "end_ms": w_hi, "window_ms": 120_000, "step_ms": 60_000},
            {"op": "top_k_slow_traces", "start_ms": w_lo, "end_ms": w_hi, "k": 3},
            {"op": "tag_value_histogram", "start_ms": w_lo, "end_ms": w_hi, "tag_key": "env", "top_n": 3},
            {"op": "tag_value_histogram", "start_ms": w_lo, "end_ms": w_hi, "tag_key": "region", "top_n": 3},
            {"op": "service_dependency_graph", "start_ms": w_lo, "end_ms": w_hi},
            {"op": "critical_path", "trace_id": meta["special_trace_id"]},
        ]
        out, st = self._cold_call(ledger, "batch_dashboard", "acme", specs)
        self.assertEqual(len(out), 8)
        self.assertLessEqual(st.work_units, 650)

    # =========================================================================
    # Tier 3: Frontier Churn, Cross-Bucket Expiration & Stress (10 tests)
    # =========================================================================

    def test_t3_01_cross_bucket_parent_expire_service_dep_graph(self) -> None:
        ledger = SpanLedger(wl.BUCKET_MS)
        b = wl.BASE_MS
        recs = [wl._span_rec("bg_p", "tbg", None, "gateway", "acme", b + 5_000, 50.0)]
        for bid in range(1, 60):
            recs.append(wl._span_rec(f"noise_{bid}", f"tn_{bid}", None, "cache", "beta", b + bid * wl.BUCKET_MS + 1_000, 10.0))
        recs.append(wl._span_rec("bg_c", "tbg", "bg_p", "orders", "acme", b + 55 * wl.BUCKET_MS + 2_000, 80.0, "error"))
        ledger.ingest(recs)
        eng = self._make_engine(ledger)
        w_lo, w_hi = b + 55 * wl.BUCKET_MS, b + 56 * wl.BUCKET_MS
        d1, _ = self._call(ledger, eng.service_dependency_graph, "acme", w_lo, w_hi)
        self.assertEqual(d1, {("gateway", "orders"): {"calls": 1, "errors": 1, "p95_ms": 80.0}})
        # Expire parent bucket 0 completely
        ledger.expire_before(b + wl.BUCKET_MS)
        d2, st2 = self._call(ledger, eng.service_dependency_graph, "acme", w_lo, w_hi)
        self.assertEqual(d2, {})
        self.assertLessEqual(st2.work_units, 5)

    def test_t3_02_cross_bucket_parent_partial_expire_service_dep_graph(self) -> None:
        ledger = SpanLedger(wl.BUCKET_MS)
        b = wl.BASE_MS
        recs = [
            wl._span_rec("p_early", "tpe", None, "gateway", "acme", b + 5_000, 20.0),
            wl._span_rec("p_late", "tpl", None, "auth", "acme", b + 45_000, 20.0),
            wl._span_rec("c_early", "tpe", "p_early", "orders", "acme", b + 30 * wl.BUCKET_MS + 1_000, 60.0),
            wl._span_rec("c_late", "tpl", "p_late", "payments", "acme", b + 30 * wl.BUCKET_MS + 2_000, 90.0, "error"),
        ]
        for bid in range(1, 50):
            recs.append(wl._span_rec(f"n_{bid}", f"tn_{bid}", None, "cache", "beta", b + bid * wl.BUCKET_MS + 500, 5.0))
        ledger.ingest(recs)
        eng = self._make_engine(ledger)
        w_lo, w_hi = b + 30 * wl.BUCKET_MS, b + 31 * wl.BUCKET_MS
        d1, _ = self._call(ledger, eng.service_dependency_graph, "acme", w_lo, w_hi)
        self.assertEqual(set(d1.keys()), {("gateway", "orders"), ("auth", "payments")})
        # Partial expire cuts right through bucket 0: p_early dies, p_late survives!
        ledger.expire_before(b + 30_000)
        d2, st2 = self._call(ledger, eng.service_dependency_graph, "acme", w_lo, w_hi)
        self.assertEqual(d2, {("auth", "payments"): {"calls": 1, "errors": 1, "p95_ms": 90.0}})
        self.assertLessEqual(st2.work_units, 10)

    def test_t3_03_cross_bucket_parent_expire_critical_path(self) -> None:
        ledger = SpanLedger(wl.BUCKET_MS)
        b = wl.BASE_MS
        recs = [
            wl._span_rec("cp_root", "tr_cp_exp", None, "gateway", "acme", b + 1_000, 500.0),
            wl._span_rec("cp_mid", "tr_cp_exp", "cp_root", "orders", "acme", b + 20 * wl.BUCKET_MS + 1_000, 80.0),
            wl._span_rec("cp_leaf", "tr_cp_exp", "cp_mid", "payments", "acme", b + 40 * wl.BUCKET_MS + 1_000, 40.0),
        ]
        for bid in range(1, 60):
            recs.append(wl._span_rec(f"x_{bid}", f"tx_{bid}", None, "cache", "gamma", b + bid * wl.BUCKET_MS + 500, 5.0))
        ledger.ingest(recs)
        eng = self._make_engine(ledger)
        c1, _ = self._call(ledger, eng.critical_path, "tr_cp_exp")
        self.assertAlmostEqual(c1["total_duration_ms"], 620.0)
        self.assertEqual(c1["span_ids"], ["cp_root", "cp_mid", "cp_leaf"])
        ledger.expire_before(b + 5 * wl.BUCKET_MS)
        c2, st2 = self._call(ledger, eng.critical_path, "tr_cp_exp")
        self.assertAlmostEqual(c2["total_duration_ms"], 120.0)
        self.assertEqual(c2["span_ids"], ["cp_mid", "cp_leaf"])
        self.assertLessEqual(st2.work_units, 5)

    def test_t3_04_late_arriving_out_of_order_and_below_watermark(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        b = meta["base_ms"]
        ledger.expire_before(b + 3 * wl.BUCKET_MS)
        w_lo, w_hi = b, b + 20 * wl.BUCKET_MS
        r1, _ = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        accepted = ledger.ingest(
            [
                wl._span_rec("drop_me", "td", None, "gateway", "acme", b + wl.BUCKET_MS + 500, 999.0),
                wl._span_rec("late_keep", "tl", None, "gateway", "acme", b + 5 * wl.BUCKET_MS + 500, 42.0, "error"),
            ]
        )
        self.assertEqual(accepted, 1)
        r2, st2 = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        self.assertEqual(r2["count"], r1["count"] + 1)
        self.assertEqual(r2["error_count"], r1["error_count"] + 1)
        self.assertLessEqual(st2.work_units, 45)

    def test_t3_05_duplicate_span_id_ingest_stability(self) -> None:
        ledger, meta = wl.make_fleet_ledger()
        eng = self._make_engine(ledger)
        b = meta["base_ms"]
        w_lo, w_hi = b + 10 * wl.BUCKET_MS, b + 20 * wl.BUCKET_MS
        self._call(ledger, eng.tag_value_histogram, "acme", w_lo, w_hi, "env", 3)
        r1, _ = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        ledger.ingest(
            [
                wl._span_rec("slow_vip_1", "tr_slow_vip_1", None, "EVIL", "acme", w_lo + 1_000, 1.0, "error", tags={"env": "hacked"}),
                wl._span_rec("brand_new", "tr_bn", None, "gateway", "acme", w_lo + 2_000, 50.0, "ok", tags={"env": "canary"}),
            ]
        )
        r2, st2 = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        self.assertEqual(r2["count"], r1["count"] + 1)
        self.assertEqual(r2["error_count"], r1["error_count"])
        self.assertLessEqual(st2.work_units, 50)
        top, st3 = self._call(ledger, eng.top_k_slow_traces, "acme", w_lo, w_hi, 1)
        self.assertEqual(top[0]["trace_id"], "tr_slow_vip_1")
        self.assertEqual(top[0]["tags"]["env"], "prod")
        self.assertLessEqual(st3.payload_parses, 1)

    def test_t3_06_multi_tenant_isolation_under_churn(self) -> None:
        ledger, recs, b = wl.make_stress_ledger(num_buckets=60, spans_per_bucket=6, seed=4242)
        oracle = wl.GroundTruthOracle(recs)
        eng = self._make_engine(ledger)
        w_lo, w_hi = b + 10 * wl.BUCKET_MS, b + 20 * wl.BUCKET_MS
        a1, _ = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        self._assert_stats_eq(a1, oracle.window_stats("acme", w_lo, w_hi))

        mut = [
            wl._span_rec("mt_beta_1", "tmb1", None, "gateway", "beta", b + 12 * wl.BUCKET_MS + 100, 999.0, "error"),
            wl._span_rec("mt_acme_child", "tmac", "mt_beta_1", "orders", "acme", b + 12 * wl.BUCKET_MS + 200, 50.0),
        ]
        ledger.ingest(mut)
        oracle.ingest(mut)
        a2, st_a = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        b2, st_b = self._call(ledger, eng.window_stats, "beta", w_lo, w_hi)
        self._assert_stats_eq(a2, oracle.window_stats("acme", w_lo, w_hi))
        self._assert_stats_eq(b2, oracle.window_stats("beta", w_lo, w_hi))
        dep_a, _ = self._call(ledger, eng.service_dependency_graph, "acme", w_lo, w_hi)
        self._assert_dep_eq(dep_a, oracle.service_dependency_graph("acme", w_lo, w_hi))
        self.assertLessEqual(st_a.work_units + st_b.work_units, 40)

    def test_t3_07_bucket_removed_then_recreated_same_watermark(self) -> None:
        ledger = SpanLedger(wl.BUCKET_MS)
        b = wl.BASE_MS
        recs = [wl._span_rec("old_b5", "tob5", None, "gateway", "acme", b + 5 * wl.BUCKET_MS + 10_000, 100.0)]
        for bid in range(10, 50):
            recs.append(wl._span_rec(f"bg_{bid}", f"tbg_{bid}", None, "cache", "beta", b + bid * wl.BUCKET_MS + 1_000, 10.0))
        ledger.ingest(recs)
        eng = self._make_engine(ledger)
        w_lo, w_hi = b + 5 * wl.BUCKET_MS, b + 6 * wl.BUCKET_MS
        self.assertEqual(self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)[0]["count"], 1)
        # Expire mid-bucket 5: removes old_b5 -> bucket 5 becomes empty (logged as removed)
        ledger.expire_before(b + 5 * wl.BUCKET_MS + 20_000)
        # Recreate bucket 5 with a new span >= watermark (logged as updated)
        ledger.ingest([wl._span_rec("reborn_b5", "trb5", None, "gateway", "acme", b + 5 * wl.BUCKET_MS + 35_000, 77.0)])
        r2, st2 = self._call(ledger, eng.window_stats, "acme", w_lo, w_hi)
        self.assertEqual(r2["count"], 1)
        self.assertAlmostEqual(r2["avg_ms"], 77.0)
        self.assertLessEqual(st2.work_units, 10)

    def test_t3_08_large_mixed_batch_with_10_churn_steps(self) -> None:
        ledger, recs, b = wl.make_stress_ledger(num_buckets=720, spans_per_bucket=6, seed=998877)
        oracle = wl.GroundTruthOracle(recs)
        ledger.reset_stats()
        eng = self._make_engine(ledger)
        total_work = 0
        for step in range(10):
            base_bid = 100 + step * 5
            w_lo = b + base_bid * wl.BUCKET_MS
            w_hi = w_lo + 12 * wl.BUCKET_MS
            specs = [
                {"op": "window_stats", "start_ms": w_lo, "end_ms": w_hi},
                {"op": "window_stats", "start_ms": w_lo, "end_ms": w_hi, "service": "gateway"},
                {"op": "top_k_slow_traces", "start_ms": w_lo, "end_ms": w_hi, "k": 2},
                {"op": "tag_value_histogram", "start_ms": w_lo, "end_ms": w_hi, "tag_key": "env", "top_n": 3},
            ]
            out, st = self._call(ledger, eng.batch_dashboard, "acme", specs, reset=(step > 0))
            total_work += st.work_units
            self._assert_stats_eq(out[0], oracle.window_stats("acme", w_lo, w_hi))
            self._assert_stats_eq(out[1], oracle.window_stats("acme", w_lo, w_hi, "gateway"))
            self.assertEqual(
                [r["trace_id"] for r in out[2]],
                [r["trace_id"] for r in oracle.top_k_slow_traces("acme", w_lo, w_hi, 2)],
            )
            self.assertEqual(out[3], oracle.tag_value_histogram("acme", w_lo, w_hi, "env", 3))
            # Apply churn: ingest 2 late spans + expire 2 old buckets
            churn_recs = [
                wl._span_rec(f"ch_{step}_a", f"cht_{step}_a", None, "gateway", "acme", w_lo + 2 * wl.BUCKET_MS + 111, 55.0 + step, "error", tags={"env": "canary"}),
                wl._span_rec(f"ch_{step}_b", f"cht_{step}_b", f"ch_{step}_a", "orders", "acme", w_lo + 2 * wl.BUCKET_MS + 222, 33.0, "ok"),
            ]
            ledger.ingest(churn_recs)
            oracle.ingest(churn_recs)
            cutoff = b + (step + 1) * 2 * wl.BUCKET_MS
            ledger.expire_before(cutoff)
            oracle.expire_before(cutoff)

        # Final check on mutated window
        f_lo, f_hi = b + 100 * wl.BUCKET_MS, b + 120 * wl.BUCKET_MS
        dep, st_f = self._call(ledger, eng.service_dependency_graph, "acme", f_lo, f_hi)
        total_work += st_f.work_units
        self._assert_dep_eq(dep, oracle.service_dependency_graph("acme", f_lo, f_hi))
        self.assertLessEqual(total_work, 2_200)

    def test_t3_09_repeated_cross_bucket_parent_point_lookup_cache(self) -> None:
        ledger = SpanLedger(wl.BUCKET_MS)
        b = wl.BASE_MS
        recs = [
            wl._span_rec("shared_p0", "ts0", None, "gateway", "acme", b + 1_000, 10.0),
            wl._span_rec("shared_p1", "ts1", None, "auth", "acme", b + wl.BUCKET_MS + 1_000, 10.0),
            wl._span_rec("shared_p2", "ts2", None, "search", "acme", b + 2 * wl.BUCKET_MS + 1_000, 10.0),
        ]
        for bid in range(3, 60):
            recs.append(wl._span_rec(f"pad_{bid}", f"tpad_{bid}", None, "cache", "beta", b + bid * wl.BUCKET_MS + 500, 5.0))
        parents = ("shared_p0", "shared_p1", "shared_p2")
        for i in range(30):
            recs.append(
                wl._span_rec(
                    f"kid_{i}", f"ts{i % 3}", parents[i % 3], "orders", "acme", b + 40 * wl.BUCKET_MS + i * 500, 20.0 + i
                )
            )
        ledger.ingest(recs)
        ledger.reset_stats()
        eng = self._make_engine(ledger)
        w_lo, w_hi = b + 40 * wl.BUCKET_MS, b + 41 * wl.BUCKET_MS
        d1, st1 = self._call(ledger, eng.service_dependency_graph, "acme", w_lo, w_hi, reset=False)
        self.assertEqual(len(d1), 3)
        self.assertLessEqual(st1.work_units, 55)
        d2, st2 = self._call(ledger, eng.service_dependency_graph, "acme", w_lo, w_hi)
        self.assertEqual(d2, d1)
        self.assertEqual(st2.work_units, 0)

    def test_t3_10_payload_cache_after_partial_bucket_expire(self) -> None:
        ledger = SpanLedger(wl.BUCKET_MS)
        b = wl.BASE_MS
        recs = []
        for i in range(20):
            recs.append(
                wl._span_rec(
                    f"pc_{i:02d}",
                    f"pct_{i:02d}",
                    None,
                    "gateway",
                    "acme",
                    b + 5 * wl.BUCKET_MS + i * 2_000,
                    25.0,
                    tags={"env": "prod" if i % 2 == 0 else "staging"},
                )
            )
        for bid in range(10, 60):
            recs.append(wl._span_rec(f"bgpc_{bid}", f"tb_{bid}", None, "cache", "beta", b + bid * wl.BUCKET_MS + 500, 5.0))
        ledger.ingest(recs)
        eng = self._make_engine(ledger)
        w_lo, w_hi = b + 5 * wl.BUCKET_MS, b + 6 * wl.BUCKET_MS
        h1, _ = self._call(ledger, eng.tag_value_histogram, "acme", w_lo, w_hi, "env", 5)
        self.assertEqual(h1, [("prod", 10), ("staging", 10)])
        # Expire first 5 spans (i=0..4: 3 prod, 2 staging)
        ledger.expire_before(b + 5 * wl.BUCKET_MS + 10_000)
        h2, st2 = self._call(ledger, eng.tag_value_histogram, "acme", w_lo, w_hi, "env", 5)
        self.assertEqual(h2, [("staging", 8), ("prod", 7)])
        self.assertEqual(st2.payload_parses, 0)
        self.assertLessEqual(st2.work_units, 26)
        # Reusing an expired span_id under another tenant MUST NOT inherit stale cached tags
        ledger.ingest(
            [
                wl._span_rec(
                    "pc_00",
                    "pct_reborn",
                    None,
                    "gateway",
                    "beta",
                    b + 5 * wl.BUCKET_MS + 15_000,
                    90.0,
                    tags={"env": "reborn"},
                )
            ]
        )
        hb, _ = self._call(ledger, eng.tag_value_histogram, "beta", w_lo, w_hi, "env", 5)
        self.assertEqual(hb, [("reborn", 1)])
        top_stale, _ = self._call(ledger, eng.top_k_slow_traces, "beta", w_lo, w_hi, 3, 0.0, ("env", "prod"))
        self.assertEqual(top_stale, [])
        top_new, _ = self._call(ledger, eng.top_k_slow_traces, "beta", w_lo, w_hi, 3, 0.0, ("env", "reborn"))
        self.assertEqual([r["trace_id"] for r in top_new], ["pct_reborn"])
        self.assertEqual(top_new[0]["tags"], {"env": "reborn"})


if __name__ == "__main__":
    unittest.main()
