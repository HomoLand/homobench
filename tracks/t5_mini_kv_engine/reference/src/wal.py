"""CRC32-framed append-only Write-Ahead Log (WAL).

Binary frame layout (one frame = one atomic commit batch):
    Header (`HEADER_STRUCT = ">4sII"`, 12 bytes):
        magic       4B  b"MKVW"
        payload_len 4B  uint32 BE
        crc32       4B  uint32 BE (zlib.crc32(payload) & 0xFFFFFFFF)
    Payload (payload_len bytes):
        commit_ts   8B  uint64 BE
        entry_count 4B  uint32 BE
        repeated entry_count times:
            op      1B  uint8 (1=PUT, 2=DELETE)
            key_len 4B  uint32 BE
            val_len 4B  uint32 BE
            key     key_len bytes
            value   val_len bytes
"""

from __future__ import annotations

import os
import struct
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO

from .errors import CorruptionError
from .models import OpType, WALEntry

WAL_FILENAME = "wal.log"
WAL_MAGIC = b"MKVW"
HEADER_STRUCT = struct.Struct(">4sII")
BATCH_HEADER_STRUCT = struct.Struct(">QI")
ENTRY_HEADER_STRUCT = struct.Struct(">BII")


def encode_batch(ts: int, entries: Sequence[WALEntry]) -> bytes:
    """Encode a commit batch into a single CRC32-protected WAL frame."""
    parts = [BATCH_HEADER_STRUCT.pack(ts, len(entries))]
    for entry in entries:
        op_val = int(entry.op)
        if op_val not in (OpType.PUT, OpType.DELETE):
            raise ValueError(f"Unsupported WAL op: {entry.op!r}")
        parts.append(ENTRY_HEADER_STRUCT.pack(op_val, len(entry.key), len(entry.value)))
        parts.append(entry.key)
        parts.append(entry.value)
    payload = b"".join(parts)
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    return HEADER_STRUCT.pack(WAL_MAGIC, len(payload), crc) + payload


def _decode_batch(payload: bytes, offset: int) -> tuple[int, list[WALEntry]]:
    if len(payload) < BATCH_HEADER_STRUCT.size:
        raise CorruptionError(f"Truncated WAL batch header at offset {offset}")
    commit_ts, entry_count = BATCH_HEADER_STRUCT.unpack_from(payload, 0)
    pos = BATCH_HEADER_STRUCT.size
    entries: list[WALEntry] = []
    for _ in range(entry_count):
        if pos + ENTRY_HEADER_STRUCT.size > len(payload):
            raise CorruptionError(f"Truncated WAL entry header at offset {offset}")
        raw_op, key_len, val_len = ENTRY_HEADER_STRUCT.unpack_from(payload, pos)
        pos += ENTRY_HEADER_STRUCT.size
        if raw_op not in (OpType.PUT, OpType.DELETE):
            raise CorruptionError(f"Invalid WAL op {raw_op} at offset {offset}")
        if pos + key_len + val_len > len(payload):
            raise CorruptionError(f"Truncated WAL entry payload at offset {offset}")
        key = payload[pos : pos + key_len]
        pos += key_len
        value = payload[pos : pos + val_len]
        pos += val_len
        entries.append(WALEntry(ts=commit_ts, op=OpType(raw_op), key=key, value=value))
    if pos != len(payload):
        raise CorruptionError(f"Trailing bytes in WAL batch payload at offset {offset}")
    return commit_ts, entries


class WriteAheadLog:
    """Append-only binary WAL with torn-tail recovery and CRC32 checks."""

    def __init__(self, path: Path, *, sync: bool = True) -> None:
        self.path = Path(path)
        self.sync = sync
        self._file: BinaryIO | None = None

    def open(self) -> None:
        """Open the WAL file for append/read operations."""
        if self._file is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = "r+b" if self.path.exists() else "w+b"
        self._file = open(self.path, mode)

    def _require_file(self) -> BinaryIO:
        if self._file is None:
            raise RuntimeError("WAL is not open")
        return self._file

    def _sync_file(self, f: BinaryIO) -> None:
        f.flush()
        if self.sync:
            os.fsync(f.fileno())

    def recover(self) -> list[tuple[int, list[WALEntry]]]:
        """Recover all intact commit batches, truncating any torn tail frame.

        Raises CorruptionError on invalid magic or corrupted complete frames.
        """
        f = self._require_file()
        batches: list[tuple[int, list[WALEntry]]] = []
        file_size = os.fstat(f.fileno()).st_size
        offset = 0
        truncated = False
        f.seek(0)
        try:
            while offset < file_size:
                remaining = file_size - offset
                if remaining < HEADER_STRUCT.size:
                    truncated = True
                    break
                header = f.read(HEADER_STRUCT.size)
                magic, payload_len, expected_crc = HEADER_STRUCT.unpack(header)
                if magic != WAL_MAGIC:
                    raise CorruptionError(f"Invalid WAL frame magic at offset {offset}")
                if payload_len > file_size - (offset + HEADER_STRUCT.size):
                    truncated = True
                    break
                payload = f.read(payload_len)
                actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
                if actual_crc != expected_crc:
                    raise CorruptionError(
                        f"WAL CRC32 mismatch at offset {offset}: "
                        f"expected {expected_crc:#010x}, got {actual_crc:#010x}"
                    )
                batches.append(_decode_batch(payload, offset))
                offset += HEADER_STRUCT.size + payload_len
        except BaseException:
            self.close()
            raise

        if truncated:
            f.seek(offset)
            f.truncate(offset)
            self._sync_file(f)
        else:
            f.seek(offset)
        return batches

    def append_batch(self, ts: int, entries: Sequence[WALEntry]) -> None:
        """Persist one atomic commit batch as a single framed record."""
        f = self._require_file()
        frame = encode_batch(ts, entries)
        f.write(frame)
        self._sync_file(f)

    def truncate(self) -> None:
        """Truncate the WAL after memtable data has been durably flushed."""
        f = self._require_file()
        f.seek(0)
        f.truncate(0)
        self._sync_file(f)

    def close(self) -> None:
        """Close the underlying file handle (idempotent)."""
        if self._file is not None:
            self._file.close()
            self._file = None
