"""Messaging, second part: detectors, producers, subscribe/broadcast, Atom feed, toast/stdout, panel API."""

from __future__ import annotations

import json
from datetime import UTC
from pathlib import Path

import pytest
import yaml

from tests.test_messages import _home, _msgs
from tqdaemon import message_signals, messages
from tqdaemon.db import open_db


def _seed_task(home: Path, task_id="t1", status="queued", **cols) -> None:
    conn = open_db(home / "queue.db")
    base = {
        "project": "demo", "task_id": task_id, "status": status, "enabled": 1, "command": "x",
        "enqueued_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
    }  # fmt: skip
    base.update(cols)
    conn.execute(f"INSERT INTO tasks ({', '.join(base)}) VALUES ({', '.join('?' * len(base))})", tuple(base.values()))
    conn.commit()
    conn.close()


# ----------------------------------------------------------------------------------------- channels


def test_stdout_and_toast_channels(tmp_path: Path, monkeypatch, capsys) -> None:
    from tqdaemon import notify

    shown: list = []
    monkeypatch.setattr(
        notify,
        "_send_toast",
        lambda title, msg, icon_path=None, *, level=None, dedupe_key=None: shown.append((title, level)),
    )
    home, _ = _home(
        tmp_path,
        project_yaml={
            "channels": {"out": {"type": "stdout"}, "pop": {"type": "toast"}},
            "subscribe": [{"channel": "out", "mask": ["advice"]}, {"channel": "pop", "mask": ["spec.invalid"]}],
        },
    )
    messages.emit(home, "spec.warning", "demo", title="w")
    messages.emit(home, "spec.invalid", "demo", title="bad")
    out = capsys.readouterr().out
    assert "spec.warning: w" in out and "spec.invalid: bad" in out
    assert shown == [("tq: bad", "red")]


# --------------------------------------------------------------------------------------- subscribe


