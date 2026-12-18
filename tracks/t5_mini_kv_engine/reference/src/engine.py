"""Embedded LSM-Tree + WAL + MVCC transactional key-value engine."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .errors import ConflictError, CorruptionError, KVError, TransactionClosedError
from .models import OpType, WALEntry
from .mvcc import MemTable, TransactionManager
from .sstable import (
    MANIFEST_FILENAME,
    SSTABLE_DIRNAME,
    SSTableReader,
    compact_entries,
    write_sstable,
)
from .wal import WAL_FILENAME, WriteAheadLog


class _SSTableHandle:
    """Reference-counted wrapper so compaction never unlinks files in active use."""

    def __init__(self, reader: SSTableReader) -> None:
        self.reader = reader
        self._lock = threading.Lock()
        self._refs = 1
        self._retired = False

    def acquire(self) -> bool:
        with self._lock:
            if self._retired:
                return False
            self._refs += 1
            return True

    def release(self, *, unlink: bool = False) -> None:
        should_close = False
        should_unlink = False
        with self._lock:
            self._refs -= 1
            if self._refs == 0:
                should_close = True
                should_unlink = self._retired and unlink
        if should_close:
            self.reader.close()
            if should_unlink:
                try:
                    self.reader.meta.path.unlink()
                except FileNotFoundError:
                    pass

    def retire_and_release(self) -> None:
        with self._lock:
            self._retired = True
        self.release(unlink=True)


def _matches_filters(
    key: bytes,
    start: bytes | None,
    end: bytes | None,
    prefix: bytes | None,
) -> bool:
    if start is not None and key < start:
        return False
    if end is not None and key >= end:
        return False
    if prefix is not None and not key.startswith(prefix):
        return False
    return True


class Transaction:
    """Snapshot-isolated MVCC read/write transaction."""

    def __init__(self, engine: "MiniKVEngine", tx_id: int, read_ts: int) -> None:
        self._engine = engine
        self._tx_id = tx_id
        self.read_ts = read_ts
        self._write_set: dict[bytes, tuple[OpType, bytes]] = {}
        self._closed = False
        self._lock = threading.Lock()

    def __enter__(self) -> "Transaction":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._closed:
            self.abort()

    def _ensure_open(self) -> None:
        if self._closed:
            raise TransactionClosedError("Transaction is already closed")

    def get(self, key: bytes) -> bytes | None:
        """Read key at this transaction's snapshot overlaid with local writes."""
        with self._lock:
            self._ensure_open()
            if key in self._write_set:
                op, value = self._write_set[key]
                return value if op == OpType.PUT else None
            return self._engine._get_at_ts(key, self.read_ts)

    def put(self, key: bytes, value: bytes) -> None:
        """Buffer a PUT mutation inside this transaction."""
        with self._lock:
            self._ensure_open()
            self._engine._ensure_open()
            self._write_set[key] = (OpType.PUT, value)

    def delete(self, key: bytes) -> None:
        """Buffer a DELETE tombstone inside this transaction."""
        with self._lock:
            self._ensure_open()
            self._engine._ensure_open()
            self._write_set[key] = (OpType.DELETE, b"")

    def scan(
        self,
        start: bytes | None = None,
        end: bytes | None = None,
        prefix: bytes | None = None,
    ) -> list[tuple[bytes, bytes]]:
        """Range-scan live keys visible to this transaction."""
        with self._lock:
            self._ensure_open()
            base = self._engine._scan_at_ts(self.read_ts, start=start, end=end, prefix=prefix)
            merged: dict[bytes, bytes] = dict(base)
            for key, (op, value) in self._write_set.items():
                if not _matches_filters(key, start, end, prefix):
                    continue
                if op == OpType.PUT:
                    merged[key] = value
                else:
                    merged.pop(key, None)
            return sorted(merged.items(), key=lambda item: item[0])

    def commit(self) -> int:
        """Atomically validate conflicts, persist WAL frame, and publish writes."""
        with self._lock:
            self._ensure_open()
            write_set = self._write_set
            self._write_set = {}
            self._closed = True
            return self._engine._commit_tx(self._tx_id, self.read_ts, write_set)

    def abort(self) -> None:
        """Discard buffered writes and release the snapshot."""
        with self._lock:
            self._ensure_open()
            self._write_set.clear()
            self._closed = True
            self._engine._abort_tx(self._tx_id)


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
        self.sstable_dir = self.data_dir / SSTABLE_DIRNAME
        self.sstable_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.data_dir / MANIFEST_FILENAME
        self.memtable_limit = memtable_limit
        self.sync = sync

        self._state_lock = threading.RLock()
        self._bg_lock = threading.Lock()
        self._closed = False
        self._handles: list[_SSTableHandle] = []
        self._next_table_id = 1
        self._flushed_max_ts = 0
        self._memtable = MemTable()
        self._tx_mgr = TransactionManager(0)
        self._wal = WriteAheadLog(self.data_dir / WAL_FILENAME, sync=sync)

        try:
            self._load_manifest_and_sstables()
            self._wal.open()
            self._recover_wal()
        except BaseException:
            self._cleanup_handles()
            self._wal.close()
            raise

    def __enter__(self) -> "MiniKVEngine":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def sstable_count(self) -> int:
        """Return the number of active SSTables."""
        with self._state_lock:
            return len(self._handles)

    def _ensure_open(self) -> None:
        if self._closed:
            raise KVError("MiniKVEngine is closed")

    def _cleanup_handles(self) -> None:
        for handle in self._handles:
            handle.release(unlink=False)
        self._handles.clear()

    def _sstable_path(self, table_id: int) -> Path:
        return self.sstable_dir / f"sst_{table_id:06d}.sst"

    def _write_manifest(self, handles: list[_SSTableHandle]) -> None:
        payload = {
            "next_table_id": self._next_table_id,
            "flushed_max_ts": self._flushed_max_ts,
            "sstables": [
                {"table_id": h.reader.meta.table_id, "filename": h.reader.meta.path.name}
                for h in handles
            ],
        }
        tmp_path = self.manifest_path.with_suffix(".json.tmp")
        data = json.dumps(payload, indent=2).encode("utf-8")
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            if self.sync:
                os.fsync(f.fileno())
        os.replace(tmp_path, self.manifest_path)

    def _load_manifest_and_sstables(self) -> None:
        if not self.manifest_path.exists():
            return
        try:
            raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            self._next_table_id = int(raw["next_table_id"])
            self._flushed_max_ts = int(raw["flushed_max_ts"])
            table_specs = list(raw["sstables"])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise CorruptionError(f"Corrupted manifest file: {self.manifest_path}") from exc

        self._tx_mgr = TransactionManager(self._flushed_max_ts)
        loaded: list[_SSTableHandle] = []
        try:
            for spec in table_specs:
                table_id = int(spec["table_id"])
                filename = str(spec["filename"])
                reader = SSTableReader.open(self.sstable_dir / filename, table_id)
                loaded.append(_SSTableHandle(reader))
                for entry in reader.iter_all():
                    self._tx_mgr.record_commit(entry.ts, (entry.key,))
        except BaseException:
            for h in loaded:
                h.release(unlink=False)
            raise
        self._handles = loaded

    def _recover_wal(self) -> None:
        for commit_ts, entries in self._wal.recover():
            if commit_ts <= self._flushed_max_ts:
                continue
            keys: list[bytes] = []
            for entry in entries:
                self._memtable.put(entry.key, commit_ts, entry.op, entry.value)
                keys.append(entry.key)
            self._tx_mgr.record_commit(commit_ts, keys)

    def _get_at_ts(self, key: bytes, read_ts: int | None) -> bytes | None:
        with self._state_lock:
            self._ensure_open()
            effective_ts = self._tx_mgr.commit_ts if read_ts is None else read_ts
            mem_hit = self._memtable.get(key, effective_ts)
            if mem_hit is not None:
                op, value, _ts = mem_hit
                return value if op == OpType.PUT else None
            handles: list[_SSTableHandle] = []
            for h in self._handles:
                if h.acquire():
                    handles.append(h)

        best_ts = -1
        best_op: OpType | None = None
        best_val = b""
        try:
            for handle in reversed(handles):
                hit = handle.reader.get(key, effective_ts)
                if hit is not None:
                    op, value, ts = hit
                    if ts > best_ts:
                        best_ts = ts
                        best_op = op
                        best_val = value
                        # SSTables are appended in strictly increasing ts order.
                        break
        finally:
            for handle in handles:
                handle.release(unlink=True)

        if best_op == OpType.PUT:
            return best_val
        return None

    def _scan_at_ts(
        self,
        read_ts: int | None,
        start: bytes | None = None,
        end: bytes | None = None,
        prefix: bytes | None = None,
    ) -> list[tuple[bytes, bytes]]:
        with self._state_lock:
            self._ensure_open()
            effective_ts = self._tx_mgr.commit_ts if read_ts is None else read_ts
            merged = self._memtable.scan_visible(
                effective_ts, start=start, end=end, prefix=prefix
            )
            handles: list[_SSTableHandle] = []
            for h in self._handles:
                if h.acquire():
                    handles.append(h)

        try:
            for handle in reversed(handles):
                rows = handle.reader.scan_versions(
                    start=start, end=end, prefix=prefix, read_ts=effective_ts
                )
                for key, ts, op, value in rows:
                    prev = merged.get(key)
                    if prev is None or ts > prev[0]:
                        merged[key] = (ts, op, value)
        finally:
            for handle in handles:
                handle.release(unlink=True)

        return [
            (key, merged[key][2])
            for key in sorted(merged)
            if merged[key][1] == OpType.PUT
        ]

    def _apply_write_batch_locked(self, entries: list[WALEntry]) -> int:
        commit_ts = self._tx_mgr.next_commit_ts()
        # Roll back commit_ts if WAL write fails so state stays unchanged.
        stamped = [WALEntry(ts=commit_ts, op=e.op, key=e.key, value=e.value) for e in entries]
        try:
            self._wal.append_batch(commit_ts, stamped)
        except BaseException:
            self._tx_mgr._commit_ts -= 1
            raise
        keys: list[bytes] = []
        for entry in stamped:
            self._memtable.put(entry.key, commit_ts, entry.op, entry.value)
            keys.append(entry.key)
        self._tx_mgr.record_commit(commit_ts, keys)
        if self._memtable.entry_count >= self.memtable_limit:
            self._flush_locked()
        return commit_ts

    def _flush_locked(self) -> None:
        entries = self._memtable.iter_all()
        if not entries:
            return
        table_id = self._next_table_id
        path = self._sstable_path(table_id)
        meta = write_sstable(path, table_id, entries)
        reader = SSTableReader.open(path, table_id)
        new_handle = _SSTableHandle(reader)
        new_handles = [*self._handles, new_handle]
        old_next = self._next_table_id
        old_flushed = self._flushed_max_ts
        self._next_table_id = table_id + 1
        self._flushed_max_ts = max(self._flushed_max_ts, meta.max_ts)
        try:
            self._write_manifest(new_handles)
        except BaseException:
            self._next_table_id = old_next
            self._flushed_max_ts = old_flushed
            new_handle.retire_and_release()
            raise
        self._handles = new_handles
        self._memtable.clear()
        self._wal.truncate()

    def put(self, key: bytes, value: bytes) -> None:
        """Store key -> value durably."""
        with self._state_lock:
            self._ensure_open()
            self._apply_write_batch_locked([WALEntry(ts=0, op=OpType.PUT, key=key, value=value)])

    def get(self, key: bytes) -> bytes | None:
        """Return the latest live value for key, or None if missing/deleted."""
        return self._get_at_ts(key, None)

    def delete(self, key: bytes) -> None:
        """Delete key durably by recording a tombstone."""
        with self._state_lock:
            self._ensure_open()
            self._apply_write_batch_locked([WALEntry(ts=0, op=OpType.DELETE, key=key, value=b"")])

    def scan(
        self,
        start: bytes | None = None,
        end: bytes | None = None,
        prefix: bytes | None = None,
    ) -> list[tuple[bytes, bytes]]:
        """Return sorted (key, value) pairs for live keys matching all filters."""
        return self._scan_at_ts(None, start=start, end=end, prefix=prefix)

    def begin(self) -> Transaction:
        """Begin a new MVCC snapshot-isolated transaction."""
        with self._state_lock:
            self._ensure_open()
            tx_id, read_ts = self._tx_mgr.begin()
            return Transaction(self, tx_id, read_ts)

    def _commit_tx(
        self,
        tx_id: int,
        read_ts: int,
        write_set: dict[bytes, tuple[OpType, bytes]],
    ) -> int:
        with self._state_lock:
            try:
                self._ensure_open()
                if not write_set:
                    return read_ts
                conflict_key = self._tx_mgr.find_conflict(read_ts, write_set.keys())
                if conflict_key is not None:
                    raise ConflictError(f"Write-write conflict on key {conflict_key!r}")
                entries = [
                    WALEntry(ts=0, op=op, key=key, value=value)
                    for key, (op, value) in write_set.items()
                ]
                return self._apply_write_batch_locked(entries)
            finally:
                self._tx_mgr.finish(tx_id)

    def _abort_tx(self, tx_id: int) -> None:
        with self._state_lock:
            self._tx_mgr.finish(tx_id)

    def flush(self) -> None:
        """Flush the active memtable to an immutable SSTable and truncate WAL."""
        with self._bg_lock:
            with self._state_lock:
                self._ensure_open()
                self._flush_locked()

    def compact(self) -> None:
        """Compact active SSTables while preserving versions needed by open snapshots."""
        with self._bg_lock:
            with self._state_lock:
                self._ensure_open()
                if not self._handles:
                    return
                min_active_ts = self._tx_mgr.min_active_read_ts()
                old_handles = list(self._handles)
                for h in old_handles:
                    if not h.acquire():
                        raise KVError("SSTable handle retired unexpectedly")
                new_table_id = self._next_table_id
                self._next_table_id += 1

            new_handle: _SSTableHandle | None = None
            try:
                all_entries: list[WALEntry] = []
                for h in old_handles:
                    all_entries.extend(h.reader.iter_all())

                compacted = compact_entries(
                    all_entries,
                    min_active_ts,
                    drop_bottom_tombstones=True,
                )

                if compacted:
                    new_path = self._sstable_path(new_table_id)
                    write_sstable(new_path, new_table_id, compacted)
                    reader = SSTableReader.open(new_path, new_table_id)
                    new_handle = _SSTableHandle(reader)
            except BaseException:
                if new_handle is not None:
                    new_handle.retire_and_release()
                raise
            finally:
                for h in old_handles:
                    h.release(unlink=True)

            old_ids = {id(h) for h in old_handles}
            with self._state_lock:
                self._ensure_open()
                newer_handles = [h for h in self._handles if id(h) not in old_ids]
                updated_handles = (
                    [new_handle, *newer_handles] if new_handle is not None else newer_handles
                )
                try:
                    self._write_manifest(updated_handles)
                except BaseException:
                    if new_handle is not None:
                        new_handle.retire_and_release()
                    raise
                self._handles = updated_handles

            for h in old_handles:
                h.retire_and_release()

    def close(self) -> None:
        """Close the engine and release open file handles (idempotent)."""
        with self._bg_lock:
            with self._state_lock:
                if self._closed:
                    return
                self._closed = True
                handles = list(self._handles)
                self._handles.clear()
                self._wal.close()
        for h in handles:
            h.release(unlink=False)
