"""Retry queue with backoff scheduling and dead-letter exhaustion policy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock


@dataclass(frozen=True)
class RetryItem:
    """Scheduled retry entry for a failed webhook notification."""

    notification_id: str
    next_attempt_at: datetime


class RetryQueue:
    """Tracks notifications awaiting retry after transient delivery failures."""

    def __init__(
        self,
        *,
        max_attempts: int = 3,
        backoff_seconds: tuple[int, ...] = (10, 30, 90),
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._max_attempts = max_attempts
        self._backoff_seconds = backoff_seconds or (10,)
        self._lock = Lock()
        self._items: list[RetryItem] = []

    @property
    def max_attempts(self) -> int:
        return self._max_attempts

    def should_dead_letter(self, attempts: int) -> bool:
        """Return True when a notification has exhausted all configured attempts."""
        return attempts >= self._max_attempts

    def next_retry_time(self, now: datetime, attempts: int) -> datetime:
        """Compute the next eligible retry timestamp after ``attempts`` failures."""
        idx = min(max(attempts - 1, 0), len(self._backoff_seconds) - 1)
        return now + timedelta(seconds=self._backoff_seconds[idx])

    def enqueue(self, notification_id: str, next_attempt_at: datetime) -> bool:
        """Queue a notification for retry. Returns True if newly added."""
        with self._lock:
            if any(item.notification_id == notification_id for item in self._items):
                return False
            self._items.append(
                RetryItem(notification_id=notification_id, next_attempt_at=next_attempt_at)
            )
            return True

    def pop_due(self, now: datetime) -> list[RetryItem]:
        """Remove and return all retry items eligible to run at ``now``."""
        with self._lock:
            due: list[RetryItem] = []
            remaining: list[RetryItem] = []
            for item in self._items:
                if item.next_attempt_at <= now:
                    due.append(item)
                else:
                    remaining.append(item)
            self._items = remaining
            due.sort(key=lambda item: (item.next_attempt_at, item.notification_id))
            return due

    def pending_ids(self) -> list[str]:
        with self._lock:
            return [item.notification_id for item in self._items]

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
