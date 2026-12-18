"""Ingestion pipeline orchestrating validate -> normalize -> deduplicate."""

from __future__ import annotations

from collections.abc import Iterable

from ..common.config import ServiceConfig
from ..common.errors import MeterFlowError
from ..common.metrics import MetricsRegistry
from .dedup_store import DedupStore
from .enrichment import EventEnricher
from .models import IngestBatchResult, RawUsageEvent, RejectedEvent
from .normalizer import normalize_event
from .validator import validate_raw_event


class IngestPipeline:
    """Processes raw usage batches into normalized, deduplicated event lists."""

    def __init__(
        self,
        config: ServiceConfig | None = None,
        *,
        dedup_store: DedupStore | None = None,
        enricher: EventEnricher | None = None,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self._config = config if config is not None else ServiceConfig()
        self._dedup_store = dedup_store if dedup_store is not None else DedupStore()
        self._enricher = (
            enricher if enricher is not None else EventEnricher(default_region=self._config.default_tax_region)
        )
        self._metrics = metrics if metrics is not None else MetricsRegistry()
        self._batch_counter = 0

    @property
    def enricher(self) -> EventEnricher:
        return self._enricher

    @property
    def dedup_store(self) -> DedupStore:
        return self._dedup_store

    def _next_batch_id(self) -> str:
        self._batch_counter += 1
        return f"batch_{self._batch_counter:06d}"

    def ingest_batch(
        self,
        events: Iterable[RawUsageEvent],
        *,
        batch_id: str | None = None,
    ) -> IngestBatchResult:
        raw_list = list(events)
        if len(raw_list) > self._config.max_batch_size:
            raise ValueError(
                f"Batch size {len(raw_list)} exceeds limit {self._config.max_batch_size}"
            )
        resolved_batch_id = batch_id or self._next_batch_id()
        result = IngestBatchResult(batch_id=resolved_batch_id)

        for raw in raw_list:
            try:
                validate_raw_event(raw, self._config)
                normalized = normalize_event(
                    raw,
                    batch_id=resolved_batch_id,
                    enricher=self._enricher,
                )
            except MeterFlowError as exc:
                result.rejected.append(
                    RejectedEvent(
                        idempotency_key=raw.idempotency_key,
                        tenant_id=raw.tenant_id,
                        reason=str(exc),
                    )
                )
                self._metrics.increment("ingest.rejected")
                continue

            if not self._dedup_store.check_and_record(
                normalized.tenant_id,
                normalized.idempotency_key,
                normalized.event_id,
            ):
                result.duplicates.append(normalized.idempotency_key)
                self._metrics.increment("ingest.duplicates")
                continue

            result.accepted.append(normalized)
            self._metrics.increment("ingest.accepted")

        return result
