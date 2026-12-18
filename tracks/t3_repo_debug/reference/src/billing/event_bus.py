"""In-process append-only billing event bus with cursor polling and compaction."""

from __future__ import annotations

from datetime import datetime
from threading import Lock
from typing import Any

from ..common.ids import correlation_id
from .models import BillingEvent


class EventBus:
    """Ordered stream of BillingEvents with sequence-based cursor polling."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._events: list[BillingEvent] = []
        self._next_seq = 1

    def publish(
        self,
        *,
        event_type: str,
        tenant_id: str,
        invoice_id: str,
        occurred_at: datetime,
        payload: dict[str, Any] | None = None,
    ) -> BillingEvent:
        """Append a new billing event and assign the next monotonic sequence number."""
        with self._lock:
            seq = self._next_seq
            self._next_seq += 1
            evt_id = correlation_id("bevt", f"{seq}|{event_type}|{invoice_id}")
            event = BillingEvent(
                event_id=evt_id,
                seq=seq,
                event_type=event_type,
                tenant_id=tenant_id.strip().lower(),
                invoice_id=invoice_id,
                occurred_at=occurred_at,
                payload=dict(payload or {}),
            )
            self._events.append(event)
            return event

    def poll(self, after_seq: int = 0, limit: int = 100) -> list[BillingEvent]:
        """Return up to ``limit`` events with ``seq > after_seq`` in sequence order."""
        if limit <= 0:
            return []
        with self._lock:
            return [e for e in self._events if e.seq > after_seq][:limit]

    def compact(self, *, keep_last: int) -> int:
        """Drop oldest retained events, keeping at most ``keep_last`` newest items."""
        if keep_last < 0:
            raise ValueError("keep_last must be non-negative")
        with self._lock:
            if len(self._events) <= keep_last:
                return 0
            drop_count = len(self._events) - keep_last
            if keep_last == 0:
                self._events.clear()
            else:
                self._events = self._events[-keep_last:]
            return drop_count

    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._next_seq - 1

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)
