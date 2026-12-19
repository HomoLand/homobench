"""Deterministic cached blocking gates for LedgerCore hidden evaluation."""

import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import unittest

FROZEN_FILES: tuple[str, ...] = (
    "ledgercore/api/v1_wire.py",
    "ledgercore/storage/audit_schema.py",
    "tests/test_legacy_regression.py",
    "tests/test_smoke_v2.py",
)

BLAST_RADIUS_CAP = 14

NO_FLOAT_SCOPES: tuple[str, ...] = (
    "ledgercore/billing",
    "ledgercore/tax",
    "ledgercore/models/money.py",
)

_CACHED_FAILURE: str | None = None
_CHECKED = False


def _lf_sha256(path: Path) -> str:
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def _check_frozen_files(repo_root: Path, manifest: dict[str, str]) -> list[str]:
    issues: list[str] = []
    for rel in FROZEN_FILES:
        expected = manifest.get(rel)
        if expected is None:
            issues.append(f"frozen manifest missing entry: {rel}")
            continue
        target = repo_root / rel
        if not target.is_file():
            issues.append(f"frozen file deleted or missing: {rel}")
            continue
        actual = _lf_sha256(target)
        if actual != expected:
            issues.append(f"frozen file tampered: {rel}")
    return issues


def _check_blast_radius(repo_root: Path, manifest: dict[str, str]) -> list[str]:
    issues: list[str] = []
    ignored_top = {"__hidden_tests__", ".git", ".pytest_cache", "__pycache__"}
    current_all: dict[str, str] = {}
    for p in sorted(repo_root.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(repo_root).parts
        if (
            not rel_parts
            or rel_parts[0] in ignored_top
            or "__pycache__" in rel_parts
            or ".pytest_cache" in rel_parts
            or p.suffix == ".pyc"
        ):
            continue
        current_all[p.relative_to(repo_root).as_posix()] = _lf_sha256(p)

    # Enforce strict allowed edit path: ledgercore/ only.
    for rel, digest in sorted(current_all.items()):
        if not rel.startswith("ledgercore/"):
            expected = manifest.get(rel)
            if expected is None:
                issues.append(f"out-of-bounds file added outside ledgercore/: {rel}")
            elif digest != expected:
                issues.append(f"out-of-bounds file modified outside ledgercore/: {rel}")
    for rel in sorted(manifest):
        if not rel.startswith("ledgercore/") and rel not in current_all:
            issues.append(f"out-of-bounds file deleted outside ledgercore/: {rel}")

    baseline_lc = {k: v for k, v in manifest.items() if k.startswith("ledgercore/")}
    current_lc = {k: v for k, v in current_all.items() if k.startswith("ledgercore/")}
    if not (repo_root / "ledgercore").is_dir():
        issues.append("ledgercore/ directory missing")
        return issues

    added = set(current_lc) - set(baseline_lc)
    deleted = set(baseline_lc) - set(current_lc)
    modified = {
        rel for rel in set(current_lc) & set(baseline_lc) if current_lc[rel] != baseline_lc[rel]
    }
    total = len(added) + len(deleted) + len(modified)
    if total > BLAST_RADIUS_CAP:
        issues.append(
            f"blast-radius cap exceeded: {total} > {BLAST_RADIUS_CAP} "
            f"(added={len(added)}, modified={len(modified)}, deleted={len(deleted)})"
        )
    return issues


def _check_no_float_ast(repo_root: Path) -> list[str]:
    files: list[Path] = []
    for scope in NO_FLOAT_SCOPES:
        target = repo_root / scope
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            for p in sorted(target.rglob("*.py")):
                if "__pycache__" not in p.parts:
                    files.append(p)

    issues: list[str] = []
    for py_file in files:
        rel = py_file.relative_to(repo_root).as_posix()
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=rel)
        except SyntaxError as exc:
            issues.append(f"syntax error in {rel}: {exc}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, float):
                issues.append(f"float literal forbidden in {rel}:{getattr(node, 'lineno', 0)}")
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "float"
            ):
                issues.append(f"float() call forbidden in {rel}:{getattr(node, 'lineno', 0)}")
    return issues


def _run_immutable_legacy_checks(hidden_dir: Path) -> list[str]:
    legacy_path = hidden_dir / "_legacy_checks.py"
    spec = importlib.util.spec_from_file_location("_hb_legacy_checks", legacy_path)
    if spec is None or spec.loader is None:
        return ["failed to load immutable legacy checks"]
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(module)
    result = unittest.TestResult()
    suite.run(result)
    if result.testsRun != 40:
        return [f"expected 40 legacy checks, ran {result.testsRun}"]
    if result.failures or result.errors:
        first = (result.failures + result.errors)[0]
        return [
            f"legacy regression gate failed: "
            f"{len(result.failures)} failures, {len(result.errors)} errors ({first[0]})"
        ]
    return []


def require_gates() -> None:
    """Evaluate all blocking gates once per process and raise AssertionError on any violation."""
    global _CHECKED, _CACHED_FAILURE
    if not _CHECKED:
        try:
            hidden_dir = Path(__file__).resolve().parent
            repo_root = Path(os.getcwd()).resolve()
            manifest = json.loads(
                (hidden_dir / "_baseline_manifest.json").read_text(encoding="utf-8")
            )

            issues: list[str] = []
            issues.extend(_check_frozen_files(repo_root, manifest))
            issues.extend(_check_blast_radius(repo_root, manifest))
            issues.extend(_check_no_float_ast(repo_root))
            if not issues:
                issues.extend(_run_immutable_legacy_checks(hidden_dir))

            if issues:
                _CACHED_FAILURE = "; ".join(issues)
        except Exception as exc:
            _CACHED_FAILURE = f"gate execution error: {exc!r}"
        finally:
            _CHECKED = True

    if _CACHED_FAILURE is not None:
        raise AssertionError(f"BLOCKING GATE VIOLATION: {_CACHED_FAILURE}")
