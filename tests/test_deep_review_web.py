"""Web items of the 2026-12-22 review: open view, short project bar, message groups, blocker actions, limit bars."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.helpers.rows import add_run, add_task
from tests.test_js_app import run_js
from tests.test_js_smoke import EV
from tqdaemon import messages
from tqdaemon.db import open_db
from tqdaemon.web.responses import _get_queue_response

SETUP = EV + "const { g, doc, S } = await setup({ app: true });\nawait g.flush();\nconst r = {};\n"
END = "\nconsole.log('RESULT:' + JSON.stringify(r));\n"


def _iso(days_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()


def test_open_view_leaves_out_finished_and_disabled_tasks(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    for st in ("queued", "running", "failed", "interrupted", "stopped", "completed", "disabled", "cancelled"):
        add_task(db, "p", st, status=st)
    db.commit()
    got = _get_queue_response(db, status="open")
    assert {t["task_id"] for t in got["tasks"]} == {"queued", "running", "failed", "interrupted", "stopped"}
    assert got["total"] == 5 and got["status_counts"]["completed"] == 1  # chips still count everything


def test_project_bar_shows_busy_projects_and_the_rest_on_demand() -> None:
    out = run_js(
        SETUP
        + """
const ps = Array.from({ length: 30 }, (_, i) => 'p' + String(i).padStart(2, '0'));
const bar = doc.add('queue-proj-bar');
S.projects = ps; S.selectedProjects = ['p29']; S.selectedProject = 'p29';
S.status = { project_states: { p03: 'failed', p07: 'running', p08: 'completed' } };
const shown = () => (bar.innerHTML.match(/data-project="p\\d+"/g) || []).map(x => x.slice(14, -1));
g._populateProjectChips(ps); r.short = shown(); r.more = bar.innerHTML.includes('chip-more');
S.status = { project_states: { p03: 'completed', p07: 'running', p11: 'waiting' } };
g._updateProjectChipStates(); r.updated = shown();
g.tqToggleProjectBar(); r.all = shown().length; r.search = bar.innerHTML.includes('proj-chip-search');
g.tqToggleProjectBar(); r.back = shown().length;
S.status = {}; g._populateProjectChips(ps.slice(0, 5)); r.few = [shown().length, bar.innerHTML.includes('chip-more')];
"""
        + END
    )
    assert out["short"] == ["p03", "p07", "p29"] and out["more"] is True
    assert out["updated"] == ["p07", "p11", "p29"]
    assert out["all"] == 30 and out["search"] is True and out["back"] == 3
    assert out["few"] == [5, False]


def test_messages_fold_by_project_and_kind_with_urgent_first() -> None:
    out = run_js(
        SETUP
        + """
const m = (id, project, kind, severity, acked_at) => ({ id, project, kind, severity, acked_at, title: 't' + id, ts: '2026-12-22T00:00:00Z' });
const rows = [m(9, 'a', 'task.failed', 'warn'), m(8, 'b', 'spec.invalid', 'action'), m(7, 'a', 'task.failed', 'warn'),
  m(6, 'a', 'task.failed', 'warn', 'x'), m(5, 'b', 'spec.invalid', 'action')];
const gs = g.groupMessages(rows);
r.groups = gs.map(x => [x.head.id, x.rest.map(y => y.id)]);
const html = g.messageRowHtml(gs[0].head, gs[0]);
r.html = [html.includes('tqToggleMessageGroup'), html.includes('tqAckMessageKind'), g.messageRowHtml(rows[0]).includes('tqAckMessageKind')];
"""
        + END
    )
    assert out["groups"] == [[8, [5]], [9, [7]], [6, []]]  # acknowledged rows are never folded
    assert out["html"] == [True, True, False]


@pytest.mark.parametrize(
    ("task", "expect"),
    [
        ({"depends_on": ["x", "y"], "dep_status": {"x": "disabled", "y": "completed"}}, 'tqDropDeps","p","t",["x"]'),
        ({"depends_on": ["x"], "dep_status": {"x": "failed"}}, ""),  # a failed task can be retried: no removal offered
        ({"block_reason": "project max_tasks=2 reached (2 running)"}, 'openCfg","project:p"'),
        ({"block_reason": "set games/card max_tasks=2 reached (2 running in the set)"}, 'openCfg","games/card"'),
        ({"block_reason": "max_running_tasks=4 reached (4 running)"}, 'openCfg","all"'),
        ({"block_reason": "node master: need 5.0 GiB VRAM, 1.0 free"}, "tqShowVramHolders"),
        ({"block_reason": "outside run_window"}, ""),
        ({"status": "failed", "block_reason": "max_running_tasks=4 reached (4 running)"}, ""),
    ],
)
def test_blocker_action(task: dict, expect: str) -> None:
    import json

    t = {"project": "p", "task_id": "t", "status": "queued", **task}
    out = run_js(SETUP + f"r.html = g.blockerActionHtml({json.dumps(t)}, {{}}).replaceAll('&quot;', '\"');" + END)
    assert (expect in out["html"]) if expect else out["html"] == ""


def test_limit_bar_marks_soft_and_hard_limits() -> None:
    out = run_js(
        SETUP
        + """
