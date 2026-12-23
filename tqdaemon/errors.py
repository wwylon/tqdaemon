"""Stable tqdaemon error codes (tq.*). See docs/errors.md."""

from __future__ import annotations

# Blocked from starting (task remains queued / waiting)
BLOCK_DEPS = "tq.block.deps"
BLOCK_RESOURCES = "tq.block.resources"
BLOCK_EXCLUSIVE = "tq.block.exclusive"
BLOCK_EXCLUSIVE_PROJECT = "tq.block.exclusive_project"
BLOCK_REQUIRES_PATHS = "tq.block.requires_paths"
BLOCK_COMMAND_MISSING = "tq.block.command_missing"  # command file missing (e.g. mid-rebuild); waits
BLOCK_VRAM_EXCEEDS_SYSTEM = "tq.block.vram_exceeds_system"
BLOCK_SERVICE = "tq.block.service_down"  # R1: requires_services health check failed
BLOCK_SERVICE_VRAM = "tq.block.service_vram"  # S1: service up but VRAM headroom insufficient
BLOCK_MUTEX = "tq.block.mutex"  # S2: named resource lock held by another running task
BLOCK_SCAVENGER = "tq.block.scavenger"  # T-204: scavenger waits while other work contends
BLOCK_MAX_ATTEMPTS = "tq.block.max_attempts"  # F-099: max_attempts exhausted
BLOCK_WINDOW = "tq.block.window"  # run_window: outside the allowed hours
BLOCK_APPROVAL = "tq.block.approval"
BLOCK_POOL = "tq.block.pool"
BLOCK_HOST = "tq.block.host"  # cpu_temp_max_c / pause_on_battery / slow_host_sec
BLOCK_THERMAL = "tq.block.thermal"  # gpu_temp_max_c: a GPU is too hot for a new GPU task
BLOCK_BACKOFF = "tq.block.backoff"  # retry_backoff_sec: waiting before the next attempt
BLOCK_OPERATOR_QUOTA = "tq.block.operator_quota"  # C-036: per-operator concurrent / GPU/wall-day / failed-day cap

# Run / process outcomes
RUN_NONZERO = "tq.run.nonzero"
RUN_CAP = "tq.run.cap"
RUN_CAP_NO_PROGRESS = "tq.run.cap_no_progress"
RUN_KILLED_OUTSIDE = "tq.run.killed_outside"
RUN_STALLED = "tq.run.stalled"
RUN_PREFLIGHT = "tq.run.preflight"
RUN_FROZEN = "tq.run.frozen"
RUN_PROGRESS_SUSPECT = "tq.run.progress_suspect"
STOP_RAM = "tq.stop.ram"  # host over hard RAM limit; status=stopped
STOP_VRAM = "tq.stop.vram"  # GPU over hard VRAM limit; status=stopped
DEP_CANCELLED = "tq.dep.cancelled"  # T-206: cancelled because a dependency failed (on_dependency_failure: cancel)
STOP_PREEMPT = "tq.stop.preempt"  # a preemptible run paused for higher-priority work; status=stopped (resumes)
STOP_SCAVENGER = "tq.stop.scavenger"  # T-204: preempted for higher-priority work; status=stopped (auto-restart)
STOP_KILLED = "tq.stop.killed"  # operator hard stop (`tq stop --now` / UI Kill now): tree killed, no grace
STOP_LIMIT = "tq.stop.limit"  # a lowered running-task limit stopped the run; status=stopped (auto-restart)
STOP_DEPS = "tq.stop.deps"  # depends_on peer no longer completed while running; status=stopped

RUN_ARTIFACTS_MISSING = "tq.run.artifacts_missing"
RUN_CACHE_HIT = "tq.run.cache_hit"  # C-033: idempotent task skipped; inputs unchanged since last green
RUN_NEGATIVE = "tq.run.negative"  # exit code listed in negative_exit_codes: completed, answer is "no"
DEP_NEGATIVE = "tq.dep.negative"  # cancelled: a dependency ended negative (on_dependency_negative: cancel)

# Infrastructure
INFRA_WORKER_LOST = "tq.infra.worker_lost"
INFRA_CLOCK_JUMP = "tq.infra.clock_jump"
INFRA_CLOCK_JUMP_FLAP = "tq.infra.clock_jump_flap"
INFRA_LEASE_EXPIRED_WORKER_ALIVE = "tq.infra.lease_expired_worker_alive"
INFRA_HUNG = "tq.infra.hung"
INFRA_ORPHAN = "tq.infra.orphan"
INFRA_ORPHAN_ALIVE = "tq.infra.orphan_alive"

