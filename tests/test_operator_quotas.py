"""C-036: per-operator concurrent / GPU-day / failed-day quotas."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from tqdaemon import errors as tqerr
from tqdaemon import filters
from tqdaemon.db import open_db
from tqdaemon.operator_quotas import (
    operator_failed_runs_today,
    operator_gpu_hours_today,
    operator_wall_hours_today,
    running_by_operator,
)
from tqdaemon.scheduler import occupancy_from_running_rows


def _occ(**extra: object) -> dict:
    base = occupancy_from_running_rows([])
    base.update(extra)
    return base


def test_running_by_operator_counts_nonempty() -> None:
    rows = [
        {"started_by": "alice"},
        {"started_by": "alice"},
        {"started_by": ""},
        {"started_by": None},
        {"started_by": "bob"},
    ]
    assert running_by_operator(rows) == {"alice": 2, "bob": 1}


def test_filter_operator_max_running() -> None:
    occ = _occ(n_running_by_operator={"alice": 1})
    ctx = filters.build_filter_context(occ, {"operator_max_running": 1})
    fr = filters.filter_operator_quota({"started_by": "alice"}, ctx, gpu=0.0)
    assert not fr.ok
    assert fr.code == tqerr.BLOCK_OPERATOR_QUOTA
    assert filters.filter_operator_quota({"started_by": "bob"}, ctx, gpu=0.0).ok
    assert filters.filter_operator_quota({"started_by": ""}, ctx, gpu=0.0).ok
    assert filters.filter_operator_quota({"started_by": "alice"}, filters.build_filter_context(occ, {}), gpu=0.0).ok


def test_filter_operator_gpu_hours_day() -> None:
    ctx = filters.build_filter_context(
        _occ(),
        {"operator_max_gpu_hours_day": 2.0},
        operator_gpu_hours_today={"alice": 2.0},
    )
    assert not filters.filter_operator_quota({"started_by": "alice"}, ctx, gpu=1.0).ok
    assert filters.filter_operator_quota({"started_by": "alice"}, ctx, gpu=0.0).ok  # CPU-only ok


def test_filter_operator_failed_day() -> None:
    ctx = filters.build_filter_context(
        _occ(),
        {"operator_max_failed_day": 3},
        operator_failed_today={"alice": 3},
    )
    fr = filters.filter_operator_quota({"started_by": "alice"}, ctx, gpu=0.0)
    assert not fr.ok
    assert fr.code == tqerr.BLOCK_OPERATOR_QUOTA


def test_filter_operator_wall_hours_day() -> None:
    ctx = filters.build_filter_context(
        _occ(),
        {"operator_max_wall_hours_day": 1.0},
        operator_wall_hours_today={"alice": 1.5},
    )
    fr = filters.filter_operator_quota({"started_by": "alice"}, ctx, gpu=0.0)
    assert not fr.ok and "wall_hours" in (fr.reason or "")
    assert filters.filter_operator_quota({"started_by": "bob"}, ctx, gpu=0.0).ok


def test_filter_task_includes_operator_quota() -> None:
    from tqdaemon.filters import Node

    node = Node(node_id="local", is_local=True, os="windows", arch="x86_64", ram_gib=64.0, cpu_cores=8.0)
    row = {
        "project": "p",
        "task_id": "t",
        "started_by": "alice",
        "resources": '{"cpu_cores": 1, "ram_gib": 1}',
        "enabled": 1,
        "status": "queued",
        "dispatch": "any",
        "force_run": 0,
        "requires_services": "[]",
        "depends_on": "[]",
        "requires": "{}",
    }
    ctx = filters.build_filter_context(_occ(n_running_by_operator={"alice": 2}), {"operator_max_running": 2})
    fr = filters.filter_task(row, node, ctx, cpu=1.0, ram=1.0, gpu=0.0)
    assert not fr.ok
    assert fr.code == tqerr.BLOCK_OPERATOR_QUOTA


def test_operator_usage_queries(tmp_path: Path) -> None:
    from tqdaemon.operator_quotas import _today_utc_day_start_unix

    db = open_db(tmp_path / "q.db")
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    day_start = _today_utc_day_start_unix()
    db.execute(
        "INSERT INTO tasks (project, task_id, command, status, enqueued_at, updated_at, started_by) "
        "VALUES ('p', 't', 'x', 'failed', ?, ?, 'alice')",
        (today, today),
    )
    db.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at, wall_sec) "
        "VALUES ('p', 't', 'failed', ?, ?, 3600)",
        (f"{today}T00:00:00", f"{today}T01:00:00"),
    )
    db.execute(
        "INSERT INTO usage_snapshot (ts, project, operator, cpu_seconds, gpu_seconds) "
        "VALUES (?, 'p', 'alice', 0, 7200)",
        (day_start + 3600,),
    )
    db.commit()
    assert operator_failed_runs_today(db)["alice"] == 1
    assert abs(operator_gpu_hours_today(db)["alice"] - 2.0) < 1e-6
    assert abs(operator_wall_hours_today(db)["alice"] - 1.0) < 1e-6
    db.close()
