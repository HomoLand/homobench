"""In-memory record store with copy-on-write keyset pagination."""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
import threading

from cursor import CursorCodec, KeysetCursor


@dataclass(frozen=True)
class Record:
    created_at: int
    item_id: str
    payload: str


@dataclass(frozen=True)
class Page:
    items: tuple[Record, ...]
    next_cursor: str | None


@dataclass(frozen=True)
class _Snapshot:
    version: int
    records: tuple[Record, ...]
    keys: tuple[tuple[int, str], ...]


class RecordStore:
    """Thread-safe ordered store supporting signed keyset pagination."""

    def __init__(
        self,
        codec: CursorCodec,
        *,
        max_limit: int = 100,
        max_cache_size: int = 256,
    ) -> None:
        if max_limit < 1:
            raise ValueError("max_limit must be >= 1")
        if max_cache_size < 0:
            raise ValueError("max_cache_size must be >= 0")
        self._codec = codec
        self._max_limit = max_limit
        self._max_cache_size = max_cache_size
        self._lock = threading.Lock()
        self._ids: set[str] = set()
        self._snapshot = _Snapshot(version=0, records=(), keys=())
        self._page_cache: OrderedDict[tuple[str | None, int], Page] = OrderedDict()

    def add(self, record: Record) -> None:
        """Insert a record with a unique item_id and publish a new snapshot."""
        if not isinstance(record.created_at, int) or isinstance(record.created_at, bool):
            raise ValueError("created_at must be an int")
        if not isinstance(record.item_id, str) or not record.item_id:
            raise ValueError("item_id must be a non-empty string")
        sort_key = (record.created_at, record.item_id)
        with self._lock:
            if record.item_id in self._ids:
                raise ValueError(f"duplicate item_id: {record.item_id}")
            current = self._snapshot
            pos = bisect_right(current.keys, sort_key)
            new_records = current.records[:pos] + (record,) + current.records[pos:]
            new_keys = current.keys[:pos] + (sort_key,) + current.keys[pos:]
            self._ids.add(record.item_id)
            self._snapshot = _Snapshot(
                version=current.version + 1,
                records=new_records,
                keys=new_keys,
            )
            self._page_cache.clear()

    def list_page(self, limit: int, cursor: str | None = None) -> Page:
        """Return up to limit records strictly after the signed keyset cursor."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= self._max_limit):
            raise ValueError(f"limit must be an int in [1, {self._max_limit}]")

        decoded = self._codec.decode(cursor) if cursor is not None else None
        cache_key = (cursor, limit)

        with self._lock:
            if self._max_cache_size > 0:
                cached = self._page_cache.get(cache_key)
                if cached is not None:
                    self._page_cache.move_to_end(cache_key)
                    return cached
            snapshot = self._snapshot

        # Binary search and slicing run against the immutable snapshot tuple.
        if decoded is None:
            start = 0
        else:
            start = bisect_right(snapshot.keys, (decoded.created_at, decoded.item_id))

        window = snapshot.records[start : start + limit + 1]
        has_more = len(window) > limit
        items = window[:limit]
        next_cursor = (
            self._codec.encode(KeysetCursor(created_at=items[-1].created_at, item_id=items[-1].item_id))
            if has_more
            else None
        )
        page = Page(items=items, next_cursor=next_cursor)

        if self._max_cache_size > 0:
            with self._lock:
                if self._snapshot.version == snapshot.version:
                    self._page_cache[cache_key] = page
                    self._page_cache.move_to_end(cache_key)
                    while len(self._page_cache) > self._max_cache_size:
                        self._page_cache.popitem(last=False)

        return page
