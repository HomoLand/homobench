"""Track loading, isolated unittest execution, and golden self-checks."""

import json
import math
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from .adapters import run_process
from .models import Finding, ReviewCase, SliceSpec, TestResult, TrackSpec, TuringScene
from .scoring import cleanliness, score_reviews, score_turing
from .snapshot import (IGNORE, apply_changes, diff, matches, reference_changes, snapshot,
                       source_hash, temporary_dir)

TRACKS_DIR = Path(__file__).resolve().parents[1] / "tracks"


def discover_tracks(root: Path = TRACKS_DIR) -> dict[str, Path]:
    # Discovery stays useful while a track is still under construction. Validate on use.
    return {p.parent.name: p.parent for p in sorted(root.glob("*/track.json")) if p.is_file()}


def _require(condition, message: str):
    if not condition:
        raise ValueError(message)


def _text(value, key: str) -> str:
    _require(isinstance(value, str) and value.strip(), f"Expected nonempty string: {key}")
    return value


def _path(value) -> str:
    name = _text(value, "path")
    _require(not any(c in name for c in "\\:\0") and
             all(part not in ("", ".", "..", ".git") for part in name.split("/")),
             f"Expected POSIX relative path: {name!r}")
    return name


def _strings(values, key: str, *, paths=False, required=False) -> tuple[str, ...]:
    _require(isinstance(values, list) and (values or not required), f"Expected list: {key}")
    return tuple(_path(v) if paths else _text(v, key) for v in values)


def _records(values, key: str):
    _require(isinstance(values, list), f"Expected list: {key}")
    seen = set()
    for item in values:
        _require(isinstance(item, dict), f"Invalid {key} entry")
        name = _text(item.get("id"), f"{key}.id")
        _require(re.fullmatch(r"[\w.-]+", name) and name not in (".", "..") and name not in seen,
                 f"Invalid or duplicate {key} id: {name}")
        seen.add(name)
        yield item


def _findings(case: dict, key: str) -> tuple[Finding, ...]:
    rules = []
    for rule in _records(case.get(key), key):
        weight = rule.get("weight")
        _require(type(weight) in (float, int) and math.isfinite(weight) and weight > 0,
                 f"Invalid weight: {rule['id']}")
        severity = rule.get("severity")
        if key == "required_findings":
            _text(severity, "severity")
        rules.append(Finding(rule["id"], weight,
                             _strings(rule.get("any_keywords"), "any_keywords", required=True),
                             _strings(rule.get("file_hints", []), "file_hints"), severity))
    return tuple(rules)


def _cases(root: Path, data: dict) -> tuple[ReviewCase, ...]:
    cases = []
    for item in _records(data.get("cases"), "cases"):
        name = item["id"]
        directory = _path(item.get("dir"))
        _require(directory == f"cases/{name}", f"Unexpected case directory: {directory}")
        for filename in ("PR_CONTEXT.md", "PR_DIFF.patch"):
            _require((root / directory / filename).is_file(), f"Missing {directory}/{filename}")
        _require((root / "reference_reviews" / f"{name}.md").is_file(), f"Missing golden review: {name}")
        _require(item.get("expected_verdict") in ("PASS", "BLOCK"), f"Invalid verdict: {name}")
        cases.append(ReviewCase(name, _text(item.get("title"), "title"), directory,
                                item["expected_verdict"], _findings(item, "required_findings"),
                                _findings(item, "optional_findings")))
    _require(cases, "No review cases")
    return tuple(cases)


def _scenes(root: Path, data: dict) -> tuple[TuringScene, ...]:
    scenes = []
    for item in _records(data.get("scenes"), "scenes"):
        name = item["id"]
        facts = _findings(item, "required_facts")
        _require(facts, f"No required facts: {name}")
        low, high = item.get("min_chars"), item.get("max_chars")
        _require(type(low) is int and type(high) is int and 0 <= low <= high, f"Invalid length bounds: {name}")
        _require((root / "reference_responses" / f"{name}.md").is_file(), f"Missing golden response: {name}")
        scenes.append(TuringScene(name, _text(item.get("title"), "title"), _text(item.get("prompt"), "prompt"),
                                  facts, _strings(item.get("meme_keywords"), "meme_keywords"),
                                  _strings(item.get("spam_keywords"), "spam_keywords"), low, high))
    _require(scenes, "No turing scenes")
    return tuple(scenes)


