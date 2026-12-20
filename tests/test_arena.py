"""Offline Arena contracts. Real subprocesses here are only Python fixtures and git."""

import hashlib
import io
import json
import os
import subprocess
import sys
import threading
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_harness import TempTest, coding, put, review

from homobench import bundle, cli
from homobench.adapters import (ADAPTERS, MANAGED_FLAGS, AgyAdapter, AstraAdapter, CodexAdapter,
                                OpenCodeAdapter, PiAdapter, ShellAdapter, make_adapter, run_process)
from homobench.models import AgentCallResult, Changeset, NodeSpec
from homobench.recipes import (EFFORT_ORDER, expand_recipe_efforts, list_recipes, load_recipe, parse_recipe,
                               recipe_fingerprint, validate_compatibility)
from homobench.report import write_results
from homobench.scoring import arena_cost, quota, score_turing
from homobench.snapshot import (decode_changeset, encode_changeset, source_hash, track_version_hash,
                                validate_external_changeset)
from homobench.tracks import load_track, run_tests, verify_track
from homobench.workflows import WORKFLOWS, run_recipe

NODE = {"harness": "agy", "model": "gemini-helium-high"}


def recipe(topology, roles=(), reviewers=0):
    return dict(schema_version=2, id="custom", topology=topology,
                nodes={role: NODE for role in roles}, reviewers=[NODE] * reviewers)


