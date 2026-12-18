"""Immutable Sorted String Table (SSTable) writer, reader, and compaction."""

from __future__ import annotations

import bisect
import os
import struct
import threading
import zlib
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO

from .errors import CorruptionError
from .models import OpType, SSTableMeta, WALEntry

SSTABLE_DIRNAME = "sstables"
MANIFEST_FILENAME = "manifest.json"
SSTABLE_HEADER_MAGIC = b"MKVS"
SSTABLE_FOOTER_MAGIC = b"MKVF"
SSTABLE_VERSION = 1
HEADER_STRUCT = struct.Struct(">4sI")
RECORD_STRUCT = struct.Struct(">IIQB")
INDEX_LEN_STRUCT = struct.Struct(">I")
FOOTER_STRUCT = struct.Struct(">QIQQII4s")


def _compute_file_crc(f: BinaryIO, length: int) -> int:
    crc = 0
    remaining = length
    f.seek(0)
    while remaining > 0:
        chunk = f.read(min(65536, remaining))
        if not chunk:
            raise CorruptionError("Unexpected EOF while verifying SSTable CRC32")
        crc = zlib.crc32(chunk, crc)
        remaining -= len(chunk)
    return crc & 0xFFFFFFFF


def _parse_key_block(block: bytes) -> list[tuple[int, OpType, bytes]]:
    pos = 0
    end = len(block)
    versions: list[tuple[int, OpType, bytes]] = []
    while pos < end:
        if pos + RECORD_STRUCT.size > end:
            raise CorruptionError("Truncated SSTable record header")
        key_len, val_len, ts, raw_op = RECORD_STRUCT.unpack_from(block, pos)
        pos += RECORD_STRUCT.size
        if raw_op not in (OpType.PUT, OpType.DELETE):
            raise CorruptionError(f"Invalid SSTable op: {raw_op}")
        if pos + key_len + val_len > end:
            raise CorruptionError("Truncated SSTable record body")
        pos += key_len
        value = block[pos : pos + val_len]
        pos += val_len
        versions.append((ts, OpType(raw_op), value))
    return versions


def write_sstable(path: Path, table_id: int, entries: Iterable[WALEntry]) -> SSTableMeta:
    """Write versioned entries sorted by (key ASC, ts DESC) to an immutable SSTable."""
    sorted_entries = sorted(entries, key=lambda e: (e.key, -e.ts))
    if not sorted_entries:
        raise ValueError("Cannot write an empty SSTable")

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")

    index_items: list[tuple[bytes, int]] = []
    crc = 0
    offset = 0
    min_ts = sorted_entries[0].ts
    max_ts = sorted_entries[0].ts
    last_key: bytes | None = None

    def _emit(f: BinaryIO, data: bytes) -> None:
        nonlocal crc, offset
        f.write(data)
        crc = zlib.crc32(data, crc)
        offset += len(data)

    try:
        with open(tmp_path, "wb") as f:
            _emit(f, HEADER_STRUCT.pack(SSTABLE_HEADER_MAGIC, SSTABLE_VERSION))
            for entry in sorted_entries:
                if entry.ts < min_ts:
                    min_ts = entry.ts
                if entry.ts > max_ts:
                    max_ts = entry.ts
                if entry.key != last_key:
                    index_items.append((entry.key, offset))
                    last_key = entry.key
                rec = (
                    RECORD_STRUCT.pack(len(entry.key), len(entry.value), entry.ts, int(entry.op))
                    + entry.key
                    + entry.value
                )
                _emit(f, rec)

            index_offset = offset
            for key, key_offset in index_items:
                _emit(f, INDEX_LEN_STRUCT.pack(len(key)) + key + struct.pack(">Q", key_offset))

            footer_prefix = struct.pack(
                ">QIQQI",
                index_offset,
                len(index_items),
                min_ts,
                max_ts,
                len(sorted_entries),
            )
            _emit(f, footer_prefix)
            f.write(struct.pack(">I4s", crc & 0xFFFFFFFF, SSTABLE_FOOTER_MAGIC))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return SSTableMeta(
        table_id=table_id,
        path=path,
        min_key=index_items[0][0],
        max_key=index_items[-1][0],
        min_ts=min_ts,
        max_ts=max_ts,
        entry_count=len(sorted_entries),
    )


