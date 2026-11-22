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
        notify, "_send_toast", lambda title, msg, icon_path=None, *, level=None: shown.append((title, level))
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
    assert cmd_messages(home, ["broadcast", "nope.kind", "--title", "t"]) == 1
    assert cmd_messages(home, ["subscribe", "demo"]) == 1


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