class RecipeTests(TempTest):
    def test_builtins_and_canonical_fingerprint(self):
        recipes = list_recipes()
        self.assertEqual({r.id for r in recipes}, {
            *WORKFLOWS, "claude-plan-helium-zerg-astra-review", "codex-astra-solo",
            "pi-astra-high", "codex-astra-high", "pi-deepseek-v4-pro", "pi-deepseek-v4-1-flash", "pi-glm-5-4",
            "pi-kimi-k3-1-pro", "pi-qwen4-max", "pi-minimax-m4", "pi-grok-4-7", "agy-neon-high", "agy-sonnet-5-5-high",
            "cross-neon-plan-deepseek-code-astra-review", "cross-helium-plan-qwen4-code-astra-review",
            "solo-helium-low",
            "agy-carbon-low", "agy-carbon-medium", "agy-carbon-high",
            "agy-neon-low", "agy-neon-medium", "agy-neon-xhigh",
            "agy-sonnet-5-5-low", "agy-sonnet-5-5-medium",
            "agy-opus-5-5-low", "agy-opus-5-5-medium", "agy-opus-5-5-high",
            "codex-astra-low", "codex-astra-medium", "codex-astra-xhigh", "codex-astra-max",
            "pi-astra-low", "pi-astra-medium", "pi-astra-xhigh", "pi-astra-max",
            "pi-deepseek-v4-1-flash-off", "pi-deepseek-v4-1-flash-low", "pi-deepseek-v4-1-flash-max",
            "pi-deepseek-v4-pro-max",
            "pi-glm-5-4-off", "pi-glm-5-4-low", "pi-glm-5-4-max",
            "pi-kimi-k3-1-pro-off", "pi-kimi-k3-1-pro-low", "pi-kimi-k3-1-pro-max",
            "pi-grok-4-7-off", "pi-grok-4-7-low", "pi-grok-4-7-medium", "pi-grok-4-7-xhigh",
            "pi-qwen4-max-off", "pi-qwen4-max-low", "pi-qwen4-max-medium",
            "hybrid-helium-code-codex-astra-review", "hybrid-astra-plan-helium-code-review",
        })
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
                     dict(NODE, harness="shell"), dict(NODE, harness="claude-code", effort="high")]:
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

    def test_expand_recipe_efforts(self):
        self.assertEqual(EFFORT_ORDER, ("off", "minimal", "low", "medium", "high", "xhigh", "max"))

        helium = load_recipe("solo-helium-high")
        expanded = expand_recipe_efforts(helium, ["low", "medium", "high", "xhigh", "low"])
        self.assertEqual([r.id for r in expanded],
                         ["solo-helium-low", "solo-helium-medium", "solo-helium-high", "solo-helium-xhigh"])
        self.assertEqual([r.name for r in expanded],
                         ["Solo Helium Low", "Solo Helium Medium", "Solo Helium High", "Solo Helium XHigh"])
        self.assertEqual([r.nodes["code"].model for r in expanded],
                         ["gemini-helium-low", "gemini-helium-medium", "gemini-helium-high", "gemini-helium-xhigh"])
        self.assertTrue(all(r.nodes["code"].effort is None for r in expanded))
        self.assertIs(expanded[2], helium)

        neon = load_recipe("agy-neon-high")
        for r, eff in zip(expand_recipe_efforts(neon, ["low", "medium", "high", "xhigh"]),
                          ["low", "medium", "high", "xhigh"], strict=True):
            builtin = load_recipe(f"agy-neon-{eff}")
            self.assertEqual((r.id, r.name, r.nodes), (builtin.id, builtin.name, builtin.nodes))

        for base_id, efforts in [("pi-astra-high", ["low", "medium", "high", "xhigh", "max"]),
                                 ("codex-astra-high", ["low", "medium", "high", "xhigh", "max"])]:
            base = load_recipe(base_id)
            prefix = base_id.removesuffix("-high")
            result = expand_recipe_efforts(base, efforts)
            self.assertEqual([r.id for r in result], [f"{prefix}-{eff}" for eff in efforts])
            self.assertEqual([r.nodes["code"].effort for r in result], efforts)
            for r in result:
                builtin = load_recipe(r.id)
                self.assertEqual((r.id, r.name, r.nodes), (builtin.id, builtin.name, builtin.nodes))

        ds_pro = load_recipe("pi-deepseek-v4-pro")
        ds_expanded = expand_recipe_efforts(ds_pro, ["high", "max"])
        self.assertIs(ds_expanded[0], ds_pro)
        self.assertEqual(ds_expanded[1].id, "pi-deepseek-v4-pro-max")
        self.assertEqual(ds_expanded[1].name, "Pi DeepSeek V4 Pro Max")
        self.assertEqual(ds_expanded[1].nodes["code"].effort, "max")

        qwen = load_recipe("pi-qwen4-max")
        qwen_expanded = expand_recipe_efforts(qwen, ["off", "low", "medium", "high"])
        self.assertEqual([r.id for r in qwen_expanded],
                         ["pi-qwen4-max-off", "pi-qwen4-max-low", "pi-qwen4-max-medium", "pi-qwen4-max"])
        self.assertEqual([r.name for r in qwen_expanded],
                         ["Pi Qwen4 Max Off", "Pi Qwen4 Max Low", "Pi Qwen4 Max Medium", "Pi Qwen4 Max High"])
        self.assertIs(qwen_expanded[3], qwen)

        for harness in ("opencode", "astra"):
            custom = parse_recipe(dict(schema_version=2, id=f"{harness}-demo-high", name="Demo High",
                                       topology="solo", nodes={"code": {"harness": harness, "model": "m", "effort": "high"}}))
            out = expand_recipe_efforts(custom, ["low", "xhigh"])
            self.assertEqual([r.id for r in out], [f"{harness}-demo-low", f"{harness}-demo-xhigh"])
            self.assertEqual([r.nodes["code"].effort for r in out], ["low", "xhigh"])

        for bad_effort in ("off", "minimal", "max"):
            with self.subTest(agy_bad_effort=bad_effort), self.assertRaises(ValueError):
                expand_recipe_efforts(helium, [bad_effort])
        for bad_efforts in ([], ["ultra"], [""], "low"):
            with self.subTest(bad_efforts=bad_efforts), self.assertRaises(ValueError):
                expand_recipe_efforts(ds_pro, bad_efforts)
        with self.assertRaises(ValueError):
            expand_recipe_efforts(load_recipe("neon-plan-helium-zerg"), ["low"])
        with self.assertRaises(ValueError):
            expand_recipe_efforts(parse_recipe(recipe("solo", ["review"])), ["low"])
        claude_solo = parse_recipe(dict(schema_version=2, id="claude-solo", topology="solo",
                                        nodes={"code": {"harness": "claude-code", "model": "claude"}}))
        with self.assertRaises(ValueError):
            expand_recipe_efforts(claude_solo, ["low"])

    def test_cli_efforts_sweep_mock_and_rejections(self):
        code = coding(self.root)
        out1 = self.root / "agy_sweep.json"
        out2 = self.root / "pi_sweep.json"
        with patch.object(cli, "TRACKS_DIR", self.root), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main([
                "run", "--tracks", code.id, "--recipes", "solo-helium-high",
                "--efforts", "low,medium,high", "--mock", "--out", str(out1),
            ]), 0)
            self.assertEqual(cli.main([
                "run", "--tracks", code.id, "--recipes", "pi-deepseek-v4-pro",
                "--efforts", "high,max", "--mock", "--out", str(out2),
            ]), 0)
        data1 = json.loads(out1.read_text(encoding="utf-8"))
        self.assertEqual([r["recipe_id"] for r in data1["runs"]],
                         ["solo-helium-low", "solo-helium-medium", "solo-helium-high"])
        self.assertEqual([r["calls"][0]["effort"] for r in data1["runs"]], ["low", "medium", "high"])
        data2 = json.loads(out2.read_text(encoding="utf-8"))
        self.assertEqual([r["recipe_id"] for r in data2["runs"]],
                         ["pi-deepseek-v4-pro", "pi-deepseek-v4-pro-max"])
        self.assertEqual([r["calls"][0]["effort"] for r in data2["runs"]], ["high", "max"])

        with patch.object(cli, "TRACKS_DIR", self.root), patch.object(cli, "run_recipe") as run, \
                redirect_stderr(io.StringIO()):
            for bad_args in [
                ["run", "--tracks", code.id, "--workflows", "solo-helium-high", "--efforts", "low,high"],
                ["run", "--tracks", code.id, "--recipes", "neon-plan-helium-zerg", "--efforts", "low,high"],
                ["run", "--tracks", code.id, "--recipes", "solo-helium-high", "--efforts", "off"],
                ["run", "--tracks", code.id, "--recipes", "pi-deepseek-v4-pro", "--efforts", "low,,high"],
            ]:
                with self.subTest(bad_args=bad_args):
                    self.assertEqual(cli.main(bad_args), 1)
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
                call = CodexAdapter("custom", "high", read_only=readonly).run(self.root, "task")
                cmd = run.call_args.args[0]
                writable_sandbox = "danger-full-access" if os.name == "nt" else "workspace-write"
                self.assertEqual("--skip-git-repo-check" in cmd, readonly or not git)
                self.assertEqual(writable_sandbox in cmd, git and not readonly)
                self.assertEqual("read-only" in cmd, readonly or not git)
                self.assertIn('model_reasoning_effort="high"', cmd)
                self.assertEqual(cmd[-1], "-")
                self.assertEqual(run.call_args.kwargs["stdin_text"], "task")
                self.assertEqual(call.response, "final")

    def test_pi_claude_opencode_and_agy_file(self):
        for harness, effort, flags, output in [
            ("pi", "high", ["--mode", "json", "--no-session", "--thinking", "high", "read,grep,find,ls"],
             '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"done"}]}}'),
            ("claude-code", None, ["--permission-mode", "plan", "--output-format"], '{"result":"done"}'),
            ("opencode", None, ["run", "--format", "json"], '{"type":"text","part":{"text":"done"}}\n'),
        ]:
            proc = subprocess.CompletedProcess([], 0, output, "")
            with patch("homobench.adapters.run_process", return_value=proc) as run:
                call = make_adapter(NodeSpec(harness, "custom", effort), read_only=True).run(self.root, "task")
                self.assertTrue(set(flags).issubset(run.call_args.args[0]))
                self.assertEqual(run.call_args.kwargs["stdin_text"], "task" if harness == "claude-code" else None)
                self.assertEqual((call.harness, call.response, call.external_quota), (harness, "done", True))
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, '{"result":"ok"}', "")) as run:
            for length in (20000, 20001):
                call = AgyAdapter(NODE["model"]).run(self.root, "x" * length)
                self.assertEqual("--add-dir" in run.call_args.args[0], length > 20000)
                self.assertEqual(call.effort, "high")

    def test_unlimited_timeout(self):
        result = run_process([sys.executable, "-c", "import time;time.sleep(.05);print(42)"], self.root, 0)
        self.assertEqual(result.stdout.strip(), "42")
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, '{"result":"ok"}', "")) as run:
            for seconds in (0, None):
                for prompt in ("task", "x" * 20001):
                    self.assertTrue(AgyAdapter(NODE["model"]).run(self.root, prompt, seconds).ok)
                    cmd, _, timeout = run.call_args.args
                    self.assertIsNone(timeout)
                    self.assertEqual(cmd[cmd.index("--print-timeout") + 1], "0s")

    def test_pi_json_turns_final_text_and_cost(self):
        def turn(text, count, cost):
            usage = dict(input=count, output=count * 2, cacheRead=count * 3, reasoning=count * 4, cost=dict(total=cost))
            parts = [dict(type="thinking", thinking="private"), dict(type="text", text=text), dict(type="text", text="!")]
            return dict(type="turn_end", message=dict(role="assistant", content=parts, usage=usage))

        first, last = turn("working", 4, 0.125), turn("final", 6, 0.25)
        events = [first, dict(last, type="message_end"), last, dict(type="message_end", message=dict(role="toolResult"))]

        def fake(cmd, cwd, timeout, **kwargs):
            self.assertIsNone(kwargs["stdin_text"])
            self.assertIsNone(timeout)
            self.assertEqual(cmd[1:7], ["--mode", "json", "-p", "--no-session", "--model", "provider/demo"])
            self.assertTrue(cmd[-2].startswith("@"))
            source = Path(cmd[-2][1:])
            self.assertFalse(source.is_relative_to(cwd))
            self.assertEqual(source.read_text(encoding="utf-8"), "写作")
            return subprocess.CompletedProcess(cmd, 0, "\n".join(map(json.dumps, events)), "")

        with patch("homobench.adapters.run_process", side_effect=fake):
            call = PiAdapter("provider/demo", "high").run(self.root, "写作", 0)
        self.assertTrue(call.ok, call.raw_error)
        self.assertEqual(call.response, "final!")
        self.assertEqual((call.input_tokens, call.output_tokens, call.cache_read_tokens, call.thinking_tokens),
                         (10, 20, 30, 40))
        self.assertEqual(call.reported_cost_usd, 0.375)
        priced = AgentCallResult(True, model=NODE["model"], input_tokens=10**6, output_tokens=0)
        self.assertEqual(arena_cost([priced, call]), (1.875, 1))
        self.assertEqual(arena_cost([replace(call, reported_cost_usd=0)]), (0, 1))
        for invalid in (-1, float("nan"), float("inf")):
            self.assertEqual(arena_cost([replace(call, reported_cost_usd=invalid)]), (None, 1))
        err_event = json.dumps(dict(type="message_end", message=dict(role="assistant", content=[], stopReason="error", errorMessage="429 GoUsageLimitError")))
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, err_event, "")):
            err_call = PiAdapter("provider/demo", "low").run(self.root, "task")
        self.assertFalse(err_call.ok)
        self.assertIn("429 GoUsageLimitError", err_call.raw_error or "")

        # Incomplete multi-turn Pi usage on a priced model (openai-codex/gpt-6.3-astra) MUST NOT
        # fall back to token-pricing partial turn-1 usage as the complete call cost.
        astra_t1 = dict(type="turn_end", message=dict(
            role="assistant",
            content=[dict(type="text", text="step1")],
            usage=dict(input=1000, output=200, cacheRead=400, cost=dict(total=0.01616)),
        ))
        astra_t2_no_usage = dict(type="turn_end", message=dict(
            role="assistant", content=[dict(type="text", text="done")],
        ))
        astra_t2_err = dict(type="turn_end", message=dict(
            role="assistant", content=[], stopReason="error", errorMessage="turn 2 failed",
        ))
        for rc, evs in [
            (1, [astra_t1, astra_t2_err]),
            (0, [astra_t1, astra_t2_err]),
            (0, [astra_t1, astra_t2_no_usage]),
            (1, [astra_t1]),
        ]:
            payload = "\n".join(map(json.dumps, evs))
            with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], rc, payload, "")):
                inc_pi = PiAdapter("openai-codex/gpt-6.3-astra", "high").run(self.root, "task")
            with self.subTest(rc=rc, evs=evs):
                self.assertIsNone(inc_pi.reported_cost_usd)
                self.assertIsNone(inc_pi.input_tokens)
                self.assertEqual(arena_cost([inc_pi]), (None, 1))

        # Auto-retry recovery (error message_end followed by clean turn_end) preserves response/ok
        # while suppressing potentially incomplete cost/tokens.
        retry_events = [
            dict(type="message_end", message=dict(
                role="assistant", content=[], stopReason="error", errorMessage="ECONNRESET",
            )),
            dict(type="turn_end", message=dict(
                role="assistant",
                content=[dict(type="text", text="recovered")],
                usage=dict(input=1000, output=200, cacheRead=400, cost=dict(total=0.01616)),
            )),
        ]
        with patch("homobench.adapters.run_process",
                   return_value=subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, retry_events)), "")):
            recovered = PiAdapter("openai-codex/gpt-6.3-astra", "high").run(self.root, "task")
        self.assertTrue(recovered.ok, recovered.raw_error)
        self.assertEqual(recovered.response, "recovered")
        self.assertIsNone(recovered.reported_cost_usd)
        self.assertIsNone(recovered.input_tokens)
        self.assertEqual(arena_cost([recovered]), (None, 1))

    def test_opencode_1196_inline_and_file(self):
        events = [dict(type="step_start"), dict(type="text", part=dict(text="answer")),
                  dict(type="step_finish", part=dict(cost=0.02, tokens=dict(input=11, output=7, reasoning=3,
                                                                             cache=dict(read=5))))]
        for length, readonly in ((12000, False), (12001, True)):
            prompt = "a" * length

            def fake(cmd, cwd, timeout, **kwargs):
                self.assertEqual(cmd[1:8], ["run", "--model", "p/m", "--format", "json", "--variant", "high"])
                self.assertEqual("--auto" in cmd, not readonly)
                self.assertEqual(cmd[cmd.index("--dir") + 1], str(cwd.resolve()))
                self.assertIsNone(kwargs["stdin_text"])
                if length > 12000:
                    self.assertEqual(cmd[-3], "-f")
                    self.assertFalse(Path(cmd[-2]).is_relative_to(cwd))
                    self.assertEqual(Path(cmd[-2]).read_text(encoding="utf-8"), prompt)
                else:
                    self.assertEqual(cmd[-1], prompt)
                return subprocess.CompletedProcess(cmd, 0, "\n".join(map(json.dumps, events)), "")

            with patch("homobench.adapters.run_process", side_effect=fake):
                call = OpenCodeAdapter("p/m", "high", read_only=readonly).run(self.root, prompt)
            self.assertEqual(call.response, "answer", call.raw_error)
            self.assertEqual((call.input_tokens, call.output_tokens, call.thinking_tokens, call.cache_read_tokens,
                              call.reported_cost_usd), (11, 7, 3, 5, 0.02))

    def test_cost_includes_external_or_unknown(self):
        c = AgentCallResult(True, model=NODE["model"], input_tokens=10**6, output_tokens=10**6)
        external = replace(c, external_quota=True)
        self.assertEqual(quota([c, external]), (9, 1))
        self.assertEqual(arena_cost([c, external]), (18, 1))
        for change in [dict(input_tokens=None), dict(output_tokens=None), dict(model="unpriced")]:
            self.assertEqual(arena_cost([c, replace(external, **change)]), (None, 1))

    def test_codex_json_telemetry_errors_fallbacks_and_pricing(self):
        self.assertIn("--json", MANAGED_FLAGS)
        with self.assertRaises(ValueError):
            CodexAdapter("gpt-6.3-astra", "high", extra_args=("--json",))
        with self.assertRaises(ValueError):
            CodexAdapter("gpt-6.3-astra", "high", extra_args=("--json=true",))

        # Multi-turn usage summation with cached_input_tokens subtraction, warning noise ignored,
        # warning item.completed ignored, output_file precedence.
        lines = [
            "\ufeffWARNING: noisy banner on stdout",
            "[1, 2, 3]",
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps({"type": "item.completed", "item": {"type": "error", "severity": "warning", "message": "non-fatal"}}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "interim"}}),
            json.dumps({"type": "turn.completed", "usage": {
                "input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 200, "reasoning_output_tokens": 50,
            }}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "from-event"}}),
            json.dumps({"type": "turn.completed", "usage": {
                "input_tokens": 500, "cached_input_tokens": 100, "output_tokens": 300, "reasoning_output_tokens": 70,
            }}),
        ]
        stdout = "\n".join(lines) + "\n"

        def fake_with_file(cmd, cwd, timeout, **kwargs):
            self.assertIn("--json", cmd)
            put(Path(cmd[cmd.index("--output-last-message") + 1]), "from-file")
            return subprocess.CompletedProcess(cmd, 0, stdout, "")

        with patch("homobench.adapters.run_process", side_effect=fake_with_file):
            call = CodexAdapter("gpt-6.3-astra", "high", read_only=True).run(self.root, "audit")
        self.assertTrue(call.ok, call.raw_error)
        self.assertEqual(call.response, "from-file")
        self.assertTrue(call.external_quota)
        # (1000-400)+(500-100)=1000 uncached in, 400+100=500 cached, 200+300=500 out, 50+70=120 think
        self.assertEqual((call.input_tokens, call.cache_read_tokens, call.output_tokens, call.thinking_tokens),
                         (1000, 500, 500, 120))
        # Exact gpt-6.3-astra pricing: $8/M in, $40/M out, $0.40/M cached
        expected_usd = (1000 * 8.0 + 500 * 40.0 + 500 * 0.40) / 1_000_000
        self.assertAlmostEqual(arena_cost([call])[0], expected_usd, places=10)
        self.assertEqual(quota([call]), (0.0, 1))
        self.assertEqual(arena_cost([replace(call, model="openai-codex/gpt-6.3-astra")]), (expected_usd, 1))

        # Missing output_file or whitespace-only output_file falls back to last agent_message.
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, stdout, "")):
            fb_missing = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
        self.assertTrue(fb_missing.ok, fb_missing.raw_error)
        self.assertEqual(fb_missing.response, "from-event")

        def fake_blank_file(cmd, cwd, timeout, **kwargs):
            put(Path(cmd[cmd.index("--output-last-message") + 1]), "   \n\t  ")
            return subprocess.CompletedProcess(cmd, 0, stdout, "")

        with patch("homobench.adapters.run_process", side_effect=fake_blank_file):
            fb_blank = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
        self.assertTrue(fb_blank.ok, fb_blank.raw_error)
        self.assertEqual(fb_blank.response, "from-event")

        # Empty output_file AND empty agent_message fails with Empty agent response.
        no_msg = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}})
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, no_msg, "")):
            empty_call = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
        self.assertFalse(empty_call.ok)
        self.assertIn("Empty agent response", empty_call.raw_error or "")

        # Strict multi-turn completeness: missing usage on any turn yields None cost (no under-billing).
        incomplete_cases = [
            [
                {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
                {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 50}},
                {"type": "turn.completed"},
            ],
            [
                {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
                {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 50}},
                {"type": "turn.completed", "usage": {"input_tokens": True, "output_tokens": 10}},
            ],
            [
                {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
            ],
        ]
        for events in incomplete_cases:
            payload = "\n".join(map(json.dumps, events))
            with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, payload, "")):
                inc = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
            with self.subTest(events=events):
                self.assertTrue(inc.ok, inc.raw_error)
                self.assertIsNone(inc.input_tokens)
                self.assertIsNone(inc.output_tokens)
                self.assertIsNone(inc.cache_read_tokens)
                self.assertIsNone(inc.thinking_tokens)
                self.assertEqual(arena_cost([inc]), (None, 1))

        # reasoning_output_tokens omitted on one turn -> thinking_tokens is None, other counts still summed.
        partial_think = "\n".join([
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 20, "output_tokens": 10, "reasoning_output_tokens": 5}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 200, "cached_input_tokens": 150, "output_tokens": 20}}),
        ])
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, partial_think, "")):
            pt = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
        self.assertTrue(pt.ok, pt.raw_error)
        self.assertEqual((pt.input_tokens, pt.cache_read_tokens, pt.output_tokens, pt.thinking_tokens),
                         (130, 170, 30, None))

        # cached_input_tokens > input_tokens clamps uncached to 0.
        clamped = "\n".join([
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50, "cached_input_tokens": 80, "output_tokens": 10}}),
        ])
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, clamped, "")):
            cc = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
        self.assertEqual((cc.input_tokens, cc.cache_read_tokens, cc.output_tokens), (0, 80, 10))

        # turn.failed and error events propagate failure even with returncode 0 and valid output_file,
        # and MUST NOT leak partial turn-1 usage into arena_cost (prevents under-billing).
        for err_event in [
            {"type": "turn.failed", "error": {"message": "quota exceeded"}},
            {"type": "error", "message": "stream aborted"},
        ]:
            err_stdout = "\n".join([
                json.dumps({"type": "turn.started"}),
                json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 400, "output_tokens": 200}}),
                json.dumps({"type": "turn.started"}),
                json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "partial"}}),
                json.dumps(err_event),
            ])
            with patch("homobench.adapters.run_process", side_effect=lambda cmd, cwd, t, **kw: (
                put(Path(cmd[cmd.index("--output-last-message") + 1]), "from-file")
                or subprocess.CompletedProcess(cmd, 0, err_stdout, "")
            )):
                failed = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
            with self.subTest(err_event=err_event):
                self.assertFalse(failed.ok)
                expected_msg = err_event.get("message") or err_event["error"]["message"]
                self.assertIn(expected_msg, failed.raw_error or "")
                self.assertIsNone(failed.input_tokens)
                self.assertIsNone(failed.output_tokens)
                self.assertEqual(arena_cost([failed]), (None, 1))

        # Non-zero exit or unmatched turn.started also suppresses incomplete cost reporting.
        aborted_stdout = "\n".join([
            json.dumps({"type": "turn.started"}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1000, "output_tokens": 200}}),
            json.dumps({"type": "turn.started"}),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
        ])
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 0, aborted_stdout, "")):
            unmatched = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
        self.assertTrue(unmatched.ok, unmatched.raw_error)
        self.assertEqual(arena_cost([unmatched]), (None, 1))

        nz_stdout = "\n".join([
            json.dumps({"type": "turn.started"}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1000, "output_tokens": 200}}),
        ])
        with patch("homobench.adapters.run_process", return_value=subprocess.CompletedProcess([], 1, nz_stdout, "boom")):
            nz = CodexAdapter("gpt-6.3-astra", "high").run(self.root, "audit")
        self.assertFalse(nz.ok)
        self.assertEqual(arena_cost([nz]), (None, 1))

        # Verify both new hybrid recipes load and carry expected codex/agy roles.
        r1 = load_recipe("hybrid-helium-code-codex-astra-review")
        r2 = load_recipe("hybrid-astra-plan-helium-code-review")
        self.assertEqual((r1.topology, r1.nodes["review"].harness, r1.nodes["review"].model, r1.nodes["review"].effort),
                         ("pipeline_review", "codex", "gpt-6.3-astra", "high"))
        self.assertEqual((r2.topology, r2.nodes["plan"].harness, r2.nodes["review"].harness, len(r2.reviewers)),
                         ("pipeline_review", "codex", "codex", 2))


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

    def test_timeout_partial_credit_roundtrip(self):
        def timeout(cwd, prompt, timeout):
            self.assertIsNone(timeout)
            put(cwd / "src/modify.py", "value = 42\n")
            return AgentCallResult(False, timed_out=True, model="p/m", backend="pi", harness="pi", external_quota=True)

        with patch.object(PiAdapter, "run", side_effect=timeout):
            report = run_recipe(self.code, load_recipe("pi-astra-high"))
        self.assertEqual(report.score.pass_rate, 1 / 3)
        self.assertEqual(report.score.cleanliness, 1)
        self.assertTrue(report.score.timed_out)
        self.assertEqual((report.score.passed_tests, report.score.total_tests), (1, 3))
        write_results(self.run_file, [report], False)
        self.assertIn("1/3 | Yes", self.run_file.with_suffix(".md").read_text(encoding="utf-8"))
        data = bundle.pack_run(self.run_file, self.path, "Tester")
        entry = bundle.regrade_bundle(self.path)["verified_entries"][0]
        self.assertEqual(entry["score"], data["runs"][0]["claimed_score"])
        data["runs"][0]["claimed_score"]["passed_tests"] = 3
        bundle.write_json(self.path, data)
        self.assertTrue(bundle.regrade_bundle(self.path)["tampered"])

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

    def test_legacy_bundle_derives_test_counts(self):
        data = self.pack()
        for row in data["runs"]:
            row.pop("track_kind")
            for key in ("timed_out", "passed_tests", "total_tests", "turing_fact_retention", "turing_anti_slop",
                        "turing_meme_balance"):
                row["claimed_score"].pop(key)
            for call in row["calls"]:
                call.pop("timed_out")
                call.pop("reported_cost_usd")
        bundle.write_json(self.path, data)
        code, audit = bundle.regrade_bundle(self.path)["verified_entries"]
        self.assertEqual((code["score"]["passed_tests"], code["score"]["total_tests"]), (3, 3))
        self.assertFalse(code["score"]["timed_out"])
        self.assertIsNone(audit["score"]["total_tests"])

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
        self.enterContext(patch.object(Path, "home", return_value=self.root))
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


