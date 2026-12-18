"""Offline Arena contracts. Real subprocesses here are only Python fixtures and git."""

import hashlib
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_harness import TempTest, coding, put, review

from homobench import bundle, cli
from homobench.adapters import (ADAPTERS, MANAGED_FLAGS, AgyAdapter, AstraAdapter, CodexAdapter,
                                ShellAdapter, make_adapter, run_process)
from homobench.models import AgentCallResult, Changeset, NodeSpec
from homobench.recipes import (list_recipes, load_recipe, parse_recipe, recipe_fingerprint,
                               validate_compatibility)
from homobench.report import write_results
from homobench.scoring import arena_cost, quota
from homobench.snapshot import (decode_changeset, encode_changeset, source_hash, track_version_hash,
                                validate_external_changeset)
from homobench.tracks import run_tests
from homobench.workflows import WORKFLOWS, run_recipe

NODE = {"harness": "agy", "model": "gemini-helium-high"}


def recipe(topology, roles=(), reviewers=0):
    return dict(schema_version=2, id="custom", topology=topology,
                nodes={role: NODE for role in roles}, reviewers=[NODE] * reviewers)


class RecipeTests(TempTest):
    def test_builtins_and_canonical_fingerprint(self):
        recipes = list_recipes()
        self.assertEqual({r.id for r in recipes}, {*WORKFLOWS, "claude-plan-helium-zerg-astra-review", "codex-astra-solo"})
        for r in recipes:
            self.assertEqual(r, load_recipe(r.id))
        data = recipe("plan_code", ["plan", "code"])
        identity = {k: data[k] for k in ("topology", "nodes", "reviewers")}
        expected = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(recipe_fingerprint(data), expected)
        data.update(id="other", name="Other", author="Someone", description="New metadata")
        data["nodes"] = dict(reversed(list(data["nodes"].items())))
        self.assertEqual(recipe_fingerprint(parse_recipe(data)), expected)
        data["nodes"]["plan"] = dict(NODE, model="other")
        self.assertNotEqual(recipe_fingerprint(data), expected)

    def test_invalid_schema_and_capabilities(self):
        base = recipe("solo", ["code"])
        for invalid in [dict(schema_version=1), dict(id="../bad"), dict(topology="other"), dict(nodes=[]),
                        dict(nodes={"typo": NODE}), dict(reviewers=[NODE] * 5), dict(reviewers={}),
                        dict(nodes={"code": {"model": "missing"}}), dict(invalid=True)]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_recipe(base | invalid)
        for node in [dict(NODE, harness="unknown"), dict(NODE, effort="low"), dict(NODE, model=""),
                     dict(NODE, extra_args="--help"), dict(NODE, command_template=["echo"]),
                     dict(NODE, harness="shell"), dict(NODE, harness="codex", effort="high")]:
            with self.subTest(node=node), self.assertRaises(ValueError):
                parse_recipe(dict(base, nodes={"code": node}))

    def test_topology_matrix(self):
        code, audit = coding(self.root), review(self.root)
        scout = replace(code, scout_dirs=("src",))
        for track, data in [
            (code, recipe("solo", ["review"])), (audit, recipe("solo", ["plan"])),
            (code, recipe("plan_code", ["code"])), (audit, recipe("plan_code", ["plan", "code"])),
            (code, recipe("scout_plan_code", ["plan", "code"])),
            (audit, recipe("scout_plan_code", ["scout", "plan", "code"])),
            (scout, recipe("plan_zerg", ["plan", "code"])),
            (scout, recipe("pipeline_review", ["plan", "code", "review"])),
            (code, recipe("pipeline_review", ["plan", "code"])),
            (audit, recipe("pipeline_review", ["review"])), (code, recipe("dual_review", reviewers=2)),
            (audit, recipe("dual_review", reviewers=1)),
        ]:
            with self.subTest(data=data, kind=track.kind), self.assertRaises(ValueError):
                validate_compatibility(parse_recipe(data), track)
        for r in list_recipes():
            for track in (code, audit, scout):
                validate_compatibility(r, track)

    def test_new_topologies_and_dual_merge(self):
        code, audit = coding(self.root), review(self.root)
        for topology, stages in [("plan_code", ["plan", "implement"]),
                                 ("scout_plan_code", ["scout:.", "plan", "implement"])]:
            spec = parse_recipe(recipe(topology, ["scout", "plan", "code"]))
            report = run_recipe(code, spec, mock=True)
            self.assertEqual([c.phase for c in report.calls], stages)
            self.assertEqual(report.score.pass_rate, 1)
        spec = parse_recipe(recipe("dual_review", reviewers=4))
        report = run_recipe(audit, spec, mock=True)
        self.assertEqual(len(report.calls), 4 * len(audit.cases))
        self.assertEqual(report.score.review_f1, 1)
        self.assertEqual(report.cases[0].response.count("VERDICT: BLOCK"), 5)
        validate_compatibility(replace(spec, nodes={"code": NodeSpec(**NODE)}), code)

    def test_mock_backend_preserves_cross_harness_accounting(self):
        audit = review(self.root)
        for rid, harness, effort, astra_calls in [("codex-astra-solo", "codex", None, 0),
                                                  ("solo-astra-high", "astra", "xhigh", len(audit.cases))]:
            report = run_recipe(audit, load_recipe(rid), mock=True)
            self.assertEqual(report.score.external_astra_calls, astra_calls)
            self.assertEqual(report.score.external_calls, len(audit.cases))
            self.assertEqual({(c.backend, c.harness, c.effort) for c in report.calls}, {("mock", harness, effort)})

    def test_cli_preflights_entire_matrix_and_mutual_exclusion(self):
        code, audit = coding(self.root), review(self.root)
        path = self.root / "custom.json"
        put(path, json.dumps(recipe("plan_code", ["plan", "code"])))
        args = ["run", "--tracks", f"{code.id},{audit.id}", "--recipes", f"solo-astra-high,{path}"]
        with patch.object(cli, "TRACKS_DIR", self.root), patch.object(cli, "run_recipe") as run, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main([*args, "--workflows", "solo-astra-high"])
            self.assertEqual(cli.main(args), 1)
            run.assert_not_called()