_DESCRIPTIONS: dict[str, str] = {
    BLOCK_DEPS: "Dependency tasks not completed successfully",
    BLOCK_RESOURCES: "Host over soft RAM / CPU/GPU budget, or anti-flap (see block_reason)",
    BLOCK_EXCLUSIVE: "Blocked by exclusive task gating",
    BLOCK_EXCLUSIVE_PROJECT: "Blocked by per-project exclusive task gating",
    BLOCK_REQUIRES_PATHS: "required_paths missing on the execution host",
    BLOCK_COMMAND_MISSING: "Command file missing (for example while it is rebuilt) — the task waits and starts when it appears",
    BLOCK_VRAM_EXCEEDS_SYSTEM: "Task requests more VRAM than the system's GPU total — YAML must be corrected",
    BLOCK_SERVICE: "A declared requires_services health check failed — service is down, unreachable, or a probe timed out",
    BLOCK_SERVICE_VRAM: "Service is up but GPU VRAM headroom is insufficient — resident model weights still loaded",
    BLOCK_MUTEX: "Named resource lock held by another running task — waiting for exclusive access",
    BLOCK_MAX_ATTEMPTS: "max_attempts exhausted — use tq patch … max_attempts=0 then tq retry to unstick",
    BLOCK_WINDOW: "Outside the task's run_window — it starts when the window opens",
    BLOCK_APPROVAL: "Waiting for approval",
    BLOCK_POOL: "A resource pool the task needs is full or has no size",
    BLOCK_HOST: "This machine is on battery, its CPU is too hot, or it is responding slowly — new tasks wait",
    BLOCK_OPERATOR_QUOTA: "This operator/agent hit a concurrent, GPU/wall-hours/day, or failed-runs/day quota",
    BLOCK_THERMAL: "A GPU is at or above gpu_temp_max_c — GPU tasks wait until it cools down",
    BLOCK_BACKOFF: "Waiting out retry_backoff_sec after failed runs — tq retry starts it now",
    BLOCK_SCAVENGER: "Scavenger task waits: other (non-scavenger) work is waiting on capacity",
    RUN_NONZERO: "Process exited with a non-zero status",
    RUN_CAP: "Stopped after wall_clock_cap_sec",
    RUN_STALLED: "No output for progress_timeout_sec — stopped",
    RUN_KILLED_OUTSIDE: "Ended by Windows from outside tq (shutdown, sign-out)",
    RUN_CAP_NO_PROGRESS: "Hit the wall-clock cap twice without progress or checkpoint — not re-queued",
    RUN_PREFLIGHT: "Command or required path missing before start",
    RUN_FROZEN: "No stdout and no process CPU for ≥2× frozen_threshold_sec",
    RUN_PROGRESS_SUSPECT: "Progress % advanced without matching process CPU time",
    RUN_ARTIFACTS_MISSING: "One or more declared output artifacts are missing after run completion",
    RUN_CACHE_HIT: "Skipped (cache: content): command, args and requires_paths files match the last completed run",
    RUN_NEGATIVE: "Completed with a negative result (exit code listed in negative_exit_codes) — not a failure",
    DEP_NEGATIVE: "Cancelled because a dependency ended with a negative result (on_dependency_negative: cancel)",
    STOP_RAM: "Stopped because host RAM exceeded the hard limit",
    STOP_VRAM: "Stopped because GPU VRAM exceeded the hard limit",
    STOP_KILLED: "Killed by operator (hard stop — no checkpoint grace)",
    DEP_CANCELLED: "Cancelled because a dependency failed (on_dependency_failure: cancel) — tq retry <root> --downstream revives it",
    STOP_PREEMPT: "Preemptible run paused for a higher-priority task; it resumes from its checkpoint afterwards",
    STOP_SCAVENGER: "Scavenger task cooperatively suspended to free capacity for other work; resumes when idle",
    STOP_LIMIT: "Stopped because a running-task limit was lowered; restarts automatically when there is room",
    STOP_DEPS: (
        "Stopped because a depends_on peer is no longer completed "
        "(upstream retried or otherwise invalidated while this task was running)"
    ),
    INFRA_WORKER_LOST: "Worker lease expired and the worker's own heartbeat is also stale/offline",
    INFRA_CLOCK_JUMP: "Host slept or clock jumped — task interrupted and re-queued",
    INFRA_CLOCK_JUMP_FLAP: ("Too many clock-jump interrupts in a short window — left interrupted; use tq retry"),
    INFRA_LEASE_EXPIRED_WORKER_ALIVE: (
        "Run's lease expired but the worker is still heartbeating (reachable, alive) -- "
        "likely a stuck task on an otherwise-healthy worker, not a dead worker"
    ),
    INFRA_HUNG: (
        "Task shows no stdout progress for hung_task_k consecutive ticks while worker is online; "
        "re-queued because idempotent: true"
    ),
    INFRA_ORPHAN: ("Local run left running after daemon death / dirty restart — interrupted and re-queued"),
    INFRA_ORPHAN_ALIVE: (
        "Orphan OS process could not be killed (denied or PID reuse) — left interrupted; "
        "do not re-queue until the process is cleared"
    ),
}