class TuringTests(TempTest):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "t6_homo_turing"
        facts = [dict(id="lock", weight=3, any_keywords=["lockfile", "锁文件"]),
                 dict(id="cache", weight=1, any_keywords=["缓存"])]
        self.text = "LOCKFile 缓存 红茶"
        scenes = []
        for name in ("first", "second"):
            scenes.append(dict(id=name, title=name, prompt=f"Write {name}", required_facts=facts,
                               meme_keywords=["红茶", "暴论", "王道", "下北泽", "（悲）", "（喜）"],
                               spam_keywords=["114514"], min_chars=5, max_chars=200))
            put(self.folder / f"reference_responses/{name}.md", self.text)
        self.data = dict(id=self.folder.name, title="Writing", kind="turing", description="Demo", scenes=scenes)
        put(self.folder / "prompt.md", "Write naturally.")
        put(self.folder / "track.json", json.dumps(self.data))
        self.track = load_track(self.folder)

    def test_schema_and_golden(self):
        self.assertIn("2 golden", verify_track(self.track))
        put(self.folder / "reference_responses/first.md", "值得注意的是")
        with self.assertRaisesRegex(ValueError, "Golden response"):
            verify_track(self.track)
        for invalid in (dict(min_chars=-1), dict(max_chars=4), dict(id="second"), dict(meme_keywords="bad"),
                        dict(required_facts=[]), dict(required_facts=[dict(id="a", weight=0, any_keywords=["a"])])):
            data = deepcopy(self.data)
            data["scenes"][0].update(invalid)
            put(self.folder / "track.json", json.dumps(data))
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load_track(self.folder)

    def test_scoring(self):
        def score(text):
            return score_turing(self.track.scenes[:1], {"first": text})[0]

        self.assertEqual(score(self.text).pass_rate, 1)
        self.assertEqual(score("   ").pass_rate, 0)
        self.assertEqual(score("   ").turing_anti_slop, 0)
        self.assertEqual(score("LOCKfile 红茶").turing_fact_retention, 0.75)
        self.assertEqual(score("锁文件及缓存").turing_meme_balance, 0.4)
        self.assertEqual(score(" 红茶 ").turing_meme_balance, 0.75)
        self.assertEqual(score(self.text + "114514" * 2).turing_meme_balance, 0.5)
        self.assertEqual(score(self.text + "114514" * 5).turing_meme_balance, 0)
        self.assertEqual(score(self.text + "暴论王道下北泽（悲）（喜）").turing_meme_balance, 0.85)
        self.assertEqual(score("首先其次").turing_anti_slop, 1)
        self.assertAlmostEqual(score("首先其次最后总而言之赋能" + "\n1. **" * 3 + "——" * 3).turing_anti_slop, 0.25)
        self.assertEqual(score("抓手" * 9).turing_anti_slop, 0)
        mixed, results = score_turing(self.track.scenes, {"first": self.text, "second": "锁文件 缓存"})
        self.assertAlmostEqual(mixed.pass_rate, (1 + 0.85) / 2)
        self.assertEqual(results[0].required_hits, ["lock", "cache"])

    def test_read_only_topologies(self):
        for topology in ("solo", "plan_code", "pipeline_review", "plan_zerg"):
            spec = parse_recipe(recipe(topology, ["review"]))
            barrier = threading.Barrier(2, timeout=3) if topology in ("pipeline_review", "plan_zerg") else None
            seen = []

            def respond(node, phase, cwd, prompt, timeout, mock, **kwargs):
                self.assertTrue(kwargs["review"])
                self.assertEqual(list(cwd.iterdir()), [])
                seen.append((cwd, prompt))
                if barrier:
                    barrier.wait()
                return AgentCallResult(True, response=self.text)

            with patch("homobench.workflows._call", side_effect=respond):
                report = run_recipe(self.track, spec)
            self.assertEqual(report.score.pass_rate, 1)
            self.assertEqual(len({item[0] for item in seen}), 2)
            prompts = [item[1] for item in seen]
            self.assertEqual(sorted(prompts) if barrier else prompts, ["Write naturally.\n\nWrite first",
                                                                        "Write naturally.\n\nWrite second"])
        with self.assertRaises(ValueError):
            validate_compatibility(parse_recipe(recipe("dual_review", reviewers=2)), self.track)

    def test_cli_offline_regrade_and_author(self):
        self.enterContext(patch.object(bundle, "TRACKS_DIR", self.root))
        self.enterContext(patch.object(cli, "TRACKS_DIR", self.root))
        run_file, path = self.root / "run.json", self.root / "test.bundle.json"
        message = dict(role="assistant", content=[dict(type="text", text=self.text)], usage=dict(cost=dict(total=0.25)))
        proc = subprocess.CompletedProcess([], 0, json.dumps(dict(type="turn_end", message=message)), "")
        with patch("homobench.adapters.run_process", return_value=proc) as run, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["run", "--tracks", self.track.id, "--recipes", "pi-astra-high", "--timeout", "0",
                                       "--out", str(run_file)]), 0)
            self.assertIsNone(run.call_args.args[2])
        fields = dict(author_github_login="demo", author_avatar_url="https://avatars.githubusercontent.com/u/1",
                      author_profile_url="https://github.com/demo")
        data = bundle.pack_run(run_file, path, "Demo", **fields)
        self.assertEqual(data["runs"][0]["scene_responses"]["first"], self.text)
        with patch("homobench.adapters.run_process", side_effect=AssertionError("agent called")):
            board = bundle.build_leaderboard(path, self.root / "board.json")
        entry = board["entries"][0]
        self.assertEqual({k: entry[k] for k in fields}, fields)
        self.assertEqual(entry["case_results"][0]["response"], self.text)
        self.assertEqual(entry["case_results"][0]["anti_slop_score"], 1)
        self.assertEqual(entry["case_results"][0]["score"], 1)
        self.assertEqual(entry["score"]["estimated_total_usd"], 0.5)
        self.assertEqual(entry["score"]["turing_fact_retention"], 1)
        data["runs"][0]["scene_responses"]["first"] = "值得注意的是"
        bundle.write_json(path, data)
        self.assertTrue(bundle.regrade_bundle(path)["tampered"])


