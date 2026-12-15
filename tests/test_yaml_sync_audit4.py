"""Audit round 4, Wave 2: yaml_sync correctness (F-308 .. F-313)."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from tqdaemon.config import DEFAULT_QUEUE_DIR, load_projects
from tqdaemon.db import open_db, set_config
from tqdaemon.yaml_sync import _FAILED_YAML, _sync_project, clear_yaml_mtime_cache


@pytest.fixture
def env(tmp_path: Path):
    home = tmp_path / "home"
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n", encoding="utf-8")
    db = open_db(home / "queue.db")
    clear_yaml_mtime_cache()
    _FAILED_YAML.clear()
    yield home, db, q, load_projects(home)["p"]
    db.close()


def _write(q: Path, name: str, task_id: str, extra: str = "") -> Path:
    p = q / name
    p.write_text(f"task_id: {task_id}\ncommand: python\n{extra}", encoding="utf-8")
    return p


def _status(db, tid: str) -> str:
    return db.execute("SELECT status FROM tasks WHERE project='p' AND task_id=?", (tid,)).fetchone()[0]


def test_database_error_is_not_an_invalid_yaml(env, monkeypatch, capsys) -> None:
    """F-309: 'database is locked' during the upsert must not pin the file as broken or send spec.invalid."""
    import tqdaemon.yaml_sync as ys

    home, db, q, proj = env
    f = _write(q, "t.yaml", "t")
    real = ys._upsert_task_no_commit
    calls = {"n": 0}

    def flaky(conn, task):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(conn, task)

    monkeypatch.setattr(ys, "_upsert_task_no_commit", flaky)
    _sync_project(db, proj, home=home)
    err = capsys.readouterr().err
    assert "database error while syncing t.yaml" in err and "failed to parse" not in err
    assert str(f) not in _FAILED_YAML
    assert db.execute("SELECT COUNT(*) FROM tasks WHERE block_reason LIKE 'invalid_yaml%'").fetchone()[0] == 0
    _sync_project(db, proj, home=home)  # retried on the next sync, not stuck
    assert _status(db, "t") == "queued"


def test_edit_made_while_running_is_applied_after_it_finishes(env) -> None:
    """F-308: the upsert skips a running row; the file must not be cached or the edit is lost for good."""
    home, db, q, proj = env
    f = _write(q, "t.yaml", "t", "args: [old]\n")
    _sync_project(db, proj, home=home)
    db.execute("UPDATE tasks SET status='running' WHERE project='p' AND task_id='t'")
    db.commit()
    before = f.stat().st_mtime_ns
    f.write_text("task_id: t\ncommand: python\nargs: [new]\n", encoding="utf-8")
    os.utime(f, ns=(before, before + 1_000_000_000))  # two quick writes can share a timestamp: the cache keys on it
    _sync_project(db, proj, home=home)  # running: edit cannot be applied yet
    assert "old" in db.execute("SELECT args FROM tasks WHERE task_id='t'").fetchone()[0]
    db.execute("UPDATE tasks SET status='completed' WHERE project='p' AND task_id='t'")
    db.commit()
    _sync_project(db, proj, home=home)  # no force, no touch: still picked up
    assert "new" in db.execute("SELECT args FROM tasks WHERE task_id='t'").fetchone()[0]


def test_cache_hit_disable_matches_full_parse(env) -> None:
    """F-311: with a warm cache, `enabled: false` in the YAML disables a queued row just like a full parse."""
    home, db, q, proj = env
    f = _write(q, "t.yaml", "t")
    _sync_project(db, proj, home=home)
    assert _status(db, "t") == "queued"
    db.execute("UPDATE tasks SET enabled = 0 WHERE task_id='t'")  # drift: row disabled, YAML still enabled
    db.commit()
    _sync_project(db, proj, home=home)  # cache hit, YAML enabled -> row re-enabled
    assert db.execute("SELECT enabled FROM tasks WHERE task_id='t'").fetchone()[0] == 1
    # now the YAML flips to disabled; rewrite with the same mtime so the cache-hit path is used
    st = f.stat()
    import os

    f.write_text("task_id: t\ncommand: python\nenabled: false\n", encoding="utf-8")
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    db.execute("UPDATE tasks SET enabled = 1 WHERE task_id='t'")
    db.commit()
    from tqdaemon import yaml_sync

    key = str(f)
    cached = yaml_sync._yaml_mtime_cache[key]
    yaml_sync._yaml_mtime_cache[key] = (*cached[:4], (0,))  # what a parse of enabled:false would have cached
    _sync_project(db, proj, home=home)
    row = db.execute("SELECT enabled, status FROM tasks WHERE task_id='t'").fetchone()
    assert (row[0], row[1]) == (0, "disabled")


def test_cleanup_rolls_back_a_partial_delete(env, monkeypatch) -> None:
    """F-312: if deleting a vanished task's runs fails, the task row must not be deleted by a later commit."""
    home, db, q, proj = env
    _write(q, "a.yaml", "a")
    _write(q, "b.yaml", "b")
    _sync_project(db, proj, home=home)
    db.execute("INSERT INTO runs (project, task_id, started_at, status, log_path) VALUES ('p','b','x','completed','l')")
    db.commit()
    (q / "b.yaml").unlink()
    real_conn = db

    class Wrap:
        def __getattr__(self, name):
            return getattr(real_conn, name)

        def execute(self, sql, *a):
            if sql.startswith("DELETE FROM runs"):
                raise sqlite3.OperationalError("disk I/O error")
            return real_conn.execute(sql, *a)

    _sync_project(Wrap(), proj, home=home)
    assert db.execute("SELECT COUNT(*) FROM tasks WHERE task_id='b'").fetchone()[0] == 1  # not half-deleted
    db.commit()
    assert db.execute("SELECT COUNT(*) FROM tasks WHERE task_id='b'").fetchone()[0] == 1


