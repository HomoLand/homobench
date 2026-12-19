"""Frozen instrumented columnar storage engine."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from functools import total_ordering
from typing import Any, Iterator


class ScanBudgetExceeded(RuntimeError):
    """Raised when a query exceeds the catalog's deterministic scan budget."""


@dataclass
class QueryStats:
    """Deterministic I/O and operator cost counters."""

    rows_scanned: int = 0
    index_probes: int = 0
    table_fetches: int = 0
    columns_read: int = 0
    intermediate_rows_peak: int = 0
    sort_comparisons: int = 0

    def snapshot(self) -> QueryStats:
        return QueryStats(
            rows_scanned=self.rows_scanned,
            index_probes=self.index_probes,
            table_fetches=self.table_fetches,
            columns_read=self.columns_read,
            intermediate_rows_peak=self.intermediate_rows_peak,
            sort_comparisons=self.sort_comparisons,
        )

    def record_intermediate(self, row_count: int) -> None:
        if row_count > self.intermediate_rows_peak:
            self.intermediate_rows_peak = row_count

    def record_sort_comparisons(self, count: int) -> None:
        if count > 0:
            self.sort_comparisons += count


@dataclass(frozen=True)
class QueryResult:
    """Result returned by execute_query(catalog, sql)."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    stats: QueryStats
    plan: dict[str, Any] | None = None


@dataclass(frozen=True)
class ColumnStats:
    """Immutable column-level summary statistics for cost-based planning."""

    name: str
    row_count: int
    null_count: int
    null_fraction: float
    ndv: int
    min_val: Any
    max_val: Any
    mcv: tuple[tuple[Any, int], ...]
    histogram: tuple[tuple[Any, Any, int], ...]


@total_ordering
class _KeyToken:
    """Sentinel ordering token: _NEG_INF < _NULL < _Val(v) < _POS_INF."""

    __slots__ = ("rank", "val")

    def __init__(self, rank: int, val: Any = None) -> None:
        self.rank = rank
        self.val = val

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _KeyToken):
            return NotImplemented
        return self.rank == other.rank and (self.rank != 2 or self.val == other.val)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, _KeyToken):
            return NotImplemented
        if self.rank != other.rank:
            return self.rank < other.rank
        if self.rank == 2:
            return bool(self.val < other.val)
        return False


_NEG_INF = _KeyToken(0)
_NULL_TOK = _KeyToken(1)
_POS_INF = _KeyToken(3)


def _wrap_val(val: Any) -> _KeyToken:
    if val is None:
        return _NULL_TOK
    return _KeyToken(2, val)


def _normalize_bound(bound: Any, index_cols: tuple[str, ...]) -> tuple[Any, ...] | None:
    if bound is None:
        return None
    if isinstance(bound, tuple):
        if len(bound) == 0 or len(bound) > len(index_cols):
            raise ValueError(
                f"Index bound length {len(bound)} out of range for columns {index_cols}"
            )
        return bound
    if isinstance(bound, list):
        tup = tuple(bound)
        if len(tup) == 0 or len(tup) > len(index_cols):
            raise ValueError(
                f"Index bound length {len(tup)} out of range for columns {index_cols}"
            )
        return tup
    return (bound,)


class BTreeIndex:
    """Sorted in-memory B-Tree index metadata and internal sorted posting list."""

    def __init__(
        self,
        name: str,
        columns: tuple[str, ...],
        unique: bool,
        keys: list[tuple[_KeyToken, ...]],
        row_ids: list[int],
    ) -> None:
        self.name = name.lower()
        self.columns = tuple(c.lower() for c in columns)
        self.unique = unique
        self._col_set = frozenset(self.columns)
        self._keys = keys
        self._row_ids = row_ids


class _IndexView:
    """Public read-only view of an index exposed to query planners."""

    __slots__ = ("name", "columns", "unique")

    def __init__(self, name: str, columns: tuple[str, ...], unique: bool) -> None:
        self.name = name
        self.columns = columns
        self.unique = unique

    def __repr__(self) -> str:
        return f"IndexInfo(name={self.name!r}, columns={self.columns!r}, unique={self.unique!r})"


def _compute_column_stats(name: str, values: list[Any]) -> ColumnStats:
    row_count = len(values)
    non_null = [v for v in values if v is not None]
    null_count = row_count - len(non_null)
    null_fraction = (null_count / row_count) if row_count > 0 else 0.0

    if not non_null:
        return ColumnStats(
            name=name,
            row_count=row_count,
            null_count=null_count,
            null_fraction=null_fraction,
            ndv=0,
            min_val=None,
            max_val=None,
            mcv=(),
            histogram=(),
        )

    counts = Counter(non_null)
    ndv = len(counts)
    # Deterministic tie-break for MCV: highest count first, then value ascending.
    mcv_items = sorted(counts.items(), key=lambda kv: (-kv[1], _wrap_val(kv[0])))[:10]

    sorted_vals = sorted(non_null)
    min_val = sorted_vals[0]
    max_val = sorted_vals[-1]

    num_buckets = min(16, len(sorted_vals))
    n = len(sorted_vals)
    buckets: list[tuple[Any, Any, int]] = []
    for b in range(num_buckets):
        lo_i = (b * n) // num_buckets
        hi_i = ((b + 1) * n) // num_buckets
        if hi_i > lo_i:
            buckets.append((sorted_vals[lo_i], sorted_vals[hi_i - 1], hi_i - lo_i))

    return ColumnStats(
        name=name,
        row_count=row_count,
        null_count=null_count,
        null_fraction=null_fraction,
        ndv=ndv,
        min_val=min_val,
        max_val=max_val,
        mcv=tuple(mcv_items),
        histogram=tuple(buckets),
    )


class Table:
    """Immutable columnar table with instrumented scan and index access."""

    def __init__(
        self,
        name: str,
        columns: tuple[str, ...] | list[str],
        rows: list[tuple[Any, ...]] | list[dict[str, Any]],
        catalog: Catalog,
        indexes: list[tuple[str, tuple[str, ...] | list[str], bool]] | tuple[Any, ...] = (),
    ) -> None:
        self.name = name.lower()
        self.columns = tuple(c.lower() for c in columns)
        self._col_set = frozenset(self.columns)
        self._catalog = catalog

        data: dict[str, list[Any]] = {c: [] for c in self.columns}
        for row in rows:
            if isinstance(row, dict):
                row_l = {k.lower(): v for k, v in row.items()}
                for c in self.columns:
                    data[c].append(row_l.get(c))
            else:
                if len(row) != len(self.columns):
                    raise ValueError(
                        f"Row width {len(row)} does not match table {self.name} columns {self.columns}"
                    )
                for c, val in zip(self.columns, row):
                    data[c].append(val)

        self._data = data
        self.row_count = len(data[self.columns[0]]) if self.columns else 0
        self._col_stats = {c: _compute_column_stats(c, data[c]) for c in self.columns}

        self._indexes: dict[str, BTreeIndex] = {}
        self._index_views: dict[str, _IndexView] = {}
        for spec in indexes:
            idx_name, idx_cols, *rest = spec
            unique = bool(rest[0]) if rest else False
            self._build_index(idx_name, tuple(idx_cols), unique=unique)

    def _build_index(self, name: str, columns: tuple[str, ...], unique: bool = False) -> None:
        idx_name = name.lower()
        idx_cols = tuple(c.lower() for c in columns)
        for c in idx_cols:
            if c not in self._col_set:
                raise KeyError(f"Unknown column {c!r} in index {idx_name!r} on table {self.name!r}")
        if idx_name in self._indexes:
            raise ValueError(f"Duplicate index {idx_name!r} on table {self.name!r}")

        entries: list[tuple[tuple[_KeyToken, ...], int]] = []
        col_arrays = [self._data[c] for c in idx_cols]
        for rid in range(self.row_count):
            key = tuple(_wrap_val(arr[rid]) for arr in col_arrays)
            entries.append((key, rid))
        entries.sort(key=lambda e: (e[0], e[1]))

        if unique:
            prev: tuple[_KeyToken, ...] | None = None
            for key, _ in entries:
                if prev is not None and key == prev and all(t.rank != 1 for t in key):
                    raise ValueError(f"Unique constraint violated in index {idx_name!r}")
                prev = key

        keys = [e[0] for e in entries]
        row_ids = [e[1] for e in entries]
        idx = BTreeIndex(idx_name, idx_cols, unique, keys, row_ids)
        self._indexes[idx_name] = idx
        self._index_views[idx_name] = _IndexView(idx_name, idx_cols, unique)

    @property
    def indexes(self) -> dict[str, _IndexView]:
        """Public read-only mapping of index_name -> IndexInfo(name, columns, unique)."""
        return dict(self._index_views)

    def column_stats(self, column: str) -> ColumnStats:
        col = column.lower()
        if col not in self._col_stats:
            raise KeyError(f"Unknown column {column!r} on table {self.name!r}")
        return self._col_stats[col]

    def _resolve_columns(self, columns: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
        if columns is None:
            return self.columns
        out: list[str] = []
        seen: set[str] = set()
        for c in columns:
            cl = c.lower()
            if cl not in self._col_set:
                raise KeyError(f"Unknown column {c!r} on table {self.name!r}")
            if cl not in seen:
                seen.add(cl)
                out.append(cl)
        return tuple(out)

    def scan(
        self,
        columns: list[str] | tuple[str, ...] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Sequential table scan. Counts every row scanned and every column read."""
        cols = self._resolve_columns(columns)
        n_cols = len(cols)
        col_arrays = [(c, self._data[c]) for c in cols]
        catalog = self._catalog
        for rid in range(self.row_count):
            catalog._bump_scan(1, n_cols, fetch=0)
            yield {c: arr[rid] for c, arr in col_arrays}

    def index_lookup(
        self,
        index_name: str,
        lo: Any = None,
        hi: Any = None,
        lo_inclusive: bool = True,
        hi_inclusive: bool = True,
        columns: list[str] | tuple[str, ...] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Sorted B-Tree prefix range/point lookup.

        For composite indexes (c1, c2, ...), `lo` and `hi` may be prefix tuples
        of length 1..len(index.columns). For single-column indexes, scalars are
        accepted directly.

        When all requested `columns` are contained in `index.columns`, the lookup
        is covering and `table_fetches` remains 0; otherwise each matching row
        increments `table_fetches` by 1.
        """
        idx_key = index_name.lower()
        if idx_key not in self._indexes:
            raise KeyError(f"Unknown index {index_name!r} on table {self.name!r}")
        idx = self._indexes[idx_key]
        cols = self._resolve_columns(columns)
        n_cols = len(cols)
        covering = all(c in idx._col_set for c in cols)
        fetch_inc = 0 if covering else 1

        catalog = self._catalog
        catalog._bump_probe(1)

        lo_tup = _normalize_bound(lo, idx.columns)
        hi_tup = _normalize_bound(hi, idx.columns)

        # SQL NULL never satisfies non-null range/equality bounds.
        if (lo_tup is not None and any(v is None for v in lo_tup)) or (
            hi_tup is not None and any(v is None for v in hi_tup)
        ):
            return

        k = len(idx.columns)
        keys = idx._keys
        row_ids = idx._row_ids

        if lo_tup is None:
            start = 0
        elif lo_inclusive:
            pad = (_NEG_INF,) * (k - len(lo_tup))
            lo_key = tuple(_wrap_val(v) for v in lo_tup) + pad
            start = bisect_left(keys, lo_key)
        else:
            pad = (_POS_INF,) * (k - len(lo_tup))
            lo_key = tuple(_wrap_val(v) for v in lo_tup) + pad
            start = bisect_right(keys, lo_key)

        if hi_tup is None:
            end = len(keys)
        elif hi_inclusive:
            pad = (_POS_INF,) * (k - len(hi_tup))
            hi_key = tuple(_wrap_val(v) for v in hi_tup) + pad
            end = bisect_right(keys, hi_key)
        else:
            pad = (_NEG_INF,) * (k - len(hi_tup))
            hi_key = tuple(_wrap_val(v) for v in hi_tup) + pad
            end = bisect_left(keys, hi_key)

        if start >= end:
            return

        # Filter out rows containing NULL in any bounded prefix position.
        check_null_len = max(
            len(lo_tup) if lo_tup is not None else 0,
            len(hi_tup) if hi_tup is not None else 0,
        )
        col_arrays = [(c, self._data[c]) for c in cols]

        for pos in range(start, end):
            if check_null_len:
                key = keys[pos]
                has_null = False
                for j in range(check_null_len):
                    if key[j].rank == 1:
                        has_null = True
                        break
                if has_null:
                    continue
            rid = row_ids[pos]
            catalog._bump_scan(1, n_cols, fetch=fetch_inc)
            yield {c: arr[rid] for c, arr in col_arrays}


class Catalog:
    """Database catalog managing tables and a deterministic scan budget."""

    def __init__(self, max_rows_scanned: int = 400_000) -> None:
        if max_rows_scanned <= 0:
            raise ValueError("max_rows_scanned must be positive")
        self._max_rows_scanned = int(max_rows_scanned)
        self._tables: dict[str, Table] = {}
        self.stats = QueryStats()

    @property
    def max_rows_scanned(self) -> int:
        return self._max_rows_scanned

    @property
    def tables(self) -> tuple[str, ...]:
        return tuple(sorted(self._tables.keys()))

    def reset_stats(self) -> None:
        self.stats = QueryStats()

    def _bump_probe(self, count: int) -> None:
        self.stats.index_probes += count

    def _bump_scan(self, rows: int, cols: int, fetch: int) -> None:
        new_rows = self.stats.rows_scanned + rows
        if new_rows > self._max_rows_scanned:
            self.stats.rows_scanned = new_rows
            raise ScanBudgetExceeded(
                f"Scan budget exceeded: {new_rows} > {self._max_rows_scanned}"
            )
        self.stats.rows_scanned = new_rows
        self.stats.columns_read += cols
        self.stats.table_fetches += fetch

    def create_table(
        self,
        name: str,
        columns: tuple[str, ...] | list[str],
        rows: list[tuple[Any, ...]] | list[dict[str, Any]],
        indexes: list[tuple[str, tuple[str, ...] | list[str], bool]] | tuple[Any, ...] = (),
    ) -> Table:
        tbl = Table(name, columns, rows, catalog=self, indexes=indexes)
        self._tables[tbl.name] = tbl
        return tbl

    def get_table(self, name: str) -> Table:
        key = name.lower()
        if key not in self._tables:
            raise KeyError(f"Unknown table {name!r}")
        return self._tables[key]
