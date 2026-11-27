"""Audit round 5: messaging fixes."""

from __future__ import annotations

from pathlib import Path

from tqdaemon import messages
from tqdaemon.db import open_db


def _home(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("TQDAEMON_HOME", str(home))
    db = open_db(home / "queue.db")
    return home, db


def test_f372_emit_keeps_callers_pending_write_on_success(tmp_path: Path, monkeypatch) -> None:
    home, db = _home(tmp_path, monkeypatch)
    db.execute("INSERT INTO config (key, value) VALUES ('caller_marker', '1')")
    assert db.in_transaction
    messages.emit(home, "project.idle", "p", summary="x", conn=db)
    assert db.in_transaction, "emit committed the caller's open transaction"
    db.rollback()
    assert db.execute("SELECT 1 FROM config WHERE key='caller_marker'").fetchone() is None


def test_f372_emit_failure_keeps_callers_pending_write(tmp_path: Path, monkeypatch) -> None:
    home, db = _home(tmp_path, monkeypatch)
    db.execute("INSERT INTO config (key, value) VALUES ('caller_marker', '1')")

    def boom(*a, **k):
        raise RuntimeError("push failed")

    monkeypatch.setattr(messages, "_push", boom)
    messages.emit(home, "project.idle", "p", summary="x", conn=db)  # never raises
    db.commit()
    assert db.execute("SELECT 1 FROM config WHERE key='caller_marker'").fetchone() is not None


def test_f394_started_and_ended_toasts_have_distinct_keys() -> None:
    from tqdaemon import notify

    notify._toast_recent_cache.clear()
    assert not notify._toast_is_duplicate(notify.task_toast_key("p", "t", 5, "started"))
    assert not notify._toast_is_duplicate(notify.task_toast_key("p", "t", 5))  # ended toast still shows
    assert notify._toast_is_duplicate(notify.task_toast_key("p", "t", 5))  # second channel deduped


def test_f399_yaml_typo_keeps_last_good_parse(tmp_path: Path) -> None:
    import os

    p = tmp_path / "messaging.yaml"
    p.write_text("projects:\n  a: {subscribe: []}\n", encoding="utf-8")
    messages._YAML_CACHE.clear()
    good = messages._load_yaml(p)
    assert "projects" in good
    p.write_text("projects:\n  a: {subscribe: [\n", encoding="utf-8")  # broken
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    assert messages._load_yaml(p) == good


def test_f401_limit_hit_uses_set_aware_limits(tmp_path: Path, monkeypatch) -> None:
    from tests.helpers.rows import add_task
    from tqdaemon import message_signals

    home, db = _home(tmp_path, monkeypatch)
    add_task(db, "p", "a", status="running")
    add_task(db, "p", "b", status="queued")
    db.commit()
    monkeypatch.setattr(message_signals, "get_all_effective_project_limits", lambda conn, sp: {"p": {"max_tasks": 1}})
    assert message_signals._limit_hit(db, home, 0.0) == 1


def test_two_way_inbox_acks_closed_mailbox_files(tmp_path: Path, monkeypatch) -> None:
    import json as _json

    home, db = _home(tmp_path, monkeypatch)
    box = tmp_path / "box"
    box.mkdir()
    f1, f2 = box / "a.md", box / "b.md"
    f1.write_text("x", encoding="utf-8")
    f2.write_text("y", encoding="utf-8")
    for mid, f in ((1, f1), (2, f2)):
        db.execute(
            "INSERT INTO messages (id, ts, last_ts, kind, severity, project, title, dedupe_key, deliveries)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (mid, "t", "t", "project.idle", "warn", "p", "t", f"k{mid}", _json.dumps({"inbox": f"written: {f}"})),
        )
    db.commit()
    f1.unlink()  # the project moved it to _done
    assert messages.reconcile_inbox_acks(db) == 1
    acked = {r[0]: r[1] for r in db.execute("SELECT id, acked_at FROM messages")}
    assert acked[1] is not None and acked[2] is None
