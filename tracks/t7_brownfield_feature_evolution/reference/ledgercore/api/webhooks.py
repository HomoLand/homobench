"""Atomic tenant-scoped idempotent webhook dispatcher."""

from collections.abc import Callable
import copy
import hashlib
import json
from typing import Any

from ..models.webhook import WebhookEvent, WebhookRecord
from ..storage.repository import InMemoryRepository
from ..utils.errors import IdempotencyConflictError, ValidationError

WebhookHandler = Callable[[WebhookEvent], dict[str, Any]]


def compute_payload_hash(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 hex digest of a webhook JSON payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class WebhookDispatcher:
    """Dispatches webhooks with atomic (tenant_id, idempotency_key) idempotency."""

    def __init__(self, repo: InMemoryRepository) -> None:
        self._repo = repo
        self._handlers: dict[str, WebhookHandler] = {}

    def register_handler(self, event_type: str, handler: WebhookHandler) -> None:
        self._handlers[event_type] = handler

    def process_event(self, event: WebhookEvent) -> dict[str, Any]:
        payload_hash = compute_payload_hash(event.payload)
        key = (event.tenant_id, event.idempotency_key)

        with self._repo.transaction():
            existing = self._repo.webhook_records.get(key)
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise IdempotencyConflictError(
                        f"Idempotency key {event.idempotency_key!r} reused with different payload "
                        f"for tenant {event.tenant_id!r}"
                    )
                return copy.deepcopy(existing.response)

            handler = self._handlers.get(event.event_type)
            if handler is None:
                raise ValidationError(f"Unsupported webhook event_type: {event.event_type!r}")

            result = handler(event)
            record = WebhookRecord(
                tenant_id=event.tenant_id,
                idempotency_key=event.idempotency_key,
                payload_hash=payload_hash,
                event_type=event.event_type,
                event_id=event.event_id,
                response=copy.deepcopy(result),
            )
            self._repo.webhook_records[key] = record
            return copy.deepcopy(result)
