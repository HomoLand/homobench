"""API key verification helpers for the gateway."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import hmac
import threading
import time
from typing import Callable


class ApiKeyVerifier:
    """HMAC-SHA256 API key verifier with bounded LRU verification cache."""

    def __init__(
        self,
        master_secret: bytes,
        *,
        max_cache_size: int = 1024,
        cache_ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not master_secret:
            raise ValueError("master_secret must not be empty")
        if max_cache_size < 1:
            raise ValueError("max_cache_size must be >= 1")
        if cache_ttl_seconds <= 0:
            raise ValueError("cache_ttl_seconds must be > 0")
        self._master_secret = master_secret
        self._max_cache_size = max_cache_size
        self._cache_ttl_seconds = cache_ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str], tuple[bool, float]] = OrderedDict()

    def derive_signature(self, key_id: str) -> str:
        """Compute the expected hex signature for a given API key ID."""
        return hmac.new(
            self._master_secret,
            key_id.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def verify(self, key_id: str, signature: str) -> bool:
        """Return True if signature matches the expected HMAC for key_id."""
        if not key_id or not signature:
            return False

        cache_key = (key_id, signature)
        now = self._clock()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None:
                is_valid, expires_at = cached
                if now < expires_at:
                    self._cache.move_to_end(cache_key)
                    return is_valid
                del self._cache[cache_key]

        expected = self.derive_signature(key_id)
        is_valid = hmac.compare_digest(expected, signature)

        # Store both positive and negative outcomes to keep repeat lookups fast.
        expires_at = self._clock() + self._cache_ttl_seconds
        with self._lock:
            self._cache[cache_key] = (is_valid, expires_at)
            self._cache.move_to_end(cache_key)
            while len(self._cache) > self._max_cache_size:
                self._cache.popitem(last=False)

        return is_valid

    def revoke_key(self, key_id: str) -> None:
        """Invalidate cached verification results for a revoked API key."""
        with self._lock:
            stale_keys = [k for k in self._cache if k[0] == key_id]
            for cache_key in stale_keys:
                del self._cache[cache_key]

    def cache_size(self) -> int:
        """Return the current number of cached verification entries."""
        with self._lock:
            return len(self._cache)
