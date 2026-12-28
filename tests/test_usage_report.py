"""Usage per project for a period, and the forecast on the Timeline."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from tests.helpers.rows import add_task
from tqdaemon import cli, usage_forecast, usage_report
from tqdaemon.db import open_db
from tqdaemon.timeline_forecast import cached_forecast, forecast_timeline

H = 3600
T0 = int(datetime(2026, 12, 10, 8, 0).timestamp())


@pytest.fixture
def conn(tmp_path):
    c = open_db(tmp_path / "queue.db")
    yield c
    c.close()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat()


def _run(conn, project, start, end, status="completed", task="t", **cols):
    row = {"project": project, "task_id": task, "started_at": _iso(start), "status": status} | cols
    if end is not None:
        row["finished_at"] = _iso(end)
    conn.execute(f"INSERT INTO runs ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def _snap(conn, ts, project, cpu_h, busy_h=None, operator=None):
    conn.execute(
        "INSERT INTO usage_snapshot (ts, project, operator, cpu_seconds, gpu_seconds, gpu_busy_seconds) "
        "VALUES (?, ?, ?, ?, 0, ?)",
        (ts, project, operator, cpu_h * H, None if busy_h is None else busy_h * H),
    )


def _by(rep):
    return {r["project"]: r for r in rep["summary"]}


def test_only_the_part_inside_the_period_counts(conn):
    _run(conn, "a", T0 - H, T0 + 2 * H, peak_vram_gib=2)
    _run(conn, "a", T0 + H, T0 + 3 * H, status="failed")
    _run(conn, "b", T0 + 3 * H, None, status="running", worker_id="w1")
    _run(conn, "c", T0 - 5 * H, T0)  # ends as the period starts
    rep = usage_report.build_usage_report(conn, T0, T0 + 4 * H, now=T0 + 3.5 * H)
    a, b = _by(rep)["a"], _by(rep)["b"]
    assert (a["run_hours"], a["gpu_run_hours"], a["lost_hours"], a["runs"]) == (4.0, 2.0, 2.0, 2)
    assert (b["run_hours"], b["remote_hours"]) == (0.5, 0.5) and "c" not in _by(rep)
    assert [p["run_hours"] for p in rep["by_project"]["a"]] == [1.0, 2.0, 1.0]
    assert rep["totals"]["run_hours"] == 4.5


def test_cpu_gpu_share_and_operators_are_summed(conn):
    _snap(conn, T0, "a", 4.0, 0.5, "x")
    _snap(conn, T0, "a", 2.0, None, "y")
    _snap(conn, T0 + H, "b", 1.0)
    rep = usage_report.build_usage_report(conn, T0, T0 + 2 * H, now=T0 + 9 * H, threads=10)
    a, b = _by(rep)["a"], _by(rep)["b"]
    assert (a["cpu_hours"], a["cpu_share_pct"], a["gpu_busy_hours"], a["cpu_approx"]) == (6.0, 30.0, 0.5, False)
    assert b["gpu_busy_hours"] is None  # not recorded is not zero
    half = usage_report.build_usage_report(conn, T0 + H / 2, T0 + H, now=T0 + 9 * H, threads=10)
    assert _by(half)["a"]["cpu_hours"] == 3.0


def test_an_impossible_hour_is_cut_and_marked(conn):
    _snap(conn, T0, "a", 90.0)
    conn.execute("UPDATE usage_snapshot SET gpu_seconds = 9.5e6 * 3600")
    _snap(conn, T0, "b", 10.0)
    _snap(conn, T0 + H, "b", 500.0 / 100)
    rep = usage_report.build_usage_report(conn, T0, T0 + 2 * H, now=T0 + 9 * H, threads=10)
    assert _by(rep)["a"]["cpu_hours"] == 9.0 and _by(rep)["a"]["cpu_approx"]
    assert rep["totals"]["cpu_hours"] == 15.0 and rep["totals"]["vram_gib_hours"] == 0.0
    only = usage_report.build_usage_report(conn, T0, T0 + 2 * H, project="a", now=T0 + 9 * H, threads=10)
    assert _by(only)["a"]["cpu_hours"] == 9.0  # the filter must not change the number
    assert any(line.startswith("a") and "~9.0" in line for line in usage_report.format_usage_report(rep))


def test_periods_and_long_periods_in_days(conn):
    now = datetime(2026, 12, 25, 15, 0).timestamp()
    a, b = usage_report.parse_period(first="2026-12-01", last="2026-12-03", now=now)
    assert (a, b) == (datetime(2026, 12, 1).timestamp(), datetime(2026, 12, 4).timestamp())
    assert usage_report.parse_period(first="2026-12-25", now=now) == (datetime(2026, 12, 25).timestamp(), now)
    for bad in ({"first": "2026-12-05", "last": "2026-12-01"}, {"first": "2027-01-01"}, {"first": "x"}):
        with pytest.raises(ValueError):
            usage_report.parse_period(now=now, **bad)
    # 60 days across both kinds of daylight-saving changes: every bucket starts at local midnight
    edges = usage_report._bucket_edges(datetime(2026, 9, 20).timestamp(), datetime(2026, 11, 20).timestamp())
    assert {datetime.fromtimestamp(e).hour for e in edges} == {0} and len(edges) == 61
    assert date.fromtimestamp(edges[1]) == date(2026, 9, 21)


def test_prediction_goes_from_own_runs_to_the_declaration(conn, monkeypatch):
    monkeypatch.setattr("tqdaemon.usage_forecast.os.cpu_count", lambda: 8)
    now = datetime.now().timestamp()
    add_task(conn, "a", "train_1", status="completed", cpu=4)
    for i in range(3):
        _run(
            conn,
            "a",
            now - 900 - i,
            now - 800 - i,
            task="train_1",
            cpu_seconds=200,
            gpu_busy_seconds=50,
            peak_vram_gib=1,
        )
    index = usage_forecast.build_usage_index(conn)

    def predict(project, task, cpu, vram=0.0):
        (cores, gpu), source = usage_forecast.predict_usage(index, project, task, cpu, vram)
        return round(cores, 1), round(gpu, 1), source

    assert predict("a", "train_1", 4) == (2.0, 0.5, "history")
    assert predict("a", "train_77", 4) == (2.0, 0.5, "similar")
    assert predict("a", "other", 6) == (3.0, 0.0, "project")
    assert predict("a", "other", 6, vram=2.0) == (3.0, 0.5, "project")
    assert predict("z", "new", 99, vram=2.0) == (8.0, 1.0, "declared")


def test_forecast_counts_every_task_beyond_the_shown_bars(conn, monkeypatch):
    monkeypatch.setattr("tqdaemon.usage_forecast.os.cpu_count", lambda: 8)  # the load is capped at the machine's cores
    now = datetime.now().timestamp()
    for i in range(30):
        add_task(conn, "a", f"job_{i}", cpu=1, enqueued_at=_iso(now))
    conn.execute("UPDATE config SET value = '4' WHERE key = 'max_running_tasks'")  # 8 cores at most
    _run(conn, "a", now - 7200, now - 7200 + 600, task="job_0", cpu_seconds=1200, wall_sec=600)
    conn.commit()
    data = cached_forecast(conn, hours=24, limit=5)
    assert len(data["bars"]) == 5 and data["total_bars"] == 30
    row = data["usage"]["projects"][0]
    assert (row["tasks"], row["run_hours"], row["cpu_hours"]) == (30, 5.0, 10.0) and not row["uncertain"]
    load = data["load"]
    assert sum(load["cores"]) * load["step_sec"] / H == pytest.approx(10.0, rel=0.02)
    assert data["bars"][0]["cpu_hours"] == pytest.approx(1 / 3, abs=0.001)


def test_unknown_tasks_are_marked_as_guesses(conn):
    add_task(conn, "new", "x", cpu=2)
    conn.commit()
    data = forecast_timeline(conn, hours=24)
    assert data["usage"]["projects"][0]["uncertain"]
    assert any(line.startswith("~new") for line in usage_forecast.format_usage_forecast(data))


def test_daily_forecast_is_kept_and_compared(conn):
    now = datetime.now().timestamp()
    add_task(conn, "a", "x", cpu=2)
    conn.commit()
    assert usage_forecast.record_if_due(conn, now - 90000) and not usage_forecast.record_if_due(conn, now - 80000)
    _run(conn, "a", now - 80000, now - 76400)
    rows = usage_forecast.build_accuracy(conn, now=now)
    assert rows[0]["project"] == "a" and rows[0]["actual_run_hours"] == 1.0 and rows[0]["predicted_cpu_hours"] > 0
    assert usage_forecast.build_accuracy(conn, now=now - 80000) == []


def test_command(tmp_path, capsys, conn):
    add_task(conn, "a", "x", cpu=2)
    conn.commit()
    assert cli._cmd_report(tmp_path, ["usage", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["totals"]["runs"] == 0
    for args, text in ((["--next", "24h"], "expected in the next 24 h"), (["--accuracy"], "No forecast to compare")):
        assert cli._cmd_report(tmp_path, ["usage", *args]) == 0
        assert text in capsys.readouterr().out
    assert cli._cmd_report(tmp_path, ["usage", "--from", "yesterday"]) == 1


def test_running_time_survives_the_removal_of_a_task(conn):
    _snap(conn, T0, "gone", 1.0)  # before schema 50: only CPU was kept
    _snap(conn, T0, "a", 1.0)
    _snap(conn, T0 + H, "a", 1.0)
    conn.execute("UPDATE usage_snapshot SET run_seconds = 3000, gpu_run_seconds = 1200 WHERE project = 'a'")
    _run(conn, "a", T0, T0 + H)
    rep = usage_report.build_usage_report(conn, T0, T0 + 2 * H, now=T0 + 9 * H)
    a, gone = _by(rep)["a"], _by(rep)["gone"]
    assert a["runs"] == 1 and a["run_hours"] == pytest.approx(1 + 3000 / H, abs=0.01)  # first hour is not added twice
    assert a["gpu_run_hours"] == pytest.approx(2400 / H, abs=0.01)
    assert (gone["runs"], gone["run_hours"], gone["lost_hours"]) == (None, None, None)
    assert rep["totals"]["runs"] == 1 and any(
        " -" in line for line in usage_report.format_usage_report(rep) if "gone" in line
    )


def test_vram_of_a_broken_sample_is_dropped_and_a_real_one_kept(conn):
    _snap(conn, T0, "a", 1.0)
    conn.execute("UPDATE usage_snapshot SET gpu_seconds = 2000 * 3600")
    assert usage_report.build_usage_report(conn, T0, T0 + H, now=T0 + H)["totals"]["vram_gib_hours"] == 0.0
    conn.execute("UPDATE usage_snapshot SET gpu_seconds = 48 * 3600")
    assert usage_report.build_usage_report(conn, T0, T0 + H, now=T0 + H)["totals"]["vram_gib_hours"] == 48.0


def test_every_day_of_a_year_starts_at_local_midnight():
    """Also the 23 and 25 hour days, where the computer's time zone has them."""
    start, end = usage_report.parse_period(first="2026-01-01", last="2026-12-31", now=datetime(2027, 2, 1).timestamp())
    edges = usage_report._bucket_edges(start, end)
    assert len(edges) == 365 and edges[0] == start
    assert all(datetime.fromtimestamp(e).time().isoformat() == "00:00:00" for e in [*edges, end])