def describe(code: str | None) -> str:
    if not code:
        return ""
    return _DESCRIPTIONS.get(code, code)


def all_codes() -> dict[str, str]:
    return dict(_DESCRIPTIONS)


# W6.4: Error category classification
_CATEGORY_OOM = "OOM"
_CATEGORY_TIMEOUT = "Timeout"
_CATEGORY_CRASH = "Crash"
_CATEGORY_CANCELLED = "Cancelled"
_CATEGORY_INFRA = "Infra"

_CODE_TO_CATEGORY: dict[str, str] = {
    RUN_CAP: _CATEGORY_TIMEOUT,
    RUN_CAP_NO_PROGRESS: _CATEGORY_TIMEOUT,
    RUN_KILLED_OUTSIDE: _CATEGORY_INFRA,
    RUN_STALLED: _CATEGORY_TIMEOUT,
    RUN_FROZEN: _CATEGORY_TIMEOUT,
    RUN_ARTIFACTS_MISSING: _CATEGORY_CRASH,
    STOP_RAM: _CATEGORY_OOM,
    STOP_VRAM: _CATEGORY_OOM,
    STOP_DEPS: _CATEGORY_CANCELLED,
    STOP_PREEMPT: _CATEGORY_CANCELLED,
    STOP_SCAVENGER: _CATEGORY_CANCELLED,
    STOP_LIMIT: _CATEGORY_CANCELLED,
    STOP_KILLED: _CATEGORY_CANCELLED,
    DEP_CANCELLED: _CATEGORY_CANCELLED,
    INFRA_WORKER_LOST: _CATEGORY_INFRA,
    INFRA_CLOCK_JUMP: _CATEGORY_INFRA,
    INFRA_CLOCK_JUMP_FLAP: _CATEGORY_INFRA,
    INFRA_LEASE_EXPIRED_WORKER_ALIVE: _CATEGORY_INFRA,
    INFRA_HUNG: _CATEGORY_INFRA,
    INFRA_ORPHAN: _CATEGORY_INFRA,
    INFRA_ORPHAN_ALIVE: _CATEGORY_INFRA,
    RUN_PREFLIGHT: _CATEGORY_INFRA,
}


_BLOCK_KIND_MAP: dict[str, str] = {
    BLOCK_DEPS: "deps",
    BLOCK_RESOURCES: "resources",
    BLOCK_EXCLUSIVE: "exclusive",
    BLOCK_EXCLUSIVE_PROJECT: "exclusive",
    BLOCK_REQUIRES_PATHS: "resources",
    BLOCK_COMMAND_MISSING: "resources",
    BLOCK_VRAM_EXCEEDS_SYSTEM: "resources",
    BLOCK_SERVICE: "service",
    BLOCK_SERVICE_VRAM: "service",
    BLOCK_MUTEX: "lock",
    BLOCK_SCAVENGER: "resources",
    BLOCK_MAX_ATTEMPTS: "max_attempts",
    BLOCK_WINDOW: "frozen",  # a time-based hold, like a freeze
    BLOCK_THERMAL: "resources",
    BLOCK_HOST: "resources",
    BLOCK_POOL: "resources",
    BLOCK_APPROVAL: "frozen",
    BLOCK_BACKOFF: "max_attempts",  # same family: retry policy, not capacity
    BLOCK_OPERATOR_QUOTA: "resources",
    RUN_FROZEN: "frozen",
}


def block_kind(error_code: str | None) -> str | None:
    """Derive a stable block_kind enum from last_error_code.

    Returns one of: 'deps', 'resources', 'exclusive', 'service', 'lock',
    'max_attempts', 'frozen', 'paused' (for a paused project), or None if
    the task is not blocked.
    """
    if not error_code:
        return None
    return _BLOCK_KIND_MAP.get(error_code)


def classify_error(error_code: str | None, exit_code: int | None, stopped_by: str | None) -> str | None:
    """W6.4: Classify a terminal run into a broad error category."""
    if not error_code and (exit_code is None or exit_code == 0):
        return None
    if error_code in _CODE_TO_CATEGORY:
        return _CODE_TO_CATEGORY[error_code]
    if stopped_by in ("user", "tq"):
        return _CATEGORY_CANCELLED
    if stopped_by in ("host-sleep", "lease-timeout"):
        return _CATEGORY_INFRA
    if exit_code is not None and exit_code != 0:
        # OOM heuristic: Linux OOM killer uses 137 (SIGKILL), Windows can also use it
        if exit_code in (137, -9):
            return _CATEGORY_OOM
        return _CATEGORY_CRASH
    return None
