"""Naive baseline TraceAnalyticsEngine.

Correctly implements all 7 analytics APIs, but scans every bucket and decodes
payloads eagerly without caching or incremental invalidation.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from runtime.ledger import SpanHeader, SpanLedger

from .aggregations import (
    compute_critical_path,
    compute_dependency_edges,
    compute_histogram,
    compute_window_stats,
    compute_zscore_anomalies,
    summarize_trace_group,
)


class TraceAnalyticsEngine:
    """Instrumented trace analytics engine backed by a SpanLedger."""

    def __init__(self, ledger: SpanLedger) -> None:
        self._ledger = ledger

    def _scan_all_spans(self) -> list[SpanHeader]:
        spans: list[SpanHeader] = []
        for summary in self._ledger.bucket_summaries():
            spans.extend(self._ledger.iter_bucket(summary.bucket_id))
        return spans

    def window_stats(
        self,
        tenant: str,
        start_ms: int,
        end_ms: int,
        service: str | None = None,
    ) -> dict[str, int | float]:
        spans = self._scan_all_spans()
        matching = [
            s
            for s in spans
            if s.tenant == tenant
            and start_ms <= s.start_ms < end_ms
            and (service is None or s.service == service)
        ]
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
        spans = self._scan_all_spans()
        matching = [
            s
            for s in spans
            if s.tenant == tenant and start_ms <= s.start_ms < end_ms
        ]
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
        spans = self._scan_all_spans()
        grouped: dict[str, list[SpanHeader]] = defaultdict(list)
        payloads: dict[str, dict[str, str]] = {}
        for s in spans:
            if s.tenant == tenant and start_ms <= s.start_ms < end_ms:
                grouped[s.trace_id].append(s)
            payloads[s.span_id] = self._ledger.decode_payload(s.span_id)

        candidates: list[dict[str, Any]] = []
        for trace_id, t_spans in grouped.items():
            root_span, duration_ms, span_count = summarize_trace_group(t_spans)
            if duration_ms < min_duration_ms:
                continue
            tags = payloads.get(root_span.span_id, {})
            if required_tag is not None:
                tk, tv = required_tag
                if tags.get(tk) != tv:
                    continue
            candidates.append(
                {
                    "trace_id": trace_id,
                    "root_span_id": root_span.span_id,
                    "duration_ms": duration_ms,
                    "span_count": span_count,
                    "tags": dict(tags),
                }
            )
        candidates.sort(key=lambda item: (-item["duration_ms"], item["trace_id"]))
        return candidates[:k]

    def critical_path(self, trace_id: str) -> dict[str, Any]:
        spans = self._scan_all_spans()
        return compute_critical_path(trace_id, spans)

    def service_dependency_graph(
        self,
        tenant: str,
        start_ms: int,
        end_ms: int,
    ) -> dict[tuple[str, str], dict[str, int | float]]:
        spans = self._scan_all_spans()
        by_id = {s.span_id: s for s in spans}
        samples: dict[tuple[str, str], tuple[list[float], int]] = {}
        for s in spans:
            if not (s.tenant == tenant and start_ms <= s.start_ms < end_ms):
                continue
            if s.parent_id is None:
                continue
            parent = by_id.get(s.parent_id)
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
        spans = self._scan_all_spans()
        values: list[str] = []
        for s in spans:
            if not (s.tenant == tenant and start_ms <= s.start_ms < end_ms):
                continue
            tags = self._ledger.decode_payload(s.span_id)
            if tag_key in tags:
                values.append(tags[tag_key])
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
