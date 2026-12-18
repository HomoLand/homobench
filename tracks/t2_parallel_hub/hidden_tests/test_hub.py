"""Hidden verification suite for the telemetry & report plugin hub."""

from __future__ import annotations

import json
import unittest

from src.contracts import AlertRule, FilterSpec, Record, SummaryStats
from src.plugins.aggregator import DefaultAggregator, percentile
from src.plugins.csv_parser import DefaultCsvParser
from src.plugins.query_filter import DefaultQueryFilter
from src.plugins.report_formatter import DefaultReportFormatter
from src.registry import PluginHub


def _rec(
    timestamp: str = "2026-03-01T10:00:00Z",
    service: str = "api",
    endpoint: str = "/v1/items",
    latency_ms: float = 50.0,
    status_code: int = 200,
    tags: dict[str, str] | None = None,
) -> Record:
    return Record(
        timestamp=timestamp,
        service=service,
        endpoint=endpoint,
        latency_ms=latency_ms,
        status_code=status_code,
        tags={} if tags is None else dict(tags),
    )


class TestCsvParserSlice(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = DefaultCsvParser()

    def test_empty_and_whitespace_inputs(self) -> None:
        for raw in ("", "   \n\t\r\n", "\ufeff  \n"):
            result = self.parser.parse(raw)
            self.assertEqual(result.records, [])
            self.assertEqual(result.errors, [])

    def test_missing_required_headers(self) -> None:
        result = self.parser.parse("timestamp,service,endpoint,latency_ms\n2026-03-01T00:00:00Z,a,/x,10\n")
        self.assertEqual(result.records, [])
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(result.errors[0].line_number, 1)
        self.assertIn("status_code", result.errors[0].reason.lower())

    def test_quoted_fields_reordered_headers_bom_and_utc_normalization(self) -> None:
        csv_text = (
            "\ufeff Status_Code , Endpoint , Tags , Service , Latency_ms , Timestamp , Extra\n"
            '200,"/v1/search,all","zone=us-east; env=prod; ","api",42.5,"2026-03-01T12:00:00+02:00",ignored\n'
            '503,"/v1/""quoted""","env=stage;tier=edge","web",120,"2026-03-01 09:59:59",foo\n'
            "\n"
            '201,"/v1/multi\nline","","api",10,"2026-03-01T09:59:59.250000Z",bar\n'
        )
        result = self.parser.parse(csv_text)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.records), 3)

        # Deterministic sort order by (timestamp, service, endpoint, status_code, latency_ms)
        self.assertEqual(
            [r.timestamp for r in result.records],
            [
                "2026-03-01T09:59:59Z",
                "2026-03-01T09:59:59.250000Z",
                "2026-03-01T10:00:00Z",
            ],
        )
        self.assertEqual(result.records[0].endpoint, '/v1/"quoted"')
        self.assertEqual(list(result.records[0].tags.keys()), ["env", "tier"])
        self.assertEqual(result.records[1].endpoint, "/v1/multi\nline")
        self.assertEqual(result.records[1].tags, {})
        self.assertEqual(result.records[2].endpoint, "/v1/search,all")
        self.assertEqual(result.records[2].tags, {"env": "prod", "zone": "us-east"})

    def test_malformed_rows_reported_without_stopping(self) -> None:
        csv_text = "\n".join(
            [
                "timestamp,service,endpoint,latency_ms,status_code,tags",
                "2026-03-01T10:00:00Z,api,/ok,12.5,200,env=prod",
                "bad-ts,api,/bad-ts,10,200,",
                "2026-03-01T10:00:01Z,,/empty-svc,10,200,",
                "2026-03-01T10:00:02Z,api,   ,10,200,",
                "2026-03-01T10:00:03Z,api,/neg,-1.0,200,",
                "2026-03-01T10:00:04Z,api,/nan,NaN,200,",
                "2026-03-01T10:00:05Z,api,/inf,inf,200,",
                "2026-03-01T10:00:06Z,api,/float-status,10,200.5,",
                "2026-03-01T10:00:07Z,api,/range-status,10,600,",
                "2026-03-01T10:00:08Z,api,/bad-tag,10,200,broken_tag",
                "2026-03-01T10:00:09Z,api,/empty-tag-key,10,200,=val",
                "2026-03-01T10:00:10Z,api",
                "2026-03-01T10:00:11Z,api,/ok2,0,500,env=prod;region=eu",
            ]
        )
        result = self.parser.parse(csv_text)
        self.assertEqual(len(result.records), 2)
        self.assertEqual([r.endpoint for r in result.records], ["/ok", "/ok2"])
        self.assertEqual([e.line_number for e in result.errors], list(range(3, 14)))

    def test_deterministic_tie_break_ordering(self) -> None:
        csv_text = "\n".join(
            [
                "timestamp,service,endpoint,latency_ms,status_code",
                "2026-03-01T10:00:00Z,b,/x,10,200",
                "2026-03-01T10:00:00Z,a,/y,10,200",
                "2026-03-01T10:00:00Z,a,/x,30,200",
                "2026-03-01T10:00:00Z,a,/x,20,500",
                "2026-03-01T10:00:00Z,a,/x,25,200",
            ]
        )
        result = self.parser.parse(csv_text)
        self.assertEqual(result.errors, [])
        keys = [(r.service, r.endpoint, r.status_code, r.latency_ms) for r in result.records]
        self.assertEqual(
            keys,
            [
                ("a", "/x", 200, 25.0),
                ("a", "/x", 200, 30.0),
                ("a", "/x", 500, 20.0),
                ("a", "/y", 200, 10.0),
                ("b", "/x", 200, 10.0),
            ],
        )


