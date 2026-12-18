"""Clock abstractions for deterministic UTC timestamps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol


class Clock(Protocol):
    """Protocol returning timezone-aware UTC datetimes."""

    def now(self) -> datetime:
        """Return current UTC timestamp."""


class SystemClock:
    """Production clock backed by system UTC time."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class ManualClock:
    """Deterministic controllable clock used in tests and replay jobs."""

    def __init__(self, initial: datetime | None = None) -> None:
        if initial is None:
            self._current = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        elif initial.tzinfo is None:
            self._current = initial.replace(tzinfo=timezone.utc)
        else:
            self._current = initial.astimezone(timezone.utc)

    def now(self) -> datetime:
        return self._current

    def advance(self, seconds: float = 0, *, minutes: float = 0, hours: float = 0) -> datetime:
        self._current = self._current + timedelta(seconds=seconds, minutes=minutes, hours=hours)
        return self._current

    def set(self, ts: datetime) -> datetime:
        self._current = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
        return self._current
