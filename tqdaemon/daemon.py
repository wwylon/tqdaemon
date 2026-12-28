"""Queue daemon — always-running scheduler loop, all projects, one resource budget.

Start with: tq start
Or directly: python -m tqdaemon.daemon
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from tqdaemon import config as tqconfig
from tqdaemon import errors as tqerr
from tqdaemon import health_baseline, host_signals, sched_wake, steer_ops, stop_request, tick_profile, usage_forecast
from tqdaemon._cli_prune import thin_old_metric_curves
from tqdaemon._db_runs import finish_run, mark_stale_workers_offline, reclaim_expired_leases
from tqdaemon._db_tasks import get_task, transition_task
from tqdaemon._fmt import fmt_duration as _fmt_duration  # H1: shared helper
from tqdaemon._time import (
    _now,
    _ts,
)
from tqdaemon.adopt import AdoptedProc
from tqdaemon.config import Project, load_projects
from tqdaemon.config import cfg_bool as _cfg_bool
from tqdaemon.config import replace_registry as _replace_registry
from tqdaemon.cron import check_cron_schedule as _check_cron_schedule
from tqdaemon.db import (
    DAEMON_EVENT_CLEAN_SHUTDOWN,
    DAEMON_EVENT_DIRTY_RESTART,
    DAEMON_EVENT_ORPHAN_REQUEUE,
    DAEMON_EVENT_START,
    get_config,
    insert_daemon_event,
    new_master_instance_id,
    open_db,
    prune_daemon_events,
    record_resource_sample,
    release_master_lease,
    request_stop,
    set_config,
    set_master_instance_id,
)
from tqdaemon.exit_log import run_and_exit, run_logged
from tqdaemon.fencing import may_restart_locally
from tqdaemon.gpu_lock import holders_from_active_runs, sync_from_holders
from tqdaemon.lease import (  # noqa: F401  (re-exported for callers/tests)
    MasterLease,
    MasterLeaseLockTimeout,
    _acquire_master_lease,
    _cas_master_lease,
    _start_lease_renew_thread,
)
from tqdaemon.messages import emit as emit_message
from tqdaemon.models import (
    EXIT_SUSPENDED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_QUEUED,
    STATUS_STOPPED,
    STATUS_SUSPENDED,
    task_key,
)
from tqdaemon.platform_proc import raise_daemon_priority
from tqdaemon.power import HostSleepState as _HostSleepState
from tqdaemon.power import host_ending
from tqdaemon.power import power_listener_main as _power_listener_main
from tqdaemon.preempt import candidates as preempt_candidates
from tqdaemon.preempt import log_dry_run as preempt_dry_run
from tqdaemon.resources import detect_system, gpu_refresh_interval
from tqdaemon.rows import has_col, row_resources, row_value
from tqdaemon.run_outcome import followup_for
from tqdaemon.runner import ActiveRun, build_process_children_map
from tqdaemon.sampler import RunSampler
from tqdaemon.scheduler import _note_block
from tqdaemon.session_env import drop_agent_session_env
from tqdaemon.stall import stalled
from tqdaemon.web import start_web_server

# YAML cache + queue-definition sync live in yaml_sync; re-exported for existing callers.
from tqdaemon.yaml_sync import (  # noqa: F401
    _YAML_CACHE_MAX,
    YAML_PARSER_GEN,
    _sync_project,
    _yaml_mtime_cache,
    clear_yaml_mtime_cache,
    iter_queue_files,
)

RunKey = tuple[str, str]
_log = logging.getLogger(__name__)


HEARTBEAT_LOG_SEC = 300.0


def is_negative_exit(row, code: int | None) -> bool:
    """True when ``code`` is in the task's ``negative_exit_codes``."""
    if row is None or code in (None, 0):
        return False
    try:
        raw = row["negative_exit_codes"] if has_col(row, "negative_exit_codes") else "[]"
        return int(code) in {int(c) for c in json.loads(raw or "[]")}
    except (TypeError, ValueError, KeyError, IndexError):
        return False


def _control_requester(home: Path, project: str, task_id: str) -> str | None:
    """`requested_by` from the task's control file, if the stop request recorded one."""
    try:
        from tqdaemon.config import control_path

        data = json.loads(control_path(home, project, task_id).read_text(encoding="utf-8") or "{}")
        val = data.get("requested_by") if isinstance(data, dict) else None
        return str(val) if val else None
    except (OSError, ValueError, TypeError):
        return None


DAEMON_LOG_MAX_BYTES = 50 * 1024 * 1024


_ROTATE_LOG_LOCK = threading.Lock()


def rotate_own_log(home: Path, max_bytes: int = DAEMON_LOG_MAX_BYTES) -> bool:
    """Keep daemon.log bounded while the daemon runs: copy it to daemon.log.1, then truncate it.

    The daemon's stdout/stderr are that file (opened in append mode by `tq start`), so it cannot be
    renamed on Windows; truncating the open descriptor works and later writes start at offset 0.
    Returns True when it rotated. Only acts when stdout really is home/daemon.log.
    """
    import shutil

    path = Path(home) / "daemon.log"
    try:
        st = path.stat()
        if st.st_size <= max_bytes:
            return False
        out = os.fstat(sys.stdout.fileno())
        if (out.st_dev, out.st_ino) != (st.st_dev, st.st_ino):
            return False
        # F-429: hold the lock across flush+copy+truncate so a concurrent print cannot
        # land between copy and truncate (those bytes would be lost).
        with _ROTATE_LOG_LOCK:
            sys.stdout.flush()
            sys.stderr.flush()
            shutil.copyfile(path, path.with_name("daemon.log.1"))
            # The inherited handle is not in append mode on Windows: seek back too, or the next
            # write lands at the old offset and leaves a zero-filled gap.
            os.ftruncate(sys.stdout.fileno(), 0)
            os.lseek(sys.stdout.fileno(), 0, os.SEEK_SET)
            try:
                err = os.fstat(sys.stderr.fileno())
                if (err.st_dev, err.st_ino) == (st.st_dev, st.st_ino):
                    os.ftruncate(sys.stderr.fileno(), 0)
                    os.lseek(sys.stderr.fileno(), 0, os.SEEK_SET)
            except (OSError, ValueError):
                pass
            print(f"[queue] {_ts()} daemon.log rotated ({st.st_size / 1024**2:.0f} MiB -> daemon.log.1)", flush=True)
        return True
    except (OSError, ValueError, AttributeError):
        return False


# F-208: pure helpers live in daemon_clock (re-exported for existing imports/tests).
from tqdaemon.daemon_clock import clock_jump_threshold, is_clock_jump
from tqdaemon.lifecycle import (  # noqa: F401 - re-exported for existing callers
    BootClass,
    _count_recent_clock_jump_runs,
    adopt_live_runs,
    classify_daemon_boot,
    requeue_killed_outside,
    requeue_orphaned_running,
)
from tqdaemon.pressure import (  # noqa: F401 - re-exported for existing callers
    RAM_PRESSURE,
    VRAM_PRESSURE,
    PressureSpec,
    _enforce_hard_pressure,
    _pressure_limits,
    _pressure_used,
    _split_dying,
    _stop_pressure_victims,
)


def _evict_one_suspend(
    conn: sqlite3.Connection,
    home: Path,
    active_runs: dict,
    keys: list,
    label: str,
    reason: str = "evicted",
) -> None:
    """Cooperatively suspend the cheapest-to-restart task from *keys*.

    D7: previously this picked purely on lowest priority, ignoring whether the
    task could be restarted at all.
    """
    from tqdaemon.db import request_stop
    from tqdaemon.victim import pick_victim as _pick

    # F-422: skip keys already draining (stop_reason / stop_requested) — same idea as scavenger.
    candidates: list[tuple] = []
    for k in keys:
        run = active_runs.get(k)
        if run is None:
            continue
        if getattr(run, "stop_reason", None):
            continue
        candidates.append((k, run))
    if candidates:
        flagged = {
            (r["project"], r["task_id"])
            for r in _rows_for_keys(conn, "project, task_id, stop_requested", [c[0] for c in candidates])
            if int(r["stop_requested"] or 0)
        }
        candidates = [c for c in candidates if c[0] not in flagged]
    evict_key, scored = _pick(conn, candidates, resource="ram")
    if evict_key is None:
        return
    runner_up = f"; runner-up {task_key(*scored[1][0])} score={scored[1][1]:.2f}" if len(scored) > 1 else ""
    print(
        f"[queue] {_ts()} {label}: suspending {task_key(*evict_key)} (score={scored[0][1]:.2f}{runner_up})",
        flush=True,
    )
    request_stop(conn, *evict_key)
    run = active_runs.get(evict_key)
    if run:
        run.stop_reason = reason
        run.request_cooperative_suspend(home)


def _preempt_for_priority(conn: sqlite3.Connection, home: Path, active_runs: dict, st: Any, cfg: dict) -> bool:
    """Pause one ``preemptible`` run for a waiting task 10+ priority points higher (plan/priority_preemption.md).

    ``preempt_enabled=0``: only log each pair once (dry run). Otherwise one pause per ``preempt_cooldown_sec``,
    none while an earlier victim is still stopping. True when a run was asked to suspend.
    """
    mono = time.monotonic()
    enabled = int(cfg.get("preempt_enabled", 0) or 0) == 1
    cooldown = float(cfg.get("preempt_cooldown_sec", 60)) if enabled else 60.0
    if mono - st.preempt_at < cooldown:
        return False
    st.preempt_at = mono
    if not enabled:
        for line in preempt_dry_run(conn, st.preempt_seen):
            print(f"[queue] {_ts()} {line}", flush=True)
        return False
    if any(getattr(r, "stop_reason", None) == "priority_preempt" for r in active_runs.values()):
        return False
    pair = next((p for p in preempt_candidates(conn) if tuple(p.victim.split("/", 1)) in active_runs), None)
    if pair is None:
        return False
    key = tuple(pair.victim.split("/", 1))
    print(f"[queue] {_ts()} preempt: suspending {pair.describe()}", flush=True)
    request_stop(conn, *key)
    run = active_runs[key]
    run.stop_reason = "priority_preempt"
    wait = float(cfg.get("preempt_checkpoint_wait_sec", 900)) if pair.mode == "at_checkpoint" else None
    run.request_cooperative_suspend(home, checkpoint_wait_sec=wait)
    ckpt = (
        f"Its last checkpoint was {pair.checkpoint_age_sec / 60:.0f} min ago."
        if pair.checkpoint_age_sec is not None
        else "It never reported a checkpoint, so work since its start may be redone."
    )
    emit_message(
        home, "task.preempted", key[0], task_id=key[1], run_id=pair.victim_run_id,
        title=f"{key[1]} paused for {pair.contender} (priority {pair.contender_priority})",
        summary=f"asked to save and exit after {pair.elapsed_sec / 60:.0f} min; it resumes with resume_args "
        "once there is room again",
        body=f"{ckpt} Pausing is opt-in (`preemptible: true`); see docs/scheduler.md.",
        dedupe_key=f"task.preempted:{pair.victim_run_id}", conn=conn,
    )  # fmt: skip
    return True


def _preempt_scavenger(
    conn: sqlite3.Connection,
    home: Path,
    active_runs: dict,
    state: dict,
    cfg: dict,
    now: float,
) -> bool:
    """T-204: cooperatively suspend one running scavenger when other work is capacity-blocked.

    Contention is read from the block reasons the previous admit pass recorded.
    Own-project caps (``project max_tasks``) are ignored: freeing a scavenger
    slot of another project would not help. One preemption per cooldown window,
    and none while a previous victim is still stopping.
    """
    scavs = [k for k, r in active_runs.items() if r.task_row["task_class"] == "scavenger"] if active_runs else []
    if not scavs:
        return False
    cooldown = float(cfg.get("scavenger_preempt_cooldown_sec", 60))
    if now - float(state.get("at", 0.0)) < cooldown:
        return False

    # F-404: one query for every running scavenger (was one SELECT each per tick).
    if any(int(r["stop_requested"] or 0) for r in _rows_for_keys(conn, "stop_requested", scavs)):
        return False
    contender = conn.execute(
        "SELECT project, task_id FROM tasks WHERE status IN ('queued','stopped') "
        "AND enabled = 1 AND task_class != 'scavenger' AND last_error_code = ? "
        "AND COALESCE(block_reason,'') NOT LIKE 'project %' LIMIT 1",
        (tqerr.BLOCK_RESOURCES,),
    ).fetchone()
    if contender is None:
        return False
    _evict_one_suspend(
        conn,
        home,
        active_runs,
        scavs,
        f"scavenger preempt (capacity wanted by {contender['project']}/{contender['task_id']})",
        reason="scavenger_preempt",
    )
    state["at"] = now
    return True


def _release_hung_remote(
    conn: sqlite3.Connection, row: Any, *, run_status: str, task_status: str, now_iso: str
) -> None:
    """Finish a hung remote run and move its task to *task_status*, atomically (I-17).

    ds2 §1.5: a savepoint, so a partial failure cannot leave ``stop_requested=1`` with the
    task still 'running'. ``stop_requested`` is raised first (the live worker is told to stop
    via heartbeat) and cleared in the final update. The caller commits.
    """
    key = (row["project"], row["task_id"])
    conn.execute("SAVEPOINT hung_release")
    try:
        conn.execute(
            "UPDATE tasks SET stop_requested = 1, updated_at = ? WHERE project = ? AND task_id = ? AND status = 'running'",
            (now_iso, *key),
        )
        finish_run(
            conn, row["run_id"], -1, run_status, last_error_code=tqerr.INFRA_HUNG, only_if_running=True, commit=False
        )
        transition_task(
            conn,
            *key,
            to=task_status,
            from_="running",
            now=now_iso,
            last_error_code=tqerr.INFRA_HUNG,
            block_reason=None,
            stop_requested=0,
        )
        conn.execute("RELEASE hung_release")
    except Exception:
        conn.execute("ROLLBACK TO hung_release")
        conn.execute("RELEASE hung_release")
        raise