def test_failed_yaml_note_is_restored_and_entry_pruned(env) -> None:
    """F-313: a broken-then-unchanged file keeps its invalid_yaml note; a deleted one leaves no residue."""
    home, db, q, proj = env
    f = _write(q, "t.yaml", "t")
    _sync_project(db, proj, home=home)  # registered fine
    f.write_text("name: broken\ncommand: python\n", encoding="utf-8")  # no task_id -> fails
    import os

    os.utime(f, ns=(f.stat().st_atime_ns, f.stat().st_mtime_ns + 5_000_000_000))
    _sync_project(db, proj, home=home)
    note = db.execute("SELECT block_reason FROM tasks WHERE task_id='t'").fetchone()[0]
    assert note.startswith("invalid_yaml:")
    db.execute("UPDATE tasks SET block_reason = 'waiting for something' WHERE task_id='t'")  # scheduler overwrote it
    db.commit()
    _sync_project(db, proj, home=home)  # file unchanged -> still skipped, but the note comes back
    assert db.execute("SELECT block_reason FROM tasks WHERE task_id='t'").fetchone()[0].startswith("invalid_yaml:")
    assert str(f) in _FAILED_YAML
    f.unlink()
    _write(q, "other.yaml", "other")
    _sync_project(db, proj, home=home)
    assert str(f) not in _FAILED_YAML


def test_completed_tasks_do_not_fill_the_admission_cap(env) -> None:
    """F-310: enabled+completed rows used to count as newly admitted -> false 'cap reached' skips."""
    home, db, q, proj = env
    for i in range(3):
        _write(q, f"done{i}.yaml", f"done{i}")
    _sync_project(db, proj, home=home)
    db.execute("UPDATE tasks SET status='completed' WHERE project='p'")
    db.commit()
    set_config(db, "max_queued_tasks_per_project", 2)
    _write(q, "new.yaml", "fresh")
    _sync_project(db, proj, home=home, force=True)  # re-parse everything: completed rows are present but not admitted
    assert _status(db, "fresh") == "queued"
    assert {_status(db, f"done{i}") for i in range(3)} == {"completed"}


def test_sync_resolves_the_queue_dir_through_the_ttl_cache(env, monkeypatch) -> None:
    """F-349: resolve() on the queue dir stalled a tick for 133 s once; every sync pass must use the cached helper."""
    import tqdaemon.yaml_sync as ys

    home, db, q, proj = env
    _write(q, "t.yaml", "t")
    calls: list[str] = []
    real = ys._resolved
    monkeypatch.setattr(ys, "_resolved", lambda p: calls.append(p) or real(p))
    _sync_project(db, proj, home=home, force=True)
    assert str(proj.queue_dir) in calls
    assert calls.count(str(proj.queue_dir)) >= 1


