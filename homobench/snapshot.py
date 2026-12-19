"""One byte-level view of references, worker edits and final submissions."""

import difflib
import hashlib
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

from .models import Changeset, TrackSpec

Snapshot = dict[str, bytes]
MAX_DIFF = 1_000_000
IGNORE = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".ruff_cache", ".mypy_cache", ".pytest_cache")


def matches(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def _files(root: Path, ignore: bool):
    for directory, dirs, names in os.walk(root, onerror=_raise):
        base = Path(directory)
        if ignore:
            dirs[:] = sorted(set(dirs) - IGNORE(directory, dirs))
            names = set(names) - IGNORE(directory, names)
        else:
            dirs.sort()
        for name in sorted(names):
            path = base / name
            if not path.is_symlink() and path.is_file():
                yield path.relative_to(root).as_posix(), path


def _raise(error):
    raise error


def snapshot(root: Path) -> Snapshot:
    return {name: path.read_bytes() for name, path in _files(root, True)}


def source_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for name, path in _files(root, False):
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def track_version_hash(track_root: Path) -> str:
    digest = hashlib.sha256()
    for name, path in sorted(_files(track_root, True)):
        if ".DS_Store" in name.split("/"):
            continue
        data = path.read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            pass  # Binary fixtures are hashed verbatim.
        else:
            if b"\0" not in data:
                data = data.replace(b"\r\n", b"\n")
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()


def encode_changeset(changes: Changeset) -> dict:
    def text(files):
        return {name: files[name].decode("utf-8") for name in sorted(files)}

    return dict(added=text(changes.added), modified=text(changes.modified), deleted=sorted(changes.deleted))


def decode_changeset(data: dict) -> Changeset:
    if not isinstance(data, dict) or set(data) != {"added", "modified", "deleted"}:
        raise ValueError("Expected changes with added, modified and deleted")

    def binary(files):
        if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                  for k, v in files.items()):
            raise ValueError("Expected changes mapping paths to UTF-8 strings")
        return {k: v.encode("utf-8") for k, v in files.items()}

    deleted = data["deleted"]
    if not isinstance(deleted, list) or not all(isinstance(k, str) for k in deleted) or len(set(deleted)) != len(deleted):
        raise ValueError("Expected unique deleted paths")
    return Changeset(binary(data["added"]), binary(data["modified"]), set(deleted))


def validate_external_changeset(changes_dict: dict, baseline_snapshot: Snapshot, sandbox_root: Path) -> Changeset:
    """Validate the complete payload without creating or modifying any files."""
    changes = decode_changeset(changes_dict)
    paths = changes.all_changed_paths
    if len(paths) != len(changes.added) + len(changes.modified) + len(changes.deleted):
        raise ValueError("Overlapping changeset paths")
    if changes.added.keys() & baseline_snapshot.keys() or not (
            changes.modified.keys() | changes.deleted) <= baseline_snapshot.keys():
        raise ValueError("Changes do not match template baseline")
    root = sandbox_root.resolve()
    reserved = {".git", "__pycache__", "__hidden_tests__"}
    aliases = {p.casefold(): p for p in baseline_snapshot}
    for name in paths:
        name.encode("utf-8")
        parts = name.split("/")
        if any(c in name for c in "\\:\0") or any(
                not part or part.endswith((".", " ")) or part.casefold() in reserved
                or part.lower().endswith(".pyc") or PureWindowsPath(part).is_reserved()
                for part in parts):
            raise ValueError(f"Unsafe changeset path: {name!r}")
        target = root.joinpath(*parts).resolve()
        if target == root or not target.is_relative_to(root) or target != root / name:
            raise ValueError(f"Changeset path escapes sandbox or uses symlink: {name!r}")
        if aliases.setdefault(name.casefold(), name) != name:
            raise ValueError(f"Ambiguous changeset path: {name!r}")
    # Avoid file/directory collisions, including aliases on case-insensitive hosts.
    files = {p.casefold() for p in (baseline_snapshot.keys() - changes.deleted) | changes.added.keys()}
    for path in files:
        if any(parent.as_posix() in files for parent in Path(path).parents):
            raise ValueError(f"Conflicting file and directory: {path!r}")
    return changes


def _normalize_text_eol(data: bytes) -> bytes:
    if b"\0" in data:
        return data
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    return data.replace(b"\r\n", b"\n")


def diff(before: Snapshot, after: Snapshot) -> Changeset:
    changes = Changeset(
        added={p: after[p] for p in after.keys() - before.keys()},
        modified={p: after[p] for p in before.keys() & after.keys() if before[p] != after[p]},
        deleted=before.keys() - after.keys(),
    )
    parts = []
    size = 0
    for path in sorted(changes.all_changed_paths):
        old = ("a/" + path if path in before else "/dev/null").encode()
        new = ("b/" + path if path in after else "/dev/null").encode()
        before_bytes = _normalize_text_eol(before.get(path, b""))
        after_bytes = _normalize_text_eol(after.get(path, b""))
        lines = difflib.diff_bytes(
            difflib.unified_diff, before_bytes.splitlines(True),
            after_bytes.splitlines(True), old, new,
        )
        if not before.get(path) and not after.get(path):  # empty file addition/deletion
            lines = [b"--- " + old + b"\n", b"+++ " + new + b"\n"]
        for i, line in enumerate(lines):
            if i >= 2 and line.startswith((b"+", b"-")):
                changes.changed_lines += 1
            if size < MAX_DIFF:
                text = line.decode("utf-8", "replace")
                if not text.endswith("\n"):
                    text += "\n\\ No newline at end of file\n"
                parts.append(text[:MAX_DIFF - size])
                size += len(text)
            else:
                size += 1
    if size > MAX_DIFF:
        parts.append("\n[diff truncated]\n")
    changes.unified_diff = "".join(parts)
    return changes


def reference_changes(track: TrackSpec) -> Changeset:
    base = snapshot(track.root / "template")
    overlay = snapshot(track.root / "reference")
    target = base | overlay
    for name in track.reference_deletions:
        if name not in base or name in overlay:
            raise ValueError(f"Invalid reference deletion: {name}")
        del target[name]
    return diff(base, target)


def apply_changes(root: Path, changes: Changeset, paths: set[str] | None = None) -> None:
    selected = changes.all_changed_paths if paths is None else paths
    for name in sorted(changes.deleted & selected):
        (root / name).unlink(missing_ok=True)
    for name, data in (changes.added | changes.modified).items():
        if name in selected:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_dir():
                path.rmdir()
            path.write_bytes(data)


def _remove_readonly(func, path, exc_info):
    if not isinstance(exc_info[1], PermissionError):
        raise exc_info[1]
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    func(path)


@contextmanager
def temporary_dir(prefix: str = "homobench_"):
    path = Path(tempfile.mkdtemp(prefix=prefix)).resolve()
    try:
        if path.is_relative_to(Path(__file__).resolve().parents[1]):
            raise ValueError("Set TEMP/TMP to a directory outside the benchmark repository")
        yield path
    finally:
        shutil.rmtree(path, onerror=_remove_readonly)
