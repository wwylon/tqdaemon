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


def _run_hooked(code: str) -> str:
    env = inject_python_hide_console(os.environ.copy())
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


_HIDE = str(Path(__file__).resolve().parents[1] / "tqdaemon" / "_win_sitecustomize")


@pytest.mark.skipif(os.name != "nt", reason="Windows-only")
def test_sitecustomize_leaves_os_environ_clean_but_hooks_grandchildren() -> None:
    """os.environ drops the hook (PyInstaller); a nested Python still gets the Popen patch."""
    out = _run_hooked(
        "import os, subprocess, sys\n"
        "print(os.environ.get('PYTHONPATH', ''))\n"
        "child = subprocess.run([sys.executable, '-c', 'import subprocess; print(subprocess.Popen.__name__)'],\n"
        "    capture_output=True, text=True)\n"
        "print(child.stdout.strip())\n"
    ).splitlines()
    assert os.path.normcase(_HIDE) not in [os.path.normcase(p) for p in out[0].split(os.pathsep)]
    assert out[1] == "_PopenNoWindow", out


@pytest.mark.skipif(os.name != "nt", reason="Windows-only")
def test_sitecustomize_keeps_pyinstaller_spawns_unhooked() -> None:
    out = _run_hooked(
        "import sitecustomize as s\n"
        "print(s._child_env([['pyinstaller.exe', 'x.spec']], {}))\n"
        "print(s._child_env([['tool.exe']], {'env': {'TQ_SITE_HOOKS': '0'}}))\n"
        "e = s._child_env([['tool.exe']], {'env': {'PYTHONPATH': 'a'}})\n"
        "print(e['PYTHONPATH'])\n"
    ).splitlines()
    assert out[0] == "None" and out[1] == "None"
    assert out[2].split(os.pathsep)[1:] == ["a"]


@pytest.mark.skipif(os.name != "nt", reason="Windows-only")
def test_sitecustomize_drops_a_second_checkouts_hook_dir(tmp_path) -> None:
    """A task run from another tqdaemon checkout carries both hook dirs; os.environ keeps neither."""
    other = tmp_path / "_win_sitecustomize"
    other.mkdir()
    env = inject_python_hide_console(os.environ.copy())
    env["PYTHONPATH"] = env["PYTHONPATH"] + os.pathsep + str(other)
    proc = subprocess.run(
        [sys.executable, "-c", "import os; print(os.environ.get('PYTHONPATH', ''))"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert proc.returncode == 0, proc.stderr
    kept = [os.path.basename(p.rstrip("\\/")).lower() for p in proc.stdout.strip().split(os.pathsep) if p]
    assert "_win_sitecustomize" not in kept
