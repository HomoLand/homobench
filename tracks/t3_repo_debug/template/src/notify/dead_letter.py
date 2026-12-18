"""Dead-letter store for notifications that permanently failed delivery."""

from __future__ import annotations

from threading import Lock

from .models import DeadLetterEntry


class DeadLetterStore:
    """Retains permanently failed webhook notifications for operator inspection."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._entries: dict[str, DeadLetterEntry] = {}

    def record(self, entry: DeadLetterEntry) -> None:
        with self._lock:
            self._entries[entry.notification_id] = entry

    def get(self, notification_id: str) -> DeadLetterEntry | None:
        with self._lock:
            return self._entries.get(notification_id)

    def remove(self, notification_id: str) -> DeadLetterEntry | None:
        with self._lock:
            return self._entries.pop(notification_id, None)

    def all_entries(self) -> list[DeadLetterEntry]:
        with self._lock:
            return list(self._entries.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
