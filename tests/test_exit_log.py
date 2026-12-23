"""daemon.log says how the daemon process ended."""

import subprocess
import sys

import pytest


def _run(body: str) -> subprocess.CompletedProcess:
    code = f"import ctypes, sys\nfrom tqdaemon.exit_log import run_logged\ndef body():\n    {body}\nrun_logged(body)\n"
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize(
    ("body", "reason"),
    [("pass", "(returned)"), ("sys.exit(3)", "(exit code 3)"), ("raise ValueError('boom')", "ValueError: boom")],
)
def test_ending_line(body, reason):
    out = _run(body).stdout
    assert "daemon process ending pid=" in out and reason in out


def test_native_crash_dumps_the_stack():
    res = _run("ctypes.string_at(0)")
    assert res.returncode != 0
    assert "Fatal Python error" in res.stderr or "access violation" in res.stderr


@pytest.mark.parametrize(("main", "code"), [("lambda: 0", 0), ("lambda: sys.exit(3)", 3), ("lambda: 1 / 0", 1)])
def test_exit_does_not_wait_for_a_busy_pool_thread(main, code):
    src = (
        "import sys, time\nfrom concurrent.futures import ThreadPoolExecutor\n"
        "from tqdaemon.exit_log import run_and_exit\n"
        "ThreadPoolExecutor(1).submit(time.sleep, 600)\nprint('last line')\n"
        f"run_and_exit({main})\n"
    )
    res = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, timeout=60)
    assert res.returncode == code and "last line" in res.stdout
    assert ("ZeroDivisionError" in res.stderr) == (code == 1)


def test_restart_ends_a_leftover_process(capsys):
    from tqdaemon import _cli_admin

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        _cli_admin._end_leftover(_cli_admin._process(proc.pid), wait_sec=0.2)
        assert proc.wait(10) is not None and "did not end" in capsys.readouterr().out
        _cli_admin._end_leftover(None)
    finally:
        proc.kill()


def test_cap_ignores_an_adopted_run_that_already_ended(tmp_path):
    from tqdaemon.adopt import AdoptedProc
    from tqdaemon.daemon import _adopted_and_ended

    ended, alive = (object.__new__(AdoptedProc) for _ in range(2))
    ended.returncode = 0
    alive.poll = lambda: None
    run = lambda p: type("R", (), {"proc": p})()  # noqa: E731
    assert _adopted_and_ended(run(ended)) and not _adopted_and_ended(run(alive)) and not _adopted_and_ended(run(None))