def _detect_hung_remote(
    conn: sqlite3.Connection,
    cfg: dict,
    hung_state: dict,
    tick_sec: float = 0.0,
    home: Path | None = None,
) -> None:
    """I-17: Detect remote tasks with no stdout/progress for K ticks; re-queue idempotent ones.

    With *tick_sec* > 0 a "tick" must also be K * tick_sec of wall-clock: extra
    fast-reap passes call this more often than the scheduler interval and would
    otherwise burn the budget early.
    """
    global_hung_k = int(cfg.get("hung_task_k", 5))
    if global_hung_k == 0:
        return
    try:
        remote_running = conn.execute(
            "SELECT t.project, t.task_id, t.idempotent, t.execution_semantics, t.hung_task_k, "
            "  r.run_id, r.last_log_line, r.progress_pct, r.worker_id "
            "FROM tasks t "
            "JOIN runs r ON r.project = t.project AND r.task_id = t.task_id "
            "  AND r.status = 'running' AND r.worker_id IS NOT NULL "
            "JOIN workers w ON w.worker_id = r.worker_id AND w.status = 'online' "
            "WHERE t.status = 'running'"
        ).fetchall()
        live_keys: set[tuple] = set()
        now_iso = _now()
        now_mono = time.monotonic()
        from tqdaemon.fencing import (
            lost_attempt_task_status,
            may_auto_requeue,
            resolve_execution_semantics,
        )

        for row in remote_running:
            k = (row["project"], row["task_id"], row["run_id"])
            live_keys.add(k)
            prev = hung_state.get(k, (None, None, 0, now_mono))
            prev_log, prev_pct, count = prev[0], prev[1], prev[2]
            since = prev[3] if len(prev) > 3 else now_mono
            curr_log = row["last_log_line"]
            curr_pct = row["progress_pct"]
            if curr_log == prev_log and curr_pct == prev_pct:
                count += 1
                if tick_sec > 0:
                    count = min(count, int((now_mono - since) // tick_sec))
            else:
                count = 0
                since = now_mono
            hung_state[k] = (curr_log, curr_pct, count, since)
            # S8: per-task override; None falls back to global
            hung_k = int(row["hung_task_k"]) if row["hung_task_k"] is not None else global_hung_k
            if count < hung_k:
                continue
            raw_sem = ""
            if has_col(row, "execution_semantics"):
                raw_sem = row["execution_semantics"] or ""
            semantics = resolve_execution_semantics(raw_sem, idempotent=bool(int(row["idempotent"] or 0)))
            if not may_auto_requeue(semantics):
                # F-019 / R-011: non-requeueable hung tasks can't be auto-reassigned;
                # after 3×hung_k ticks escalate to unknown (operator decides).
                if count >= hung_k * 3:
                    dest = lost_attempt_task_status(semantics)
                    _release_hung_remote(conn, row, run_status="failed", task_status=dest, now_iso=now_iso)
                    conn.commit()
                    print(
                        f"[queue] {_ts()} hung {semantics} task "
                        f"{task_key(row['project'], row['task_id'])} "
                        f"({count} ticks no progress) → {dest}",
                        flush=True,
                    )
                elif count == hung_k and home is not None:
                    # F-391: block_reason only lands on waiting rows (F-328), so the old hint on this *running*
                    # task was a no-op that still committed every tick. Tell the project once per run instead.
                    from tqdaemon.messages import emit

                    emit(
                        home,
                        "task.hung",
                        row["project"],
                        task_id=row["task_id"],
                        run_id=int(row["run_id"]),
                        summary=f"no progress for {count} ticks on worker {row['worker_id']} ({tqerr.INFRA_HUNG})",
                        body="Set `idempotent: true` or `execution_semantics: idempotent` in the YAML to let tqdaemon "
                        "re-queue hung remote runs automatically; otherwise stop it or wait.",
                        dedupe_key=f"task.hung:{row['task_id']}:{row['run_id']}",
                    )
                continue
            print(
                f"[queue] {_ts()} hung remote task "
                f"{task_key(row['project'], row['task_id'])} "
                f"({count} ticks no progress on worker {row['worker_id']}) "
                f"→ re-queuing (idempotent)",
                flush=True,
            )
            # The heartbeat fences the old worker (run no longer 'running'); F-008: the task
            # is re-queued with stop_requested cleared so the new attempt is not stopped.
            _release_hung_remote(conn, row, run_status="interrupted", task_status="queued", now_iso=now_iso)
            conn.commit()
            hung_state.pop(k, None)
        # Evict state for tasks no longer in the remote running set
        for k in list(hung_state.keys()):
            if k not in live_keys:
                hung_state.pop(k)
    except Exception as exc:
        # F-096: re-raise so the outer daemon tick handler can rollback the connection.
        # A swallowed exception here can leave a savepoint's partial DB writes committed.
        print(f"[queue] {_ts()} warn: hung-task check failed: {exc}", file=sys.stderr, flush=True)
        raise


from tqdaemon.stop_reasons import FORCED_STOP_REASONS as _FORCED_STOP_REASONS
from tqdaemon.stop_reasons import LIMIT_STOP_REASONS, PRESSURE_STOP_REASONS, stopped_by_for


def _recover_after_tick_failure(conn, active_runs: dict, home: Path | None, frozen_alerted=None) -> None:
    """Roll back a failed tick and still reap finished runs.

    A phase that raises before ``_collect_finished_runs`` would otherwise leave finished
    runs unreaped (and hard-pressure stops skipped) every tick for as long as it keeps failing.
    """
    try:
        conn.rollback()
    except sqlite3.Error:
        pass
    try:
        _collect_finished_runs(conn, active_runs, home, frozen_alerted=frozen_alerted)
    except Exception as exc:  # noqa: BLE001 - the reap after a tick failure must not raise again
        print(f"[queue] {_ts()} warn: post-failure reap failed: {exc}", file=sys.stderr)


def decide_terminal_status(
    code: int,
    stop_reason: str | None,
    *,
    reader_crashed: bool,
    stop_requested: bool,
    negative_exit: bool,
) -> tuple[str, str | None, str | None]:
    """(status, last_error_code, stopped_by) for a local run that has exited.

    Pure: branch order is the policy, so keep it when adding cases.
    """
    err_code: str | None = None
    if stop_reason == "deps_invalidated":
        # Cooperative suspend (75) or SIGTERM must not look like a clean
        # suspend/complete — peer work was invalidated mid-run.
        status = STATUS_STOPPED
        err_code = tqerr.STOP_DEPS
    elif stop_reason == "priority_preempt" and code != 0:
        # Same as a scavenger: exit 75 lands ``stopped`` so it restarts with resume_args once there is room.
        status = STATUS_STOPPED
        err_code = tqerr.STOP_PREEMPT
    elif stop_reason == "scavenger_preempt" and code != 0:
        # Exit 75 (cooperative suspend) must not become ``suspended``:
        # that is not auto-restarted; ``stopped`` is, once capacity is idle.
        status = STATUS_STOPPED
        err_code = tqerr.STOP_SCAVENGER
    elif (
        reader_crashed
        and (code in (0, -1) or negative_exit)
        and stop_reason not in _FORCED_STOP_REASONS | LIMIT_STOP_REASONS
    ):
        # A crashed reader means we never saw the run finish: never "completed".
        # F-237: that includes a declared negative exit — on Windows the reader's own
        # terminate() exits 1, which a task may list in negative_exit_codes.
        status = STATUS_FAILED
        err_code = tqerr.RUN_NONZERO
    elif stop_reason in PRESSURE_STOP_REASONS:
        # F-192 / F-219: a pressure victim always lands auto-restartable (stopped),
        # whatever it exited with — including 0 after a graceful handler and 75
        # after a checkpoint. ``suspended`` / ``interrupted`` would need an operator.
        status = STATUS_STOPPED
        err_code = tqerr.STOP_VRAM if stop_reason == "vram_hard" else tqerr.STOP_RAM
    elif stop_reason in LIMIT_STOP_REASONS:
        # A lowered running-task limit only makes room: auto-restartable whatever the exit
        # (0 after a graceful handler, 75 after a checkpoint, or killed after the grace).
        status = STATUS_STOPPED
        err_code = tqerr.STOP_LIMIT
    elif stop_reason == "wall_clock_cap":
        # F-219: before EXIT_SUSPENDED — the exit-75 checkpoint window exists so that
        # auto_retry_on_cap can re-queue (F-087); ``suspended`` skipped that retry.
        status = STATUS_INTERRUPTED
        err_code = tqerr.RUN_CAP
    elif code == 0 and stop_reason in _FORCED_STOP_REASONS:
        # tq forced a stop (frozen, evicted, ...): exit 0 after a cooperative
        # suspend is not a finished run; dependents must not be released.
        status = STATUS_INTERRUPTED
    elif code == 0:
        status = STATUS_COMPLETED
    elif code == EXIT_SUSPENDED:
        status = STATUS_SUSPENDED
    elif stop_reason == "stalled":
        status = STATUS_INTERRUPTED
        err_code = tqerr.RUN_STALLED
    elif stop_reason in ("frozen", "frozen_restart"):
        status = STATUS_INTERRUPTED
        err_code = tqerr.RUN_FROZEN
    elif stop_reason == "host_shutdown":
        # Windows ended it while closing the session: not the task's fault, the owner restarts it.
        status = STATUS_INTERRUPTED
        err_code = tqerr.RUN_KILLED_OUTSIDE
    elif stop_reason == "killed":
        status = STATUS_INTERRUPTED
        err_code = tqerr.STOP_KILLED
    elif stop_requested:
        status = STATUS_INTERRUPTED
    elif negative_exit:
        # "Ran fine, the answer is no": completed (dependents run), marked tq.run.negative.
        status = STATUS_COMPLETED
        err_code = tqerr.RUN_NEGATIVE
    else:
        status = STATUS_FAILED
        err_code = tqerr.RUN_NONZERO
    stopped_by = None
    if status in (STATUS_INTERRUPTED, STATUS_STOPPED):
        stopped_by = stopped_by_for(stop_reason) or ("user" if stop_requested else None)
    return status, err_code, stopped_by


def _collect_finished_runs(
    conn,
    active_runs: dict,
    home: Path | None = None,
    *,
    frozen_alerted: set[int] | None = None,
) -> None:
    """Reap finished local runs; mutates active_runs."""
    for key, run in list(active_runs.items()):
        if run.poll():
            code = run._exit_code if run._exit_code is not None else -1
            row = get_task(conn, *key)
            if not run.stop_reason or run.stop_reason == "stop_requested":
                try:
                    _sr = (
                        conn.execute(
                            "SELECT stop_reason FROM runs WHERE run_id = ?",
                            (run.run_id,),
                        ).fetchone()
                        if run.run_id
                        else None
                    )
                    if _sr and _sr["stop_reason"]:
                        run.stop_reason = _sr["stop_reason"]
                except sqlite3.Error:
                    pass
            if host_ending.saw_exit(code, run.elapsed_sec()) and not run.stop_reason:
                run.stop_reason = "host_shutdown"
            status, err_code, _stopped_by = decide_terminal_status(
                code,
                run.stop_reason,
                reader_crashed=bool(getattr(run, "reader_crashed", False)),
                stop_requested=bool(row and row["stop_requested"]),
                negative_exit=is_negative_exit(row, code),
            )
            restartable = may_restart_locally(row)
            if status == STATUS_STOPPED and not restartable:
                status = STATUS_INTERRUPTED  # "stopped" restarts by itself; at_most_once must wait for the operator
            followup = None
            if restartable:
                followup = followup_for(
                    key[0],
                    key[1],
                    status=status,
                    error_code=err_code,
                    stop_reason=run.stop_reason,
                    exit_code=code,
                    log_path=getattr(run, "_log_path", None) or getattr(run, "log_path", None),
                )
            try:
                outcome = run.finalize(status, last_error_code=err_code, stopped_by=_stopped_by, followup=followup)
            except Exception as _fe:  # noqa: BLE001 - any finalize error defers to the next tick (F-097)
                # F-097: DB lock or transient error; leave run in active_runs so the
                # next tick retries finalize rather than double-finalizing with stale state.
                print(f"[queue] {_ts()} warn: finalize {task_key(*key)} deferred: {_fe}", flush=True)
                continue
            # Finalized: drop it now so a later DB error in the follow-ups below can
            # not leave it in active_runs and get it finalized (and alerted) twice.
            del active_runs[key]
            if outcome is not None:  # a missing required artifact turns "completed" into "failed"
                status, err_code = outcome.status, outcome.error_code
            requeued = followup is not None and followup.requeued
            # F-241: drop this run from the host GPU lock (file gone when last GPU ends).
            if home is not None:
                try:
                    from tqdaemon.gpu_lock import release as _gpu_lock_release
                    from tqdaemon.resources import task_requires_gpu as _task_requires_gpu

                    _res = run.task_row["resources"] if getattr(run, "task_row", None) is not None else None
                    if _task_requires_gpu(_res):
                        _gpu_lock_release(
                            home,
                            project=key[0],
                            task_id=key[1],
                            run_id=int(run.run_id or 0),
                        )
                except Exception:  # noqa: BLE001 - lock file is advisory
                    _log.debug("gpu.lock release failed", exc_info=True)
            if not (requeued and status == STATUS_FAILED):  # tq retries it: not a failure yet
                try:
                    from tqdaemon.system_alerts import on_run_terminal

                    on_run_terminal(
                        conn,
                        home,
                        project=key[0],
                        task_id=key[1],
                        status=status,
                        run_id=run.run_id,
                        last_error_code=err_code,
                        stopped_by=_stopped_by,
                        stop_reason=run.stop_reason,
                        exit_code=code,
                        elapsed_sec=run.elapsed_sec(),
                    )
                except Exception:  # noqa: BLE001 - alert hook must not block finalize
                    _log.debug("finish hook failed", exc_info=True)
            if run.run_id is not None and frozen_alerted is not None:
                frozen_alerted.discard(int(run.run_id))
            if requeued:
                status = STATUS_QUEUED
            emoji = (
                "OK"
                if status == STATUS_COMPLETED
                else ("--" if status in (STATUS_INTERRUPTED, STATUS_STOPPED) else "!!")
            )
            code_tag = f" [{err_code}]" if err_code else ""
            print(
                f"[queue] {_ts()} {emoji} {task_key(*key)} -> {status} "
                f"(exit {code}, {_fmt_duration(run.elapsed_sec())}){code_tag}",
                flush=True,
            )


_cpu_gate_log: dict[str, Any] = {"blocked": False, "at": float("-inf")}


def _run_local_admission(
    conn,
    home: Path,
    projects: dict,
    active_runs: dict,
    system_info: dict,
    cfg: dict,
    graceful_stop: float,
    shutdown: bool,
    *,
    now: float,
    admit_frozen_until: float,
    cooldown_logged: bool,
    reservation_state: dict,
    cpu_ema: float,
) -> bool:
    """Run local admission if gates allow. Returns updated cooldown_logged."""
    if host_ending.active():
        if not cooldown_logged:
            print(f"[queue] {_ts()} Windows is shutting down: no new tasks start", flush=True)
        return True
    _cooldown = now < admit_frozen_until
    _cooldown_reason = ""
    _drain = bool(int(cfg.get("admission_drain", 0) or 0))
    if _drain:
        # `tq drain on`: finish what runs, start nothing new (UI-forced starts still go through).
        _cooldown = True
        _cooldown_reason = "admission drained: no new tasks start (tq drain off to resume)"
        if not cooldown_logged:
            print(f"[queue] {_ts()} {_cooldown_reason}", flush=True)
            cooldown_logged = True
    elif _cooldown:
        _cooldown_reason = f"admission frozen for {admit_frozen_until - now:.0f}s after resource-pressure stop"
        if not cooldown_logged:
            print(f"[queue] {_ts()} {_cooldown_reason}", flush=True)
            cooldown_logged = True
    else:
        cooldown_logged = False
    _cpu_total = float(system_info.get("cpu_total_cores", 1))
    _cpu_limit_cores = _cpu_total * float(cfg.get("cpu_limit_pct", 50)) / 100.0
    _cpu_blocked = cpu_ema > _cpu_limit_cores
    _cpu_reason = ""
    if _cpu_blocked:
        _cpu_reason = f"admission skipped (CPU): live load {cpu_ema:.1f} cores > limit {_cpu_limit_cores:.1f}"
        # F-224: log when the gate closes, then at most every HEARTBEAT_LOG_SEC (was every tick).
        if now - _cpu_gate_log["at"] >= HEARTBEAT_LOG_SEC or not _cpu_gate_log["blocked"]:
            print(f"[queue] {_ts()} {_cpu_reason}", flush=True)
            _cpu_gate_log["at"] = now
    elif _cpu_gate_log["blocked"]:
        print(f"[queue] {_ts()} admission resumed (CPU): live load {cpu_ema:.1f} cores", flush=True)
    _cpu_gate_log["blocked"] = _cpu_blocked
    from tqdaemon.leases import process_leases
    from tqdaemon.scheduler import _local_admit_queued

    process_leases(conn, system_info, cfg, active_runs)  # T-208: leases first, they are interactive
    _local_admit_queued(
        conn,
        home,
        projects,
        active_runs,
        system_info,
        cfg,
        graceful_stop,
        shutdown,
        reservation_state=reservation_state,
        host_cpu_blocked=_cpu_blocked,
        host_cpu_reason=_cpu_reason,
        admit_frozen=_cooldown,
        admit_frozen_reason=_cooldown_reason,
    )
    return cooldown_logged


def _fast_reap_and_admit(
    conn,
    home: Path,
    projects: dict,
    active_runs: dict,
    system_info: dict,
    cfg: dict,
    graceful_stop: float,
    shutdown: bool,
    *,
    admit_frozen_until: float,
    cooldown_logged: bool,
    reservation_state: dict,
    cpu_ema: float,
    frozen_alerted: set[int] | None = None,
) -> bool:
    """Minimal tick when a local run finishes: reap then admit."""
    _collect_finished_runs(conn, active_runs, home, frozen_alerted=frozen_alerted)
    return _run_local_admission(
        conn,
        home,
        projects,
        active_runs,
        system_info,
        cfg,
        graceful_stop,
        shutdown,
        now=time.monotonic(),
        admit_frozen_until=admit_frozen_until,
        cooldown_logged=cooldown_logged,
        reservation_state=reservation_state,
        cpu_ema=cpu_ema,
    )


_USAGE_FLUSH_SEC = 600.0


_SNAPSHOT_FIELDS = ("cpu_seconds", "gpu_seconds", "gpu_busy_seconds", "run_seconds", "gpu_run_seconds")


class _UsageAccumulator:
    """R9/R10: decayed per-project GPU/CPU seconds (fair-share) and hourly per-operator snapshot."""

    def __init__(self) -> None:
        self.proj_gpu: dict[str, float] = {}
        self.proj_cpu: dict[str, float] = {}
        self.op_usage: dict[tuple[str, str | None], dict[str, float]] = {}
        self.run_usage: dict[int, list[float]] = {}  # run_id -> [CPU s, GPU-busy s] not yet in the database
        self.last_decay = 0.0
        self.last_flush = 0.0
        self.op_since: float | None = None  # wall time of the oldest unflushed op_usage sample
        self._last_mono: float | None = None  # previous accumulate() call (monotonic)
        self._watched: dict[Any, Any] = {}  # the runs of the previous call

    def _measured_interval(self, interval: float) -> float:
        """Seconds since the previous sample, not the configured tick: a tick that itself takes
        time would otherwise undercount GPU-seconds. Clamped so a stall or gap never bills a burst."""
        now = time.monotonic()
        last, self._last_mono = self._last_mono, now
        if last is None:
            return interval
        return max(0.0, min(now - last, 3.0 * interval))

    def accumulate(self, active_runs: dict, interval: float, *, host_sleeping: bool = False) -> None:
        for key, run in self._watched.items():
            if active_runs.get(key) is not run:  # ended: what it used after its last sample
                self._book(key, run, 0.0, 0.0)
        self._watched = dict(active_runs)
        if not active_runs or host_sleeping:
            self._last_mono = None
        if active_runs and not host_sleeping:
            interval = self._measured_interval(interval)
            # GPU utilisation is measured for the whole card: runs that share it share the time.
            sharing = sum(1 for r in active_runs.values() if getattr(r, "current_gpu_util_pct", None) is not None)
            for key, run in active_runs.items():
                util = float(getattr(run, "current_gpu_util_pct", None) or 0.0) / 100.0
                self._book(key, run, interval, util * interval / max(1, sharing))

    def _book(self, key: tuple, run: Any, interval: float, busy: float) -> None:
        """Charge ``interval`` seconds of running time and the CPU used since the last call to a run's project."""
        cpu_delta = float(run.drain_cpu_seconds())
        if interval <= 0 and cpu_delta <= 0:
            return
        if self.op_since is None:
            self.op_since = time.time()
        proj = key[0]
        vram = float(getattr(run, "current_vram_gib", 0.0))
        # I-001: column is named gpu_seconds but the value is VRAM GiB·seconds
        # (vram_gib * wall interval). UI labels say VRAM·h after /3600.
        gpu_delta = vram * interval
        self.proj_gpu[proj] = self.proj_gpu.get(proj, 0.0) + gpu_delta
        self.proj_cpu[proj] = self.proj_cpu.get(proj, 0.0) + cpu_delta
        # R10 / F-070: use task_row started_by — no per-tick SQL
        started_by = None
        try:
            if "started_by" in run.task_row.keys():
                started_by = run.task_row["started_by"]
        except (AttributeError, KeyError, IndexError):
            started_by = None
        acc = self.op_usage.setdefault((proj, started_by), dict.fromkeys(_SNAPSHOT_FIELDS, 0.0))
        acc["gpu_seconds"] += gpu_delta
        acc["cpu_seconds"] += cpu_delta
        acc["gpu_busy_seconds"] += busy
        # Also in ``runs``, but those rows go away with their task.
        acc["run_seconds"] += interval
        acc["gpu_run_seconds"] += interval if vram > 0.1 else 0.0
        run_id = getattr(run, "run_id", None)
        if run_id is not None:
            mine = self.run_usage.setdefault(int(run_id), [0.0, 0.0])
            mine[0] += cpu_delta
            mine[1] += busy

    def flush_if_due(self, conn, cfg: dict, now: float, *, wall: float | None = None, force: bool = False) -> None:
        """Fair-share hourly, usage every 10 minutes and at the hour; ``force`` (shutdown) writes everything."""
        # R9: hourly decay + flush project_usage to DB
        if force or now - self.last_decay > 3600 or self.last_decay == 0.0:
            elapsed_h = (now - self.last_decay) / 3600.0 if self.last_decay > 0 else 0.0
            # F-046: read fairshare_halflife_days from config (default 7 days)
            halflife_h = float(cfg.get("fairshare_halflife_days", 7)) * 24
            decay = 0.5 ** (elapsed_h / halflife_h) if elapsed_h > 0 else 1.0
            try:
                # F-423: skip no-op full-table UPDATE when decay is 1.0 (first tick after restart).
                if decay != 1.0:
                    conn.execute(
                        "UPDATE project_usage SET gpu_seconds = gpu_seconds * ?, cpu_seconds = cpu_seconds * ?",
                        (decay, decay),
                    )
                # Merge in-memory accumulators into DB
                for p, gpu_s in list(self.proj_gpu.items()):
                    cpu_s = self.proj_cpu.get(p, 0.0)
                    conn.execute(
                        "INSERT INTO project_usage (project, gpu_seconds, cpu_seconds, updated_at) "
                        "VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(project) DO UPDATE SET "
                        "  gpu_seconds = project_usage.gpu_seconds + excluded.gpu_seconds, "
                        "  cpu_seconds = project_usage.cpu_seconds + excluded.cpu_seconds, "
                        "  updated_at = excluded.updated_at",
                        (p, gpu_s, cpu_s, int(time.time())),
                    )
                conn.commit()
                self.proj_gpu.clear()
                self.proj_cpu.clear()
            except sqlite3.Error as exc:
                print(f"[queue] {_ts()} warn: project_usage flush failed: {exc}", file=sys.stderr)
                try:
                    conn.rollback()  # F-400: a half-applied decay must not hold the write lock or ride a later commit
                except sqlite3.Error:
                    pass
            self.last_decay = now

        # R10: hourly usage_snapshot flush. F-227: stamp the clock hour the samples were
        # taken in (it used to be the flush hour, i.e. one hour late) and flush when that
        # hour has rolled over, so each bucket holds only its own hour. In between, every 10 minutes, so that
        # "today" on the usage page is current.
        wall = time.time() if wall is None else wall
        since = self.op_since if self.op_since is not None else wall
        bucket_ts = (int(since) // 3600) * 3600
        rolled = int(wall) // 3600 * 3600 != bucket_ts
        if self.op_usage and (force or rolled or self.last_flush == 0.0 or now - self.last_flush >= _USAGE_FLUSH_SEC):
            try:
                for (proj, operator), acc in list(self.op_usage.items()):
                    amounts = tuple(acc.get(f, 0.0) for f in _SNAPSHOT_FIELDS)
                    # Not ON CONFLICT: a NULL operator never conflicts, and each write would add a row.
                    changed = conn.execute(
                        "UPDATE usage_snapshot SET cpu_seconds = cpu_seconds + ?, gpu_seconds = gpu_seconds + ?, "
                        "gpu_busy_seconds = COALESCE(gpu_busy_seconds, 0) + ?, run_seconds = COALESCE(run_seconds, 0) + ?, "
                        "gpu_run_seconds = COALESCE(gpu_run_seconds, 0) + ? "
                        "WHERE rowid = (SELECT rowid FROM usage_snapshot WHERE ts = ? AND project = ? "
                        "AND operator IS ? LIMIT 1)",
                        (*amounts, bucket_ts, proj, operator),
                    ).rowcount
                    if not changed:
                        conn.execute(
                            "INSERT INTO usage_snapshot (cpu_seconds, gpu_seconds, gpu_busy_seconds, run_seconds, "
                            "gpu_run_seconds, ts, project, operator) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (*amounts, bucket_ts, proj, operator),
                        )
                conn.executemany(
                    "UPDATE runs SET cpu_seconds = COALESCE(cpu_seconds, 0) + ?, "
                    "gpu_busy_seconds = COALESCE(gpu_busy_seconds, 0) + ? WHERE run_id = ?",
                    [(cpu, gpu, rid) for rid, (cpu, gpu) in self.run_usage.items()],
                )
                conn.commit()
                self.op_usage.clear()
                self.run_usage.clear()
                self.op_since = None
            except sqlite3.Error as exc:
                print(f"[queue] {_ts()} warn: usage_snapshot flush failed: {exc}", file=sys.stderr)
                try:
                    conn.rollback()  # F-400: same as project_usage above
                except sqlite3.Error:
                    pass
            self.last_flush = now


class _HardwareRefresher:
    """Periodic GPU/CPU snapshot refresh; failed probes retry on a short backoff.

    With ``background`` the probe runs on its own thread and a later tick applies the result, so a slow driver or a
    paging host never holds the tick. One probe runs at a time.
    """

    def __init__(self, *, background: bool = False) -> None:
        self.background = background
        self._probe: threading.Thread | None = None
        self._result: dict[str, Any] | Exception | None = None
        self.last_refresh = 0.0
        self.interval = gpu_refresh_interval(0)
        self.fail_streak = 0
        self.log_key: tuple | None = None

    def maybe_refresh(self, system_info: dict, now: float, refresh_now) -> bool:
        """Refresh ``system_info`` in place when due (or forced by ``refresh_now``); True when it was updated."""
        if self._probe is None:
            if not (now - self.last_refresh > self.interval or refresh_now.is_set()):
                return False
            refresh_now.clear()
            if self.background:
                self._probe = threading.Thread(target=self._detect, name="tq-hw-probe", daemon=True)
                self._probe.start()
                return False
            self._detect()
        elif self._probe.is_alive():
            return False
        self._probe = None
        result, self._result = self._result, None
        self._apply(system_info, now, result)
        return True

    def _detect(self) -> None:
        try:
            self._result = detect_system()
        except Exception as exc:  # noqa: BLE001 - hardware probes (NVML, psutil, WMI) fail in many ways
            self._result = exc

    def _apply(self, system_info: dict, now: float, live: dict[str, Any] | Exception | None) -> None:
        if isinstance(live, dict):
            # Mutate in place so the web server (which captured this dict
            # at startup) sees the same snapshot as admission. Do not
            # clear() first — a concurrent /api/status read would see {}.
            for k in list(system_info.keys()):
                if k not in live and k != "cpu_used_cores_ema":
                    del system_info[k]
            system_info.update(live)
        else:
            print(f"[queue] {_ts()} warn: hardware refresh failed: {live}", file=sys.stderr)
        unhealthy = bool(
            system_info.get("gpu_probe_unhealthy")
            or system_info.get("gpu_probe_stale")
            or system_info.get("gpu_probe_error")
        )
        if unhealthy:
            self.fail_streak += 1
        else:
            self.fail_streak = 0
        self.interval = gpu_refresh_interval(self.fail_streak)
        _log_key = (
            system_info.get("gpu_probe_error"),
            bool(system_info.get("gpu_probe_stale")),
            len(system_info.get("gpus") or []),
        )
        if _log_key != self.log_key:
            self.log_key = _log_key
            _n = _log_key[2]
            _tot = float(system_info.get("gpu_vram_total_gib") or 0.0)
            _err = system_info.get("gpu_probe_error")
            if _err:
                _age = float(system_info.get("gpu_last_good_age_sec") or 0.0)
                print(
                    f"[queue] {_ts()} GPU probe: {_err} "
                    f"devices={_n} total={_tot:.1f} GiB"
                    f"{f' stale={_age:.0f}s' if system_info.get('gpu_probe_stale') else ''}"
                    f" retry_in={self.interval:.0f}s",
                    flush=True,
                )
            else:
                print(
                    f"[queue] {_ts()} GPU: {_n} device(s), {_tot:.1f} GiB total",
                    flush=True,
                )
        self.last_refresh = now


def _handle_clock_jump(
    conn,
    active_runs: dict,
    *,
    gap: float,
    jump_thr: float,
    home: Path | None = None,
    hung_state: dict | None = None,
) -> None:
    """F-001: wall-clock jump (sleep/hibernate wake) → stop locals + re-queue ghosts."""
    print(
        f"[queue] {_ts()} clock jump detected ({gap:.0f}s > {jump_thr:.0f}s); reclaiming running tasks",
        flush=True,
    )
    # F-421: monotonic hung_state.since survives sleep on Windows and would burn hung_k instantly.
    if hung_state is not None:
        hung_state.clear()
    # Stop locals but do not finalize — requeue_orphaned_running owns DB
    # (finalize→interrupted would skip the status='running' requeue filter).
    # F-326: stop in the background. A foreground stop() per run held the tick for N x (grace + 30 s) after a
    # wake. Nothing is lost by not waiting: requeue_orphaned_running below reaps any process tree still alive
    # (pid + create_time) before it re-queues, so a stop that failed here cannot leave a ghost that runs twice.
    # A task that must not be repeated is left running: sleep only froze it. If it did die, the normal collect
    # pass records its real exit.
    kept: set[int] = set()
    for key, run in list(active_runs.items()):
        if getattr(run, "run_id", None) and not may_restart_locally(get_task(conn, *key)):
            kept.add(int(run.run_id))
            print(f"[queue] {_ts()} kept running after wake: {task_key(*key)} (not safe to repeat)", flush=True)
            continue
        try:
            run.stop(background=True)
        except Exception as exc:  # noqa: BLE001 - a stop failure must not stop the wake loop
            print(f"[queue] {_ts()} warn: stop after wake {task_key(*key)}: {exc}", file=sys.stderr)
        active_runs.pop(key, None)
    if home is not None:
        # F-402: the removed runs no longer hold the host GPU lock (it was only rebuilt at the next restart).
        try:
            sync_from_holders(home, holders_from_active_runs(active_runs))
        except Exception:  # noqa: BLE001 - lock file is advisory
            _log.debug("gpu.lock resync after clock jump failed", exc_info=True)
    grace = float(get_config(conn).get("graceful_stop_sec", 30))
    requeue_orphaned_running(conn, reason="clock-jump", graceful_sec=grace, gap_sec=gap, keep_run_ids=frozenset(kept))


def _revalidate_running_deps(conn, home: Path, active_runs: dict) -> None:
    # Re-check depends_on for every running task (local + remote).
    # Catches upstream retry while a dependent is mid-run, and any
    # other path that leaves peers non-completed after admit.
    from tqdaemon.db import revalidate_running_dependencies

    for _dproj, _dtid, _dunmet in revalidate_running_dependencies(conn, home=home):
        _dkey = (_dproj, _dtid)
        if _dkey in active_runs:
            active_runs[_dkey].stop_reason = "deps_invalidated"
        print(
            f"[queue] {_ts()} deps invalidated while running: {task_key(_dproj, _dtid)} (unmet: {_dunmet}) — stopping",
            flush=True,
        )


def _rows_for_keys(conn, cols: str, keys: list) -> list:
    """``tasks`` rows for exact (project, task_id) keys, in bind-limit-safe chunks."""
    out: list = []
    for i in range(0, len(keys), 400):
        chunk = keys[i : i + 400]
        out.extend(
            conn.execute(
                f"SELECT {cols} FROM tasks WHERE (project, task_id) IN (VALUES "  # noqa: S608 - cols are literals
                + ",".join("(?,?)" for _ in chunk)
                + ")",
                [v for k in chunk for v in k],
            ).fetchall()
        )
    return out


def _adopted_and_ended(run: Any) -> bool:
    """An adopted task that ended while no daemon ran: its own exit code counts, not the time until now."""
    proc = getattr(run, "proc", None)
    return isinstance(proc, AdoptedProc) and proc.poll() is not None


def _enforce_stops_and_caps(conn, active_runs: dict, home: Path, suspend_grace: float) -> None:
    """Honour stop requests and wall-clock caps for every active local run."""
    # F-404: one query for every active run (was get_task per run per tick).
    rows_by_key: dict = {}
    if active_runs:
        try:
            # Exact (project, task_id) keys: the old ``project IN`` read every task of every
            # project with a running task, each tick.
            for r in _rows_for_keys(conn, "project, task_id, stop_requested, wall_clock_cap_sec", list(active_runs)):
                rows_by_key[(r["project"], r["task_id"])] = r
        except (sqlite3.Error, TypeError, AttributeError):  # test doubles without a real connection
            rows_by_key = {k: get_task(conn, *k) for k in active_runs}
    for key, run in list(active_runs.items()):
        task_row = rows_by_key.get(key)
        # The cap branch below owns a cap stop (it sets stop_requested itself).
        if task_row and int(task_row["stop_requested"] or 0) >= 2:
            # Operator hard stop: no cooperative grace, no sleep-tier exemption.
            if not getattr(run, "_kill_sent", False):
                run._kill_sent = True
                by = _control_requester(home, *key) or "operator"
                print(f"[queue] {_ts()} hard stop {task_key(*key)} by {by}: killing process tree", flush=True)
                run.kill_now()
            else:
                run.stop(background=True)  # recovers a reader stuck after the kill
            continue
        if task_row and task_row["stop_requested"] and not getattr(run, "_cap_stop_requested", False):
            # F-126: Tier-2 ``tq sleep`` freeze must not escalate to SIGTERM while frozen.
            try:
                _tier_row = conn.execute(
                    "SELECT sleep_tier, stop_reason FROM runs "
                    "WHERE project = ? AND task_id = ? AND status = 'running' "
                    "ORDER BY run_id DESC LIMIT 1",
                    key,
                ).fetchone()
            except sqlite3.Error:
                _tier_row = None
            if _tier_row and int(_tier_row["sleep_tier"] or 0) == 2:
                continue
            if run.stop_reason is None or run.stop_reason == "stop_requested":
                if _tier_row and _tier_row["stop_reason"]:
                    run.stop_reason = _tier_row["stop_reason"]
            run.stop_reason = run.stop_reason or "stop_requested"
            if getattr(run, "stop_requested_by", None) is None:
                # R7: name the requester once (the control file is rewritten by the suspend below).
                run.stop_requested_by = _control_requester(home, *key) or "unknown (no requester recorded)"
            by = f" by {run.stop_requested_by}"
            first_notice = not getattr(run, "_stop_logged", False)
            run.request_cooperative_suspend(home)
            if run.suspend_grace_elapsed(suspend_grace):
                print(f"[queue] {_ts()} stopping {task_key(*key)} (stop requested{by})", flush=True)
                run.stop(background=True)
            elif first_notice:
                print(
                    f"[queue] {_ts()} cooperative suspend requested {task_key(*key)}{by} (grace {suspend_grace:.0f}s)",
                    flush=True,
                )
            run._stop_logged = True

        cap = task_row["wall_clock_cap_sec"] if task_row else None
        if cap and run.elapsed_sec() > cap and not _adopted_and_ended(run):
            if getattr(run, "_cap_stop_requested", False) and (by := _control_requester(home, *key)):
                # Someone stopped the task during the cap's own grace period: their stop wins, no auto-retry.
                run.stop_reason = "stop_requested"
                run.stop_requested_by = by
            if run.stop_reason not in (None, "wall_clock_cap"):
                # Already stopping for another reason: the first reason stays, the cap only enforces the end.
                run.request_cooperative_suspend(home)
                if run.suspend_grace_elapsed(suspend_grace):
                    run.stop(background=True)
                continue
            run.stop_reason = "wall_clock_cap"
            # F-224: request + log once; later ticks only wait out the grace window.
            first = not getattr(run, "_cap_stop_requested", False)
            if first:
                from tqdaemon.db import request_stop

                request_stop(conn, *key)
                run._cap_stop_requested = True
                run.note_cap_reached()
            run.request_cooperative_suspend(home)
            if run.suspend_grace_elapsed(suspend_grace):
                if not getattr(run, "_cap_kill_logged", False):
                    print(f"[queue] {_ts()} stopping {task_key(*key)} (wall_clock_cap {cap}s)", flush=True)
                    run._cap_kill_logged = True
                run.stop(background=True)
            elif first:
                print(
                    f"[queue] {_ts()} cooperative suspend requested "
                    f"{task_key(*key)} (wall_clock_cap {cap}s, grace {suspend_grace:.0f}s)",
                    flush=True,
                )


def _gpu_message(
    conn, home: Path, key, run, kind: str, title: str, summary: str, body: str, *, dedupe: str | None = None
) -> None:
    """A GPU health warning as a project message, once per run (or per ``dedupe``). Never raises."""
    try:
        emit_message(
            home, kind, key[0], task_id=key[1], run_id=run.run_id, title=title, summary=summary, body=body,
            dedupe_key=f"{kind}:{dedupe or run.run_id}", conn=conn,
        )  # fmt: skip
    except Exception:  # noqa: BLE001 - messaging must never break the heartbeat
        _log.debug("GPU message failed", exc_info=True)


# A program needs time to import its libraries and load a model before it touches the GPU: never judge it earlier,
# also when settle_window_sec is 0.
GPU_CHECK_MIN_SEC = 180.0
# "Uses no GPU memory" waits longer: many tasks prepare data on the CPU for minutes before they load a model.
GPU_UNUSED_MIN_SEC = 600.0
# Below this peak VRAM a mostly idle GPU is normal (a tiny model) and nothing can be done about it.
GPU_LOW_UTIL_MIN_VRAM_GIB = 0.5
# A GPU at least this busy should run at full power.
GPU_BUSY_UTIL_PCT = 50.0


def _uses_wsl(run: Any) -> bool:
    """A program inside WSL uses the GPU from another process tree: tq reads 0 GiB for it, which proves nothing."""
    if str(run.task_row["command"]).lower() in ("wsl", "wsl.exe"):
        return True
    pid = getattr(getattr(run, "proc", None), "pid", None)
    if not pid:
        return False
    try:
        return any(p.name().lower().startswith("wsl") for p in psutil.Process(pid).children(recursive=True))
    except (psutil.Error, OSError):
        return False


def _warn_gpu_unused(conn, home: Path, key: RunKey, run: Any, gpu_requested_gib: float) -> None:
    print(
        f"[queue] {_ts()} WARN {task_key(*key)} declares "
        f"gpu_vram_gib={gpu_requested_gib:.1f} but peak_vram={run.peak_vram_gib:.3f} GiB "
        f"after {_fmt_duration(run.elapsed_sec())} — likely running on CPU. "
        "Check CUDA availability, driver, and library installation.",
        flush=True,
    )
    _gpu_message(
        conn, home, key, run, "run.gpu_unused",
        f"{key[1]} asked for {gpu_requested_gib:.1f} GiB of GPU memory but uses none",
        f"peak VRAM {run.peak_vram_gib:.3f} GiB after {_fmt_duration(run.elapsed_sec())}: "
        "it is likely running on the CPU",
        "Check that CUDA is available to the task (driver, torch build, device selection).",
    )  # fmt: skip


def _warn_lowered_power_limit(conn, home: Path, key: RunKey, run: Any) -> None:
    """Busy GPU under a lowered power limit: utilisation looks fine and the work takes up to twice as long.

    The cause is the computer, not the task: a project hears of a given limit once, and again only after a day
    without it.
    """
    power = getattr(run, "gpu_power", None)
    if power is None or getattr(run, "_gpu_power_warned", False):
        return
    if run.gpu_util_ema is None or run.gpu_util_ema < GPU_BUSY_UTIL_PCT or (low := power.lowered_limit()) is None:
        return
    run._gpu_power_warned = True
    limit, default = low
    print(
        f"[queue] {_ts()} WARN {task_key(*key)} GPU busy ({run.gpu_util_ema:.0f}%) but its power limit is "
        f"{limit:g} W instead of {default:g} W: expect a slower run",
        flush=True,
    )
    _gpu_message(
        conn, home, key, run, "run.gpu_throttled",
        f"GPU power limit is {limit:g} W instead of {default:g} W",
        f"{key[1]} keeps the GPU {run.gpu_util_ema:.0f}% busy, but the card may use less power than normal: "
        "the run takes longer than its utilisation suggests",
        "The computer sets this limit, not the task. On a laptop check the power or thermal mode, the charger and "
        "the temperature. `tq metrics <project/task>` shows the limit and the slowed-down time of a run.",
        dedupe=f"{limit:.0f}",
    )  # fmt: skip


def _heartbeat_and_sanity(
    conn,
    home: Path,
    cfg: dict,
    active_runs: dict,
    frozen_threshold: float,
    frozen_alerted: set,
    *,
    sampled: bool = False,
) -> None:
    """Heartbeat: persist progress and run frozen / progress-sanity / GPU / leak checks.

    ``sampled``: the sampler thread already measured the runs (no psutil / nvidia-smi on the tick).
    """
    from tqdaemon.progress_sanity import sanity_snapshot

    # F-269: one process-table snapshot for the whole heartbeat batch.
    _hb_children = build_process_children_map() if active_runs and not sampled else None
    for key, run in list(active_runs.items()):
        run.update_db_progress(conn, children_map=_hb_children, sample=not sampled)
        cur_active = run.last_active_cpu_sec if sampled else run.refresh_active_cpu()
        task_res = row_resources(run.task_row)
        gpu_requested_gib = float(task_res.get("gpu_vram_gib", 0.0))
        gpu_requested = gpu_requested_gib > 0
        wsl_dispatched = str(run.task_row["command"]).lower() == "wsl"
        # GPU health checks after the settle window.
        settle_sec = max(GPU_CHECK_MIN_SEC, float(cfg.get("settle_window_sec", 180)))
        gpu_util_warn_pct = float(cfg.get("gpu_util_warn_pct", 15))
        if gpu_requested and run.elapsed_sec() > settle_sec:
            if (
                run.peak_vram_gib < 0.1
                and run.elapsed_sec() > GPU_UNUSED_MIN_SEC
                and not getattr(run, "_gpu_cpu_warned", False)
            ):
                # VRAM near zero: model is almost certainly on CPU. Warn once per run (was every heartbeat).
                run._gpu_cpu_warned = True
                if not _uses_wsl(run):
                    _warn_gpu_unused(conn, home, key, run, gpu_requested_gib)
            elif (
                run.peak_vram_gib >= GPU_LOW_UTIL_MIN_VRAM_GIB
                and not getattr(run, "_gpu_util_warned", False)
                and run.gpu_util_ema is not None
                and run._gpu_util_samples >= 3
                and run.gpu_util_ema < gpu_util_warn_pct
            ):
                # VRAM allocated but GPU barely active: pipeline is CPU-bound. Once per run.
                run._gpu_util_warned = True
                print(
                    f"[queue] {_ts()} WARN {task_key(*key)} GPU util EMA "
                    f"{run.gpu_util_ema:.1f}% < {gpu_util_warn_pct:.0f}% threshold "
                    f"(peak_vram={run.peak_vram_gib:.2f} GiB, "
                    f"elapsed={_fmt_duration(run.elapsed_sec())}). "
                    "Try a larger batch, or keep the data in RAM or on the GPU; then look for Python loops "
                    "between GPU calls, pinned memory and, if spare cores exist, more loader processes.",
                    flush=True,
                )
                _gpu_message(
                    conn, home, key, run, "run.gpu_low_util",
                    f"{key[1]}: GPU busy only {run.gpu_util_ema:.0f}% of the time",
                    f"below {gpu_util_warn_pct:.0f}% after {_fmt_duration(run.elapsed_sec())} "
                    f"(peak VRAM {run.peak_vram_gib:.2f} GiB): the CPU side is the bottleneck",
                    "Try first: a larger batch, or the data kept in RAM or on the GPU. Other causes: Python loops "
                    "between GPU calls, unpinned memory, a task running at low CPU priority. More loader processes "
                    "help only when CPU cores are free.",
                )  # fmt: skip
            _warn_lowered_power_limit(conn, home, key, run)
        # RSS trend detection: warn if RSS is growing faster than threshold
        # after ram_settle_sec (default 30 min). Using a longer window than
        # GPU settle_sec (3 min) because:
        #   - initial ramp-up (model load, mmap pre-load) is legitimately large
        #   - multi-stage tasks (shard rotate) show RSS jumps that average out
        #   - 10-min OLS window averages shard cycles correctly once past 30 min
        ram_settle_sec = float(cfg.get("ram_settle_sec", 1800))
        ram_leak_warn = float(cfg.get("ram_leak_warn_gib_per_hour", 1.0))
        if run.elapsed_sec() > ram_settle_sec and not run._rss_leak_warned:
            growth = run.rss_growth_rate_gib_per_hour()
            if growth is not None and growth > ram_leak_warn:
                print(
                    f"[queue] {_ts()} WARN {task_key(*key)} RSS growing at "
                    f"{growth:.2f} GiB/h (threshold {ram_leak_warn:.1f} GiB/h, "
                    f"current_rss={run.current_ram_gib:.2f} GiB, "
                    f"elapsed={_fmt_duration(run.elapsed_sec())}). "
                    "Possible memory leak or unbounded cache growth. "
                    "Check for accumulating Python lists, mmap standby not released, "
                    "or PyTorch graph retention.",
                    flush=True,
                )
                run._rss_leak_warned = True

        timeout = int(row_value(run.task_row, "progress_timeout_sec", 0) or 0)
        if timeout and not run.stop_reason and stalled(run, timeout, home):
            print(f"[queue] {_ts()} {task_key(*key)}: no output for {timeout}s, stopping", flush=True)
            run.stop_reason = "stalled"
            run.stop(background=True)
        snap = sanity_snapshot(
            idle_stdout_sec=run.idle_sec(),
            active_idle_sec=run.active_idle_sec(),
            threshold_sec=frozen_threshold,
            prev_pct=run._sanity_prev_pct,
            cur_pct=run.progress_pct,
            prev_active=run._sanity_prev_active,
            cur_active=cur_active,
            gpu_requested=gpu_requested,
            wsl_dispatched=wsl_dispatched,
        )
        gpu_ema_str = f" gpu_util={run.gpu_util_ema:.0f}%" if run.gpu_util_ema is not None else ""
        pct_str = f" {run.progress_pct:.0f}%" if run.progress_pct is not None else ""
        eta_str = ""
        if run.progress_pct and run.progress_pct > 0:
            total_est = run.elapsed_sec() / (run.progress_pct / 100.0)
            eta_str = f" ETA ~{_fmt_duration(total_est - run.elapsed_sec())}"
        frozen_str = ""
        if snap["frozen"]:
            frozen_str = f" [FROZEN out={_fmt_duration(run.idle_sec())} cpu={_fmt_duration(run.active_idle_sec())}]"
        suspect_str = " [PROGRESS_SUSPECT]" if snap["progress_suspect"] else ""
        # Heartbeat line only when something changed or every HEARTBEAT_LOG_SEC (was every ~30 s
        # per run: hundreds of MiB of daemon.log per day with many runs).
        _now_m = time.monotonic()
        _pct_i = None if run.progress_pct is None else int(run.progress_pct)
        if (
            frozen_str
            or suspect_str
            or _pct_i != getattr(run, "_hb_last_pct", "unset")
            or _now_m - getattr(run, "_hb_last_print", 0.0) >= HEARTBEAT_LOG_SEC
        ):
            run._hb_last_pct = _pct_i
            run._hb_last_print = _now_m
            print(
                f"[queue] {_ts()} >> {task_key(*key)} | "
                f"elapsed={_fmt_duration(run.elapsed_sec())}{pct_str}{eta_str}"
                f"{gpu_ema_str}{frozen_str}{suspect_str}",
                flush=True,
            )
        if snap["frozen_attention"]:
            _note_block(conn, key[0], key[1], tqerr.RUN_FROZEN, "frozen: no stdout and no CPU ≥2× threshold")
            rid = run.run_id
            if rid is not None and rid not in frozen_alerted:
                try:
                    from tqdaemon.system_alerts import emit_task_frozen

                    if emit_task_frozen(
                        conn, home, project=key[0], task_id=key[1], elapsed_sec=run.elapsed_sec(), run_id=run.run_id
                    ):
                        frozen_alerted.add(int(rid))
                except Exception:  # noqa: BLE001 - alert hook must not block the frozen check
                    _log.debug("frozen-task alert failed", exc_info=True)
            # I-06: frozen_action — "log" (default), "stop", "restart"
            frozen_action = str(cfg.get("frozen_action", "log")).lower()
            if frozen_action in ("stop", "restart") and key in active_runs:
                print(
                    f"[queue] {_ts()} frozen_action={frozen_action}: stopping frozen task {task_key(*key)}",
                    flush=True,
                )
                # restart: finalize will re-queue after the process exits
                # (do not set queued here — that races finalize → failed).
                active_runs[key].stop_reason = "frozen_restart" if frozen_action == "restart" else "frozen"
                active_runs[key].stop(background=True)
        elif snap["progress_suspect"]:
            _note_block(conn, key[0], key[1], tqerr.RUN_PROGRESS_SUSPECT, "progress % advanced without process CPU")
        run._sanity_prev_pct = run.progress_pct
        run._sanity_prev_active = cur_active


_PROC_CHILDREN_REFRESH_TICKS = 3


@dataclass
class TickEnv:
    """Handles fixed for the lifetime of the daemon loop."""

    conn: sqlite3.Connection
    home: Path
    active_runs: dict
    system_info: dict
    my_instance: str
    sync_requested: Any
    hw_refresh_now: Any
    lease_lost: Any
    is_shutdown: Callable[[], bool]
    host_sleeping: Callable[[], bool]
    # Called with the fresh registry after each reload (re-targets the YAML file watcher).
    on_registry_change: Callable[[dict], Any] | None = None
    # tqdaemon.sampler.RunSampler: samples runs + host RAM off the tick. None: the tick samples (tests, fallback).
    sampler: Any = None
    # Queue dirs the file watcher saw change (tqdaemon.daemon.ChangedDirs); None = no watcher, poll everything.
    changed_dirs: Any = None


class ChangedDirs:
    """Directories with YAML changes since the last sync, filled by the file watcher thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dirs: set[str] = set()

    def add(self, path: str) -> None:
        with self._lock:
            self._dirs.add(os.path.normcase(os.path.dirname(os.path.abspath(path))))

    def take(self) -> set[str]:
        with self._lock:
            out, self._dirs = self._dirs, set()
        return out


# With a file watcher, a full re-read of every project is only a safety net for missed events.
_FULL_SYNC_SEC_WATCHED = 600.0
_FULL_SYNC_SEC_POLLED = 60.0
# A full sync is spread over ticks: each tick syncs whole projects until this budget is spent (at least one).
# After a cold boot reading ~4,000 YAMLs took ~15 min; done in one go it kept the web UI and scheduler down.
_SYNC_BUDGET_SEC = 2.0


def _projects_for_dirs(projects: dict, dirs: set[str]) -> list | None:
    """Projects whose queue dir holds one of ``dirs``; None when a dir belongs to no project (do a full sync)."""
    roots = [(os.path.normcase(os.path.abspath(str(p.queue_dir))), p) for p in projects.values()]
    hit: dict[str, Any] = {}
    for d in dirs:
        owners = [p for r, p in roots if d == r or d.startswith(r + os.sep)]
        if not owners:
            return None
        for p in owners:
            hit[p.name] = p
    return list(hit.values())


class _QueueDirWatches:
    """Keep one watchdog watch per registered project's queue dir (F-226).

    Watches used to be scheduled once at startup, so a project added later was only
    seen by the 60 s poll and a removed one kept its watch.

    F-240: ``release(name)`` drops that project's watch and keeps it out of
    ``update()`` across ``_resync`` until ``clear_release`` (so Windows can rename
    the project folder without stopping the daemon).
    """

    def __init__(self, observer: Any, handler: Any) -> None:
        self._observer = observer
        self._handler = handler
        self._watches: dict[str, Any] = {}
        self._released: set[str] = set()  # project names

    def release(self, project_name: str, projects: dict) -> bool:
        """Unwatch ``project_name``'s queue dir and mark it released. True if known."""
        self._released.add(project_name)
        proj = projects.get(project_name)
        if proj is None:
            return False
        d = str(proj.queue_dir)
        if d in self._watches:
            try:
                self._observer.unschedule(self._watches.pop(d))
            except Exception as exc:  # noqa: BLE001 - third-party watchdog observer
                print(f"[queue] {_ts()} warn: unwatch {d}: {exc}", file=sys.stderr)
        return True

    def clear_release(self, project_name: str) -> None:
        self._released.discard(project_name)

    def is_released(self, project_name: str) -> bool:
        return project_name in self._released

    def update(self, projects: dict) -> int:
        want = {str(p.queue_dir) for name, p in projects.items() if name not in self._released and p.queue_dir.is_dir()}
        for d in set(self._watches) - want:
            try:
                self._observer.unschedule(self._watches.pop(d))
            except Exception as exc:  # noqa: BLE001 - third-party watchdog observer
                print(f"[queue] {_ts()} warn: unwatch {d}: {exc}", file=sys.stderr)
        for d in sorted(want - set(self._watches)):
            try:
                self._watches[d] = self._observer.schedule(self._handler, d, recursive=False)
            except Exception as exc:  # noqa: BLE001 - third-party watchdog observer
                print(f"[queue] {_ts()} warn: watch {d}: {exc}", file=sys.stderr)
        return len(self._watches)


class TickState:
    """Mutable state carried from one scheduler tick to the next."""

    def __init__(self, projects: dict) -> None:
        self.projects = projects
        self.cfg: dict = {}
        self.interval = 5.0  # fallback if a tick fails before reading scheduler_interval_sec
        self.graceful_stop = 30
        self.last_sync = 0.0  # monotonic
        self.sync_pending: list[str] = []  # project names still to sync in the current full pass
        self.last_log_rotate = 0.0  # monotonic
        self.last_heartbeat = 0.0
        self.last_wall = time.time()
        self.lease_reclaim_after = 0.0  # F-327: monotonic; no remote-lease reclaim until workers could renew
        self.last_history_prune = 0.0  # C5: hourly resource_history pruning
        self.admit_frozen_until = 0.0  # D9: monotonic time until admission is frozen
        self.cooldown_logged = False
        self.cpu_ema = 0.0  # P7: EMA of live host CPU load (cores) for the soft CPU gate
        self.reservation_state: dict = {}  # P6: top-priority resource-blocked task
        self.scav_state: dict = {"at": 0.0}
        self.preempt_seen: set[tuple[str, int]] = set()  # dry-run pairs already logged
        self.preempt_at = 0.0  # last dry-run pass (monotonic)
        self.cron_state: dict = {}  # S3: last-fired timestamps
        self.frozen_alerted: set[int] = set()  # run_ids that already got a task_frozen toast
        self.hung_state: dict[tuple, tuple] = {}  # I-17: no-progress tick counters
        self.proc_children_cache: dict[int, list[int]] | None = None
        self.proc_children_tick = 0
        self.usage = _UsageAccumulator()
        self.hw = _HardwareRefresher()


def _run_hourly_maintenance(conn, home) -> None:
    """C5: resource_history (7 d) + daemon_events (90 d) + usage pruning, log rotation, retention."""
    try:
        conn.execute("DELETE FROM resource_history WHERE ts < unixepoch('now','-7 days')")
        conn.commit()
    except sqlite3.Error:
        pass
    try:
        host_signals.prune(conn)
        host_signals.refresh_best(conn)
    except sqlite3.Error:
        _log.warning("host_samples maintenance failed", exc_info=True)
    try:
        prune_daemon_events(conn, keep_days=90)
    except sqlite3.Error:
        pass
    try:
        thin_old_metric_curves(conn)
        health_baseline.record_if_due(home, conn)
        usage_forecast.record_if_due(conn)
    except (sqlite3.Error, OSError):
        _log.warning("metric curve, health baseline or usage forecast maintenance failed", exc_info=True)
    try:
        # F-350: a long-lived reader (SSE, MCP long-poll) can keep SQLite from checkpointing on its own; a PASSIVE
        # checkpoint never blocks readers or writers and keeps the WAL file from growing without bound.
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    except sqlite3.Error:
        pass
    try:
        from tqdaemon.messages import close_stale, prune_messages

        close_stale(conn, home)
        prune_messages(conn)  # F-333: per-project retention; was a global cutoff on every insert
    except sqlite3.Error:
        pass
    try:
        from tqdaemon.usage_track import (
            DEFAULT_RETENTION_DAYS,
            RECORDER,
            prune_api_usage,
            prune_usage_snapshot,
        )

        RECORDER.flush(conn)
        _usage_days = int(get_config(conn).get("retention_usage_days", DEFAULT_RETENTION_DAYS))
        prune_api_usage(conn, _usage_days)
        prune_usage_snapshot(conn, _usage_days)  # F-350
    except Exception:  # noqa: BLE001 - usage tracking is best-effort
        _log.debug("usage flush/prune failed", exc_info=True)
    try:
        _cfg_ret = get_config(conn)
        # Append-only notify logs are size-rotated even when retention is off.
        from tqdaemon._cli_prune import rotate_logs

        rotate_logs(home, dry_run=False)
        if _cfg_ret.get("retention_enabled"):
            from tqdaemon._cli_prune import run_maintenance

            _ret = run_maintenance(home, conn, _cfg_ret)
            if _ret["runs_deleted"] or _ret["audit_deleted"] or _ret["logs_deleted"]:
                print(
                    f"[queue] {_ts()} retention: { {k: v for k, v in _ret.items() if k != 'per_project'} }",
                    flush=True,
                )
    except Exception as _re:  # noqa: BLE001 - retention must not stop the tick
        print(f"[queue] {_ts()} warn: retention pass failed: {_re}", file=sys.stderr, flush=True)


_maintenance_thread: threading.Thread | None = None


def _start_hourly_maintenance(home) -> None:
    global _maintenance_thread
    if _maintenance_thread is not None and _maintenance_thread.is_alive():
        return

    def _work() -> None:
        from tqdaemon.config import db_path as _db_path
        from tqdaemon.db import open_db as _open_db

        mconn = None
        try:
            mconn = _open_db(_db_path(Path(home)), migrate=False)
            _run_hourly_maintenance(mconn, home)
        except Exception as exc:  # noqa: BLE001 - hourly maintenance must not stop the tick
            print(f"[queue] {_ts()} warn: hourly maintenance failed: {exc}", file=sys.stderr, flush=True)
        finally:
            if mconn is not None:
                try:
                    mconn.close()
                except sqlite3.Error:
                    pass

    _maintenance_thread = threading.Thread(target=_work, name="tq-maintenance", daemon=True)
    _maintenance_thread.start()


def _resync(env: TickEnv, st: TickState, *, full: bool = True) -> None:
    """Re-read projects.yaml and sync every project's YAML dir.

    ``full=False`` (a file-watcher event): sync only the projects whose queue dir changed; it falls back to a full
    sync when a change is outside every queue dir.

    ``last_sync`` is monotonic (the tick compares it with ``time.monotonic()``).
    """
    # Clear before sync so a watcher set() during sync is preserved for next tick.
    env.sync_requested.clear()
    changed_dirs = getattr(env, "changed_dirs", None)
    if not full and changed_dirs is not None:
        changed = _projects_for_dirs(st.projects, changed_dirs.take())
        if changed is not None:
            # Same budget as a full pass: a change in a big project whose cache is still cold (just after a start)
            # was one 9-11 s tick. A project stopped part-way joins the front of the pending full-pass queue.
            deadline = time.monotonic() + _SYNC_BUDGET_SEC
            pending = getattr(st, "sync_pending", None)
            for project in changed:
                stats = _sync_project(env.conn, project, home=env.home, deadline=deadline)
                if isinstance(stats, dict) and stats.get("partial"):
                    if pending is None:
                        pending = st.sync_pending = []
                    if project.name in pending:
                        pending.remove(project.name)
                    pending.insert(0, project.name)
            return
    elif changed_dirs is not None:
        changed_dirs.take()
    try:
        _replace_registry(st.projects, load_projects(env.home))
    except Exception as exc:  # noqa: BLE001 - a bad projects.yaml keeps the previous registry
        print(f"[queue] {_ts()} warn: projects.yaml invalid, keeping previous registry: {exc}", file=sys.stderr)
    if env.on_registry_change is not None:
        try:
            env.on_registry_change(st.projects)
        except Exception as exc:  # noqa: BLE001 - registry hook must not stop the tick
            print(f"[queue] {_ts()} warn: registry change hook failed: {exc}", file=sys.stderr)
    st.sync_pending = list(st.projects)
    st.last_sync = time.monotonic()
    _drain_sync(env, st)


def _drain_sync(env: TickEnv, st: TickState, budget: float = _SYNC_BUDGET_SEC) -> None:
    """Sync queued projects of a full pass until ``budget`` seconds are spent.

    A project whose read runs past the budget (a cold cache over thousands of files) stops part-way and goes back
    to the front of the queue; the next tick goes on from the files it has not read yet.
    """
    pending = getattr(st, "sync_pending", None)
    if not pending:
        return
    start = time.monotonic()
    while pending:
        name = pending.pop(0)
        project = st.projects.get(name)
        if project is not None:
            stats = _sync_project(env.conn, project, home=env.home, deadline=start + budget)
            if isinstance(stats, dict) and stats.get("partial"):
                pending.insert(0, name)
                break
        if time.monotonic() - start >= budget:
            break


def _declared_cores(conn: sqlite3.Connection, active_runs: dict) -> float:
    """CPU cores the local running tasks declare, together."""
    rows = conn.execute("SELECT project, task_id, resources FROM tasks WHERE status = 'running'").fetchall()
    return sum(
        float(row_resources(r).get("cpu_cores", 1) or 0) for r in rows if (r["project"], r["task_id"]) in active_runs
    )


def _sample_runs_and_flush_history(env: TickEnv, st: TickState) -> None:
    """Per-run RAM/CPU (unless the sampler thread does it) and one batched resource_history commit."""
    conn, active_runs = env.conn, env.active_runs
    # Refresh live RAM + CPU for all active runs (fast psutil, no nvidia-smi)
    # W4.8: batch resource_history inserts into one transaction.
    # F-081: one process-table snapshot shared across all active runs.
    _history_dirty = False
    _t_sample = time.perf_counter()
    if env.sampler is not None:
        if active_runs and not env.sampler.fresh(max(30.0, 6 * st.interval)):
            tick_profile.count("sampler_late")
    elif active_runs:
        st.proc_children_tick += 1
        if st.proc_children_cache is None or st.proc_children_tick >= _PROC_CHILDREN_REFRESH_TICKS:
            st.proc_children_cache = build_process_children_map()
            st.proc_children_tick = 0
        _proc_children = st.proc_children_cache
    else:
        _proc_children = None
        st.proc_children_cache = None
        st.proc_children_tick = 0
    for run in list(active_runs.values()):
        if env.sampler is None:
            run.refresh_ram_cpu(children_map=_proc_children)
        # C2: flush pending resource history sample
        if run._pending_history_sample is not None:
            try:
                record_resource_sample(conn, run.run_id, *run._pending_history_sample, commit=False)
                _history_dirty = True
            except sqlite3.Error as _hist_exc:
                # F-129: do not silently drop history; tick continues.
                print(
                    f"[queue] {_ts()} warn: resource_history sample failed run={run.run_id}: {_hist_exc}",
                    file=sys.stderr,
                )
            run._pending_history_sample = None
    if _history_dirty:
        try:
            conn.commit()
        except sqlite3.Error as _hist_commit_exc:
            print(
                f"[queue] {_ts()} warn: resource_history commit failed: {_hist_commit_exc}",
                file=sys.stderr,
            )

    try:
        host_signals.store_minute(conn, len(active_runs), lambda: _declared_cores(conn, active_runs))
    except sqlite3.Error:
        _log.warning("host sample not stored", exc_info=True)

    tick_profile.record("sample_runs", time.perf_counter() - _t_sample)


def _assign_project_colors(conn, st: TickState, wall: float) -> None:
    """UI colors for newly seen projects (cheap, at most every 30 s)."""
    if wall - getattr(st, "_colors_at", 0.0) <= 30.0:
        return
    st._colors_at = wall
    try:
        from tqdaemon.project_colors import ensure_project_colors

        _known = {r[0] for r in conn.execute("SELECT DISTINCT project FROM tasks").fetchall()}
        ensure_project_colors(conn, sorted(_known))
    except Exception:  # noqa: BLE001 - colour assignment is cosmetic
        _log.debug("project colour assignment failed", exc_info=True)


def _reclaim_leases(conn, *, heartbeat_sec: float, allowed: bool) -> None:
    """Reclaim dead remote runs (unless held after a clock jump, F-327); demote stale workers."""
    for proj, tid in reclaim_expired_leases(conn, heartbeat_sec=heartbeat_sec) if allowed else []:
        reclaimed_row = get_task(conn, proj, tid)
        code = (
            reclaimed_row["last_error_code"]
            if reclaimed_row and has_col(reclaimed_row, "last_error_code")
            else tqerr.INFRA_WORKER_LOST
        )
        print(
            f"[queue] {_ts()} reclaimed expired lease: {task_key(proj, tid)} [{code}]",
            flush=True,
        )
    n_off = mark_stale_workers_offline(conn)
    if n_off:
        print(f"[queue] {_ts()} marked {n_off} worker(s) offline", flush=True)


def daemon_tick(env: TickEnv, st: TickState) -> bool:
    """One scheduler tick (sync, reap, pressure, admit, housekeeping).

    Returns True when the tick ran to completion (caller then idles and may
    fast-admit), False when the caller should just sleep ``st.interval`` and
    start the next tick (master lease lost, or the host is asleep).
    Exceptions propagate; the caller recovers via ``_recover_after_tick_failure``.
    """
    conn, home = env.conn, env.home
    active_runs, system_info = env.active_runs, env.system_info
    now = time.monotonic()
    wall = time.time()
    cfg = get_config(conn)
    st.interval = float(cfg.get("scheduler_interval_sec", 5))
    heartbeat_sec = float(cfg.get("heartbeat_sec", 30))
    st.graceful_stop = int(cfg.get("graceful_stop_sec", 30))
    st.cfg = cfg

    with tick_profile.phase("project_colors"):
        _assign_project_colors(conn, st, wall)

    # Refresh GPU/CPU snapshot periodically (multi-GPU free VRAM drifts).
    # Failed probes retry on a short backoff; success uses 60s.
    # Windows resume forces an immediate re-probe.
    with tick_profile.phase("hw_refresh"):
        st.hw.maybe_refresh(system_info, now, env.hw_refresh_now)
    # P7: update CPU EMA every tick. psutil.cpu_percent(percpu=True) is
    # non-blocking and cheap; the first call returns 0.0 which the EMA
    # absorbs without distorting the steady state.
    from tqdaemon.resources import cpu_cores_from_load

    _cpu_raw = cpu_cores_from_load()
    _ema_sec = float(cfg.get("cpu_measure_ema_sec", 30))
    _alpha = min(1.0, st.interval / max(_ema_sec, st.interval))
    st.cpu_ema = _alpha * _cpu_raw + (1.0 - _alpha) * st.cpu_ema
    # Expose via system_info so ResourceBudget can seed cpu_reserved from it.
    system_info["cpu_used_cores_ema"] = st.cpu_ema

    # F-074 fence: if the renew thread lost the lease, try to reclaim before
    # any DB-writing step (lease reclaim, sync, finalize); else skip the rest of the tick.
    if env.lease_lost.is_set():
        try:
            if _cas_master_lease(conn, env.my_instance):
                print(
                    f"[queue] {_ts()} master lease reclaimed: holder={env.my_instance}",
                    flush=True,
                )
                env.lease_lost.clear()
            else:
                _fz = _enforce_hard_pressure(conn, cfg, system_info, active_runs, now)
                if _fz is not None:
                    st.admit_frozen_until = _fz
                # F-193: stamp wall on every return so a long lease-lost gap is
                # not misread as host-sleep on the next successful tick.
                st.last_wall = wall
                return False
        except Exception as exc:  # noqa: BLE001 - lease reclaim errors are retried next tick
            print(
                f"[queue] {_ts()} warn: master lease reclaim error: {exc}",
                file=sys.stderr,
            )
            try:
                _fz = _enforce_hard_pressure(conn, cfg, system_info, active_runs, now)
                if _fz is not None:
                    st.admit_frozen_until = _fz
            except Exception:  # noqa: BLE001 - pressure check while lease is lost is best-effort
                _log.debug("hard-pressure check failed while the lease is lost", exc_info=True)
            st.last_wall = wall
            return False

    # F-327: after a host sleep every remote lease looks expired, because this master was not there to take the
    # workers' renewals. Decide "was there a clock jump" BEFORE reclaiming, and hold reclaim for a couple of
    # heartbeats so healthy workers can renew; otherwise their runs were interrupted/re-queued on wake.
    _jump_thr0 = clock_jump_threshold(st.interval, float(cfg.get("clock_jump_threshold_sec", 0)))
    if is_clock_jump(st.last_wall, wall, _jump_thr0):
        st.lease_reclaim_after = now + max(60.0, 2.0 * float(heartbeat_sec))
    with tick_profile.phase("leases"):
        _reclaim_leases(conn, heartbeat_sec=heartbeat_sec, allowed=now >= st.lease_reclaim_after)

    # F-001: wall-clock jump (sleep/hibernate wake) → stop locals + re-queue ghosts
    jump_thr = _jump_thr0  # F-402: computed once above (same inputs)
    gap = wall - st.last_wall if st.last_wall > 0 else 0.0
    if st.last_wall > 0 and gap > jump_thr * 0.8 and gap <= jump_thr:
        print(
            f"[queue] {_ts()} WARN scheduler tick slow: {gap:.0f}s (clock-jump threshold {jump_thr:.0f}s)",
            flush=True,
        )
    jumped = is_clock_jump(st.last_wall, wall, jump_thr)
    # Advance first: when the handler raises (locked DB) last_wall used to stay stale, so EVERY following tick saw a
    # bigger "jump" and stopped the local runs again (observed: gap 2427 s, 2462 s, 2607 s ... on a stalled daemon).
    st.last_wall = wall
    if jumped:
        _handle_clock_jump(conn, active_runs, gap=gap, jump_thr=jump_thr, home=home, hung_state=st.hung_state)

    # Keep daemon.log bounded on its own timer (it used to ride the sync block).
    if now - st.last_log_rotate > 60:
        st.last_log_rotate = now
        rotate_own_log(env.home)

    # Re-read registry + sync every project's YAML dir every 60s or on file change (I-07)
    _full_every = _FULL_SYNC_SEC_POLLED if env.changed_dirs is None else _FULL_SYNC_SEC_WATCHED
    if now - st.last_sync > _full_every:
        with tick_profile.phase("yaml_sync"):
            _resync(env, st)
    elif st.sync_pending:
        with tick_profile.phase("yaml_sync"):
            _drain_sync(env, st)
    if env.sync_requested.is_set():
        with tick_profile.phase("yaml_sync_changed"):
            _resync(env, st, full=False)

    _sample_runs_and_flush_history(env, st)

    # I-17: hung remote task detection
    _detect_hung_remote(conn, cfg, st.hung_state, tick_sec=st.interval, home=home)

    # Check stop requests and wall-clock caps
    frozen_threshold = float(cfg.get("frozen_threshold_sec", 600))
    suspend_grace = float(cfg.get("suspend_grace_sec", 10))

    with tick_profile.phase("stops_and_reap"):
        _revalidate_running_deps(conn, home, active_runs)
        _enforce_stops_and_caps(conn, active_runs, home, suspend_grace)
        # Collect finished runs (before heavy tick work — PR4 handoff)
        _collect_finished_runs(conn, active_runs, home, frozen_alerted=st.frozen_alerted)

    # R9/R10: accumulate GPU/CPU usage for fair-share and hourly snapshot
    st.usage.accumulate(active_runs, st.interval, host_sleeping=env.host_sleeping())
    st.usage.flush_if_due(conn, cfg, now)

    # R12: skip scheduling when host is asleep
    if env.host_sleeping():
        return False

    # Heartbeat + frozen / progress-sanity (active CPU time, not wall idle alone)
    if now - st.last_heartbeat > heartbeat_sec:
        with tick_profile.phase("heartbeat"):
            _heartbeat_and_sanity(
                conn, home, cfg, active_runs, frozen_threshold, st.frozen_alerted, sampled=env.sampler is not None
            )
        st.last_heartbeat = now

    with tick_profile.phase("pressure"):
        _frozen_until = _enforce_hard_pressure(conn, cfg, system_info, active_runs, now)
    if _frozen_until is not None:
        st.admit_frozen_until = _frozen_until
    # F-192: clear recovery freeze once host RAM is back under the soft limit
    # (dying RSS reclaimed / idle). Otherwise queued work stays blocked with a
    # stale "admission frozen for Ns" reason after pressure is gone.
    elif st.admit_frozen_until > now:
        from tqdaemon.resources import ram_used_gib

        _ram_total = float(system_info.get("ram_total_gib") or 0.0)
        _soft_pct = float(cfg.get("ram_limit_pct", 80))
        if _ram_total > 0 and ram_used_gib() <= _ram_total * _soft_pct / 100.0:
            st.admit_frozen_until = 0.0

    # I-28: Graceful eviction when resource limits decrease
    limit_decrease_policy = str(cfg.get("limit_decrease_policy", "ignore")).lower()
    if limit_decrease_policy == "evict" and active_runs:
        max_tasks_evict = int(cfg.get("max_running_tasks", 0))
        local_keys = list(active_runs.keys())
        if max_tasks_evict > 0 and len(local_keys) > max_tasks_evict:
            _evict_one_suspend(
                conn,
                home,
                active_runs,
                local_keys,
                f"limit_decrease_policy=evict (local={len(local_keys)} > max_running_tasks={max_tasks_evict})",
            )

    # Host sleep inhibit while local runs are active (Windows; complements F-001).
    from tqdaemon.config import cfg_bool
    from tqdaemon.power import set_prevent_sleep

    set_prevent_sleep(bool(active_runs) and cfg_bool(cfg, "prevent_sleep", True))

    # S3: re-queue tasks whose cron schedule fired
    with tick_profile.phase("cron"):
        _check_cron_schedule(conn, st.cron_state)
        steer_ops.sweep(conn)

    _t_alerts = time.perf_counter()
    try:
        from tqdaemon.system_alerts import evaluate_all_done, evaluate_gpu_idle

        evaluate_all_done(conn, home)
        evaluate_gpu_idle(conn, home)
        from tqdaemon.message_signals import evaluate as _evaluate_message_signals

        _evaluate_message_signals(conn, home)
    except Exception as exc:  # noqa: BLE001 - system alerts must not stop the tick
        print(f"[queue] {_ts()} warn: system alert evaluation failed: {exc}", file=sys.stderr)
    tick_profile.record("alerts", time.perf_counter() - _t_alerts)

    # Schedule new tasks if resources allow (one budget across all projects).
    # D9: recovering from a pressure stop — the victim's memory is not
    # reclaimed synchronously, so admitting now would size the next task
    # against memory that is still held (F7). Ordinary tasks skip; force_run
    # (UI Force / `tq force`) still goes through admission.
    try:
        from tqdaemon.queries import cancel_dead_dependents, cancel_negative_dependents

        cancel_dead_dependents(conn, home, cfg)
        cancel_negative_dependents(conn, home, cfg)
    except Exception as _cde:  # noqa: BLE001 - dependency sweep must not stop the tick
        print(f"[queue] {_ts()} warn: dependency-cancel sweep failed: {_cde}", file=sys.stderr)
    try:
        _preempt_scavenger(conn, home, active_runs, st.scav_state, cfg, now)
    except Exception as _spe:  # noqa: BLE001 - scavenger preemption must not stop the tick
        print(f"[queue] {_ts()} warn: scavenger preempt failed: {_spe}", file=sys.stderr)
    try:
        _preempt_for_priority(conn, home, active_runs, st, cfg)
    except Exception as _ppe:  # noqa: BLE001 - priority preemption must not stop the tick
        print(f"[queue] {_ts()} warn: priority preempt failed: {_ppe}", file=sys.stderr)
    with tick_profile.phase("admission"):
        st.cooldown_logged = _run_local_admission(
            conn,
            home,
            st.projects,
            active_runs,
            system_info,
            cfg,
            st.graceful_stop,
            env.is_shutdown(),
            now=now,
            admit_frozen_until=st.admit_frozen_until,
            cooldown_logged=st.cooldown_logged,
            reservation_state=st.reservation_state,
            cpu_ema=st.cpu_ema,
        )

    # Hourly maintenance runs on its own thread + connection: retention deletes and log
    # rotation must not stall the scheduler tick.
    if now - st.last_history_prune > 3600:
        st.last_history_prune = now
        _start_hourly_maintenance(env.home)
    return True


_MIN_FULL_TICK_GAP_SEC = 1.0


def idle_wait_and_fast_admit(env: TickEnv, st: TickState) -> None:
    """Wait for the next tick; a wake (finished run / YAML change) reaps and admits at once."""
    conn, home = env.conn, env.home
    active_runs, system_info = env.active_runs, env.system_info
    cfg = st.cfg

    # F-001: stamp wall time at the start of the idle wait so the next
    # tick's gap measures only the wait, not this tick's own work (a slow
    # tick, e.g. a 30 s graceful stop, must not look like a host sleep).
    st.last_wall = time.time()
    if sched_wake.wait_or_timeout(st.interval):
        sched_wake.clear()
        if not env.is_shutdown() and not env.host_sleeping() and not env.lease_lost.is_set():
            # T-200: YAML wake must sync before admit so new tasks are visible.
            if env.sync_requested.is_set():
                _resync(env, st, full=False)
            st.cooldown_logged = _fast_reap_and_admit(
                conn,
                home,
                st.projects,
                active_runs,
                system_info,
                cfg,
                st.graceful_stop,
                env.is_shutdown(),
                admit_frozen_until=st.admit_frozen_until,
                cooldown_logged=st.cooldown_logged,
                reservation_state=st.reservation_state,
                cpu_ema=st.cpu_ema,
                frozen_alerted=st.frozen_alerted,
            )
            # Frequent wakes (finished runs, YAML events, probes) used to chain full ticks back to
            # back; keep at least _MIN_FULL_TICK_GAP_SEC between the wait start and the next tick.
            gap = _MIN_FULL_TICK_GAP_SEC - (time.time() - st.last_wall)
            if gap > 0 and not env.is_shutdown():
                time.sleep(gap)
            # F-193: long fast-admit must not look like host-sleep on next tick.
            st.last_wall = time.time()


def _detach_adoptable_runs(active_runs: dict[RunKey, ActiveRun]) -> list[RunKey]:
    """Drop live wrapper-started runs from supervision without stopping them (DB stays running)."""
    kept: list[RunKey] = []
    for key, run in list(active_runs.items()):
        if not getattr(run, "adoptable", False) or run.proc is None or run.proc.poll() is not None:
            continue
        del active_runs[key]
        kept.append(key)
        try:
            if run._log_file:
                run._log_file.write(f"[{time.strftime('%H:%M:%S')}] [queue] daemon restarting; task left running\n")
                run._log_file.close()
        except OSError:
            pass
        print(f"[queue] {_ts()} shutdown: left {task_key(*key)} running for the next daemon", flush=True)
    return kept


def _stop_and_finalize_all(active_runs: dict[RunKey, ActiveRun]) -> None:
    """Stop every active run (in parallel); finalize each as interrupted/completed."""

    def _safe_stop(run) -> None:
        try:
            run.stop()
        except Exception as _e:  # noqa: BLE001 - shutdown continues with the other runs
            print(f"[queue] {_ts()} warn: shutdown stop failed: {_e}", file=sys.stderr)

    def _exited_before_stop(run) -> int | None:
        """Exit code of a run that finished on its own before shutdown signalled it, else None."""
        proc = getattr(run, "proc", None)
        try:
            return proc.poll() if proc is not None else None
        except Exception:  # noqa: BLE001 - a broken handle just means "still ours to stop"
            return None

    def _shutdown_one(key, run, pre_exit: int | None) -> None:
        # run.stop() already happened (in parallel); finalize uses the shared
        # DB connection so it must stay on this thread.
        # F-043: don't overwrite completed status when the subprocess finished on its own
        # between the collect pass and shutdown. Only an exit observed *before* we sent the
        # stop counts: a task that traps SIGTERM and exits 0 was still killed by us, so it is
        # interrupted, never completed (that would wrongly release its dependents).
        if pre_exit is not None:
            _final_status = STATUS_COMPLETED if pre_exit == 0 else STATUS_INTERRUPTED
        else:
            _final_status = STATUS_INTERRUPTED
        run.stop_reason = run.stop_reason or "daemon_shutdown"
        # F-101: only_if_running=True prevents clobbering a run already finalized
        # (e.g. with status=failed) if the reader thread completed it between the
        # last _collect_finished_runs pass and shutdown.
        # E5: retry finalize up to 3 times with 0.5s backoff on transient DB errors.
        for _fin_attempt in range(3):
            try:
                run.finalize(_final_status, stopped_by="tq", only_if_running=True)
                break
            except Exception as _fe:  # noqa: BLE001 - shutdown finalize retries any error
                if _fin_attempt < 2:
                    time.sleep(0.5)
                else:
                    print(
                        f"[queue] {_ts()} warn: shutdown finalize {task_key(*key)} failed after 3 attempts: {_fe}",
                        file=sys.stderr,
                    )

    # Stop process trees in parallel so N runs do not cost N x graceful_stop_sec.
    _items = list(active_runs.items())
    _pre_exit = {_k: _exited_before_stop(_r) for _k, _r in _items}
    if len(_items) > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(8, len(_items))) as _ex:
            list(_ex.map(lambda kr: _safe_stop(kr[1]), _items))
    elif _items:
        _safe_stop(_items[0][1])
    for _k, _r in _items:
        _shutdown_one(_k, _r, _pre_exit[_k])


def _keys_to_requeue(conn: sqlite3.Connection, active_runs: dict[RunKey, ActiveRun]) -> list[RunKey]:
    """Runs that only the shutdown is stopping: no one asked for their task to stop."""
    sql = (
        "SELECT 1 FROM tasks WHERE project = ? AND task_id = ? AND status = 'running' AND stop_requested = 0 "
        "AND COALESCE(execution_semantics, '') != 'at_most_once'"
    )
    try:
        return [key for key in active_runs if conn.execute(sql, key).fetchone() is not None]
    except sqlite3.Error as exc:  # the shutdown must go on; those tasks stay interrupted
        print(f"[queue] {_ts()} warn: shutdown cannot re-queue tasks: {exc}", file=sys.stderr)
        return []


def _requeue_after_shutdown(conn: sqlite3.Connection, keys: list[RunKey]) -> None:
    """Put the tasks the shutdown interrupted back in the queue; the next daemon starts them again."""
    try:
        moved = [k for k in keys if transition_task(conn, *k, to=STATUS_QUEUED, from_=STATUS_INTERRUPTED)]
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        print(f"[queue] {_ts()} warn: shutdown could not re-queue tasks: {exc}", file=sys.stderr)
        return
    for key in moved:
        print(f"[queue] {_ts()} shutdown: re-queued {task_key(*key)}", flush=True)


def _recover_previous_session(
    conn: sqlite3.Connection,
    home: Path,
    projects: dict,
    active_runs: dict,
    *,
    instance_id: str,
    lease_epoch: int | None,
) -> None:
    """Startup: adopt live wrapper runs into ``active_runs``, re-queue orphans, reclaim expired
    remote leases and rebuild gpu.lock from what is still running."""
    # Re-queue tasks and close stale run records left by a previous daemon session.
    # Also SIGTERM/SIGKILL any local orphan PIDs recorded on those runs.
    cfg0 = get_config(conn)
    grace0 = float(cfg0.get("graceful_stop_sec", 30))
    if int(cfg0.get("admission_drain", 0) or 0):  # drain lasts until the next daemon start
        set_config(conn, "admission_drain", 0)
        print(f"[queue] {_ts()} startup: drain mode turned off", flush=True)
    # Wave 7: wrapper-started runs left by the previous daemon are adopted, not reaped. A keep-runs
    # marker the previous daemon never consumed (killed rather than signalled) is cleared here, so a
    # later `tq stop-daemon` still stops tasks.
    from tqdaemon.adopt import consume_keep_runs as _clear_keep_runs

    _clear_keep_runs(home)
    active_runs.update(adopt_live_runs(conn, home, projects, graceful_sec=grace0))
    _orphan_keys: list[str] = []
    n_orphans = requeue_orphaned_running(
        conn,
        reason="orphan",
        graceful_sec=grace0,
        keep_run_ids=frozenset(int(r.run_id) for r in active_runs.values()),
        out_tasks=_orphan_keys,
    )
    if n_orphans:
        insert_daemon_event(
            conn,
            DAEMON_EVENT_ORPHAN_REQUEUE,
            pid=os.getpid(),
            instance_id=instance_id,
            epoch=lease_epoch,
            detail={"orphans": n_orphans, "tasks": _orphan_keys[:50]},
        )
        print(f"[queue] {_ts()} startup: re-queued {n_orphans} orphaned task(s)", flush=True)

    for key in requeue_killed_outside(conn, now=time.time()):
        print(f"[queue] {_ts()} startup: re-queued {key}: Windows ended its last run from outside tq", flush=True)

    # I-17: also reclaim any remote tasks whose leases expired during downtime
    from tqdaemon.db import reclaim_expired_leases as _reclaim

    heartbeat0 = float(cfg0.get("heartbeat_sec", 30))
    stale_remote = _reclaim(conn, heartbeat_sec=heartbeat0)
    if stale_remote:
        print(f"[queue] {_ts()} startup: reclaimed {len(stale_remote)} stale remote lease(s)", flush=True)

    # F-241: scrub stale gpu.lock pids, then rebuild from adopted local GPU runs.
    try:
        from tqdaemon.gpu_lock import holders_from_active_runs, scrub_stale, sync_from_holders

        n_stale = scrub_stale(home)
        sync_from_holders(home, holders_from_active_runs(active_runs))
        if n_stale:
            print(f"[queue] {_ts()} startup: scrubbed {n_stale} stale gpu.lock holder(s)", flush=True)
    except Exception:  # noqa: BLE001 - lock file is advisory
        _log.debug("gpu.lock startup scrub failed", exc_info=True)


def _daemon_shutdown(
    conn: sqlite3.Connection,
    home: Path,
    active_runs: dict,
    *,
    watchdog_observer: Any,
    pid_path: Path,
    clean_path: Path,
    instance_id: str,
    lease_epoch: int | None,
) -> None:
    """Orderly exit after the main loop: stop the file watcher, stop (or hand over) local runs,
    drop the PID file, mark a clean shutdown and release the master lease."""
    from tqdaemon.power import set_prevent_sleep

    set_prevent_sleep(False)

    if watchdog_observer is not None:
        try:
            watchdog_observer.stop()
            watchdog_observer.join(timeout=2)
        except Exception:  # noqa: BLE001 - third-party watchdog observer at shutdown
            _log.debug("file watcher stop failed", exc_info=True)

    # `tq restart` with adoptable (wrapper-started) runs: leave them running for the next daemon.
    from tqdaemon.adopt import consume_keep_runs

    if consume_keep_runs(home):
        _detach_adoptable_runs(active_runs)
    # Graceful shutdown: stop all running tasks
    print(f"[queue] {_ts()} shutdown: stopping running tasks", flush=True)
    try:
        interrupted = _keys_to_requeue(conn, active_runs)
        _stop_and_finalize_all(active_runs)
        _requeue_after_shutdown(conn, interrupted)
        # F-241: drop holders whose pids we just killed; keep adoptable (still-live) ones.
        try:
            from tqdaemon.gpu_lock import scrub_stale

            scrub_stale(home)
        except Exception:  # noqa: BLE001 - lock file is advisory
            _log.debug("gpu.lock shutdown scrub failed", exc_info=True)
    finally:
        pid_path.unlink(missing_ok=True)
    try:
        clean_path.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), encoding="utf-8")
    except OSError as exc:
        print(f"[queue] {_ts()} warn: could not write daemon.clean: {exc}", file=sys.stderr)
    try:
        if release_master_lease(conn, instance_id):
            print(f"[queue] {_ts()} master lease released", flush=True)
    except sqlite3.Error as exc:
        print(f"[queue] {_ts()} warn: could not release master lease: {exc}", file=sys.stderr)
    try:
        insert_daemon_event(
            conn,
            DAEMON_EVENT_CLEAN_SHUTDOWN,
            pid=os.getpid(),
            instance_id=instance_id,
            epoch=lease_epoch,
        )
    except sqlite3.Error as exc:
        print(f"[queue] {_ts()} warn: could not record clean_shutdown: {exc}", file=sys.stderr)
    print(f"[queue] {_ts()} daemon exited", flush=True)


