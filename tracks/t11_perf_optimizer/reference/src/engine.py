"""Optimized incremental TraceAnalyticsEngine.

Uses:
1. Time-range + tenant/service bucket pruning via bucket_summaries(start_ms, end_ms).
2. Incremental dirty-bucket invalidation via dirty_buckets_since(version).
3. Trace-scoped bucket lookup via trace_buckets(trace_id).
4. Lazy payload decoding (skip has_payload=False, decode only top-K winners or
   candidate root spans in sorted rank order) with immutable payload caching.
5. Cross-bucket parent cache with bucket-granular expiration purging.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from runtime.ledger import BucketSummary, SpanHeader, SpanLedger

from .aggregations import (
    compute_critical_path,
    compute_dependency_edges,
    compute_histogram,
    compute_window_stats,
    compute_zscore_anomalies,
    summarize_trace_group,
)

_MAX_RANGE_TRACK_BUCKETS = 10_000


class TraceAnalyticsEngine:
    """Incremental, bucket-pruned, lazily-decoding trace analytics engine."""

    def __init__(self, ledger: SpanLedger) -> None:
        self._ledger = ledger
        self._bsz: int = ledger.bucket_size_ms
        self._synced_version: int | None = None
        self._last_watermark_ms: int = ledger.watermark_ms

        # Cached raw bucket contents and metadata
        self._cached_buckets: dict[int, tuple[SpanHeader, ...]] = {}
        self._bucket_by_tenant: dict[int, dict[str, list[SpanHeader]]] = {}
        self._summary_cache: dict[int, BucketSummary] = {}
        self._known_empty_buckets: set[int] = set()

        # Live span indexes built strictly from cached buckets
        self._spans_by_id: dict[str, SpanHeader] = {}
        self._spans_by_trace: dict[str, dict[str, SpanHeader]] = defaultdict(dict)

        # Point-lookup cache for cross-bucket parents (bucket-granular invalidation)
        self._point_span_cache: dict[str, SpanHeader] = {}
        self._point_spans_by_bucket: dict[int, set[str]] = defaultdict(set)
        self._missing_parents: set[str] = set()

        # Trace -> live bucket tuple cache (cleared whenever ledger changes)
        self._trace_buckets_cache: dict[str, tuple[int, ...]] = {}

        # Immutable payload cache keyed by span_id -> (SpanHeader, tags) so reused IDs
        # after partial expiration never collide across lifetimes or tenants.
        self._payload_cache: dict[str, tuple[SpanHeader, dict[str, str]]] = {}

    # ------------------------------------------------------------------
    # Incremental sync & invalidation
    # ------------------------------------------------------------------

    def _evict_bucket(self, bucket_id: int, *, purge_payloads: bool) -> None:
        spans = self._cached_buckets.pop(bucket_id, None)
        self._bucket_by_tenant.pop(bucket_id, None)
        if spans:
            for s in spans:
                self._spans_by_id.pop(s.span_id, None)
                tmap = self._spans_by_trace.get(s.trace_id)
                if tmap is not None:
                    tmap.pop(s.span_id, None)
                    if not tmap:
                        self._spans_by_trace.pop(s.trace_id, None)
                if purge_payloads:
                    self._payload_cache.pop(s.span_id, None)
        pt_ids = self._point_spans_by_bucket.pop(bucket_id, None)
        if pt_ids:
            for sid in pt_ids:
                self._point_span_cache.pop(sid, None)
                if purge_payloads:
                    self._payload_cache.pop(sid, None)

    def _sync(self) -> None:
        cur_wm = self._ledger.watermark_ms
        if cur_wm > self._last_watermark_ms:
            expired_ids = [
                sid for sid, (hdr, _) in self._payload_cache.items() if hdr.start_ms < cur_wm
            ]
            for sid in expired_ids:
                self._payload_cache.pop(sid, None)
            self._last_watermark_ms = cur_wm

        cur_ver = self._ledger.version
        if self._synced_version is None:
            self._synced_version = cur_ver
            return
        if cur_ver == self._synced_version:
            return
        new_ver, updated, removed = self._ledger.dirty_buckets_since(self._synced_version)
        for bid in removed:
            self._summary_cache.pop(bid, None)
            self._known_empty_buckets.add(bid)
            self._evict_bucket(bid, purge_payloads=True)
        for bid in updated:
            self._summary_cache.pop(bid, None)
            self._known_empty_buckets.discard(bid)
            self._evict_bucket(bid, purge_payloads=False)
        if updated:
            self._missing_parents.clear()
        if updated or removed:
            self._trace_buckets_cache.clear()
        self._synced_version = new_ver

    def _load_bucket(self, bucket_id: int) -> tuple[SpanHeader, ...]:
        cached = self._cached_buckets.get(bucket_id)
        if cached is not None:
            return cached
        spans = self._ledger.iter_bucket(bucket_id)
        self._cached_buckets[bucket_id] = spans
        if not spans:
            self._known_empty_buckets.add(bucket_id)
            self._summary_cache.pop(bucket_id, None)
            self._bucket_by_tenant[bucket_id] = {}
            return spans
        self._known_empty_buckets.discard(bucket_id)
        by_tenant: dict[str, list[SpanHeader]] = defaultdict(list)
        for s in spans:
            by_tenant[s.tenant].append(s)
            self._spans_by_id[s.span_id] = s
            self._spans_by_trace[s.trace_id][s.span_id] = s
            # Remove redundant point-cache entry now that full bucket is live
            if self._point_span_cache.pop(s.span_id, None) is not None:
                pt_set = self._point_spans_by_bucket.get(bucket_id)
                if pt_set is not None:
                    pt_set.discard(s.span_id)
                    if not pt_set:
                        self._point_spans_by_bucket.pop(bucket_id, None)
        self._bucket_by_tenant[bucket_id] = dict(by_tenant)
        return spans

    def _matching_spans(
        self,
        tenant: str,
        start_ms: int,
        end_ms: int,
        service: str | None = None,
    ) -> list[SpanHeader]:
        if end_ms <= start_ms:
            return []
        self._sync()
        q_lo = start_ms
        q_hi = end_ms - 1
        lo_b = q_lo // self._bsz
        hi_b = q_hi // self._bsz

        candidate_buckets: list[int] = []
        if hi_b - lo_b > _MAX_RANGE_TRACK_BUCKETS:
            for summary in self._ledger.bucket_summaries(q_lo, q_hi):
                bid = summary.bucket_id
                self._summary_cache[bid] = summary
                if tenant in summary.tenants and (service is None or service in summary.services):
                    candidate_buckets.append(bid)
        else:
            uncached_runs: list[tuple[int, int]] = []
            run_start: int | None = None
            for bid in range(lo_b, hi_b + 1):
                if bid in self._cached_buckets:
                    if run_start is not None:
                        uncached_runs.append((run_start, bid - 1))
                        run_start = None
                    if tenant in self._bucket_by_tenant.get(bid, {}):
                        candidate_buckets.append(bid)
                elif bid in self._summary_cache:
                    if run_start is not None:
                        uncached_runs.append((run_start, bid - 1))
                        run_start = None
                    summary = self._summary_cache[bid]
                    if summary.max_ms >= q_lo and summary.min_ms <= q_hi:
                        if tenant in summary.tenants and (
                            service is None or service in summary.services
                        ):
                            candidate_buckets.append(bid)
                elif bid in self._known_empty_buckets:
                    if run_start is not None:
                        uncached_runs.append((run_start, bid - 1))
                        run_start = None
                else:
                    if run_start is None:
                        run_start = bid
            if run_start is not None:
                uncached_runs.append((run_start, hi_b))

            for r_lo, r_hi in uncached_runs:
                sub_lo = max(r_lo * self._bsz, q_lo)
                sub_hi = min((r_hi + 1) * self._bsz - 1, q_hi)
                returned = self._ledger.bucket_summaries(sub_lo, sub_hi)
                seen: set[int] = set()
                for summary in returned:
                    bid = summary.bucket_id
                    seen.add(bid)
                    self._known_empty_buckets.discard(bid)
                    self._summary_cache[bid] = summary
                    if tenant in summary.tenants and (
                        service is None or service in summary.services
                    ):
                        candidate_buckets.append(bid)
                for bid in range(r_lo, r_hi + 1):
                    if bid not in seen:
                        # Mark globally empty only when the full bucket range was queried
                        if sub_lo <= bid * self._bsz and sub_hi >= (bid + 1) * self._bsz - 1:
                            self._known_empty_buckets.add(bid)

        candidate_buckets.sort()
        out: list[SpanHeader] = []
        for bid in candidate_buckets:
            if bid not in self._cached_buckets:
                self._load_bucket(bid)
            t_spans = self._bucket_by_tenant.get(bid, {}).get(tenant)
            if not t_spans:
                continue
            for s in t_spans:
                if start_ms <= s.start_ms < end_ms and (service is None or s.service == service):
                    out.append(s)
        return out

    def _decode_payload_cached(self, span: SpanHeader) -> dict[str, str]:
        if not span.has_payload:
            return {}
        cached = self._payload_cache.get(span.span_id)
        if cached is not None and cached[0] == span:
            return cached[1]
        decoded = self._ledger.decode_payload(span.span_id)
        self._payload_cache[span.span_id] = (span, decoded)
        return decoded

    def _get_parent_span(self, parent_id: str) -> SpanHeader | None:
        span = self._spans_by_id.get(parent_id)
        if span is not None:
            return span
        span = self._point_span_cache.get(parent_id)
        if span is not None:
            return span
        if parent_id in self._missing_parents:
            return None
        span = self._ledger.get_span(parent_id)
        if span is None:
            self._missing_parents.add(parent_id)
            return None
        self._point_span_cache[parent_id] = span
        self._point_spans_by_bucket[span.start_ms // self._bsz].add(parent_id)
        return span

    # ------------------------------------------------------------------
    # Public analytics API
    # ------------------------------------------------------------------

    def window_stats(
        self,
        tenant: str,
        start_ms: int,
        end_ms: int,
        service: str | None = None,
    ) -> dict[str, int | float]:
        matching = self._matching_spans(tenant, start_ms, end_ms, service=service)
        return compute_window_stats(matching)

    def rolling_anomalies(
        self,
        tenant: str,
        start_ms: int,
        end_ms: int,
        window_ms: int,
        step_ms: int,
        z_threshold: float = 2.0,
    ) -> list[dict[str, int | float]]:
        if window_ms <= 0 or step_ms <= 0 or start_ms + window_ms > end_ms:
            return []
        matching = self._matching_spans(tenant, start_ms, end_ms)
        return compute_zscore_anomalies(
            matching,
            start_ms=start_ms,
            end_ms=end_ms,
            window_ms=window_ms,
            step_ms=step_ms,
            z_threshold=z_threshold,
        )

    def top_k_slow_traces(
        self,
        tenant: str,
        start_ms: int,
        end_ms: int,
        k: int,
        min_duration_ms: float = 0.0,
        required_tag: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        if k <= 0 or end_ms <= start_ms:
            return []
        matching = self._matching_spans(tenant, start_ms, end_ms)
        grouped: dict[str, list[SpanHeader]] = defaultdict(list)
        for s in matching:
            grouped[s.trace_id].append(s)

        ranked: list[tuple[float, str, SpanHeader, int]] = []
        for trace_id, t_spans in grouped.items():
            root_span, duration_ms, span_count = summarize_trace_group(t_spans)
            if duration_ms < min_duration_ms:
                continue
            ranked.append((duration_ms, trace_id, root_span, span_count))

        ranked.sort(key=lambda item: (-item[0], item[1]))

        results: list[dict[str, Any]] = []
        if required_tag is None:
            for duration_ms, trace_id, root_span, span_count in ranked[:k]:
                tags = self._decode_payload_cached(root_span)
                results.append(
                    {
                        "trace_id": trace_id,
                        "root_span_id": root_span.span_id,
                        "duration_ms": duration_ms,
                        "span_count": span_count,
                        "tags": dict(tags),
                    }
                )
            return results

        tk, tv = required_tag
        for duration_ms, trace_id, root_span, span_count in ranked:
            if not root_span.has_payload:
                continue
            tags = self._decode_payload_cached(root_span)
            if tags.get(tk) != tv:
                continue
            results.append(
                {
                    "trace_id": trace_id,
                    "root_span_id": root_span.span_id,
                    "duration_ms": duration_ms,
                    "span_count": span_count,
                    "tags": dict(tags),
                }
            )
            if len(results) == k:
                break
        return results

    def critical_path(self, trace_id: str) -> dict[str, Any]:
        self._sync()
        buckets = self._trace_buckets_cache.get(trace_id)
        if buckets is None:
            buckets = self._ledger.trace_buckets(trace_id)
            self._trace_buckets_cache[trace_id] = buckets
        if not buckets:
            return {
                "trace_id": trace_id,
                "total_duration_ms": 0.0,
                "span_ids": [],
                "services": [],
            }
        for bid in buckets:
            if bid not in self._cached_buckets:
                self._load_bucket(bid)
        live = self._spans_by_trace.get(trace_id, {}).values()
        return compute_critical_path(trace_id, live)

    def service_dependency_graph(
        self,
        tenant: str,
        start_ms: int,
        end_ms: int,
    ) -> dict[tuple[str, str], dict[str, int | float]]:
        matching = self._matching_spans(tenant, start_ms, end_ms)
        samples: dict[tuple[str, str], tuple[list[float], int]] = {}
        for s in matching:
            if s.parent_id is None:
                continue
            parent = self._get_parent_span(s.parent_id)
            if parent is None or parent.tenant != tenant:
                continue
            edge = (parent.service, s.service)
            entry = samples.get(edge)
            if entry is None:
                samples[edge] = ([float(s.duration_ms)], 1 if s.status == "error" else 0)
            else:
                durs, errs = entry
                durs.append(float(s.duration_ms))
                if s.status == "error":
                    samples[edge] = (durs, errs + 1)
        return compute_dependency_edges(samples)

    def tag_value_histogram(
        self,
        tenant: str,
        start_ms: int,
        end_ms: int,
        tag_key: str,
        top_n: int = 5,
    ) -> list[tuple[str, int]]:
        if top_n <= 0 or end_ms <= start_ms:
            return []
        matching = self._matching_spans(tenant, start_ms, end_ms)
        values: list[str] = []
        for s in matching:
            if not s.has_payload:
                continue
            tags = self._decode_payload_cached(s)
            val = tags.get(tag_key)
            if val is not None:
                values.append(val)
        return compute_histogram(values, top_n=top_n)

    def batch_dashboard(self, tenant: str, specs: list[dict[str, Any]]) -> list[Any]:
        results: list[Any] = []
        for spec in specs:
            op = spec.get("op")
            if op == "window_stats":
                results.append(
                    self.window_stats(
                        tenant,
                        spec["start_ms"],
                        spec["end_ms"],
                        service=spec.get("service"),
                    )
                )
            elif op == "rolling_anomalies":
                results.append(
                    self.rolling_anomalies(
                        tenant,
                        spec["start_ms"],
                        spec["end_ms"],
                        window_ms=spec["window_ms"],
                        step_ms=spec["step_ms"],
                        z_threshold=spec.get("z_threshold", 2.0),
                    )
                )
            elif op == "top_k_slow_traces":
                req = spec.get("required_tag")
                req_tuple = (str(req[0]), str(req[1])) if req is not None else None
                results.append(
                    self.top_k_slow_traces(
                        tenant,
                        spec["start_ms"],
                        spec["end_ms"],
                        k=spec["k"],
                        min_duration_ms=spec.get("min_duration_ms", 0.0),
                        required_tag=req_tuple,
                    )
                )
            elif op == "critical_path":
                results.append(self.critical_path(spec["trace_id"]))
            elif op == "service_dependency_graph":
                results.append(
                    self.service_dependency_graph(
                        tenant,
                        spec["start_ms"],
                        spec["end_ms"],
                    )
                )
            elif op == "tag_value_histogram":
                results.append(
                    self.tag_value_histogram(
                        tenant,
                        spec["start_ms"],
                        spec["end_ms"],
                        tag_key=spec["tag_key"],
                        top_n=spec.get("top_n", 5),
                    )
                )
            else:
                raise ValueError(f"Unknown batch op: {op!r}")
        return results
