"""Gateway request authentication and session tracking."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import secrets
import threading
import time
from typing import Callable

from auth import ApiKeyVerifier
from limiter import TokenBucketLimiter


@dataclass(frozen=True)
class SessionResult:
    allowed: bool
    reason: str
    session_id: str | None = None


class GatewaySessionManager:
    """Authenticates incoming API key requests and manages active sessions."""

    def __init__(
        self,
        verifier: ApiKeyVerifier,
        limiter: TokenBucketLimiter,
        *,
        max_sessions: int = 4096,
        session_ttl_seconds: float = 1800.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be >= 1")
        if session_ttl_seconds <= 0:
            raise ValueError("session_ttl_seconds must be > 0")
        self._verifier = verifier
        self._limiter = limiter
        self._max_sessions = max_sessions
        self._session_ttl_seconds = session_ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def authenticate_request(self, key_id: str, signature: str) -> SessionResult:
        """Rate-limit and authenticate an API key request."""
        if not key_id:
            return SessionResult(allowed=False, reason="invalid_credentials")
        if not self._limiter.allow(key_id):
            return SessionResult(allowed=False, reason="rate_limited")
        if not self._verifier.verify(key_id, signature):
            return SessionResult(allowed=False, reason="invalid_credentials")

        session_id = secrets.token_hex(16)
        expires_at = self._clock() + self._session_ttl_seconds
        with self._lock:
            self._sessions[session_id] = (key_id, expires_at)
            self._sessions.move_to_end(session_id)
            while len(self._sessions) > self._max_sessions:
                self._sessions.popitem(last=False)
        return SessionResult(allowed=True, reason="ok", session_id=session_id)

    def revoke_api_key(self, key_id: str) -> None:
        """Revoke an API key so it can no longer authenticate or hold sessions."""
        self._verifier.revoke_key(key_id)
        with self._lock:
            stale = [sid for sid, (owner, _exp) in self._sessions.items() if owner == key_id]
            for sid in stale:
                del self._sessions[sid]

    def get_active_key(self, session_id: str) -> str | None:
        """Return the owning key_id for a valid, non-expired session."""
        now = self._clock()
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                return None
            key_id, expires_at = entry
            if now >= expires_at:
                del self._sessions[session_id]
                return None
            self._sessions.move_to_end(session_id)
            return key_id