class TestQueryFilterSlice(unittest.TestCase):
    def setUp(self) -> None:
        self.flt = DefaultQueryFilter()
        self.records = [
            _rec("2026-03-01T10:00:00Z", "api", "/v1/users", 20.0, 200, {"env": "prod", "tier": "core"}),
            _rec("2026-03-01T10:05:00Z", "api", "/v1/orders", 150.0, 502, {"env": "prod", "tier": "edge"}),
            _rec("2026-03-01T10:10:00Z", "auth", "/v2/token", 80.0, 401, {"env": "stage", "tier": "core"}),
            _rec("2026-03-01T12:15:00+02:00", "web", "/v1/home", 300.0, 500, {"env": "prod", "canary": "true"}),
        ]

    def test_empty_records_and_empty_spec(self) -> None:
        self.assertEqual(self.flt.apply([], FilterSpec()), [])
        matched = self.flt.apply(self.records, FilterSpec())
        self.assertEqual(matched, self.records)
        self.assertIsNot(matched, self.records)

    def test_time_window_timezone_aware_inclusive(self) -> None:
        spec = FilterSpec(
            start_time="2026-03-01T10:05:00Z",
            end_time="2026-03-01T10:15:00Z",
        )
        matched = self.flt.apply(self.records, spec)
        self.assertEqual([r.endpoint for r in matched], ["/v1/orders", "/v2/token", "/v1/home"])

        inverted = FilterSpec(
            start_time="2026-03-01T11:00:00Z",
            end_time="2026-03-01T10:00:00Z",
        )
        self.assertEqual(self.flt.apply(self.records, inverted), [])

    def test_services_endpoints_and_prefix_including_empty_tuples(self) -> None:
        self.assertEqual(self.flt.apply(self.records, FilterSpec(services=())), [])
        self.assertEqual(self.flt.apply(self.records, FilterSpec(endpoints=())), [])
        matched = self.flt.apply(
            self.records,
            FilterSpec(services=("api", "web"), endpoint_prefix="/v1/"),
        )
        self.assertEqual([r.endpoint for r in matched], ["/v1/users", "/v1/orders", "/v1/home"])
        exact = self.flt.apply(self.records, FilterSpec(endpoints=("/v2/token",)))
        self.assertEqual([r.service for r in exact], ["auth"])

    def test_numeric_bounds_errors_only_and_inverted_ranges(self) -> None:
        matched = self.flt.apply(
            self.records,
            FilterSpec(min_latency_ms=80.0, max_latency_ms=300.0, errors_only=True),
        )
        self.assertEqual([r.endpoint for r in matched], ["/v1/orders", "/v1/home"])
        self.assertEqual(
            [r.endpoint for r in self.flt.apply(self.records, FilterSpec(min_status_code=400, max_status_code=499))],
            ["/v2/token"],
        )
        self.assertEqual(self.flt.apply(self.records, FilterSpec(min_latency_ms=200.0, max_latency_ms=10.0)), [])
        self.assertEqual(self.flt.apply(self.records, FilterSpec(min_status_code=500, max_status_code=200)), [])

    def test_tag_predicates_and_invalid_spec_validation(self) -> None:
        matched = self.flt.apply(
            self.records,
            FilterSpec(required_tags={"env": "prod"}, excluded_tags={"canary": "true"}),
        )
        self.assertEqual([r.endpoint for r in matched], ["/v1/users", "/v1/orders"])
        with self.assertRaises(ValueError):
            self.flt.apply([], FilterSpec(start_time="not-a-timestamp"))
        with self.assertRaises(ValueError):
            self.flt.apply([], FilterSpec(min_latency_ms=float("nan")))

    def test_composable_apply_all_and_apply_any(self) -> None:
        self.assertEqual(self.flt.apply_all(self.records, []), self.records)
        self.assertEqual(self.flt.apply_any(self.records, []), [])

        s1 = FilterSpec(services=("api",))
        s2 = FilterSpec(errors_only=True)
        self.assertEqual([r.endpoint for r in self.flt.apply_all(self.records, [s1, s2])], ["/v1/orders"])

        s3 = FilterSpec(required_tags={"tier": "core"})
        union = self.flt.apply_any(self.records, [s2, s3])
        # First-seen order, no duplicates.
        self.assertEqual([r.endpoint for r in union], ["/v1/users", "/v1/orders", "/v2/token", "/v1/home"])

        narrow_union = self.flt.apply_any(
            self.records,
            [FilterSpec(services=("api",)), FilterSpec(required_tags={"env": "prod"})],
        )
        self.assertEqual([r.endpoint for r in narrow_union], ["/v1/users", "/v1/orders", "/v1/home"])