class TransportTests(TempTest):
    def test_guards_every_backend(self):
        self.assertEqual(set(ADAPTERS), {"agy", "astra", "pi", "codex", "claude-code", "opencode", "shell", "mock"})
        for harness in ADAPTERS:
            for flag in (*MANAGED_FLAGS, "-mOther", "--model=other", "--output-last-message", "--prompt-file"):
                with self.subTest(harness=harness, flag=flag), self.assertRaises(ValueError):
                    make_adapter(NodeSpec(harness, "model", extra_args=(flag,)))

    def test_stdin_and_shell_template(self):
        text = "hello 你好 & exit 9"
        result = run_process([sys.executable, "-X", "utf8", "-c", "import sys; print(sys.stdin.read())"],
                             self.root, 10, stdin_text=text)
        self.assertEqual(result.stdout.strip(), text)
        script = self.root / "script with spaces.py"
        put(script, """import sys
from pathlib import Path
_, cwd, model, effort, src, out = sys.argv
assert Path(cwd) == Path.cwd() and model == 'test & exit 5' and effort == 'high'
assert Path(src).parent != Path.cwd()
Path(out).write_bytes(Path(src).read_bytes())
""")
        template = [sys.executable, str(script), "{cwd}", "{model}", "{effort}", "{prompt_file}", "{output_file}"]
        with patch("subprocess.Popen", wraps=subprocess.Popen) as run:
            call = ShellAdapter("test & exit 5", template, effort="high").run(self.root, text)
        self.assertFalse(run.call_args.kwargs.get("shell", False))
        self.assertIsInstance(run.call_args.args[0], list)
        self.assertEqual(call.response, text)
        self.assertTrue(call.ok and call.external_quota)

    def test_astra_model_codex_modes(self):
        def fake(cmd, cwd, timeout, **kwargs):
            key = "--output" if "--output" in cmd else "--output-last-message"
            put(Path(cmd[cmd.index(key) + 1]), "final")
            return subprocess.CompletedProcess(cmd, 0, "preview", "")

        with patch("homobench.adapters.run_process", side_effect=fake) as run:
            call = AstraAdapter("review", model="custom").run(self.root, "task")
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[cmd.index("--model") + 1], "custom")
            self.assertIn("--no-guard", cmd)
            self.assertEqual(call.response, "final")
            for git, readonly in [(False, False), (True, True), (True, False)]:
                if git:
                    (self.root / ".git").mkdir(exist_ok=True)
                call = CodexAdapter("custom", read_only=readonly).run(self.root, "task")
                cmd = run.call_args.args[0]
                self.assertEqual("--skip-git-repo-check" in cmd, readonly or not git)
                self.assertEqual("--full-auto" in cmd, git and not readonly)
                self.assertEqual("read-only" in cmd, readonly or not git)
                self.assertEqual(run.call_args.kwargs["stdin_text"], "task")
                self.assertEqual(call.response, "final")

    def test_pi_claude_opencode_and_agy_file(self):
        for harness, effort, flags, output in [
            ("pi", "high", ["--no-session", "--thinking", "high", "read,grep,find,ls"], "done"),
            ("claude-code", None, ["--permission-mode", "plan", "--output-format"], '{"result":"done"}'),
            ("opencode", None, ["run", "--format", "json"], '{"type":"text","part":{"text":"done"}}\n'),
        ]:
            proc = subprocess.CompletedProcess([], 0, output, "")
            with patch("homobench.adapters.run_process", return_value=proc) as run:
                call = make_adapter(NodeSpec(harness, "custom", effort), read_only=True).run(self.root, "task")
                self.assertTrue(set(flags).issubset(run.call_args.args[0]))
                self.assertEqual(run.call_args.kwargs["stdin_text"], "task")
                self.assertEqual((call.harness, call.response, call.external_quota), (harness, "done", True))
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, '{"result":"ok"}', "")) as run:
            for length in (20000, 20001):
                call = AgyAdapter(NODE["model"]).run(self.root, "x" * length)
                self.assertEqual("--add-dir" in run.call_args.args[0], length > 20000)
                self.assertEqual(call.effort, "high")

    def test_cost_includes_external_or_unknown(self):
        c = AgentCallResult(True, model=NODE["model"], input_tokens=10**6, output_tokens=10**6)
        external = replace(c, external_quota=True)
        self.assertEqual(quota([c, external]), (9, 1))
        self.assertEqual(arena_cost([c, external]), (18, 1))
        for change in [dict(input_tokens=None), dict(output_tokens=None), dict(model="unpriced")]:
            self.assertEqual(arena_cost([c, replace(external, **change)]), (None, 1))


