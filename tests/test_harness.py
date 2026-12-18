"""Self-contained tests: never run an installed agent or use the live track tree."""

import io
import json
import os
import stat
import subprocess
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from homobench import cli
from homobench.adapters import ASTRA_MODEL, AgyAdapter, AstraAdapter, MockAdapter
from homobench.models import AgentCallResult, Changeset, Finding, RunReport, Score
from homobench.scoring import cleanliness, merge_reviews, parse_review, quota, score_reviews
from homobench.snapshot import (apply_changes, diff, matches, reference_changes, snapshot,
                                source_hash, temporary_dir)
from homobench.tracks import check_source, load_track, run_tests, verify_track
from homobench.workflows import (PIPELINE, REVIEWER, SCOUT, WORKER, WORKFLOWS, ZERG,
                                 merge_slices, run_workflow)


def put(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="")


def coding(root):
    folder = root / "t2_parallel_hub"
    slices = [dict(id=name, title=name, allowed_paths=[f"src/{name}.py"], prompt=f"Handle {name}")
              for name in ("modify", "add", "remove")]
    data = dict(id=folder.name, title="Tiny", kind="coding", description="Three changes",
                allowed_paths=["src"], forbidden_paths=["tests", "src/locked"],
                smoke_test_dir="tests", hidden_test_dir="hidden_tests", parallel_slices=slices,
                reference_deletions=["src/remove.py"])
    put(folder / "track.json", json.dumps(data))
    put(folder / "prompt.md", "Implement the feature in src only.")
    put(folder / "template/src/__init__.py", "")
    put(folder / "template/src/modify.py", "value = 0\n")
    put(folder / "template/src/remove.py", "# obsolete\n")
    put(folder / "template/tests/test_smoke.py", """import unittest
from src.modify import value
class Smoke(unittest.TestCase):
    def test_type(self): self.assertIsInstance(value, int)
""")
    put(folder / "hidden_tests/test_secret.py", """import unittest
from pathlib import Path
from src.modify import value
class Hidden(unittest.TestCase):
    def test_modify(self): self.assertEqual(value, 42)
    def test_add(self): self.assertTrue(Path('src/add.py').is_file())
    def test_remove(self): self.assertFalse(Path('src/remove.py').exists())
""")
    put(folder / "reference/src/modify.py", "value = 42\n")
    put(folder / "reference/src/add.py", "# new\n")
    return load_track(folder)


def review(root):
    folder = root / "t4_review_audit"
    cases = []
    for name, verdict, body in [("secret_bug", "BLOCK", "- AUTH.py:5 Revoke token"),
                                ("secret_clean", "PASS", ""),
                                ("secret_bloat", "PASS", "* loader.py:9 简化")]:
        case = dict(id=name, title=name, dir="cases/" + name, expected_verdict=verdict,
                    required_findings=[], optional_findings=[])
        if verdict == "BLOCK":
            case["required_findings"].append(dict(id="bypass", severity="P0", weight=2,
                                                   any_keywords=["revoke", "吊销"], file_hints=["auth.py"]))
        if name == "secret_bloat":
            case["optional_findings"].append(dict(id="simple", weight=1, any_keywords=["简化"],
                                                   file_hints=["loader.py"]))
        cases.append(case)
        for file in ("PR_CONTEXT.md", "PR_DIFF.patch", "source.py"):
            put(folder / case["dir"] / file, "# neutral")
        put(folder / f"reference_reviews/{name}.md", f"VERDICT: {verdict}\n{body}")
    put(folder / "track.json", json.dumps(dict(id=folder.name, title="Review", kind="review", cases=cases)))
    put(folder / "prompt.md", "Review the change read-only.")
    return load_track(folder)


class TempTest(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_dir("hb_fixture_"))


