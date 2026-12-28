"""Subprocess lifecycle management for queue tasks.

Each ActiveRun wraps one running task process, streams its output to a log file,
parses (XX.X%) progress lines, and handles graceful stop. Tasks run with
cwd = their project's root.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import psutil

from tqdaemon.jsonutil import json_list

_log = logging.getLogger(__name__)

from tqdaemon import config as tqconfig
from tqdaemon._db_runs import update_run_metrics, update_run_progress
from tqdaemon._db_tasks import (
    clear_control_file,
    write_control_action,
)
from tqdaemon.db import get_config, open_db
from tqdaemon.git_state import capture_git_state
from tqdaemon.gpu_power import RunPower, read_cards, shared_cards
from tqdaemon.log_issues import (
    classify_log_line,
    empty_log_counts,
    merge_metrics_payload,
    note_progress,
    record_metric_samples,
)
from tqdaemon.platform_proc import job_cpu_seconds, spawn_with_guard, terminate_guarded
from tqdaemon.reap import kill_process_tree
from tqdaemon.resources import (
    parse_json_list,
    parse_json_obj,
    sidecar_name_hints,
    task_requires_gpu,
)
from tqdaemon.rows import row_get, row_resources
from tqdaemon.run_outcome import Followup, RunOutcome, emit_retrying
from tqdaemon.taskspec import RESERVED_TASK_ENV

_PCT_RE = re.compile(r"\((\d+(?:\.\d+)?)%\)")
_TQ_METRIC_RE = re.compile(r"^TQ_METRIC\s+(\{.+\})\s*$")
TQ_CHECKPOINT_LINE = "TQ_CHECKPOINT"  # printed by the clients after a checkpoint write
# W4.6: cpu_count never changes — cache it once at import time.
_CPU_COUNT: int = psutil.cpu_count(logical=True) or 1
_CPU_NEW_SLACK_SEC = 1.0  # clock rounding between a process start and our scan
_CPU_SEEN_KEEP_SEC = 600.0  # a process missed for less than this continues where it was


def build_process_children_map() -> dict[int, list[int]]:
    """F-081: one parent→children map for shared tree walks.

    Uses psutil's single-snapshot ``ppid_map()`` (Windows/Linux): ``process_iter`` opens every
    process and took ~50 s for 700 processes on a busy Windows host, stalling the tick.
    """
    children: dict[int, list[int]] = {}
    fast = getattr(getattr(psutil, "_psplatform", None), "ppid_map", None)
    if fast is not None:
        try:
            for pid, ppid in fast().items():
                children.setdefault(int(ppid), []).append(int(pid))
            return children
        except Exception:  # noqa: BLE001 - private API: fall back to the portable scan
            children = {}
    try:
        for p in psutil.process_iter(["pid", "ppid"]):
            try:
                info = p.info
                pid = info.get("pid")
                ppid = info.get("ppid")
                if pid is None or ppid is None:
                    continue
                children.setdefault(int(ppid), []).append(int(pid))
            except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError, ValueError):
                continue
    except (psutil.Error, OSError):
        return {}
    return children


def _descendant_pids(root_pid: int, children_map: dict[int, list[int]]) -> list[int]:
    out: list[int] = []
    stack = list(children_map.get(root_pid, ()))
    seen = {root_pid}
    while stack:
        c = stack.pop()
        if c in seen:
            continue
        seen.add(c)
        out.append(c)
        stack.extend(children_map.get(c, ()))
    return out


def _parse_pct(line: str) -> float | None:
    m = _PCT_RE.search(line)
    return float(m.group(1)) if m else None


def preflight(command: Path, requires_paths: tuple[Path, ...]) -> str | None:
    """Return an error string if the command or a required path is missing."""
    cmd_str = str(command)
    if not command.is_file() and shutil.which(cmd_str) is None:
        return f"command not found: {command}"
    for req in requires_paths:
        if not req.exists():
            return f"missing required path: {req}"
    return None


MAX_METRIC_KEYS = 64  # distinct TQ_METRIC keys kept per run


_TAIL_POLL_MIN_SEC = 0.05
_TAIL_POLL_MAX_SEC = 0.5


_LINE_MAX = 64 * 1024  # characters: a task that never ends its line must not fill the daemon's memory


def _store_git_state(db_path: Path, run_id: int, cwd: Path) -> None:
    state = capture_git_state(cwd)
    if state is None:
        return
    try:
        conn = open_db(db_path, migrate=False)
        try:
            conn.execute("UPDATE runs SET git_state = ? WHERE run_id = ?", (state, run_id))
            conn.commit()
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        _log.warning("git state not recorded for run %s: %s", run_id, exc)


class ActiveRun:
    """Manages a single running task subprocess."""

    def __init__(
        self,
        conn,  # sqlite3.Connection
        task_row,  # sqlite3.Row
        log_dir: Path,
        cwd: Path,
        graceful_stop_sec: float = 30,
        db_path: Path | None = None,
    ) -> None:
        self.conn = conn
        self._owner_thread = threading.get_ident()
        self._metrics_flushed_at = 0.0
        self.db_path = db_path
        self.project: str = task_row["project"]
        self.task_id: str = task_row["task_id"]
        self.task_row = task_row
        self.content_fingerprint: str | None = None  # set by the scheduler for cache: content
        self.log_dir = log_dir
        self.cwd = cwd
        self.graceful_stop_sec = graceful_stop_sec

        self.run_id: int = 0
        self.proc: subprocess.Popen | None = None
        self._guard_handle: Any = None  # B3: Job Object (Win) or pgid (POSIX)
        self.progress_pct: float | None = None
        self.last_log_line: str | None = None
        self.last_line_time: float = 0.0
        self.started_at: float = 0.0
        self._thread: threading.Thread | None = None
        self._done = threading.Event()
        self._exit_code: int | None = None
        self.peak_ram_gib: float = 0.0
        # C2: private (unshared) bytes over the same tree. RSS counts shared/mapped pages once per
        # process, so multi-process tasks over-read; recorded for comparison, not yet used for admission.
        self.peak_private_gib: float = 0.0
        self.peak_vram_gib: float = 0.0
        self.peak_cpu_pct: float = 0.0
        self.current_ram_gib: float = 0.0
        self.current_vram_gib: float = 0.0
        self.current_cpu_pct: float = 0.0
        # C4: smoothed host-percent CPU (~30 s half-life at a 5 s tick) for opt-in measured-core charging.
        self.cpu_pct_ema: float = 0.0
        # F-066: cumulative process CPU time (user+system) for usage accounting
        self.accumulated_cpu_seconds: float = 0.0
        self._flushed_cpu_seconds: float = 0.0
        self._cpu_seen: dict[tuple[int, float], tuple[float, float]] = {}  # (pid, born) -> (CPU s, last seen)
        self._cpu_scan_at: float | None = None
        self._job_cpu_base: float | None = 0.0  # added to the job's own total; None: taken from the next reading
        self.stop_reason: str | None = None  # stop_requested | wall_clock_cap | ram_hard
        self._pid_create_time: float | None = None
        self._stop_in_progress: bool = False
        self.last_metrics: dict = {}  # R8: last seen TQ_METRIC values
        self.last_checkpoint_at: float | None = None  # wall time of the last TQ_CHECKPOINT line
        self.metric_series: dict[str, list] = {}  # numeric TQ_METRIC samples for the drawer sparkline
        self.suspend_requested_at: float | None = None
        # preempt_mode at_checkpoint: extra control fields and a longer wait before the forced stop
        self.suspend_extra: dict[str, Any] = {}
        self.suspend_grace_min: float = 0.0
        self._psutil_procs: dict[int, psutil.Process] = {}
        self._last_history_ts: float = 0.0
        self._pending_history_sample: tuple | None = None
        # F-035: initialize before start() so exception handler doesn't AttributeError
        self._log_file = None
        self._log_lock = threading.Lock()  # F-416: close/write vs reader / stop threads
        self._log_path: Path | None = None
        self._tail_log: bool = False
        # adopt_on_restart: start through tqdaemon.run_wrapper so a restarted daemon can adopt the run.
        self.adoptable: bool = False
        self._exit_file: Path | None = None
        self._tail_from_end: bool = False  # adopted: earlier output was already processed
        # Progress sanity (active CPU time)
        self.last_active_cpu_sec: float | None = None
        self.last_active_change_time: float = 0.0
        self._sanity_prev_pct: float | None = None
        self._sanity_prev_active: float | None = None
        # GPU utilization EMA (device-level %; updated by update_resources)
        self.gpu_util_ema: float | None = None  # None until first sample
        self._gpu_util_samples: int = 0
        self.current_gpu_util_pct: float | None = None
        self.gpu_power = RunPower()  # power limit, draw and throttled time of the card (tqdaemon.gpu_power)
        # RSS trend detection: rolling window of (timestamp, rss_gib) samples, max 10 min at 10s/sample
        self._rss_window: collections.deque[tuple[float, float]] = collections.deque(maxlen=60)
        self._rss_leak_warned: bool = False  # avoid flooding the log
        self._gpu_cpu_warned: bool = False  # "likely running on CPU" printed once per run
        self._gpu_util_warned: bool = False  # low GPU-util EMA printed once per run
        keys = task_row.keys() if hasattr(task_row, "keys") else []
        self._task_resources = parse_json_obj(task_row["resources"] if "resources" in keys else {})
        self._requires_services = parse_json_list(task_row["requires_services"] if "requires_services" in keys else [])
        self._gpu_hints = sidecar_name_hints(self._task_resources, self._requires_services)
        self._needs_gpu_probe = task_requires_gpu(self._task_resources) or bool(self._gpu_hints)
        self.log_counts = empty_log_counts()

    @classmethod
    def adopt(
        cls,
        conn,
        task_row,
        run_row,
        log_dir: Path,
        cwd: Path,
        graceful_stop_sec: float = 30,
        db_path: Path | None = None,
    ) -> ActiveRun:
        """Supervise a wrapper-started run left by a previous daemon (see tqdaemon.adopt).

        Tails the log from its current end, polls the pid, and takes the exit code from the
        wrapper's exit file, so the run finalizes exactly as if this daemon had started it.
        """
        from datetime import datetime

        from tqdaemon.adopt import AdoptedProc, exit_file_for

        run = cls(conn, task_row, log_dir, cwd, graceful_stop_sec=graceful_stop_sec, db_path=db_path)
        run.run_id = int(run_row["run_id"])
        run.adoptable = True
        run._log_path = Path(run_row["log_path"])
        run._exit_file = exit_file_for(run._log_path)
        run._tail_log = True
        run._tail_from_end = True
        ct = run_row["pid_create_time"]
        run._pid_create_time = float(ct) if ct is not None else None
        run.proc = AdoptedProc(  # type: ignore[assignment]
            int(run_row["pid"]),
            run._pid_create_time,
            run._exit_file,
            run_id=run.run_id,
        )
        run._guard_handle = getattr(run.proc, "_guard", None)
        run.gpu_power = RunPower(row_get(run_row, "gpu_power_json"))
        run._job_cpu_base = None  # what it used under the previous daemon is already recorded
        try:
            started = datetime.fromisoformat(str(run_row["started_at"]).replace("Z", "+00:00"))
            run.started_at = time.monotonic() - max(0.0, time.time() - started.timestamp())
        except (TypeError, ValueError):
            run.started_at = time.monotonic()
        run.progress_pct = run_row["progress_pct"]
        run.last_line_time = time.monotonic()
        run._log_file = open(run._log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        run._log_file.write(
            f"[{time.strftime('%H:%M:%S')}] [queue] adopted by a restarted daemon (pid {run.proc.pid})\n"
        )
        run._thread = threading.Thread(target=run._stream_output, daemon=True, name=f"tq-adopt-{run.run_id}")
        run._thread.start()
        return run

    def _get_psutil_proc(self, pid: int) -> psutil.Process:
        """Return a cached psutil.Process for pid (creates on first access).

        Reusing the same object across calls is required for cpu_percent(interval=None)
        to return a meaningful value: the first call on a fresh Process object always
        returns 0.0 because there is no prior sample to diff against.
        """
        if pid not in self._psutil_procs:
            self._psutil_procs[pid] = psutil.Process(pid)
        return self._psutil_procs[pid]

    def _evict_dead_psutil_procs(self, live_pids: set[int]) -> None:
        """Remove cached Process objects for PIDs that are no longer alive."""
        dead = [pid for pid in self._psutil_procs if pid not in live_pids]
        for pid in dead:
            del self._psutil_procs[pid]

    def rss_growth_rate_gib_per_hour(self, min_samples: int = 6) -> float | None:
        """Estimate RSS growth rate (GiB/hour) via OLS over the rolling window.

        Returns None if the window is too short.  A positive result means RSS is
        trending upward; a negative result means it is shrinking or flat.

        Uses plain OLS (no numpy dependency) over at most 60 samples (~10 min).
        min_samples=6 requires at least ~1 minute of data before a result is given.
        """
        samples = list(self._rss_window)
        if len(samples) < min_samples:
            return None
        t0 = samples[0][0]
        xs = [s[0] - t0 for s in samples]
        ys = [s[1] for s in samples]
        n = len(xs)
        sx = sum(xs)
        sy = sum(ys)
        sxx = sum(x * x for x in xs)
        sxy = sum(x * y for x, y in zip(xs, ys))
        denom = n * sxx - sx * sx
        if denom == 0:
            return None
        slope_per_sec = (n * sxy - sx * sy) / denom
        return slope_per_sec * 3600.0  # convert to GiB/hour

    def _read_job_cpu(self) -> bool:
        """Take the CPU total Windows keeps for the run's job; False where there is none (POSIX, adopted runs).

        Exact: it includes processes that started and ended between two samples. Sampling alone missed a quarter
        of the CPU time of a task that replaces its workers every few seconds.
        """
        total = job_cpu_seconds(getattr(self, "_guard_handle", None))
        if not total:  # 0: the process could not be put into the job
            return False
        if self._job_cpu_base is None:
            self._job_cpu_base = self.accumulated_cpu_seconds - total
        # An absolute value, so the sampler and the reaper thread may both read it.
        self.accumulated_cpu_seconds = max(self.accumulated_cpu_seconds, self._job_cpu_base + total)
        return True

    def _accumulate_cpu_times(self, processes: list, now: float | None = None) -> None:
        """Advance ``accumulated_cpu_seconds`` by what the run used since the last scan.

        From the job's own total, else per process, not as one sum: a process missed by one scan and seen again used to add its whole life once
        more (144 core-hours in one hour on 22 threads). A process that is new to us but older than the last scan is
        only a starting point - it was missed before, or a reused parent pid brought a stranger in.
        """
        if self._read_job_cpu():
            return
        wall = time.time() if now is None else now
        last_scan, self._cpu_scan_at = self._cpu_scan_at, wall
        used = 0.0
        for p in processes:
            try:
                proc = self._get_psutil_proc(p.pid)
                born = float(proc.create_time())
                t = proc.cpu_times()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            total = float(t.user) + float(t.system)
            seen = self._cpu_seen.get((p.pid, born))
            if seen is not None:
                used += max(0.0, total - seen[0])
            elif last_scan is not None and born >= last_scan - _CPU_NEW_SLACK_SEC:
                used += total
            self._cpu_seen[(p.pid, born)] = (total, wall)
        if last_scan is not None:
            self.accumulated_cpu_seconds += min(used, _CPU_COUNT * max(0.0, wall - last_scan + _CPU_NEW_SLACK_SEC))
        for key in [k for k, (_, at) in self._cpu_seen.items() if wall - at > _CPU_SEEN_KEEP_SEC]:
            del self._cpu_seen[key]

    def drain_cpu_seconds(self) -> float:
        """Return CPU-seconds since last drain and mark them flushed."""
        self._read_job_cpu()  # up to now, also for a run that has just ended
        delta = max(0.0, self.accumulated_cpu_seconds - self._flushed_cpu_seconds)
        self._flushed_cpu_seconds = self.accumulated_cpu_seconds
        return delta

    def start(self, *, use_resume: bool) -> str | None:
        """Start the subprocess. Returns error string on preflight failure, else None."""
        from tqdaemon.platform_utils import pythonw_if_available, resolve_command

        try:
            # F-368: anything raised before the claim fails only this task (preflight path),
            # never the whole admission tick.
            command = pythonw_if_available(resolve_command(self.task_row["command"], self.cwd))
            requires_raw = json_list(self.task_row["requires_paths"])
            requires = [Path(p) if Path(p).is_absolute() else self.cwd / p for p in requires_raw]
            err = preflight(command, tuple(requires))
            if err:
                return err

            argv_tail, args_override_raw, err = self._resolve_argv_tail(use_resume)
            if err:
                return err
            argv = [str(command), *argv_tail]
            log_path = self._unique_log_path()
        except Exception as exc:  # noqa: BLE001 - pre-claim failure is this task's preflight error
            return f"start preparation failed: {exc}"

        from tqdaemon.db import claim_and_insert_local_run

        try:
            # F-088: claim + insert_run in one BEGIN IMMEDIATE (no running-without-run window).
            run_id = claim_and_insert_local_run(
                self.conn,
                self.project,
                self.task_id,
                str(log_path),
                clear_args_override=bool(args_override_raw),
            )
            if run_id is None:
                return "task already claimed (not queued)"
            self.run_id = run_id
            # (F-405: claim_and_insert_local_run already cleared last_error_code and block_reason.)
            self.started_at = time.monotonic()

            self._log_path = log_path
            self._tail_log = False
            # Create/truncate the log, then reopen for parent messages (append).
            with open(log_path, "w", encoding="utf-8", errors="replace"):
                pass
            self._log_file = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
            if self._needs_gpu_probe:
                # Where the driver's counters stood at the start; saved now, so that a daemon restart before the first
                # heartbeat does not lose it.
                self.gpu_power.note(read_cards(), using=False)
                self._save_gpu_power(self.conn)
                self.conn.commit()
            self._spawn(argv, self._child_env(), log_path)
            self._thread = threading.Thread(target=self._stream_output, daemon=True)
            self._thread.start()
            self._record_pid()
            self._record_fingerprint()
            self._record_git_state()
            self._notify_started()
            return None
        except Exception as exc:  # noqa: BLE001 - any error after the claim must fail the claimed run, not leak it
            if not self.run_id and self.proc is None:
                # F-369: the claim itself raised (e.g. database is locked): transient, retry next tick.
                return f"claim failed (retry next tick): {exc}"
            return self._fail_start(f"start failed after claim: {exc}")

    def _resolve_argv_tail(self, use_resume: bool) -> tuple[list, str | None, str | None]:
        """(argv tail, raw one-shot override, error). R2: a `tq retry --set` override wins."""
        from tqdaemon.db import clear_args_override

        args_override_raw = self.task_row["args_override"] if "args_override" in self.task_row.keys() else None
        if args_override_raw:
            try:
                argv_tail = json.loads(args_override_raw)
                if not isinstance(argv_tail, list):
                    raise ValueError("not a JSON list")
            except ValueError as exc:
                # Bad one-shot override: clear it so the next attempt is not wedged,
                # and fail this start rather than silently running the old args.
                clear_args_override(self.conn, self.project, self.task_id)
                return [], None, f"invalid args_override ({exc}); cleared — re-run tq retry --set"
            return argv_tail, args_override_raw, None
        args_key = "resume_args" if use_resume and self.task_row["resume_args"] else "args"
        return json_list(self.task_row[args_key]), None, None

    def _unique_log_path(self) -> Path:
        ts = time.strftime("%Y%m%dT%H%M%S")
        log_path = self.log_dir / f"{self.task_id}_{ts}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        # Two starts in the same second must not truncate the earlier run's log.
        _n = 1
        while log_path.exists():
            log_path = self.log_dir / f"{self.task_id}_{ts}_{_n}.log"
            _n += 1
        return log_path

    def _child_env(self) -> dict[str, str]:
        """Environment for the task: control-file variables, operator, then the task's env: block
        (which may not override the TQ_* control variables)."""
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("PYTHONIOENCODING", "utf-8")
        # Cooperative control (Slice Client)
        home = Path(self.db_path).parent if self.db_path else tqconfig.state_home()
        ctrl = tqconfig.control_path(home, self.project, self.task_id)
        tqconfig.controls_dir(home).mkdir(parents=True, exist_ok=True)
        if not ctrl.exists():
            ctrl.write_text("{}", encoding="utf-8")
        env["TQ_HOME"] = str(home)
        env["TQ_PROJECT"] = self.project
        env["TQ_TASK_ID"] = self.task_id
        env["TQ_CONTROL_FILE"] = str(ctrl)
        self._metrics_file = Path(home) / "controls" / f"metrics-{self.run_id}.jsonl"
        self._metrics_file.parent.mkdir(parents=True, exist_ok=True)
        self._metrics_file.unlink(missing_ok=True)
        self._metrics_offset = 0
        env["TQ_METRICS_PATH"] = str(self._metrics_file)
        # The daemon may have been started from an operator's shell: its own TQ_OPERATOR says nothing about this task.
        env.pop("TQ_OPERATOR", None)
        if self.task_row is not None and (owner := row_get(self.task_row, "started_by")):
            env["TQ_OPERATOR"] = str(owner)

        # Merge task-level env overrides (from YAML env: block).
        # F-128 slim admit rows omit ``env`` — sqlite3.Row raises IndexError (not KeyError).
        task_env = getattr(self, "task_row", None)
        if task_env is not None:
            try:
                _task_env_raw = row_get(task_env, "env")
                if _task_env_raw:
                    _task_env = json.loads(_task_env_raw)
                    if isinstance(_task_env, dict):
                        env.update({str(k): str(v) for k, v in _task_env.items() if str(k) not in RESERVED_TASK_ENV})
            except (KeyError, IndexError, TypeError, ValueError):
                pass
        return env

    def _spawn(self, argv: list, env: dict[str, str], log_path: Path) -> None:
        """Start the child under the kill-on-close guard.

        Windows: CREATE_NO_WINDOW + PIPE hung under a windowless daemon, so the child
        writes straight to the log file and the parent tails it. Also inject
        sitecustomize so nested Python->go/cmake spawns stay hidden.
        """
        from tqdaemon.win_console import (
            apply_hide_console_popen_kwargs,
            maybe_inject_python_hide_console,
        )

        prio = self._task_cpu_priority(env)

        popen_kwargs: dict = {
            "args": argv,
            "cwd": str(self.cwd),
            "stdin": subprocess.DEVNULL,
            "env": maybe_inject_python_hide_console(env),
        }
        if self.adoptable:
            # adopt_on_restart: the wrapper writes the log and the exit code, and nothing kills the
            # task when the daemon exits, so a successor daemon can adopt it (tqdaemon.adopt).
            from tqdaemon.adopt import exit_file_for, wrap_argv

            self._exit_file = exit_file_for(log_path)
            self._exit_file.unlink(missing_ok=True)
            popen_kwargs["args"] = wrap_argv(argv, log_path, self._exit_file)
        if os.name == "nt" or self.adoptable:
            # Child writes raw lines; parent tails for progress / idle / cap.
            child_out = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
            popen_kwargs["stdout"] = child_out
            popen_kwargs["stderr"] = subprocess.STDOUT
            popen_kwargs = apply_hide_console_popen_kwargs(popen_kwargs)
            _argv = popen_kwargs.pop("args")
            try:
                self.proc, self._guard_handle = spawn_with_guard(
                    _argv,
                    kill_on_close=not self.adoptable,
                    cpu_priority=prio,
                    run_id=self.run_id,
                    **popen_kwargs,
                )
            finally:
                try:
                    child_out.close()
                except OSError:
                    pass
            self._tail_log = True
        else:
            popen_kwargs["stdout"] = subprocess.PIPE
            popen_kwargs["stderr"] = subprocess.STDOUT
            popen_kwargs["text"] = True
            popen_kwargs["encoding"] = "utf-8"
            popen_kwargs["errors"] = "replace"
            popen_kwargs["bufsize"] = 1
            _argv = popen_kwargs.pop("args")
            self.proc, self._guard_handle = spawn_with_guard(
                _argv, cpu_priority=prio, run_id=self.run_id, **popen_kwargs
            )

    def _task_cpu_priority(self, task_env: dict[str, str] | None = None) -> str:
        """OS priority for task processes: the task's ``cpu_priority`` (YAML), then
        TQ_TASK_CPU_PRIORITY, then ``normal`` for a task that asks for GPU memory (its CPU side feeds the GPU;
        below normal starved it on hybrid CPUs), then config (default below_normal)."""
        env = (task_env or {}).get("TQ_TASK_CPU_PRIORITY") or os.environ.get("TQ_TASK_CPU_PRIORITY")
        if env:
            return env
        if self._wants_gpu():
            return "normal"
        try:
            return str(get_config(self.conn).get("task_cpu_priority") or "below_normal")
        except Exception:  # noqa: BLE001 - priority is advisory
            return "below_normal"

    def _wants_gpu(self) -> bool:
        try:
            return float(row_resources(self.task_row).get("gpu_vram_gib", 0.0) or 0.0) > 0
        except Exception:  # noqa: BLE001 - priority is advisory
            return False

    def _record_pid(self) -> None:
        """Store pid + create time (pid-reuse safe kills after a daemon restart)."""
        if self.proc is None or self.run_id is None:
            return
        from tqdaemon.db import set_run_pid

        create_time: float | None = None
        try:
            create_time = psutil.Process(self.proc.pid).create_time()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            create_time = None
        self._pid_create_time = create_time
        set_run_pid(self.conn, self.run_id, self.proc.pid, create_time=create_time)

    def _notify_started(self) -> None:
        """Started notification (toast + optional webhook). Never fails the start."""
        try:
            from tqdaemon.db import get_config
            from tqdaemon.notify import notify_task_started
            from tqdaemon.rows import row_get

            _home = Path(self.db_path).parent if self.db_path else tqconfig.state_home()
            _cfg = get_config(self.conn)
            _tr = getattr(self, "task_row", None)

            def _opt(key: str) -> str | None:
                return (row_get(_tr, key) or None) if _tr is not None else None

            def _num_opt(key: str) -> float | None:
                try:
                    return float(row_get(_tr, key)) if _tr is not None and row_get(_tr, key) else None
                except (TypeError, ValueError):
                    return None

            notify_task_started(
                _home,
                project=self.project,
                task_id=self.task_id,
                run_id=self.run_id,
                started_by=_opt("started_by"),
                notify_url=_opt("notify_url"),
                allow_remote=tqconfig.cfg_bool(_cfg, "notify_allow_remote"),
                cfg=_cfg,
                description=_opt("description"),
                suite=_opt("suite"),
                expected_sec=_num_opt("predicted_duration_sec"),
                cap_sec=_num_opt("wall_clock_cap_sec"),
            )
        except Exception as _exc:  # noqa: BLE001 - start notification is best-effort
            print(f"[runner] warn: notify_task_started failed: {_exc}", file=__import__("sys").stderr)

    def _fail_start(self, err: str) -> str:
        """A step after claim raised: kill any child, fail the run and task, close the log."""
        from tqdaemon import errors as tqerr
        from tqdaemon.db import set_task_error

        # A step after spawn raised: do not leave the child running unsupervised.
        if self.proc is not None:
            try:
                self._read_job_cpu()  # last chance: the job is about to be closed
                guard = getattr(self, "_guard_handle", None)
                if guard is not None:
                    terminate_guarded(self.proc, guard, graceful_sec=1.0)
                    self._guard_handle = None
                else:
                    kill_process_tree(self.proc.pid, graceful_sec=1.0)
            except Exception:  # noqa: BLE001 - orphan reap is best-effort
                _log.debug("orphan reap after a failed start", exc_info=True)
        # F-157: one atomic finalize so we never leave run terminal / task running.
        if self.run_id:
            from tqdaemon.db import finalize_run_and_task

            finalize_run_and_task(
                self.conn,
                self.run_id,
                self.project,
                self.task_id,
                -1,
                "failed",
                last_error_code=tqerr.RUN_PREFLIGHT,
                only_if_running=True,
            )
            set_task_error(self.conn, self.project, self.task_id, tqerr.RUN_PREFLIGHT, block_reason=err)
        # F-369: no claim happened (run_id None) -> the row is not ours; leave it to the
        # caller's guarded queued->failed transition instead of overwriting a worker's claim.
        self._close_log_file()
        return err

    def _close_log_file(self) -> None:
        """Close the task log under ``_log_lock`` (F-416). Safe from stop/reader threads."""
        with self._log_lock:
            lf = self._log_file
            self._log_file = None
            if lf is None:
                return
            try:
                if not lf.closed:
                    lf.close()
            except OSError:
                pass

    def _write_log_line(self, text: str) -> None:
        """Best-effort write to the task log; no-op if closed (F-416)."""
        with self._log_lock:
            lf = self._log_file
            if lf is None or lf.closed:
                return
            try:
                lf.write(text)
                lf.flush()
            except (OSError, ValueError):
                pass

    def _record_fingerprint(self) -> None:
        """Digest of the inputs this run started from; the cache reads it once the run is completed."""
        if not self.content_fingerprint:
            return
        try:
            self.conn.execute(
                "UPDATE runs SET content_fingerprint = ? WHERE run_id = ?", (self.content_fingerprint, self.run_id)
            )
            self.conn.commit()
        except sqlite3.Error as exc:
            _log.warning("content fingerprint not recorded for run %s: %s", self.run_id, exc)

    def _record_git_state(self) -> None:
        """Store commit / branch / dirty for this run from a thread: git can take seconds on a busy disk."""
        if self.db_path and self.run_id:
            args = (Path(self.db_path), int(self.run_id), Path(self.cwd))
            threading.Thread(target=_store_git_state, args=args, daemon=True, name=f"tq-git-{self.run_id}").start()

    def idle_sec(self) -> float:
        """Seconds since the last line of output was received."""
        if self.last_line_time == 0.0:
            return time.monotonic() - self.started_at
        return time.monotonic() - self.last_line_time

    def active_cpu_sec(self) -> float | None:
        from tqdaemon.progress_sanity import process_active_cpu_sec

        pid = self.proc.pid if self.proc else None
        return process_active_cpu_sec(pid)

    def refresh_active_cpu(self) -> float | None:
        """Sample process CPU; update last_active_change_time when it moves."""
        cur = self.active_cpu_sec()
        now = time.monotonic()
        if cur is None:
            return None
        if self.last_active_cpu_sec is None:
            self.last_active_cpu_sec = cur
            self.last_active_change_time = now
            return cur
        if cur > self.last_active_cpu_sec + 0.01:
            self.last_active_change_time = now
            self.last_active_cpu_sec = cur
        else:
            self.last_active_cpu_sec = cur
        return cur

    def active_idle_sec(self) -> float:
        """Seconds since process CPU time last increased meaningfully."""
        if self.last_active_change_time == 0.0:
            if self.started_at:
                return time.monotonic() - self.started_at
            return 0.0
        return time.monotonic() - self.last_active_change_time

    def _stream_output(self) -> None:
        if getattr(self, "_tail_log", False):
            self._stream_output_tail()
        else:
            self._stream_output_pipe()

    def _handle_output_line(self, line: str, *, stamped: bool) -> None:
        """Process one output line (the daemon tick owns the wall-clock cap, not the reader)."""
        line = line.rstrip("\n\r")
        if stamped:
            ts = time.strftime("%H:%M:%S")
            self._write_log_line(f"[{ts}] {line}\n")
        self.last_log_line = line
        self.last_line_time = time.monotonic()
        pct = _parse_pct(line)
        if pct is not None:
            if pct != self.progress_pct:
                self._progress_timing = note_progress(
                    getattr(self, "_progress_timing", None), self.progress_pct, pct, time.time()
                )
            self.progress_pct = pct
            # F-162: chatty (N%) lines coalesce to ~2 DB writes/sec (heartbeat still force-flushes).
            self._write_progress()
        kind = classify_log_line(line)
        if kind:
            self.log_counts[kind] = self.log_counts.get(kind, 0) + 1
        if line.startswith(TQ_CHECKPOINT_LINE):
            self.last_checkpoint_at = time.time()
            self._metrics_flushed_at = 0.0  # never rate-limited: a cap kill may follow at once
            self._flush_metrics_json()
            return
        m = _TQ_METRIC_RE.match(line)
        if m:
            try:
                new_metrics = json.loads(m.group(1))
                if isinstance(new_metrics, dict):
                    new_metrics.pop("log", None)
                    new_metrics.pop("_series", None)
                    self._merge_metrics(new_metrics)
                    record_metric_samples(self.metric_series, new_metrics, time.time())
                    self._flush_metrics_json()
            except Exception:  # noqa: BLE001 - the reader thread must not die on a task-printed TQ_METRIC line
                _log.debug("TQ_METRIC line ignored", exc_info=True)

    def _merge_metrics(self, new_metrics: dict) -> None:
        """Merge TQ_METRIC fields, capping distinct keys: the dict is re-serialised to the DB
        every heartbeat, and a task printing ever-new keys must not grow it without bound."""
        for key, value in new_metrics.items():
            if key in self.last_metrics or len(self.last_metrics) < MAX_METRIC_KEYS:
                self.last_metrics[key] = value

    def note_cap_reached(self) -> None:
        """Write the wall-clock-cap notice into the task log (daemon calls this once per cap stop)."""
        try:
            cap = self.task_row["wall_clock_cap_sec"] if self.task_row else None
        except (KeyError, IndexError, TypeError):
            cap = None
        self._write_log_line(
            f"[{time.strftime('%H:%M:%S')}] [queue] wall_clock_cap_sec={cap} reached — suspending, then terminating\n"
        )

    def _stream_output_tail(self) -> None:
        """Windows path: child writes the log file; parent tails for progress."""
        assert self.proc is not None
        crashed = False
        try:
            pending = ""  # partial line the child has not finished writing yet
            with open(self._log_path, encoding="utf-8", errors="replace") as rf:
                if self._tail_from_end:
                    rf.seek(0, os.SEEK_END)
                idle_sleep = _TAIL_POLL_MIN_SEC
                while True:
                    line = rf.readline(_LINE_MAX)
                    if line:
                        idle_sleep = _TAIL_POLL_MIN_SEC
                        if not line.endswith("\n"):
                            pending += line
                            # F-426: CR progress bars never send \n — flush completed \r segments.
                            if "\r" in pending:
                                parts = pending.split("\r")
                                for chunk in parts[:-1]:
                                    if chunk.strip():
                                        self._handle_output_line(chunk + "\n", stamped=False)
                                pending = parts[-1]
                            if len(pending) >= _LINE_MAX:  # no line end at all: do not collect the whole output
                                self._handle_output_line(pending + "\n", stamped=False)
                                pending = ""
                                continue
                            time.sleep(0.05)
                            continue
                        line, pending = pending + line, ""
                        self._handle_output_line(line, stamped=False)
                        continue
                    if self.proc.poll() is not None:
                        while True:
                            line = rf.readline(_LINE_MAX)
                            if not line:
                                break
                            line, pending = pending + line, ""
                            self._handle_output_line(line, stamped=False)
                        if pending:
                            self._handle_output_line(pending, stamped=False)
                        break
                    # Quiet task: back off (50 ms -> 500 ms) so N idle readers do not wake the
                    # daemon 20x/s each; any new output resets to the fast rate.
                    time.sleep(idle_sleep)
                    idle_sleep = min(_TAIL_POLL_MAX_SEC, idle_sleep * 1.5)
        except Exception as exc:  # noqa: BLE001 - reader thread guard: a crash must still finalize the run
            crashed = True
            self._write_log_line(
                f"[{time.strftime('%H:%M:%S')}] [queue] reader thread crashed: {exc!r} -- "
                f"terminating and finalizing run\n"
            )

        self._finish_stream(crashed)

    def _stream_output_pipe(self) -> None:
        assert self.proc and self.proc.stdout
        crashed = False
        try:
            while line := self.proc.stdout.readline(_LINE_MAX):
                self._handle_output_line(line, stamped=True)
        except Exception as exc:  # noqa: BLE001 - reader thread guard: a crash must still finalize the run
            # A crash here (e.g. a stdout decode error -- see the explicit
            # encoding="utf-8" added to Popen() above, added after exactly
            # this class of crash silently killed this thread while
            # translating non-ASCII UI strings) must never leave the run
            # wedged in "running" forever the way it did before: nothing
            # else sets self._done, so poll() never returns True, finalize()
            # never runs, and stop_requested is never cleared. Record the
            # failure in the task's own log, then always fall through to
            # shutdown below.
            crashed = True
            self._write_log_line(
                f"[{time.strftime('%H:%M:%S')}] [queue] reader thread crashed: {exc!r} -- "
                f"terminating and finalizing run\n"
            )

        self._finish_stream(crashed)

    def _finish_stream(self, crashed: bool) -> None:
        assert self.proc is not None
        self.reader_crashed = bool(crashed)
        if crashed:
            # We can no longer safely keep reading this process's stdout (the
            # decode itself is what failed), so if it's still alive it may
            # now be blocked writing into a pipe nobody is draining anymore.
            # Terminate rather than risk proc.wait() below hanging forever.
            self._terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    self.proc.kill()
                    self.proc.wait()
                except (OSError, subprocess.SubprocessError):
                    pass

        try:
            if not crashed:
                self.proc.wait()
            self._exit_code = self.proc.returncode
        except (OSError, subprocess.SubprocessError, AttributeError):
            self._exit_code = -1
        if self._exit_file is not None:
            # The wrapper's own exit status cannot carry a negative (signal) code; its file can.
            from tqdaemon.adopt import read_exit_code

            recorded = read_exit_code(self._exit_file)
            if recorded is not None:
                self._exit_code = recorded
        if self._exit_code is None:
            self._exit_code = -1
        self._close_log_file()
        self._close_reader_db()
        self._done.set()
        from tqdaemon.sched_wake import signal_run_finished

        signal_run_finished()

    def _terminate(self) -> None:
        """Request exit of the whole process tree (not only the wrapper PID)."""
        if self.proc and self.proc.poll() is None:
            self._read_job_cpu()  # last chance: the job is about to be closed
            guard = getattr(self, "_guard_handle", None)
            graceful = min(5.0, float(self.graceful_stop_sec))
            if guard is not None:
                terminate_guarded(self.proc, guard, graceful_sec=graceful)
                self._guard_handle = None
            else:
                kill_process_tree(
                    self.proc.pid,
                    create_time=getattr(self, "_pid_create_time", None),
                    graceful_sec=graceful,
                )

    def poll(self) -> bool:
        """Return True if the run has finished."""
        return self._done.is_set()

    def elapsed_sec(self) -> float:
        return time.monotonic() - self.started_at

    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None

    def finalize(
        self,
        status: str,
        *,
        last_error_code: str | None = None,
        stopped_by: str | None = None,
        only_if_running: bool = False,
        followup: Followup | None = None,
    ) -> RunOutcome | None:
        """Called when the run is done: write the final DB state, then notify and run hooks.

        Returns how the run was recorded (a missing required artifact turns ``completed`` into ``failed``), or None
        when it was not running any more. A run that ``followup`` re-queued is reported as retrying, not as ended:
        no terminal notification and no on_fail.
        """
        from tqdaemon.notify import emit_task_notify

        code = self._exit_code if self._exit_code is not None else -1

        # W6.10: artifact verification — check declared paths after a successful exit.
        if status == "completed" and not last_error_code:
            try:
                _arts_raw = self.task_row["artifacts"] if "artifacts" in self.task_row.keys() else None
                _artifacts = json_list(_arts_raw)
                _req = (
                    bool(self.task_row["artifacts_required"]) if "artifacts_required" in self.task_row.keys() else False
                )
                # F-038: resolve artifact paths against project root, not daemon CWD
                _proj_root = self.cwd
                missing = [p for p in _artifacts if not (_proj_root / p).exists()]
                if missing:
                    _artifact_msg = f"artifact(s) missing: {', '.join(missing)}"
                    self._write_log_line(f"[tq] WARNING: {_artifact_msg}\n")
                    if _req:
                        status = "failed"
                        last_error_code = "tq.run.artifacts_missing"
            except Exception:  # noqa: BLE001 - artifact check is best-effort
                _log.debug("artifact check failed", exc_info=True)

        self.update_db_progress_light(conn=self.conn)
        if self.peak_private_gib > 0 and self.peak_ram_gib >= 2.0 and self.peak_private_gib < 0.5 * self.peak_ram_gib:
            _log.warning(
                "%s/%s: peak RSS %.1f GiB but private bytes only %.1f GiB (shared pages counted per "
                "process; the RAM hint may over-read)",
                self.project,
                self.task_id,
                self.peak_ram_gib,
                self.peak_private_gib,
            )
        from tqdaemon.db import finalize_run_and_task

        if not finalize_run_and_task(
            self.conn,
            self.run_id,
            self.project,
            self.task_id,
            code,
            status,
            last_error_code=last_error_code,
            peak_ram_gib=self.peak_ram_gib,
            peak_vram_gib=self.peak_vram_gib,
            peak_cpu_pct=self.peak_cpu_pct,
            stopped_by=stopped_by,
            stop_reason=self.stop_reason,
            only_if_running=only_if_running,
            # F-221: error/stop bookkeeping in the same transaction as the status flip.
            # A rich block_reason already set by the daemon (e.g. RAM/VRAM stop) is kept.
            clear_task_error=(not last_error_code and status in ("completed", "suspended")),
            clear_stop=True,
            followup=followup,
        ):
            return None
        outcome = RunOutcome(status, last_error_code, requeued=followup is not None and followup.requeued)
        if self.db_path:
            clear_control_file(Path(self.db_path).parent, self.project, self.task_id)
        if self._exit_file is not None:
            self._exit_file.unlink(missing_ok=True)
        if getattr(self, "_metrics_file", None) is not None:
            self._metrics_file.unlink(missing_ok=True)  # its content is on the run row now

        home, note, stop_reason = self._finalize_notify_context(code, last_error_code)
        if outcome.requeued:
            emit_retrying(
                home, self.project, self.task_id, status=status, run_id=self.run_id, error_code=last_error_code
            )
        else:
            emit_task_notify(home, status=status, stop_reason=stop_reason, **note)

        # on_complete / on_fail / rearm_on / teardown (shared with remote finalize)
        from tqdaemon.finalize_hooks import apply_finalize_wake_hooks

        apply_finalize_wake_hooks(
            self.conn,
            self.project,
            self.task_id,
            status,
            task_row=self.task_row,
            run_teardown=True,
            requeued=outcome.requeued,
        )

        # F-335: the `notify_on_attention` hook that lived here passed a pseudo-status ("attention:failed") that is
        # not terminal, so emit_task_notify returned at once - it never fired. failed/interrupted already notify
        # through notify_url and the project messages (task.failed / task.stopped), and "blocked" is not a final
        # run status. The setting stays accepted (existing configs) but does nothing.
        return outcome

    def _finalize_notify_context(self, code: int | None, last_error_code: str | None) -> tuple[Path, dict, str | None]:
        """(home, emit_task_notify kwargs, stop_reason) for the terminal notifications."""
        from tqdaemon.db import get_config
        from tqdaemon.rows import row_get

        tr = getattr(self, "task_row", None)

        def _opt(key: str) -> Any:
            try:
                return (row_get(tr, key) or None) if tr is not None else None
            except (KeyError, IndexError, TypeError):
                return None

        notify_url = _opt("notify_url")
        started_by = _opt("started_by")
        # Prefer live DB row (started_by may have been set at start).
        row = self.conn.execute(
            "SELECT notify_url, started_by FROM tasks WHERE project = ? AND task_id = ?",
            (self.project, self.task_id),
        ).fetchone()
        if row is not None:
            notify_url = row["notify_url"]
            started_by = row["started_by"]
        home = Path(self.db_path).parent if self.db_path else tqconfig.state_home()
        cfg = get_config(self.conn)
        # R9: prefer in-memory stop_reason (cap/RAM/evict); fall back to CLI --reason
        stop_reason: str | None = self.stop_reason
        if not stop_reason and self.run_id:
            try:
                _sr_row = self.conn.execute("SELECT stop_reason FROM runs WHERE run_id = ?", (self.run_id,)).fetchone()
                if _sr_row:
                    stop_reason = _sr_row[0] or None
            except sqlite3.Error:
                pass
        note = {
            "project": self.project,
            "task_id": self.task_id,
            "run_id": self.run_id,
            "exit_code": code,
            "last_error_code": last_error_code,
            "notify_url": notify_url,
            "started_by": started_by,
            "allow_remote": tqconfig.cfg_bool(cfg, "notify_allow_remote"),
            "cfg": cfg,
            "description": _opt("description"),
            "suite": _opt("suite"),
            "elapsed_sec": (time.monotonic() - self.started_at) if self.started_at else None,
            "peak_ram_gib": self.peak_ram_gib if self.peak_ram_gib else None,
            "progress_pct": self.progress_pct,
            "block_reason": _opt("block_reason"),
        }
        return home, note, stop_reason

    def request_cooperative_suspend(self, home: Path, *, checkpoint_wait_sec: float | None = None) -> None:
        """Ask the task to exit 75 via control file (no SIGTERM yet).

        Idempotent: the grace-period clock starts on the first call and
        is not reset by subsequent calls in later scheduler ticks.

        ``checkpoint_wait_sec`` (first call only; ``preempt_mode: at_checkpoint``): the control file also says
        ``mode: at_checkpoint`` and a ``deadline`` (epoch), so the task may finish its current unit and save first,
        and the forced stop waits at least that long. Later calls keep those fields.
        """
        if self.suspend_requested_at is None:
            self.suspend_requested_at = time.monotonic()
            if checkpoint_wait_sec and checkpoint_wait_sec > 0:
                self.suspend_grace_min = float(checkpoint_wait_sec)
                self.suspend_extra = {"mode": "at_checkpoint", "deadline": time.time() + float(checkpoint_wait_sec)}
        write_control_action(home, self.project, self.task_id, "suspend", extra=self.suspend_extra or None)

    def suspend_grace_elapsed(self, grace_sec: float) -> bool:
        """True once `grace_sec` has passed since the first cooperative-suspend
        request, or immediately if suspend was never requested (nothing to
        wait for -- caller should proceed straight to stop())."""
        if self.suspend_requested_at is None:
            return True
        return (time.monotonic() - self.suspend_requested_at) >= max(grace_sec, self.suspend_grace_min)

    def kill_now(self) -> None:
        """Operator hard stop: kill the whole process tree with no grace.

        Upgrades a cooperative stop that is already waiting out its grace period."""
        self.stop_reason = "killed"
        proc = self.proc
        if self._stop_in_progress and proc is not None and proc.poll() is None:
            self._read_job_cpu()  # last chance: the job is about to be closed
            guard = getattr(self, "_guard_handle", None)
            if guard is not None:
                terminate_guarded(proc, guard, graceful_sec=0.0)
                self._guard_handle = None
            kill_process_tree(proc.pid, create_time=getattr(self, "_pid_create_time", None), graceful_sec=0.0)
            return
        self.stop(background=True)

    def stop(self, *, background: bool = False) -> None:
        """Graceful stop of the process tree: SIGTERM, wait, then SIGKILL.

        ``background=True`` (scheduler tick) runs the reap on a thread so one
        stopping run cannot hold the tick for graceful_stop_sec + 30 s.

        Always reaps descendants. Tasks launched via ``cmd /c`` (or similar)
        keep RAM in the grandchild Python — killing only the wrapper PID left
        that RSS allocated after ``tq.stop.ram`` / UI stop.

        Host RAM/VRAM eviction runs the reap on a background thread so the
        daemon tick (and HTTP) are not blocked for multi-second kills.

        After the process itself has exited, the run isn't finalized until
        the reader thread's `for line in self.proc.stdout:` loop (see
        _stream_output) observes EOF and sets self._done. On Windows this
        occasionally does not happen promptly after a forced kill -- the
        blocking pipe read can outlive the process it was reading from --
        which otherwise wedges the run in "running" forever: the scheduler
        loop re-calls stop() every tick, proc.poll() is already non-None so
        it returns instantly, and nothing ever clears stop_requested. See
        _unblock_reader_if_stuck for the bounded recovery.
        """
        if self._stop_in_progress:
            _t = getattr(self, "_reap_thread", None)
            if _t is not None and _t.is_alive():
                return  # the background reap owns this stop; do not block the tick
            self._unblock_reader_if_stuck()
            return
        if not self.proc or self.proc.poll() is not None:
            self._unblock_reader_if_stuck()
            return
        self._stop_in_progress = True

        # Host RAM/VRAM eviction must free RSS quickly; a long graceful wait
        # leaves the machine thrashing while the victim still holds memory.
        resource_evict = self.stop_reason in ("ram_hard", "vram_hard", "killed")
        grace = 0.0 if resource_evict else float(self.graceful_stop_sec)
        pid = self.proc.pid
        create_time = getattr(self, "_pid_create_time", None)

        def _reap() -> None:
            try:
                # Prefer Job Object / process-group terminate so grandchildren survive a
                # wrapper that already exited (psutil parent links are gone then).
                self._read_job_cpu()  # last chance: the job is about to be closed
                guard = getattr(self, "_guard_handle", None)
                self._guard_handle = None
                if self.proc is not None and getattr(self.proc, "_guard", None) is not None:
                    self.proc._guard = None  # type: ignore[attr-defined]
                if guard is not None and self.proc is not None:
                    terminate_guarded(self.proc, guard, graceful_sec=grace)
                kill_process_tree(
                    pid,
                    create_time=create_time,
                    graceful_sec=0.0 if guard is not None else grace,
                )
                try:
                    if self.proc is not None:
                        self.proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    try:
                        if self.proc is not None:
                            self.proc.kill()
                    except OSError:
                        pass
                    try:
                        if self.proc is not None:
                            self.proc.wait(timeout=2)
                    except (OSError, subprocess.SubprocessError):
                        pass
                self._done.wait(timeout=5)
                self._unblock_reader_if_stuck()
            except Exception as exc:  # noqa: BLE001 - a failed reap must still unblock the reader
                print(f"[queue] stop reap failed pid={pid}: {exc}", flush=True)
                try:
                    self._unblock_reader_if_stuck()
                except Exception:  # noqa: BLE001 - best-effort after a failed reap
                    _log.debug("unblock reader after a failed reap", exc_info=True)

        if resource_evict or background:
            import threading

            self._reap_thread = threading.Thread(target=_reap, daemon=True, name=f"tq-stop-{pid}")
            self._reap_thread.start()
            return

        _reap()

    def _unblock_reader_if_stuck(self) -> None:
        """If the subprocess has exited but the reader thread hasn't noticed
        within a few seconds, force-close its stdout pipe (closing the read
        handle typically unblocks a pending ReadFile on Windows even when
        process termination alone did not), then wait once more. If the
        reader thread is still wedged after that, finalize state directly
        so the run doesn't loop forever -- the reader thread is a daemon
        thread and is abandoned; it will be cleaned up on interpreter exit."""
        if self._done.is_set():
            return
        if self._done.wait(timeout=2):
            return
        try:
            if self.proc and self.proc.stdout:
                self.proc.stdout.close()
        except OSError:
            pass
        if self._done.wait(timeout=3):
            return
        if self._exit_code is None:
            code = self.proc.poll() if self.proc else None
            self._exit_code = code if code is not None else -1
        self._close_log_file()
        self._done.set()
        from tqdaemon.sched_wake import signal_run_finished

        signal_run_finished()

    def _sample_tree(self, children_map: dict[int, list[int]] | None = None) -> set[int] | None:
        """Sum RSS and CPU % over the process tree and update current/peak values.

        Returns the live pids (None when there is no process). With ``children_map``
        (one tick-wide ``build_process_children_map``, F-081) descendants are walked in
        memory instead of ``Process.children(recursive=True)`` per run.
        """
        if not self.proc:
            return None
        pid = self.proc.pid
        ram_bytes = 0
        private_bytes = 0
        cpu_pct = 0.0
        live_pids: set[int] = set()
        try:
            parent = self._get_psutil_proc(pid)
            live_pids.add(pid)
            if children_map is not None:
                procs = [parent]
                for cpid in _descendant_pids(pid, children_map):
                    try:
                        procs.append(self._get_psutil_proc(cpid))
                        live_pids.add(cpid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            else:
                children = parent.children(recursive=True)
                procs = [parent] + children
                live_pids.update(c.pid for c in children)
            for p in procs:
                try:
                    mi = p.memory_info()
                    ram_bytes += mi.rss
                    private_bytes += int(getattr(mi, "private", 0) or 0)
                    cpu_pct += self._get_psutil_proc(p.pid).cpu_percent(interval=None)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            self._accumulate_cpu_times(procs)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        self._evict_dead_psutil_procs(live_pids)
        ram_gib = ram_bytes / (1024**3)
        self.current_ram_gib = ram_gib
        self.peak_ram_gib = max(self.peak_ram_gib, ram_gib)
        self.peak_private_gib = max(self.peak_private_gib, private_bytes / (1024**3))
        self.current_cpu_pct = cpu_pct / _CPU_COUNT
        self.cpu_pct_ema = (
            self.current_cpu_pct
            if self.cpu_pct_ema <= 0.0
            else (self.cpu_pct_ema + 0.11 * (self.current_cpu_pct - self.cpu_pct_ema))
        )
        self.peak_cpu_pct = max(self.peak_cpu_pct, self.current_cpu_pct)
        return live_pids

    def _sample_guard(self) -> threading.Lock:
        """Serialises tree sampling between the sampler thread and the tick (psutil handle cache, peaks)."""
        return self.__dict__.setdefault("_sample_lock", threading.Lock())

    def sample(self, children_map: dict[int, list[int]] | None, *, heartbeat: bool) -> None:
        """Sampler thread (``tqdaemon.sampler``): RAM/CPU every pass; GPU and active CPU on heartbeats.

        Writes only in-memory fields; the tick flushes ``_pending_history_sample`` and the heartbeat persists.
        """
        with self._sample_guard():
            live_pids = self._sample_tree(children_map)
            if live_pids is None:
                return
            self._note_history_sample()
            if heartbeat:
                self._update_gpu(live_pids)
        if heartbeat:
            self.refresh_active_cpu()

    def refresh_ram_cpu(self, children_map: dict[int, list[int]] | None = None) -> None:
        """Fast psutil-only sample of RAM and CPU — called every scheduler tick.

        No nvidia-smi subprocess here; VRAM is updated on the slower
        update_resources() heartbeat path.
        """
        with self._sample_guard():
            if self._sample_tree(children_map) is None:
                return
            self._note_history_sample()

    def _note_history_sample(self) -> None:
        # C2: record resource history sample every 10s
        now = time.time()
        if now - self._last_history_ts >= 10:
            self._pending_history_sample = (
                self.current_cpu_pct,
                self.current_ram_gib,
                self.current_vram_gib,
                self.current_gpu_util_pct,
                *(self.gpu_power.sample() if self.current_vram_gib > 0 else (None, None, None)),
            )
            self._last_history_ts = now
            self._rss_window.append((now, self.current_ram_gib))

    def update_resources(self, children_map: dict[int, list[int]] | None = None) -> None:
        """Measure current resource usage of the process and children, and update peaks.

        F-269: prefer a shared ``children_map`` (tick or heartbeat batch) over
        ``children(recursive=True)`` per run.
        """
        with self._sample_guard():
            live_pids = self._sample_tree(children_map)
            if live_pids is not None:
                self._update_gpu(live_pids)

    def _update_gpu(self, live_pids: set[int]) -> None:
        """VRAM and GPU utilisation of this run's tree (nvidia-smi, shared across runs for a few seconds)."""
        if not self._needs_gpu_probe:
            return
        self._measure_gpu(live_pids)
        self.gpu_power.note(shared_cards(), using=self.current_vram_gib > 0)

    def _measure_gpu(self, live_pids: set[int]) -> None:
        from tqdaemon.resources import (
            attributed_gpu_pids,
            attributed_vram_gib,
            probe_gpu_compute_apps,
            probe_gpu_device_sample,
            shared_gpu_probe,
        )

        probe = shared_gpu_probe("apps", lambda: probe_gpu_compute_apps(timeout=2.0))
        if not probe.ok:
            # Keep previous current_vram — a failed nvidia-smi is not 0 GiB.
            return
        attributed = attributed_gpu_pids(probe.processes, live_pids, self._gpu_hints)
        need_device_mem = bool(attributed) and not any(float(p.get("vram_gib") or 0) > 0 for p in attributed)
        # C-007: one shared "device" probe for memory.used + utilization.gpu (was up to 2 spawns).
        device_sample = None

        def _device():
            nonlocal device_sample
            if device_sample is None:
                device_sample = shared_gpu_probe("device", lambda: probe_gpu_device_sample(timeout=2.0))
            return device_sample

        device_used = _device().memory_used_gib if need_device_mem else None
        vram_gib = attributed_vram_gib(probe.processes, live_pids, self._gpu_hints, device_used_gib=device_used)
        self.current_vram_gib = vram_gib
        self.peak_vram_gib = max(self.peak_vram_gib, vram_gib)

        # Device-level GPU % when this task (tree or sidecar) actually holds VRAM.
        # Two concurrent GPU tasks share the same device % — accepted this pass.
        if vram_gib <= 0:
            self.current_gpu_util_pct = None
            return
        try:
            util_pct = _device().util_pct
            if util_pct is not None:
                self.current_gpu_util_pct = util_pct
                if self.gpu_util_ema is None:
                    self.gpu_util_ema = util_pct
                else:
                    self.gpu_util_ema = 0.3 * util_pct + 0.7 * self.gpu_util_ema
                self._gpu_util_samples += 1
        except Exception:  # noqa: BLE001 - nvidia-smi output varies by driver
            _log.debug("GPU utilization sample failed", exc_info=True)

    def _drain_metrics_file(self) -> None:
        """New lines of ``TQ_METRICS_PATH``: JSON objects; ``pct`` is progress, ``checkpoint`` marks a save,
        everything else is a metric."""
        path = getattr(self, "_metrics_file", None)
        if path is None:
            return
        try:
            with open(path, "rb") as fh:
                fh.seek(self._metrics_offset)
                chunk = fh.read(1 << 20)
        except OSError:
            return
        complete = chunk.rfind(b"\n") + 1  # a half-written last line waits for the next heartbeat
        if not complete and len(chunk) >= 1 << 20:
            complete = len(chunk)  # one oversized line: skip it instead of re-reading it forever
        self._metrics_offset += complete
        for raw in chunk[:complete].splitlines():
            data = parse_json_obj(raw.decode("utf-8", errors="replace"))
            pct = data.pop("pct", None)
            if isinstance(pct, (int, float)) and 0 <= pct <= 100:
                self._progress_timing = note_progress(
                    getattr(self, "_progress_timing", None), self.progress_pct, float(pct), time.time()
                )
                self.progress_pct = float(pct)
            if data.pop("checkpoint", False):
                self.last_checkpoint_at = time.time()
            for reserved in ("log", "_series", "_progress", "_checkpoint_at"):
                data.pop(reserved, None)
            if data:
                self._merge_metrics(data)
                record_metric_samples(self.metric_series, data, time.time())

    def update_db_progress_light(self, conn=None) -> None:
        """Flush cached peaks/progress without nvidia-smi (finalize hot path)."""
        self._drain_metrics_file()
        if self._needs_gpu_probe:
            with self._sample_guard():
                self.gpu_power.note(read_cards(), using=False)  # NVML only: a few milliseconds
        self._write_progress(conn, force=True)

    def update_db_progress(
        self, conn=None, children_map: dict[int, list[int]] | None = None, *, sample: bool = True
    ) -> None:
        """Heartbeat: sample resources (incl. GPU), then persist progress and peaks.

        ``sample=False``: the sampler thread already sampled; persist what it found.
        """
        if sample:
            self.update_resources(children_map)
        self._drain_metrics_file()
        self._write_progress(conn, force=True)

    def _save_gpu_power(self, conn) -> None:
        if power := self.gpu_power.dumps():
            conn.execute("UPDATE runs SET gpu_power_json = ? WHERE run_id = ?", (power, self.run_id))

    def _write_progress(self, conn=None, *, force: bool = False) -> None:
        """Persist progress/peaks and metrics. Without ``conn`` a short-lived one is used.

        F-162: coalesce chatty progress updates to ~2 Hz unless ``force`` (heartbeat /
        finalize). Last pct is still correct after the next forced write.
        """
        now = time.monotonic()
        last = getattr(self, "_progress_flushed_at", 0.0)
        if not force and (now - last) < 0.5:
            self._progress_pending = True
            return
        self._progress_pending = False
        self._progress_flushed_at = now
        reader_path = conn is None
        if reader_path:
            conn = self._reader_db()
        try:
            update_run_progress(
                conn,
                self.run_id,
                self.progress_pct,
                self.last_log_line,
                self.peak_ram_gib,
                self.peak_vram_gib,
                self.peak_cpu_pct,
                peak_private_gib=float(self.peak_private_gib or 0.0) or None,
                commit=False,
            )
            if force:
                self._save_gpu_power(conn)
            self._flush_metrics_json(conn=conn, commit=False)
            conn.commit()
        except (sqlite3.Error, OSError) as exc:
            if not reader_path:
                raise
            # F-217: the reader thread must never die on a DB error (a crashed reader
            # terminates the child). Keep the sample pending; the next flush or the
            # heartbeat (main connection) persists it.
            self._progress_pending = True
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            _log.warning("progress write deferred for run %s: %s", self.run_id, exc)

    def _reader_db(self):
        """Connection for writes from the output reader thread (sqlite connections are per-thread).

        One per run, opened lazily on the reader thread and closed when the stream ends.
        Without ``db_path`` (tests) the shared connection is used.
        """
        if not self.db_path:
            return self.conn
        rc = getattr(self, "_reader_conn", None)
        if rc is None:
            from tqdaemon.db import open_write_conn

            # progress writes ~2/s: open_write_conn uses synchronous=NORMAL (WAL-safe, no fsync each)
            rc = self._reader_conn = open_write_conn(self.db_path, timeout=10)
        return rc

    def _close_reader_db(self) -> None:
        rc = getattr(self, "_reader_conn", None)
        self._reader_conn = None
        if rc is not None:
            try:
                rc.close()
            except sqlite3.Error:
                pass

    def _flush_metrics_json(self, conn=None, *, commit: bool = True) -> None:
        """Persist TQ_METRIC fields plus reserved log counts (heartbeat, not per line).

        Called from the output reader thread when conn is None: sqlite connections
        must not be shared across threads, so that path uses its own short-lived one.
        """
        if not self.run_id:
            return
        if conn is None:
            # Reader-thread path: at most ~1 write/s; the heartbeat flush (with conn) persists the rest.
            now = time.monotonic()
            if now - getattr(self, "_metrics_flushed_at", 0.0) < 1.0:
                return
            self._metrics_flushed_at = now
        payload = merge_metrics_payload(
            self.last_metrics,
            self.log_counts,
            getattr(self, "metric_series", None),
            getattr(self, "_progress_timing", None),
            getattr(self, "last_checkpoint_at", None),
        )
        if not payload:
            return
        db = conn
        try:
            if db is None:
                db = self._reader_db() if threading.get_ident() != self._owner_thread else self.conn
            if db is None:
                return
            update_run_metrics(db, self.run_id, payload, commit=commit)
        except Exception as exc:  # noqa: BLE001 - metrics flush runs on the reader thread
            _log.warning("metrics flush failed for run %s: %s", self.run_id, exc)
