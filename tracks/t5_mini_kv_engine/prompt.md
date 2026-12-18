# Task: Implement Embedded LSM-Tree + WAL + MVCC Transactional KV Storage Engine

Build a durable, crash-recoverable, thread-safe embedded key-value storage engine in `src/` using **Python 3.11+ stdlib only**.

The repository provides frozen error/model definitions (`src/errors.py`, `src/models.py`, `src/__init__.py`) and starter skeletons in `src/wal.py`, `src/sstable.py`, `src/mvcc.py`, and `src/engine.py`. The baseline smoke tests pass for basic in-memory CRUD, while persistence framing/CRC, SSTable storage/compaction, MVCC snapshot isolation, write-write conflict detection, crash recovery, and thread safety must be implemented.

## Scope & Guardrails
- **Allowed paths:** `src` (only create/modify files inside `src/`).
- **Forbidden paths:** `tests/test_smoke.py` (do NOT modify or delete).
- **Python 3.11+ stdlib only** — zero external packages.
- Preserve public classes, error types, constants, and method signatures exported from `src/__init__.py`, `src/errors.py`, and `src/models.py`.
- Run baseline smoke tests with:
  ```bash
  python -m unittest discover -s tests -v
  ```

## Architecture & Public Contract

### 1. Errors (`src/errors.py`) & Models (`src/models.py`) — Frozen
- `KVError`: base exception class.
- `ConflictError(KVError)`: raised on write-write conflict during `Transaction.commit()`.
- `CorruptionError(KVError)`: raised on corrupted mid-log WAL records or corrupted SSTable files.
- `TransactionClosedError(KVError)`: raised when operating on a committed or aborted transaction (including after a failed `commit()` that raised `ConflictError`).
- `OpType(IntEnum)`: `PUT = 1`, `DELETE = 2`.
- `WALEntry(ts: int, op: OpType, key: bytes, value: bytes = b"")`: immutable record dataclass.
- `SSTableMeta`: immutable metadata dataclass for an SSTable file.

### 2. Write-Ahead Log (`src/wal.py`)
- Stored at `<data_dir>/wal.log` (`WAL_FILENAME = "wal.log"`).
- **Required binary frame format** (one frame = one atomic commit batch):
  - Header (`HEADER_STRUCT = struct.Struct(">4sII")`, 12 bytes):
    - `magic`: `b"MKVW"` (`WAL_MAGIC`, 4 bytes)
    - `payload_len`: uint32 big-endian byte length of `payload`
    - `crc32`: `zlib.crc32(payload) & 0xFFFFFFFF` (uint32 big-endian)
  - Payload (`payload_len` bytes):
    - `commit_ts`: uint64 big-endian
    - `entry_count`: uint32 big-endian
    - Repeated `entry_count` times: `op (uint8) | key_len (uint32 BE) | val_len (uint32 BE) | key | value`
- **Durability**:
  - `append_batch(ts: int, entries: Sequence[WALEntry])` writes the single framed batch, calls `file.flush()`, and calls `os.fsync(file.fileno())` (when `sync=True`, the default).
- **Recovery (`recover()`)**:
  - Reads frames sequentially from offset `0`.
  - **Torn/truncated tail tolerance**: if fewer than 12 header bytes remain at EOF, OR if `offset + 12 + payload_len > file_size`, treat the final incomplete frame as a torn write, **truncate the file back to `offset`**, fsync, and return all previously validated intact commit batches.
  - **Mid-log / complete-frame corruption**: if a complete header has `magic != WAL_MAGIC`, OR if a complete frame (`offset + 12 + payload_len <= file_size`) fails CRC32 verification or payload decoding (invalid `op`, malformed lengths, trailing payload bytes), raise `CorruptionError` immediately.
  - Because each transaction commits as one frame, a torn multi-key transaction frame recovers **none** of its writes (all-or-nothing atomicity).
- `truncate()` clears `wal.log` (safely called only after memtable contents are durably flushed to an SSTable and the manifest is atomically replaced).

### 3. Immutable SSTables & Compaction (`src/sstable.py`)
- Stored under `<data_dir>/sstables/` as `sst_<id:06d>.sst`, tracked atomically via `<data_dir>/manifest.json` (write temp file + flush + fsync + `os.replace`).
- **Format & integrity**:
  - File begins with `b"MKVS"` header magic and ends with a footer containing the key index metadata, `crc32` covering the file body (all bytes preceding the footer CRC+magic), and `b"MKVF"` footer magic.
  - On open/reopen, validate magic bytes, bounds, and CRC32 over the SSTable file; raise `CorruptionError` if corrupted.
- **Sorting & lookup**:
  - Entries inside each SSTable are sorted by `(key ASC, ts DESC)`.
  - Maintain an in-memory sorted key index and use binary search (`bisect`) plus `[min_key, max_key]` range pruning so point lookups and range scans stay `O(log K)` per SSTable rather than linearly scanning files on disk.
- **Explicit tombstones**:
  - Deletions are stored as `OpType.DELETE` entries with their `ts` so deleted keys never resurrect from older SSTables (before or after reopen).
