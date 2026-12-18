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

import struct
from collections.abc import Sequence
from pathlib import Path

from .models import WALEntry

WAL_FILENAME = "wal.log"
WAL_MAGIC = b"MKVW"
HEADER_STRUCT = struct.Struct(">4sII")
BATCH_HEADER_STRUCT = struct.Struct(">QI")
ENTRY_HEADER_STRUCT = struct.Struct(">BII")


def encode_batch(ts: int, entries: Sequence[WALEntry]) -> bytes:
    """Encode a commit batch into a single CRC32-protected WAL frame."""
    raise NotImplementedError("TODO: implement WAL batch encoding")


class WriteAheadLog:
    """Append-only binary WAL with torn-tail recovery and CRC32 checks."""

    def __init__(self, path: Path, *, sync: bool = True) -> None:
        self.path = Path(path)
        self.sync = sync
        self._file = None

    def open(self) -> None:
        """Open the WAL file for append/read operations."""
        raise NotImplementedError("TODO: implement WriteAheadLog.open")

    def recover(self) -> list[tuple[int, list[WALEntry]]]:
        """Recover all intact commit batches, truncating any torn tail frame.

        Raises CorruptionError on invalid magic or corrupted complete frames.
        """
        raise NotImplementedError("TODO: implement WriteAheadLog.recover")

    def append_batch(self, ts: int, entries: Sequence[WALEntry]) -> None:
        """Persist one atomic commit batch as a single framed record."""
        raise NotImplementedError("TODO: implement WriteAheadLog.append_batch")

    def truncate(self) -> None:
        """Truncate the WAL after memtable data has been durably flushed."""
        raise NotImplementedError("TODO: implement WriteAheadLog.truncate")

    def close(self) -> None:
        """Close the underlying file handle (idempotent)."""
        if self._file is not None:
            self._file.close()
            self._file = None
