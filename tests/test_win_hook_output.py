"""The console-hiding hook must not swallow the output of a task's own subprocesses."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tqdaemon.win_console import apply_hide_console_popen_kwargs, inject_python_hide_console

CHILD = """
import subprocess, sys
subprocess.run([sys.executable, "-c", "print('from-grandchild')"])
subprocess.run([sys.executable, "-c", "import sys; print('grandchild-err', file=sys.stderr)"])
"""


@pytest.mark.skipif(os.name != "nt", reason="Windows console handling")
def test_unredirected_subprocess_output_reaches_the_log(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    with log.open("a") as out:
        kwargs = apply_hide_console_popen_kwargs(
            {"stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
        )
        env = inject_python_hide_console(dict(os.environ))
        subprocess.run([sys.executable, "-c", CHILD], env=env, check=True, timeout=60, **kwargs)
    text = log.read_text()
    assert "from-grandchild" in text and "grandchild-err" in text