def run_daemon(home: Path, *, claim_master: bool = False) -> None:  # noqa: C901 - D3 residual (tick extracted; loop body still large)
    home.mkdir(parents=True, exist_ok=True)
    pid_path = tqconfig.pid_path(home)
    clean_path = tqconfig.clean_shutdown_path(home)

    conn = open_db(tqconfig.db_path(home))

    if raise_daemon_priority(str(get_config(conn).get("daemon_cpu_priority", "above_normal"))):
        print(f"[queue] {_ts()} daemon priority: above normal (tasks run below it)", flush=True)

    boot = classify_daemon_boot(home, conn)
    if boot.prev_alive:
        print(
            f"[queue] {_ts()} ERROR: daemon.pid points to live pid={boot.prev_pid}; "
            "refusing to start (stop the other master first)",
            file=sys.stderr,
            flush=True,
        )
        sys.exit(1)

    if boot.dirty:
        insert_daemon_event(
            conn,
            DAEMON_EVENT_DIRTY_RESTART,
            pid=os.getpid(),
            detail={
                "prev_pid": boot.prev_pid,
                "had_clean": boot.had_clean,
                "last_kind": boot.last_kind,
                "host_restarted_at": boot.host_restarted_at,
            },
        )
        print(
            f"[queue] {_ts()} dirty restart detected "
            f"(prev_pid={boot.prev_pid}, had_clean={boot.had_clean}, last_kind={boot.last_kind})"
            + (f": the computer restarted at {boot.host_restarted_at}" if boot.host_restarted_at else ""),
            flush=True,
        )

    # F-103: include process create_time so _daemon_running can detect PID reuse.
    try:
        import psutil as _psutil

        _ct = _psutil.Process(os.getpid()).create_time()
        pid_path.write_text(f"{os.getpid()}:{_ct:.3f}")
    except (OSError, _psutil.Error):
        pid_path.write_text(str(os.getpid()))

    # W7.1/F-058: master failover lease — incarnation identity, not hostname alone

    _my_instance = new_master_instance_id()
    set_master_instance_id(_my_instance)
    _lease_epoch: int | None = None
    # Standby wait for the lease must be interruptible by SIGTERM/SIGINT; the
    # full handler is installed only after the main loop is set up.
    import threading as _threading

    _pre_stop = _threading.Event()

    def _pre_lease_sig(sig, frame):
        _pre_stop.set()

    _prev_handlers: dict = {}
    for _sn in ("SIGTERM", "SIGINT", "SIGBREAK"):
        _sg = getattr(signal, _sn, None)
        if _sg is None:
            continue
        try:
            _prev_handlers[_sg] = signal.signal(_sg, _pre_lease_sig)
        except ValueError:  # not the main thread
            pass
    _lease = MasterLease(tqconfig.db_path(home), _my_instance)
    _lease.acquire(conn, force=claim_master, pre_stop=_pre_stop)

    if _pre_stop.is_set():
        print(f"[queue] {_ts()} stop requested while waiting for master lease", flush=True)
        try:
            pid_path.unlink(missing_ok=True)
        except OSError:
            pass
        return

    row_ep = conn.execute("SELECT epoch FROM master_lease WHERE singleton=1").fetchone()
    if row_ep is not None:
        _lease_epoch = int(row_ep["epoch"] or 0)

    insert_daemon_event(
        conn,
        DAEMON_EVENT_START,
        pid=os.getpid(),
        instance_id=_my_instance,
        epoch=_lease_epoch,
        detail={"dirty": boot.dirty},
    )
    try:
        clean_path.unlink(missing_ok=True)
    except OSError:
        pass

    system_info = detect_system()
    active_runs: dict[RunKey, ActiveRun] = {}
    projects: dict[str, Project] = load_projects(home)

    _recover_previous_session(conn, home, projects, active_runs, instance_id=_my_instance, lease_epoch=_lease_epoch)

    # No blocking initial sync: the first tick starts a full pass that _drain_sync spreads over ticks, so the web UI
    # and the scheduler are up at once (the DB already holds every task from the previous run).

    # I-07: file-watch triggered sync — supplement the 60s poll with instant YAML change detection
    import threading as _threading

    _sync_requested = _threading.Event()
    _hw_refresh_now = _threading.Event()
    _watchdog_observer = None
    _queue_watches: _QueueDirWatches | None = None
    _changed_dirs: ChangedDirs | None = ChangedDirs()
    try:
        from watchdog.events import FileSystemEventHandler as _WdHandler  # type: ignore
        from watchdog.observers import Observer as _WdObserver  # type: ignore

        class _YamlWatcher(_WdHandler):
            def on_any_event(self, ev):  # type: ignore
                paths = [str(getattr(ev, a, "") or "") for a in ("src_path", "dest_path")]
                yamls = [x for x in paths if x.endswith((".yaml", ".yml"))]
                if not ev.is_directory and yamls:
                    for x in yamls:
                        _changed_dirs.add(x)
                    _sync_requested.set()
                    try:
                        from tqdaemon.sched_wake import wake_scheduler

                        wake_scheduler()
                    except Exception:  # noqa: BLE001 - scheduler wake is best-effort
                        _log.debug("scheduler wake failed", exc_info=True)

        _watchdog_observer = _WdObserver()
        _queue_watches = _QueueDirWatches(_watchdog_observer, _YamlWatcher())
        watched = _queue_watches.update(projects)
        _watchdog_observer.start()
        print(f"[queue] {_ts()} file-watch active for {watched} project queue dir(s)", flush=True)
    except ImportError:
        _changed_dirs = None
        print(f"[queue] {_ts()} watchdog not installed — using 60s poll for YAML sync", flush=True)

    _host = _HostSleepState()
    if sys.platform == "win32":
        _threading.Thread(
            target=_power_listener_main,
            kwargs={
                "home": home,
                "active_runs": active_runs,
                "host": _host,
                "hw_refresh_now": _hw_refresh_now,
                "ts": _ts,
                "task_key": task_key,
            },
            name="tq-power-listener",
            daemon=True,
        ).start()

    def _release_project_cb(name: str) -> dict:
        """F-240: drop one project's queue-dir watch so the folder can be renamed."""
        if name not in projects:
            return {"ok": False, "error": f"project {name!r} not registered"}
        if _queue_watches is None:
            return {
                "ok": True,
                "project": name,
                "watched": False,
                "note": "no file watches active (poll-only mode)",
            }
        _queue_watches.release(name, projects)
        return {"ok": True, "project": name, "released": True, "watched": True}

    def _relocate_project_cb(name: str, new_root_s: str) -> dict:
        """F-240: release → rewrite root/yaml_source → re-watch → sync; compare states."""

        if name not in projects and name not in load_projects(home):
            return {"ok": False, "error": f"project {name!r} not registered"}
        # Runs on an HTTP worker thread: never touch the tick's connection (a rollback in
        # tick recovery could discard these writes, or these commits could split a tick).
        cb_conn = open_db(tqconfig.db_path(home))
        try:
            return _relocate_with_conn(cb_conn, name, new_root_s)
        finally:
            cb_conn.close()

    def _rename_project_cb(old: str, new: str, dry_run: bool = False, keep_alias: bool = True) -> dict:
        """Rename a project id: DB + projects.yaml + files in the core, then reload registry, watches, caches, sync."""
        from tqdaemon.project_rename import RenameError, checklist, plan_rename, rename_project

        cb_conn = open_db(tqconfig.db_path(home))  # HTTP thread: never the tick's connection
        try:
            if dry_run:
                try:
                    return {**plan_rename(home, cb_conn, old, new), "dry_run": True}
                except RenameError as exc:
                    return {"ok": False, "error": str(exc)}
            if _queue_watches is not None:
                _queue_watches.release(old, projects)
            try:
                summary = rename_project(home, cb_conn, old, new, alias=keep_alias)
            except RenameError as exc:
                if _queue_watches is not None:
                    _queue_watches.clear_release(old)
                    _queue_watches.update(projects)
                return {"ok": False, "error": str(exc)}
            _replace_registry(projects, load_projects(home))
            if _queue_watches is not None:
                _queue_watches.clear_release(old)
                _queue_watches.update(projects)
            _after_rename_reset_caches()
            proj = projects.get(new)
            summary["sync"] = _sync_project(cb_conn, proj, home=home, force=True) if proj is not None else {}
            summary["checklist"] = checklist(old, new)
            return summary
        finally:
            cb_conn.close()

    def _after_rename_reset_caches() -> None:
        """Drop in-memory views keyed by the old name (project list cache, estimate cache)."""
        try:
            from tqdaemon.web import responses as _resp

            with _resp._projects_lock:
                _resp._projects_cache_by_db.clear()
                _resp._projects_cache_ts = 0.0
        except Exception:  # noqa: BLE001 - cache reset is best-effort; entries expire by TTL anyway
            _log.debug("project cache reset failed", exc_info=True)

    def _relocate_with_conn(conn, name: str, new_root_s: str) -> dict:
        from tqdaemon.project_relocate import relocate_with_conn

        return relocate_with_conn(
            home,
            conn,
            name,
            new_root_s,
            projects=projects,
            queue_watches=_queue_watches,
            replace_registry=_replace_registry,
        )

    cfg = get_config(conn)
    port = int(cfg.get("web_port", 8765))
    bind_host = str(cfg.get("bind_host") or "127.0.0.1")
    start_web_server(
        conn,
        active_runs,
        system_info,
        projects_ref=lambda: projects,
        db_path=tqconfig.db_path(home),
        port=port,
        bind_host=bind_host,
        release_project=_release_project_cb,
        relocate_project=_relocate_project_cb,
        rename_project=_rename_project_cb,
    )
    auth_on = "on" if (cfg.get("auth_token") or "") else "off"
    print(
        f"[queue] {_ts()} daemon started | pid={os.getpid()} | "
        f"projects={','.join(projects) or '(none registered)'} | "
        f"web=http://{bind_host}:{port} | auth={auth_on}",
        flush=True,
    )
    _n_gpu = len(system_info.get("gpus") or [])
    _gpu_err = system_info.get("gpu_probe_error")
    _gpu_total = float(system_info.get("gpu_vram_total_gib") or 0.0)
    if _gpu_err:
        print(
            f"[queue] {_ts()} GPU probe: {_gpu_err} "
            f"(devices={_n_gpu} total={_gpu_total:.1f} GiB"
            f"{' stale' if system_info.get('gpu_probe_stale') else ''})",
            flush=True,
        )
    else:
        print(
            f"[queue] {_ts()} GPU: {_n_gpu} device(s), {_gpu_total:.1f} GiB total",
            flush=True,
        )

    try:
        from tqdaemon.notify import winotify_available

        if not winotify_available():
            n_toast = 0
            try:
                n_toast = int(
                    conn.execute(
                        "SELECT COUNT(*) AS n FROM system_alerts WHERE enabled = 1 AND windows_toast = 1"
                    ).fetchone()["n"]
                    or 0
                )
            except sqlite3.Error:
                pass
            if n_toast > 0:
                print(
                    f"[queue] {_ts()} WARN: {n_toast} system alert(s) want Windows popup "
                    "but winotify is missing — pip install winotify "
                    "(or: pip install 'tqdaemon[toast]')",
                    flush=True,
                )
    except Exception:  # noqa: BLE001 - optional-dependency check is advisory
        _log.debug("toast dependency check failed", exc_info=True)

    shutdown = False

    # F-074: renew master_lease on a dedicated thread so a blocked scheduler
    # tick (heavy sync / SQLite busy) cannot expire fencing and 503 workers.
    _lease.start_renewal(lambda: shutdown)

    def _request_shutdown(source: str) -> None:
        nonlocal shutdown
        shutdown = True
        from tqdaemon.adopt import peek_keep_runs
        from tqdaemon.daemon_state import begin_shutdown

        begin_shutdown(keep_runs=peek_keep_runs(home))  # the web UI shows the shutdown stage
        print(f"[queue] {_ts()} shutdown requested ({source}); active_runs={len(active_runs)}", flush=True)

    def _handle_sigterm(sig, frame):
        _request_shutdown(f"signal {sig}")

    signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        signal.signal(signal.SIGINT, _handle_sigterm)
    except ValueError:  # not the main thread
        pass
    if hasattr(signal, "SIGBREAK"):  # Windows Ctrl+Break
        signal.signal(signal.SIGBREAK, _handle_sigterm)

    def _on_stop_request() -> None:
        _request_shutdown("stop request")
        sched_wake.wake_scheduler()  # not in the signal handler: Event.set there can deadlock

    stop_request.watch(home, _on_stop_request)  # Windows: no signal reaches us

    env = TickEnv(
        conn=conn,
        home=home,
        active_runs=active_runs,
        system_info=system_info,
        my_instance=_my_instance,
        sync_requested=_sync_requested,
        hw_refresh_now=_hw_refresh_now,
        lease_lost=_lease.lost,
        is_shutdown=lambda: shutdown,
        host_sleeping=lambda: _host.sleeping,
        on_registry_change=_queue_watches.update if _queue_watches is not None else None,
        changed_dirs=_changed_dirs,
    )
    st = TickState(projects)

    if _cfg_bool(get_config(conn), "sample_off_tick", True):
        env.sampler = RunSampler(
            active_runs,
            interval=lambda: st.interval,
            heartbeat=lambda: float((st.cfg or {}).get("heartbeat_sec", 30)),
        )
        env.sampler.start()
        st.hw.background = True

    from tqdaemon.tick_watchdog import TickWatchdog

    # F-268: probe own /api/status so HTTP starvation dumps threads even when ticks beat.
    _probe_host = "127.0.0.1" if bind_host in ("0.0.0.0", "::", "[::]") else bind_host  # noqa: S104 - compares, not binds

    def _tell_port_conflict(holders: list[tuple[int, str]]) -> None:
        from tqdaemon.messages import broadcast

        who = ", ".join(f"pid {p} ({c})" for p, c in holders)
        broadcast(
            home,
            "platform.port_conflict",
            title=f"tq daemon port {port} is shared with another program",
            summary=who[:200],
            body=(
                f"Another process listens on port {port}: {who}. Requests to the tq API may reach it instead "
                "(404s, 'master did not answer'). Do not retry `tq add` blindly. Stop that process, or move tqdaemon "
                "with `tq config set web_port N` (`ports.py free` picks a free port)."
            ),
        )

    _tick_wd = TickWatchdog(
        status_url=f"http://{_probe_host}:{port}/api/status",
        port=port,
        on_port_conflict=_tell_port_conflict,
    )
    _tick_wd.start()

    while not shutdown:
        _tick_wd.beat()
        try:
            with tick_profile.phase("tick_total"):
                _ticked = daemon_tick(env, st)
            tick_profile.sample_cpu()
            if not _ticked:
                time.sleep(st.interval)
                continue
            idle_wait_and_fast_admit(env, st)
        except Exception as exc:  # noqa: BLE001 - top-level tick guard keeps the daemon alive
            import traceback

            print(
                f"[queue] {_ts()} ERROR: scheduler tick failed unexpectedly: {exc} "
                "(daemon continues -- see traceback below)",
                file=sys.stderr,
            )
            traceback.print_exc()
            # Discard partial writes from the failed tick and still reap finished runs.
            _recover_after_tick_failure(conn, active_runs, home, st.frozen_alerted)
            time.sleep(st.interval)

    _tick_wd.stop()
    if env.sampler is not None:
        env.sampler.stop()
        env.sampler.join(5)
    st.usage.flush_if_due(conn, st.cfg or {}, time.monotonic(), force=True)
    _daemon_shutdown(
        conn,
        home,
        active_runs,
        watchdog_observer=_watchdog_observer,
        pid_path=pid_path,
        clean_path=clean_path,
        instance_id=_my_instance,
        lease_epoch=_lease_epoch,
    )


