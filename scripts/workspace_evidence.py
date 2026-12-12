"""Read-only snapshot helper copied into the testbed. Standard library only."""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


MAX_BYTES = 16 * 1024 * 1024
MAX_PATHS = 2048


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _git(root, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", *args], cwd=str(root), stderr=subprocess.DEVNULL, timeout=10,
    )


def _file_versions(root, paths):
    """Hash file names, modes, deletions and content. Don't follow untracked symlinks."""
    if len(paths) > MAX_PATHS:
        raise ValueError("Too many files")
    remaining = MAX_BYTES
    result = []
    for name in sorted(paths):
        path = root / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            result.append((name, "deleted"))
            continue
        if stat.S_ISLNK(info.st_mode):
            result.append((name, "link", os.readlink(str(path))))
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_size > remaining:
            raise ValueError("Unsupported or oversized file")
        with path.open("rb") as stream:
            content = stream.read(remaining + 1)
        if len(content) != info.st_size or path.stat().st_mtime_ns != info.st_mtime_ns:
            raise ValueError("File changed during capture")
        remaining -= len(content)
        result.append((name, info.st_mode, hashlib.sha256(content).hexdigest()))
    return result


def snapshot(root):
    """Include staged, unstaged and new files. Ignore only generated untracked artifacts."""
    root = Path(root)
    try:
        head = _git(root, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
        diff = _git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", "HEAD")
        new = _git(root, "ls-files", "--others", "--exclude-standard", "--exclude=__pycache__/",
                   "--exclude=*.pyc", "--exclude=.pytest_cache/", "-z")
        names = {os.fsdecode(p) for p in diff.split(b"\0") if p}
        names.update(os.fsdecode(p) for p in new.split(b"\0") if p and p != b"patch.txt")
        version = fingerprint([head, _file_versions(root, names)])
        return {"version": version, "head": head, "paths": sorted(names)}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"version": None, "head": None, "paths": None}


def test_selection(session):
    """Test identity includes selected node IDs, test sources and pytest options."""
    try:
        root = Path(str(session.config.rootpath))
        nodes = sorted(item.nodeid for item in session.items)
        files = {str(Path(str(item.fspath)).relative_to(root)) for item in session.items}
        for path in list(files):
            for directory in Path(path).parents:
                conftest = directory / "conftest.py"
                if (root / conftest).is_file():
                    files.add(str(conftest))
        ini = session.config.inipath
        if ini is not None:
            files.add(str(Path(str(ini)).relative_to(root)))
        return fingerprint([nodes, session.config.invocation_params.args, _file_versions(root, files)])
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def read_delta(log, offset):
    """Read only complete, newly appended pytest records. Never guess across a lost boundary."""
    with Path(log).open("rb") as stream:
        size = stream.seek(0, 2)
        if not 0 <= offset <= size or size - offset > MAX_BYTES:
            return size, None
        stream.seek(offset)
        data = stream.read(size - offset)
    if data and not data.endswith(b"\n"):
        return size, None
    try:
        rows = [json.loads(line) for line in data.splitlines()]
        return size, rows if all(isinstance(row, dict) for row in rows) else None
    except (ValueError, RecursionError):
        return size, None


if __name__ == "__main__":
    root, events, offset = sys.argv[1:]
    cursor, records = read_delta(events, int(offset))
    print(json.dumps({"workspace": snapshot(root), "cursor": cursor, "sessions": records}))
