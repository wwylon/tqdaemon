"""Runs record which code they started from."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import tqdaemon.git_state
from tqdaemon.git_state import capture_git_state


def _run(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root, check=True, capture_output=True
    )


def test_capture_git_state(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(tqdaemon.git_state, "_TIMEOUT_SEC", 60.0)  # git is slow on a loaded machine
    assert capture_git_state(tmp_path) is None  # not a repository
    _run(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("1")
    _run(tmp_path, "add", "a.txt")
    _run(tmp_path, "commit", "-qm", "one")
    clean = json.loads(capture_git_state(tmp_path))
    assert (clean["branch"], clean["dirty"], len(clean["commit"])) == ("main", None, 40)
    (tmp_path / "a.txt").write_text("2")
    (tmp_path / "sub").mkdir()
    assert json.loads(capture_git_state(tmp_path / "sub"))["dirty"]