def _stop_standby_server(thread: Any) -> None:
    server = getattr(thread, "server", None)
    if server is None:
        return
    try:
        server.shutdown()
        server.server_close()
    except OSError:
        pass
    thread.join(timeout=5)


def run_standby(home: Path, *, port: int = 8765, bind_host: str = "127.0.0.1") -> bool:
    """W7.3: Standby daemon mode — open DB, serve /api/status + /api/import only.

    Does NOT claim the master lease, does NOT schedule tasks.
    Safe to run alongside or after a master daemon for inspection or hot-standby.

    Returns True if a promote signal was received (caller should run_daemon next).
    """
    import signal as _signal
    import threading as _threading

    home.mkdir(parents=True, exist_ok=True)
    conn = open_db(tqconfig.db_path(home))

    print(f"[standby] {_ts()} starting standby on {bind_host}:{port}", flush=True)

    _promote_event = _threading.Event()

    from tqdaemon.web import start_standby_server

    standby_thread = start_standby_server(conn, home, port=port, bind_host=bind_host, promote_event=_promote_event)

    shutdown = False

    def _handle_sig(sig, frame):
        nonlocal shutdown
        shutdown = True

    _signal.signal(_signal.SIGTERM, _handle_sig)
    if hasattr(_signal, "SIGBREAK"):
        _signal.signal(_signal.SIGBREAK, _handle_sig)

    try:
        while not shutdown and not _promote_event.is_set():
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        # Free the port and the DB connection: a promote runs run_daemon on the same port next,
        # and bind_exclusive would fail after 15 s while this server still held it.
        _stop_standby_server(standby_thread)
        try:
            conn.close()
        except sqlite3.Error:
            pass

    if _promote_event.is_set():
        print(f"[standby] {_ts()} promote received — transitioning to master", flush=True)
        return True
    print(f"[standby] {_ts()} standby exited", flush=True)
    return False