r.a = g.limitBarHtml('RAM', 50, 100, 80, 95); r.b = g.limitBarHtml('VRAM', 5.9, 6, 100, 95);
r.c = g.limitBarHtml('RAM', 85, 100, 80, 0);
"""
        + END
    )
    assert "left:80%" in out["a"] and "left:95%" in out["a"] and "var(--ok)" in out["a"]
    assert "res-mark-soft" not in out["b"] and "var(--fail)" in out["b"]  # a soft limit of 100 % is no mark
    assert "res-mark-hard" not in out["c"] and "var(--warn)" in out["c"]


def test_stale_messages_are_closed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    queue = tmp_path / "demo" / "experiments" / "operator_queue"
    queue.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(
        f"projects:\n  demo:\n    root: {(tmp_path / 'demo').as_posix()}\n", encoding="utf-8"
    )
    db = open_db(home / "queue.db")
    add_task(db, "demo", "t", status="completed")
    old_run = add_run(db, "demo", "t", status="failed", started_at=_iso(2))
    add_run(db, "demo", "t", status="completed", started_at=_iso(0.5))
    for name, age in (("fixed.yaml", 0), ("bad.yaml", 2)):
        f = queue / name
        f.write_text("x: 1\n", encoding="utf-8")
        at = (datetime.now(UTC) - timedelta(days=age)).timestamp()
        os.utime(f, (at, at))

    def msg(title: str, kind: str, sev: str, age: float, task: str | None = None, run: int | None = None) -> None:
        db.execute(
            "INSERT INTO messages (ts, last_ts, kind, severity, project, task_id, run_id, title, dedupe_key, refs)"
            " VALUES (?,?,?,?,'demo',?,?,?,?,?)",
            (_iso(age), _iso(age), kind, sev, task, run, title, title, f'["{title}"]'),
        )

    msg("old news", "task.completed", "info", 4, "t")
    msg("fresh news", "task.completed", "info", 1, "t")
    msg("failed, ran again", "task.failed", "warn", 1, "t", old_run)
    msg("failed, not run since", "task.failed", "warn", 0.1, "t", old_run)
    msg("fixed.yaml", "spec.invalid", "action", 1)
    msg("bad.yaml", "spec.invalid", "action", 1)
    msg("gone.yaml", "spec.invalid", "action", 1)
    db.commit()
    assert messages.close_stale(db, home) == 4
    left = {r[0] for r in db.execute("SELECT title FROM messages WHERE acked_at IS NULL")}
    assert left == {"fresh news", "failed, not run since", "bad.yaml"}
    assert messages.close_stale(db, home) == 0


def test_resources_page_reads_the_limits_of_this_computer() -> None:
    out = run_js(
        SETUP
        + """
r.cap = g.hostCapacity({ master: { cpu_cores_total: 20, ram_gib_total: 64, gpus: [{ vram_gib_total: 6 }],
  limits_pct: { cpu: 50, ram: 75, gpu: 100 } } });
r.none = [g.hostCapacity(null), g.hostCapacity({})];
"""
        + END
    )
    cap = out["cap"]
    assert (cap["cpu_cores_limit"], cap["ram_gib_limit"], cap["gpu_vram_gib_limit"]) == (10, 48, 6)
    assert out["none"] == [None, None]


@pytest.mark.parametrize(("ahead", "writing"), [(0.05, True), (-0.5, True), (-10, False), (3600, False)])
def test_a_file_time_just_ahead_of_the_clock_is_a_write_in_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ahead: float, writing: bool
) -> None:
    from tqdaemon import yaml_sync

    monkeypatch.setattr(yaml_sync, "WRITE_SETTLE_SEC", 2.0)  # conftest turns the window off
    f = tmp_path / "t.yaml"
    f.write_text("", encoding="utf-8")
    at = datetime.now(UTC).timestamp() + ahead
    os.utime(f, (at, at))
    assert yaml_sync._still_being_written(f) is writing


def test_a_page_newer_than_the_daemon_still_shows_the_queue() -> None:
    out = run_js(
        SETUP
        + """
const old = { total: 0, status_counts: { completed: 9, queued: 3 } };
S.queueStatusFilter = 'open'; S.openViewMissing = false;
r.before = g.queueStatusParam();
r.idle = g.noteOpenViewMissing({ total: 0, status_counts: { completed: 9 } });
r.seen = [g.noteOpenViewMissing(old), g.noteOpenViewMissing(old)];
r.after = g.queueStatusParam();
S.queueStatusFilter = 'failed';
r.failed = g.queueStatusParam();
r.vram = [g.limitBarHtml('V', 1, 6, 100, 0), g.limitBarHtml('V', 1, 6, 80, 95)].map(h => (h.match(/res-mark-/g) || []).length);
"""
        + END
    )
    assert out["before"] == "status=open" and out["idle"] is False
    assert out["seen"] == [True, False] and out["after"] == ""  # reload once, then no status filter
    assert out["failed"] == "status=failed"
    assert out["vram"] == [0, 2]  # no hard mark while the hard stop has no effect


def test_project_counts_follow_every_filter_but_the_project(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    for project, task, status in (
        ("a", "x", "running"),
        ("a", "y", "queued"),
        ("b", "x", "queued"),
        ("c", "z", "failed"),
    ):
        add_task(db, project, task, status=status)
    db.commit()

    def counts(**kw: object) -> dict[str, int]:
        return _get_queue_response(db, **kw)["project_counts"]  # type: ignore[arg-type]

    assert counts() == {"a": 2, "b": 1, "c": 1}
    assert counts(status="running") == {"a": 1}
    assert counts(status="queued", project="a") == {"a": 1, "b": 1}  # another project can still be picked
    assert counts(search="x", projects=["c"]) == {"a": 1, "b": 1}
    assert counts(status="queued", worker="master") == {"a": 1, "b": 1}