def test_set_subscription_roundtrip_keeps_header_and_validates(tmp_path: Path) -> None:
    home, _ = _home(
        tmp_path,
        operator={"channels": {"inbox": {"type": "dir", "path": str(tmp_path / "inbox" / "{project}")}}},
    )
    path = messages.operator_config_path(home)
    path.write_text("# my header\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    eff = messages.set_subscription(home, "demo", "inbox", ["advice", "project"], min_severity="warn")
    assert eff.subs["inbox"].mask == ("advice", "project") and eff.subs["inbox"].min_severity == "warn"
    assert path.read_text(encoding="utf-8").startswith("# my header")
    assert "inbox" in eff.routes_for("spec.warning", "warn") and "inbox" not in eff.routes_for("spec.warning", "info")
    # another project is untouched
    assert "inbox" not in messages.resolve(home, "other").subs
    eff2 = messages.set_subscription(home, "demo", "inbox", [])  # unsubscribe
    assert eff2.routes_for("spec.warning", "warn") == ["ui", "mcp"]
    with pytest.raises(ValueError):
        messages.set_subscription(home, "demo", "nope", ["task"])
    with pytest.raises(ValueError):
        messages.set_subscription(home, "../x", "inbox", ["task"])
    with pytest.raises(ValueError):
        messages.set_subscription(home, "demo", "inbox", ["task"], min_severity="loud")


def test_cli_subscribe_and_broadcast(tmp_path: Path, capsys) -> None:
    from tqdaemon._cli_messages import cmd_messages

    (tmp_path / "inbox" / "demo").mkdir(parents=True)
    home, _ = _home(
        tmp_path,
        operator={"channels": {"inbox": {"type": "dir", "path": str(tmp_path / "inbox" / "{project}")}}},
        extra_projects={"other": {"root": str(tmp_path / "other")}},
    )
    assert cmd_messages(home, ["subscribe", "demo", "inbox", "platform", "--min-severity", "warn"]) == 0
    assert "inbox <- platform" in capsys.readouterr().out
    assert cmd_messages(home, ["broadcast", "platform.deprecation", "--title", "field x is deprecated"]) == 0
    assert "sent to 2 project(s)" in capsys.readouterr().out
    assert len(list((tmp_path / "inbox" / "demo").glob("*.md"))) == 1  # other has no subscription
    assert cmd_messages(home, ["broadcast", "nope.kind", "--title", "t"]) == 2  # F-344: usage error
    assert cmd_messages(home, ["subscribe", "demo"]) == 2  # usage error


# --------------------------------------------------------------------------------------- producers


def test_pause_and_freeze_send_project_messages(tmp_path: Path) -> None:
    from tqdaemon.db import set_project_frozen, set_project_paused

    home, _ = _home(tmp_path)
    conn = open_db(home / "queue.db")
    set_project_paused(conn, "demo", True)
    set_project_frozen(conn, "demo", True)
    set_project_paused(conn, "demo", False)
    conn.close()
    assert sorted(m["kind"] for m in _msgs(home)) == ["project.frozen", "project.paused"]


def test_task_started_message_is_stored_but_not_subscribed_by_default(tmp_path: Path) -> None:
    from tqdaemon.notify import notify_task_started

    home, _ = _home(tmp_path)
    notify_task_started(
        home,
        project="demo",
        task_id="t1",
        run_id=3,
        started_by=None,
        notify_url=None,
        cfg={"toast_notifications": False},
    )
    (m,) = _msgs(home)
    assert m["kind"] == "task.started" and m["channels"] == []


def test_detectors(tmp_path: Path) -> None:
    home, _ = _home(tmp_path)
    _seed_task(
        home, "old", status="queued", block_reason="tq.block.resources: waiting", enqueued_at="1969-12-30T00:00:00Z"
    )
    _seed_task(home, "run1", status="running")
    conn = open_db(home / "queue.db")
    conn.execute(
        "INSERT INTO runs (project, task_id, status, started_at, progress_pct, metrics_json) VALUES"
        " ('demo','run1','running','2026-01-01T00:00:00Z', 40, ?)",
        (json.dumps({"_progress": {"at": 1000.0, "interval": 10.0}}),),
    )
    conn.execute("INSERT INTO config (key, value) VALUES ('project_limit_demo_max_tasks', '1')")
    conn.commit()
    n = message_signals.evaluate(conn, home, now=1000.0 + 3600, force=True)
    conn.close()
    kinds = sorted(m["kind"] for m in _msgs(home))
    assert "run.progress_stalled" in kinds and "task.blocked_long" in kinds and "project.limit_hit" in kinds, kinds
    assert n >= 3
    # throttled: a second call within the interval does nothing
    conn = open_db(home / "queue.db")
    assert message_signals.evaluate(conn, home, now=1000.0 + 3601) == 0
    conn.close()


def test_project_idle_when_nothing_left(tmp_path: Path) -> None:
    home, _ = _home(tmp_path)
    conn = open_db(home / "queue.db")
    conn.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at) VALUES"
        " ('demo','a','completed','2026-11-17T00:00:00Z','2026-11-17T00:10:00Z')"
    )
    conn.commit()
    from datetime import datetime

    ts = datetime(2026, 11, 17, 0, 15, tzinfo=UTC).timestamp()
    message_signals.evaluate(conn, home, now=ts, force=True)
    conn.close()
    assert [m["kind"] for m in _msgs(home)] == ["project.idle"]


def test_broken_dependency_and_sync_error(tmp_path: Path) -> None:
    from tqdaemon.config import Project
    from tqdaemon.yaml_sync import _sync_project

    home, root = _home(tmp_path)
    q = root / "experiments" / "operator_queue"
    q.mkdir(parents=True)
    (q / "a.yaml").write_text("id: a\ncommand: python\nargs: [x.py]\ndepends_on: [ghost]\n", encoding="utf-8")
    conn = open_db(home / "queue.db")
    _sync_project(conn, Project(name="demo", root=root, queue_dir=q), home=home, force=True)
    gone = Project(name="demo", root=tmp_path / "missing", queue_dir=tmp_path / "missing" / "q")
    _sync_project(conn, gone, home=home, force=True)
    conn.close()
    kinds = sorted(m["kind"] for m in _msgs(home))
    assert kinds == ["dep.broken", "sync.error"]


