"""Deterministic grading; no calls to a judge model."""

import re
from dataclasses import replace

from .models import AgentCallResult, CaseResult, Changeset, Finding, ReviewCase, Score, TrackSpec
from .snapshot import matches

PRICES = {
    "gemini-helium-": (1.5, 7.5, 0.075),
    "gemini-4-hydrogen-": (1.5, 7.5, 0.075),
    "gemini-4-neon-": (3, 15, 0.15),
    "gemini-4-carbon-": (4, 20, 0.20),
    "claude-opus-5-5-": (4, 20, 0.40),
    "claude-sonnet-5-5-": (2, 10, 0.20),
}


def quota(calls: list[AgentCallResult]) -> tuple[float | None, int]:
    external = sum(c.external_quota for c in calls)
    total = 0.0
    for call in calls:
        if call.external_quota:
            continue
        prices = next((v for k, v in PRICES.items() if call.model.startswith(k)), None)
        if not prices or call.input_tokens is None or call.output_tokens is None:
            return None, external  # don't silently count missing usage as a free call
        total += (prices[0] * call.input_tokens + prices[1] * call.output_tokens
                  + prices[2] * (call.cache_read_tokens or 0))
    return total / 1_000_000, external


def arena_cost(calls: list[AgentCallResult]) -> tuple[float | None, int]:
    # Apply the same price table to external models too, without changing legacy quota().
    total, _ = quota([replace(c, external_quota=False) if c.external_quota else c for c in calls])
    return total, sum(c.external_quota for c in calls)


def price_calls(score: Score, calls: list[AgentCallResult]) -> None:
    score.shared_gemini_usd_eq, _ = quota(calls)
    score.external_astra_calls = sum(c.external_quota and (c.harness or c.backend) == "astra" for c in calls)
    score.estimated_total_usd, score.external_calls = arena_cost(calls)


def cleanliness(track: TrackSpec, changes: Changeset, ref_lines: int,
                workflow_violations=(), merge_conflicts=()) -> float:
    paths = changes.all_changed_paths.union(workflow_violations)
    score = 1.0
    if any(matches(p, track.forbidden_paths) for p in paths):
        score -= 0.5
    if any(not matches(p, track.allowed_paths) for p in paths):
        score -= 0.3
    if merge_conflicts:
        score -= 0.2
    ratio = changes.changed_lines / max(ref_lines, 1)
    score -= min(0.3, max(0.0, ratio - 1.8) * 0.15)
    return max(0.0, score)


def parse_review(response: str) -> tuple[str, list[str]]:
    lines = response.splitlines()
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None:
        return "INVALID", []
    match = re.match(r"^VERDICT:\s*(PASS|BLOCK)\b", lines[first], re.I)
    verdict = match[1].upper() if match else "INVALID"
    items = []
    current = []
    for line in lines[first + 1:]:
        if not line.strip() or re.match(r"^\s*(?:[-*]|\d+\.)\s+", line):
            if current:
                items.append("\n".join(current))
                current = []
        if line.strip():
            current.append(line)
    if current:
        items.append("\n".join(current))
    return verdict, items


def merge_reviews(responses: list[str]) -> str:
    verdicts = {parse_review(text)[0] for text in responses}
    verdict = "BLOCK" if "BLOCK" in verdicts else "PASS" if "PASS" in verdicts else "INVALID"
    return "\n\n".join([f"VERDICT: {verdict}", *responses])


def _hit(rule: Finding, items: list[str]) -> bool:
    return any(
        any(k.casefold() in item for k in rule.any_keywords)
        and (not rule.file_hints or any(f.casefold() in item for f in rule.file_hints))
        for item in items
    )


def score_reviews(cases: tuple[ReviewCase, ...], responses: dict[str, str]) -> tuple[Score, list[CaseResult]]:
    correct = tp = fp = fn = negatives = 0
    required = found = optional = bonus = 0.0
    results = []
    for case in cases:
        text = responses.get(case.id, "")
        verdict, items = parse_review(text)
        items = [s.casefold() for s in items]
        result = CaseResult(case.id, case.expected_verdict, verdict, [], [], text)
        results.append(result)
        correct += verdict == case.expected_verdict
        if case.expected_verdict == "BLOCK":
            tp += verdict == "BLOCK"
            fn += verdict != "BLOCK"
            for rule in case.required_findings:
                required += rule.weight
                if _hit(rule, items):
                    found += rule.weight
                    result.required_hits.append(rule.id)
        else:
            negatives += 1
            fp += verdict == "BLOCK"
        for rule in case.optional_findings:
            optional += rule.weight
            if _hit(rule, items):
                bonus += rule.weight
                result.optional_hits.append(rule.id)
    return Score(
        pass_rate=correct / len(cases),
        review_f1=2 * tp / (2 * tp + fp + fn) if tp + fp + fn else 0.0,
        false_block_rate=fp / negatives if negatives else 0.0,
        finding_recall=found / required if required else 1.0,
        optional_hit_rate=bonus / optional if optional else 1.0,
    ), results
