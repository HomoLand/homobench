"""Signed keyset pagination cursor codec."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import hashlib
import hmac
import json


class CursorError(ValueError):
    """Raised when a pagination cursor cannot be parsed or verified."""


@dataclass(frozen=True)
class KeysetCursor:
    """Immutable cursor pointing to the last record returned in a page."""

    created_at: int
    item_id: str


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(encoded: str) -> bytes:
    if not encoded:
        raise CursorError("empty base64 segment")
    padded = encoded + "=" * (-len(encoded) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise CursorError("malformed base64 segment") from exc
    if _b64encode(raw) != encoded:
        raise CursorError("non-canonical base64 segment")
    return raw


class CursorCodec:
    """Encodes and verifies HMAC-SHA256 signed keyset cursors."""

    def __init__(self, secret: bytes) -> None:
        if not secret:
            raise ValueError("secret must not be empty")
        self._secret = bytes(secret)

    def _sign(self, payload_bytes: bytes) -> bytes:
        return hmac.new(self._secret, payload_bytes, hashlib.sha256).digest()

    def encode(self, cursor: KeysetCursor) -> str:
        """Serialize and sign a keyset cursor into a URL-safe token."""
        if not isinstance(cursor.created_at, int) or isinstance(cursor.created_at, bool):
            raise ValueError("created_at must be an int")
        if not isinstance(cursor.item_id, str) or not cursor.item_id:
            raise ValueError("item_id must be a non-empty string")
        payload = json.dumps(
            {"ts": cursor.created_at, "id": cursor.item_id},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        sig = self._sign(payload)
        return f"{_b64encode(payload)}.{_b64encode(sig)}"

    def decode(self, token: str) -> KeysetCursor:
        """Verify signature and decode a keyset cursor token."""
        if not isinstance(token, str) or not token:
            raise CursorError("cursor must be a non-empty string")
        parts = token.split(".")
        if len(parts) != 2:
            raise CursorError("cursor must have exactly two segments")
        payload_b64, sig_b64 = parts
        payload = _b64decode(payload_b64)
        provided_sig = _b64decode(sig_b64)
        expected_sig = self._sign(payload)
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise CursorError("invalid cursor signature")
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CursorError("malformed cursor json") from exc
        if not isinstance(data, dict) or set(data.keys()) != {"ts", "id"}:
            raise CursorError("invalid cursor payload")
        ts = data["ts"]
        item_id = data["id"]
        if not isinstance(ts, int) or isinstance(ts, bool):
            raise CursorError("invalid cursor timestamp")
        if not isinstance(item_id, str) or not item_id:
            raise CursorError("invalid cursor item_id")
        return KeysetCursor(created_at=ts, item_id=item_id)
