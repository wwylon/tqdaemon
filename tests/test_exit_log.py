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
