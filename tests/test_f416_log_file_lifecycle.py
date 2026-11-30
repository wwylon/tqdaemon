"""F-416: finalize must not assume an open _log_file after close."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from tqdaemon.runner import ActiveRun


def _run(tmp_path: Path, task_row: dict | None = None) -> ActiveRun:
    row = {"project": "p", "task_id": "t", **(task_row or {})}
    return ActiveRun(
        conn=MagicMock(),
        task_row=row,
        log_dir=tmp_path,
        cwd=tmp_path,
        graceful_stop_sec=1,
    )


def test_write_after_close_is_noop(tmp_path: Path) -> None:
    run = _run(tmp_path)
    log_path = tmp_path / "t.log"
    run._log_file = open(log_path, "w", encoding="utf-8")
    run._close_log_file()
    assert run._log_file is None
    run._write_log_line("[tq] WARNING: artifact(s) missing: missing.bin\n")
    assert log_path.read_text(encoding="utf-8") == ""


def test_write_before_close_persists(tmp_path: Path) -> None:
    run = _run(tmp_path)
    log_path = tmp_path / "t2.log"
    run._log_file = open(log_path, "w", encoding="utf-8")
    run._write_log_line("[tq] WARNING: artifact(s) missing: x\n")
    run._close_log_file()
    assert "[tq] WARNING: artifact(s) missing: x" in log_path.read_text(encoding="utf-8")


def test_double_close_safe(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run._log_file = open(tmp_path / "t3.log", "w", encoding="utf-8")
    run._close_log_file()
    run._close_log_file()
