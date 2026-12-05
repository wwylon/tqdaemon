"""Stop must kill the whole Job Object / process tree (boss 2026-12-01 orphan-tree-kill)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import psutil
import pytest

from tqdaemon import platform_proc
from tqdaemon.adopt import AdoptedProc, exit_file_for
from tqdaemon.reap import kill_process_tree


@pytest.mark.skipif(sys.platform != "win32", reason="Job Object containment is Windows-only")
def test_terminate_guarded_kills_grandchild_via_job(tmp_path: Path) -> None:
    child_marker = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time\n"
        f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open(r'{child_marker}', 'w').write(str(c.pid))\n"
        "time.sleep(120)\n"
    ).replace("{child_marker}", str(child_marker).replace("\\", "\\\\"))
    proc, guard = platform_proc.spawn_with_guard(
        [sys.executable, "-c", script],
        kill_on_close=False,
        run_id=91001,
    )
    try:
        deadline = time.time() + 10
        child_pid = None
        while time.time() < deadline:
            if child_marker.is_file():
                raw = child_marker.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    child_pid = int(raw)
                    break
            time.sleep(0.05)
        assert child_pid is not None and psutil.pid_exists(child_pid)

        # Simulate wrapper already gone from a naive PID-only kill, then job terminate.
        platform_proc.terminate_guarded(proc, guard, graceful_sec=0.5)
        deadline = time.time() + 5
        while time.time() < deadline and (proc.poll() is None or psutil.pid_exists(child_pid)):
            time.sleep(0.05)
        assert proc.poll() is not None
        assert not psutil.pid_exists(child_pid)
    finally:
        try:
            platform_proc.terminate_job(guard)
        except Exception:
            pass
        try:
            kill_process_tree(proc.pid, graceful_sec=0.5)
        except Exception:
            pass


@pytest.mark.skipif(sys.platform != "win32", reason="named Job Object reopen is Windows-only")
def test_named_job_reopen_while_handle_held() -> None:
    """OpenJobObject succeeds while the creating handle is still open."""
    run_id = 91002 + int(time.time()) % 100000
    proc, guard = platform_proc.spawn_with_guard(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        kill_on_close=False,
        run_id=run_id,
    )
    try:
        reopened = platform_proc.open_run_job(run_id)
        assert reopened is not None
        platform_proc.close_guard(guard)
        # Reopened handle still owns the job; terminate via it.
        platform_proc.terminate_job(reopened)
        deadline = time.time() + 5
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert proc.poll() is not None
    finally:
        try:
            kill_process_tree(proc.pid, graceful_sec=0.5)
        except Exception:
            pass


@pytest.mark.skipif(sys.platform != "win32", reason="Job Object containment is Windows-only")
def test_adopted_proc_terminates_via_job_handle(tmp_path: Path) -> None:
    child_marker = tmp_path / "g.pid"
    script = (
        "import subprocess, sys, time\n"
        f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open(r'{child_marker}', 'w').write(str(c.pid))\n"
        "time.sleep(120)\n"
    ).replace("{child_marker}", str(child_marker).replace("\\", "\\\\"))
    proc, guard = platform_proc.spawn_with_guard(
        [sys.executable, "-c", script],
        kill_on_close=False,
        run_id=91003 + int(time.time()) % 100000,
    )
    try:
        deadline = time.time() + 15
        child_pid = None
        while time.time() < deadline:
            if child_marker.is_file():
                raw = child_marker.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    child_pid = int(raw)
                    break
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        assert child_pid is not None, f"child never started; poll={proc.poll()}"
        log = tmp_path / "t.log"
        log.write_text("", encoding="utf-8")
        adopted = AdoptedProc(proc.pid, None, exit_file_for(log), guard=guard)
        adopted.kill()
        deadline = time.time() + 5
        while time.time() < deadline and (psutil.pid_exists(proc.pid) or psutil.pid_exists(child_pid)):
            time.sleep(0.05)
        assert not psutil.pid_exists(child_pid)
    finally:
        try:
            kill_process_tree(proc.pid, graceful_sec=0.5)
        except Exception:
            pass


def test_adopted_proc_falls_back_to_tree_kill(tmp_path: Path) -> None:
    """Without a Job Object, AdoptedProc must still reap descendants (not PID-only)."""
    child_marker = tmp_path / "c.pid"
    script = (
        "import subprocess, sys, time\n"
        f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open(r'{child_marker}', 'w').write(str(c.pid))\n"
        "time.sleep(120)\n"
    ).replace("{child_marker}", str(child_marker).replace("\\", "\\\\"))
    parent = psutil.Popen([sys.executable, "-c", script], cwd=str(tmp_path))
    try:
        deadline = time.time() + 10
        child_pid = None
        while time.time() < deadline:
            if child_marker.is_file():
                raw = child_marker.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    child_pid = int(raw)
                    break
            time.sleep(0.05)
        assert child_pid is not None
        log = tmp_path / "a.log"
        log.write_text("", encoding="utf-8")
        adopted = AdoptedProc(parent.pid, parent.create_time(), exit_file_for(log), run_id=None, guard=None)
        adopted._guard = None
        adopted.kill()
        deadline = time.time() + 5
        while time.time() < deadline and (parent.is_running() or psutil.pid_exists(child_pid)):
            time.sleep(0.05)
        assert not parent.is_running()
        assert not psutil.pid_exists(child_pid)
    finally:
        try:
            kill_process_tree(parent.pid, graceful_sec=0.5)
        except Exception:
            pass
