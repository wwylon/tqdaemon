"""Task YAML ``run_window``: a task starts only inside its local-time windows."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from tqdaemon import errors as tqerr
from tqdaemon.config import Project
from tqdaemon.cron import parse_window, parse_windows, window_wait_min
from tqdaemon.filters import filter_run_window
from tqdaemon.taskspec import parse_task_yaml


def _at(h: int, m: int = 0) -> datetime:
    return datetime(2026, 1, 1, h, m)


def test_parse_and_wrap() -> None:
    assert parse_window("22:00-07:00") == (1320, 420)
    w = parse_windows(["09:00-12:00", "22:00-07:00"])
    assert window_wait_min(w, _at(23)) == 0
    assert window_wait_min(w, _at(6, 59)) == 0
    assert window_wait_min(w, _at(7)) == 120  # next opening 09:00
    assert window_wait_min(w, _at(12)) == 600  # next opening 22:00


@pytest.mark.parametrize("bad", ["", "8-9", "08:00-08:00", "24:00-01:00", "08:00", ["x"], [], 5])
def test_bad_windows_rejected(bad) -> None:
    with pytest.raises(ValueError):
        parse_windows(bad)


def test_filter_blocks_outside_and_admits_inside() -> None:
    row = {"run_window": json.dumps(["22:00-07:00"])}
    out = filter_run_window(row, _at(12))
    assert not out.ok and out.code == tqerr.BLOCK_WINDOW and "opens in 10h00m" in out.reason
    assert filter_run_window(row, _at(23)).ok
    assert filter_run_window({"run_window": ""}, _at(12)).ok


def test_yaml_field_parsed_and_validated(tmp_path: Path) -> None:
    proj = Project(name="p", root=tmp_path, queue_dir=tmp_path)
    good = tmp_path / "a.yaml"
    good.write_text("task_id: a\ncommand: echo\nrun_window: '22:00-07:00'\n", encoding="utf-8")
    assert json.loads(parse_task_yaml(good, proj).run_window) == ["22:00-07:00"]
    bad = tmp_path / "b.yaml"
    bad.write_text("task_id: b\ncommand: echo\nrun_window: 'nightly'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="run_window"):
        parse_task_yaml(bad, proj)