def main(argv: list[str] | None = None) -> int:
    # Ensure stdout/stderr tolerate non-ASCII even when piped to a cp1252 log file.
    import io

    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)
    # Module loggers (migrations, notify, runner, system_alerts, ...) were silently dropped:
    # route them to stderr, which `tq start` sends to daemon.log next to the [queue] lines.
    import logging

    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="[%(name)s] %(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if gone := drop_agent_session_env(os.environ):
        print(f"[queue] {_ts()} started from a coding agent's session: {len(gone)} of its settings dropped", flush=True)

    parser = argparse.ArgumentParser(description="tqdaemon daemon")
    parser.add_argument("--home", default=None, help="State home (default: ~/.tqdaemon or $TQDAEMON_HOME)")
    parser.add_argument("--claim-master", action="store_true", help="Force-claim the master lease; requires --force")
    parser.add_argument(
        "--force", action="store_true", help="Required with --claim-master to prevent accidental takeover"
    )
    parser.add_argument(
        "--standby",
        action="store_true",
        help="W7.3: run in standby mode (no scheduling, no lease, serves /api/status + /api/import)",
    )
    parser.add_argument("--port", type=int, default=8765, help="HTTP port (default 8765)")
    parser.add_argument("--bind", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    args = parser.parse_args(argv)

    if args.claim_master and not args.force:
        print("error: --claim-master requires --force to prevent accidental lease takeover", file=sys.stderr)
        return 1

    home = Path(args.home) if args.home else tqconfig.state_home()

    def _body() -> None:
        if args.standby:
            promoted = run_standby(home, port=args.port, bind_host=args.bind)
            if promoted:
                # W7.2: promote signal received from master-migrate; claim the lease and run.
                run_daemon(home, claim_master=True)
        else:
            run_daemon(home, claim_master=args.claim_master)

    run_logged(_body)
    return 0


if __name__ == "__main__":
    run_and_exit(main)
