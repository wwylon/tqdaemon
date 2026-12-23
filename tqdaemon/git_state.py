"""Which code a run started from: commit, branch and a digest of uncommitted changes (best effort)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

_TIMEOUT_SEC = 30.0  # callers run it off the scheduler tick


def _git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(  # noqa: S603 - fixed command, no shell
            ["git", "--no-optional-locks", *args],  # noqa: S607 - git from PATH
            cwd=root,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT_SEC,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def capture_git_state(root: Path) -> str | None:
    """JSON ``{"commit", "branch", "dirty"}`` for the repository holding *root*, or None outside one.

    One ``git status`` call. ``dirty`` is a digest of its file lines (which files differ, not their content), null when clean.
    """
    if not any((d / ".git").exists() for d in (root, *root.parents)):
        return None  # no process spawned for a project that is not a repository
    out = _git(root, "status", "--porcelain=v2", "--branch")
    if out is None:
        return None
    head: dict[str, str] = {}
    changed: list[str] = []
    for line in out.splitlines():
        if line.startswith("# branch."):
            key, _, value = line[len("# branch.") :].partition(" ")
            head[key] = value
        elif not line.startswith("#"):
            changed.append(line)
    commit = head.get("oid", "")
    if not commit or commit == "(initial)":
        return None
    branch = head.get("head", "")
    dirty = hashlib.sha256("\n".join(changed).encode()).hexdigest()[:12] if changed else None
    return json.dumps({"commit": commit, "branch": "HEAD" if branch == "(detached)" else branch, "dirty": dirty})