class TestAggregatorSlice(unittest.TestCase):
    def setUp(self) -> None:
        self.agg = DefaultAggregator()

    def test_percentile_linear_interpolation_and_validation(self) -> None:
        self.assertEqual(percentile([], 50.0), 0.0)
        self.assertEqual(percentile([42.0], 99.0), 42.0)
        vals = [10.0, 20.0, 30.0, 40.0]
        self.assertAlmostEqual(percentile(vals, 0.0), 10.0)
        self.assertAlmostEqual(percentile(vals, 50.0), 25.0)
        self.assertAlmostEqual(percentile(vals, 95.0), 38.5)
        self.assertAlmostEqual(percentile(vals, 99.0), 39.7)
        self.assertAlmostEqual(percentile(vals, 100.0), 40.0)
        with self.assertRaises(ValueError):
            percentile(vals, -1.0)
        with self.assertRaises(ValueError):
            percentile(vals, 101.0)

    def test_empty_records_and_invalid_group_by(self) -> None:
        self.assertEqual(self.agg.aggregate([]), {})
        with self.assertRaises(ValueError):
            self.agg.aggregate([], group_by=("unknown_field",))
        with self.assertRaises(ValueError):
            self.agg.aggregate([], group_by=("tag:",))

    def test_grouped_rollup_sorting_and_stats_accuracy(self) -> None:
        records = [
            _rec(service="web", endpoint="/home", latency_ms=10.0, status_code=200),
            _rec(service="api", endpoint="/items", latency_ms=100.0, status_code=500),
            _rec(service="api", endpoint="/items", latency_ms=40.0, status_code=200),
            _rec(service="api", endpoint="/items", latency_ms=20.0, status_code=200),
            _rec(service="api", endpoint="/items", latency_ms=60.0, status_code=503),
            _rec(service="api", endpoint="/items", latency_ms=80.0, status_code=201),
        ]
        stats = self.agg.aggregate(records, group_by=("service", "endpoint"))
        self.assertEqual(list(stats.keys()), ["api|/items", "web|/home"])

        api = stats["api|/items"]
        self.assertEqual(api.count, 5)
        self.assertEqual(api.error_count, 2)
        self.assertAlmostEqual(api.error_rate, 0.4)
        self.assertAlmostEqual(api.total_latency_ms, 300.0)
        self.assertAlmostEqual(api.min_latency_ms, 20.0)
        self.assertAlmostEqual(api.max_latency_ms, 100.0)
        self.assertAlmostEqual(api.mean_latency_ms, 60.0)
        self.assertAlmostEqual(api.p50_latency_ms, 60.0)
        self.assertAlmostEqual(api.p95_latency_ms, 96.0)
        self.assertAlmostEqual(api.p99_latency_ms, 99.2)

    def test_group_by_empty_status_class_and_tags(self) -> None:
        records = [
            _rec(status_code=200, tags={"env": "prod"}, latency_ms=10.0),
            _rec(status_code=404, tags={"env": "prod"}, latency_ms=20.0),
            _rec(status_code=500, tags={}, latency_ms=30.0),
        ]
        all_stats = self.agg.aggregate(records, group_by=())
        self.assertEqual(list(all_stats.keys()), ["all"])
        self.assertEqual(all_stats["all"].count, 3)

        by_status = self.agg.aggregate(records, group_by=("status_class",))
        self.assertEqual(list(by_status.keys()), ["2xx", "4xx", "5xx"])

        by_tag = self.agg.aggregate(records, group_by=("tag:env",))
        self.assertEqual(list(by_tag.keys()), ["<missing>", "prod"])
        self.assertEqual(by_tag["<missing>"].count, 1)
        self.assertEqual(by_tag["prod"].count, 2)


