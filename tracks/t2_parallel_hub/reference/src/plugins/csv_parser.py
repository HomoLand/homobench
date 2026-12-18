"""Streaming, tolerant CSV telemetry parser plugin."""

from __future__ import annotations

import csv
import io
import math
import re

from ..contracts import (
    ParseError,
    ParseResult,
    Record,
    format_utc_timestamp,
    parse_utc_datetime,
)

_REQUIRED_COLUMNS = ("timestamp", "service", "endpoint", "latency_ms", "status_code")
_INT_RE = re.compile(r"^[+-]?\d+$")


def _parse_tags(raw: str) -> dict[str, str]:
    stripped = raw.strip()
    if not stripped:
        return {}
    items: list[tuple[str, str]] = []
    for segment in stripped.split(";"):
        part = segment.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"Malformed tag segment (missing '='): {part!r}")
        key, val = part.split("=", 1)
        clean_key = key.strip()
        clean_val = val.strip()
        if not clean_key:
            raise ValueError(f"Empty tag key in segment: {part!r}")
        items.append((clean_key, clean_val))
    items.sort(key=lambda pair: pair[0])
    return dict(items)


class DefaultCsvParser:
    """Tolerant CSV parser producing canonically sorted telemetry Records."""

    def parse(self, text: str) -> ParseResult:
        if not text:
            return ParseResult(records=[], errors=[])
        cleaned = text.lstrip("\ufeff")
        if not cleaned.strip():
            return ParseResult(records=[], errors=[])

        reader = csv.reader(io.StringIO(cleaned, newline=""))
        header_row: list[str] | None = None
        header_line_number = 0
        row_index = 0

        for row in reader:
            row_index += 1
            if not row or all(cell.strip() == "" for cell in row):
                continue
            header_row = row
            header_line_number = row_index
            break

        if header_row is None:
            return ParseResult(records=[], errors=[])

        col_map: dict[str, int] = {}
        for idx, name in enumerate(header_row):
            normalized = name.strip().lower()
            if normalized and normalized not in col_map:
                col_map[normalized] = idx

        missing = [col for col in _REQUIRED_COLUMNS if col not in col_map]
        if missing:
            return ParseResult(
                records=[],
                errors=[
                    ParseError(
                        line_number=header_line_number,
                        reason=f"Missing required column(s): {', '.join(missing)}",
                        raw_row=",".join(header_row),
                    )
                ],
            )

        ts_idx = col_map["timestamp"]
        svc_idx = col_map["service"]
        ep_idx = col_map["endpoint"]
        lat_idx = col_map["latency_ms"]
        status_idx = col_map["status_code"]
        tags_idx = col_map.get("tags")
        max_required_idx = max(ts_idx, svc_idx, ep_idx, lat_idx, status_idx)

        records: list[Record] = []
        errors: list[ParseError] = []

        for row in reader:
            row_index += 1
            if not row or all(cell.strip() == "" for cell in row):
                continue

            raw_row = ",".join(row)
            if len(row) <= max_required_idx:
                errors.append(
                    ParseError(
                        line_number=row_index,
                        reason=f"Row has {len(row)} columns; expected at least {max_required_idx + 1}",
                        raw_row=raw_row,
                    )
                )
                continue

            try:
                timestamp = format_utc_timestamp(parse_utc_datetime(row[ts_idx]))
            except ValueError as exc:
                errors.append(
                    ParseError(
                        line_number=row_index,
                        reason=f"Invalid timestamp: {exc}",
                        raw_row=raw_row,
                    )
                )
                continue

            service = row[svc_idx].strip()
            if not service:
                errors.append(
                    ParseError(
                        line_number=row_index,
                        reason="Empty service field",
                        raw_row=raw_row,
                    )
                )
                continue

            endpoint = row[ep_idx].strip()
            if not endpoint:
                errors.append(
                    ParseError(
                        line_number=row_index,
                        reason="Empty endpoint field",
                        raw_row=raw_row,
                    )
                )
                continue

            lat_raw = row[lat_idx].strip()
            try:
                latency_ms = float(lat_raw)
            except ValueError:
                errors.append(
                    ParseError(
                        line_number=row_index,
                        reason=f"Invalid latency_ms: {lat_raw!r}",
                        raw_row=raw_row,
                    )
                )
                continue
            if not math.isfinite(latency_ms) or latency_ms < 0.0:
                errors.append(
                    ParseError(
                        line_number=row_index,
                        reason=f"latency_ms must be finite and non-negative, got {lat_raw!r}",
                        raw_row=raw_row,
                    )
                )
                continue

            status_raw = row[status_idx].strip()
            if not _INT_RE.match(status_raw):
                errors.append(
                    ParseError(
                        line_number=row_index,
                        reason=f"Invalid integer status_code: {status_raw!r}",
                        raw_row=raw_row,
                    )
                )
                continue
            status_code = int(status_raw)
            if status_code < 100 or status_code > 599:
                errors.append(
                    ParseError(
                        line_number=row_index,
                        reason=f"status_code out of range (100..599): {status_code}",
                        raw_row=raw_row,
                    )
                )
                continue

            tags: dict[str, str] = {}
            if tags_idx is not None and tags_idx < len(row):
                try:
                    tags = _parse_tags(row[tags_idx])
                except ValueError as exc:
                    errors.append(
                        ParseError(
                            line_number=row_index,
                            reason=str(exc),
                            raw_row=raw_row,
                        )
                    )
                    continue

            records.append(
                Record(
                    timestamp=timestamp,
                    service=service,
                    endpoint=endpoint,
                    latency_ms=latency_ms,
                    status_code=status_code,
                    tags=tags,
                )
            )

        records.sort(
            key=lambda r: (
                parse_utc_datetime(r.timestamp),
                r.service,
                r.endpoint,
                r.status_code,
                r.latency_ms,
            )
        )
        return ParseResult(records=records, errors=errors)