def load_track(root: Path) -> TrackSpec:
    root = root.resolve()
    data = json.loads((root / "track.json").read_text(encoding="utf-8-sig"))
    _require(isinstance(data, dict) and data.get("id") == root.name, "Track id must match directory")
    _require(data.get("kind") in ("coding", "review", "turing"), "Invalid track kind")
    expected = {"t1_state_machine": "coding", "t2_parallel_hub": "coding", "t3_repo_debug": "coding",
                "t4_review_audit": "review", "t5_mini_kv_engine": "coding", "t6_homo_turing": "turing",
                "t7_brownfield_feature_evolution": "coding",
                "t8_consensus_chaos_engine": "coding",
                "t9_optimizing_compiler": "coding",
                "t10_cost_query_optimizer": "coding",
                "t11_perf_optimizer": "coding"}.get(root.name)
    if expected:
        _require(data["kind"] == expected, f"{root.name} must be a {expected} track")
    prompt = _text((root / "prompt.md").read_text(encoding="utf-8-sig"), "prompt.md")
    common = (root, root.name, _text(data.get("title"), "title"), data["kind"], prompt)
    if data["kind"] == "turing":
        return TrackSpec(*common, description=_text(data.get("description"), "description"), scenes=_scenes(root, data))
    if data["kind"] == "review":
        cases = _cases(root, data)
        _require(not any(case.id in prompt for case in cases), "Case id leaked in review prompt")
        return TrackSpec(*common, cases=cases)

    _require("reference_diff_lines" not in data, "reference_diff_lines is computed, not configured")
    allowed = _strings(data.get("allowed_paths"), "allowed_paths", paths=True, required=True)
    forbidden = _strings(data.get("forbidden_paths"), "forbidden_paths", paths=True)
    smoke = _path(data.get("smoke_test_dir"))
    hidden = _path(data.get("hidden_test_dir"))
    _require(not matches(hidden, ("template", "reference")), "Hidden tests must be outside public files")
    scouts = _strings(data.get("scout_dirs", []), "scout_dirs", paths=True)
    for folder in ["template", "reference", hidden, f"template/{smoke}",
                   *(f"template/{d}" for d in scouts)]:
        _require((root / folder).is_dir(), f"Missing directory: {folder}")
    _require(not (root / "template" / "__hidden_tests__").exists(), "Reserved test directory in template")
    slices = []
    assigned = []
    for item in _records(data.get("parallel_slices"), "parallel_slices"):
        paths = _strings(item.get("allowed_paths"), "slice.allowed_paths", paths=True, required=True)
        for path in paths:
            _require(matches(path, allowed) and not matches(path, forbidden), f"Invalid slice path: {path}")
            _require(not matches(path, assigned) and not any(matches(p, (path,)) for p in assigned),
                     f"Overlapping slice path: {path}")
            assigned.append(path)
        slices.append(SliceSpec(item["id"], _text(item.get("title"), "title"), paths,
                                _text(item.get("prompt"), "slice.prompt")))
    if root.name == "t2_parallel_hub":
        _require(3 <= len(slices) <= 4, "T2 requires 3–4 slices")
    if root.name in ("t1_state_machine", "t3_repo_debug"):
        _require(not slices, "T1 and T3 must not define slices")
    return TrackSpec(*common, description=_text(data.get("description"), "description"),
                     allowed_paths=allowed, forbidden_paths=forbidden, smoke_test_dir=smoke,
                     hidden_test_dir=hidden, parallel_slices=tuple(slices), scout_dirs=scouts,
                     reference_deletions=_strings(data.get("reference_deletions", []),
                                                  "reference_deletions", paths=True))


@contextmanager
def check_source(track: TrackSpec):
    before = source_hash(track.root)
    try:
        yield
    finally:
        if source_hash(track.root) != before:
            raise RuntimeError(f"Source track changed during run: {track.id}")


@contextmanager
def sandbox(source: Path, *, review: bool = False):
    with temporary_dir("hb_review_" if review else "homobench_") as cwd:
        shutil.copytree(source, cwd, dirs_exist_ok=True, ignore=IGNORE)
        if not review:
            # Use the index as the baseline, without relying on a configured git identity.
            for args in (["init", "-q"], ["-c", "core.autocrlf=false", "add", "-f", "."]):
                result = run_process(["git", *args], cwd, 30)
                if result.returncode:
                    raise RuntimeError(f"git {args}: {result.stderr}")
        yield cwd


# The result travels over a separate file, not stdout (which tests can freely write).
_RUNNER = r'''
import json, os, sys, unittest
from pathlib import Path
sys.path.insert(0, os.getcwd())

class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.passed = 0
        self.test_ids = []
    def startTest(self, test):
        super().startTest(test)
        self.test_ids.append(test.id())
    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1

loader = unittest.TestLoader()
suite = loader.discover(sys.argv[1])
result = Result()
suite.run(result)
data = dict(tests_run=result.testsRun, passed=result.passed,
            failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped),
            discovery_errors=len(loader.errors),
            test_ids=result.test_ids,
            details="\n".join(str(t) + "\n" + msg for t, msg in result.failures + result.errors)[:12000])
Path(sys.argv[2]).write_text(json.dumps(data), encoding="utf-8")
'''

