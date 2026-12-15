"""A file-watcher event re-reads only the projects whose queue dir changed; full syncs are the safety net."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from tqdaemon import daemon as D


def _proj(name: str, qdir: Path):
    return SimpleNamespace(name=name, queue_dir=qdir)


def test_changed_dirs_map_to_their_projects(tmp_path: Path) -> None:
    a, b = _proj("a", tmp_path / "a" / "q"), _proj("b", tmp_path / "b" / "q")
    cd = D.ChangedDirs()
    cd.add(str(tmp_path / "a" / "q" / "t1.yaml"))
    cd.add(str(tmp_path / "a" / "q" / "sub" / "t2.yaml"))
    got = D._projects_for_dirs({"a": a, "b": b}, cd.take())
    assert [p.name for p in got] == ["a"]
    assert cd.take() == set()


def test_a_change_outside_every_queue_dir_asks_for_a_full_sync(tmp_path: Path) -> None:
    a = _proj("a", tmp_path / "a" / "q")
    assert D._projects_for_dirs({"a": a}, {os.path.normcase(str(tmp_path / "elsewhere"))}) is None
    assert D._projects_for_dirs({"a": a}, {os.path.normcase(str(tmp_path / "a" / "qq"))}) is None  # prefix only


def test_partial_resync_syncs_only_the_changed_project(tmp_path: Path, monkeypatch) -> None:
    synced: list[str] = []
    monkeypatch.setattr(D, "_sync_project", lambda conn, p, home=None, **_k: synced.append(p.name))
    monkeypatch.setattr(D, "load_projects", lambda home: (_ for _ in ()).throw(AssertionError("no registry reload")))
    a, b = _proj("a", tmp_path / "a"), _proj("b", tmp_path / "b")
    cd = D.ChangedDirs()
    cd.add(str(tmp_path / "b" / "x.yaml"))
    env = SimpleNamespace(
        conn=None,
        home=tmp_path,
        sync_requested=SimpleNamespace(clear=lambda: None),
        changed_dirs=cd,
        on_registry_change=None,
    )
    st = SimpleNamespace(projects={"a": a, "b": b}, last_sync=0.0)
    D._resync(env, st, full=False)
    assert synced == ["b"] and st.last_sync == 0.0  # the full-sync clock is untouched


def test_full_sync_is_spread_over_ticks_by_budget(tmp_path: Path, monkeypatch) -> None:
    """A full pass syncs at least one project per call and stops at the budget; later ticks finish it."""
    synced: list[str] = []
    monkeypatch.setattr(D, "_sync_project", lambda conn, p, home=None, **_k: synced.append(p.name))
    projects = {n: _proj(n, tmp_path / n) for n in ("a", "b", "c")}
    env = SimpleNamespace(conn=None, home=tmp_path)
    st = SimpleNamespace(projects=projects, sync_pending=["a", "b", "c", "gone"])
    D._drain_sync(env, st, budget=0.0)
    assert synced == ["a"] and st.sync_pending == ["b", "c", "gone"]
    D._drain_sync(env, st, budget=60.0)
    assert synced == ["a", "b", "c"] and st.sync_pending == []  # a project removed meanwhile is skipped


def test_a_project_stopped_by_the_budget_resumes_first_next_tick(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[str, float | None]] = []

    def fake(conn, p, home=None, deadline=None):
        calls.append((p.name, deadline))
        return {"upserted": 1, "deleted": 0, "partial": len(calls) == 1}

    monkeypatch.setattr(D, "_sync_project", fake)
    projects = {n: _proj(n, tmp_path / n) for n in ("a", "b")}
    env = SimpleNamespace(conn=None, home=tmp_path)
    st = SimpleNamespace(projects=projects, sync_pending=["a", "b"])
    D._drain_sync(env, st, budget=60.0)
    assert [c[0] for c in calls] == ["a"] and st.sync_pending == ["a", "b"]
    assert calls[0][1] is not None  # the budget reaches the sync as a deadline
    D._drain_sync(env, st, budget=60.0)
    assert [c[0] for c in calls] == ["a", "a", "b"] and st.sync_pending == []


def test_a_changed_project_stopped_by_the_budget_is_finished_by_the_drain(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[str, float | None]] = []
    monkeypatch.setattr(
        D,
        "_sync_project",
        lambda conn, p, home=None, deadline=None: calls.append((p.name, deadline)) or {"partial": True},
    )
    a, b = _proj("a", tmp_path / "a"), _proj("b", tmp_path / "b")
    cd = D.ChangedDirs()
    cd.add(str(tmp_path / "b" / "x.yaml"))
    env = SimpleNamespace(
        conn=None,
        home=tmp_path,
        sync_requested=SimpleNamespace(clear=lambda: None),
        changed_dirs=cd,
        on_registry_change=None,
    )
    st = SimpleNamespace(projects={"a": a, "b": b}, last_sync=0.0, sync_pending=["a", "b"])
    D._resync(env, st, full=False)
    assert [c[0] for c in calls] == ["b"] and calls[0][1] is not None
    assert st.sync_pending == ["b", "a"]  # resumed first by the next tick's drain, and only once