class SSTableReader:
    """Read-only handle to an immutable SSTable with binary search lookup."""

    def __init__(
        self,
        meta: SSTableMeta,
        file_obj: BinaryIO,
        keys: list[bytes],
        offsets: list[int],
    ) -> None:
        self.meta = meta
        self._file: BinaryIO | None = file_obj
        self._io_lock = threading.Lock()
        self._keys = keys
        self._offsets = offsets

    @classmethod
    def open(cls, path: Path, table_id: int) -> "SSTableReader":
        """Open and integrity-check an SSTable file, loading its key index."""
        path = Path(path)
        if not path.exists():
            raise CorruptionError(f"Missing SSTable file: {path}")
        f = open(path, "rb")
        try:
            file_size = os.fstat(f.fileno()).st_size
            min_size = HEADER_STRUCT.size + FOOTER_STRUCT.size
            if file_size < min_size:
                raise CorruptionError(f"SSTable file too small: {path}")

            header = f.read(HEADER_STRUCT.size)
            magic, version = HEADER_STRUCT.unpack(header)
            if magic != SSTABLE_HEADER_MAGIC or version != SSTABLE_VERSION:
                raise CorruptionError(f"Invalid SSTable header in {path}")

            f.seek(file_size - FOOTER_STRUCT.size)
            footer = f.read(FOOTER_STRUCT.size)
            (
                index_offset,
                index_count,
                min_ts,
                max_ts,
                entry_count,
                expected_crc,
                footer_magic,
            ) = FOOTER_STRUCT.unpack(footer)
            if footer_magic != SSTABLE_FOOTER_MAGIC:
                raise CorruptionError(f"Invalid SSTable footer magic in {path}")

            footer_start = file_size - FOOTER_STRUCT.size
            if not (HEADER_STRUCT.size <= index_offset <= footer_start):
                raise CorruptionError(f"Invalid SSTable index offset in {path}")
            if index_count == 0 or entry_count == 0:
                raise CorruptionError(f"Empty SSTable metadata in {path}")

            actual_crc = _compute_file_crc(f, file_size - 8)
            if actual_crc != expected_crc:
                raise CorruptionError(f"SSTable CRC32 mismatch in {path}")

            f.seek(index_offset)
            index_blob = f.read(footer_start - index_offset)
            pos = 0
            keys: list[bytes] = []
            offsets: list[int] = []
            for _ in range(index_count):
                if pos + INDEX_LEN_STRUCT.size > len(index_blob):
                    raise CorruptionError(f"Truncated SSTable index key length in {path}")
                (key_len,) = INDEX_LEN_STRUCT.unpack_from(index_blob, pos)
                pos += INDEX_LEN_STRUCT.size
                if pos + key_len + 8 > len(index_blob):
                    raise CorruptionError(f"Truncated SSTable index entry in {path}")
                key = index_blob[pos : pos + key_len]
                pos += key_len
                (key_offset,) = struct.unpack_from(">Q", index_blob, pos)
                pos += 8
                if keys and key <= keys[-1]:
                    raise CorruptionError(f"Unsorted or duplicate key in SSTable index: {path}")
                if not (HEADER_STRUCT.size <= key_offset < index_offset):
                    raise CorruptionError(f"Invalid key offset in SSTable index: {path}")
                if offsets and key_offset <= offsets[-1]:
                    raise CorruptionError(f"Non-monotonic key offset in SSTable index: {path}")
                keys.append(key)
                offsets.append(key_offset)
            if pos != len(index_blob):
                raise CorruptionError(f"Trailing bytes in SSTable index: {path}")
            offsets.append(index_offset)

            meta = SSTableMeta(
                table_id=table_id,
                path=path,
                min_key=keys[0],
                max_key=keys[-1],
                min_ts=min_ts,
                max_ts=max_ts,
                entry_count=entry_count,
            )
            return cls(meta, f, keys, offsets)
        except BaseException:
            f.close()
            raise

    def _read_range(self, start_off: int, end_off: int) -> bytes:
        with self._io_lock:
            if self._file is None:
                raise RuntimeError(f"SSTableReader is closed: {self.meta.path}")
            self._file.seek(start_off)
            return self._file.read(end_off - start_off)

    def get(self, key: bytes, read_ts: int) -> tuple[OpType, bytes, int] | None:
        """Return newest (op, value, ts) for key with ts <= read_ts, or None."""
        if key < self.meta.min_key or key > self.meta.max_key:
            return None
        if read_ts < self.meta.min_ts:
            return None
        idx = bisect.bisect_left(self._keys, key)
        if idx >= len(self._keys) or self._keys[idx] != key:
            return None
        block = self._read_range(self._offsets[idx], self._offsets[idx + 1])
        pos = 0
        end = len(block)
        while pos < end:
            key_len, val_len, ts, raw_op = RECORD_STRUCT.unpack_from(block, pos)
            pos += RECORD_STRUCT.size + key_len
            if ts <= read_ts:
                value = block[pos : pos + val_len]
                return (OpType(raw_op), value, ts)
            pos += val_len
        return None

    def scan_versions(
        self,
        start: bytes | None = None,
        end: bytes | None = None,
        prefix: bytes | None = None,
        read_ts: int | None = None,
    ) -> list[tuple[bytes, int, OpType, bytes]]:
        """Return matching versioned entries sorted by (key ASC, ts DESC)."""
        if read_ts is not None and read_ts < self.meta.min_ts:
            return []
        if end is not None and self.meta.min_key >= end:
            return []
        if start is not None and self.meta.max_key < start:
            return []

        lower: bytes | None = start
        if prefix is not None:
            lower = prefix if lower is None or prefix > lower else lower

        lo = 0 if lower is None else bisect.bisect_left(self._keys, lower)
        if lo >= len(self._keys):
            return []

        hi = len(self._keys) if end is None else bisect.bisect_left(self._keys, end)
        if prefix is not None:
            prefix_len = len(prefix)
            # Find exclusive upper bound for prefix when possible
            for i in range(prefix_len - 1, -1, -1):
                if prefix[i] < 0xFF:
                    prefix_end = prefix[:i] + bytes((prefix[i] + 1,))
                    hi = min(hi, bisect.bisect_left(self._keys, prefix_end))
                    break
        if hi <= lo:
            return []

        data = self._read_range(self._offsets[lo], self._offsets[hi])
        base_off = self._offsets[lo]
        out: list[tuple[bytes, int, OpType, bytes]] = []
        for idx in range(lo, hi):
            key = self._keys[idx]
            if prefix is not None and not key.startswith(prefix):
                continue
            pos = self._offsets[idx] - base_off
            block_end = self._offsets[idx + 1] - base_off
            while pos < block_end:
                key_len, val_len, ts, raw_op = RECORD_STRUCT.unpack_from(data, pos)
                pos += RECORD_STRUCT.size + key_len
                if read_ts is None or ts <= read_ts:
                    value = data[pos : pos + val_len]
                    out.append((key, ts, OpType(raw_op), value))
                    if read_ts is not None:
                        break
                pos += val_len
        return out

    def iter_all(self) -> list[WALEntry]:
        """Return all versioned entries stored in this SSTable."""
        data = self._read_range(self._offsets[0], self._offsets[-1])
        base_off = self._offsets[0]
        out: list[WALEntry] = []
        for idx, key in enumerate(self._keys):
            start_off = self._offsets[idx] - base_off
            end_off = self._offsets[idx + 1] - base_off
            for ts, op, value in _parse_key_block(data[start_off:end_off]):
                out.append(WALEntry(ts=ts, op=op, key=key, value=value))
        return out

    def close(self) -> None:
        """Close the underlying file handle."""
        with self._io_lock:
            if self._file is not None:
                self._file.close()
                self._file = None


def compact_entries(
    entries: Iterable[WALEntry],
    min_active_ts: int | None,
    *,
    drop_bottom_tombstones: bool = True,
) -> list[WALEntry]:
    """Filter/merge versioned entries respecting active MVCC snapshots."""
    by_key: dict[bytes, dict[int, WALEntry]] = {}
    for entry in entries:
        by_key.setdefault(entry.key, {})[entry.ts] = entry

    result: list[WALEntry] = []
    for key in sorted(by_key):
        versions = sorted(by_key[key].values(), key=lambda e: e.ts, reverse=True)
        if not versions:
            continue
        if min_active_ts is None:
            newest = versions[0]
            if not (drop_bottom_tombstones and newest.op == OpType.DELETE):
                result.append(newest)
            continue

        kept: list[WALEntry] = []
        snapshot_kept = False
        for entry in versions:
            if entry.ts > min_active_ts:
                kept.append(entry)
            elif not snapshot_kept:
                snapshot_kept = True
                if not (drop_bottom_tombstones and entry.op == OpType.DELETE):
                    kept.append(entry)
                break
        result.extend(kept)
    return result
