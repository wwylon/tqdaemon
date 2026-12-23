"""Speed items of the deep review 2026-12-22: git off the tick, thinner old curves, watchdog, validate, baseline."""

from __future__ import annotations

import io
import json
import time
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers.rows import add_run, add_task
from tqdaemon import health_baseline, runner, tick_profile, tick_watchdog
from tqdaemon._cli_prune import OLD_CURVE_POINTS, thin_old_metric_curves
from tqdaemon.db import open_db
from tqdaemon.validate import _read_all


def test_a_slow_git_does_not_hold_the_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "t")
    run_id = add_run(conn, "p", "t", status="running")
    release = []

    def slow(_cwd):
        while not release:
            time.sleep(0.01)
        return '{"commit": "abc"}'

    monkeypatch.setattr(runner, "capture_git_state", slow)
    fake = SimpleNamespace(db_path=tmp_path / "q.db", run_id=run_id, cwd=tmp_path)
    runner.ActiveRun._record_git_state(fake)  # returns while git is still busy
    assert conn.execute("SELECT git_state FROM runs").fetchone()[0] is None
    release.append(1)
    deadline = time.monotonic() + 30
    while conn.execute("SELECT git_state FROM runs").fetchone()[0] is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert conn.execute("SELECT git_state FROM runs").fetchone()[0] == '{"commit": "abc"}'


def _curve_run(conn, days_ago: int) -> int:
    at = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()
    rid = add_run(conn, "p", "t", status="completed", link=False)
    payload = {"loss": 0.5, "_series": {"loss": [[1797000000 + i, i] for i in range(60)], "few": [[1, 2]]}}
    conn.execute("UPDATE runs SET finished_at = ?, metrics_json = ? WHERE run_id = ?", (at, json.dumps(payload), rid))
    conn.commit()
    return rid


def test_old_curves_keep_their_ends_and_final_values(tmp_path: Path) -> None:
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "t")
    old, new = _curve_run(conn, 40), _curve_run(conn, 2)
    assert thin_old_metric_curves(conn) == 1
    assert thin_old_metric_curves(conn) == 0
    get = lambda rid: json.loads(conn.execute("SELECT metrics_json FROM runs WHERE run_id=?", (rid,)).fetchone()[0])  # noqa: E731
    thin = get(old)
    points = [v for _, v in thin["_series"]["loss"]]
    assert len(points) == OLD_CURVE_POINTS and (points[0], points[-1]) == (0, 59) and points == sorted(points)
    assert thin["loss"] == 0.5 and thin["_series"]["few"] == [[1, 2]]
    assert len(get(new)["_series"]["loss"]) == 60


@pytest.mark.parametrize(("code", "stuck"), [(401, False), (421, False), (404, True), (503, True)])
def test_an_answer_that_refuses_the_probe_is_still_an_answer(
    monkeypatch: pytest.MonkeyPatch, code: int, stuck: bool
) -> None:
    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, "x", None, io.BytesIO(b"{}"))

    monkeypatch.setattr(tick_watchdog.urllib.request, "urlopen", refuse)
    if stuck:
        with pytest.raises(urllib.error.HTTPError):
            tick_watchdog._probe_status("http://127.0.0.1:1/api/status", 1.0)
    else:
        tick_watchdog._probe_status("http://127.0.0.1:1/api/status", 1.0)


def test_validate_reads_in_order_and_leaves_bad_files_to_the_parser(tmp_path: Path) -> None:
    paths = []
    for i in range(30):
        paths.append(tmp_path / f"{i}.yaml")
        paths[-1].write_text(f"n: {i}", encoding="utf-8")
    paths.insert(3, tmp_path / "gone.yaml")
    got = list(_read_all(paths))
    assert [p for p, _ in got] == paths
    assert got[3][1] is None and got[4][1] == "n: 3"


def test_the_weekly_baseline_is_written_once_a_week(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = open_db(tmp_path / "q.db")
    snap = {
        "uptime_sec": 10,
        "cpu_pct_avg_one_core": 4.0,
        "tick_phases": {"tick_total": {"p50_ms": 100.0, "p95_ms": 400.0}},
        "api_latency": [{"op": "GET /a", "p95_ms": 9.0}],
    }
    monkeypatch.setattr(tick_profile, "snapshot", lambda: snap)
    now = datetime(2026, 12, 22, tzinfo=UTC)
    assert not health_baseline.record_if_due(tmp_path, conn, now=now)  # just started
    snap["uptime_sec"] = 7200
    assert health_baseline.record_if_due(tmp_path, conn, now=now)
    assert not health_baseline.record_if_due(tmp_path, conn, now=now + timedelta(days=6))
    assert health_baseline.record_if_due(tmp_path, conn, now=now + timedelta(days=7, minutes=1))
    with (tmp_path / health_baseline.FILE).open("a", encoding="utf-8") as fh:
        fh.write('{"at": "20')  # cut by a crash
    last = health_baseline.last_baseline(tmp_path)
    assert last and last["tick_p95_ms"] == 400.0 and last["api_p95_ms"] == {"GET /a": 9.0}
