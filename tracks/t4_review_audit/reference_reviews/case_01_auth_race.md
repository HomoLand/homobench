VERDICT: BLOCK

## Blocking Findings (P0/P1)

- **[P0] Revocation bypass via stateless HMAC recomputation (`auth.py:74-79`, `auth.py:37-43`, `session.py:66-71`)**: `ApiKeyVerifier.revoke_key()` only deletes matching entries from `self._cache` and never records revoked `key_id` values in a denylist. Because `derive_signature()` deterministically recomputes the valid HMAC from `self._master_secret`, the very next `verify()` call for a revoked key misses the cache, re-authenticates the key, and re-caches `(True, expires_at)`. `GatewaySessionManager.revoke_api_key()` drops active sessions but cannot stop future logins with the revoked key.
- **[P1] Cache eviction DoS from caching invalid signatures (`auth.py:64-70`, `session.py:53`)**: `ApiKeyVerifier.verify()` inserts negative outcomes `(False, expires_at)` keyed by `(key_id, signature)` into the same bounded LRU `_cache` used for valid keys. Any unauthenticated client sending arbitrary invalid signatures or random `key_id` values pollutes `_cache` and triggers `popitem(last=False)`, evicting legitimate hot keys and degrading verification performance.
- **[P0] Concurrency race overwrites `last_ts` backward in rate limiter (`limiter.py:45-60`)**: `TokenBucketLimiter.allow()` samples `now = self._clock()` outside `self._lock` (line 45) and then unconditionally stores `last_ts=now` (lines 56 and 59) without checking `now >= bucket.last_ts`. If thread A reads an earlier timestamp and stalls before acquiring the lock while thread B advances `bucket.last_ts`, thread A overwrites `bucket.last_ts` backward; subsequent calls see an artificially inflated `elapsed` value and refill free tokens, bypassing the configured quota.
- **[P1] Unbounded memory leak in rate-limiter buckets (`limiter.py:35,56,59`, `session.py:51`)**: `self._buckets` adds a `_Bucket` entry for every distinct key and never evicts or expires idle keys. Because `GatewaySessionManager.authenticate_request()` invokes `self._limiter.allow(key_id)` before verifying credentials, unauthenticated traffic with unique `key_id` values causes `_buckets` to grow without bound until memory exhaustion.

## Non-Blocking Suggestions (P2/Optional)

- None.