def test_broken_dependency_check_uses_one_query_per_project_not_per_reference(env, monkeypatch) -> None:
    """F-348: 60 dependency references used to cost 60 SELECTs on every changed sync."""
    from tqdaemon import yaml_sync as ys

    home, db, q, proj = env
    _write(q, "root.yaml", "root")
    deps = ", ".join(f"d{i}" for i in range(60))
    _write(q, "child.yaml", "child", f"depends_on: [root, ghost, {deps}]\n")
    _sync_project(db, proj, home=home)
    selects: list[str] = []

    class Spy:
        def __getattr__(self, n):
            return getattr(db, n)

        def execute(self, sql, *a):
            if "FROM tasks WHERE project = ? AND task_id IN" in sql or "WHERE project = ? AND task_id = ?" in sql:
                selects.append(sql)
            return db.execute(sql, *a)

    ys._check_broken_deps(Spy(), home, "p")
    assert 1 <= len(selects) <= 2, selects
    msgs = db.execute("SELECT summary FROM messages WHERE kind='dep.broken'").fetchall()
    listed = msgs[0][0].split(", ") if msgs else []
    assert "ghost" in listed and "root" not in listed  # `root` exists; only unknown ids are reported


def test_sync_stays_split_into_small_stages() -> None:
    """The ~400-line single function was split into stages (state in `_Sync`); keep it that way."""
    import ast
    import inspect

    import tqdaemon.yaml_sync as ys

    tree = ast.parse(inspect.getsource(ys))
    sizes = {
        n.name: n.end_lineno - n.lineno + 1
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and (n.name.startswith("_sync") or n.name in _STAGES)
    }
    assert set(_STAGES) <= set(sizes), sorted(set(_STAGES) - set(sizes))
    assert sizes["_sync_project_unlocked"] <= 110, sizes["_sync_project_unlocked"]
    assert max(sizes[n] for n in _STAGES) <= 100, {n: sizes[n] for n in _STAGES}
    assert "noqa: C901" not in inspect.getsource(ys)  # no complexity waiver needed any more


_STAGES = (
    "_keep_registered", "_apply_cache_hit", "_skip_unchanged_failure", "_parse_and_upsert", "_note_db_error",
    "_note_invalid_file", "_sync_one_file", "_log_cap_summary", "_commit_batch", "_store_pending_cache",
    "_forget_gone_cache_entries", "_unregister_missing",
)  # fmt: skip


def test_a_deadline_reads_a_cold_folder_over_several_calls(env) -> None:
    """Past the deadline a pass keeps what it read and skips cleanup; repeated calls finish the folder."""
    home, db, q, project = env
    for i in range(5):
        _write(q, f"t{i}.yaml", f"t{i}")
    _sync_project(db, project, home=home)  # register all five
    (q / "t4.yaml").unlink()  # a real deletion, which only a finished pass may act on
    clear_yaml_mtime_cache()  # cold, as after a restart
    first = _sync_project(db, project, home=home, deadline=0.0)  # already passed: one file per call
    assert first == {"upserted": 1, "deleted": 0, "partial": True}
    assert _status(db, "t4") == "queued"  # no cleanup from an unfinished listing
    calls = 1
    while _sync_project(db, project, home=home, deadline=0.0).get("partial"):
        calls += 1
        assert calls < 10
    assert calls == 3  # each call gets one file further; the fourth reads the last file and finishes
    assert db.execute("SELECT 1 FROM tasks WHERE project='p' AND task_id='t4'").fetchone() is None


def test_a_deadline_still_finishes_when_no_file_is_ever_a_cache_hit(env, monkeypatch) -> None:
    """Files over the queued cap are re-read every pass; the saved position must still move forward."""
    import tqdaemon.yaml_sync as ys

    home, db, q, project = env
    for i in range(4):
        _write(q, f"t{i}.yaml", f"t{i}")
    monkeypatch.setattr(ys, "_store_pending_cache", lambda s: s.pending_cache.clear())  # nothing gets cached
    calls = 1
    while _sync_project(db, project, home=home, deadline=0.0).get("partial"):
        calls += 1
        assert calls < 10
    assert calls == 4
