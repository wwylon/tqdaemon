"""Windows shutdown and wake from sleep: nothing starts while the session closes, and unsafe tasks are never repeated."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.helpers.rows import add_run, add_task
from tqdaemon import daemon, power
from tqdaemon import errors as tqerr
from tqdaemon.db import get_task, open_db
from tqdaemon.runner import ActiveRun
from tqdaemon.spec_blocks import STALE_SPEC_SEC, check_new_task
from tqdaemon.taskspec import _parse_semantics

DLL, CTRL_C, KILLED = 0xC0000142, 0xC000013A, 0x40010004


def _ending(closing: bool = False):
    now = [100.0]
    return power.HostEnding(closing=lambda: closing, clock=lambda: now[0]), now


@pytest.mark.parametrize(
    "raw,expected",
    [
        ({"idempotent": False}, "at_most_once"),
        ({}, "non_idempotent"),
        ({"idempotent": True}, "idempotent"),
        ({"idempotent": False, "execution_semantics": "non_idempotent"}, "non_idempotent"),
        ({"idempotent": False, "resume_args": ["--resume"]}, "non_idempotent"),
        ({"idempotent": False, "preemptible": True}, "non_idempotent"),
        ({"idempotent": False, "class": "scavenger"}, "non_idempotent"),
    ],
)
def test_written_idempotent_false_is_never_restarted(raw: dict, expected: str) -> None:
    assert _parse_semantics(raw, Path("t.yaml"))[0] == expected


def test_old_file_of_an_unsafe_task_is_still_not_queued(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    spec = tmp_path / "release.yaml"
    spec.write_text("task_id: release\n")
    later = time.time() + STALE_SPEC_SEC + 60
    found = check_new_task(db, "p", "release", spec, enabled=True, semantics="at_most_once", now=later)
    assert found == ("stale", True)
    db.close()


def test_an_instant_dll_failure_holds_the_queue_for_a_minute() -> None:
    ending, now = _ending()
    assert ending.saw_exit(CTRL_C, 500) is False and ending.active() is False  # an ordinary Ctrl+C
    assert ending.saw_exit(DLL, 3600) is False and ending.active() is False  # ran for an hour first
    assert ending.saw_exit(DLL, 0.4) is True and ending.active() is True
    assert ending.saw_exit(CTRL_C, 500) is True and ending.saw_exit(1, 0.4) is False
    now[0] += ending.HOLD_SEC + 1
    assert ending.active() is False


def test_announced_shutdown_can_be_cancelled_and_expires() -> None:
    ending, now = _ending()
    ending.announced(True)
    assert ending.active()
    ending.announced(False)
    assert not ending.active()
    ending.announced(True)
    now[0] += ending.ANNOUNCED_SEC + 1
    assert not ending.active()
    assert _ending(closing=True)[0].active()


def _finish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, closing: bool):
    monkeypatch.setattr("tqdaemon.notify.emit_task_notify", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "host_ending", _ending(closing)[0])
    db = open_db(tmp_path / "queue.db")
    add_task(db, "p", "t", status="running", execution_semantics="idempotent")
    run = ActiveRun(
        conn=db, task_row=get_task(db, "p", "t"), log_dir=tmp_path, cwd=tmp_path, graceful_stop_sec=1,
        db_path=tmp_path / "queue.db",
    )  # fmt: skip
    run.run_id, run.started_at = add_run(db, "p", "t", status="running"), time.monotonic()
    run._exit_code = code
    run._done.set()
    daemon._collect_finished_runs(db, {("p", "t"): run}, tmp_path)
    return get_task(db, "p", "t")


@pytest.mark.parametrize(
    "code,closing,status",
    [
        (DLL, False, "interrupted"),
        (CTRL_C, True, "interrupted"),
        (KILLED, True, "interrupted"),
        (1, True, "failed"),
        (CTRL_C, False, "failed"),
        (0, True, "completed"),
    ],
)
def test_task_ended_by_the_shutdown_is_interrupted(tmp_path, monkeypatch, code, closing, status) -> None:
    task = _finish(tmp_path, monkeypatch, code, closing)
    assert task["status"] == status
    if status == "interrupted":
        assert task["last_error_code"] == tqerr.RUN_KILLED_OUTSIDE


@pytest.mark.parametrize("closing", [True, False])
def test_nothing_is_admitted_while_windows_closes(monkeypatch: pytest.MonkeyPatch, closing: bool) -> None:
    started = []
    monkeypatch.setattr(daemon, "host_ending", _ending(closing)[0])
    monkeypatch.setattr("tqdaemon.leases.process_leases", lambda *a, **k: None)
    monkeypatch.setattr("tqdaemon.scheduler._local_admit_queued", lambda *a, **k: started.append(1))
    daemon._run_local_admission(
        None, Path("."), {}, {}, {}, {}, 1.0, False, now=1.0, admit_frozen_until=0.0, cooldown_logged=False,
        reservation_state={}, cpu_ema=0.0,
    )  # fmt: skip
    assert started == ([] if closing else [1])


def test_wake_keeps_an_unsafe_task_running(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    stopped, runs = [], {}
    for task, semantics in (("release", "at_most_once"), ("train", "idempotent")):
        add_task(db, "p", task, status="running", execution_semantics=semantics)
        run_id = add_run(db, "p", task, status="running")
        stop = lambda task=task, **k: stopped.append(task)  # noqa: E731
        runs["p", task] = type("Run", (), {"run_id": run_id, "stop": staticmethod(stop)})()
    daemon._handle_clock_jump(db, runs, gap=1900.0, jump_thr=300.0)
    assert stopped == ["train"] and list(runs) == [("p", "release")]
    assert get_task(db, "p", "release")["status"] == "running"
    assert get_task(db, "p", "train")["status"] == "queued"
    db.close()


_LISTENER = """
import sys, threading
from pathlib import Path
from tqdaemon import power
threading.Thread(target=power.power_listener_main, args=(Path("."), {}, power.HostSleepState(), threading.Event()),
                 daemon=True).start()
