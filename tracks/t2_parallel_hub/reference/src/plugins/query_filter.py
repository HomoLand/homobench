"""Composable telemetry record filter plugin."""

from __future__ import annotations

import math
from typing import Sequence

from ..contracts import FilterSpec, Record, parse_utc_datetime


class DefaultQueryFilter:
    """Predicate engine supporting time-window, service, endpoint, numeric, and tag filters."""

    def apply(self, records: Sequence[Record], spec: FilterSpec) -> list[Record]:
        # Validate bounds even when records is empty so invalid specs fail fast.
        start_dt = parse_utc_datetime(spec.start_time) if spec.start_time is not None else None
        end_dt = parse_utc_datetime(spec.end_time) if spec.end_time is not None else None

        if spec.min_latency_ms is not None and math.isnan(spec.min_latency_ms):
            raise ValueError("min_latency_ms cannot be NaN")
        if spec.max_latency_ms is not None and math.isnan(spec.max_latency_ms):
            raise ValueError("max_latency_ms cannot be NaN")

        if not records:
            return []

        if start_dt is not None and end_dt is not None and start_dt > end_dt:
            return []
        if (
            spec.min_latency_ms is not None
            and spec.max_latency_ms is not None
            and spec.min_latency_ms > spec.max_latency_ms
        ):
            return []
        if (
            spec.min_status_code is not None
            and spec.max_status_code is not None
            and spec.min_status_code > spec.max_status_code
        ):
            return []

        services_set = set(spec.services) if spec.services is not None else None
        if services_set is not None and not services_set:
            return []

        endpoints_set = set(spec.endpoints) if spec.endpoints is not None else None
        if endpoints_set is not None and not endpoints_set:
            return []

        prefix = spec.endpoint_prefix
        min_lat = spec.min_latency_ms
        max_lat = spec.max_latency_ms
        min_status = spec.min_status_code
        max_status = spec.max_status_code
        errors_only = spec.errors_only
        required_tags = spec.required_tags
        excluded_tags = spec.excluded_tags
        check_time = start_dt is not None or end_dt is not None

        matched: list[Record] = []
        for rec in records:
            if services_set is not None and rec.service not in services_set:
                continue
            if endpoints_set is not None and rec.endpoint not in endpoints_set:
                continue
            if prefix is not None and not rec.endpoint.startswith(prefix):
                continue
            if errors_only and not rec.is_error:
                continue
            if min_lat is not None and rec.latency_ms < min_lat:
                continue
            if max_lat is not None and rec.latency_ms > max_lat:
                continue
            if min_status is not None and rec.status_code < min_status:
                continue
            if max_status is not None and rec.status_code > max_status:
                continue
            if check_time:
                rec_dt = parse_utc_datetime(rec.timestamp)
                if start_dt is not None and rec_dt < start_dt:
                    continue
                if end_dt is not None and rec_dt > end_dt:
                    continue
            if required_tags and any(rec.tags.get(k) != v for k, v in required_tags.items()):
                continue
            if excluded_tags and any(rec.tags.get(k) == v for k, v in excluded_tags.items()):
                continue
            matched.append(rec)

        return matched

    def apply_all(self, records: Sequence[Record], specs: Sequence[FilterSpec]) -> list[Record]:
        current = list(records)
        for spec in specs:
            current = self.apply(current, spec)
        return current

    def apply_any(self, records: Sequence[Record], specs: Sequence[FilterSpec]) -> list[Record]:
        if not records or not specs:
            return []
        matched_indices: set[int] = set()
        for spec in specs:
            kept = self.apply(records, spec)
            kept_ids = {id(rec) for rec in kept}
            for idx, rec in enumerate(records):
                if id(rec) in kept_ids:
                    matched_indices.add(idx)
        return [records[idx] for idx in range(len(records)) if idx in matched_indices]
