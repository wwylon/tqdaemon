"""``tq report host``: shares, presence, slowdown and where more tasks stop helping."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from tests.helpers.rows import add_task
from tqdaemon import cli, host_report
from tqdaemon.db import open_db
from tqdaemon.host_signals import Topology

TOPO = Topology(performance=6, smt=6, efficient=8, low_power=2)
NOW = datetime(2026, 12, 20, 12, 0).timestamp()


def _sample(conn, ts, **kw):
    row = {"ts": int(ts), "running_tasks": 0, "declared_cores": 0} | kw
    conn.execute(
        f"INSERT INTO host_samples ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())
    )


def _iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat()


def _run(conn, task, start, end):
    conn.execute(
        "INSERT INTO runs (project, task_id, started_at, finished_at, status) VALUES ('p', ?, ?, ?, 'completed')",
        (task, _iso(start), _iso(end)),
    )


@pytest.fixture
def conn(tmp_path):
    c = open_db(tmp_path / "queue.db")
    yield c
    c.close()


def test_empty_table_says_so(conn):
    rep = host_report.build_host_report(conn, TOPO, now=NOW)
    assert rep["minutes"] == 0 and rep["throughput"]["stops_growing_at"] is None
    assert "No samples yet" in host_report.format_host_report(rep)[-1]


def test_shares_and_presence(conn):
    nine = datetime(2026, 12, 19, 9, 0).timestamp()
    for i in range(60):
        _sample(conn, nine + 60 * i, cpu_pct=95, cpu_perf_pct=300 if i < 40 else 200, cpu_power_w=50, commit_pct=80,
                user_idle_sec=5, locked=0, running_tasks=1, declared_cores=16)  # fmt: skip
        _sample(conn, nine + 7200 + 60 * i, cpu_pct=5, commit_pct=92, user_idle_sec=4000, locked=1)
    rep = host_report.build_host_report(conn, TOPO, now=NOW)
    assert (rep["cpu_full_pct"], rep["cpu_slow_pct_of_full"], rep["cpu_power_w_when_full"]) == (50.0, 33.3, 50.0)
    assert (rep["commit_max_pct"], rep["commit_high_minutes"], rep["over_capacity_pct"]) == (92, 60, 50.0)
    assert rep["presence"]["present_pct_by_hour"] == {9: 100.0, 11: 0.0}
    text = "\n".join(host_report.format_host_report(rep))
    assert "in hours 09" in text and "in hours 11" in text


def test_work_stops_growing(conn):
    """1 task: full speed; 2 at once: full speed; 4 at once: each half as fast, so no more work than 2."""
    add_task(conn, "p", "t1", status="completed", cpu=4)
    t = NOW - 5 * 86400
    for width, length, rounds in ((1, 600, 12), (2, 600, 12), (4, 1200, 6)):
        for _ in range(rounds):
            for _k in range(width):
                _run(conn, "t1", t, t + length)
            for m in range(length // 60):
                _sample(conn, t + 60 * m, declared_cores=4 * width, running_tasks=width)
            t += length
    rep = host_report.build_host_report(conn, TOPO, now=NOW)
    work = {b["declared_cores"]: b["work"] for b in rep["throughput"]["by_declared_cores"]}
    assert work["8-12"] == pytest.approx(2 * work["4-8"]) and work["16-20"] == pytest.approx(work["8-12"])
    assert rep["throughput"]["stops_growing_at"] == "8-12"
    assert [b["relative_duration"] for b in rep["slowdown"]][-1] > [b["relative_duration"] for b in rep["slowdown"]][0]


def test_cli(tmp_path, capsys, conn):
    assert cli._cmd_report(tmp_path, ["host", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["days"] == 14
    assert cli._cmd_report(tmp_path, ["nonsense"]) == 1
