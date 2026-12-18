"""MVCC versioned memtable, active snapshot tracking, and conflict detection."""

from __future__ import annotations

from collections.abc import Iterable

from .models import OpType, WALEntry


class MemTable:
    """In-memory versioned map supporting point reads and ordered range scans."""

    def __init__(self) -> None:
        self._versions: dict[bytes, list[tuple[int, OpType, bytes]]] = {}
        self._entry_count = 0

    @property
    def entry_count(self) -> int:
        return self._entry_count

    def put(self, key: bytes, ts: int, op: OpType, value: bytes) -> None:
        """Insert a versioned mutation for key at commit timestamp ts."""
        versions = self._versions.setdefault(key, [])
        versions.insert(0, (ts, op, value))
        versions.sort(key=lambda item: item[0], reverse=True)
        self._entry_count += 1

    def get(self, key: bytes, read_ts: int) -> tuple[OpType, bytes, int] | None:
        """Return newest (op, value, ts) for key with ts <= read_ts, or None."""
        for ts, op, value in self._versions.get(key, ()):
            if ts <= read_ts:
                return (op, value, ts)
        return None

    def iter_all(self) -> list[WALEntry]:
        """Return all versioned entries sorted by (key ASC, ts DESC)."""
        out: list[WALEntry] = []
        for key in sorted(self._versions):
            for ts, op, value in self._versions[key]:
                out.append(WALEntry(ts=ts, op=op, key=key, value=value))
        return out

    def clear(self) -> None:
        self._versions.clear()
        self._entry_count = 0


class TransactionManager:
    """Tracks commit timestamps, active snapshots, and last-commit timestamps per key."""

    def __init__(self, initial_ts: int = 0) -> None:
        self._commit_ts = initial_ts
        self._next_tx_id = 1
        self._active_snapshots: dict[int, int] = {}
        self._last_commit_ts: dict[bytes, int] = {}

    @property
    def commit_ts(self) -> int:
        return self._commit_ts

    def begin(self) -> tuple[int, int]:
        """Register a new snapshot and return (tx_id, read_ts)."""
        raise NotImplementedError("TODO: implement TransactionManager.begin")

    def finish(self, tx_id: int) -> None:
        """Unregister an active snapshot."""
        raise NotImplementedError("TODO: implement TransactionManager.finish")

    def min_active_read_ts(self) -> int | None:
        """Return the oldest active snapshot read_ts, or None if none are active."""
        raise NotImplementedError("TODO: implement TransactionManager.min_active_read_ts")

    def find_conflict(self, read_ts: int, write_keys: Iterable[bytes]) -> bytes | None:
        """Return the first conflicting key committed after read_ts, or None."""
        raise NotImplementedError("TODO: implement TransactionManager.find_conflict")

    def next_commit_ts(self) -> int:
        """Allocate and return the next monotonically increasing commit timestamp."""
        self._commit_ts += 1
        return self._commit_ts

    def record_commit(self, ts: int, keys: Iterable[bytes]) -> None:
        """Record commit timestamp ts for all mutated keys."""
        if ts > self._commit_ts:
            self._commit_ts = ts
        for key in keys:
            prev = self._last_commit_ts.get(key, 0)
            if ts > prev:
                self._last_commit_ts[key] = ts