print("up", flush=True)
for _ in sys.stdin:
    print("active" if power.host_ending.active() else "idle", flush=True)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows messages")
def test_listener_window_hears_the_end_session_message() -> None:
    """The real window in a real process: Windows sends exactly these messages at shutdown."""
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowExW.restype = ctypes.c_void_p
    user32.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    proc = subprocess.Popen(
        [sys.executable, "-c", _LISTENER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
    )
    try:
        assert proc.stdin and proc.stdout and proc.stdout.readline().strip() == "up"

        def window():  # only this child's window: the live daemon has one with the same name
            hwnd = None
            while hwnd := user32.FindWindowExW(None, hwnd, "TQPowerListener", None):
                pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in family():
                    return hwnd
            return None

        def family() -> set[int]:  # a venv python.exe starts the real interpreter as its child
            import psutil

            return {proc.pid, *(c.pid for c in psutil.Process(proc.pid).children(recursive=True))}

        deadline = time.monotonic() + 30
        while not (hwnd := window()) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert hwnd, "no listener window"

        def state() -> str:
            proc.stdin.write("?\n")
            line = proc.stdout.readline().strip()
            while line not in ("active", "idle"):
                line = proc.stdout.readline().strip()
            return line

        assert state() == "idle"
        assert user32.SendMessageW(hwnd, 0x0011, None, None) == 1  # WM_QUERYENDSESSION: we do not object
        assert state() == "active"
        user32.SendMessageW(hwnd, 0x0016, None, None)  # WM_ENDSESSION, wParam 0: cancelled
        assert state() == "idle"
    finally:
        proc.kill()
        proc.wait(10)


def test_task_already_in_the_queue_picks_up_the_rule_after_a_restart(tmp_path: Path) -> None:
    from tqdaemon.config import load_projects
    from tqdaemon.yaml_sync import _sync_project, clear_yaml_mtime_cache

    root = tmp_path / "p"
    queue = root / "experiments" / "operator_queue"
    queue.mkdir(parents=True)
    (queue / "release.yaml").write_text("task_id: release\ncommand: python\nargs: ['-V']\nidempotent: false\n")
    home = tmp_path / "home"
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n")
    db = open_db(home / "queue.db")
    project = load_projects(home)["p"]
    _sync_project(db, project, home=home)
    db.execute("UPDATE tasks SET execution_semantics = 'non_idempotent'")  # as an older daemon stored it
    db.commit()
    clear_yaml_mtime_cache()  # a new daemon starts with an empty cache
    _sync_project(db, project, home=home)
    assert get_task(db, "p", "release")["execution_semantics"] == "at_most_once"
    db.close()
