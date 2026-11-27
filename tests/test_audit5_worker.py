"""Audit round 5: worker startup regressions."""

from __future__ import annotations

import ast
import inspect
import textwrap

from tqdaemon import worker


def test_f367_run_worker_never_calls_its_own_parameters() -> None:
    """F-367: `auth_token()` inside run_worker called the str|None parameter -> TypeError at startup."""
    src = textwrap.dedent(inspect.getsource(worker.run_worker))
    fn = ast.parse(src).body[0]
    assert isinstance(fn, ast.FunctionDef)
    params = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
    called = {n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    # Callable parameters would be fine, but none of run_worker's are callables.
    assert not (params & called), f"run_worker calls its own parameter(s): {params & called}"


def test_f367_auth_token_getter_is_imported() -> None:
    from tqdaemon import worker_http

    assert worker._auth_token_get is worker_http.auth_token


def test_f392_command_syncs_deferred_while_tasks_run() -> None:
    """F-392: the sync/file_sync commands obey the same idle rule as the heartbeat path."""
    body = inspect.getsource(worker.Worker.dispatch_command)
    assert '("sync", "file_sync") and self.slot_count() > 0' in body
    assert 'resp.get("stop_requested")' not in inspect.getsource(worker.Worker)  # F-402: dead branch removed


def _bare_worker(tmp_path):
    w = worker.Worker.__new__(worker.Worker)
    w.home, w.master_url, w.worker_id, w.session_id = tmp_path, "http://m", "w1", "s1"
    w.slots_lock = __import__("threading").Lock()
    w.slots, w.draining, w._log_seqs = {}, False, {}
    return w


def test_worker_commands_drain_stop_and_defer_sync(tmp_path, monkeypatch) -> None:
    spawned = []
    monkeypatch.setattr(worker, "_spawn_sync", lambda kind, *a: spawned.append(kind))
    w = _bare_worker(tmp_path)
    ctrl = tmp_path / "ctl" / "control.json"
    w.slots[7] = worker._new_slot()
    w.slots[7]["control_file"][0] = ctrl
    w.dispatch_command({"type": "sync"})  # a task runs: deferred
    w.dispatch_command({"type": "stop_run_ids", "run_ids": ["7", "bad", 99], "kill_run_ids": [7]})
    assert w.slots[7]["stop_flag"][0] and w.slots[7]["kill_flag"][0]
    assert "suspend" in ctrl.read_text(encoding="utf-8")
    w.dispatch_command({"type": "drain"})
    assert w.draining
    assert spawned == []
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    assert w.step() is True  # still a slot: keep waiting
    w.slots.clear()
    w.dispatch_command({"type": "file_sync"})
    assert spawned == ["file_sync"]
    assert w.step() is False  # drained and idle: exit


def test_worker_finalize_drops_the_log_seq(tmp_path, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(worker, "finalize_run", lambda *a, **k: calls.append((a, k)))
    w = _bare_worker(tmp_path)
    w._log_seqs[3] = 10
    w.finalize(3, status="completed")
    assert 3 not in w._log_seqs
    assert calls[0][1]["extra"] == {"status": "completed", "session_id": "s1"}


def test_lease_fence_still_terminates_a_child_that_ignored_a_cooperative_stop(monkeypatch) -> None:
    """Review of the Worker class: a stop_flag set by a cooperative stop must not exempt the child from the fence."""
    import threading
    import time

    terminated: list = []
    monkeypatch.setattr(worker, "terminate_tree", lambda proc, background=True: terminated.append(proc))
    w = object.__new__(worker.Worker)
    w.slots_lock = threading.Lock()
    slot = worker._new_slot()
    slot["stop_flag"][0] = True  # cooperative stop requested, child still running
    slot["proc"][0] = "child"
    slot["lease_expires_at"][0] = time.monotonic() - 1  # lease already past
    w.slots = {1: slot}
    w._fence_slots(hb_ok=False)
    w._fence_slots(hb_ok=False)
    assert terminated == ["child"]  # fenced once, not re-terminated on the next heartbeat
