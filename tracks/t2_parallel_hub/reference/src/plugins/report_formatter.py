"""Deterministic Markdown, compact JSON, and alert-threshold report formatter."""

from __future__ import annotations

import json
from typing import Mapping

from ..contracts import AlertRule, ReportOutput, SummaryStats

_TABLE_HEADER = (
    "| Group | Count | Errors | Error Rate | Min (ms) | Mean (ms) | "
    "P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |"
)
_TABLE_SEP = "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"


def _escape_md(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
    )


class DefaultReportFormatter:
    """Renders SummaryStats into deterministic Markdown, compact JSON, and alerts."""

    def render(
        self,
        stats: Mapping[str, SummaryStats],
        alert_rule: AlertRule | None = None,
    ) -> ReportOutput:
        rule = alert_rule if alert_rule is not None else AlertRule()
        ordered_keys = sorted(stats.keys())
        ordered_stats = [stats[key] for key in ordered_keys]

        alerts: list[str] = []
        for s in ordered_stats:
            if s.count < rule.min_count:
                continue
            if s.error_rate > rule.max_error_rate:
                alerts.append(
                    f"{s.group_key}: error_rate {s.error_rate:.4f} > {rule.max_error_rate:.4f}"
                )
            if s.p95_latency_ms > rule.max_p95_latency_ms:
                alerts.append(
                    f"{s.group_key}: p95_latency_ms {s.p95_latency_ms:.2f} > "
                    f"{rule.max_p95_latency_ms:.2f}"
                )
            if s.p99_latency_ms > rule.max_p99_latency_ms:
                alerts.append(
                    f"{s.group_key}: p99_latency_ms {s.p99_latency_ms:.2f} > "
                    f"{rule.max_p99_latency_ms:.2f}"
                )
        alerts.sort()

        total_count = sum(s.count for s in ordered_stats)
        total_errors = sum(s.error_count for s in ordered_stats)
        overall_error_rate = (total_errors / total_count) if total_count > 0 else 0.0
        total_latency_ms = sum(s.total_latency_ms for s in ordered_stats)
        overall_mean_latency_ms = (total_latency_ms / total_count) if total_count > 0 else 0.0

        md_lines = [_TABLE_HEADER, _TABLE_SEP]
        for s in ordered_stats:
            md_lines.append(
                f"| {_escape_md(s.group_key)} | {s.count} | {s.error_count} | "
                f"{s.error_rate * 100:.2f}% | {s.min_latency_ms:.2f} | "
                f"{s.mean_latency_ms:.2f} | {s.p50_latency_ms:.2f} | "
                f"{s.p95_latency_ms:.2f} | {s.p99_latency_ms:.2f} | "
                f"{s.max_latency_ms:.2f} |"
            )

        if not ordered_stats:
            md_lines.append("")
            md_lines.append("No data available.")

        md_lines.append("")
        md_lines.append(
            f"**Totals:** {total_count} requests, {total_errors} errors "
            f"({overall_error_rate * 100:.2f}%), mean latency {overall_mean_latency_ms:.2f} ms"
        )
        md_lines.append("")
        md_lines.append("## Alerts")
        md_lines.append("")
        if alerts:
            for alert in alerts:
                md_lines.append(f"- {_escape_md(alert)}")
        else:
            md_lines.append("No alerts triggered.")

        markdown = "\n".join(md_lines)

        payload = {
            "alerts": alerts,
            "groups": [
                {
                    "count": s.count,
                    "error_count": s.error_count,
                    "error_rate": round(s.error_rate, 6),
                    "group_key": s.group_key,
                    "max_latency_ms": round(s.max_latency_ms, 4),
                    "mean_latency_ms": round(s.mean_latency_ms, 4),
                    "min_latency_ms": round(s.min_latency_ms, 4),
                    "p50_latency_ms": round(s.p50_latency_ms, 4),
                    "p95_latency_ms": round(s.p95_latency_ms, 4),
                    "p99_latency_ms": round(s.p99_latency_ms, 4),
                    "total_latency_ms": round(s.total_latency_ms, 4),
                }
                for s in ordered_stats
            ],
            "totals": {
                "count": total_count,
                "error_count": total_errors,
                "error_rate": round(overall_error_rate, 6),
                "mean_latency_ms": round(overall_mean_latency_ms, 4),
                "total_latency_ms": round(total_latency_ms, 4),
            },
        }
        json_text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return ReportOutput(markdown=markdown, json_text=json_text, alerts=alerts)