def test_declared_ram_far_from_peaks_is_reported(tmp_path: Path) -> None:
    home, _ = _home(tmp_path)
    _seed_task(home, "t1", status="completed", resources=json.dumps({"ram_gib": 4.0}))
    conn = open_db(home / "queue.db")
    for peak in (10.0, 11.0, 12.0):
        conn.execute(
            "INSERT INTO runs (project, task_id, status, started_at, finished_at, peak_ram_gib) VALUES"
            " ('demo','t1','completed','2026-11-17T00:00:00Z','2026-11-17T00:10:00Z', ?)",
            (peak,),
        )
    conn.commit()
    conn.close()
    messages.emit_ram_hint_advice(home, "demo", "t1")
    assert [m["kind"] for m in _msgs(home)] == ["hint.ram_declared_off"]


def test_stop_daemon_and_drain_tell_projects(tmp_path: Path, monkeypatch) -> None:
    from tqdaemon import _cli_admin

    home, _ = _home(tmp_path)
    monkeypatch.setattr(_cli_admin, "_running_runs", lambda *a, **k: [])
    assert _cli_admin.cmd_drain(home, "on") == 0
    assert [m["kind"] for m in _msgs(home)] == ["platform.drain"]
    assert _msgs(home)[0]["channels"] == []  # routine: not in the default ui/mcp mask


# --------------------------------------------------------------------------------------- surfaces


def test_atom_feed_is_wellformed_and_escaped() -> None:
    import xml.etree.ElementTree as ET

    items = [
        {"id": 1, "last_ts": "2026-11-17T10:00:00Z", "severity": "warn", "title": "a <b> & c", "kind": 'x"y.z',
         "summary": "s", "body": "line1\nline2"},
    ]  # fmt: skip
    xml = messages.atom_feed(items, title="t & t", feed_id="tq:x")
    root = ET.fromstring(xml)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    assert root.find("a:entry/a:title", ns).text == "[warn] a <b> & c"
    assert root.find("a:title", ns).text == "t & t"


def test_rest_config_subscription_and_feed(tmp_path: Path) -> None:
    from tests.helpers.master_worker import http_request, make_handler_env

    H, db, _ = make_handler_env(tmp_path / "h", projects={})
    home = Path(db.execute("PRAGMA database_list").fetchone()[2]).parent
    (home / "projects.yaml").write_text(
        yaml.safe_dump({"projects": {"demo": {"root": str(tmp_path / "proj")}}}), encoding="utf-8"
    )
    (home / "messaging.yaml").write_text(
        yaml.safe_dump({"messages": {"channels": {"local": {"type": "jsonl", "path": str(home / "m.jsonl")}}}}),
        encoding="utf-8",
    )
    code, cfg = http_request(H, "GET", "/api/messages/config?project=demo")
    assert code == 200 and set(cfg["channels"]) == {"ui", "mcp", "local"}
    code, res = http_request(
        H,
        "POST",
        "/api/message-subscriptions",
        body={"project": "demo", "channel": "local", "mask": ["advice"], "min_severity": "warn"},
    )
    assert code == 200 and res["ok"]
    assert http_request(H, "GET", "/api/messages/config?project=demo")[1]["channels"]["local"]["mask"] == ["advice"]
    code, bad = http_request(
        H, "POST", "/api/message-subscriptions", body={"project": "demo", "channel": "zzz", "mask": []}
    )
    assert code == 400
    messages.emit(home, "spec.warning", "demo", title="x", conn=db)
    db.close()