def test_dates_far_away_are_cut_to_what_exists(conn):
    now = T0 + H
    start, end = usage_report.parse_period(first="0001-01-01", last="9999-12-31", now=now)
    assert end == now and datetime.fromtimestamp(start).year == 2000
    _snap(conn, T0, "a", 1.0)
    assert usage_report.build_usage_report(conn, 0, end, now=now)["totals"]["cpu_hours"] == 1.0
    with pytest.raises(ValueError, match="after the last"):
        usage_report.parse_period(first="2026-02-02", last="2026-02-01", now=now)
    with pytest.raises(ValueError, match="future"):
        usage_report.parse_period(first="9999-12-30", last="9999-12-31", now=now)


def test_graphs_before_week_ahead_and_forecast_days(conn):
    from tqdaemon import usage_graphs

    now = T0 + 30 * 86400
    for d in range(0, 30):
        _snap(conn, T0 + d * 86400, "a", 1.0, 0.5)
        _snap(conn, T0 + d * 86400, "b", 3.0, 0.25)
    start = now - 7 * 86400
    assert usage_graphs.period_before(conn, int(start - 0.6), now, None, now)["to"] == start  # cut to whole seconds
    before = usage_graphs.period_before(conn, start, now, None, now)
    assert before["totals"]["cpu_hours"] == 28.0 and before["projects"]["a"]["cpu_hours"] == 7.0
    assert before["to"] == start
    assert usage_graphs.period_before(conn, now - 20 * 86400, now, None, now) is None  # records start later
    part = usage_graphs.period_before(conn, now - 5 * H, now, None, now)  # today so far: the same hours yesterday
    assert part["to"] == now - 86400

    week = usage_graphs.busy_week(conn, start, now, None, threads=8)
    at = datetime.fromtimestamp(T0)
    assert week["cpu"][at.weekday()][at.hour] == 50.0 and week["gpu"][at.weekday()][at.hour] == 75.0
    assert week["cpu"][at.weekday()][at.hour + 1] == 0.0
    assert usage_graphs.busy_week(conn, start, now, "a", threads=8)["cpu"][at.weekday()][at.hour] == 12.5

    bar = {"start_sec": 0, "end_sec": 1.5 * H, "cores": 2.0, "vram_gib": 1.0, "project": "a"}
    forecast = {"window_start": _iso(T0 + H / 2), "span_sec": 24 * H, "bars": [bar, bar | {"project": "b"}]}
    ahead = usage_graphs.hours_ahead(forecast, "a")
    assert [(p["ts"], p["cpu_hours"], p["gpu_run_hours"]) for p in ahead["a"]] == [(T0, 1.0, 0.5), (T0 + H, 2.0, 1.0)]
    assert list(ahead) == ["a"]

    conn.execute("INSERT INTO usage_forecast VALUES (?, 'a', 24, 0, 7200, 0)", (T0 + 25 * 86400,))
    days = usage_graphs.forecast_days(conn, None, now)
    assert [(d["predicted"]["cpu_hours"], d["actual"]["cpu_hours"]) for d in days] == [(2.0, 4.0)]
    assert usage_graphs.forecast_days(conn, "a", now)[0]["actual"]["cpu_hours"] == 1.0
    assert usage_graphs.build_usage_graphs(conn, now - 9 * 86400, now - 8 * 86400, now=now)["ahead"] is None
