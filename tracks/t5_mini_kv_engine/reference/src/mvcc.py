"""MVCC versioned memtable, active snapshot tracking, and conflict detection."""

from __future__ import annotations

import bisect
from collections.abc import Iterable

from .models import OpType, WALEntry


class MemTable:
    """In-memory versioned map supporting point reads and ordered range scans."""

    def __init__(self) -> None:
        self._versions: dict[bytes, list[tuple[int, OpType, bytes]]] = {}
        self._keys: list[bytes] = []
        self._entry_count = 0

    @property
    def entry_count(self) -> int:
        return self._entry_count

    def put(self, key: bytes, ts: int, op: OpType, value: bytes) -> None:
        """Insert a versioned mutation for key at commit timestamp ts."""
        versions = self._versions.get(key)
        if versions is None:
            self._versions[key] = [(ts, op, value)]
            bisect.insort(self._keys, key)
            self._entry_count += 1
            return
        for existing_ts, _op, _val in versions:
            if existing_ts == ts:
                return
        if ts > versions[0][0]:
            versions.insert(0, (ts, op, value))
        else:
            versions.append((ts, op, value))
            versions.sort(key=lambda item: item[0], reverse=True)
        self._entry_count += 1

    def get(self, key: bytes, read_ts: int) -> tuple[OpType, bytes, int] | None:
        """Return newest (op, value, ts) for key with ts <= read_ts, or None."""
        for ts, op, value in self._versions.get(key, ()):
            if ts <= read_ts:
                return (op, value, ts)
        return None

    def scan_visible(
        self,
        read_ts: int,
        start: bytes | None = None,
        end: bytes | None = None,
        prefix: bytes | None = None,
    ) -> dict[bytes, tuple[int, OpType, bytes]]:
        """Return newest visible version per matching key with ts <= read_ts."""
        lower = start
        if prefix is not None:
            lower = prefix if lower is None or prefix > lower else lower
        lo = 0 if lower is None else bisect.bisect_left(self._keys, lower)
        hi = len(self._keys) if end is None else bisect.bisect_left(self._keys, end)
        if prefix is not None:
            for i in range(len(prefix) - 1, -1, -1):
                if prefix[i] < 0xFF:
                    prefix_end = prefix[:i] + bytes((prefix[i] + 1,))
                    hi = min(hi, bisect.bisect_left(self._keys, prefix_end))
                    break
        out: dict[bytes, tuple[int, OpType, bytes]] = {}
        for idx in range(lo, hi):
            key = self._keys[idx]
            if prefix is not None and not key.startswith(prefix):
                continue
            for ts, op, value in self._versions[key]:
                if ts <= read_ts:
                    out[key] = (ts, op, value)
                    break
        return out

    def iter_all(self) -> list[WALEntry]:
        """Return all versioned entries sorted by (key ASC, ts DESC)."""
        out: list[WALEntry] = []
        for key in self._keys:
            for ts, op, value in self._versions[key]:
                out.append(WALEntry(ts=ts, op=op, key=key, value=value))
        return out

    def clear(self) -> None:
        self._versions.clear()
        self._keys.clear()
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
        tx_id = self._next_tx_id
        self._next_tx_id += 1
        read_ts = self._commit_ts
        self._active_snapshots[tx_id] = read_ts
        return tx_id, read_ts

    def finish(self, tx_id: int) -> None:
        """Unregister an active snapshot."""
        self._active_snapshots.pop(tx_id, None)

    def min_active_read_ts(self) -> int | None:
        """Return the oldest active snapshot read_ts, or None if none are active."""
        if not self._active_snapshots:
            return None
        return min(self._active_snapshots.values())

    def find_conflict(self, read_ts: int, write_keys: Iterable[bytes]) -> bytes | None:
        """Return the first conflicting key committed after read_ts, or None."""
        for key in write_keys:
            if self._last_commit_ts.get(key, 0) > read_ts:
                return key
        return None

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
