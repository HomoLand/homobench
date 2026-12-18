"""Agent transports. A returned call never owns a still-running subprocess."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from time import perf_counter

from .models import AgentCallResult, Changeset
from .snapshot import apply_changes, matches, temporary_dir

ASTRA_SCRIPT = r"C:\Users\Sajo\.gemini\config\skills\tech-lead-orchestration\scripts\astra.py"
ASTRA_MODEL = "gpt-6.3-astra"


def run_process(cmd: list[str], cwd: Path, timeout: float, *, env=None) -> subprocess.CompletedProcess:
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    # Never let a calling git hook redirect sandbox operations into the source index.
    child_env = dict(os.environ if env is None else env, PWD=str(cwd.resolve()))
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        child_env.pop(key, None)
    with subprocess.Popen(
        cmd, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **group,
    ) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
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
        "input_tokens": count("input_tokens", "inputTokens", "promptTokenCount", "prompt_tokens"),
        "output_tokens": count("output_tokens", "outputTokens", "candidatesTokenCount", "completion_tokens"),
        "thinking_tokens": count("thinking_tokens", "thinkingTokens", "thoughtsTokenCount", "reasoning_tokens"),
        "cache_read_tokens": count("cache_read_tokens", "cache_read_input_tokens", "cacheReadTokens",
                                   "cachedContentTokenCount", "cached_tokens"),
    }


def _invoke(cmd, cwd, timeout, model, backend, output_file=None) -> AgentCallResult:
    start = perf_counter()
    call = AgentCallResult(False, model=model, backend=backend, external_quota=output_file is not None)
    try:
        proc = run_process(cmd, cwd, timeout, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        try:
            data = _json_output(proc.stdout)
        except ValueError as error:
            if output_file is None or proc.returncode:
                raise ValueError(f"{error}: {(proc.stderr or proc.stdout)[-2000:]}") from error
            data = {}  # only the Astra response file is authoritative
        for key, value in _tokens(data).items():
            setattr(call, key, value)
        if proc.returncode or data.get("is_error") or data.get("error") or data.get("ok") is False:
            reason = data.get("error") or data.get("stderr_tail") or proc.stderr or proc.stdout
            call.raw_error = f"{backend} exit {proc.returncode}: {str(reason)[-2000:]}"
        else:
            if output_file is not None:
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
    except (OSError, ValueError) as error:
        call.raw_error = str(error)
    call.duration_seconds = perf_counter() - start
    return call


class AgyAdapter:
    MAX_INLINE_PROMPT = 20000

    def __init__(self, model: str):
        self.model = model

    def run(self, cwd: Path, prompt: str, timeout: float = 240) -> AgentCallResult:
        exe = shutil.which("agy") or "agy"
        if len(prompt) <= self.MAX_INLINE_PROMPT:
            cmd = [exe, "-p", prompt, "--model", self.model,
                   "--dangerously-skip-permissions", "--disable-slash-commands",
                   "--output-format", "json", "--print-timeout", f"{timeout:g}s"]
            return _invoke(cmd, cwd, timeout, self.model, "agy")
        # Windows CreateProcess caps command lines around 32 KB; offload huge prompts outside sandbox.
        with temporary_dir("hb_agy_") as artifacts:
            prompt_file = artifacts / "prompt.md"
            prompt_file.write_text(prompt, encoding="utf-8", newline="")
            short = f"Read and follow every instruction in {prompt_file} strictly."
            cmd = [exe, "-p", short, "--add-dir", str(artifacts), "--model", self.model,
                   "--dangerously-skip-permissions", "--disable-slash-commands",
                   "--output-format", "json", "--print-timeout", f"{timeout:g}s"]
            return _invoke(cmd, cwd, timeout, self.model, "agy")


class AstraAdapter:
    def __init__(self, mode: str = "run", effort: str = "high"):
        self.mode = mode
        self.effort = effort

    def run(self, cwd: Path, prompt: str, timeout: float = 240) -> AgentCallResult:
        with temporary_dir("hb_astra_") as artifacts:
            source = artifacts / "prompt.txt"
            target = artifacts / "response.txt"
            source.write_text(prompt, encoding="utf-8", newline="")
            script = Path(os.environ.get("ASTRA_SCRIPT") or ASTRA_SCRIPT).resolve()
            cmd = [sys.executable, str(script), self.mode, "--effort", self.effort,
                   "--cwd", str(cwd.resolve()), "--prompt-file", str(source),
                   "--output", str(target), "--ephemeral"]
            if self.mode == "review":
                cmd.append("--no-guard")
            return _invoke(cmd, cwd, timeout, ASTRA_MODEL, "astra", target)


class MockAdapter:
    """Apply only the assigned reference edits; optional partial writes exercise failed merges."""

    def __init__(self, model: str, *, edits: Changeset | None = None, allowed_paths=(),
                 response: str = "VERDICT: PASS", fail: bool = False, violation: str | None = None):
        self.model = model
        self.edits = edits
        self.allowed_paths = allowed_paths
        self.response = response
        self.fail = fail
        self.violation = violation

    def run(self, cwd: Path, prompt: str, timeout: float = 240) -> AgentCallResult:
        if self.edits:
            selected = {p for p in self.edits.all_changed_paths
                        if not self.allowed_paths or matches(p, self.allowed_paths)}
            apply_changes(cwd, self.edits, selected)
        if self.violation:
            apply_changes(cwd, Changeset(added={self.violation: b"mock violation\n"}))
        return AgentCallResult(not self.fail, response=self.response if not self.fail else "",
                               model=self.model, backend="mock", input_tokens=0, output_tokens=0,
                               cache_read_tokens=0, thinking_tokens=0, external_quota=self.model == ASTRA_MODEL,
                               raw_error="mock failure" if self.fail else None)
