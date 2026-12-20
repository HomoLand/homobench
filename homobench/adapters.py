"""Agent transports. A returned call never owns a still-running subprocess."""

import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from time import perf_counter

from .models import AgentCallResult, Changeset, NodeSpec
from .snapshot import apply_changes, matches, temporary_dir

ASTRA_SCRIPT = r"C:\Users\Sajo\.gemini\config\skills\tech-lead-orchestration\scripts\astra.py"
ASTRA_MODEL = "gpt-6.3-astra"


def run_process(cmd: list[str], cwd: Path, timeout: float | None, *, env=None,
                stdin_text: str | None = None) -> subprocess.CompletedProcess:
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    # Never let a calling git hook redirect sandbox operations into the source index.
    child_env = dict(os.environ, PWD=str(cwd.resolve())) if env is None else dict(env)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        child_env.pop(key, None)
    with subprocess.Popen(
        cmd, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL if stdin_text is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **group,
    ) as proc:
        try:
            out, err = proc.communicate(input=stdin_text, timeout=timeout or None)
        except BaseException:
            # Also reap children if the caller interrupts a run with Ctrl+C.
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate()
                proc.wait()
            raise
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _json_output(output: str) -> dict:
    # Agy may print one or more warnings before a pretty-printed object.
    output = output.lstrip("\ufeff")
    for match in re.finditer(r"(?m)^\s*\{", output):
        try:
            obj = json.loads(output[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise ValueError("Missing or invalid JSON output")


def _tokens(data: dict) -> dict[str, int | None]:
    usage = data.get("usage") or data.get("usageMetadata") or data.get("stats") or data
    if not isinstance(usage, dict):
        usage = {}

    def count(*keys):
        for key in keys:
            value = usage.get(key)
            if type(value) is int and value >= 0:
                return value
        return None

    return {
        "input_tokens": count("input_tokens", "inputTokens", "promptTokenCount", "prompt_tokens", "input"),
        "output_tokens": count("output_tokens", "outputTokens", "candidatesTokenCount", "completion_tokens", "output"),
        "thinking_tokens": count("thinking_tokens", "thinkingTokens", "thoughtsTokenCount", "reasoning_tokens", "reasoning"),
        "cache_read_tokens": count("cache_read_tokens", "cache_read_input_tokens", "cacheReadTokens",
                                   "cachedContentTokenCount", "cached_tokens", "cacheRead"),
    }


def _events(output: str):
    for line in output.lstrip("\ufeff").split("\n"):
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("Invalid JSON event")
        if event.get("type") == "error":
            raise ValueError(str(event.get("error")))
        yield event


def _usage_totals(steps: list[dict]) -> dict:
    # Never present a partial dollar sum or partial token total as the exact price of a multi-turn call.
    totals = {}
    costs = []
    parsed = [_tokens(usage) for usage in steps]
    if steps and all(t.get("input_tokens") is not None and t.get("output_tokens") is not None for t in parsed):
        for t in parsed:
            for key, count in t.items():
                if count is not None:
                    totals[key] = totals.get(key, 0) + count
    for usage in steps:
        cost = usage.get("cost")
        if isinstance(cost, dict):
            cost = cost.get("total")
        if type(cost) in (float, int) and math.isfinite(cost) and cost >= 0:
            costs.append(cost)
    if costs and len(costs) == len(steps):
        totals["reported_cost_usd"] = sum(costs)
    return totals


def _pi_output(output: str) -> dict:
    response = ""
    turns = []
    error = None
    saw_error = False
    for event in _events(output):
        if event.get("type") not in ("message_end", "turn_end"):
            continue
        message = event.get("message") or {}
        if event["type"] == "turn_end":
            turns.append(message.get("usage") or event.get("usage") or {})
        if message.get("role") == "assistant":
            if message.get("stopReason") == "error" or message.get("errorMessage"):
                error = message.get("errorMessage") or "Pi assistant error"
                saw_error = True
            else:
                error = None
            response = "".join(part["text"] for part in message.get("content", [])
                               if isinstance(part, dict) and part.get("type") == "text")
    data = {"response": response} if saw_error else {"response": response, **_usage_totals(turns)}
    if error:
        data["error"] = error
    return data


def _opencode_output(output: str) -> dict:
    chunks, steps = [], []
    final = summary = None
    for event in _events(output):
        part = event.get("part") or event
        if event.get("type") == "text":
            chunks.append(part["text"])
        if "result" in event or "response" in event:
            final = event.get("response") or event.get("result")
        if event.get("is_error") or event.get("error"):
            raise ValueError("OpenCode reported an error")
        tokens = part.get("tokens") or part.get("usage") or event.get("usage")
        step_finished = event.get("type") in ("step_finish", "step-finish")
        if not tokens and not step_finished:
            continue
        usage = dict(tokens or {})
        if isinstance(usage.get("cache"), dict):
            usage["cacheRead"] = usage["cache"].get("read")
        if "cost" in part or "cost" in event:
            usage["cost"] = part.get("cost", event.get("cost"))
        if step_finished:
            steps.append(usage)
        else:
            summary = usage
    # Some versions also emit a cumulative summary; don't bill it twice.
    return {"response": final or "".join(chunks), **_usage_totals(steps or [summary or {}])}


def _codex_output(output: str) -> dict:
    last_agent_message = ""
    turns = []
    started_turns = 0
    error = None
    for line in output.lstrip("\ufeff").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "turn.started":
            started_turns += 1
        elif event_type in ("error", "turn.failed"):
            raw_err = event.get("message") or event.get("error")
            if isinstance(raw_err, dict):
                raw_err = raw_err.get("message") or str(raw_err)
            error = str(raw_err if raw_err is not None and raw_err != "" else event)
        elif event_type == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                last_agent_message = item["text"]
        elif event_type == "turn.completed":
            turns.append(event.get("usage"))
    data: dict = {"response": last_agent_message}
    if error:
        data["error"] = error
        return data

    def _is_count(value) -> bool:
        return type(value) is int and value >= 0

    if (turns and (started_turns == 0 or len(turns) == started_turns)
            and all(isinstance(u, dict) and _is_count(u.get("input_tokens")) and _is_count(u.get("output_tokens"))
                    for u in turns)):
        total_in = 0
        total_out = 0
        total_cached = 0
        total_think = 0
        all_thinking = True
        for u in turns:
            raw_in = u["input_tokens"]
            raw_cached = u.get("cached_input_tokens")
            cached = raw_cached if _is_count(raw_cached) else 0
            total_in += max(0, raw_in - cached)
            total_cached += cached
            total_out += u["output_tokens"]
            raw_think = u.get("reasoning_output_tokens")
            if _is_count(raw_think):
                total_think += raw_think
            else:
                all_thinking = False
        data["input_tokens"] = total_in
        data["output_tokens"] = total_out
        data["cache_read_tokens"] = total_cached
        if all_thinking:
            data["thinking_tokens"] = total_think
    return data


def _invoke(cmd, cwd, timeout, model, backend, output_file=None, *, effort=None, stdin_text=None) -> AgentCallResult:
    start = perf_counter()
    call = AgentCallResult(False, model=model, backend=backend, harness=backend, effort=effort,
                           external_quota=ADAPTERS[backend].external_quota)
    try:
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PWD=str(cwd.resolve()))
        proc = run_process(cmd, cwd, timeout or None, env=env, stdin_text=stdin_text)
        if backend in ("pi", "opencode"):
            data = _pi_output(proc.stdout) if backend == "pi" else _opencode_output(proc.stdout)
            if not (proc.returncode or data.get("is_error") or data.get("error") or data.get("ok") is False):
                call.reported_cost_usd = data.get("reported_cost_usd")
        elif backend == "codex":
            data = _codex_output(proc.stdout)
        elif backend == "shell":
            data = {"response": proc.stdout}
        else:
            try:
                data = _json_output(proc.stdout)
            except ValueError as error:
                if output_file is None or proc.returncode:
                    raise ValueError(f"{error}: {(proc.stderr or proc.stdout)[-2000:]}") from error
                data = {}  # only the Astra response file is authoritative
        if not (backend in ("codex", "pi", "opencode")
                and (proc.returncode or data.get("is_error") or data.get("error") or data.get("ok") is False)):
            for key, value in _tokens(data).items():
                setattr(call, key, value)
        if proc.returncode or data.get("is_error") or data.get("error") or data.get("ok") is False:
            reason = data.get("error") or data.get("stderr_tail") or proc.stderr or proc.stdout
            call.raw_error = f"{backend} exit {proc.returncode}: {str(reason)[-2000:]}"
        else:
            if backend == "codex":
                response = ""
                if output_file is not None and output_file.exists():
                    file_text = output_file.read_text(encoding="utf-8", errors="replace")
                    if file_text.strip():
                        response = file_text
                if not response:
                    response = data.get("response") or ""
            elif output_file is not None and (backend != "shell" or output_file.exists()):
                response = output_file.read_text(encoding="utf-8", errors="replace")
            else:
                response = data.get("response") or data.get("result") or data.get("text")
            if not isinstance(response, str) or not response.strip():
                raise ValueError("Empty agent response")
            call.response = response
            call.ok = True
    except subprocess.TimeoutExpired:
        call.timed_out = True
        call.raw_error = f"Timeout after {timeout}s"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        call.raw_error = str(error)
    call.duration_seconds = perf_counter() - start
    return call


MANAGED_FLAGS = ("--model", "-m", "--cwd", "-C", "--output", "-o", "--prompt", "-p", "--sandbox", "-s",
                 "--dangerously-skip-permissions", "--permission-mode", "--ephemeral", "--add-dir", "--tools",
                 "--no-guard", "--skip-git-repo-check", "--thinking", "--effort", "--format", "--full-auto",
                 "--no-session", "--print-timeout", "--disable-slash-commands", "--config", "-c",
                 "--mode", "--variant", "--auto", "--dir", "--file", "-f", "--json")


def _guard_args(args):
    if not isinstance(args, (list, tuple)):
        raise ValueError("extra_args must be an argv list")
    for arg in args:
        if not isinstance(arg, str) or "\0" in arg or arg == "--" or arg.startswith(MANAGED_FLAGS):
            raise ValueError(f"Invalid or managed extra_args override: {arg!r}")


class AgyAdapter:
    MAX_INLINE_PROMPT = 20000
    effort_mode = "slug"
    external_quota = False

    @staticmethod
    def model_effort(model, effort):
        if effort and not model.endswith("-" + effort):
            raise ValueError("agy effort must match model suffix")
        suffix = model.rsplit("-", 1)[-1]
        return effort or (suffix if suffix in {"low", "medium", "high", "xhigh"} else None)

    def __init__(self, model: str, *, effort=None, extra_args=()):
        _guard_args(extra_args)
        self.model = model
        self.effort = self.model_effort(model, effort)
        self.extra_args = extra_args

    def run(self, cwd: Path, prompt: str, timeout: float | None = 0) -> AgentCallResult:
        exe = shutil.which("agy") or "agy"
        timeout = timeout or 0
        if len(prompt) <= self.MAX_INLINE_PROMPT:
            cmd = [exe, "-p", prompt, "--model", self.model,
                   "--dangerously-skip-permissions", "--disable-slash-commands",
                   "--output-format", "json", "--print-timeout", f"{timeout:g}s"]
            return _invoke([*cmd, *self.extra_args], cwd, timeout, self.model, "agy", effort=self.effort)
        # Windows CreateProcess caps command lines around 32 KB; offload huge prompts outside sandbox.
        with temporary_dir("hb_agy_") as artifacts:
            prompt_file = artifacts / "prompt.md"
            prompt_file.write_text(prompt, encoding="utf-8", newline="")
            short = f"Read and follow every instruction in {prompt_file} strictly."
            cmd = [exe, "-p", short, "--add-dir", str(artifacts), "--model", self.model,
                   "--dangerously-skip-permissions", "--disable-slash-commands",
                   "--output-format", "json", "--print-timeout", f"{timeout:g}s"]
            return _invoke([*cmd, *self.extra_args], cwd, timeout, self.model, "agy", effort=self.effort)


class AstraAdapter:
    effort_mode = "flag"
    external_quota = True

    def __init__(self, mode: str = "run", effort: str = "high", model: str = ASTRA_MODEL, *, extra_args=()):
        _guard_args(extra_args)
        self.mode = mode
        self.effort = effort or "high"
        self.model = model
        self.extra_args = extra_args

    def run(self, cwd: Path, prompt: str, timeout: float | None = 0) -> AgentCallResult:
        with temporary_dir("hb_astra_") as artifacts:
            source = artifacts / "prompt.txt"
            target = artifacts / "response.txt"
            source.write_text(prompt, encoding="utf-8", newline="")
            script = Path(os.environ.get("ASTRA_SCRIPT") or ASTRA_SCRIPT).resolve()
            cmd = [sys.executable, str(script), self.mode, "--effort", self.effort,
                   "--model", self.model, "--cwd", str(cwd.resolve()), "--prompt-file", str(source),
                   "--output", str(target), "--ephemeral"]
            if self.mode == "review":
                cmd.append("--no-guard")
            return _invoke([*cmd, *self.extra_args], cwd, timeout, self.model, "astra", target, effort=self.effort)


class _CLIAdapter:
    effort_mode = None
    external_quota = True
    harness: str

    def __init__(self, model: str, effort=None, *, read_only=False, extra_args=()):
        _guard_args(extra_args)
        if effort and not self.effort_mode:
            raise ValueError(f"{self.harness} does not support effort")
        self.model, self.effort = model, effort
        self.read_only, self.extra_args = read_only, extra_args

    def _run(self, cmd, cwd, prompt, timeout, output_file=None, *, tail=()):
        cmd[0] = shutil.which(cmd[0]) or cmd[0]
        return _invoke([*cmd, *self.extra_args, *tail], cwd, timeout, self.model, self.harness,
                       output_file, effort=self.effort, stdin_text=prompt)


class PiAdapter(_CLIAdapter):
    harness = "pi"
    effort_mode = "flag"

    def run(self, cwd: Path, prompt: str, timeout: float | None = 0) -> AgentCallResult:
        cmd = ["pi", "--mode", "json", "-p", "--no-session", "--model", self.model]
        if self.effort:
            cmd.extend(["--thinking", self.effort])
        if self.read_only:
            cmd.extend(["--tools", "read,grep,find,ls"])
        with temporary_dir("hb_pi_") as artifacts:
            source = artifacts / "prompt.md"
            source.write_text(prompt, encoding="utf-8", newline="")
            tail = (f"@{source}", "Follow the instructions in the attached file strictly.")
            return self._run(cmd, cwd, None, timeout, tail=tail)


class CodexAdapter(_CLIAdapter):
    harness = "codex"
    effort_mode = "config"

    def run(self, cwd: Path, prompt: str, timeout: float | None = 0) -> AgentCallResult:
        with temporary_dir("hb_codex_") as artifacts:
            target = artifacts / "response.txt"
            cmd = ["codex", "exec", "-C", str(cwd.resolve()), "--model", self.model,
                   "--ephemeral", "--json", "--output-last-message", str(target)]
            if self.effort:
                cmd.extend(["-c", f"model_reasoning_effort={json.dumps(self.effort)}"])
            if self.read_only or not (cwd / ".git").exists():
                cmd.extend(["-s", "read-only", "--skip-git-repo-check"])
            else:
                # On Windows, codex's workspace-write restricted user writes new files with
                # an unreadable sandbox DACL; use danger-full-access inside HomoBench's isolated temp dir.
                cmd.extend(["-s", "danger-full-access" if os.name == "nt" else "workspace-write"])
            return self._run(cmd, cwd, prompt, timeout, target, tail=("-",))


class ClaudeCodeAdapter(_CLIAdapter):
    harness = "claude-code"

    def run(self, cwd: Path, prompt: str, timeout: float | None = 0) -> AgentCallResult:
        cmd = ["claude", "-p", "--model", self.model, "--output-format", "json"]
        cmd.extend(["--permission-mode", "plan"] if self.read_only else ["--dangerously-skip-permissions"])
        return self._run(cmd, cwd, prompt, timeout)


class OpenCodeAdapter(_CLIAdapter):
    harness = "opencode"
    effort_mode = "variant"

    def run(self, cwd: Path, prompt: str, timeout: float | None = 0) -> AgentCallResult:
        cmd = ["opencode", "run", "--model", self.model, "--format", "json"]
        if self.effort:
            cmd.extend(["--variant", self.effort])
        if not self.read_only:
            cmd.append("--auto")
        cmd.extend(["--dir", str(cwd.resolve())])
        if len(prompt) <= 12000:
            return self._run(cmd, cwd, None, timeout, tail=(prompt,))
        with temporary_dir("hb_opencode_") as artifacts:
            source = artifacts / "prompt.md"
            source.write_text(prompt, encoding="utf-8", newline="")
            return self._run(cmd, cwd, None, timeout, tail=("-f", str(source), "Follow the attached prompt file strictly."))


class ShellAdapter:
    effort_mode = "template"
    external_quota = True
    placeholders = {"cwd", "model", "effort", "prompt_file", "output_file"}

    @classmethod
    def validate_template(cls, command_template, effort):
        if (not isinstance(command_template, (list, tuple)) or not command_template
                or not all(isinstance(s, str) and "\0" not in s for s in command_template)
                or not command_template[0].strip()):
            raise ValueError("shell requires a command_template argv list")
        fields = set(re.findall(r"\{(\w+)\}", " ".join(command_template)))
        if fields - cls.placeholders or (effort and "effort" not in fields):
            raise ValueError("Unsupported shell placeholder or missing {effort}")

    def __init__(self, model: str, command_template, *, effort=None, extra_args=()):
        _guard_args(extra_args)
        self.validate_template(command_template, effort)
        self.command_template, self.extra_args = command_template, extra_args
        self.model, self.effort = model, effort

    def run(self, cwd: Path, prompt: str, timeout: float | None = 0) -> AgentCallResult:
        with temporary_dir("hb_shell_") as artifacts:
            source, target = artifacts / "prompt.txt", artifacts / "response.txt"
            source.write_text(prompt, encoding="utf-8", newline="")
            values = dict(cwd=str(cwd.resolve()), model=self.model, effort=self.effort or "",
                          prompt_file=str(source), output_file=str(target))
            cmd = [re.sub(r"\{(\w+)\}", lambda m: values[m[1]], s) for s in self.command_template]
            return _invoke([*cmd, *self.extra_args], cwd, timeout, self.model, "shell", target, effort=self.effort)


class MockAdapter:
    """Apply only the assigned reference edits; optional partial writes exercise failed merges."""

    effort_mode = "simulated"
    external_quota = False

    def __init__(self, model: str, *, edits: Changeset | None = None, allowed_paths=(),
                 response: str = "VERDICT: PASS", fail: bool = False, violation: str | None = None):
        self.model = model
        self.edits = edits
        self.allowed_paths = allowed_paths
        self.response = response
        self.fail = fail
        self.violation = violation

    def run(self, cwd: Path, prompt: str, timeout: float | None = 0) -> AgentCallResult:
        if self.edits:
            selected = {p for p in self.edits.all_changed_paths
                        if not self.allowed_paths or matches(p, self.allowed_paths)}
            apply_changes(cwd, self.edits, selected)
        if self.violation:
            apply_changes(cwd, Changeset(added={self.violation: b"mock violation\n"}))
        return AgentCallResult(not self.fail, response=self.response if not self.fail else "",
                               model=self.model, backend="mock", harness="mock", input_tokens=0, output_tokens=0,
                               cache_read_tokens=0, thinking_tokens=0, external_quota=self.model == ASTRA_MODEL,
                               raw_error="mock failure" if self.fail else None)


ADAPTERS = {
    "agy": AgyAdapter, "astra": AstraAdapter, "pi": PiAdapter, "codex": CodexAdapter,
    "claude-code": ClaudeCodeAdapter, "opencode": OpenCodeAdapter, "shell": ShellAdapter, "mock": MockAdapter,
}


def validate_node(node: NodeSpec) -> None:
    """Check capabilities without constructing an adapter, including during public regrade."""
    if not isinstance(node.harness, str) or node.harness not in ADAPTERS:
        raise ValueError(f"Unknown harness: {node.harness!r}")
    if not isinstance(node.model, str) or not node.model.strip() or node.model.startswith("-") or "\0" in node.model:
        raise ValueError("Invalid model")
    if node.effort is not None and (not isinstance(node.effort, str) or "\0" in node.effort or node.effort.startswith("-")):
        raise ValueError("Invalid effort")
    adapter = ADAPTERS[node.harness]
    _guard_args(node.extra_args)
    if node.command_template and adapter.effort_mode != "template":
        raise ValueError("command_template is only supported by shell")
    if adapter.effort_mode == "template":
        adapter.validate_template(node.command_template, node.effort)
    elif adapter.effort_mode == "slug":
        adapter.model_effort(node.model, node.effort)
    elif adapter.effort_mode == "simulated" and node.extra_args:
        raise ValueError("mock does not support extra_args")
    elif node.effort and not adapter.effort_mode:
        raise ValueError(f"{node.harness} does not support effort")


def make_adapter(node: NodeSpec, *, read_only=False, **mock_options):
    validate_node(node)
    adapter = ADAPTERS[node.harness]
    if adapter is MockAdapter:
        return adapter(node.model, **mock_options)
    options = dict(model=node.model, effort=node.effort, extra_args=node.extra_args)
    if adapter is ShellAdapter:
        return adapter(command_template=node.command_template, **options)
    if adapter is AgyAdapter:
        return adapter(**options)
    if adapter is AstraAdapter:
        return adapter(mode="review" if read_only else "run", **options)
    return adapter(read_only=read_only, **options)