class TestReportFormatterSlice(unittest.TestCase):
    def setUp(self) -> None:
        self.fmt = DefaultReportFormatter()

    def test_empty_stats_zero_division_safety(self) -> None:
        out = self.fmt.render({})
        self.assertIn("No data available.", out.markdown)
        self.assertIn("**Totals:** 0 requests, 0 errors (0.00%), mean latency 0.00 ms", out.markdown)
        self.assertIn("No alerts triggered.", out.markdown)
        self.assertEqual(out.alerts, [])
        self.assertNotIn("\n", out.json_text)
        data = json.loads(out.json_text)
        self.assertEqual(data["groups"], [])
        self.assertEqual(data["alerts"], [])
        self.assertEqual(data["totals"]["count"], 0)
        self.assertEqual(data["totals"]["error_rate"], 0.0)
        self.assertEqual(data["totals"]["mean_latency_ms"], 0.0)

    def test_markdown_escaping_deterministic_order_and_compact_json(self) -> None:
        stats = {
            "z|svc\nline": SummaryStats(
                group_key="z|svc\nline",
                count=10,
                error_count=2,
                error_rate=0.2,
                total_latency_ms=1000.0,
                min_latency_ms=10.0,
                max_latency_ms=250.0,
                mean_latency_ms=100.0,
                p50_latency_ms=90.0,
                p95_latency_ms=220.0,
                p99_latency_ms=245.0,
            ),
            "a\\svc": SummaryStats(
                group_key="a\\svc",
                count=10,
                error_count=0,
                error_rate=0.0,
                total_latency_ms=500.0,
                min_latency_ms=20.0,
                max_latency_ms=80.0,
                mean_latency_ms=50.0,
                p50_latency_ms=50.0,
                p95_latency_ms=75.0,
                p99_latency_ms=79.0,
            ),
        }
        rule = AlertRule(max_error_rate=0.05, max_p95_latency_ms=200.0, max_p99_latency_ms=240.0)
        out = self.fmt.render(stats, alert_rule=rule)

        # Deterministic ordering in markdown (a before z) and proper escaping
        self.assertIn("a\\\\svc", out.markdown)
        self.assertIn("z\\|svc line", out.markdown)
        pos_a = out.markdown.index("a\\\\svc")
        pos_z = out.markdown.index("z\\|svc line")
        self.assertLess(pos_a, pos_z)
        self.assertNotIn("z|svc\nline", out.markdown)

        self.assertEqual(len(out.alerts), 3)
        self.assertEqual(out.alerts, sorted(out.alerts))
        self.assertTrue(any("error_rate 0.2000 > 0.0500" in a for a in out.alerts))
        self.assertTrue(any("p95_latency_ms 220.00 > 200.00" in a for a in out.alerts))
        self.assertTrue(any("p99_latency_ms 245.00 > 240.00" in a for a in out.alerts))

        # Compact JSON has no spaces after separators and sorted keys
        self.assertNotIn("\n", out.json_text)
        parsed = json.loads(out.json_text)
        self.assertEqual(out.json_text, json.dumps(parsed, sort_keys=True, separators=(",", ":")))
        self.assertEqual([g["group_key"] for g in parsed["groups"]], ["a\\svc", "z|svc\nline"])
        self.assertEqual(parsed["totals"]["count"], 20)
        self.assertEqual(parsed["totals"]["error_count"], 2)
        self.assertAlmostEqual(parsed["totals"]["error_rate"], 0.1)
        self.assertAlmostEqual(parsed["totals"]["mean_latency_ms"], 75.0)

    def test_alert_min_count_suppression_and_default_rule(self) -> None:
        stats = {
            "tiny": SummaryStats(
                group_key="tiny",
                count=2,
                error_count=2,
                error_rate=1.0,
                total_latency_ms=4000.0,
                min_latency_ms=2000.0,
                max_latency_ms=2000.0,
                mean_latency_ms=2000.0,
                p50_latency_ms=2000.0,
                p95_latency_ms=2000.0,
                p99_latency_ms=2000.0,
            )
        }
        suppressed = self.fmt.render(stats, alert_rule=AlertRule(min_count=5))
        self.assertEqual(suppressed.alerts, [])
        self.assertIn("No alerts triggered.", suppressed.markdown)

        default_triggered = self.fmt.render(stats)
        self.assertEqual(len(default_triggered.alerts), 3)


