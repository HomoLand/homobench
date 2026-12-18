"""Baseline structural smoke tests for the telemetry & report plugin hub."""

from __future__ import annotations

import unittest

from src.contracts import (
    AggregatorPlugin,
    AlertRule,
    CsvParserPlugin,
    FilterSpec,
    ParseResult,
    QueryFilterPlugin,
    Record,
    ReportFormatterPlugin,
    ReportOutput,
    SummaryStats,
    format_utc_timestamp,
    parse_utc_datetime,
)
from src.plugins.aggregator import DefaultAggregator, percentile
from src.plugins.csv_parser import DefaultCsvParser
from src.plugins.query_filter import DefaultQueryFilter
from src.plugins.report_formatter import DefaultReportFormatter
from src.registry import PipelineResult, PluginHub


class _FakeParser:
    def parse(self, text: str) -> ParseResult:
        rec = Record(
            timestamp="2026-01-01T00:00:00Z",
            service="svc",
            endpoint="/health",
            latency_ms=12.5,
            status_code=200,
            tags={"env": "prod"},
        )
        return ParseResult(records=[rec] if text else [], errors=[])


class _FakeFilter:
    def apply(self, records, spec: FilterSpec) -> list[Record]:
        return list(records)


class _FakeAggregator:
    def aggregate(self, records, group_by=("service", "endpoint")) -> dict[str, SummaryStats]:
        if not records:
            return {}
        return {
            "svc|/health": SummaryStats(
                group_key="svc|/health",
                count=len(records),
                error_count=0,
                error_rate=0.0,
                total_latency_ms=12.5,
                min_latency_ms=12.5,
                max_latency_ms=12.5,
                mean_latency_ms=12.5,
                p50_latency_ms=12.5,
                p95_latency_ms=12.5,
                p99_latency_ms=12.5,
            )
        }


class _FakeFormatter:
    def render(self, stats, alert_rule: AlertRule | None = None) -> ReportOutput:
        return ReportOutput(markdown="# ok", json_text='{"ok":true}', alerts=[])


class TestPluginHubSmoke(unittest.TestCase):
    def test_timestamp_helpers_contract(self) -> None:
        dt = parse_utc_datetime("2026-01-01T02:00:00+02:00")
        self.assertEqual(format_utc_timestamp(dt), "2026-01-01T00:00:00Z")

    def test_default_plugins_satisfy_protocols(self) -> None:
        self.assertIsInstance(DefaultCsvParser(), CsvParserPlugin)
        self.assertIsInstance(DefaultQueryFilter(), QueryFilterPlugin)
        self.assertIsInstance(DefaultAggregator(), AggregatorPlugin)
        self.assertIsInstance(DefaultReportFormatter(), ReportFormatterPlugin)
        self.assertTrue(callable(percentile))

    def test_hub_default_wiring_and_injected_pipeline(self) -> None:
        default_hub = PluginHub()
        self.assertIsInstance(default_hub.parser, CsvParserPlugin)
        self.assertIsInstance(default_hub.query_filter, QueryFilterPlugin)
        self.assertIsInstance(default_hub.aggregator, AggregatorPlugin)
        self.assertIsInstance(default_hub.formatter, ReportFormatterPlugin)

        fake_hub = PluginHub(
            parser=_FakeParser(),
            query_filter=_FakeFilter(),
            aggregator=_FakeAggregator(),
            formatter=_FakeFormatter(),
        )
        result = fake_hub.run_pipeline("dummy")
        self.assertIsInstance(result, PipelineResult)
        self.assertEqual(len(result.filtered_records), 1)
        self.assertIn("svc|/health", result.stats)
        self.assertEqual(result.report.json_text, '{"ok":true}')


if __name__ == "__main__":
    unittest.main()
