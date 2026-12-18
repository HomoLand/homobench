"""Local capability discovery without authentication probes or model calls."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .adapters import ASTRA_SCRIPT, run_process
from .recipes import list_recipes
from .snapshot import temporary_dir

HARNESSES = ("agy", "pi", "codex", "opencode", "claude")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]*(?:/[A-Za-z0-9_.:+-]+)*")


def _pi_models() -> list[str]:
    path = Path.home() / ".pi" / "agent" / "models-store.json"
    if path.is_symlink():
        return []
    try:
        store = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(store, dict):
        return []
    ids = set()
    for provider, config in store.items():
        if not isinstance(config, dict) or not isinstance(config.get("models"), list):
            continue
        for model in config["models"]:
            name = model.get("id") if isinstance(model, dict) else model
            if isinstance(name, str) and MODEL_ID.fullmatch(name) and MODEL_ID.fullmatch(provider):
                ids.add(name if name.startswith(provider + "/") else f"{provider}/{name}")
    return sorted(ids)


def _probe(exe: str, arg: str, cwd: Path) -> str:
    try:
        proc = run_process([exe, arg], cwd, 15 if arg == "models" else 8)
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode:
        return ""
    return (proc.stdout or proc.stderr) if arg == "--version" else proc.stdout


def detect() -> dict:
    harnesses = {}
    with temporary_dir("hb_detect_") as cwd:
        for name in HARNESSES:
            exe = shutil.which(name)
            version = re.search(r"\b\d+\.\d+\.\d+\b", _probe(exe, "--version", cwd)) if exe else None
            models = []
            if exe and name == "pi":
                models = _pi_models()
            elif exe and name == "agy":
                models = sorted(set(re.findall(r"\b(?:gemini|claude|gpt)-[a-zA-Z0-9.-]+", _probe(exe, "models", cwd))))
            elif exe and name == "opencode":
                models = sorted({line for line in _probe(exe, "models", cwd).splitlines()
                                 if "/" in line and MODEL_ID.fullmatch(line)})
            harnesses[name] = dict(installed=bool(exe), version=version[0] if version else None, models=models)

    def available(node):
        if node.harness == "astra":
            return Path(os.environ.get("ASTRA_SCRIPT") or ASTRA_SCRIPT).is_file()
        name = "claude" if node.harness == "claude-code" else node.harness
        info = harnesses.get(name)
        return info and info["installed"] and (not info["models"] or node.model in info["models"])

    recommended = [r.id for r in list_recipes() if all(available(n) for n in (*r.nodes.values(), *r.reviewers))]
    return dict(harnesses=harnesses, recommended_recipes=recommended)


def format_detection(data: dict) -> str:
    lines = []
    for name, info in data["harnesses"].items():
        version = info["version"] or ("installed" if info["installed"] else "not found")
        lines.append(f"{name}: {version}")
        if info["models"]:
            lines.append("  Models: " + ", ".join(info["models"]))
    lines.append("Recommended recipes (authentication not checked):")
    lines.extend("  " + name for name in data["recommended_recipes"] or ["none"])
    return "\n".join(lines)