class DiscoveryAndLoginTests(TempTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(Path, "home", return_value=self.root))

    def test_detect_only_model_ids(self):
        store = {"opencode-go": {"models": [{"id": "deepseek-v4-pro", "name": "not-public"}], "apiKey": "not-public"}}
        put(self.root / ".pi/agent/models-store.json", json.dumps(store))
        original = Path.read_text

        def read(path, **kwargs):
            self.assertNotEqual(path.name, "auth.json")
            return original(path, **kwargs)

        def probe(cmd, cwd, timeout):
            output = "gemini-4-neon-high" if cmd[1] == "models" else "tool 1.2.3 not-public"
            return subprocess.CompletedProcess(cmd, 0, output, "")

        with patch("homobench.detect.shutil.which", side_effect=lambda cmd: cmd if cmd in ("agy", "pi") else None), \
                patch("homobench.detect.run_process", side_effect=probe), patch.object(Path, "read_text", read), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["detect", "--json"]), 0)
        self.assertNotIn("not-public", out.getvalue())
        data = json.loads(out.getvalue())
        self.assertEqual(data["harnesses"]["pi"]["version"], "1.2.3")
        self.assertEqual(data["harnesses"]["pi"]["models"], ["opencode-go/deepseek-v4-pro"])
        self.assertIn("pi-deepseek-v4-pro", data["recommended_recipes"])
        self.assertIn("agy-neon-high", data["recommended_recipes"])
        self.assertNotIn("pi-astra-high", data["recommended_recipes"])

    def test_device_login_and_scoped_submit(self):
        endpoint = "https://arena.invalid"
        user = dict(github_login="demo", avatar_url="https://avatars.githubusercontent.com/u/1", profile_url="https://github.com/demo")
        replies = [dict(device_code="private-device", user_code="demo-code", verification_uri="https://github.com/login/device",
                        interval=1, expires_in=60), dict(status="pending"), dict(status="slow_down", interval=10),
                   dict(status="authorized", token="test-bearer", user=user), {}, {}, {}]
        with patch("urllib.request.urlopen", side_effect=[io.BytesIO(json.dumps(r).encode()) for r in replies]) as post, \
                patch("homobench.auth.time.sleep") as sleep, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["login", "--endpoint", endpoint + "/"]), 0)
            self.assertEqual(sleep.call_args.args, (10,))
            requests = [c.args[0] for c in post.call_args_list]
            self.assertEqual(requests[0].full_url, endpoint + "/api/auth/device/start")
            self.assertEqual(requests[-1].full_url, endpoint + "/api/auth/device/poll")
            self.assertEqual(json.loads(requests[-1].data), {"device_code": "private-device"})
            auth = self.root / ".homobench/auth.json"
            if os.name == "posix":
                self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(auth.read_text(encoding="utf-8")),
                             dict(endpoint=endpoint, token="test-bearer", github_login="demo",
                                  github_avatar_url=user["avatar_url"], github_profile_url=user["profile_url"]))
            path = self.root / "test.bundle.json"
            put(path, "{}")
            for url, args, expected in [(endpoint, [], "Bearer test-bearer"), (endpoint + ".other", [], None),
                                        (endpoint, ["--token", "override"], "Bearer override")]:
                self.assertEqual(cli.main(["submit", str(path), "--endpoint", url, *args]), 0)
                self.assertEqual(post.call_args.args[0].get_header("Authorization"), expected)
        self.assertIn("demo-code", out.getvalue())
        self.assertNotIn("private-device", out.getvalue())
        self.assertNotIn("test-bearer", out.getvalue())