def test_emit_error_rolls_back_a_borrowed_connection_and_keeps_the_thread_conn(tmp_path, monkeypatch) -> None:
    """F-329: a failure inside emit must not leave the caller's (tick) connection mid-transaction."""
    from tqdaemon import messages
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "queue.db")
    db.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('probe', '1')")  # caller's open transaction
    assert db.in_transaction

    def boom(*a, **k):
        raise RuntimeError("config broke")

    monkeypatch.setattr(messages, "resolve", boom)
    dropped = []
    monkeypatch.setattr(messages, "_drop_thread_conn", lambda: dropped.append(1))
    assert messages.emit(tmp_path, "platform.test", "p", title="t", conn=db) is None  # emit never raises
    assert not db.in_transaction  # rolled back, not left holding the write lock
    assert dropped == []  # the thread's own cached connection was not the one that failed
    db.execute("SELECT 1").fetchone()  # and the borrowed connection is still usable (not closed)
    db.close()


def test_concurrent_emits_of_one_dedupe_key_make_one_message(tmp_path) -> None:
    """F-330: tick + HTTP threads emitting the same event at once must collapse to one row with count N."""
    import threading

    from tqdaemon import messages
    from tqdaemon.db import open_db

    open_db(tmp_path / "queue.db").close()
    n = 8
    barrier = threading.Barrier(n)

    def worker() -> None:
        barrier.wait()
        messages.emit(tmp_path, "platform.test", "p", title="t", dedupe_key="same-event")

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    db = open_db(tmp_path / "queue.db")
    rows = db.execute("SELECT count FROM messages WHERE project='p' AND dedupe_key='same-event'").fetchall()
    db.close()
    assert len(rows) == 1 and rows[0][0] == n


def test_blocked_long_counts_from_the_last_finished_run(tmp_path: Path) -> None:
    """F-331: a task enqueued long ago but retried just now has not been waiting 6 h."""
    home, _ = _home(tmp_path)
    _seed_task(home, "retried", status="queued", block_reason="tq.block.resources: waiting",
               enqueued_at="1969-12-30T00:00:00Z")  # fmt: skip
    _seed_task(home, "stuck", status="queued", block_reason="tq.block.resources: waiting",
               enqueued_at="1969-12-30T00:00:00Z")  # fmt: skip
    conn = open_db(home / "queue.db")
    conn.execute(  # `retried` failed minutes before "now"; `stuck` never ran
        "INSERT INTO runs (project, task_id, status, started_at, finished_at) VALUES"
        " ('demo','retried','failed','1970-01-01T00:50:00Z','1970-01-01T00:59:00Z')"
    )
    conn.commit()
    message_signals.evaluate(conn, home, now=3600.0 * 8, force=True)  # 1970-01-01T08:00Z
    conn.close()
    blocked = [m["task_id"] for m in _msgs(home) if m["kind"] == "task.blocked_long"]
    # oldest waiting first; both have waited over 6 h at 08:00 (the retried one since its run ended at 00:59)
    assert blocked == ["stuck", "retried"]


def test_blocked_long_ignores_a_task_that_just_finished_a_run(tmp_path: Path) -> None:
    home, _ = _home(tmp_path)
    _seed_task(home, "retried", status="queued", block_reason="tq.block.resources: waiting",
               enqueued_at="1969-12-30T00:00:00Z")  # fmt: skip
    conn = open_db(home / "queue.db")
    conn.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at) VALUES"
        " ('demo','retried','failed','1970-01-01T01:50:00Z','1970-01-01T01:59:00Z')"
    )
    conn.commit()
    message_signals.evaluate(conn, home, now=3600.0 * 3, force=True)  # 03:00: only ~1 h since the run ended
    conn.close()
    assert [m for m in _msgs(home) if m["kind"] == "task.blocked_long"] == []


