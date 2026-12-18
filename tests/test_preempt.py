"""Priority preemption, phase 1: YAML knobs, and the dry run that names who would pause whom."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.helpers.rows import add_running_task, add_task
from tqdaemon import errors as tqerr
from tqdaemon.config import Project
from tqdaemon.db import open_db
from tqdaemon.preempt import candidates, log_dry_run
from tqdaemon.taskspec import parse_task_yaml
from tqdaemon.why import explain_task

RESUME = "args: [train.py]\nresume_args: [train.py, --resume]\n"


def _parse(tmp_path: Path, extra: str):
    proj = Project(name="p", root=tmp_path, queue_dir=tmp_path)
    p = tmp_path / "t.yaml"
    p.write_text(f"task_id: t\ncommand: python\n{extra}", encoding="utf-8")
    return parse_task_yaml(p, proj)


def test_preemptible_gets_the_defaults_and_its_own_knobs(tmp_path: Path) -> None:
    assert _parse(tmp_path, RESUME).preempt == {}
    assert _parse(tmp_path, RESUME + "preemptible: true\n").preempt == {
        "mode": "suspend",
        "min_priority_gap": 10,
        "max_per_day": 3,
        "min_runtime_sec": 600,
    }
    knobs = _parse(tmp_path, RESUME + "preemptible: true\npreempt_mode: at_checkpoint\npreempt_max_per_day: 1\n")
    assert knobs.preempt["mode"] == "at_checkpoint" and knobs.preempt["max_per_day"] == 1


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ("args: [train.py]\npreemptible: true\n", "needs resume_args"),
        (RESUME + "preemptible: true\nexecution_semantics: at_most_once\n", "at_most_once"),
        (RESUME + "preempt_max_per_day: 2\n", "need preemptible: true"),
        (RESUME + "preemptible: true\npreempt_mode: pause\n", "preempt_mode"),
        (RESUME + "preemptible: true\npreempt_min_priority_gap: 0\n", "preempt_min_priority_gap"),
    ],
)
def test_bad_preempt_settings_are_rejected(tmp_path: Path, extra: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _parse(tmp_path, extra)


def test_an_idempotent_task_may_be_preemptible_without_resume_args(tmp_path: Path) -> None:
    assert _parse(tmp_path, "args: [x]\nidempotent: true\npreemptible: true\n").preempt["min_priority_gap"] == 10


KNOBS = json.dumps({"mode": "suspend", "min_priority_gap": 10, "max_per_day": 3, "min_runtime_sec": 600})


def _victim(db, task_id: str, *, priority: int, minutes: float, ckpt_min_ago: float | None = None, **kw) -> int:
    run = add_running_task(db, task_id=task_id, priority=priority, preempt=KNOBS, **kw)
    started = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
    metrics = json.dumps({"_checkpoint_at": time.time() - ckpt_min_ago * 60}) if ckpt_min_ago is not None else None
    db.execute("UPDATE runs SET started_at = ?, metrics_json = ? WHERE run_id = ?", (started, metrics, run))
    db.commit()
    return run


def _waiting(db, task_id: str, *, priority: int, block: str = "host RAM", **kw) -> None:
    add_task(db, task_id=task_id, priority=priority, last_error_code=tqerr.BLOCK_RESOURCES, block_reason=block, **kw)


def test_a_task_ten_points_higher_would_pause_the_cheapest_victim(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    _victim(db, "old_ckpt", priority=50, minutes=120, ckpt_min_ago=40)
    _victim(db, "fresh_ckpt", priority=50, minutes=120, ckpt_min_ago=2)
    _victim(db, "important", priority=58, minutes=120, ckpt_min_ago=1)
    _waiting(db, "urgent", priority=60)
    (pair,) = candidates(db)
    assert (pair.contender, pair.victim) == ("p/urgent", "p/fresh_ckpt")
    db.close()


def test_no_pair_without_the_gap_runtime_or_a_capacity_block(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    _victim(db, "young", priority=50, minutes=5)  # under min_runtime_sec
    _victim(db, "long", priority=50, minutes=120)
    _waiting(db, "close", priority=59)  # gap 9 < 10
    add_task(db, task_id="dep_wait", priority=90, last_error_code="tq.block.deps", block_reason="waiting on x")
    assert candidates(db) == []
    db.close()


def test_a_project_cap_only_pauses_a_run_of_the_same_project(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    _victim(db, "other_proj", priority=10, minutes=120, project="q")
    _waiting(db, "capped", priority=90, block="project max_tasks=1 reached")
    assert candidates(db) == []
    _victim(db, "same_proj", priority=10, minutes=120)
    assert [p.victim for p in candidates(db)] == ["p/same_proj"]
    db.close()


def test_each_victim_is_offered_once_and_the_dry_run_logs_each_pair_once(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    _victim(db, "long", priority=10, minutes=120)
    _waiting(db, "a", priority=90)
    _waiting(db, "b", priority=80)
    assert [(p.contender, p.victim) for p in candidates(db)] == [("p/a", "p/long")]
    seen: set = set()
    (line,) = log_dry_run(db, seen)
    assert line.startswith("would preempt (dry run): p/a (priority 90) could pause p/long")
    assert log_dry_run(db, seen) == []
    db.close()


def test_tq_why_names_the_run_it_could_pause(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    _victim(db, "long", priority=10, minutes=120)
    _waiting(db, "urgent", priority=90)
    info = explain_task(db, "p", "urgent")
    assert info["would_preempt"] == "p/long"
    assert any("could pause preemptible p/long" in r for r in info["reasons"])
    db.close()


# ------------------------------------------------------------------------------------------- phase 2: real pause


class _FakeRun:
    def __init__(self) -> None:
        self.stop_reason = None
        self.suspended = 0

    def request_cooperative_suspend(self, home, *, checkpoint_wait_sec=None) -> None:
        self.suspended += 1


class _State:
    def __init__(self) -> None:
        self.preempt_at = -1e9
        self.preempt_seen: set = set()


def test_frees_enough_needs_a_slot_or_the_named_resources() -> None:
    from tqdaemon.preempt import frees_enough

    assert frees_enough("max_running_tasks=5 reached", {"ram_gib": 64}, {})
    assert frees_enough("host RAM 2.0 GiB free < 8.0", {"ram_gib": 8}, {"ram_gib": 10})
    assert not frees_enough("host RAM 2.0 GiB free < 8.0", {"ram_gib": 8}, {"ram_gib": 4})
    assert frees_enough("VRAM 1 GiB free", {"ram_gib": 99, "gpu_vram_gib": 6}, {"gpu_vram_gib": 8})


def test_a_victim_too_small_to_make_room_is_not_picked(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    _victim(db, "small", priority=10, minutes=120, ram=2.0)
    _waiting(db, "big", priority=90, block="host RAM 1.0 GiB free < 16.0", ram=16.0)
    assert candidates(db) == []
    db.close()


def test_the_daily_cap_counts_todays_preempted_runs(tmp_path: Path) -> None:
    from tests.helpers.rows import add_run

    db = open_db(tmp_path / "queue.db")
    _victim(db, "long", priority=10, minutes=120)
    _waiting(db, "urgent", priority=90)
    for _ in range(3):
        rid = add_run(db, task_id="long", status="stopped", link=False)
        db.execute("UPDATE runs SET last_error_code = ? WHERE run_id = ?", (tqerr.STOP_PREEMPT, rid))
    db.commit()
    assert candidates(db) == []  # max_per_day 3 reached
    db.close()


def test_off_by_default_the_tick_only_logs(tmp_path: Path, capsys) -> None:
    from tqdaemon.daemon import _preempt_for_priority

    db = open_db(tmp_path / "queue.db")
    _victim(db, "long", priority=10, minutes=120)
    _waiting(db, "urgent", priority=90)
    run = _FakeRun()
    assert _preempt_for_priority(db, tmp_path, {("p", "long"): run}, _State(), {}) is False
    assert run.suspended == 0 and "would preempt (dry run)" in capsys.readouterr().out
    db.close()


def test_switched_on_the_tick_pauses_one_victim_and_tells_its_project(tmp_path: Path) -> None:
    from tqdaemon.daemon import _preempt_for_priority

    db = open_db(tmp_path / "queue.db")
    _victim(db, "long", priority=10, minutes=120)
    _waiting(db, "urgent", priority=90)
    run, st = _FakeRun(), _State()
    cfg = {"preempt_enabled": 1, "preempt_cooldown_sec": 60}
    assert _preempt_for_priority(db, tmp_path, {("p", "long"): run}, st, cfg) is True
    assert run.stop_reason == "priority_preempt" and run.suspended == 1
    assert db.execute("SELECT stop_requested FROM tasks WHERE task_id='long'").fetchone()[0] == 1
    (title,) = [r[0] for r in db.execute("SELECT title FROM messages WHERE kind = 'task.preempted'")]
    assert title == "long paused for p/urgent (priority 90)"
    assert _preempt_for_priority(db, tmp_path, {("p", "long"): run}, st, cfg) is False  # cooldown
    st.preempt_at = -1e9
    assert _preempt_for_priority(db, tmp_path, {("p", "long"): run}, st, cfg) is False  # victim still stopping
    db.close()


def test_a_paused_run_lands_stopped_and_restartable() -> None:
    from tqdaemon.daemon import decide_terminal_status
    from tqdaemon.models import STATUS_STOPPED

    status, code, by = decide_terminal_status(
        75, "priority_preempt", reader_crashed=False, stop_requested=True, negative_exit=False
    )
    assert (status, code, by) == (STATUS_STOPPED, tqerr.STOP_PREEMPT, "tq")


# --------------------------------------------------------------------- phase 3 (at_checkpoint) and 4 (guard rail)


def test_at_checkpoint_writes_mode_and_deadline_and_waits_longer(tmp_path: Path) -> None:
    from tqdaemon.runner import ActiveRun

    run = ActiveRun.__new__(ActiveRun)
    run.project, run.task_id = "p", "long"
    run.suspend_requested_at = None
    run.suspend_extra, run.suspend_grace_min = {}, 0.0
    before = time.time()
    run.request_cooperative_suspend(tmp_path, checkpoint_wait_sec=900)
    run.request_cooperative_suspend(tmp_path)  # a later tick keeps the fields
    ctl = json.loads(next((tmp_path / "controls").glob("*.json")).read_text(encoding="utf-8"))
    assert ctl["action"] == "suspend" and ctl["mode"] == "at_checkpoint"
    assert before + 899 <= ctl["deadline"] <= time.time() + 901
    assert not run.suspend_grace_elapsed(10)  # 900 s, not the 10 s grace


def test_the_tick_asks_an_at_checkpoint_victim_for_the_configured_wait(tmp_path: Path) -> None:
    from tqdaemon.daemon import _preempt_for_priority

    class _Run(_FakeRun):
        def request_cooperative_suspend(self, home, *, checkpoint_wait_sec=None) -> None:
            self.suspended += 1
            self.wait = checkpoint_wait_sec

    db = open_db(tmp_path / "queue.db")
    run_id = _victim(db, "long", priority=10, minutes=120)
    db.execute("UPDATE tasks SET preempt = ? WHERE task_id = 'long'", (KNOBS.replace("suspend", "at_checkpoint"),))
    db.commit()
    _waiting(db, "urgent", priority=90)
    run = _Run()
    cfg = {"preempt_enabled": 1, "preempt_checkpoint_wait_sec": 300}
    assert _preempt_for_priority(db, tmp_path, {("p", "long"): run}, _State(), cfg) is True
    assert run.wait == 300 and run_id
    db.close()


def test_two_unclean_exits_in_a_week_make_a_task_non_preemptible(tmp_path: Path) -> None:
    from tests.helpers.rows import add_run

    db = open_db(tmp_path / "queue.db")
    _victim(db, "long", priority=10, minutes=120)
    _waiting(db, "urgent", priority=90)
    for code in (75, 1):  # one clean, one unclean: still preemptible
        rid = add_run(db, task_id="long", status="stopped", link=False)
        db.execute("UPDATE runs SET stop_reason = 'priority_preempt', exit_code = ? WHERE run_id = ?", (code, rid))
    db.commit()
    assert [p.victim for p in candidates(db)] == ["p/long"]
    rid = add_run(db, task_id="long", status="stopped", link=False)
    db.execute("UPDATE runs SET stop_reason = 'priority_preempt', exit_code = -9 WHERE run_id = ?", (rid,))
    db.commit()
    assert candidates(db) == []
    db.close()
