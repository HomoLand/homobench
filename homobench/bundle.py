"""Bundle v1 transport, zero-agent replay and the static Arena leaderboard."""

import hashlib
import json
import math
import platform
import re
import subprocess
import urllib.request
import uuid
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .auth import api_endpoint, saved_token
from .models import AgentCallResult, RegradeReport, Score, SubmissionBundle
from .recipes import load_recipe, parse_recipe, recipe_fingerprint, validate_compatibility
from .scoring import cleanliness, price_calls, score_reviews, score_turing
from .snapshot import (apply_changes, diff, reference_changes, snapshot, track_version_hash,
                       validate_external_changeset)
from .tracks import TRACKS_DIR, check_source, discover_tracks, expected_hidden_test_ids, hidden_tests, load_track, sandbox

MAX_UPLOAD = 2_097_152
TRACE_NOTICE = ("Scores verified independently; wall clock, tokens, and model/harness trace are "
                "self-declared unless trust_tier is official.")
TRACE_FIELDS = ("phase", "harness", "model", "effort", "duration_seconds", "input_tokens",
                "output_tokens", "thinking_tokens", "cache_read_tokens", "reported_cost_usd", "ok", "timed_out",
                "external_quota")
AUTHOR_FIELDS = ("author_github_login", "author_avatar_url", "author_profile_url")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def write_json(path, data):
    path = Path(path)
    text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def _read(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list) or not data["runs"]:
        raise ValueError("Expected a nonempty runs array")
    # Reject isolated JSON surrogate escapes, NaN and infinities even in display metadata.
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return data


def _mock(data):
    def marked(obj):
        return any(str(obj.get(k, "")).strip().casefold() == "mock" for k in ("harness", "backend"))

    return (data.get("mock") is not False
            or any(marked(c) for run in data["runs"] for c in run["calls"])
            or any(marked(node) for recipe in data.get("recipes", {}).values()
                   for node in (*recipe["nodes"].values(), *recipe.get("reviewers", []))))


def _trace(data: dict) -> AgentCallResult:
    if not isinstance(data, dict):
        raise ValueError("Expected call trace")
    # Never forward agent responses, stderr or other private fields to the leaderboard.
    call = AgentCallResult(**{k: data[k] for k in (*TRACE_FIELDS, "backend") if k in data})
    call.harness = call.harness or call.backend
    if (not all(isinstance(s, str) for s in (call.phase, call.harness, call.model, call.backend))
            or (call.effort is not None and not isinstance(call.effort, str))
            or any(type(flag) is not bool for flag in (call.ok, call.timed_out, call.external_quota))):
        raise ValueError("Invalid trace fields")
    _number(call.duration_seconds)
    if call.reported_cost_usd is not None:
        _number(call.reported_cost_usd)
    for count in (call.input_tokens, call.output_tokens, call.thinking_tokens, call.cache_read_tokens):
        if count is not None and (type(count) is not int or count < 0):
            raise ValueError("Invalid token count")
    return call


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Expected a finite nonnegative number")
    return value


def _fields(call, keys=TRACE_FIELDS):
    return {key: getattr(call, key) for key in keys}


def _author_fields(data):
    fields = {key: data[key] for key in AUTHOR_FIELDS if data.get(key) is not None}
    if any(not isinstance(v, str) or (k.endswith("_url") and v and not v.startswith("https://"))
           for k, v in fields.items()):
        raise ValueError("Invalid GitHub author metadata")
    return fields


