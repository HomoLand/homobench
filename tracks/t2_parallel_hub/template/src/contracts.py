"""Frozen data models, timestamp helpers, and plugin protocols for the hub.

DO NOT MODIFY THIS FILE.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Mapping, Protocol, Sequence, runtime_checkable


def parse_utc_datetime(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime.

    Naive timestamps (no timezone suffix or offset) are interpreted as UTC.
    Raises ValueError on empty or invalid timestamp strings.
    """
    if not isinstance(value, str):
        raise ValueError(f"Expected string timestamp, got {type(value).__name__}")
    raw = value.strip()
    if not raw:
        raise ValueError("Empty timestamp")
    if raw.endswith("z"):
        raw = raw[:-1] + "Z"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """Format a datetime as a canonical ISO-8601 UTC string ending in 'Z'."""
    if dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Record:
    """Normalized telemetry record produced by the CSV parser plugin."""

    timestamp: str
    service: str
    endpoint: str
    latency_ms: float
    status_code: int
    tags: dict[str, str] = field(default_factory=dict)

    @property
    def is_error(self) -> bool:
        """Return True for HTTP 5xx server error status codes."""
        return self.status_code >= 500


@dataclass(frozen=True)
class ParseError:
    """Diagnostic entry for a malformed CSV row."""

    line_number: int
    reason: str
    raw_row: str


@dataclass(frozen=True)
class ParseResult:
    """Result returned by CsvParserPlugin.parse."""

    records: list[Record]
    errors: list[ParseError]


@dataclass(frozen=True)
class FilterSpec:
    """Composable predicate specification for QueryFilterPlugin.apply."""

    services: tuple[str, ...] | None = None
    endpoints: tuple[str, ...] | None = None
    endpoint_prefix: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    min_latency_ms: float | None = None
    max_latency_ms: float | None = None
    min_status_code: int | None = None
    max_status_code: int | None = None
    errors_only: bool = False
    required_tags: dict[str, str] = field(default_factory=dict)
    excluded_tags: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SummaryStats:
    """Aggregated telemetry statistics for a single group key."""

    group_key: str
    count: int
    error_count: int
    error_rate: float
    total_latency_ms: float
    min_latency_ms: float
    max_latency_ms: float
    mean_latency_ms: float
    p50_latency_ms: float
    p95_latency_ms: float
    p99_latency_ms: float


@dataclass(frozen=True)
class AlertRule:
    """Threshold policy evaluated by ReportFormatterPlugin.render."""

    max_error_rate: float = 0.05
    max_p95_latency_ms: float = 500.0
    max_p99_latency_ms: float = 1000.0
    min_count: int = 1


@dataclass(frozen=True)
class ReportOutput:
    """Formatted telemetry report artifacts."""

    markdown: str
    json_text: str
    alerts: list[str]


@runtime_checkable
class CsvParserPlugin(Protocol):
    def parse(self, text: str) -> ParseResult: ...


@runtime_checkable
class QueryFilterPlugin(Protocol):
    def apply(self, records: Sequence[Record], spec: FilterSpec) -> list[Record]: ...


@runtime_checkable
class AggregatorPlugin(Protocol):
    def aggregate(
        self,
        records: Sequence[Record],
        group_by: tuple[str, ...] = ("service", "endpoint"),
    ) -> dict[str, SummaryStats]: ...


@runtime_checkable
class ReportFormatterPlugin(Protocol):
    def render(
        self,
        stats: Mapping[str, SummaryStats],
        alert_rule: AlertRule | None = None,
    ) -> ReportOutput: ...
