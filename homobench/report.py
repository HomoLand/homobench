"""JSON artifacts and the Markdown view shared by `run` and `report`."""

import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from statistics import mean

from . import __version__
from .models import RunReport


def _format(value, unit="%"):
    if value is None:
        return "—"
    if unit == "%":
        return f"{value:.2%}"
    if unit == "s":
        return f"{value:.2f}"
    return f"${value:.6f}"


def _table(rows: list[dict]) -> list[str]:
    groups = defaultdict(list)
    for row in rows:
        groups[row["workflow"]].append(row)
    lines = [
        "| Workflow | Pass / accuracy | Passed | Timed out | Wall (s) | Shared Gemini USD-eq | External Astra calls | Estimated USD | External calls | Cleanliness | Review F1 | False block | Finding recall | Optional hit | Failed calls |",
        "|:--|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    ranking = []
    for workflow, runs in groups.items():
        scores = [run["score"] for run in runs]
        accuracy = mean(score["pass_rate"] for score in scores)
        rates = []
        for key in ("cleanliness", "review_f1", "false_block_rate", "finding_recall", "optional_hit_rate"):
            values = [score[key] for score in scores if score[key] is not None]
            rates.append(_format(mean(values) if values else None))
        costs = [s["shared_gemini_usd_eq"] for s in scores]
        estimates = [s.get("estimated_total_usd") for s in scores]
        wall = sum(s["wall_seconds"] for s in scores)
        failed = sum(not c["ok"] for run in runs for c in run["calls"])
        counted = [s for s in scores if s.get("total_tests") is not None and s.get("passed_tests") is not None]
        passed = (f"{sum(s['passed_tests'] for s in counted)}/{sum(s['total_tests'] for s in counted)}"
                  if counted else "—")
        timed_out = any(s.get("timed_out") for s in scores) or any(
            c.get("timed_out") for run in runs for c in run["calls"])
        cells = [workflow, _format(accuracy), passed, "Yes" if timed_out else "No", _format(wall, "s"),
                 _format(sum(costs) if None not in costs else None, "$"),
                 str(sum(s["external_astra_calls"] for s in scores)),
                 _format(sum(estimates) if None not in estimates else None, "$"),
                 str(sum(s.get("external_calls", s["external_astra_calls"]) for s in scores)),
                 *rates, str(failed)]
        ranking.append((-accuracy, wall, workflow, "| " + " | ".join(cells) + " |"))
    lines.extend(row[-1] for row in sorted(ranking))
    return lines


def render_markdown(data: dict) -> str:
    rows = data["runs"]
    title = "# HomoBench leaderboard" + (" (mock)" if data["mock"] else "")
    lines = [title, "", "Rates are means over applicable tracks. Time, cost and calls are totals. "
             "— = not applicable or unreported.", "", "## Overall", "", *_table(rows)]
    for track in sorted({r["track"] for r in rows}):
        lines.extend(["", f"## {track}", "", *_table([r for r in rows if r["track"] == track])])
    return "\n".join(lines) + "\n"


def write_results(path: Path, reports: list[RunReport], mock: bool) -> None:
    if path.suffix.lower() == ".md":
        raise ValueError("Use a JSON output path for run")
    rows = []
    recipes = {}
    for report in reports:
        row = asdict(report)
        row.pop("recipe")
        if report.recipe:
            recipes[report.recipe.id] = report.recipe.to_dict()
        rows.append(row)
        mock |= any(c.harness == "mock" or c.backend == "mock" for c in report.calls)
    data = {"version": __version__, "mock": mock, "recipes": recipes, "runs": rows}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    path.with_suffix(".md").write_text(render_markdown(data), encoding="utf-8")