- **Snapshot-aware compaction (`compact()`)**:
  - Merges all SSTables into at most one new SSTable (if memtable is non-empty, you may compact SSTables cleanly without losing memtable entries; if 0 SSTables exist, no-op; if all keys are reclaimed tombstones, resulting `sstable_count` may be `0`).
  - Let `min_active_ts` be the minimum `read_ts` among currently open MVCC transactions (`None` if no transaction is active):
    - When `min_active_ts is None`: keep only the newest version of each key; if that newest version is a tombstone (`DELETE`) and all SSTables are being compacted, drop it.
    - When `min_active_ts is not None`: keep ALL versions with `ts > min_active_ts` AND keep the single newest version with `ts <= min_active_ts` (if any). Older superseded versions below that snapshot version may be dropped. A tombstone that is itself the oldest retained version (with no older version kept for that key) may be dropped when compacting all SSTables; otherwise retain it so newer reads still see the deletion while older snapshots see the prior value.
  - Atomically swap the manifest and safely retire old SSTable files so concurrent readers never hit `FileNotFoundError` or Windows `PermissionError` (use handle refcounting or equivalent safe retirement before closing/unlinking).

### 4. MVCC & `MiniKVEngine` (`src/mvcc.py`, `src/engine.py`)
`MiniKVEngine(data_dir: Path | str, memtable_limit: int = 64, *, sync: bool = True)`:
- Validates `memtable_limit >= 1` (`ValueError` otherwise).
- Supports context manager protocol (`with MiniKVEngine(...) as db:`). `close()` is idempotent and closes WAL and SSTable handles cleanly. Operations on a closed engine raise `KVError`.
- Read-only property `sstable_count -> int` returning the number of active SSTables tracked in the manifest.
- **Direct operations**:
  - `put(key: bytes, value: bytes) -> None`
  - `get(key: bytes) -> bytes | None` (empty `b""` is a valid live value; only missing or deleted keys return `None`)
  - `delete(key: bytes) -> None` (idempotent; deleting a missing key is valid and does not error)
  - `scan(start: bytes | None = None, end: bytes | None = None, prefix: bytes | None = None) -> list[tuple[bytes, bytes]]`:
    - Returns sorted `(key, value)` pairs of live keys across memtable + all SSTables (newest visible version per key wins; tombstones hide older versions).
    - `start` is inclusive (`key >= start`), `end` is exclusive (`key < end`), `prefix` matches `key.startswith(prefix)`. Filters combine with logical AND.
  - `flush() -> None`: flushes non-empty memtable to a new SSTable, atomically updates `manifest.json`, and truncates `wal.log`. No-op if memtable is empty.
  - `compact() -> None`: compacts SSTables honoring active MVCC snapshot watermarks.
  - `close() -> None`: closes WAL and open SSTable readers.
- **Auto-flush**: when the number of versioned entries in the memtable reaches `>= memtable_limit` after a commit (direct or transactional), automatically flush to a new SSTable and truncate `wal.log`.
- **Binary keys & values**: keys and values are arbitrary `bytes` (including empty `b""` values, `\x00` null bytes, `\xff`, and arbitrary non-UTF-8 byte sequences).
- **Transactions (`engine.begin() -> Transaction`)**:
  - `tx.read_ts`: integer snapshot timestamp captured at `begin()`.
  - `tx.get(key: bytes) -> bytes | None`
  - `tx.put(key: bytes, value: bytes) -> None`
  - `tx.delete(key: bytes) -> None`
  - `tx.scan(start: bytes | None = None, end: bytes | None = None, prefix: bytes | None = None) -> list[tuple[bytes, bytes]]`
  - `tx.commit() -> int` (returns commit timestamp; read-only tx returns `tx.read_ts` without advancing global commit timestamp)
  - `tx.abort() -> None`
  - Supports context manager protocol (`with engine.begin() as tx:`): if still open on exit (normal or exception), automatically aborts the transaction so snapshots never leak.
  - **Snapshot Isolation**:
    - Reads see the exact committed state as of `tx.read_ts` (latest version with `ts <= tx.read_ts`), overlaid with `tx`'s own buffered writes/deletes.
    - Commits made after `tx.read_ts` (by other transactions or direct `engine.put`/`delete`) are invisible to `tx`.
  - **First-Committer-Wins Write-Write Conflict Detection**:
    - On `commit()`, if any key in `tx`'s write set (either `put` or `delete`, including `put` followed by `delete` of the same key) has a committed mutation at timestamp `> tx.read_ts` (from another committed transaction or direct `engine.put`/`delete`), `commit()` MUST:
      1. Mark `tx` closed and release its active snapshot.
      2. NOT write to WAL, NOT mutate the memtable, NOT advance global commit timestamp.
      3. Raise `ConflictError`.
  - **Atomicity**: a committed multi-key transaction becomes visible at a single `commit_ts` and persists in one single WAL frame so crash recovery yields either all of its writes or none.
  - **Closed-transaction guard**: any call to `get`, `put`, `delete`, `scan`, `commit`, or `abort` after `commit()`, `abort()`, or failed `commit()` raises `TransactionClosedError`.
- **Thread safety**:
  - Safe for concurrent transactions, direct reads/writes, `flush()`, and `compact()` across multiple threads.
  - Conflict checking, timestamp assignment, WAL append, and memtable application happen atomically with respect to other commits.
- **Performance**:
  - Point lookups and range scans across many SSTables must use key-range pruning and binary search (`bisect`) so 1500 keys across ~12 SSTables (batched writes, 1500 point lookups, 10 range scans) complete well under 3 seconds in pure Python stdlib.