class TrackRegistrationTests(TempTest):
    def test_t7_to_t10_expected_coding_kind_and_ui_registration(self):
        repo_root = Path(__file__).resolve().parents[1]
        for tid in (
            "t7_brownfield_feature_evolution",
            "t8_consensus_chaos_engine",
            "t9_optimizing_compiler",
            "t10_cost_query_optimizer",
        ):
            track_dir = self.root / tid
            put(track_dir / "prompt.md", "Demo prompt")
            put(track_dir / "track.json", json.dumps(dict(id=tid, title="Demo", kind="review")))
            with self.subTest(track_id=tid), self.assertRaisesRegex(ValueError, f"{tid} must be a coding track"):
                load_track(track_dir)
            for rel in ("worker/src/index.ts", "arena/src/data.ts", "arena/src/main.ts"):
                text = (repo_root / rel).read_text(encoding="utf-8")
                with self.subTest(track_id=tid, file=rel):
                    self.assertIn(tid, text)

        main_ts = (repo_root / "arena/src/main.ts").read_text(encoding="utf-8")
        self.assertIn("authLoading", main_ts)
        self.assertIn("Live Worker API active, but GitHub OAuth credentials are not configured", main_ts)
        self.assertNotIn("https://<your-arena-worker>", main_ts)
        self.assertIn("homobench submit submissions/my_handle_20261219.bundle.json --endpoint", main_ts)

