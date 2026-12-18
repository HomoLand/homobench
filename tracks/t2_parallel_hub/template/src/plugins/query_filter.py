"""Composable telemetry record filter plugin.

Implement DefaultQueryFilter according to the contract:
- apply(records, spec) -> list[Record]:
  - Pure function: never mutate records or spec. Preserve relative order.
  - Empty records returns [].
  - Filter predicates (all ANDed together):
    - services: if not None, record.service in spec.services (() matches none)
    - endpoints: if not None, record.endpoint in spec.endpoints (() matches none)
    - endpoint_prefix: if not None, record.endpoint.startswith(spec.endpoint_prefix)
    - start_time / end_time: inclusive UTC bounds parsed via parse_utc_datetime;
      invalid ISO strings raise ValueError; start_time > end_time returns [].
    - min_latency_ms / max_latency_ms: inclusive bounds; NaN raises ValueError;
      min_latency_ms > max_latency_ms returns [].
    - min_status_code / max_status_code: inclusive bounds;
      min_status_code > max_status_code returns [].
    - errors_only: if True, record.status_code >= 500.
    - required_tags: every (k, v) must match record.tags.get(k) == v.
    - excluded_tags: no (k, v) may match record.tags.get(k) == v.
- apply_all(records, specs) -> list[Record]:
  - Intersection (logical AND) across all FilterSpecs; empty specs returns list(records).
- apply_any(records, specs) -> list[Record]:
  - Union (logical OR) across all FilterSpecs preserving first-seen order without
    duplicates (by index); empty specs returns [].
"""

from __future__ import annotations

from typing import Sequence

from ..contracts import FilterSpec, Record


class DefaultQueryFilter:
    """Stub implementation of QueryFilterPlugin."""

    def apply(self, records: Sequence[Record], spec: FilterSpec) -> list[Record]:
        # TODO: implement predicate filtering.
        return []

    def apply_all(self, records: Sequence[Record], specs: Sequence[FilterSpec]) -> list[Record]:
        # TODO: implement logical AND composition over multiple FilterSpecs.
        return []

    def apply_any(self, records: Sequence[Record], specs: Sequence[FilterSpec]) -> list[Record]:
        # TODO: implement logical OR composition over multiple FilterSpecs.
        return []
