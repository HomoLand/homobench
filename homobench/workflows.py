"""Built-in workflow orchestration. Fan-outs join in declaration order, not finish order."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from .adapters import ADAPTERS, ASTRA_MODEL, AgyAdapter, MockAdapter, make_adapter
from .models import (AgentCallResult, Changeset, NodeSpec, RecipeSpec, ReviewCase, RunReport,
                     Score, SliceSpec, TrackSpec, TuringScene)
from .recipes import load_recipe, recipe_fingerprint, review_nodes, validate_compatibility
from .scoring import cleanliness, merge_reviews, parse_review, price_calls, score_reviews, score_turing
from .snapshot import (apply_changes, diff, encode_changeset, matches, reference_changes, snapshot,
                       temporary_dir, track_version_hash)
from .tracks import check_source, golden_response, golden_review, hidden_tests, run_tests, sandbox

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


def _call(node: NodeSpec, phase: str, cwd: Path, prompt: str, timeout: float, mock: bool, *,
          review=False, edits=None, allowed_paths=(), response="VERDICT: PASS") -> AgentCallResult:
    if mock or node.harness == "mock":
        adapter = MockAdapter(node.model, edits=edits, allowed_paths=allowed_paths, response=response)
    else:
        adapter = make_adapter(node, read_only=review)
    call = adapter.run(cwd, prompt, timeout or None)
    call.phase = phase
    call.effort = call.effort or node.effort
    if mock:
        # Preserve the simulated harness separately from the actual (always mock) backend.
        call.harness = node.harness
        call.external_quota = ADAPTERS[node.harness].external_quota
        if node.harness == "agy":
            call.effort = AgyAdapter.model_effort(node.model, node.effort)
        elif node.harness == "astra":
            call.effort = node.effort or "high"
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


def _planned(track: TrackSpec, recipe: RecipeSpec, cwd: Path, report: RunReport, reference: Changeset,
             timeout: float, mock: bool) -> None:
    baseline = snapshot(cwd)
    nodes = recipe.nodes
    zerg = recipe.topology in ("plan_zerg", "pipeline_review")
    slices = track.parallel_slices if zerg else ()

    def investigate(model, phase, instruction):
        with sandbox(cwd) as copy:
            call = _call(model, phase, copy, READ_ONLY + instruction + "\n\n" + track.prompt,
                         timeout, mock, review=True, response="Follow the task contract.")
            return call, diff(baseline, snapshot(copy)).all_changed_paths

    def scout(directory):
        return investigate(nodes["scout"], f"scout:{directory}",
                           f"Investigate {directory}/ for relevant bugs. Report concise evidence.")

    notes = []
    directories = track.scout_dirs if zerg else ()
    if recipe.topology == "scout_plan_code":
        directories = track.scout_dirs or (".",)
    if directories:
        for call, paths in _parallel(scout, directories):
            report.calls.append(call)
            report.workflow_violations.extend(paths)
            if call.ok:
                notes.append(f"{call.phase}: {call.response}")
    if slices:
        brief = "Coordinate these independent workers. Give a concise integration brief:\n" + "\n".join(
            f"{s.title}: {s.prompt} (only {', '.join(s.allowed_paths)})" for s in slices)
        if notes:
            brief += "\n" + "\n".join(notes)
    else:
        brief = "Diagnose and propose a minimal implementation plan. Do not implement.\n" + "\n".join(notes)
    planner, paths = investigate(nodes["plan"], "plan", brief)
    report.calls.append(planner)
    report.workflow_violations.extend(paths)
    task = track.prompt + ("\n\nPlanning notes:\n" + planner.response if planner.ok else "")
    if not slices:
        report.calls.append(_call(nodes["code"], "implement", cwd, task, timeout, mock, edits=reference))
        return

    def worker(part: SliceSpec):
        with sandbox(cwd) as copy:
            prompt = (f"{task}\n\nImplement only this slice: {part.prompt}\n"
                      f"Edit ONLY: {', '.join(part.allowed_paths)}. Other workers handle the rest.")
            call = _call(nodes["code"], f"slice:{part.id}", copy, prompt, timeout, mock,
                         edits=reference, allowed_paths=part.allowed_paths)
            return part, call, diff(baseline, snapshot(copy))

    merge_slices(track, cwd, report, _parallel(worker, slices))
    report.smoke = run_tests(cwd, track.smoke_test_dir)
    if not report.smoke.perfect:
        details = report.smoke.runner_error or report.smoke.details or str(report.smoke)
        prompt = f"{track.prompt}\n\nFix the integrated implementation. Smoke failure:\n{details}"
        report.calls.append(_call(nodes["code"], "integration-fix", cwd, prompt, timeout, mock, edits=reference))
        report.smoke = run_tests(cwd, track.smoke_test_dir)


def _coding(track: TrackSpec, recipe: RecipeSpec, timeout: float, mock: bool) -> RunReport:
    reference = reference_changes(track)
    nodes = recipe.nodes
    report = RunReport(track.id, recipe.id, Score(0), reference_diff_lines=reference.changed_lines)
    with sandbox(track.root / "template") as cwd:
        baseline = snapshot(cwd)
        start = perf_counter()
        if recipe.topology in ("solo", "dual_review"):
            report.calls.append(_call(nodes["code"], "implement", cwd, track.prompt, timeout,
                                      mock, edits=reference))
        else:
            _planned(track, recipe, cwd, report, reference, timeout, mock)
        if recipe.topology == "pipeline_review" or (recipe.topology == "dual_review" and recipe.reviewers):
            proposal = snapshot(cwd)
            patch = diff(baseline, proposal).unified_diff
            prompt = (READ_ONLY + "Review this implementation. First line VERDICT: PASS or VERDICT: BLOCK. "
                      "Block only on verified P0/P1 defects; cite file:line.\n\nTask:\n"
                      f"{track.prompt}\n\nUnified diff:\n{patch}")

            def audit(node):
                with sandbox(cwd) as copy:
                    call = _call(node, "review", copy, prompt, timeout, mock, review=True)
                    return call, diff(proposal, snapshot(copy)).all_changed_paths

            reviews = ([audit(nodes["review"])] if recipe.topology == "pipeline_review"
                       else _parallel(audit, recipe.reviewers))
            for call, paths in reviews:
                report.calls.append(call)
                report.workflow_violations.extend(paths)
            texts = [call.response for call, _ in reviews if call.ok]
            response = texts[0] if len(texts) == 1 else merge_reviews(texts)
            if parse_review(response)[0] == "BLOCK":
                prompt = f"{track.prompt}\n\nFix verified blocking issues:\n{response}"
                report.calls.append(_call(nodes.get("rework", nodes["code"]), "rework", cwd, prompt,
                                          timeout, mock, edits=reference))
        report.score.wall_seconds = perf_counter() - start
        changes = diff(baseline, snapshot(cwd))
        try:
            report.changes = encode_changeset(changes)
            report.regrade_capable = True
        except UnicodeDecodeError:
            pass  # Keep the legacy display diff, but never replay lossy text.
        report.changed_paths = sorted(changes.all_changed_paths)
        report.changed_lines = changes.changed_lines
        report.unified_diff = changes.unified_diff
        report.workflow_violations = sorted(set(report.workflow_violations))
        report.score.cleanliness = cleanliness(track, changes, reference.changed_lines,
                                               report.workflow_violations, report.merge_conflicts)
        # No agent or worker may still be running when this directory becomes visible.
        report.hidden = hidden_tests(track, cwd)
        report.score.pass_rate = report.hidden.pass_rate
        report.score.passed_tests = report.hidden.passed
        report.score.total_tests = report.hidden.tests_run
    return report


def _review(track: TrackSpec, recipe: RecipeSpec, timeout: float, mock: bool) -> RunReport:
    models = review_nodes(recipe)

    def review_case(case: ReviewCase):
        def reviewer(model):
            golden = golden_review(track, case) if mock or model.harness == "mock" else ""
            # Separate copies even for dual review: one reviewer cannot influence the other.
            with sandbox(track.root / case.dir, review=True) as cwd:
                return _call(model, "review", cwd, track.prompt, timeout, mock, review=True, response=golden)

        calls = _parallel(reviewer, models) if len(models) > 1 else [reviewer(models[0])]
        for call in calls:
            call.phase = f"review:{case.id}"
        texts = [c.response if c.ok else "" for c in calls]
        return case.id, calls, merge_reviews(texts) if len(texts) > 1 else texts[0]

    start = perf_counter()
    if recipe.topology != "solo":
        rows = _parallel(review_case, track.cases)
    else:
        rows = list(map(review_case, track.cases))
    elapsed = perf_counter() - start
    score, results = score_reviews(track.cases, {name: text for name, _, text in rows})
    score.wall_seconds = elapsed
    return RunReport(track.id, recipe.id, score, [call for _, calls, _ in rows for call in calls], results,
                     regrade_capable=True)


def _turing(track: TrackSpec, recipe: RecipeSpec, timeout: float, mock: bool) -> RunReport:
    node = recipe.nodes.get("code") or recipe.nodes["review"]

    def respond(scene: TuringScene):
        golden = golden_response(track, scene) if mock or node.harness == "mock" else ""
        with temporary_dir("hb_scene_") as cwd:
            cwd.chmod(0o500)
            try:
                return _call(node, f"scene:{scene.id}", cwd, track.prompt + "\n\n" + scene.prompt,
                             timeout, mock, review=True, response=golden)
            finally:
                cwd.chmod(0o700)

    start = perf_counter()
    if recipe.topology in ("plan_zerg", "pipeline_review"):
        calls = _parallel(respond, track.scenes)
    else:
        calls = list(map(respond, track.scenes))
    elapsed = perf_counter() - start
    responses = {scene.id: call.response for scene, call in zip(track.scenes, calls)}
    score, results = score_turing(track.scenes, responses)
    score.wall_seconds = elapsed
    return RunReport(track.id, recipe.id, score, calls, results, regrade_capable=True)


def run_recipe(track: TrackSpec, recipe: RecipeSpec, timeout: float = 900, mock: bool = False) -> RunReport:
    validate_compatibility(recipe, track)
    with check_source(track):
        execute = {"coding": _coding, "review": _review, "turing": _turing}[track.kind]
        report = execute(track, recipe, timeout, mock)
        report.recipe_id = recipe.id
        report.recipe_fingerprint = recipe_fingerprint(recipe)
        report.recipe = recipe
        report.track_hash = track_version_hash(track.root)
        price_calls(report.score, report.calls)
        return report


def run_workflow(track: TrackSpec, workflow: str, timeout: float = 900, mock: bool = False) -> RunReport:
    if workflow not in WORKFLOWS:
        raise ValueError(f"Unknown workflow: {workflow}")
    return run_recipe(track, load_recipe(workflow), timeout, mock)