class SnapshotTests(TempTest):
    def test_changes_apply_and_boundaries(self):
        for name in (".git/HEAD", "src/__pycache__/ignored", "stale.pyc"):
            put(self.root / name, "ignored")
        put(self.root / "src/a", "-- heading\nline\n")
        put(self.root / "gone", "last")
        before = snapshot(self.root)
        self.assertEqual(set(before), {"src/a", "gone"})
        after = {"src/a": b"++ heading\nline\n", "new": b"\xff\n", "empty": b""}
        changes = diff(before, after)
        self.assertEqual(changes.changed_lines, 4)
        self.assertEqual(changes.deleted, {"gone"})
        self.assertEqual(changes.all_changed_paths, {"src/a", "gone", "empty", "new"})
        self.assertIn("--- a/gone\n+++ /dev/null", changes.unified_diff)
        self.assertIn("+++ b/empty", changes.unified_diff)
        apply_changes(self.root, changes)
        self.assertEqual(snapshot(self.root), after)
        self.assertTrue(matches("src/a/b", ("src",)))
        self.assertTrue(matches("src", ("src",)))
        self.assertFalse(matches("src_extra/a", ("src",)))
        self.assertFalse(matches("tests/test_smoke.py.bak", ("tests/test_smoke.py",)))
        with patch("homobench.snapshot.MAX_DIFF", 20):
            capped = diff(before, after)
        self.assertIn("truncated", capped.unified_diff)
        self.assertEqual(capped.changed_lines, changes.changed_lines)

    def test_read_only_cleanup(self):
        with temporary_dir() as folder:
            path = folder / ".git/objects/file"
            put(path, "object")
            path.chmod(stat.S_IREAD)
        self.assertFalse(folder.exists())

    def test_source_guard_and_reference(self):
        track = coding(self.root)
        self.assertEqual(reference_changes(track).changed_lines, 4)
        with self.assertRaisesRegex(RuntimeError, "Source track changed"):
            with check_source(track):
                put(track.root / "prompt.md", "changed")

    def test_schema(self):
        track = coding(self.root)
        path = track.root / "track.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for bad in ("../src", "src\\file", "src/modify.py/child", "src_extra", "C:/src"):
            data["parallel_slices"][1]["allowed_paths"] = [bad]
            put(path, json.dumps(data))
            with self.subTest(path=bad), self.assertRaises(ValueError):
                load_track(track.root)


class RunnerTests(TempTest):
    def test_structured_results_with_noise_and_discovery_error(self):
        put(self.root / "src/value.py", "value = 42")
        put(self.root / "tests/test_cases.py", """import os, unittest
from pathlib import Path
from src.value import value
print('Ran 1000 tests\\nOK')
class Cases(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(Path(os.environ['PYTHONPATH']), Path.cwd())
        self.assertEqual(value, 42)
    def test_bad(self): self.fail('断言')
    def test_error(self): raise ValueError('error')
    @unittest.skip('skip')
    def test_skip(self): pass
""")
        result = run_tests(self.root, "tests")
        self.assertEqual((result.tests_run, result.passed, result.failures, result.errors, result.skipped),
                         (4, 1, 1, 1, 1))
        self.assertEqual(result.pass_rate, 0.25)
        self.assertIn("断言", result.details)
        put(self.root / "tests/test_broken.py", "import nonexistent_hb_import")
        result = run_tests(self.root, "tests")
        self.assertEqual(result.discovery_errors, 1)
        self.assertEqual(result.pass_rate, 0)

    def test_empty_runner_failure_timeout(self):
        (self.root / "tests").mkdir()
        self.assertFalse(run_tests(self.root, "tests").perfect)
        put(self.root / "tests/test_issue.py", "import os; os._exit(5)")
        self.assertTrue(run_tests(self.root, "tests").runner_error)
        put(self.root / "tests/test_issue.py", "import time; time.sleep(60)")
        timed = run_tests(self.root, "tests", timeout=0.3)
        self.assertTrue(timed.timed_out)
        self.assertEqual(timed.pass_rate, 0)

    def test_verifier_rejects_discovery_failure_or_baseline_pass(self):
        track = coding(self.root)
        for source in ("import nonexistent_hb_import", "import unittest\nclass T(unittest.TestCase):\n def test_ok(self): pass"):
            put(track.root / "hidden_tests/test_secret.py", source)
            with self.assertRaisesRegex(ValueError, "Template must fail"):
                verify_track(track)


