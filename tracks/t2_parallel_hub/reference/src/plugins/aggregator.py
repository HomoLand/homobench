"""Grouped telemetry metrics and percentile aggregator plugin."""

from __future__ import annotations

import math
from typing import Callable, Sequence

from ..contracts import Record, SummaryStats


def percentile(sorted_values: Sequence[float], pct: float) -> float:
    """Compute linear-interpolation percentile on a pre-sorted sequence of floats."""
    if pct < 0.0 or pct > 100.0 or math.isnan(pct):
        raise ValueError(f"Percentile must be within [0, 100], got {pct!r}")
    n = len(sorted_values)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_values[0])
    pos = (pct / 100.0) * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_values[lo])
    frac = pos - lo
    lo_val = float(sorted_values[lo])
    hi_val = float(sorted_values[hi])
    return lo_val + (hi_val - lo_val) * frac


def _build_field_extractor(field_name: str) -> Callable[[Record], str]:
    if field_name == "service":
        return lambda rec: rec.service
    if field_name == "endpoint":
        return lambda rec: rec.endpoint
    if field_name == "status_class":
        return lambda rec: f"{rec.status_code // 100}xx"
    if field_name.startswith("tag:"):
        tag_name = field_name[4:]
        if not tag_name:
            raise ValueError("Tag group_by field requires a non-empty name after 'tag:'")
        return lambda rec: rec.tags.get(tag_name, "<missing>")
    raise ValueError(f"Unsupported group_by field: {field_name!r}")


class DefaultAggregator:
    """Computes deterministic grouped telemetry rollups with linear-interpolated percentiles."""

    def aggregate(
        self,
        records: Sequence[Record],
        group_by: tuple[str, ...] = ("service", "endpoint"),
    ) -> dict[str, SummaryStats]:
        extractors = [_build_field_extractor(name) for name in group_by]
        if not records:
            return {}

        buckets: dict[str, list[Record]] = {}
        for rec in records:
            if not extractors:
                key = "all"
            else:
                key = "|".join(fn(rec) for fn in extractors)
            buckets.setdefault(key, []).append(rec)

        result: dict[str, SummaryStats] = {}
        for key in sorted(buckets.keys()):
            items = buckets[key]
            latencies = sorted(rec.latency_ms for rec in items)
            count = len(items)
            error_count = sum(1 for rec in items if rec.is_error)
            total_latency = sum(latencies)
            result[key] = SummaryStats(
                group_key=key,
                count=count,
                error_count=error_count,
                error_rate=error_count / count,
                total_latency_ms=total_latency,
                min_latency_ms=latencies[0],
                max_latency_ms=latencies[-1],
                mean_latency_ms=total_latency / count,
                p50_latency_ms=percentile(latencies, 50.0),
                p95_latency_ms=percentile(latencies, 95.0),
                p99_latency_ms=percentile(latencies, 99.0),
            )
        return result
