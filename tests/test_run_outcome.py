"""How an ended run is recorded and announced: retry before "failed", the first stop reason wins, artifacts count."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.helpers.master_worker import http_request, make_handler_env
from tests.helpers.rows import add_run, add_task
from tqdaemon import daemon, finalize_hooks, notify, system_alerts
from tqdaemon import errors as tqerr
from tqdaemon.db import finalize_run_and_task, get_task, open_db
from tqdaemon.runner import ActiveRun

KEY = ("p", "t")


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "emit_task_notify", lambda *a, **k: calls.append(("notify", k["status"])))
    monkeypatch.setattr(system_alerts, "on_run_terminal", lambda *a, **k: calls.append(("alert", k["status"])))
    return calls


def _run(tmp_path: Path, exit_code: int, log: str = "", **task) -> tuple:
    db = open_db(tmp_path / "queue.db")
    add_task(db, *KEY, status="running", **task)
    run_id = add_run(db, *KEY, status="running")
    run = ActiveRun(
        conn=db, task_row=get_task(db, *KEY), log_dir=tmp_path, cwd=tmp_path, graceful_stop_sec=1,
        db_path=tmp_path / "queue.db",
    )  # fmt: skip
    run.run_id = run_id
    run.started_at = time.monotonic() - 11
    run._exit_code = exit_code
    run._log_path = tmp_path / "t.log"
    run._log_path.write_text(log, encoding="utf-8")
    run._done.set()
    return db, run


TRANSIENT_LOG = "requests.exceptions.ConnectionError: connection reset by peer\n"


def test_transient_failure_with_attempts_left_is_retried_not_reported(tmp_path: Path, seen: list) -> None:
    db, run = _run(tmp_path, 1, TRANSIENT_LOG, max_attempts=3, on_fail='["cleanup"]')
    add_task(db, "p", "cleanup", status="completed")
    daemon._collect_finished_runs(db, {KEY: run}, tmp_path)
    assert get_task(db, *KEY)["status"] == "queued"
    assert db.execute("SELECT status FROM runs").fetchone()[0] == "failed"
    assert seen == []
    assert get_task(db, "p", "cleanup")["status"] == "completed"  # on_fail did not fire
    assert db.execute("SELECT COUNT(*) FROM messages WHERE kind = 'task.retrying'").fetchone()[0] == 1


def test_last_transient_failure_is_reported_once(tmp_path: Path, seen: list) -> None:
    db, run = _run(tmp_path, 1, TRANSIENT_LOG, max_attempts=1, on_fail='["cleanup"]')
    add_task(db, "p", "cleanup", status="completed")
    daemon._collect_finished_runs(db, {KEY: run}, tmp_path)
    assert get_task(db, *KEY)["status"] == "failed"
    assert seen == [("notify", "failed"), ("alert", "failed")]
    assert get_task(db, "p", "cleanup")["status"] == "queued"


def test_requeue_is_in_the_finishing_transaction(tmp_path: Path) -> None:
    """A second connection never reads "failed" for a task that is retried (`tq wait` used to exit 1)."""
    db, _run_obj = _run(tmp_path, 1, max_attempts=3)
    other = open_db(tmp_path / "queue.db")
    during: list[str] = []

    def followup(conn) -> None:
        conn.execute("UPDATE tasks SET status = 'queued' WHERE task_id = 't'")
        during.append(other.execute("SELECT status FROM tasks WHERE task_id = 't'").fetchone()[0])

    assert finalize_run_and_task(db, _run_obj.run_id, *KEY, 1, "failed", followup=followup)
    assert during == ["running"]
    assert other.execute("SELECT status FROM tasks WHERE task_id = 't'").fetchone()[0] == "queued"


def test_failing_followup_keeps_the_finished_run(tmp_path: Path) -> None:
    db, run = _run(tmp_path, 1)

    def followup(conn) -> None:
        conn.execute("UPDATE tasks SET status = 'queued' WHERE task_id = 't'")
        raise RuntimeError("boom")

    assert finalize_run_and_task(db, run.run_id, *KEY, 1, "failed", followup=followup)
    assert get_task(db, *KEY)["status"] == "failed" and not db.in_transaction


@pytest.mark.parametrize("exit_code,status", [(75, "suspended"), (1, "interrupted")])
def test_user_stop_wins_over_a_cap_passed_during_its_grace(
    tmp_path: Path, seen: list, monkeypatch: pytest.MonkeyPatch, exit_code: int, status: str
) -> None:
    db, run = _run(
        tmp_path, exit_code, execution_semantics="idempotent", idempotent=1, auto_retry_on_cap=1,
        wall_clock_cap_sec=10, stop_requested=1,
    )  # fmt: skip
    stops: list[int] = []
    monkeypatch.setattr(run, "stop", lambda **_k: stops.append(1))
    daemon._enforce_stops_and_caps(db, {KEY: run}, tmp_path, 60)
    assert run.stop_reason == "stop_requested" and stops == []
    daemon._collect_finished_runs(db, {KEY: run}, tmp_path)
    row = db.execute("SELECT last_error_code, stopped_by FROM runs").fetchone()
    assert get_task(db, *KEY)["status"] == status
    assert row["last_error_code"] is None and row["stopped_by"] != "tq"


def test_user_stop_during_the_cap_grace_wins(tmp_path: Path, seen: list) -> None:
    from tqdaemon._db_tasks import request_stop_with_control

    db, run = _run(
        tmp_path, 75, execution_semantics="idempotent", idempotent=1, auto_retry_on_cap=1, wall_clock_cap_sec=10
    )
    daemon._enforce_stops_and_caps(db, {KEY: run}, tmp_path, 60)
    assert run.stop_reason == "wall_clock_cap"
    request_stop_with_control(db, tmp_path, *KEY, requested_by="me")
    daemon._enforce_stops_and_caps(db, {KEY: run}, tmp_path, 60)
    daemon._collect_finished_runs(db, {KEY: run}, tmp_path)
    assert get_task(db, *KEY)["status"] == "suspended"


def test_cap_alone_still_requeues(tmp_path: Path, seen: list) -> None:
    db, run = _run(
        tmp_path, 75, execution_semantics="idempotent", idempotent=1, auto_retry_on_cap=1, wall_clock_cap_sec=10
    )
    daemon._enforce_stops_and_caps(db, {KEY: run}, tmp_path, 60)
    daemon._collect_finished_runs(db, {KEY: run}, tmp_path)
    task = get_task(db, *KEY)
    assert task["status"] == "queued" and task["last_error_code"] == tqerr.RUN_CAP
    assert ("notify", "interrupted") not in seen


def test_missing_required_artifact_is_alerted_as_failure(tmp_path: Path, seen: list) -> None:
    db, run = _run(tmp_path, 0, artifacts='["out.bin"]', artifacts_required=1)
    daemon._collect_finished_runs(db, {KEY: run}, tmp_path)
    assert get_task(db, *KEY)["status"] == "failed"
    assert seen == [("notify", "failed"), ("alert", "failed")]


# --- remote finalize -------------------------------------------------------------------------------


def _remote(tmp_path: Path, **task):
    handler, db, _ = make_handler_env(tmp_path)
    add_task(db, *KEY, status="running", **task)
    run_id = add_run(db, *KEY, status="running", worker_id="w1", log_path=str(tmp_path / "r.log"))
    return handler, db, run_id


def _finalize(handler, run_id: int, **body) -> None:
    code, data = http_request(
        handler, "POST", "/api/worker/finalize", {"run_id": run_id, "worker_id": "w1", "exit_code": -9, **body}
    )
    assert code == 200 and data["ok"], data


def test_remote_operator_stop_reported_as_cap_is_not_retried(tmp_path: Path) -> None:
    handler, db, run_id = _remote(
        tmp_path, execution_semantics="idempotent", idempotent=1, auto_retry_on_cap=1, stop_requested=1
    )
    _finalize(handler, run_id, status="interrupted", stop_reason="wall_clock_cap")
    assert get_task(db, *KEY)["status"] == "interrupted"
    assert db.execute("SELECT last_error_code FROM runs").fetchone()[0] is None


def test_remote_cap_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hooks: list[bool] = []
    monkeypatch.setattr(finalize_hooks, "apply_finalize_wake_hooks", lambda *a, **k: hooks.append(k["requeued"]))
    handler, db, run_id = _remote(tmp_path, execution_semantics="idempotent", idempotent=1, auto_retry_on_cap=1)
    _finalize(handler, run_id, status="interrupted", stop_reason="wall_clock_cap")
    assert get_task(db, *KEY)["status"] == "queued" and hooks == [True]


def test_remote_missing_artifact_keeps_its_error_code(tmp_path: Path) -> None:
    handler, db, run_id = _remote(tmp_path)
    _finalize(handler, run_id, status="failed", exit_code=0, error_code=tqerr.RUN_ARTIFACTS_MISSING)
    assert get_task(db, *KEY)["last_error_code"] == tqerr.RUN_ARTIFACTS_MISSING


def test_worker_checks_required_artifacts(tmp_path: Path) -> None:
    import types

    from tqdaemon.worker_slot import WorkerSlot

    logs: list[str] = []
    slot = object.__new__(WorkerSlot)
    slot._log_chunk = lambda _rid, text: logs.append(text)
    project = types.SimpleNamespace(root=tmp_path / "proj")
    task = {"artifacts": '["out.bin"]', "artifacts_required": 1}
    assert slot._required_artifacts_missing(task, tmp_path, project, 1) and "out.bin" in logs[0]
    (tmp_path / "out.bin").write_text("x", encoding="utf-8")
    assert not slot._required_artifacts_missing(task, tmp_path, project, 1)
