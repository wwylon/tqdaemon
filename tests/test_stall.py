"""progress_timeout_sec stops a silent run, but not on silence the daemon did not watch or asked for."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tqdaemon import config as tqconfig
from tqdaemon import errors as tqerr
from tqdaemon._db_tasks import write_control_action
from tqdaemon.config import Project
from tqdaemon.daemon import decide_terminal_status
from tqdaemon.db import parse_task_yaml
from tqdaemon.stall import stalled


def _run(idle: float):
    return SimpleNamespace(project="p", task_id="t", idle_sec=lambda: idle)


def test_clock_starts_at_the_first_check(tmp_path: Path) -> None:
    run = _run(idle=5000)  # e.g. just adopted: long silent before this daemon looked
    assert not stalled(run, 600, tmp_path, now=1000.0)
    assert not stalled(run, 600, tmp_path, now=1599.0)
    assert stalled(run, 600, tmp_path, now=1600.0)
    assert not stalled(_run(idle=5000), 0, tmp_path, now=9999.0)


def test_recent_output_or_a_hold_restarts_it(tmp_path: Path) -> None:
    talking = _run(idle=1)
    stalled(talking, 600, tmp_path, now=0.0)
    assert not stalled(talking, 600, tmp_path, now=5000.0)
    held = _run(idle=5000)
    stalled(held, 600, tmp_path, now=0.0)
    tqconfig.controls_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    write_control_action(tmp_path, "p", "t", "hold", duration_sec=60)
    assert not stalled(held, 600, tmp_path, now=5000.0)


@pytest.mark.parametrize("code", [0, 1])
def test_a_stalled_run_ends_interrupted(code: int) -> None:
    status, err, by = decide_terminal_status(
        code, "stalled", reader_crashed=False, stop_requested=False, negative_exit=False
    )
    assert (status, by) == ("interrupted", "tq")
    assert err == (tqerr.RUN_STALLED if code else err)


@pytest.mark.parametrize(("value", "ok"), [("600", True), ("0", True), ("30", False), ("-1", False), ("soon", False)])
def test_yaml_value(tmp_path: Path, value: str, ok: bool) -> None:
    path = tmp_path / "t.yaml"
    path.write_text(f"task_id: t\ncommand: python\nprogress_timeout_sec: {value}\n", encoding="utf-8")
    if ok:
        assert parse_task_yaml(path, Project(name="p", root=tmp_path, queue_dir=tmp_path)).progress_timeout_sec == int(
            value
        )
    else:
        with pytest.raises(ValueError, match="progress_timeout_sec"):
            parse_task_yaml(path, Project(name="p", root=tmp_path, queue_dir=tmp_path))