def pack_run(run_json_path, out_path, author, notes="", allow_mock_for_test=False, *,
             author_github_login=None, author_avatar_url=None, author_profile_url=None) -> SubmissionBundle:
    data = _read(run_json_path)
    if not author.strip():
        raise ValueError("Author is required")
    mock = _mock(data)
    if mock and not allow_mock_for_test:
        raise ValueError("Cannot pack a mock run")
    bundle = SubmissionBundle(
        bundle_version=1, submission_id="sub_" + uuid.uuid4().hex[:16], created_at=_now(),
        author=author.strip(), notes=notes, mock=mock, trust_tier="pending",
        environment=dict(homobench_version=data.get("version", __version__), python_version=platform.python_version(),
                         platform=platform.system(), harness_versions={}),
        track_hashes={}, recipes={}, runs=[],
    )
    bundle.update(_author_fields(data))
    bundle.update(_author_fields(dict(author_github_login=author_github_login, author_avatar_url=author_avatar_url,
                                      author_profile_url=author_profile_url)))
    tracks = discover_tracks(TRACKS_DIR)
    for row in data["runs"]:
        track_id = row["track"]
        track = load_track(tracks[track_id])
        digest = track_version_hash(track.root)
        if row.get("track_hash") and row["track_hash"] != digest:
            raise ValueError(f"Track changed since run: {track_id}")
        bundle["track_hashes"][track_id] = digest
        rid = row.get("recipe_id") or row["workflow"]
        spec = data.get("recipes", {}).get(rid) or row.get("recipe")
        if spec is None and not re.fullmatch(r"[\w-]+", rid):
            raise ValueError("Missing recipe metadata")
        recipe = parse_recipe(spec) if spec is not None else load_recipe(rid)
        validate_compatibility(recipe, track)
        fingerprint = recipe_fingerprint(recipe)
        if rid != recipe.id or (row.get("recipe_fingerprint") and row["recipe_fingerprint"] != fingerprint):
            raise ValueError(f"Recipe changed since run: {rid}")
        bundle["recipes"][rid] = recipe.to_dict()
        capable = row.get("regrade_capable") is True
        run = dict(track_id=track_id, track_kind=track.kind, recipe_id=rid, recipe_fingerprint=fingerprint,
                   regrade_capable=capable, claimed_score=row["score"],
                   calls=[_fields(_trace(c), (*TRACE_FIELDS, "backend")) for c in row["calls"]],
                   workflow_violations=row.get("workflow_violations", []), merge_conflicts=row.get("merge_conflicts", []),
                   case_responses={})
        responses = {case["id"]: case["response"] for case in row.get("cases", [])}
        if track.kind == "turing":
            run["scene_responses"] = responses
            run["case_results"] = row["cases"]  # Worker preview; replay uses only scene_responses.
        elif track.kind == "review":
            run["case_responses"] = responses
        if capable and track.kind == "coding":
            template = track.root / "template"
            validate_external_changeset(row["changes"], snapshot(template), template)
            run["changes"] = row["changes"]
        elif not capable:
            run["unified_diff"] = row.get("unified_diff", "")
        bundle["runs"].append(run)
    write_json(out_path, bundle)
    return bundle


def _preflight(bundle, allow_hash_mismatch):
    if type(bundle.get("bundle_version")) is not int or bundle["bundle_version"] != 1:
        raise ValueError("Expected Bundle v1")
    if _mock(bundle):
        raise ValueError("Bundle must explicitly set mock=false and contain no mock calls or nodes")
    if bundle.get("trust_tier") == "rejected":
        raise ValueError("Submission was rejected")
    if not all(isinstance(bundle.get(k), str) and bundle[k].strip() for k in ("submission_id", "created_at", "author")):
        raise ValueError("Missing submission metadata")
    _author_fields(bundle)
    tracks = discover_tracks(TRACKS_DIR)
    recipes = {key: parse_recipe(data) for key, data in bundle["recipes"].items()}
    seen = set()
    prepared = []
    for row in bundle["runs"]:
        tid, rid = row["track_id"], row["recipe_id"]
        if (tid, rid) in seen:
            raise ValueError("Duplicate track/recipe pair")
        seen.add((tid, rid))
        if row.get("regrade_capable") is not True:
            raise ValueError(f"{tid}/{rid} is not regrade-capable")
        track = load_track(tracks[tid])  # Never interpolate an untrusted ID into a path.
        matches = bundle["track_hashes"].get(tid) == track_version_hash(track.root)
        if not matches and not allow_hash_mismatch:
            raise ValueError(f"Track hash mismatch: {tid}")
        recipe = recipes[rid]
        validate_compatibility(recipe, track)
        if recipe.id != rid or recipe_fingerprint(recipe) != row["recipe_fingerprint"]:
            raise ValueError(f"Invalid recipe fingerprint or ID: {rid}")
        if not isinstance(row["calls"], list):
            raise ValueError("Invalid calls")
        calls = [_trace(c) for c in row["calls"]]
        for field in ("workflow_violations", "merge_conflicts"):
            paths = row.get(field, [])
            if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                raise ValueError(f"Invalid {field}")
        _number(row["claimed_score"].get("wall_seconds", 0))
        if track.kind == "coding":
            if "unified_diff" in row:
                raise ValueError("Replayable coding runs must only contain changes, not unified_diff")
            template = track.root / "template"
            validate_external_changeset(row["changes"], snapshot(template), template)
        else:
            turing = track.kind == "turing"
            responses = row["scene_responses" if turing else "case_responses"]
            expected = {case.id for case in (track.scenes if turing else track.cases)}
            if (not isinstance(responses, dict) or not all(isinstance(v, str) for v in responses.values())
                    or responses.keys() - expected or (turing and responses.keys() != expected)
                    or row.get("changes") not in (None, {"added": {}, "modified": {}, "deleted": []})):
                raise ValueError(f"Invalid {track.kind} payload")
        prepared.append((row, track, recipe, calls))
    return prepared


