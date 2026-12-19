"""Legacy webhook dispatcher (lacks tenant-scoped atomic idempotency)."""

from collections.abc import Callable
import hashlib
import json
from typing import Any

from ..models.webhook import WebhookEvent
from ..storage.repository import InMemoryRepository
from ..utils.errors import ValidationError

WebhookHandler = Callable[[WebhookEvent], dict[str, Any]]


def compute_payload_hash(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 hex digest of a webhook JSON payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class WebhookDispatcher:
    """Legacy v1 dispatcher: checks idempotency globally without tenant scope or atomicity."""

    def __init__(self, repo: InMemoryRepository) -> None:
        self._repo = repo
        self._handlers: dict[str, WebhookHandler] = {}

    def register_handler(self, event_type: str, handler: WebhookHandler) -> None:
        self._handlers[event_type] = handler

    def process_event(self, event: WebhookEvent) -> dict[str, Any]:
        handler = self._handlers.get(event.event_type)
        if handler is None:
            raise ValidationError(f"Unsupported webhook event_type: {event.event_type!r}")
        # BUG (legacy v1): global idempotency key (no tenant_id), no payload-hash check,
        # and no atomic repo.transaction() wrapping handler + cache write.
        if event.idempotency_key in self._repo.legacy_webhook_keys:
            return dict(self._repo.legacy_webhook_keys[event.idempotency_key])
        result = handler(event)
        self._repo.legacy_webhook_keys[event.idempotency_key] = dict(result)
        return dict(result)
