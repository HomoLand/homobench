"""Frozen data models for MiniKVEngine."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path


class OpType(IntEnum):
    """Mutation operation type stored in WAL, memtable, and SSTables."""

    PUT = 1
    DELETE = 2


@dataclass(frozen=True, slots=True)
class WALEntry:
    """A single versioned mutation record."""

    ts: int
    op: OpType
    key: bytes
    value: bytes = b""


@dataclass(frozen=True, slots=True)
class SSTableMeta:
    """Metadata describing an immutable SSTable file on disk."""

    table_id: int
    path: Path
    min_key: bytes
    max_key: bytes
    min_ts: int
    max_ts: int
    entry_count: int