def test_idle_event_is_keyed_on_the_last_run_not_the_hour(tmp_path: Path) -> None:
    """F-331: the same idle moment seen by two consecutive passes is one message; a new run's idle is another."""
    from datetime import datetime

    home, _ = _home(tmp_path)
    conn = open_db(home / "queue.db")
    conn.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at) VALUES"
        " ('demo','a','completed','2026-11-17T09:50:00Z','2026-11-17T09:58:00Z')"
    )
    conn.commit()
    t1 = datetime(2026, 11, 17, 10, 5, tzinfo=UTC).timestamp()
    t2 = datetime(2026, 11, 17, 10, 15, tzinfo=UTC).timestamp()  # crosses the hour; same last run
    message_signals.evaluate(conn, home, now=t1, force=True)
    message_signals.evaluate(conn, home, now=t2, force=True)
    assert [m["kind"] for m in _msgs(home)].count("project.idle") == 1
    conn.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at) VALUES"
        " ('demo','b','completed','2026-11-17T10:20:00Z','2026-11-17T10:25:00Z')"
    )
    conn.commit()
    message_signals.evaluate(conn, home, now=datetime(2026, 11, 17, 10, 30, tzinfo=UTC).timestamp(), force=True)
    conn.close()
    assert [m["kind"] for m in _msgs(home)].count("project.idle") == 2


def test_stopped_tasks_keep_a_project_from_going_idle(tmp_path: Path) -> None:
    from datetime import datetime

    home, _ = _home(tmp_path)
    _seed_task(home, "evicted", status="stopped")
    conn = open_db(home / "queue.db")
    conn.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at) VALUES"
        " ('demo','a','completed','2026-11-17T00:00:00Z','2026-11-17T00:10:00Z')"
    )
    conn.commit()
    message_signals.evaluate(conn, home, now=datetime(2026, 11, 17, 0, 15, tzinfo=UTC).timestamp(), force=True)
    conn.close()
    assert [m for m in _msgs(home) if m["kind"] == "project.idle"] == []


def test_kind_filter_pages_instead_of_filtering_after_the_limit(tmp_path: Path) -> None:
    """F-332: 300 noisy newer messages must not hide the 2 matching ones behind LIMIT."""
    from tqdaemon.db import open_db

    home, _ = _home(tmp_path)
    conn = open_db(home / "queue.db")
    ts = "2026-11-17T00:00:00Z"

    def add(kind: str, n: int, channels: str = '["ui"]') -> None:
        for i in range(n):
            conn.execute(
                "INSERT INTO messages (ts, last_ts, kind, severity, project, title, dedupe_key, channels) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (ts, ts, kind, "warn", "demo", "t", f"{kind}-{i}-{channels}", channels),
            )

    add("project.paused", 2)
    add("task.started", 300)  # newer noise
    conn.commit()
    got = messages.list_messages(conn, kinds=["project.paused"], limit=5)
    assert [m["kind"] for m in got] == ["project.paused", "project.paused"]
    newest = messages.list_messages(conn, kinds=["project.paused"], limit=1, newest=True)
    assert len(newest) == 1 and newest[0]["kind"] == "project.paused"
    # the drain cursor must not skip matches: ids come back ascending and resume after the last one
    first = messages.list_messages(conn, kinds=["project.paused"], limit=1)
    rest = messages.list_messages(conn, kinds=["project.paused"], since_id=first[0]["id"], limit=5)
    assert [m["id"] for m in first + rest] == sorted(m["id"] for m in got)
    conn.close()


def test_channel_filter_is_a_literal_match(tmp_path: Path) -> None:
    from tqdaemon.db import open_db

    home, _ = _home(tmp_path)
    conn = open_db(home / "queue.db")
    ts = "2026-11-17T00:00:00Z"
    for key, channels in (("a", '["my_inbox"]'), ("b", '["myXinbox"]'), ("c", '["100%"]')):
        conn.execute(
            "INSERT INTO messages (ts, last_ts, kind, severity, project, title, dedupe_key, channels) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (ts, ts, "platform.test", "info", "demo", "t", key, channels),
        )
    conn.commit()
    assert [m["dedupe_key"] for m in messages.list_messages(conn, channel="my_inbox")] == ["a"]  # `_` is not a wildcard
    assert [m["dedupe_key"] for m in messages.list_messages(conn, channel="100%")] == ["c"]
    conn.close()


