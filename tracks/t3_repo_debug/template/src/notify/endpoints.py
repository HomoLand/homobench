"""Registry of tenant webhook endpoint subscriptions."""

from __future__ import annotations

from threading import Lock

from .models import WebhookEndpoint


class EndpointRegistry:
    """Stores and filters webhook endpoints registered by tenants."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._endpoints: dict[str, WebhookEndpoint] = {}

    def register(self, endpoint: WebhookEndpoint) -> None:
        with self._lock:
            self._endpoints[endpoint.endpoint_id] = endpoint

    def disable(self, endpoint_id: str) -> None:
        with self._lock:
            ep = self._endpoints.get(endpoint_id)
            if ep is not None:
                self._endpoints[endpoint_id] = WebhookEndpoint(
                    endpoint_id=ep.endpoint_id,
                    tenant_id=ep.tenant_id,
                    url=ep.url,
                    secret=ep.secret,
                    event_types=ep.event_types,
                    enabled=False,
                )

    def get(self, endpoint_id: str) -> WebhookEndpoint | None:
        with self._lock:
            return self._endpoints.get(endpoint_id)

    def matching(self, tenant_id: str, event_type: str) -> list[WebhookEndpoint]:
        clean_tenant = tenant_id.strip().lower()
        with self._lock:
            return [
                ep
                for ep in self._endpoints.values()
                if ep.enabled
                and ep.tenant_id.strip().lower() == clean_tenant
                and event_type in ep.event_types
            ]
