"""Webhook HTTP transport protocol and deterministic test transports."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Protocol

from ..common.errors import DeliveryError


@dataclass(frozen=True)
class DeliveryResponse:
    """Result returned by a webhook transport after a POST attempt."""

    status_code: int
    body: str = "ok"


@dataclass(frozen=True)
class RecordedDelivery:
    """Captured outbound webhook call for assertions and auditing."""

    url: str
    headers: dict[str, str]
    payload: dict[str, Any]


class WebhookTransport(Protocol):
    """Protocol abstracting outbound webhook HTTP delivery."""

    def send(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        *,
        timeout_seconds: int = 5,
    ) -> DeliveryResponse:
        """Deliver a JSON payload to ``url`` or raise ``DeliveryError``."""


class ScriptedTransport:
    """Deterministic in-memory transport with scripted per-URL failure responses."""

    def __init__(self) -> None:
        self.delivered: list[RecordedDelivery] = []
        self.attempts: list[RecordedDelivery] = []
        self._failures: dict[str, list[Exception]] = defaultdict(list)

    def enqueue_failure(self, url: str, exc: Exception) -> None:
        self._failures[url].append(exc)

    def enqueue_transient_failures(self, url: str, count: int, *, status_code: int = 503) -> None:
        for i in range(count):
            self._failures[url].append(
                DeliveryError(
                    f"Transient HTTP {status_code} (#{i + 1})",
                    status_code=status_code,
                    retryable=True,
                )
            )

    def send(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        *,
        timeout_seconds: int = 5,
    ) -> DeliveryResponse:
        record = RecordedDelivery(url=url, headers=dict(headers), payload=dict(payload))
        self.attempts.append(record)
        queue = self._failures.get(url)
        if queue:
            exc = queue.pop(0)
            raise exc
        self.delivered.append(record)
        return DeliveryResponse(status_code=200, body="accepted")
