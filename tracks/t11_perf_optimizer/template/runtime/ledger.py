"""Frozen instrumented time-bucketed span ledger.

Do NOT modify this file. All evaluation work-unit accounting is performed here:
    work_units = stats.ledger_reads + 5 * stats.payload_parses
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
from typing import Iterable, Mapping, Any


DEFAULT_BUCKET_SIZE_MS = 60_000
_VALID_STATUSES = frozenset({"ok", "error"})


@dataclass(frozen=True)
class PerfStats:
    """Immutable snapshot of deterministic I/O and payload-decode cost counters."""

    ledger_reads: int = 0
    payload_parses: int = 0

    @property
    def work_units(self) -> int:
        return self.ledger_reads + 5 * self.payload_parses

    def snapshot(self) -> PerfStats:
        return PerfStats(
            ledger_reads=self.ledger_reads,
            payload_parses=self.payload_parses,
        )


@dataclass(frozen=True)
class SpanHeader:
    """Lightweight span header exposed without raw JSON payload or tags."""

    span_id: str
    trace_id: str
    parent_id: str | None
    service: str
    operation: str
    tenant: str
    start_ms: int
    duration_ms: float
    status: str
    has_payload: bool


@dataclass(frozen=True)
class BucketSummary:
    """Immutable metadata summary for a single time bucket."""

    bucket_id: int
    min_ms: int
    max_ms: int
    count: int
    tenants: frozenset[str]
    services: frozenset[str]


def _make_summary(bucket_id: int, spans: list[SpanHeader]) -> BucketSummary:
    min_ms = spans[0].start_ms
    max_ms = spans[-1].start_ms
    tenants = frozenset(s.tenant for s in spans)
    services = frozenset(s.service for s in spans)
    return BucketSummary(
        bucket_id=bucket_id,
        min_ms=min_ms,
        max_ms=max_ms,
        count=len(spans),
        tenants=tenants,
        services=services,
    )


class SpanLedger:
    """Time-bucketed span ledger with deterministic read/parse metering."""

    def __init__(self, bucket_size_ms: int = DEFAULT_BUCKET_SIZE_MS) -> None:
        if type(bucket_size_ms) is not int or bucket_size_ms <= 0:
            raise ValueError("bucket_size_ms must be a positive int")
        self._bucket_size_ms: int = bucket_size_ms
        self._version: int = 0
        self._watermark_ms: int = 0
        self._ledger_reads: int = 0
        self._payload_parses: int = 0

        self._buckets: dict[int, list[SpanHeader]] = {}
        self._bucket_summaries: dict[int, BucketSummary] = {}
        self._spans: dict[str, SpanHeader] = {}
        self._payloads: dict[str, str] = {}
        self._trace_buckets: dict[str, dict[int, int]] = defaultdict(dict)
        self._version_log: list[tuple[int, tuple[int, ...], tuple[int, ...]]] = []

    @property
    def version(self) -> int:
        return self._version

    @property
    def watermark_ms(self) -> int:
        return self._watermark_ms

    @property
    def bucket_size_ms(self) -> int:
        return self._bucket_size_ms

    @property
    def stats(self) -> PerfStats:
        return PerfStats(
            ledger_reads=self._ledger_reads,
            payload_parses=self._payload_parses,
        )

    def reset_stats(self) -> None:
        self._ledger_reads = 0
        self._payload_parses = 0

    # ------------------------------------------------------------------
    # Harness mutation methods (called by test harness, NOT by engine)
    # ------------------------------------------------------------------

    def ingest(self, records: Iterable[Mapping[str, Any]]) -> int:
        """Ingest span records into the ledger.

        - Spans with start_ms < watermark_ms are dropped.
        - Duplicate span_id already live in the ledger is ignored (first-write-wins).
        - Out-of-order late-arriving spans with start_ms >= watermark_ms are accepted.
        """
        touched: set[int] = set()
        accepted = 0
        for rec in records:
            span_id = str(rec["span_id"])
            if span_id in self._spans:
                continue
            start_ms = int(rec["start_ms"])
            if start_ms < self._watermark_ms:
                continue
            status = str(rec.get("status", "ok"))
            if status not in _VALID_STATUSES:
                raise ValueError(f"Invalid span status: {status!r}")
            duration_ms = float(rec["duration_ms"])
            if duration_ms < 0.0:
                raise ValueError(f"Negative duration_ms: {duration_ms}")
            trace_id = str(rec["trace_id"])
            parent_raw = rec.get("parent_id")
            parent_id = None if parent_raw is None else str(parent_raw)
            service = str(rec["service"])
            operation = str(rec.get("operation", "op"))
            tenant = str(rec["tenant"])

            tags_raw = rec.get("tags")
            payload_json: str | None = None
            if tags_raw:
                clean_tags = {str(k): str(v) for k, v in dict(tags_raw).items()}
                if clean_tags:
                    payload_json = json.dumps(clean_tags, separators=(",", ":"), sort_keys=True)
            elif rec.get("raw_payload"):
                parsed = json.loads(str(rec["raw_payload"]))
                if isinstance(parsed, dict) and parsed:
                    clean_tags = {str(k): str(v) for k, v in parsed.items()}
                    payload_json = json.dumps(clean_tags, separators=(",", ":"), sort_keys=True)

            header = SpanHeader(
                span_id=span_id,
                trace_id=trace_id,
                parent_id=parent_id,
                service=service,
                operation=operation,
                tenant=tenant,
                start_ms=start_ms,
                duration_ms=duration_ms,
                status=status,
                has_payload=payload_json is not None,
            )

            bucket_id = start_ms // self._bucket_size_ms
            self._spans[span_id] = header
            if payload_json is not None:
                self._payloads[span_id] = payload_json
            self._buckets.setdefault(bucket_id, []).append(header)
            tb = self._trace_buckets[trace_id]
            tb[bucket_id] = tb.get(bucket_id, 0) + 1
            touched.add(bucket_id)
            accepted += 1

        if touched:
            for bid in touched:
                bucket_spans = self._buckets[bid]
                bucket_spans.sort(key=lambda s: (s.start_ms, s.span_id))
                self._bucket_summaries[bid] = _make_summary(bid, bucket_spans)
            self._version += 1
            self._version_log.append((self._version, tuple(sorted(touched)), ()))
        return accepted

    def expire_before(self, cutoff_ms: int) -> int:
        """Advance watermark_ms to max(watermark_ms, cutoff_ms) and expire older spans."""
        cutoff = int(cutoff_ms)
        if cutoff <= self._watermark_ms:
            return 0
        self._watermark_ms = cutoff

        updated: list[int] = []
        removed: list[int] = []
        expired_count = 0

        for bid in list(self._buckets.keys()):
            summary = self._bucket_summaries[bid]
            if summary.min_ms >= cutoff:
                continue
            bucket_spans = self._buckets[bid]
            kept: list[SpanHeader] = []
            for s in bucket_spans:
                if s.start_ms < cutoff:
                    expired_count += 1
                    self._spans.pop(s.span_id, None)
                    self._payloads.pop(s.span_id, None)
                    tb = self._trace_buckets.get(s.trace_id)
                    if tb is not None:
                        rem = tb.get(bid, 1) - 1
                        if rem <= 0:
                            tb.pop(bid, None)
                            if not tb:
                                self._trace_buckets.pop(s.trace_id, None)
                        else:
                            tb[bid] = rem
                else:
                    kept.append(s)
            if kept:
                self._buckets[bid] = kept
                self._bucket_summaries[bid] = _make_summary(bid, kept)
                updated.append(bid)
            else:
                self._buckets.pop(bid, None)
                self._bucket_summaries.pop(bid, None)
                removed.append(bid)

        if updated or removed:
            self._version += 1
            self._version_log.append(
                (self._version, tuple(sorted(updated)), tuple(sorted(removed)))
            )
        return expired_count

    # ------------------------------------------------------------------
    # Metered read API (used by TraceAnalyticsEngine)
    # ------------------------------------------------------------------

    def bucket_summaries(
        self, start_ms: int | None = None, end_ms: int | None = None
    ) -> tuple[BucketSummary, ...]:
        """Return summaries overlapping [start_ms, end_ms] (inclusive); charges len(returned)."""
        if start_ms is not None and end_ms is not None and end_ms < start_ms:
            return ()
        out = [
            self._bucket_summaries[bid]
            for bid in sorted(self._bucket_summaries.keys())
            if (start_ms is None or self._bucket_summaries[bid].max_ms >= start_ms)
            and (end_ms is None or self._bucket_summaries[bid].min_ms <= end_ms)
        ]
        self._ledger_reads += len(out)
        return tuple(out)

    def iter_bucket(self, bucket_id: int) -> tuple[SpanHeader, ...]:
        """Return all live SpanHeaders in bucket_id; charges max(1, len(spans))."""
        spans = self._buckets.get(bucket_id)
        if not spans:
            self._ledger_reads += 1
            return ()
        self._ledger_reads += len(spans)
        return tuple(spans)

    def get_span(self, span_id: str) -> SpanHeader | None:
        """Return live SpanHeader for span_id (or None); charges +1."""
        self._ledger_reads += 1
        return self._spans.get(span_id)

    def trace_buckets(self, trace_id: str) -> tuple[int, ...]:
        """Return sorted live bucket_ids containing any span of trace_id; charges +1."""
        self._ledger_reads += 1
        tb = self._trace_buckets.get(trace_id)
        if not tb:
            return ()
        return tuple(sorted(tb.keys()))

    def dirty_buckets_since(
        self, since_version: int
    ) -> tuple[int, tuple[int, ...], tuple[int, ...]]:
        """Return (current_version, updated_bucket_ids, removed_bucket_ids); charges +1."""
        self._ledger_reads += 1
        if since_version >= self._version:
            return (self._version, (), ())
        updated: set[int] = set()
        removed: set[int] = set()
        for ver, upd, rem in self._version_log:
            if ver <= since_version:
                continue
            for bid in upd:
                removed.discard(bid)
                updated.add(bid)
            for bid in rem:
                updated.discard(bid)
                removed.add(bid)
        return (self._version, tuple(sorted(updated)), tuple(sorted(removed)))

    def decode_payload(self, span_id: str) -> dict[str, str]:
        """Decode opaque JSON payload of live span_id; charges +1 payload_parse (+5 work units)."""
        self._payload_parses += 1
        raw = self._payloads.get(span_id)
        if raw is None:
            return {}
        return dict(json.loads(raw))
