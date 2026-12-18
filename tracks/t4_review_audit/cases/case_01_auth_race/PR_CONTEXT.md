# PR #418: Add API key cache and per-key limiter

## Summary
- Add a bounded LRU TTL cache to `ApiKeyVerifier` in `auth.py` to cut repeated HMAC-SHA256 computations on hot gateway traffic.
- Add `revoke_key()` on `ApiKeyVerifier` and `revoke_api_key()` on `GatewaySessionManager` so compromised keys can be invalidated across active sessions and future requests.
- Add `TokenBucketLimiter` in `limiter.py` and wire per-key rate limiting into `GatewaySessionManager.authenticate_request()` in `session.py`.

## Operational Requirements
- Gateway serves concurrent worker threads from both authenticated and unauthenticated internet clients.
- Revoked API keys must immediately stop authenticating and remain unusable.
- Rate limits must enforce configured steady-state rate and burst quota accurately under concurrent traffic.
- Memory footprint must remain bounded over long gateway uptimes.

## Files Changed
- `auth.py`
- `limiter.py` (new)
- `session.py`
