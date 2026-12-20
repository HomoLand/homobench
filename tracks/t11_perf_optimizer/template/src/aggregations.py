"""Exact reference aggregation and graph helpers for TraceAnalyticsEngine."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
import math
from typing import Iterable

from runtime.ledger import SpanHeader


def nearest_rank_percentile(sorted_vals: list[float], p: float) -> float:
    """Compute exact nearest-rank percentile on a sorted list of values."""
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    idx = math.ceil(p * n) - 1
    if idx < 0:
        idx = 0
    elif idx >= n:
        idx = n - 1
    return float(sorted_vals[idx])


def compute_window_stats(spans: Iterable[SpanHeader]) -> dict[str, int | float]:
    """Compute summary latency and error statistics for a set of matching spans."""
    durations: list[float] = []
    error_count = 0
    total_ms = 0.0
    for s in spans:
        d = float(s.duration_ms)
        durations.append(d)
        total_ms += d
        if s.status == "error":
            error_count += 1
    count = len(durations)
    if count == 0:
        return {
            "count": 0,
            "error_count": 0,
            "error_rate": 0.0,
            "total_ms": 0.0,
            "avg_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "p99_ms": 0.0,
        }
    durations.sort()
    return {
        "count": count,
        "error_count": error_count,
        "error_rate": error_count / count,
        "total_ms": total_ms,
        "avg_ms": total_ms / count,
        "p50_ms": nearest_rank_percentile(durations, 0.50),
        "p95_ms": nearest_rank_percentile(durations, 0.95),
        "p99_ms": nearest_rank_percentile(durations, 0.99),
    }


def compute_zscore_anomalies(
    spans: Iterable[SpanHeader],
    start_ms: int,
    end_ms: int,
    window_ms: int,
    step_ms: int,
    z_threshold: float = 2.0,
) -> list[dict[str, int | float]]:
    """Compute rolling window mean-duration z-score anomalies over [start_ms, end_ms)."""
    if window_ms <= 0 or step_ms <= 0 or start_ms + window_ms > end_ms:
        return []
    ordered = sorted(
        (s.start_ms, float(s.duration_ms))
        for s in spans
        if start_ms <= s.start_ms < end_ms
    )
    times = [t for t, _ in ordered]
    prefix = [0.0] * (len(ordered) + 1)
    for idx, (_, dur) in enumerate(ordered):
        prefix[idx + 1] = prefix[idx] + dur

    windows: list[tuple[int, int, int, float]] = []
    w_start = start_ms
    while w_start + window_ms <= end_ms:
        w_end = w_start + window_ms
        lo = bisect_left(times, w_start)
        hi = bisect_left(times, w_end)
        cnt = hi - lo
        if cnt > 0:
            avg = (prefix[hi] - prefix[lo]) / cnt
            windows.append((w_start, w_end, cnt, avg))
        w_start += step_ms

    if not windows:
        return []
    mean = sum(w[3] for w in windows) / len(windows)
    var = sum((w[3] - mean) ** 2 for w in windows) / len(windows)
    std = math.sqrt(var)
    if std <= 1e-12:
        return []

    anomalies: list[dict[str, int | float]] = []
    for w_start, w_end, cnt, avg in windows:
        z = (avg - mean) / std
        if z >= z_threshold:
            anomalies.append(
                {
                    "window_start_ms": w_start,
                    "window_end_ms": w_end,
                    "count": cnt,
                    "avg_ms": avg,
                    "z_score": z,
                }
            )
    return anomalies


def _is_better_path(
    cand_dur: float,
    cand_ids: tuple[str, ...],
    best_dur: float,
    best_ids: tuple[str, ...] | None,
) -> bool:
    if best_ids is None:
        return True
    if cand_dur > best_dur + 1e-12:
        return True
    if abs(cand_dur - best_dur) <= 1e-12 and cand_ids < best_ids:
        return True
    return False


def compute_critical_path(trace_id: str, live_spans: Iterable[SpanHeader]) -> dict:
    """Compute the longest-duration directed parent->child path across live spans."""
    by_id: dict[str, SpanHeader] = {}
    for s in live_spans:
        if s.trace_id == trace_id:
            by_id[s.span_id] = s
    if not by_id:
        return {
            "trace_id": trace_id,
            "total_duration_ms": 0.0,
            "span_ids": [],
            "services": [],
        }

    children: dict[str, list[str]] = {sid: [] for sid in by_id}
    roots: list[str] = []
    for sid, s in by_id.items():
        if s.parent_id is not None and s.parent_id in by_id:
            children[s.parent_id].append(sid)
        else:
            roots.append(sid)
    for sid in children:
        children[sid].sort()
    roots.sort()

    memo: dict[str, tuple[float, tuple[str, ...]]] = {}
    visited_any: set[str] = set()

    def dfs(u: str, visiting: set[str]) -> tuple[float, tuple[str, ...], bool]:
        visited_any.add(u)
        if u in memo:
            dur, ids = memo[u]
            return dur, ids, False
        u_dur = float(by_id[u].duration_ms)
        best_dur = u_dur
        best_ids: tuple[str, ...] = (u,)
        hit_cycle = False
        visiting.add(u)
        for v in children[u]:
            if v in visiting:
                hit_cycle = True
                continue
            sub_dur, sub_ids, sub_cycle = dfs(v, visiting)
            if sub_cycle:
                hit_cycle = True
            cand_dur = u_dur + sub_dur
            cand_ids = (u,) + sub_ids
            if _is_better_path(cand_dur, cand_ids, best_dur, best_ids):
                best_dur = cand_dur
                best_ids = cand_ids
        visiting.remove(u)
        if not hit_cycle:
            memo[u] = (best_dur, best_ids)
        return best_dur, best_ids, hit_cycle

    overall_dur = 0.0
    overall_ids: tuple[str, ...] | None = None
    for root in roots:
        cand_dur, cand_ids, _ = dfs(root, set())
        if _is_better_path(cand_dur, cand_ids, overall_dur, overall_ids):
            overall_dur = cand_dur
            overall_ids = cand_ids

    for sid in sorted(by_id.keys()):
        if sid not in visited_any:
            cand_dur, cand_ids, _ = dfs(sid, set())
            if _is_better_path(cand_dur, cand_ids, overall_dur, overall_ids):
                overall_dur = cand_dur
                overall_ids = cand_ids

    final_ids = list(overall_ids) if overall_ids is not None else []
    return {
        "trace_id": trace_id,
        "total_duration_ms": float(overall_dur),
        "span_ids": final_ids,
        "services": [by_id[sid].service for sid in final_ids],
    }


def compute_dependency_edges(
    edge_samples: dict[tuple[str, str], tuple[list[float], int]]
) -> dict[tuple[str, str], dict[str, int | float]]:
    """Finalize service dependency edge metrics (calls, errors, nearest-rank p95_ms)."""
    out: dict[tuple[str, str], dict[str, int | float]] = {}
    for edge, (durs, errors) in edge_samples.items():
        sorted_durs = sorted(durs)
        out[edge] = {
            "calls": len(sorted_durs),
            "errors": errors,
            "p95_ms": nearest_rank_percentile(sorted_durs, 0.95),
        }
    return out


def summarize_trace_group(spans: list[SpanHeader]) -> tuple[SpanHeader, float, int]:
    """Compute (root_span, trace_duration_ms, span_count) for matching spans of one trace."""
    span_ids = {s.span_id for s in spans}
    min_start = min(s.start_ms for s in spans)
    max_end = max(s.start_ms + float(s.duration_ms) for s in spans)
    roots = [s for s in spans if s.parent_id is None or s.parent_id not in span_ids]
    root_pool = roots if roots else spans
    root_span = min(root_pool, key=lambda s: (s.start_ms, s.span_id))
    return root_span, float(max_end - min_start), len(spans)


def compute_histogram(
    tag_values: Iterable[str], top_n: int = 5
) -> list[tuple[str, int]]:
    """Return top_n (value, count) pairs sorted by (-count, value)."""
    if top_n <= 0:
        return []
    counts: dict[str, int] = defaultdict(int)
    for val in tag_values:
        counts[val] += 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked[:top_n]
