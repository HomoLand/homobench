# PR #421: Refactor cursor pagination

## Summary
- Replace offset-based pagination cursors in `cursor.py` with HMAC-SHA256 signed keyset cursors (`CursorCodec`, `KeysetCursor`) encoding `(created_at, item_id)`.
- Update `RecordStore` in `store.py` to publish immutable sorted snapshots on `add()` and perform pagination lookups via `bisect_right` with a versioned bounded LRU page cache.

## Goals
- Prevent drift/duplicates when new records are inserted between page reads.
- Avoid holding the store lock during slice/cursor encoding work on cache misses.
- Reject malformed or tampered cursor tokens before touching the page cache.

## Files Changed
- `cursor.py`
- `store.py`