class TestPluginHubEndToEnd(unittest.TestCase):
    def test_full_pipeline_with_errors_filtering_grouping_and_alerts(self) -> None:
        csv_text = "\n".join(
            [
                "timestamp,service,endpoint,latency_ms,status_code,tags",
                '2026-03-01T10:00:00Z,api,"/v1/pay",100,200,"env=prod;team=core"',
                '2026-03-01T12:01:00+02:00,api,"/v1/pay",600,502,"env=prod;team=core"',
                '2026-03-01T10:02:00Z,api,"/v1/pay",200,200,"env=prod;team=core"',
                '2026-03-01T10:03:00Z,api,"/v1/health",5,200,"env=prod"',
                '2026-03-01T10:04:00Z,api,"/v1/pay",9999,200,"env=stage"',
                "invalid-row-here",
                '2026-03-01T10:05:00Z,worker,"/jobs/sync",50,500,"env=prod"',
            ]
        )
        hub = PluginHub()
        result = hub.run_pipeline(
            csv_text,
            filter_spec=FilterSpec(
                start_time="2026-03-01T10:00:00Z",
                end_time="2026-03-01T10:10:00Z",
                required_tags={"env": "prod"},
            ),
            group_by=("service", "endpoint"),
            alert_rule=AlertRule(max_error_rate=0.1, max_p95_latency_ms=400.0, max_p99_latency_ms=550.0),
        )
        self.assertEqual(len(result.parse_result.records), 6)
        self.assertEqual(len(result.parse_result.errors), 1)
        self.assertEqual(len(result.filtered_records), 5)
        self.assertEqual(
            list(result.stats.keys()),
            ["api|/v1/health", "api|/v1/pay", "worker|/jobs/sync"],
        )
        pay = result.stats["api|/v1/pay"]
        self.assertEqual(pay.count, 3)
        self.assertEqual(pay.error_count, 1)
        self.assertAlmostEqual(pay.p50_latency_ms, 200.0)
        self.assertAlmostEqual(pay.p95_latency_ms, 560.0)

        payload = json.loads(result.report.json_text)
        self.assertEqual(payload["totals"]["count"], 5)
        self.assertEqual(payload["totals"]["error_count"], 2)
        self.assertTrue(any(a.startswith("api|/v1/pay: error_rate") for a in result.report.alerts))
        self.assertTrue(any(a.startswith("api|/v1/pay: p95_latency_ms") for a in result.report.alerts))
        self.assertTrue(any(a.startswith("api|/v1/pay: p99_latency_ms") for a in result.report.alerts))
        self.assertTrue(any(a.startswith("worker|/jobs/sync: error_rate") for a in result.report.alerts))

    def test_full_pipeline_when_filter_matches_nothing(self) -> None:
        csv_text = "timestamp,service,endpoint,latency_ms,status_code\n2026-03-01T10:00:00Z,api,/x,10,200\n"
        hub = PluginHub()
        result = hub.run_pipeline(csv_text, filter_spec=FilterSpec(services=("missing",)))
        self.assertEqual(len(result.parse_result.records), 1)
        self.assertEqual(result.filtered_records, [])
        self.assertEqual(result.stats, {})
        self.assertEqual(result.report.alerts, [])
        self.assertIn("No data available.", result.report.markdown)


if __name__ == "__main__":
    unittest.main()