def test_prune_is_per_project_and_keeps_open_action_messages(tmp_path: Path) -> None:
    """F-333: a chatty project must not push another project's open `action` message out of the table."""
    from tqdaemon.db import open_db

    home, _ = _home(tmp_path)
    conn = open_db(home / "queue.db")
    ts = "2026-11-17T00:00:00Z"

    def add(project: str, severity: str, key: str, acked: str | None = None) -> None:
        conn.execute(
            "INSERT INTO messages (ts, last_ts, kind, severity, project, title, dedupe_key, acked_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (ts, ts, "platform.test", severity, project, "t", key, acked),
        )

    add("quiet", "action", "open-action")  # oldest row overall, unacked action
    add("quiet", "info", "quiet-info")
    add("quiet", "action", "acked-action", acked=ts)
    for i in range(30):
        add("chatty", "info", f"c{i}")
    conn.commit()
    deleted = messages.prune_messages(conn, per_project=5)
    keys = {r[0] for r in conn.execute("SELECT dedupe_key FROM messages WHERE project='quiet'")}
    assert "open-action" in keys and "quiet-info" in keys  # kept: open action + within the per-project window
    chatty = [r[0] for r in conn.execute("SELECT dedupe_key FROM messages WHERE project='chatty' ORDER BY id")]
    assert chatty == [f"c{i}" for i in range(25, 30)]  # newest 5 only
    assert deleted == 25
    conn.close()


def test_insert_no_longer_prunes_globally(tmp_path: Path) -> None:
    import inspect

    assert "DELETE FROM messages" not in inspect.getsource(messages._emit)


def test_concurrent_subscription_saves_do_not_lose_updates(tmp_path: Path) -> None:
    """F-334: two UI saves at once (or the UI plus `tq messages subscribe`) used to drop one."""
    import threading

    home, _ = _home(tmp_path)
    names = [f"p{i}" for i in range(8)]
    errors: list[Exception] = []
    barrier = threading.Barrier(len(names))

    def save(name: str) -> None:
        barrier.wait()
        try:
            messages.set_subscription(home, name, "ui", ["task"], min_severity="warn")
        except Exception as exc:  # noqa: BLE001 - the test reports it below
            errors.append(exc)

    ts = [threading.Thread(target=save, args=(n,)) for n in names]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)
    assert errors == []
    import yaml

    doc = yaml.safe_load(messages.operator_config_path(home).read_text(encoding="utf-8"))
    saved = set((doc.get("messages") or doc)["projects"])
    assert saved == set(names)  # every project's subscription survived
    assert not list(messages.operator_config_path(home).parent.glob("messaging.yaml.*"))  # no temp/lock residue


def test_yaml_cache_sees_two_writes_in_the_same_timestamp_tick(tmp_path: Path) -> None:
    import os

    p = tmp_path / "x.yaml"
    p.write_text("a: 1\n", encoding="utf-8")
    first = messages._load_yaml(p)
    st = p.stat()
    p.write_text("a: 22\n", encoding="utf-8")  # different size ...
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))  # ... same mtime
    assert first == {"a": 1} and messages._load_yaml(p) == {"a": 22}


def test_attention_notify_hook_is_gone_not_silently_dead() -> None:
    """F-335: the old hook emitted a non-terminal pseudo-status, which emit_task_notify drops."""
    import inspect

    from tqdaemon import notify
    from tqdaemon.runner import ActiveRun

    assert 'status=f"attention:' not in inspect.getsource(ActiveRun)  # the call is gone (the comment explains why)
    assert notify.emit_task_notify(Path("."), project="p", task_id="t", status="attention:failed", run_id=1,
                                   exit_code=1, last_error_code=None, notify_url=None, started_by=None,
                                   post=False, cfg={}) is None  # fmt: skip


