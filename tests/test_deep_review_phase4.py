"""Limit notes, RAM-stop advice, reboot detection, lost time, dead dependencies and small defects (2026-12-22 review)."""

from __future__ import annotations

import io
import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from tests.helpers.rows import add_run, add_task
from tqdaemon import lifecycle, message_signals, messages, runner, tick_profile
from tqdaemon.config import limit_notes
from tqdaemon.db import get_task, open_db
from tqdaemon.queries import dead_dependencies
from tqdaemon.reports import build_report
from tqdaemon.yaml_patch import patch_task_yaml

KEY = ("p", "t")


def _iso(hours_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()


# --- limits ----------------------------------------------------------------------------------------


def test_limit_notes() -> None:
    assert [(n["key"], n["level"]) for n in limit_notes({})] == [("vram_hard_limit_pct", "info")]
    both = limit_notes({"ram_limit_pct": 97, "ram_hard_limit_pct": 95, "gpu_limit_pct": 90})
    assert [(n["key"], n["level"]) for n in both] == [("ram_limit_pct", "warn")]
    assert limit_notes({"vram_hard_limit_pct": 0}) == []


def test_config_set_warns_only_about_the_changed_pair(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from tqdaemon._cli_admin import cmd_config_set

    open_db(tmp_path / "queue.db").close()
    assert cmd_config_set(tmp_path, ["ram_limit_pct=97"]) == 0
    out = capsys.readouterr().out
    assert "warn: ram_limit_pct 97" in out and "VRAM" not in out
    cmd_config_set(tmp_path, ["heartbeat_sec=30"])
    assert "warn" not in capsys.readouterr().out


# --- RAM stops -------------------------------------------------------------------------------------


@pytest.mark.parametrize("peak,declared,expect", [(17.0, 10.0, "ram_gib: 19"), (0.05, 2.0, "something else")])
def test_ram_stop_advice_after_three_stops(tmp_path: Path, peak: float, declared: float, expect: str) -> None:
    db = open_db(tmp_path / "queue.db")
    add_task(db, *KEY, status="stopped", ram=declared, block_reason="top holders: other.exe 30 GiB")
    for i in range(3):
        rid = add_run(db, *KEY, status="stopped")
        db.execute("UPDATE runs SET last_error_code='tq.stop.ram', peak_ram_gib=? WHERE run_id=?", (peak, rid))
        db.commit()
        messages.emit_ram_stop_advice(tmp_path, *KEY)
        n = db.execute("SELECT COUNT(*) FROM messages WHERE kind='hint.ram_stops'").fetchone()[0]
        assert n == (1 if i == 2 else 0)
    body = db.execute("SELECT body FROM messages WHERE kind='hint.ram_stops'").fetchone()[0]
    assert expect in body and "other.exe" in body


# --- reboot ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("boot_age,restarted", [(60, True), (86400, False)])
def test_unclean_boot_names_a_computer_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boot_age: int, restarted: bool
) -> None:
    import psutil

    from tqdaemon.config import pid_path

    db = open_db(tmp_path / "queue.db")
    pid_path(tmp_path).write_text("999999999:1.0", encoding="utf-8")
    os.utime(pid_path(tmp_path), (time.time() - 3600,) * 2)  # the previous daemon started an hour ago
    monkeypatch.setattr(psutil, "boot_time", lambda: time.time() - boot_age)
    boot = lifecycle.classify_daemon_boot(tmp_path, db)
    assert boot.dirty and bool(boot.host_restarted_at) is restarted


# --- lost time -------------------------------------------------------------------------------------


def test_lost_time_counts_from_the_last_checkpoint(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    add_task(db, *KEY)
    end = datetime.now(UTC)

    def run(status: str, code: str | None, metrics: dict | None = None) -> None:
        rid = add_run(db, *KEY, status=status)
        db.execute(
            "UPDATE runs SET last_error_code=?, wall_sec=7200, finished_at=?, metrics_json=? WHERE run_id=?",
            (code, end.isoformat(), json.dumps(metrics) if metrics else None, rid),
        )

    run("stopped", "tq.stop.ram", {"_checkpoint_at": end.timestamp() - 1800})
    run("failed", "tq.run.nonzero")
    run("interrupted", None)  # stopped by a person: not lost
    run("completed", None)
    db.commit()
    (row,) = build_report(db)["lost_time"]
    assert row == {
        "project": "p", "runs": 2, "hours": 4.0, "lost_hours": 2.5, "by_cause": {"failed": 2.0, "ram_stop": 0.5},
    }  # fmt: skip


# --- dead dependencies -----------------------------------------------------------------------------


def test_dead_dependencies(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    add_task(db, "p", "off", status="queued", enabled=0)
    add_task(db, "p", "bad", status="failed")
    add_task(db, "p", "ok", status="completed", enabled=0)
    add_task(db, "p", "live", status="queued")
    add_task(db, "p", "t", depends_on='["off", "bad", "ok", "live", "gone", "q/x"]')
    found = [(d["dependency"], d["state"]) for d in dead_dependencies(db)]
    assert found == [("off", "disabled"), ("bad", "failed"), ("gone", "removed"), ("q/x", "removed")]
    assert dead_dependencies(db, "other") == []


@pytest.mark.parametrize(
    "deps,kept",
    [
        ("depends_on: [a, b, q/c]\n", ["b", "q/c"]),
        ("depends_on:\n  - a  # old\n  - b\n  # why c\n  - q/c\n", ["b", "q/c"]),
        ("depends_on:\n- a\n- b\n", ["b"]),
        ('depends_on:\n  - "a"\n', []),
        ("depends_on: [a,\n  b]\n", ["b"]),
        ("depends_on: a\n", []),
    ],
)
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_drop_dependency_edits_only_that_entry(tmp_path: Path, deps: str, kept: list, eol: str) -> None:
    head, tail = "task_id: t\ncommand: python\n", "# note on args\nargs: [x.py]\n"
    path = tmp_path / "t.yaml"
    path.write_bytes((head + deps + tail).replace("\n", eol).encode())
    assert patch_task_yaml(path, {"drop_dependencies": "a"}, task_id="t") == ["drop_dependencies"]
    text = path.read_bytes().decode()
    assert yaml.safe_load(text)["depends_on"] == kept
    assert text.startswith(head.replace("\n", eol)) and text.endswith(tail.replace("\n", eol))
    if "why c" in deps:
        assert "# why c" in text


def test_drop_dependency_rejects_an_unknown_entry(tmp_path: Path) -> None:
    path = tmp_path / "t.yaml"
    path.write_text("task_id: t\ndepends_on: [a]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not in depends_on: b"):
        patch_task_yaml(path, {"drop_dependencies": ["b"]})
    assert "depends_on: [a]" in path.read_text(encoding="utf-8")


# --- repeated messages -----------------------------------------------------------------------------


def test_blocked_long_speaks_once_per_reason(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    add_task(db, "p", "off", enabled=0)
    add_task(db, *KEY, depends_on='["off"]', enqueued_at=_iso(20), block_reason="RAM: 41.2 of 40 GiB")
    now = time.time()

    def total() -> int:
        message_signals._blocked_long(db, tmp_path, now)
        return db.execute("SELECT COALESCE(SUM(count), 0) FROM messages WHERE kind='task.blocked_long'").fetchone()[0]

    assert total() == 1
    db.execute("UPDATE tasks SET block_reason='RAM: 44.9 of 40 GiB' WHERE task_id='t'")
    db.commit()
    assert total() == 1  # only the amount changed
    db.execute("UPDATE tasks SET block_reason='waiting for off [queued]' WHERE task_id='t'")
    db.commit()
    assert total() == 2 and total() == 2
    body = db.execute("SELECT body FROM messages ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "is disabled" in body and "tq deps p --dead" in body


# --- environment and output ------------------------------------------------------------------------


def _active(tmp_path: Path, **task) -> runner.ActiveRun:
    db = open_db(tmp_path / "queue.db")
    add_task(db, *KEY, status="running", **task)
    return runner.ActiveRun(
        conn=db, task_row=get_task(db, *KEY), log_dir=tmp_path, cwd=tmp_path, graceful_stop_sec=1,
        db_path=tmp_path / "queue.db",
    )  # fmt: skip


def test_task_env_cannot_replace_the_metrics_path(tmp_path: Path) -> None:
    env = _active(tmp_path, env='{"TQ_METRICS_PATH": "x", "MINE": "1"}')._child_env()
    assert env["TQ_METRICS_PATH"] != "x" and env["MINE"] == "1"


@pytest.mark.parametrize("owner", [None, "ada"])
def test_daemon_operator_is_not_the_task_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner: str | None
) -> None:
    monkeypatch.setenv("TQ_OPERATOR", "daemon-shell")
    run = _active(tmp_path, started_by=owner)
    assert run._child_env().get("TQ_OPERATOR") == owner
    assert get_task(run.conn, *KEY)["started_by"] == owner


@pytest.mark.parametrize("path", ["tail", "pipe"])
def test_output_without_line_ends_is_handed_over_in_pieces(tmp_path: Path, path: str) -> None:
    run = _active(tmp_path)
    text = "x" * (runner._LINE_MAX * 3 + 10)
    got: list[int] = []
    run._handle_output_line = lambda line, stamped: got.append(len(line.rstrip("\n")))
    run._finish_stream = lambda crashed: got.append(-1 if crashed else 0)
    run._tail_from_end = False
    run._log_path = tmp_path / "t.log"
    run._log_path.write_text(text, encoding="utf-8")

    class Proc:
        stdout = io.StringIO(text)

        @staticmethod
        def poll() -> int:
            return 0

    run.proc = Proc()
    getattr(run, f"_stream_output_{path}")()
    assert got[-1] == 0 and sum(got) == len(text) and max(got) <= runner._LINE_MAX


# --- numbers ---------------------------------------------------------------------------------------


def test_usage_of_the_last_hour_survives_a_shutdown(tmp_path: Path) -> None:
    from tqdaemon.daemon import _UsageAccumulator

    db = open_db(tmp_path / "queue.db")
    acc = _UsageAccumulator()
    now = time.monotonic()
    acc.flush_if_due(db, {}, now)
    acc.last_flush = now
    acc.proj_gpu["p"], acc.proj_cpu["p"] = 10.0, 5.0
    acc.op_usage[("p", "ada")] = {"gpu_seconds": 10.0, "cpu_seconds": 5.0, "gpu_busy_seconds": 0.0}
    acc.op_since = time.time()
    acc.flush_if_due(db, {}, now + 1)
    assert db.execute("SELECT COUNT(*) FROM project_usage").fetchone()[0] == 0
    acc.flush_if_due(db, {}, now + 2, force=True)
    assert db.execute("SELECT cpu_seconds FROM project_usage").fetchone()[0] == 5.0
    assert db.execute("SELECT cpu_seconds FROM usage_snapshot").fetchone()[0] == 5.0


def test_api_latency_percentiles() -> None:
    tick_profile.reset()
    for ms in range(1, 101):
        tick_profile.record_api("GET /a", ms)
    tick_profile.record_api("GET /slow", 900)
    rows = tick_profile.api_latency()
    assert rows[0]["op"] == "GET /slow"
    assert rows[1]["n"] == 100 and 50 <= rows[1]["p50_ms"] <= 51 and 95 <= rows[1]["p95_ms"] <= 96
    tick_profile.reset()