_DISCOVER_IDS = r'''
import json, os, sys, unittest
from pathlib import Path
sys.path.insert(0, os.getcwd())

def collect(suite, out):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            collect(item, out)
        else:
            out.append(item.id())

loader = unittest.TestLoader()
suite = loader.discover(sys.argv[1])
ids = []
collect(suite, ids)
Path(sys.argv[2]).write_text(json.dumps({"ids": ids, "errors": len(loader.errors)}), encoding="utf-8")
'''


def _sanitized_env(cwd: Path) -> dict[str, str]:
    allowed = ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(PYTHONPATH=str(cwd), PYTHONIOENCODING="utf-8")
    return env


def run_tests(cwd: Path, directory: str, timeout: float = 60) -> TestResult:
    cwd = cwd.resolve()
    env = _sanitized_env(cwd)
    with temporary_dir("hb_test_") as temp:
        output = temp / "result.json"
        try:
            proc = run_process([sys.executable, "-I", "-B", "-c", _RUNNER, directory, str(output)],
                               cwd, timeout, env=env)
            if proc.returncode:
                return TestResult(runner_error=proc.stderr[-4000:] or f"exit {proc.returncode}")
            return TestResult(**json.loads(output.read_text(encoding="utf-8")))
        except subprocess.TimeoutExpired:
            return TestResult(timed_out=True, runner_error=f"Timeout after {timeout}s")
        except (OSError, ValueError, TypeError) as exc:
            return TestResult(runner_error=str(exc))


def expected_hidden_test_ids(track: TrackSpec, timeout: float = 60) -> frozenset[str]:
    """Discover the authoritative hidden test ID set against the clean official template."""
    with sandbox(track.root / "template", review=True) as cwd:
        target = cwd / "__hidden_tests__"
        shutil.copytree(track.root / track.hidden_test_dir, target, ignore=IGNORE)
        env = _sanitized_env(cwd.resolve())
        with temporary_dir("hb_disc_") as temp:
            output = temp / "ids.json"
            proc = run_process([sys.executable, "-I", "-B", "-c", _DISCOVER_IDS, target.name, str(output)],
                               cwd.resolve(), timeout, env=env)
            if proc.returncode:
                raise RuntimeError(f"Failed to discover hidden test IDs for {track.id}: {proc.stderr[-1000:]}")
            data = json.loads(output.read_text(encoding="utf-8"))
            if data.get("errors") or not data.get("ids"):
                raise RuntimeError(f"Invalid hidden test discovery for {track.id}: {data}")
            return frozenset(data["ids"])


def hidden_tests(track: TrackSpec, cwd: Path) -> TestResult:
    target = cwd / "__hidden_tests__"
    if target.exists():
        return TestResult(runner_error="Reserved test path already present")
    shutil.copytree(track.root / track.hidden_test_dir, target, ignore=IGNORE)
    return run_tests(cwd, target.name)


def golden_review(track: TrackSpec, case: ReviewCase) -> str:
    return (track.root / "reference_reviews" / f"{case.id}.md").read_text(encoding="utf-8-sig")


def golden_response(track: TrackSpec, scene: TuringScene) -> str:
    return (track.root / "reference_responses" / f"{scene.id}.md").read_text(encoding="utf-8-sig")


def verify_track(track: TrackSpec) -> str:
    with check_source(track):
        if track.kind == "turing":
            score, results = score_turing(track.scenes, {s.id: golden_response(track, s) for s in track.scenes})
            _require(score.pass_rate >= 0.85 and score.turing_fact_retention == 1 and score.turing_anti_slop >= 0.9,
                     f"Golden response mismatch: {score}")
            return f"{len(results)} golden responses, score={score.pass_rate:.2%}"
        if track.kind == "review":
            score, results = score_reviews(track.cases, {c.id: golden_review(track, c) for c in track.cases})
            _require(score.pass_rate == score.finding_recall == score.optional_hit_rate == 1,
                     f"Golden review mismatch: {score}")
            return f"{len(results)} golden reviews"
        with sandbox(track.root / "template") as cwd:
            baseline = hidden_tests(track, cwd)
            _require(baseline.valid and baseline.failures + baseline.errors > 0,
                     f"Template must fail real hidden tests: {baseline}")
        with sandbox(track.root / "template") as cwd:
            before = snapshot(cwd)
            reference = reference_changes(track)
            apply_changes(cwd, reference)
            edits = diff(before, snapshot(cwd))
            _require(cleanliness(track, edits, reference.changed_lines) == 1, "Reference is not clean")
            smoke = run_tests(cwd, track.smoke_test_dir)
            _require(smoke.perfect, f"Reference smoke: {smoke}")
            hidden = hidden_tests(track, cwd)
            _require(hidden.perfect, f"Reference hidden: {hidden}")
            return f"smoke={smoke.tests_run} hidden={hidden.tests_run} reference_diff_lines={edits.changed_lines}"
