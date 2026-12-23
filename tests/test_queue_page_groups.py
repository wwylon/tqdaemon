"""Queue page: headings order from the server, and grouping, shared wait reason and the Needs you line in the page."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.rows import add_task
from tests.test_js_views import _imp, _run, pytestmark  # noqa: F401 - skips without node
from tqdaemon.db import open_db
from tqdaemon.web.responses import _get_queue_response
from tqdaemon.web.routes_read import _queue_sort


def test_group_sort_is_running_waiting_interrupted_failed_rest(tmp_path: Path) -> None:
    conn = open_db(tmp_path / "q.db")
    for i, (task, status, prio) in enumerate(
        [
            ("stop", "stopped", 1),
            ("low", "queued", 10),
            ("done", "completed", 1),
            ("susp", "suspended", 50),
            ("fail", "failed", 1),
            ("high", "queued", 90),
            ("run", "running", 1),
        ]
    ):
        at = f"2026-12-22T00:00:0{i}Z"
        add_task(conn, "p", task, status=status, priority=prio, enqueued_at=at, updated_at=at)
    conn.commit()
    ids = [t["task_id"] for t in _get_queue_response(conn, sort="group")["tasks"]]
    assert ids == ["run", "high", "susp", "low", "stop", "fail", "done"]
    for task, project, at in (("f1", "b", 1), ("f2", "a", 2), ("f3", "b", 3)):
        add_task(conn, project, task, status="failed", updated_at=f"2026-12-22T00:01:0{at}Z")
    conn.commit()
    ids = [t["task_id"] for t in _get_queue_response(conn, sort="group")["tasks"] if t["status"] == "failed"]
    assert ids == ["f2", "f3", "f1", "fail"]  # by project, newest first within one
    conn.close()


def test_grouped_flag_only_changes_the_status_sort() -> None:
    assert _queue_sort({"sort": ["status"], "grouped": ["1"]}) == "group"
    assert _queue_sort({"sort": ["priority"], "grouped": ["1"]}) == "priority"
    assert _queue_sort({}) == "status"


def test_rows_keep_their_group_together_and_share_the_wait_reason() -> None:
    out = _run(rf"""
    const m = await import({_imp("views/queue.js")});
    const rows = [['a','failed'],['b','running'],['c','queued'],['d','stopped'],['e','queued']]
      .map(([task_id, status]) => ({{ project: 'p', task_id, status, block_reason: status === 'queued' ? 'slots full' : '' }}));
    const shared = m.sharedWait(rows);
    console.log(JSON.stringify({{ up: m.inGroupOrder(rows, 1).map(t => t.task_id).join(''),
      down: m.inGroupOrder(rows, -1).map(t => t.task_id).join(''), text: shared.text,
      one: m.sharedWait(rows.slice(0, 3)) }}));""")
    assert out == {"up": "bceda", "down": "adceb", "text": "slots full", "one": None}


def test_interrupted_and_failed_rows_are_sorted_by_project() -> None:
    out = _run(rf"""
    const m = await import({_imp("views/queue.js")});
    const rows = [['z','failed'],['b','queued'],['a','failed'],['a','queued'],['y','interrupted'],['c','stopped']]
      .map(([project, status]) => ({{ project, status }}));
    console.log(JSON.stringify(m.inGroupOrder(rows, 1).map(t => t.project + ':' + t.status)));""")
    assert out == ["b:queued", "a:queued", "c:stopped", "y:interrupted", "a:failed", "z:failed"]


def test_needs_you_line_shows_and_hides() -> None:
    out = _run(rf"""
    const m = await import({_imp("components/needsyou.js")});
    const {{ S }} = await import({_imp("core/state.js")});
    const el = els['needs-you'] = {{ innerHTML: '', hidden: false }};
    const r = {{}};
    S.health = {{ parts: [{{ kind: 'failed', count: 5 }}], counts: {{}} }};
    m.renderNeedsYou(); r.quiet = el.hidden;
    S.health = {{ parts: [{{ kind: 'daemon_down' }}, {{ kind: 'frozen', count: 2 }}, {{ kind: 'new_failed', count: 3 }}], counts: {{ new_failed: 3 }} }};
    S.status = {{ running: [{{ project: 'p', task_id: '<t>', idle_sec: 9999 }}, {{ project: 'p', task_id: 'ok', idle_sec: 5 }}] }};
    m.renderNeedsYou(); r.shown = !el.hidden; r.html = el.innerHTML;
    console.log(JSON.stringify(r));""")
    assert out["quiet"] and out["shown"]
    for part in (
        "health.part.daemon_down",
        "health.part.new_failed",
        "health.part.frozen",
        "queue.silentCount",
        "tqHealthClick",
        "tqHealthAck",
    ):
        assert part in out["html"]
