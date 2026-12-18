"""Built-in workflow orchestration. Fan-outs join in declaration order, not finish order."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from .adapters import ASTRA_MODEL, AgyAdapter, AstraAdapter, MockAdapter
from .models import AgentCallResult, Changeset, ReviewCase, RunReport, Score, SliceSpec, TrackSpec
from .scoring import cleanliness, merge_reviews, parse_review, quota, score_reviews
from .snapshot import apply_changes, diff, matches, reference_changes, snapshot
from .tracks import check_source, golden_review, hidden_tests, run_tests, sandbox

NEON = "gemini-4-neon-high"
WORKER = "gemini-helium-high"
SCOUT = "gemini-helium-medium"
REVIEWER = "gemini-helium-xhigh"
SOLO = {
    "solo-neon-xhigh": "gemini-4-neon-xhigh",
    "solo-helium-high": WORKER,
    "solo-helium-medium": SCOUT,
    "solo-helium-xhigh": REVIEWER,
    "solo-astra-high": ASTRA_MODEL,
    "opus-review": "claude-opus-5-5-high",
}
ZERG = "neon-plan-helium-zerg"
PIPELINE = "neon-helium-astra-review"
WORKFLOWS = (*SOLO, ZERG, PIPELINE)
READ_ONLY = "Read only. Do not modify any files. "


def _parallel(function, items):
    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        return list(pool.map(function, items))


def _call(model: str, phase: str, cwd: Path, prompt: str, timeout: float, mock: bool, *,
          review=False, edits=None, allowed_paths=(), response="VERDICT: PASS") -> AgentCallResult:
    if mock:
        adapter = MockAdapter(model, edits=edits, allowed_paths=allowed_paths, response=response)
    elif model == ASTRA_MODEL:
        adapter = AstraAdapter("review", "xhigh") if review else AstraAdapter("run", "high")
    else:
        adapter = AgyAdapter(model)
    call = adapter.run(cwd, prompt, timeout)
    call.phase = phase
    return call


def merge_slices(track: TrackSpec, cwd: Path, report: RunReport,
                 workers: list[tuple[SliceSpec, AgentCallResult, Changeset]]) -> None:
    # Audit even failed workers, then resolve conflicts before writing either side.
    touches = Counter()
    valid = []
    violations = set(report.workflow_violations)
    for part, call, changes in workers:
        report.calls.append(call)
        paths = changes.all_changed_paths
        invalid = {p for p in paths if not matches(p, part.allowed_paths)
                   or not matches(p, track.allowed_paths) or matches(p, track.forbidden_paths)}
        violations.update(invalid)
        if not call.ok or call.timed_out:
            report.failed_slices.append(part.id)
            continue
        touches.update(paths)
        valid.append((changes, paths - invalid))
    conflicts = {path for path, count in touches.items() if count > 1}
    report.merge_conflicts = sorted(conflicts)
    report.workflow_violations = sorted(violations)
    for changes, paths in valid:
        apply_changes(cwd, changes, paths - conflicts)


def _zerg(track: TrackSpec, cwd: Path, report: RunReport, reference: Changeset,
          timeout: float, mock: bool) -> None:
    baseline = snapshot(cwd)

    def investigate(model, phase, instruction):
        with sandbox(cwd) as copy:
            call = _call(model, phase, copy, READ_ONLY + instruction + "\n\n" + track.prompt,
                         timeout, mock, response="Follow the task contract.")
            return call, diff(baseline, snapshot(copy)).all_changed_paths

    def scout(directory):
        return investigate(SCOUT, f"scout:{directory}",
                           f"Investigate {directory}/ for relevant bugs. Report concise evidence.")

    notes = []
    if track.scout_dirs:
        for call, paths in _parallel(scout, track.scout_dirs):
            report.calls.append(call)
            report.workflow_violations.extend(paths)
            if call.ok:
                notes.append(f"{call.phase}: {call.response}")
    if track.parallel_slices:
        brief = "Coordinate these independent workers. Give a concise integration brief:\n" + "\n".join(
            f"{s.title}: {s.prompt} (only {', '.join(s.allowed_paths)})" for s in track.parallel_slices)
    else:
        brief = "Diagnose and propose a minimal implementation plan. Do not implement.\n" + "\n".join(notes)
    planner, paths = investigate(NEON, "plan", brief)
    report.calls.append(planner)
    report.workflow_violations.extend(paths)
    task = track.prompt + ("\n\nPlanning notes:\n" + planner.response if planner.ok else "")
    if not track.parallel_slices:
        report.calls.append(_call(WORKER, "implement", cwd, task, timeout, mock, edits=reference))
        return

    def worker(part: SliceSpec):
        with sandbox(cwd) as copy:
            prompt = (f"{task}\n\nImplement only this slice: {part.prompt}\n"
                      f"Edit ONLY: {', '.join(part.allowed_paths)}. Other workers handle the rest.")
            call = _call(WORKER, f"slice:{part.id}", copy, prompt, timeout, mock,
                         edits=reference, allowed_paths=part.allowed_paths)
            return part, call, diff(baseline, snapshot(copy))

    merge_slices(track, cwd, report, _parallel(worker, track.parallel_slices))
    report.smoke = run_tests(cwd, track.smoke_test_dir)
    if not report.smoke.perfect:
        details = report.smoke.runner_error or report.smoke.details or str(report.smoke)
        prompt = f"{track.prompt}\n\nFix the integrated implementation. Smoke failure:\n{details}"
        report.calls.append(_call(WORKER, "integration-fix", cwd, prompt, timeout, mock, edits=reference))
        report.smoke = run_tests(cwd, track.smoke_test_dir)


def _coding(track: TrackSpec, workflow: str, timeout: float, mock: bool) -> RunReport:
    reference = reference_changes(track)
    report = RunReport(track.id, workflow, Score(0), reference_diff_lines=reference.changed_lines)
    with sandbox(track.root / "template") as cwd:
        baseline = snapshot(cwd)
        start = perf_counter()
        if workflow in SOLO:
            report.calls.append(_call(SOLO[workflow], "implement", cwd, track.prompt, timeout,
                                      mock, edits=reference))
        else:
            _zerg(track, cwd, report, reference, timeout, mock)
        if workflow == PIPELINE:
            proposal = snapshot(cwd)
            patch = diff(baseline, proposal).unified_diff
            prompt = (READ_ONLY + "Review this implementation. First line VERDICT: PASS or VERDICT: BLOCK. "
                      "Block only on verified P0/P1 defects; cite file:line.\n\nTask:\n"
                      f"{track.prompt}\n\nUnified diff:\n{patch}")
            with sandbox(cwd) as copy:
                review = _call(ASTRA_MODEL, "review", copy, prompt, timeout, mock, review=True)
                report.workflow_violations.extend(diff(proposal, snapshot(copy)).all_changed_paths)
            report.calls.append(review)
            if review.ok and parse_review(review.response)[0] == "BLOCK":
                prompt = f"{track.prompt}\n\nFix verified blocking issues:\n{review.response}"
                report.calls.append(_call(WORKER, "rework", cwd, prompt, timeout, mock, edits=reference))
        report.score.wall_seconds = perf_counter() - start
        changes = diff(baseline, snapshot(cwd))
        report.changed_paths = sorted(changes.all_changed_paths)
        report.changed_lines = changes.changed_lines
        report.unified_diff = changes.unified_diff
        report.workflow_violations = sorted(set(report.workflow_violations))
        report.score.cleanliness = cleanliness(track, changes, reference.changed_lines,
                                               report.workflow_violations, report.merge_conflicts)
        # No agent or worker may still be running when this directory becomes visible.
        report.hidden = hidden_tests(track, cwd)
        report.score.pass_rate = report.hidden.pass_rate
    return report


def _review(track: TrackSpec, workflow: str, timeout: float, mock: bool) -> RunReport:
    models = (REVIEWER, ASTRA_MODEL) if workflow == PIPELINE else (SOLO.get(workflow, REVIEWER),)

    def review_case(case: ReviewCase):
        golden = golden_review(track, case) if mock else ""

        def reviewer(model):
            # Separate copies even for dual review: one reviewer cannot influence the other.
            with sandbox(track.root / case.dir, review=True) as cwd:
                return _call(model, "review", cwd, track.prompt, timeout, mock, review=True, response=golden)

        calls = _parallel(reviewer, models) if len(models) > 1 else [reviewer(models[0])]
        for call in calls:
            call.phase = f"review:{case.id}"
        texts = [c.response if c.ok else "" for c in calls]
        return case.id, calls, merge_reviews(texts) if len(texts) > 1 else texts[0]

    start = perf_counter()
    if workflow in (ZERG, PIPELINE):
        rows = _parallel(review_case, track.cases)
    else:
        rows = list(map(review_case, track.cases))
    elapsed = perf_counter() - start
    score, results = score_reviews(track.cases, {name: text for name, _, text in rows})
    score.wall_seconds = elapsed
    return RunReport(track.id, workflow, score, [call for _, calls, _ in rows for call in calls], results)


def run_workflow(track: TrackSpec, workflow: str, timeout: float = 240, mock: bool = False) -> RunReport:
    if workflow not in WORKFLOWS:
        raise ValueError(f"Unknown workflow: {workflow}")
    with check_source(track):
        execute = _coding if track.kind == "coding" else _review
        report = execute(track, workflow, timeout, mock)
        report.score.shared_gemini_usd_eq, report.score.external_astra_calls = quota(report.calls)
        return report