class ScoringTests(TempTest):
    def test_cleanliness(self):
        track = coding(self.root)
        valid = Changeset(added={"src/new": b"x"}, changed_lines=18)
        self.assertEqual(cleanliness(track, valid, 10), 1)
        self.assertAlmostEqual(cleanliness(track, valid, 10, ["tests/test_smoke.py"]), 0.2)
        self.assertAlmostEqual(cleanliness(track, valid, 10, ["src/locked/file"]), 0.5)
        self.assertAlmostEqual(cleanliness(track, valid, 10, ["src2/new"], ["src/a"]), 0.5)
        valid.changed_lines = 28
        self.assertAlmostEqual(cleanliness(track, valid, 10), 0.85)
        self.assertAlmostEqual(cleanliness(track, valid, 0), 0.7)
        self.assertEqual(cleanliness(track, valid, 1, ["tests/a"], ["b"]), 0)

    def test_finding_boundaries_weight_f1_and_false_blocks(self):
        bug, clean, bloat = review(self.root).cases
        extra = Finding("other", 1, ("other",))
        bug = replace(bug, required_findings=(*bug.required_findings, extra))
        responses = {bug.id: "\nverdict: block\n- auth.py:3 other\n* revoke\n",
                     clean.id: "VERDICT: BLOCK", bloat.id: "VERDICT: PASS\nloader.py\n\n简化"}
        score, _ = score_reviews((bug, clean, bloat), responses)
        self.assertEqual(score.finding_recall, 1 / 3)
        self.assertEqual(score.optional_hit_rate, 0)
        self.assertEqual(score.review_f1, 2 / 3)
        self.assertEqual(score.false_block_rate, 0.5)
        self.assertEqual(score.pass_rate, 2 / 3)
        responses[bug.id] = "Preamble\nVERDICT: BLOCK\n1. AUTH.PY:12\n   吊销\n2. other"
        score, results = score_reviews((bug, clean, bloat), responses)
        self.assertEqual(results[0].verdict, "INVALID")
        self.assertEqual(score.finding_recall, 1)
        self.assertEqual(score.review_f1, 0)
        self.assertEqual(score.pass_rate, 1 / 3)

    def test_strict_verdict_and_dual_review(self):
        for text in ("", " VERDICT: BLOCK", "VERDICT: PASSED", "note: VERDICT: BLOCK"):
            self.assertEqual(parse_review(text)[0], "INVALID")
        for a, b, expected in [("PASS", "BLOCK", "BLOCK"), ("PASS", "NONE", "PASS"), ("X", "Y", "INVALID")]:
            responses = [f"VERDICT: {a}\n- first", f"VERDICT: {b}\n- second"]
            merged = merge_reviews(responses)
            self.assertEqual(parse_review(merged)[0], expected)
            for text in responses:
                self.assertIn(text, merged)

    def test_quota(self):
        external = AgentCallResult(False, external_quota=True)
        for prefix, price in [("gemini-helium", 9.075), ("gemini-4-hydrogen", 9.075),
                              ("gemini-4-neon", 18.15), ("gemini-4-carbon", 24.2),
                              ("claude-opus-5-5", 24.4), ("claude-sonnet-5-5", 12.2)]:
            call = AgentCallResult(True, model=prefix + "-high", input_tokens=10**6,
                                   output_tokens=10**6, cache_read_tokens=10**6)
            cost, count = quota([call, external])
            self.assertAlmostEqual(cost, price)
            self.assertEqual(count, 1)
        self.assertEqual(quota([external, AgentCallResult(True, model=WORKER)]), (None, 1))