def _grade(row, track, calls):
    cases = []
    patch = ""
    lines = reference = 0
    if track.kind == "turing":
        score, cases = score_turing(track.scenes, row["scene_responses"])
    elif track.kind == "review":
        score, cases = score_reviews(track.cases, row["case_responses"])
    else:
        # No git initialization or agent: only a fresh copy, the validated edits and trusted tests.
        with check_source(track), sandbox(track.root / "template", review=True) as cwd:
            baseline = snapshot(cwd)
            edits = validate_external_changeset(row["changes"], baseline, cwd)
            apply_changes(cwd, edits)
            changes = diff(baseline, snapshot(cwd))
            patch, lines = changes.unified_diff, changes.changed_lines
            reference = reference_changes(track).changed_lines
            clean = cleanliness(track, changes, reference, row.get("workflow_violations", []),
                                row.get("merge_conflicts", []))
            expected_ids = expected_hidden_test_ids(track)
            hidden = hidden_tests(track, cwd)
            if (hidden.runner_error or not hidden.tests_run or not 0 <= hidden.passed <= hidden.tests_run
                    or hidden.discovery_errors or hidden.tests_run != len(expected_ids)
                    or set(hidden.test_ids) != expected_ids):
                raise ValueError(
                    f"Hidden test integrity check failed for {track.id} "
                    f"(ran={hidden.tests_run}, expected={len(expected_ids)}, discovery_errors={hidden.discovery_errors})"
                )
            score = Score(hidden.pass_rate, cleanliness=clean, passed_tests=hidden.passed, total_tests=hidden.tests_run)
    claimed = row["claimed_score"]
    score.wall_seconds = claimed.get("wall_seconds", 0)
    price_calls(score, calls)
    for cost in (score.shared_gemini_usd_eq, score.estimated_total_usd):
        if cost is not None:
            _number(cost)
    mismatches = []
    for key in ("passed_tests", "total_tests", "timed_out"):
        actual = getattr(score, key)
        if key in claimed and (type(claimed[key]) is not type(actual) or claimed[key] != actual):
            mismatches.append(key)
    for key in ("pass_rate", "cleanliness", "review_f1", "turing_fact_retention", "turing_anti_slop", "turing_meme_balance"):
        actual, value = getattr(score, key), claimed.get(key)
        if (actual is None) != (value is None) or (actual is not None and
                (type(value) not in (float, int) or abs(actual - value) > 1e-4)):
            mismatches.append(key)
    return dict(score=asdict(score), changed_lines=lines, reference_diff_lines=reference,
                unified_diff=patch, case_results=[asdict(c) for c in cases]), mismatches


