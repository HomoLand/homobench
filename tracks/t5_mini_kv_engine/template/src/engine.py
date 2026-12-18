"""Embedded LSM-Tree + WAL + MVCC transactional key-value engine."""

from __future__ import annotations

from pathlib import Path

from .errors import KVError
from .models import OpType
from .mvcc import MemTable, TransactionManager


class Transaction:
    """Snapshot-isolated MVCC read/write transaction."""

    def __init__(self, engine: "MiniKVEngine", tx_id: int, read_ts: int) -> None:
        self._engine = engine
        self._tx_id = tx_id
        self.read_ts = read_ts
        self._write_set: dict[bytes, tuple[OpType, bytes]] = {}
        self._closed = False

    def __enter__(self) -> "Transaction":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._closed:
            self.abort()

    def get(self, key: bytes) -> bytes | None:
        """Read key at this transaction's snapshot overlaid with local writes."""
        if key in self._write_set:
            op, value = self._write_set[key]
            return value if op == OpType.PUT else None
        return self._engine.get(key)

    def put(self, key: bytes, value: bytes) -> None:
        """Buffer a PUT mutation inside this transaction."""
        self._write_set[key] = (OpType.PUT, value)

    def delete(self, key: bytes) -> None:
        """Buffer a DELETE tombstone inside this transaction."""
        self._write_set[key] = (OpType.DELETE, b"")

    def scan(
        self,
        start: bytes | None = None,
        end: bytes | None = None,
        prefix: bytes | None = None,
    ) -> list[tuple[bytes, bytes]]:
        """Range-scan live keys visible to this transaction."""
        raise NotImplementedError("TODO: implement Transaction.scan")

    def commit(self) -> int:
        """Atomically validate conflicts, persist WAL frame, and publish writes."""
        raise NotImplementedError("TODO: implement Transaction.commit")

    def abort(self) -> None:
        """Discard buffered writes and release the snapshot."""
        self._write_set.clear()
        self._closed = True


class MiniKVEngine:
    """Embedded key-value engine backed by WAL, memtable, and immutable SSTables."""

    def __init__(
        self,
        data_dir: Path | str,
        memtable_limit: int = 64,
        *,
        sync: bool = True,
    ) -> None:
        if memtable_limit < 1:
            raise ValueError("memtable_limit must be >= 1")
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.memtable_limit = memtable_limit
        self.sync = sync
        self._closed = False
        self._memtable = MemTable()
        self._tx_mgr = TransactionManager()
        self._sstables: list = []

    def __enter__(self) -> "MiniKVEngine":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def sstable_count(self) -> int:
        """Return the number of active SSTables."""
        return len(self._sstables)

    def _ensure_open(self) -> None:
        if self._closed:
            raise KVError("MiniKVEngine is closed")

    def put(self, key: bytes, value: bytes) -> None:
        """Store key -> value durably."""
        self._ensure_open()
        ts = self._tx_mgr.next_commit_ts()
        self._memtable.put(key, ts, OpType.PUT, value)
        self._tx_mgr.record_commit(ts, (key,))

    def get(self, key: bytes) -> bytes | None:
        """Return the latest live value for key, or None if missing/deleted."""
        self._ensure_open()
        found = self._memtable.get(key, self._tx_mgr.commit_ts)
        if found is None:
            return None
        op, value, _ts = found
        return value if op == OpType.PUT else None

    def delete(self, key: bytes) -> None:
        """Delete key by recording a tombstone."""
        self._ensure_open()
        ts = self._tx_mgr.next_commit_ts()
        self._memtable.put(key, ts, OpType.DELETE, b"")
        self._tx_mgr.record_commit(ts, (key,))

    def scan(
        self,
        start: bytes | None = None,
        end: bytes | None = None,
        prefix: bytes | None = None,
    ) -> list[tuple[bytes, bytes]]:
        """Return sorted (key, value) pairs for live keys matching all filters."""
        self._ensure_open()
        latest: dict[bytes, tuple[int, OpType, bytes]] = {}
        for entry in self._memtable.iter_all():
            if entry.key in latest:
                continue
            latest[entry.key] = (entry.ts, entry.op, entry.value)
        result: list[tuple[bytes, bytes]] = []
        for key in sorted(latest):
            _ts, op, value = latest[key]
            if op != OpType.PUT:
                continue
            if start is not None and key < start:
                continue
            if end is not None and key >= end:
                continue
            if prefix is not None and not key.startswith(prefix):
                continue
            result.append((key, value))
        return result

    def begin(self) -> Transaction:
        """Begin a new MVCC snapshot-isolated transaction."""
        self._ensure_open()
        raise NotImplementedError("TODO: implement MiniKVEngine.begin")

    def flush(self) -> None:
        """Flush the active memtable to an immutable SSTable and truncate WAL."""
        self._ensure_open()
        raise NotImplementedError("TODO: implement MiniKVEngine.flush")

    def compact(self) -> None:
        """Compact active SSTables while preserving versions needed by open snapshots."""
        self._ensure_open()
        raise NotImplementedError("TODO: implement MiniKVEngine.compact")

    def close(self) -> None:
        """Close the engine and release open file handles (idempotent)."""
        self._closed = True
