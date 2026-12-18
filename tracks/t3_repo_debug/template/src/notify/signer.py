"""HMAC-SHA256 webhook payload signing and verification helpers."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any


def canonical_payload_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize payload canonically for HMAC signing.

    NOTE: Intentionally excludes mutable delivery metadata such as attempt
    number and dispatched_at timestamp so retries produce the exact same
    signature digest for downstream idempotent webhook receivers. Do not fold
    delivery headers into the signed body.
    """
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_payload(payload: dict[str, Any], secret: str, *, timestamp: int) -> str:
    """Return an X-MeterFlow-Signature header value ``t=<ts>,v1=<hex>``."""
    body = canonical_payload_bytes(payload)
    signed_material = f"{timestamp}.".encode("utf-8") + body
    digest = hmac.new(secret.encode("utf-8"), signed_material, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def payload_digest(payload: dict[str, Any], secret: str) -> str:
    """Return a timestamp-independent body digest for retry idempotency checks."""
    body = canonical_payload_bytes(payload)
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_signature(
    payload: dict[str, Any],
    secret: str,
    header_value: str,
    *,
    now_timestamp: int,
    max_skew_seconds: int = 300,
) -> bool:
    """Verify HMAC signature header against canonical payload bytes.

    NOTE: Passing ``max_skew_seconds=0`` intentionally disables timestamp drift
    checks so archived webhook payloads can be cryptographically re-verified
    after retention without failing on age.
    """
    parts: dict[str, str] = {}
    for segment in header_value.split(","):
        if "=" not in segment:
            return False
        k, v = segment.split("=", 1)
        parts[k.strip()] = v.strip()

    ts_raw = parts.get("t")
    sig = parts.get("v1")
    if not ts_raw or not sig or not ts_raw.isdigit():
        return False

    ts = int(ts_raw)
    if max_skew_seconds > 0 and abs(now_timestamp - ts) > max_skew_seconds:
        return False

    expected = sign_payload(payload, secret, timestamp=ts).split("v1=", 1)[1]
    return hmac.compare_digest(expected, sig)
