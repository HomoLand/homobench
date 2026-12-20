"""Public smoke tests for TraceAnalyticsEngine."""

from __future__ import annotations

import unittest

from runtime import SpanLedger
from src import TraceAnalyticsEngine


def _make_sample_ledger() -> SpanLedger:
    ledger = SpanLedger()
    base = 1_700_000_000_000 - (1_700_000_000_000 % 60_000)
    ledger.ingest(
        [
            {
                "span_id": "s1",
                "trace_id": "tr1",
                "parent_id": None,
                "service": "gateway",
                "operation": "GET /items",
                "tenant": "acme",
                "start_ms": base + 1_000,
                "duration_ms": 100.0,
                "status": "ok",
                "tags": {"env": "prod", "tier": "gold"},
            },
            {
                "span_id": "s2",
                "trace_id": "tr1",
                "parent_id": "s1",
                "service": "orders",
                "operation": "list",
                "tenant": "acme",
                "start_ms": base + 1_010,
                "duration_ms": 60.0,
                "status": "error",
                "tags": {"env": "prod"},
            },
            {
                "span_id": "s3",
                "trace_id": "tr1",
                "parent_id": "s1",
                "service": "cache",
                "operation": "mget",
                "tenant": "acme",
                "start_ms": base + 1_015,
                "duration_ms": 20.0,
                "status": "ok",
            },
            {
                "span_id": "s4",
                "trace_id": "tr2",
                "parent_id": None,
                "service": "gateway",
                "operation": "POST /pay",
                "tenant": "acme",
                "start_ms": base + 65_000,
                "duration_ms": 40.0,
                "status": "ok",
                "tags": {"env": "staging"},
            },
            {
                "span_id": "s5",
                "trace_id": "tr3",
                "parent_id": None,
                "service": "gateway",
                "operation": "GET /health",
                "tenant": "other",
                "start_ms": base + 2_000,
                "duration_ms": 500.0,
                "status": "error",
                "tags": {"env": "prod"},
            },
        ]
    )
    return ledger


class TestSmoke(unittest.TestCase):
    def setUp(self) -> None:
        self.base = 1_700_000_000_000 - (1_700_000_000_000 % 60_000)
        self.ledger = _make_sample_ledger()
        self.engine = TraceAnalyticsEngine(self.ledger)

    def test_window_stats(self) -> None:
        res = self.engine.window_stats("acme", self.base, self.base + 120_000)
        self.assertEqual(res["count"], 4)
        self.assertEqual(res["error_count"], 1)
        self.assertAlmostEqual(res["error_rate"], 0.25)
        self.assertAlmostEqual(res["total_ms"], 220.0)
        self.assertAlmostEqual(res["avg_ms"], 55.0)
        self.assertEqual(res["p50_ms"], 40.0)
        self.assertEqual(res["p95_ms"], 100.0)

    def test_rolling_anomalies(self) -> None:
        anoms = self.engine.rolling_anomalies(
            "acme",
            self.base,
            self.base + 120_000,
            window_ms=60_000,
            step_ms=60_000,
            z_threshold=0.5,
        )
        self.assertEqual(len(anoms), 1)
        self.assertEqual(anoms[0]["window_start_ms"], self.base)

    def test_top_k_slow_traces(self) -> None:
        top = self.engine.top_k_slow_traces("acme", self.base, self.base + 120_000, k=1)
        self.assertEqual(len(top), 1)
        self.assertEqual(top[0]["trace_id"], "tr1")
        self.assertEqual(top[0]["root_span_id"], "s1")
        self.assertEqual(top[0]["tags"], {"env": "prod", "tier": "gold"})

    def test_critical_path(self) -> None:
        cp = self.engine.critical_path("tr1")
        self.assertEqual(cp["trace_id"], "tr1")
        self.assertEqual(cp["span_ids"], ["s1", "s2"])
        self.assertEqual(cp["services"], ["gateway", "orders"])
        self.assertAlmostEqual(cp["total_duration_ms"], 160.0)

    def test_service_dependency_graph(self) -> None:
        dep = self.engine.service_dependency_graph("acme", self.base, self.base + 120_000)
        self.assertEqual(
            dep,
            {
                ("gateway", "orders"): {"calls": 1, "errors": 1, "p95_ms": 60.0},
                ("gateway", "cache"): {"calls": 1, "errors": 0, "p95_ms": 20.0},
            },
        )

    def test_tag_value_histogram(self) -> None:
        hist = self.engine.tag_value_histogram(
            "acme", self.base, self.base + 120_000, "env", top_n=2
        )
        self.assertEqual(hist, [("prod", 2), ("staging", 1)])

    def test_batch_dashboard(self) -> None:
        out = self.engine.batch_dashboard(
            "acme",
            [
                {"op": "window_stats", "start_ms": self.base, "end_ms": self.base + 60_000},
                {"op": "critical_path", "trace_id": "tr1"},
            ],
        )
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["count"], 3)
        self.assertEqual(out[1]["span_ids"], ["s1", "s2"])


if __name__ == "__main__":
    unittest.main()
