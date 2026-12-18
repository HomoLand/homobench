"""Lightweight in-memory metrics counters and gauges."""

from __future__ import annotations

from collections import defaultdict
from threading import Lock


class MetricsRegistry:
    """Thread-safe counter and gauge store for observability hooks."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counters: dict[str, int] = defaultdict(int)
        self._gauges: dict[str, float] = {}

    def increment(self, name: str, value: int = 1, *, tags: dict[str, str] | None = None) -> None:
        key = self._format_key(name, tags)
        with self._lock:
            self._counters[key] += value

    def set_gauge(self, name: str, value: float, *, tags: dict[str, str] | None = None) -> None:
        key = self._format_key(name, tags)
        with self._lock:
            self._gauges[key] = float(value)

    def counter(self, name: str, *, tags: dict[str, str] | None = None) -> int:
        key = self._format_key(name, tags)
        with self._lock:
            return self._counters.get(key, 0)

    def gauge(self, name: str, *, tags: dict[str, str] | None = None) -> float:
        key = self._format_key(name, tags)
        with self._lock:
            return self._gauges.get(key, 0.0)

    def snapshot(self) -> dict[str, dict[str, int | float]]:
        with self._lock:
            return {
                "counters": dict(self._counters),
                "gauges": dict(self._gauges),
            }

    @staticmethod
    def _format_key(name: str, tags: dict[str, str] | None) -> str:
        if not tags:
            return name
        suffix = ",".join(f"{k}={tags[k]}" for k in sorted(tags))
        return f"{name}[{suffix}]"
