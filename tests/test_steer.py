"""Project levels (steer.py): order, candidate window, limits, and that ending a level never stops a task."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.helpers.rows import add_task
from tqdaemon import scheduler as sched
from tqdaemon import steer, steer_ops
from tqdaemon.admit_context import AdmitProjectCaches, load_fairshare_candidates
from tqdaemon.db import is_project_frozen, open_db, set_config, set_project_frozen, set_project_limit
from tqdaemon.plan import build_plan
from tqdaemon.timeline_forecast import forecast_timeline

SYSTEM = {"cpu_total_cores": 16, "ram_total_gib": 64.0, "ram_available_gib": 60.0, "gpus": []}
SMALL = '{"cpu_cores": 1, "ram_gib": 0.1}'


@pytest.fixture
def db(tmp_path: Path) -> Any:
    conn = open_db(tmp_path / "queue.db")
    set_config(conn, "max_running_tasks", 3)
    yield conn
    conn.close()


def _queue(conn: Any, project: str, n: int = 1, **kw: Any) -> None:
    kw.setdefault("resources", SMALL)
    now = datetime.now(UTC).isoformat()
    for i in range(n):
        add_task(
            conn,
            project,
            f"t{i:03d}",
            status=kw.get("status", "queued"),
            enqueued_at=now,
            **{k: v for k, v in kw.items() if k != "status"},
        )
    conn.commit()


def _set(conn: Any, project: str, level: str, **kw: Any) -> None:
    steer_ops.set_levels(conn, [{"project": project, "level": level, **kw}], actor="me")


def _order(conn: Any) -> list[str]:
    seen: list[str] = []
    for r in load_fairshare_candidates(conn, limit=512, statuses=("queued", "stopped"))[0]:
        if r["project"] not in seen:
            seen.append(r["project"])
    return seen


def test_levels_order_projects_whatever_their_priority(db: Any) -> None:
    for name, prio in (("idle", 99), ("slow", 60), ("plain", 50), ("boost", 30), ("first", 1)):
        _queue(db, name, priority=prio)
    assert _order(db) == ["idle", "slow", "plain", "boost", "first"]
    for name, level in (("idle", "idle"), ("slow", "throttle"), ("boost", "boost"), ("first", "first")):
        _set(db, name, level)
    assert _order(db) == ["first", "boost", "plain", "slow", "idle"]
    plan = build_plan(db, system=SYSTEM)
    assert [t["project"] for t in plan["tasks"]] == _order(db)
    assert "+boost 30" in next(t for t in plan["tasks"] if t["project"] == "boost")["score_text"]
    steer_ops.clear(db, actor="me")
    assert _order(db) == ["idle", "slow", "plain", "boost", "first"] and steer.load_all(db) == {}


def test_first_goes_before_the_gpu_first_rule(db: Any) -> None:
    _queue(db, "gpu", priority=90, resources='{"gpu_vram_gib": 2}')
    _queue(db, "cpu", priority=10)
    assert _order(db) == ["gpu", "cpu"]
    _set(db, "cpu", "first")
    assert _order(db) == ["cpu", "gpu"]


def test_window_sees_a_boosted_project_behind_a_long_queue(db: Any) -> None:
    _queue(db, "many", 700, priority=90)
    _queue(db, "late", priority=1)
    _set(db, "late", "first")
    assert _order(db)[0] == "late"
    # and a long queue of a throttled project does not hide the others
    _set(db, "late", "normal")
    _queue(db, "other", priority=70)
    _set(db, "many", "throttle")
    assert _order(db)[0] == "other"


def _admitted(conn: Any, home: Path, monkeypatch: pytest.MonkeyPatch, projects: list[str], n: int) -> list[str]:
    """Projects started by ``n`` scheduler passes (the start itself is faked)."""
    started: list[str] = []

    def fake_start(conn: Any, home: Any, project: Any, row: Any, key: Any, use_resume: bool, grace: float) -> Any:
        started.append(row["project"])
        conn.execute("UPDATE tasks SET status = 'running' WHERE project = ? AND task_id = ?", key)
        conn.commit()
        return SimpleNamespace(run_id=None)

    monkeypatch.setattr(sched, "_start_local_run", fake_start)
    monkeypatch.setattr("tqdaemon.resources.ram_used_gib", lambda **_k: 0.0)
    monkeypatch.setattr(sched, "ram_used_gib", lambda **_k: 0.0)
    from tqdaemon.config import Project
    from tqdaemon.db import get_config

    reg = {p: Project(name=p, root=home, queue_dir=home) for p in projects}
    for _ in range(n):
        sched._local_admit_queued(
            conn, home, reg, {}, SYSTEM, {**get_config(conn), "admit_max_per_tick": 1}, 1.0, False
        )
    return started


def test_capped_first_project_leaves_the_other_slots_to_others(
    db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_project_limit(db, "big", "max_tasks", 1)
    _queue(db, "big", 300, priority=50)
    _queue(db, "other", priority=1)
    _set(db, "big", "first", max_tasks=2)
    assert _admitted(db, tmp_path, monkeypatch, ["big", "other"], 4) == ["big", "big", "other"]


def test_capped_boost_does_not_reserve_memory(db: Any) -> None:
    steers = {"a": steer.Steer("first", 2), "b": steer.Steer("boost"), "c": steer.Steer("normal")}
    limits = {"a": {"max_tasks": 1.0}, "b": {}, "c": {"max_tasks": 1.0}}
    got = steer.capped_lifted(steers, limits.get, {"a": 2, "b": 5, "c": 1})
    assert got == {"a"}
    assert steer.capped_lifted(steers, limits.get, {"a": 1}, lambda p: p == "b") == {"b"}


def test_limits_for_starting_and_unlimited_projects(db: Any) -> None:
    set_project_limit(db, "p", "max_tasks", 1)
    set_project_limit(db, "p", "min_tasks", 1)
    _set(db, "p", "boost", max_tasks=3)
    assert AdmitProjectCaches().project_state(db, "p")[2]["max_tasks"] == 3
    _set(db, "free", "boost", max_tasks=3)
    assert not AdmitProjectCaches().project_state(db, "free")[2]["max_tasks"]  # never adds a limit
    _set(db, "p", "throttle")
    got = AdmitProjectCaches().project_state(db, "p")[2]
    assert got["max_tasks"] == 1 and got["min_tasks"] == 0


def _over_cap(conn: Any, home: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    stopped: list[str] = []
    monkeypatch.setattr("tqdaemon.db.request_stop_with_control", lambda c, h, p, t: stopped.append(t))
    running = conn.execute("SELECT * FROM tasks WHERE status = 'running'").fetchall()
    active = {(r["project"], r["task_id"]): object() for r in running}
    monkeypatch.setattr(sched, "pick_victim", lambda c, keyed, resource: (None, [(k, 0.0) for k, _ in keyed]))
    counts: dict[str, int] = {}
    for r in running:
        counts[r["project"]] = counts.get(r["project"], 0) + 1
    sched._enforce_excess_running(conn, home, active, running, 0, len(running), counts)
    return stopped


@pytest.mark.parametrize("end", ["time", "empty", "clear", "fewer", "throttle", "none"])
def test_ending_a_boost_never_stops_running_tasks(
    db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    set_project_limit(db, "p", "max_tasks", 1)
    _queue(db, "p", 4, priority=5)
    until = {"until_empty": True} if end == "empty" else {"until_ts": time.time() + 60} if end == "time" else {}
    _set(db, "p", "boost", max_tasks=3, **until)
    db.execute("UPDATE tasks SET status = 'running' WHERE task_id < 't003'")
    db.commit()
    if end == "empty":
        db.execute("UPDATE tasks SET status = 'completed' WHERE task_id = 't003'")
        db.commit()
    later = time.time() + 120
    if end == "clear":
        steer_ops.clear(db, actor="me")
    elif end == "fewer":
        _set(db, "p", "boost", max_tasks=2)
    elif end == "throttle":
        _set(db, "p", "throttle")
    if end == "time":
        assert steer.load(db, later) == {}  # over at once, also before the tick cleaned up
        assert _over_cap(db, tmp_path, monkeypatch) == []
    if end != "none":
        steer_ops.sweep(db, later)
    assert _over_cap(db, tmp_path, monkeypatch) == []
    if end in ("time", "empty", "clear"):
        assert steer.load(db, later) == {}
        # As they finish, the protection shrinks with them and then goes away.
        db.execute("UPDATE tasks SET status = 'completed' WHERE task_id = 't000'")
        steer_ops.sweep(db, later)
        assert steer.keep_running(db) == {"p": 2}
        db.execute("UPDATE tasks SET status = 'completed' WHERE status = 'running'")
        steer_ops.sweep(db, later)
        assert steer.load_all(db) == {}


def test_lowering_the_own_limit_still_stops_without_a_boost(
    db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _queue(db, "p", 3, priority=5, status="running")
    set_project_limit(db, "p", "max_tasks", 1)
    assert len(_over_cap(db, tmp_path, monkeypatch)) == 2


def test_hold_is_the_freeze_flag_and_reset_keeps_other_freezes(db: Any) -> None:
    set_project_frozen(db, "mine", True)
    _set(db, "p", "hold", until_ts=time.time() + 60)
    assert is_project_frozen(db, "p")
    assert steer_ops.sweep(db, time.time() + 120) == ["p"] and not is_project_frozen(db, "p")
    _set(db, "p", "hold")
    _set(db, "mine2", "boost")
    set_project_frozen(db, "mine2", True)
    assert steer_ops.clear(db, actor="me") == ["mine2", "p"]
    assert not is_project_frozen(db, "p") and is_project_frozen(db, "mine") and is_project_frozen(db, "mine2")
    # Unfreezing by hand also forgets the end time.
    _set(db, "p", "hold", until_ts=time.time() + 60)
    set_project_frozen(db, "p", False)
    assert steer.load_all(db) == {}


@pytest.mark.parametrize(
    "bad",
    [
        {"level": "turbo"},
        {"level": "throttle", "max_tasks": 2},
        {"level": "boost", "max_tasks": 65},
        {"level": "boost", "until_ts": 5.0},
        {"level": "boost", "until_empty": True},
        {"level": "normal", "until_ts": 9e12},
    ],
)
def test_refused_changes_store_nothing(db: Any, bad: dict[str, Any]) -> None:
    with pytest.raises(steer.SteerError):
        steer_ops.set_levels(db, [{"project": "ok", "level": "boost"}, {"project": "p", **bad}], actor="me")
    assert steer.load_all(db) == {}


def _starts(data: dict[str, Any]) -> list[str]:
    return [b["project"] for b in sorted(data["bars"], key=lambda b: b["start_sec"])]


def test_forecast_follows_levels_their_end_and_a_what_if(db: Any) -> None:
    set_config(db, "max_running_tasks", 1)
    _queue(db, "a", 2, priority=50, predicted_duration_sec=600)
    _queue(db, "b", 3, priority=10, predicted_duration_sec=600)
    assert _starts(forecast_timeline(db)) == ["a", "a", "b", "b", "b"]
    assert _starts(forecast_timeline(db, steers={"b": steer.Steer("first")})) == ["b", "b", "b", "a", "a"]
    # Ends after the first task: then the normal order again.
    until = {"b": steer.Steer("first", until_ts=time.time() + 60)}
    assert _starts(forecast_timeline(db, steers=until)) == ["b", "a", "a", "b", "b"]
    assert _starts(forecast_timeline(db, frozen_as={"a": True})) == ["b", "b", "b"]
    assert steer.load_all(db) == {}


def test_forecast_respects_set_totals(db: Any, tmp_path: Path) -> None:
    from tqdaemon.db import set_set_limit

    (tmp_path / "projects.yaml").write_text(
        "projects:\n"
        + "".join(f"  {p}:\n    root: {tmp_path.as_posix()}\n    queue_dir: q\n    set: med\n" for p in ("a", "b")),
        encoding="utf-8",
    )
    set_set_limit(db, "med", "max_tasks", 1)
    _queue(db, "a", predicted_duration_sec=600)
    _queue(db, "b", predicted_duration_sec=600)
    starts = sorted(b["start_sec"] for b in forecast_timeline(db)["bars"])
    assert starts[0] == 0 and starts[1] >= 600
