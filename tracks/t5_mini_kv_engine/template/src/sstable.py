"""Immutable Sorted String Table (SSTable) writer, reader, and compaction."""

from __future__ import annotations

import struct
from collections.abc import Iterable
from pathlib import Path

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


def write_sstable(path: Path, table_id: int, entries: Iterable[WALEntry]) -> SSTableMeta:
    """Write versioned entries sorted by (key ASC, ts DESC) to an immutable SSTable."""
    raise NotImplementedError("TODO: implement write_sstable")


class SSTableReader:
    """Read-only handle to an immutable SSTable with binary search lookup."""

    def __init__(self, meta: SSTableMeta) -> None:
        self.meta = meta

    @classmethod
    def open(cls, path: Path, table_id: int) -> "SSTableReader":
        """Open and integrity-check an SSTable file, loading its key index."""
        raise NotImplementedError("TODO: implement SSTableReader.open")

    def get(self, key: bytes, read_ts: int) -> tuple[OpType, bytes, int] | None:
        """Return newest (op, value, ts) for key with ts <= read_ts, or None."""
        raise NotImplementedError("TODO: implement SSTableReader.get")

    def scan_versions(
        self,
        start: bytes | None = None,
        end: bytes | None = None,
        prefix: bytes | None = None,
        read_ts: int | None = None,
    ) -> list[tuple[bytes, int, OpType, bytes]]:
        """Return matching versioned entries sorted by (key ASC, ts DESC)."""
        raise NotImplementedError("TODO: implement SSTableReader.scan_versions")

    def iter_all(self) -> list[WALEntry]:
        """Return all versioned entries stored in this SSTable."""
        raise NotImplementedError("TODO: implement SSTableReader.iter_all")

    def close(self) -> None:
        """Close the underlying file handle."""


def compact_entries(
    entries: Iterable[WALEntry],
    min_active_ts: int | None,
    *,
    drop_bottom_tombstones: bool = True,
) -> list[WALEntry]:
    """Filter/merge versioned entries respecting active MVCC snapshots."""
    raise NotImplementedError("TODO: implement compact_entries")
