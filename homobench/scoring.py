"""Deterministic grading; no calls to a judge model."""

import math
import re
from dataclasses import replace
from statistics import mean

from .models import (AgentCallResult, CaseResult, Changeset, Finding, ReviewCase, SceneResult,
                     Score, TrackSpec, TuringScene)
from .snapshot import matches

PRICES = {
    "gemini-helium-": (1.5, 7.5, 0.075),
    "gemini-4-hydrogen-": (1.5, 7.5, 0.075),
    "gemini-4-neon-": (3, 15, 0.15),
    "gemini-4-carbon-": (4, 20, 0.20),
    "claude-opus-5-5-": (4, 20, 0.40),
    "claude-sonnet-5-5-": (2, 10, 0.20),
    "gpt-6.3-astra": (8.0, 40.0, 0.40),
    "openai-codex/gpt-6.3-astra": (8.0, 40.0, 0.40),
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
    reported = 0.0
    unpriced = []
    for call in calls:
        cost = call.reported_cost_usd
        if type(cost) in (float, int) and math.isfinite(cost) and cost >= 0:
            reported += cost
        else:
            unpriced.append(replace(call, external_quota=False))
    estimate, _ = quota(unpriced)
    return (None if estimate is None else reported + estimate), sum(c.external_quota for c in calls)


def price_calls(score: Score, calls: list[AgentCallResult]) -> None:
    score.timed_out = any(c.timed_out for c in calls)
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


_CLICHES = ("总而言之", "值得注意的是", "综上所述", "让我们一起", "赋能", "抓手", "不可或缺", "众所周知")


def _anti_slop(text: str) -> float:
    hits = sum(text.count(phrase) for phrase in _CLICHES)
    hits += all(word in text for word in ("首先", "其次", "最后"))
    hits += len(re.findall(r"(?m)^(?:\d+\.|-) \*\*", text)) >= 3
    hits += text.count("——") >= 3
    return max(0.0, 1.0 - 0.15 * hits)


def _meme_balance(scene: TuringScene, text: str) -> float:
    folded = text.casefold()
    memes = sum(word in folded for word in {k.casefold() for k in scene.meme_keywords})
    spam = sum(folded.count(word) for word in {k.casefold() for k in scene.spam_keywords})
    base = 0.4 if not memes else max(0.4, 1.0 - 0.15 * max(0, memes - 5))
    if spam >= 2:
        base -= 0.25 * spam
    if not scene.min_chars <= len(text.strip()) <= scene.max_chars:
        base -= 0.25
    return max(0.0, base)


def score_turing(scenes: tuple[TuringScene, ...], responses: dict[str, str]) -> tuple[Score, list[SceneResult]]:
    results = []
    for scene in scenes:
        text = responses.get(scene.id, "")
        if not text.strip():
            results.append(SceneResult(scene.id, scene.title, text, [], 0.0, 0.0, 0.0, 0.0))
            continue
        folded = text.casefold()
        hits = [rule for rule in scene.required_facts if any(k.casefold() in folded for k in rule.any_keywords)]
        facts = sum(r.weight for r in hits) / sum(r.weight for r in scene.required_facts)
        style, balance = _anti_slop(text), _meme_balance(scene, text)
        overall = 0.40 * facts + 0.35 * style + 0.25 * balance
        results.append(SceneResult(scene.id, scene.title, text, [r.id for r in hits],
                                   facts, style, balance, overall))
    return Score(pass_rate=mean(r.score for r in results),
                 turing_fact_retention=mean(r.fact_retention for r in results),
                 turing_anti_slop=mean(r.anti_slop_score for r in results),
                 turing_meme_balance=mean(r.meme_balance for r in results)), results