class SafetyTests(TempTest):
    def test_lf_hash_and_ignored_files(self):
        put(self.root / "a/test", "hello\r\nworld\r\n")
        raw, portable = source_hash(self.root), track_version_hash(self.root)
        put(self.root / "a/test", "hello\nworld\n")
        for ignored in (".git/index", "__pycache__/file", "a/.DS_Store", "a/a.pyc"):
            put(self.root / ignored, "ignore")
        self.assertNotEqual(source_hash(self.root), raw)
        self.assertEqual(track_version_hash(self.root), portable)
        (self.root / "binary").write_bytes(b"\xff\r\n")
        binary = track_version_hash(self.root)
        (self.root / "binary").write_bytes(b"\xff\n")
        self.assertNotEqual(binary, track_version_hash(self.root))

    def test_changeset_roundtrip_and_hostile_paths(self):
        changes = Changeset({"new": "hello\r\n你好".encode()}, {"old": b""}, {"gone"})
        data = encode_changeset(changes)
        baseline = {"old": b"old", "gone": b"gone"}
        self.assertEqual(decode_changeset(json.loads(json.dumps(data))), changes)
        self.assertEqual(validate_external_changeset(data, baseline, self.root), changes)
        with self.assertRaises(UnicodeDecodeError):
            encode_changeset(Changeset({"file": b"\xff"}))
        for invalid in ["../escape", "a/..", "a/./b", ".git/config", "a/.Git/HEAD", "a/__pycache__/b",
                        "__hidden_tests__/test.py", "__hidden_tests__./file", "a//b", "/abs", "C:foo",
                        "a\\b", "\0", "old", "gone", "old/child", "a.pyc"]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_external_changeset(dict(data, added={invalid: ""}), baseline, self.root)
        for invalid in [dict(modified={"absent": ""}), dict(deleted=["missing"]), dict(deleted=["old"]),
                        dict(deleted=["gone", "gone"]), dict(added={"a": 1}), dict(modified={"old": "\ud800"})]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_external_changeset(data | invalid, baseline, self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_secret_not_in_test_process(self):
        put(self.root / "tests/test_env.py", """import os, unittest
class Environment(unittest.TestCase):
    def test_filtered(self):
        self.assertNotIn('FAKE_SECRET_TOKEN', os.environ)
        self.assertNotIn('GITHUB_TOKEN', os.environ)
        self.assertEqual(os.environ['PYTHONPATH'], os.getcwd())
""")
        with patch.dict(os.environ, FAKE_SECRET_TOKEN="secret", GITHUB_TOKEN="secret"):
            result = run_tests(self.root, "tests")
            self.assertTrue(result.perfect, result)


class BundleTests(TempTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(bundle, "TRACKS_DIR", self.root))
        self.enterContext(patch.object(cli, "TRACKS_DIR", self.root))
        self.code, self.audit = coding(self.root), review(self.root)
        self.run_file = self.root / "run.json"
        self.path = self.root / "test.bundle.json"
        self.out = self.root / "leaderboard.json"

    def pack(self):
        # A genuine offline shell harness: no credentials, paid agents, or relabeled mocks.
        script = self.root / "implement.py"
        put(script, """from pathlib import Path
if Path('src').exists():
    Path('src/modify.py').write_bytes(b'value = 42\\n')
    Path('src/add.py').write_bytes(b'# new\\n')
    Path('src/remove.py').unlink()
    print('implemented')
else:
    print('VERDICT: PASS')
""")
        doc = recipe("solo", ["code"])
        doc["nodes"]["code"] = dict(harness="shell", model="local", command_template=[sys.executable, str(script)])
        custom = self.root / "recipe.json"
        put(custom, json.dumps(doc))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["run", "--tracks", f"{self.code.id},{self.audit.id}",
                                       "--recipes", str(custom), "--out", str(self.run_file)]), 0)
        return bundle.pack_run(self.run_file, self.path, "Tester", "notes")

    def test_non_utf8_run_is_display_only(self):
        doc = recipe("solo", ["code"])
        command = [sys.executable, "-c", "open('src/raw', 'wb').write(bytes([255])); print('done')"]
        doc["nodes"]["code"] = dict(harness="shell", model="local", command_template=command)
        report = run_recipe(self.code, parse_recipe(doc))
        self.assertFalse(report.regrade_capable)
        write_results(self.run_file, [report], False)
        data = bundle.pack_run(self.run_file, self.path, "Tester")
        self.assertNotIn("changes", data["runs"][0])
        self.assertIn("src/raw", data["runs"][0]["unified_diff"])
        self.assertEqual(bundle.regrade_bundle(self.path)["trust_tier"], "rejected")

    def test_mock_rejected_at_all_boundaries(self):
        report = run_recipe(self.audit, load_recipe("solo-helium-high"), mock=True)
        write_results(self.run_file, [report], True)
        with self.assertRaisesRegex(ValueError, "mock"):
            bundle.pack_run(self.run_file, self.path, "Tester")
        data = bundle.pack_run(self.run_file, self.path, "Tester", allow_mock_for_test=True)
        self.assertEqual(bundle.regrade_bundle(self.path)["trust_tier"], "rejected")
        for field in ("harness", "backend"):
            copy = deepcopy(data)
            copy["mock"] = False
            for call in copy["runs"][0]["calls"]:
                call.update(harness="agy", backend="agy")
            copy["runs"][0]["calls"][-1][field] = "mock"
            bundle.write_json(self.path, copy)
            self.assertEqual(bundle.regrade_bundle(self.path)["trust_tier"], "rejected")
            self.assertEqual(bundle.build_leaderboard([self.path], self.out)["entries"], [])

    def test_clean_bundle_regrade_and_leaderboard(self):
        data = self.pack()
        row = data["runs"][0]
        self.assertNotIn("unified_diff", row)
        self.assertNotIn("response", row["calls"][0])
        self.assertEqual(data["track_hashes"][self.code.id], track_version_hash(self.code.root))
        self.assertEqual(row["changes"]["deleted"], ["src/remove.py"])
        self.assertEqual(row["changes"]["modified"]["src/modify.py"], "value = 42\n")
        with patch.object(ShellAdapter, "run", side_effect=AssertionError("agent called")):
            report = bundle.regrade_bundle(self.path)
        self.assertEqual(report["trust_tier"], "diff-verified", report["errors"])
        self.assertFalse(report["tampered"])
        self.assertIn("+++ b/src/add.py", report["verified_entries"][0]["unified_diff"])
        self.assertEqual(len(report["verified_entries"][1]["case_results"]), 3)
        data["submission_id"] = "sub_second"
        data["trust_tier"] = "official"  # never self-awarded
        bundle.write_json(self.root / "another.bundle.json", data)
        bundle.write_json(self.root / "rejected.bundle.json", dict(data, trust_tier="rejected", submission_id="sub_no"))
        payload = bundle.build_leaderboard([self.root, self.path], self.out)
        self.assertEqual(json.loads(self.out.read_text(encoding="utf-8")), payload)
        self.assertEqual((payload["schema_version"], payload["source"]), (2, "static"))
        self.assertEqual(len(payload["tracks"]), 2)
        self.assertEqual(len(payload["entries"]), 4)
        for entry in payload["entries"]:
            self.assertEqual(entry["submission_count"], 2)
            self.assertEqual(entry["trust_tier"], "diff-verified")
            self.assertEqual(entry["entry_id"], "::".join(entry[k] for k in ("submission_id", "track_id", "recipe_id")))
            self.assertIsNone(entry["score"]["estimated_total_usd"])
            self.assertIn("self-declared", entry["trace_notice"])
            self.assertEqual(set(entry), set("entry_id submission_id created_at author trust_tier track_id track_kind "
                                           "recipe_id recipe_name recipe_fingerprint topology harnesses models recipe "
                                           "submission_count score trace_notice changed_lines reference_diff_lines "
                                           "failed_calls calls unified_diff case_results".split()))
            self.assertEqual(set(entry["calls"][0]), set(bundle.TRACE_FIELDS))

    def test_tampered_claims_and_verdict(self):
        data = self.pack()
        for key in ("pass_rate", "cleanliness", "review_f1", "verdict"):
            copy = deepcopy(data)
            code, audit = copy["runs"]
            if key == "verdict":
                audit["case_responses"]["secret_bug"] = "VERDICT: BLOCK"
            elif key == "review_f1":
                audit["claimed_score"][key] = 1
            else:
                code["claimed_score"][key] = 0.5
            bundle.write_json(self.path, copy)
            result = bundle.regrade_bundle(self.path)
            with self.subTest(key=key):
                self.assertTrue(result["tampered"], result["errors"])
                self.assertEqual(result["trust_tier"], "rejected")
                self.assertEqual(result["verified_entries"], [])
        data["runs"][0]["claimed_score"]["cleanliness"] -= 0.00009
        bundle.write_json(self.path, data)
        self.assertEqual(bundle.regrade_bundle(self.path)["trust_tier"], "diff-verified")

    def test_hash_override_and_whole_bundle_preflight(self):
        data = self.pack()
        self.assertEqual(bundle.regrade_bundle(self.path, True)["trust_tier"], "rejected")
        data["track_hashes"][self.code.id] = "0" * 64
        bundle.write_json(self.path, data)
        self.assertEqual(bundle.regrade_bundle(self.path)["trust_tier"], "rejected")
        diagnostic = bundle.regrade_bundle(self.path, True)
        self.assertEqual(diagnostic["trust_tier"], "rejected")
        self.assertEqual(len(diagnostic["runs"]), 2)
        data["track_hashes"][self.code.id] = track_version_hash(self.code.root)
        for bad in [dict(regrade_capable=False), dict(recipe_fingerprint="invented"), dict(unified_diff="fake"),
                    dict(changes=dict(added={"../unsafe": ""}, modified={}, deleted=[]))]:
            copy = deepcopy(data)
            copy["runs"][0].update(bad)
            bundle.write_json(self.path, copy)
            with patch.object(bundle, "sandbox") as allocate:
                self.assertEqual(bundle.regrade_bundle(self.path)["trust_tier"], "rejected")
                allocate.assert_not_called()
        data["runs"][1]["regrade_capable"] = False
        bundle.write_json(self.path, data)
        with patch.object(bundle, "sandbox") as allocate, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["regrade", str(self.path), "--out", str(self.out)]), 1)
            self.assertIn("executes submitted Python", err.getvalue())
            self.assertEqual(json.loads(self.out.read_text(encoding="utf-8"))["trust_tier"], "rejected")
            allocate.assert_not_called()

    def test_submit_posts_original_bytes_and_caps_before_upload(self):
        self.path.write_bytes(b'{"data":1}\n')
        with patch("urllib.request.urlopen", return_value=io.BytesIO(b'{"trust_tier":"pending"}')) as post:
            response = bundle.submit_bundle(self.path, "https://example.invalid/")
            request = post.call_args.args[0]
            self.assertEqual(request.full_url, "https://example.invalid/api/submissions")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.data, self.path.read_bytes())
            self.assertEqual(response["trust_tier"], "pending")
            self.path.write_bytes(b"x" * (2_097_152 + 1))
            with self.assertRaises(ValueError):
                bundle.submit_bundle(self.path, "https://example.invalid/")
            post.assert_called_once()
