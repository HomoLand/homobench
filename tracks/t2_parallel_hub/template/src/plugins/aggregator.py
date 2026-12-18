"""Grouped telemetry metrics and percentile aggregator plugin.

Implement DefaultAggregator and percentile() according to the contract:
- percentile(sorted_values, pct) -> float:
  - Validate 0.0 <= pct <= 100.0 (raise ValueError otherwise).
  - Return 0.0 for empty sequences.
  - Use linear interpolation: pos = (pct / 100.0) * (n - 1).
- DefaultAggregator.aggregate(records, group_by=("service", "endpoint")) -> dict[str, SummaryStats]:
  - Supported group_by field names:
    - "service": record.service
    - "endpoint": record.endpoint
    - "status_class": f"{record.status_code // 100}xx"
    - "tag:<name>": record.tags.get(name, "<missing>") (empty <name> raises ValueError)
    - Any other field name raises ValueError (even when records is empty).
  - Empty group_by () puts all records under the single key "all".
  - Multiple fields join with "|".
  - Empty records returns {} (no synthetic empty groups).
  - Returned dict keys are strictly sorted lexicographically.
  - Each SummaryStats computes count, error_count (status_code >= 500), error_rate,
    total_latency_ms, min_latency_ms, max_latency_ms, mean_latency_ms,
    p50_latency_ms, p95_latency_ms, p99_latency_ms (unrounded floats).
"""

from __future__ import annotations

from typing import Sequence

from ..contracts import Record, SummaryStats


def percentile(sorted_values: Sequence[float], pct: float) -> float:
    """Stub linear-interpolation percentile helper."""
    # TODO: implement linear interpolation percentile calculation.
    return 0.0


class DefaultAggregator:
    """Stub implementation of AggregatorPlugin."""

    def aggregate(
        self,
        records: Sequence[Record],
        group_by: tuple[str, ...] = ("service", "endpoint"),
    ) -> dict[str, SummaryStats]:
        # TODO: implement grouped telemetry aggregation.
        return {}
