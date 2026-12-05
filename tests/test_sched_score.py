"""Automatic queue ordering: tunable bonuses/penalties on top of each project's priority."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.rows import add_run, add_task
from tqdaemon.db import get_queued_tasks, open_db
from tqdaemon.sched_score import WEIGHTS, format_breakdown, order_queued, score_queued

OFF = dict.fromkeys(WEIGHTS, 0)
IDLE = {"n_running_by_proj": {}, "gpu_running_by_proj": {}}


def _db(tmp_path: Path):
    return open_db(tmp_path / "queue.db")


def _order(db, cfg, occ=IDLE):
    rows, _usage, scores = order_queued(db, get_queued_tasks(db), occ, {"gpu_first": 0, **cfg})
    return [r["task_id"] for r in rows], scores


def test_all_weights_zero_keeps_priority_order(tmp_path: Path) -> None:
    db = _db(tmp_path)
    add_task(db, task_id="hi", priority=60, predicted_duration_sec=36000)
    add_task(db, task_id="lo", priority=50, predicted_duration_sec=60)
    assert _order(db, OFF) == (["hi", "lo"], {})


def test_short_task_overtakes_a_close_priority_not_a_far_one(tmp_path: Path) -> None:
    db = _db(tmp_path)
    add_task(db, task_id="long", priority=55, predicted_duration_sec=36000)
    add_task(db, task_id="short", priority=50, predicted_duration_sec=60)
    add_task(db, task_id="top", priority=90, predicted_duration_sec=36000)
    order, scores = _order(db, {**OFF, "sched_w_short": 10})
    assert order == ["top", "short", "long"]
    assert scores[("p", "short")]["short"] > 9 and scores[("p", "long")]["short"] < 1
    add_task(db, task_id="new", priority=1)  # no history: neutral half bonus
    assert score_queued(db, get_queued_tasks(db), IDLE, {**OFF, "sched_w_short": 10})[("p", "new")]["short"] == 5.0


def test_resumed_task_near_the_end_goes_first(tmp_path: Path) -> None:
    db = _db(tmp_path)
    add_task(db, task_id="fresh", priority=52)
    add_task(db, task_id="resumed", priority=50, status="stopped")
    run_id = add_run(db, task_id="resumed", status="stopped")
    db.execute("UPDATE runs SET progress_pct = 90, wall_sec = 900 WHERE run_id = ?", (run_id,))
    db.commit()
    order, scores = _order(db, {**OFF, "sched_w_nearly_done": 10})
    assert order[0] == "resumed" and scores[("p", "resumed")] == {"nearly_done": 9.0}
    assert score_queued(db, get_queued_tasks(db), IDLE, {**OFF, "sched_w_short": 10})[("p", "resumed")]["short"] > 9


def test_spread_and_cpu_share_penalise_busy_projects(tmp_path: Path) -> None:
    db = _db(tmp_path)
    add_task(db, project="busy", task_id="a", priority=50)
    add_task(db, project="calm", task_id="b", priority=48)
    occ = {"n_running_by_proj": {"busy": 3}, "gpu_running_by_proj": {}}
    order, scores = _order(db, {**OFF, "sched_w_spread": 5}, occ)
    assert order == ["b", "a"] and scores[("busy", "a")] == {"spread": -10.0}
    db.execute(
        "INSERT INTO project_usage (project, gpu_seconds, cpu_seconds) VALUES ('busy', 0, 900), ('calm', 0, 100)"
    )
    db.commit()
    order, scores = _order(db, {**OFF, "sched_w_cpu_share": 5})
    assert order == ["b", "a"] and scores[("busy", "a")] == {"cpu_share": -4.5}


def test_format_breakdown() -> None:
    assert format_breakdown(50, {"short": 6.0, "spread": -5.0}) == "priority 50 +short 6 -spread 5"


def test_overrun_resumed_run_counts_as_unknown(tmp_path: Path) -> None:
    db = _db(tmp_path)
    add_task(db, task_id="over", status="stopped", predicted_duration_sec=600)
    run_id = add_run(db, task_id="over", status="stopped")
    db.execute("UPDATE runs SET wall_sec = 5000 WHERE run_id = ?", (run_id,))
    db.commit()
    scores = score_queued(db, get_queued_tasks(db, statuses=("stopped",)), IDLE, {**OFF, "sched_w_short": 10})
    assert scores[("p", "over")] == {"short": 5.0}
