"""Which code a run started from: commit, branch and a digest of uncommitted changes (best effort)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

_TIMEOUT_SEC = 2.0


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

    ``dirty`` is a digest of ``git status --porcelain`` (which files differ, not their content), null when clean.
    """
    if not any((d / ".git").exists() for d in (root, *root.parents)):
        return None  # no process spawned for a project that is not a repository
    commit = _git(root, "rev-parse", "HEAD")
    if not commit:
        return None
    branch = (_git(root, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    status = _git(root, "status", "--porcelain")
    dirty = hashlib.sha256(status.encode()).hexdigest()[:12] if status else None
    return json.dumps({"commit": commit.strip(), "branch": branch, "dirty": dirty})
