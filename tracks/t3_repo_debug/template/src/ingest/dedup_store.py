"""In-memory idempotency store for ingest-layer deduplication."""

from __future__ import annotations

from threading import Lock


class DedupStore:
    """Tracks recently seen (tenant_id, idempotency_key) pairs.

    In production this acts as a fast bounded hot-window cache; durable
    exactly-once billing protection is enforced downstream in invoice storage.
    """

    def __init__(self, max_entries: int = 10_000) -> None:
        self._max_entries = max(1, max_entries)
        self._lock = Lock()
        self._seen: dict[tuple[str, str], str] = {}

    def check_and_record(self, tenant_id: str, idempotency_key: str, event_id: str) -> bool:
        """Return True if newly recorded, False if already seen."""
        key = (tenant_id.strip().lower(), idempotency_key.strip())
        with self._lock:
            if key in self._seen:
                return False
            if len(self._seen) >= self._max_entries:
                oldest = next(iter(self._seen))
                del self._seen[oldest]
            self._seen[key] = event_id
            return True

    def contains(self, tenant_id: str, idempotency_key: str) -> bool:
        key = (tenant_id.strip().lower(), idempotency_key.strip())
        with self._lock:
            return key in self._seen

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._seen)
