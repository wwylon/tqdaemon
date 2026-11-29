"""Windows console-hiding helpers for nested task spawns."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tqdaemon.config import Project
from tqdaemon.taskspec import parse_task_yaml
from tqdaemon.win_console import (
    apply_hide_console_popen_kwargs,
    inject_python_hide_console,
    maybe_inject_python_hide_console,
    site_hooks_enabled,
)


@pytest.mark.skipif(os.name != "nt", reason="Windows-only")
def test_inject_pythonpath_sitecustomize() -> None:
    env = inject_python_hide_console({})
    assert "PYTHONPATH" in env
    assert (Path(env["PYTHONPATH"].split(os.pathsep)[0]) / "sitecustomize.py").is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows-only")
def test_apply_hide_console_sets_flags() -> None:
    kw = apply_hide_console_popen_kwargs({"args": [sys.executable, "-c", "pass"]})
    assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert kw["startupinfo"].wShowWindow == subprocess.SW_HIDE


@pytest.mark.skipif(os.name != "nt", reason="Windows-only")
def test_sitecustomize_patches_subprocess() -> None:
    """Fresh interpreter with injected PYTHONPATH should wrap subprocess.Popen."""
    env = inject_python_hide_console(os.environ.copy())
    code = "import subprocess\nprint(getattr(subprocess.Popen, '__name__', type(subprocess.Popen).__name__))\n"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert proc.returncode == 0, proc.stderr
    # Accept either the old function name or the new class name — both indicate patching worked.
    assert proc.stdout.strip() in ("_popen_no_window", "_PopenNoWindow"), proc.stdout


def test_site_hooks_enabled_respects_env() -> None:
    assert site_hooks_enabled({}) is True
    assert site_hooks_enabled({"TQ_SITE_HOOKS": "1"}) is True
    assert site_hooks_enabled({"TQ_SITE_HOOKS": "0"}) is False
    assert site_hooks_enabled({"TQ_SITE_HOOKS": "false"}) is False
    assert site_hooks_enabled({"TQ_SITE_HOOKS": "off"}) is False


def test_parse_site_hooks_false_sets_env(tmp_path: Path) -> None:
    q = tmp_path / "experiments" / "operator_queue"
    q.mkdir(parents=True)
    yml = q / "t.yaml"
    yml.write_text(
        "task_id: t\ncommand: python\nargs: [-c, pass]\nsite_hooks: false\n",
        encoding="utf-8",
    )
    task = parse_task_yaml(yml, Project(name="p", root=tmp_path, queue_dir=q))
    assert task.env.get("TQ_SITE_HOOKS") == "0"


def test_parse_site_hooks_default_omits_env(tmp_path: Path) -> None:
    q = tmp_path / "experiments" / "operator_queue"
    q.mkdir(parents=True)
    yml = q / "t.yaml"
    yml.write_text("task_id: t\ncommand: python\nargs: [-c, pass]\n", encoding="utf-8")
    task = parse_task_yaml(yml, Project(name="p", root=tmp_path, queue_dir=q))
    assert "TQ_SITE_HOOKS" not in task.env


@pytest.mark.skipif(os.name != "nt", reason="Windows-only")
def test_maybe_inject_skips_when_site_hooks_off() -> None:
    env = {"TQ_SITE_HOOKS": "0", "PYTHONPATH": "keep-me"}
    out = maybe_inject_python_hide_console(dict(env))
    assert out["PYTHONPATH"] == "keep-me"
    assert "_win_sitecustomize" not in out["PYTHONPATH"]


@pytest.mark.skipif(os.name != "nt", reason="Windows-only")
def test_sitecustomize_strips_itself_from_pythonpath_for_children() -> None:
    """After import, grandchild PYTHONPATH must not still list _win_sitecustomize."""
    env = inject_python_hide_console(os.environ.copy())
    hide = env["PYTHONPATH"].split(os.pathsep)[0]
    code = (
        "import os, subprocess, sys\n"
        "child = subprocess.run(\n"
        "    [sys.executable, '-c', 'import os; print(os.environ.get(\"PYTHONPATH\", \"\"))'],\n"
        "    capture_output=True, text=True,\n"
        ")\n"
        "sys.stdout.write(child.stdout)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert proc.returncode == 0, proc.stderr
    child_pp = proc.stdout.strip()
    assert hide not in child_pp.split(os.pathsep), (child_pp, proc.stderr)
