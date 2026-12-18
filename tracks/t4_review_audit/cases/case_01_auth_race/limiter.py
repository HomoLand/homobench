"""Per-key token-bucket rate limiter."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Callable


@dataclass
class _Bucket:
    tokens: float
    last_ts: float


class TokenBucketLimiter:
    """Thread-safe per-key token bucket limiter."""

    def __init__(
        self,
        rate_per_sec: float,
        burst: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be > 0")
        if burst <= 0:
            raise ValueError("burst must be > 0")
        self._rate_per_sec = float(rate_per_sec)
        self._burst = float(burst)
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}

    def allow(self, key: str, cost: float = 1.0) -> bool:
        """Consume cost tokens for key and return True if within quota."""
        if cost < 0:
            raise ValueError("cost must be >= 0")
        if cost == 0:
            return True

        # Sample monotonic clock before locking to shorten the critical section.
        now = self._clock()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                tokens = self._burst
            else:
                elapsed = now - bucket.last_ts
                refill = elapsed * self._rate_per_sec if elapsed > 0 else 0.0
                tokens = min(self._burst, bucket.tokens + refill)

            if tokens >= cost:
                self._buckets[key] = _Bucket(tokens=tokens - cost, last_ts=now)
                return True

            self._buckets[key] = _Bucket(tokens=tokens, last_ts=now)
            return False

    def bucket_count(self) -> int:
        """Return the number of tracked key buckets."""
        with self._lock:
            return len(self._buckets)
