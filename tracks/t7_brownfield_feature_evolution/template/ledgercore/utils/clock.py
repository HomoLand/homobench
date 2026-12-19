"""Controllable clock utilities for deterministic billing tests."""

from datetime import date


class Clock:
    """Provides the current calendar date for billing operations."""

    def today(self) -> date:
        return date.today()


class FixedClock(Clock):
    """Deterministic clock pinned to a caller-controlled date."""

    def __init__(self, current: date) -> None:
        self._current = current

    def today(self) -> date:
        return self._current

    def advance_to(self, new_date: date) -> None:
        self._current = new_date