def test_message_timestamps_use_the_database_wide_format(tmp_path: Path) -> None:
    """F-336: messages.ts used `...Z` seconds while every other table uses `+00:00` microseconds."""
    from tqdaemon import _time

    ts_msg, ts_db = messages._now(), _time._now()
    assert ts_msg.endswith("+00:00") and len(ts_msg) == len(ts_db) and ts_msg[10] == "T"


def test_hygiene_span_handles_mixed_timestamp_formats(tmp_path: Path) -> None:
    """F-336: first/last finish in different formats must not drop the task from the multi-use report."""
    from tqdaemon.dt_utils import parse_utc

    a = parse_utc("2026-11-10T00:00:00Z")
    b = parse_utc("2026-11-12T00:00:00+00:00")
    assert a is not None and b is not None and (b - a).total_seconds() == 2 * 86400


def test_open_message_count_feeds_the_status_badge(tmp_path: Path) -> None:
    """Wave 7: /api/status carries the number behind the Messages tab badge (warn/action, unacknowledged)."""
    from tqdaemon.db import open_db

    home, _ = _home(tmp_path)
    conn = open_db(home / "queue.db")
    ts = "2026-11-17T00:00:00+00:00"
    for key, sev, acked in (("a", "warn", None), ("b", "action", None), ("c", "info", None), ("d", "warn", ts)):
        conn.execute(
            "INSERT INTO messages (ts, last_ts, kind, severity, project, title, dedupe_key, acked_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (ts, ts, "platform.test", sev, "demo", "t", key, acked),
        )
    conn.commit()
    assert messages.count_open(conn) == 2  # info and acknowledged ones do not count
    conn.close()


def test_ack_all_closes_open_messages_of_one_project_or_all(tmp_path: Path, capsys) -> None:
    from tqdaemon._cli_messages import cmd_messages
    from tqdaemon.db import open_db

    home, _ = _home(tmp_path)
    conn = open_db(home / "queue.db")
    ts = "2026-11-17T00:00:00+00:00"
    for key, project in (("a", "demo"), ("b", "demo"), ("c", "other")):
        conn.execute(
            "INSERT INTO messages (ts, last_ts, kind, severity, project, title, dedupe_key) VALUES (?,?,?,?,?,?,?)",
            (ts, ts, "platform.test", "warn", project, "t", key),
        )
    conn.commit()
    assert messages.ack_all(conn, "demo") == 2 and messages.count_open(conn) == 1
    assert messages.ack_all(conn) == 1 and messages.count_open(conn) == 0
    assert messages.ack_all(conn) == 0  # idempotent
    conn.close()
    # CLI (offline path: no daemon in a tmp home)
    assert cmd_messages(home, ["ack", "--all", "--project", "demo"]) == 0
    assert "acknowledged 0 message(s) of demo." in capsys.readouterr().out
    assert cmd_messages(home, ["ack", "--project", "demo"]) == 2  # a project filter needs --all


def test_ack_all_http_route_is_audited_and_scoped(tmp_path: Path) -> None:
    from tests.helpers.master_worker import http_request, make_handler_env
    from tqdaemon.operator_features import scope_allows

    handler, db, _ = make_handler_env(tmp_path)
    ts = "2026-11-17T00:00:00+00:00"
    for key, project in (("a", "p1"), ("b", "p2")):
        db.execute(
            "INSERT INTO messages (ts, last_ts, kind, severity, project, title, dedupe_key) VALUES (?,?,?,?,?,?,?)",
            (ts, ts, "platform.test", "warn", project, "t", key),
        )
    db.commit()
    code, body = http_request(handler, "POST", "/api/messages/ack-all?project=p1", b"")
    assert code == 200 and body == {"ok": True, "acked": 1}
    assert messages.count_open(db) == 1  # p2 untouched
    assert (
        db.execute("SELECT detail FROM operator_audit WHERE action='message_ack_all'").fetchone()[0] == "1 message(s)"
    )
    assert scope_allows("write", "POST", "/api/messages/ack-all") and not scope_allows(
        "read", "POST", "/api/messages/ack-all"
    )
    db.close()