class AdapterTests(TempTest):
    def test_agy_warnings_tokens_errors(self):
        result = dict(result="你好", usage=dict(input_tokens=123, output_tokens=0, cache_read_input_tokens=3))
        proc = subprocess.CompletedProcess([], 0, "warning {ignored}\n" + json.dumps(result, indent=2), "")
        with patch("homobench.adapters.run_process", return_value=proc) as execute:
            call = AgyAdapter(WORKER).run(self.root, "task", 9)
            self.assertEqual(execute.call_args.args[0][1:], ["-p", "task", "--model", WORKER,
                             "--dangerously-skip-permissions", "--disable-slash-commands",
                             "--output-format", "json", "--print-timeout", "9s"])
            self.assertTrue(call.ok)
            self.assertFalse(call.external_quota)
            self.assertEqual(call.response, "你好")
            self.assertEqual((call.input_tokens, call.output_tokens, call.cache_read_tokens), (123, 0, 3))
            self.assertIsNone(call.thinking_tokens)
            for output in ("not JSON", '{"is_error": true, "result":"no"}', "{}"):
                proc.stdout = output
                self.assertFalse(AgyAdapter(WORKER).run(self.root, "task").ok)

    def test_astra_full_output_unique_external_files(self):
        script = self.root / "fake astra.py"
        cwd = self.root / "sandbox"
        cwd.mkdir()
        put(script, """import sys, json
from pathlib import Path
args = sys.argv
src = Path(args[args.index('--prompt-file') + 1])
out = Path(args[args.index('--output') + 1])
assert args[1:4] == ['review', '--effort', 'xhigh']
assert Path(args[args.index('--cwd') + 1]) == Path.cwd()
assert not out.exists() and not src.is_relative_to(Path.cwd()) and not out.is_relative_to(Path.cwd())
text = src.read_text(encoding='utf-8')
if text != 'missing': out.write_text('VERDICT: BLOCK\\n' + text + str(out), encoding='utf-8')
print(json.dumps(dict(ok=True, verdict='PASS',last_message_preview='wrong')))
""")
        with patch.dict(os.environ, ASTRA_SCRIPT=str(script)):
            adapter = AstraAdapter("review", "xhigh")
            text = "审" * 2000
            a, b = [adapter.run(cwd, text) for _ in range(2)]
            self.assertTrue(a.ok and b.ok and a.external_quota)
            self.assertIsNone(a.input_tokens)
            self.assertTrue(a.response.startswith("VERDICT: BLOCK\n" + text))
            self.assertNotEqual(a.response, b.response)
            self.assertFalse(Path(a.response.split(text)[1]).parent.exists())
            self.assertFalse(adapter.run(cwd, "missing").ok)
        self.assertEqual(snapshot(cwd), {})

    def test_timeout_kills_descendant_before_return(self):
        # Child holds a loopback port. Rebinding immediately detects a surviving orphan.
        import socket
        child = ("import socket,time,pathlib; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); "
                 "pathlib.Path('ready').write_text(str(s.getsockname()[1])); time.sleep(30)")
        script = self.root / "sleep.py"
        put(script, f"""import subprocess,sys,time
subprocess.Popen([sys.executable, '-c', {child!r}], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(30)
""")
        with patch.dict(os.environ, ASTRA_SCRIPT=str(script)):
            result = AstraAdapter().run(self.root, "wait", timeout=1.5)
        self.assertTrue(result.timed_out and not result.ok)
        self.assertLess(result.duration_seconds, 10)
        port = int((self.root / "ready").read_text(encoding="utf-8"))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))