def _entry(bundle, row, track, recipe, calls, result):
    sid = bundle["submission_id"]
    return dict(entry_id=f"{sid}::{track.id}::{recipe.id}", submission_id=sid, created_at=bundle["created_at"],
                author=bundle["author"], trust_tier="diff-verified", track_id=track.id, track_kind=track.kind,
                recipe_id=recipe.id, recipe_name=recipe.name, recipe_fingerprint=row["recipe_fingerprint"],
                topology=recipe.topology, harnesses=sorted({c.harness for c in calls}),
                models=sorted({c.model for c in calls}), recipe=recipe.to_dict(), submission_count=1,
                trace_notice=TRACE_NOTICE, failed_calls=sum(not c.ok for c in calls),
                calls=[_fields(c) for c in calls], **_author_fields(bundle), **result)


def regrade_bundle(bundle_path, allow_hash_mismatch=False) -> RegradeReport:
    report = RegradeReport(submission_id="", trust_tier="rejected", tampered=False, errors=[],
                           verified_entries=[], runs=[])
    try:
        bundle = _read(bundle_path)
        if isinstance(bundle.get("submission_id"), str):
            report["submission_id"] = bundle["submission_id"]
        prepared = _preflight(bundle, allow_hash_mismatch)
        if allow_hash_mismatch:
            report["errors"].append("Hash override: diagnostics only")
        entries = []
        for row, track, recipe, calls in prepared:
            result, mismatches = _grade(row, track, calls)
            report["runs"].append(dict(track_id=track.id, recipe_id=recipe.id, tampered=bool(mismatches), **result))
            if mismatches:
                report["tampered"] = True
                report["errors"].append(f"{track.id}/{recipe.id}: claimed score mismatch: {', '.join(mismatches)}")
            entries.append(_entry(bundle, row, track, recipe, calls, result))
        if not report["errors"]:
            report.update(trust_tier="diff-verified", verified_entries=entries)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, OverflowError,
            subprocess.SubprocessError) as error:
        report["errors"].append(str(error))
    if report["errors"]:
        report["error"] = "; ".join(report["errors"])
    return report


def build_leaderboard(submission_paths, out_path):
    """Regrade raw submissions; never trust a tier or verified_entries supplied by the author."""
    if isinstance(submission_paths, (str, Path)):
        submission_paths = [submission_paths]
    entries = {}
    seen_submissions: dict[str, str] = {}
    for source in map(Path, submission_paths):
        paths = sorted(source.glob("*.bundle.json")) if source.is_dir() else [source]
        for path in paths:
            file_digest = hashlib.sha256(path.read_bytes()).hexdigest()
            report = regrade_bundle(path)
            sid = report.get("submission_id")
            prev = None
            if sid and report["verified_entries"]:
                prev = seen_submissions.get(sid)
                if prev is not None and prev != file_digest:
                    raise ValueError(f"Conflicting duplicate submission_id across files: {sid}")
                seen_submissions[sid] = file_digest
            for entry in report["verified_entries"]:
                eid = entry["entry_id"]
                if eid in entries:
                    if prev != file_digest:
                        raise ValueError(f"Conflicting duplicate entry_id across submissions: {eid}")
                    continue
                entries[eid] = entry
    submissions = defaultdict(set)
    for entry in entries.values():
        submissions[entry["recipe_fingerprint"]].add(entry["submission_id"])
    for entry in entries.values():
        entry["submission_count"] = len(submissions[entry["recipe_fingerprint"]])
    tracks = [load_track(root) for root in discover_tracks(TRACKS_DIR).values()]
    def _track_sort_key(t):
        m = re.match(r"^t(\d+)_", t.id, re.I)
        return (1 if t.kind == "turing" else 0, int(m.group(1)) if m else 9999, t.id)
    tracks.sort(key=_track_sort_key)
    payload = dict(schema_version=2, generated_at=_now(), source="static",
                   tracks=[dict(id=t.id, title=t.title, kind=t.kind) for t in tracks], entries=list(entries.values()))
    write_json(out_path, payload)
    return payload


def submit_bundle(bundle_path, endpoint, timeout=30, token=None):
    with Path(bundle_path).open("rb") as stream:
        raw = stream.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise ValueError("Bundle exceeds 2 MB upload limit")
    endpoint = api_endpoint(endpoint)
    request = urllib.request.Request(endpoint + "/api/submissions", data=raw, method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
    token = token or saved_token(endpoint)
    if token:
        if not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
            raise ValueError("Invalid Arena token")
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)
