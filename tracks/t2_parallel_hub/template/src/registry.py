"""Plugin hub wiring the four independent telemetry processing stages.

DO NOT MODIFY THIS FILE.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from .contracts import (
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
)
from .plugins.aggregator import DefaultAggregator
from .plugins.csv_parser import DefaultCsvParser
from .plugins.query_filter import DefaultQueryFilter
from .plugins.report_formatter import DefaultReportFormatter


@dataclass(frozen=True)
class PipelineResult:
    """End-to-end result produced by PluginHub.run_pipeline."""

    parse_result: ParseResult
    filtered_records: list[Record]
    stats: dict[str, SummaryStats]
    report: ReportOutput


class PluginHub:
    """Dispatches telemetry CSV data through parser, filter, aggregator, and formatter."""

    def __init__(
        self,
        parser: CsvParserPlugin | None = None,
        query_filter: QueryFilterPlugin | None = None,
        aggregator: AggregatorPlugin | None = None,
        formatter: ReportFormatterPlugin | None = None,
    ) -> None:
        self.parser: CsvParserPlugin = parser if parser is not None else DefaultCsvParser()
        self.query_filter: QueryFilterPlugin = (
            query_filter if query_filter is not None else DefaultQueryFilter()
        )
        self.aggregator: AggregatorPlugin = (
            aggregator if aggregator is not None else DefaultAggregator()
        )
        self.formatter: ReportFormatterPlugin = (
            formatter if formatter is not None else DefaultReportFormatter()
        )

    def parse_csv(self, text: str) -> ParseResult:
        return self.parser.parse(text)

    def filter_records(self, records: Sequence[Record], spec: FilterSpec) -> list[Record]:
        return self.query_filter.apply(records, spec)

    def aggregate_records(
        self,
        records: Sequence[Record],
        group_by: tuple[str, ...] = ("service", "endpoint"),
    ) -> dict[str, SummaryStats]:
        return self.aggregator.aggregate(records, group_by=group_by)

    def format_report(
        self,
        stats: Mapping[str, SummaryStats],
        alert_rule: AlertRule | None = None,
    ) -> ReportOutput:
        return self.formatter.render(stats, alert_rule=alert_rule)

    def run_pipeline(
        self,
        csv_text: str,
        filter_spec: FilterSpec | None = None,
        group_by: tuple[str, ...] = ("service", "endpoint"),
        alert_rule: AlertRule | None = None,
    ) -> PipelineResult:
        parsed = self.parse_csv(csv_text)
        active_spec = filter_spec if filter_spec is not None else FilterSpec()
        filtered = self.filter_records(parsed.records, active_spec)
        stats = self.aggregate_records(filtered, group_by=group_by)
        report = self.format_report(stats, alert_rule=alert_rule)
        return PipelineResult(
            parse_result=parsed,
            filtered_records=filtered,
            stats=stats,
            report=report,
        )