class WorkflowTests(TempTest):
    def test_parallel_audit_discard_failed_edits_and_conflict(self):
        track = coding(self.root)
        original = MockAdapter.run
        barrier = threading.Barrier(3, timeout=10)

        def simulate(adapter, cwd, prompt, timeout):
            self.assertFalse((cwd / "__hidden_tests__").exists())
            if adapter.allowed_paths:
                barrier.wait()
                if "src/modify.py" in adapter.allowed_paths:
                    adapter.violation = "tests/test_smoke.py"
                elif "src/add.py" in adapter.allowed_paths:
                    adapter.violation = "src/modify.py"
                else:
                    adapter.fail = True
                    adapter.violation = "rogue"
            return original(adapter, cwd, prompt, timeout)

        with patch.object(MockAdapter, "run", simulate):
            report = run_workflow(track, ZERG, mock=True)
        self.assertEqual(report.merge_conflicts, ["src/modify.py"])
        self.assertEqual(report.failed_slices, ["remove"])
        self.assertEqual(report.workflow_violations, ["rogue", "src/modify.py", "tests/test_smoke.py"])
        self.assertEqual(report.changed_paths, ["src/add.py"])
        self.assertEqual(report.score.pass_rate, 1 / 3)
        self.assertAlmostEqual(report.score.cleanliness, 0)

    def test_timeout_slice_and_track_forbidden(self):
        track = coding(self.root)
        part = replace(track.parallel_slices[0], allowed_paths=("src",))
        report = RunReport(track.id, ZERG, Score(0))
        merge_slices(track, self.root, report, [
            (part, AgentCallResult(True), Changeset(added={"src/locked/a": b"bad", "src/a": b"ok"})),
            (track.parallel_slices[1], AgentCallResult(False, timed_out=True),
             Changeset(added={"src/add.py": b"partial"})),
        ])
        self.assertEqual(report.workflow_violations, ["src/locked/a"])
        self.assertEqual(report.failed_slices, ["add"])
        self.assertEqual(snapshot(self.root / "src"), {"a": b"ok"})

    def test_smoke_fixup_is_bounded_and_preserves_audit(self):
        track = coding(self.root)
        original = MockAdapter.run

        def simulate(adapter, cwd, prompt, timeout):
            if "src/modify.py" in adapter.allowed_paths:
                adapter.violation = "tests/rogue.py"
                adapter.edits = Changeset(modified={"src/modify.py": b"value = None\n"})
            return original(adapter, cwd, prompt, timeout)

        with patch.object(MockAdapter, "run", simulate):
            result = run_workflow(track, ZERG, mock=True)
        self.assertEqual([c.phase for c in result.calls].count("integration-fix"), 1)
        self.assertTrue(result.smoke.perfect)
        self.assertEqual(result.score.pass_rate, 1)
        self.assertAlmostEqual(result.score.cleanliness, 0.2)
        self.assertNotIn("tests/rogue.py", result.changed_paths)
        self.assertEqual(result.workflow_violations, ["tests/rogue.py"])

    def test_design_plan_is_read_only_and_execution_has_own_index(self):
        track = replace(coding(self.root), parallel_slices=())
        original = MockAdapter.run
        index = self.root / "parent-index"

        def simulate(adapter, cwd, prompt, timeout):
            self.assertTrue((cwd / ".git/index").is_file())
            if adapter.model == WORKER:
                self.assertFalse((cwd / "planner-file").exists())
                self.assertIn("design notes", prompt)
            else:
                adapter.response = "design notes"
                adapter.violation = "planner-file"
            return original(adapter, cwd, prompt, timeout)

        with patch.dict(os.environ, GIT_INDEX_FILE=str(index)), patch.object(MockAdapter, "run", simulate):
            result = run_workflow(track, ZERG, mock=True)
        self.assertFalse(index.exists())
        self.assertEqual([c.phase for c in result.calls], ["plan", "implement"])
        self.assertEqual(result.workflow_violations, ["planner-file"])
        self.assertEqual(result.score.pass_rate, 1)

    def test_scout_fanout_diff_review_and_bounded_rework(self):
        track = replace(coding(self.root), parallel_slices=(), scout_dirs=("src", "tests"))
        original = MockAdapter.run
        barrier = threading.Barrier(2, timeout=10)

        def simulate(adapter, cwd, prompt, timeout):
            self.assertNotIn(str(track.root), prompt)
            self.assertTrue((cwd / ".git").is_dir())
            self.assertFalse((cwd / "__hidden_tests__").exists())
            if adapter.model == SCOUT:
                barrier.wait()
                adapter.response = "scout evidence"
            if adapter.model == "gemini-4-neon-high":
                self.assertEqual(prompt.count("scout evidence"), 2)
            if adapter.model == ASTRA_MODEL:
                self.assertIn("+++ b/src/modify.py", prompt)
                self.assertIn("--- a/src/remove.py", prompt)
                adapter.response = "VERDICT: BLOCK\n- src/modify.py:1 bug"
            return original(adapter, cwd, prompt, timeout)

        with patch.object(MockAdapter, "run", simulate):
            report = run_workflow(track, PIPELINE, mock=True)
        self.assertEqual([c.phase for c in report.calls],
                         ["scout:src", "scout:tests", "plan", "implement", "review", "rework"])
        self.assertEqual(report.score.external_astra_calls, 1)
        self.assertEqual(report.score.pass_rate, 1)

    def test_dual_anonymity_and_model_selection(self):
        track = review(self.root)
        original = MockAdapter.run
        directories = set()
        barrier = threading.Barrier(6, timeout=10)

        def simulate(adapter, cwd, prompt, timeout):
            self.assertTrue(cwd.name.startswith("hb_review_"))
            self.assertEqual(set(snapshot(cwd)), {"PR_DIFF.patch", "PR_CONTEXT.md", "source.py"})
            self.assertFalse((cwd / ".git").exists())
            self.assertEqual(prompt, track.prompt)
            self.assertNotIn("secret_", str(cwd))
            directories.add(cwd)
            barrier.wait()
            return original(adapter, cwd, prompt, timeout)

        with patch.object(MockAdapter, "run", simulate):
            report = run_workflow(track, PIPELINE, mock=True)
        self.assertEqual(len(directories), 6)
        self.assertTrue(all(not p.exists() for p in directories))
        self.assertEqual([c.model for c in report.calls], [REVIEWER, ASTRA_MODEL] * 3)
        self.assertEqual(report.score.external_astra_calls, 3)
        self.assertEqual(report.score.review_f1, 1)
        high = run_workflow(track, "solo-helium-high", mock=True)
        self.assertEqual({c.model for c in high.calls}, {WORKER})

    def test_cli_matrix_and_golden_verification(self):
        self.enterContext(patch.object(cli, "TRACKS_DIR", self.root))
        output = self.enterContext(redirect_stdout(io.StringIO()))
        self.assertEqual(cli.main(["list"]), 0)
        code = coding(self.root)
        audit = review(self.root)
        digest = source_hash(self.root)
        self.assertEqual(cli.main(["verify-tracks"]), 0)
        self.assertIn("PASS t2_parallel_hub", output.getvalue())
        self.assertIn("PASS t4_review_audit", output.getvalue())
        self.assertEqual(digest, source_hash(self.root))
        path = self.root / "results/run.json"
        self.assertEqual(cli.main(["run", "--tracks", f"{code.id},{audit.id}", "--workflows",
                                   ",".join(WORKFLOWS), "--mock", "--out", str(path)]), 0)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["runs"]), 16)
        for row in data["runs"]:
            self.assertEqual(row["score"]["pass_rate"], 1)
            self.assertEqual(row["score"]["shared_gemini_usd_eq"], 0)
            if row["track"] == code.id:
                self.assertEqual(row["score"]["cleanliness"], 1)
                self.assertEqual(row["reference_diff_lines"], row["changed_lines"])
            else:
                self.assertEqual(row["score"]["optional_hit_rate"], 1)
                self.assertEqual(row["score"]["finding_recall"], 1)
        md = path.with_suffix(".md").read_text(encoding="utf-8")
        for item in (*WORKFLOWS, code.id, audit.id, "False block", "Review F1"):
            self.assertIn(item, md)
        with redirect_stdout(io.StringIO()) as report:
            self.assertEqual(cli.main(["report", str(path), "--out", str(self.root / "copy.md")]), 0)
            self.assertEqual(report.getvalue(), md)
        self.assertEqual((self.root / "copy.md").read_text(encoding="utf-8"), md)
        put(audit.root / "reference_reviews/secret_bug.md", "VERDICT: BLOCK")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["verify-tracks", "--track", audit.id]), 1)


if __name__ == "__main__":
    unittest.main()
