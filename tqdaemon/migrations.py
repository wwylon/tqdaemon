"""Schema, config seeding and migrations for the queue DB (extracted from db.py).

``tqdaemon.db`` re-exports ``open_db`` and friends; import from there in application code.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

from tqdaemon.jsonutil import json_list

SCHEMA_VERSION = 51

# Queue status ordering (running first ... disabled last); shared by the web queue sort and the
# matching expression index so SQLite can use the index (the expression must match exactly).
STATUS_RANK_SQL = (
    "CASE t.status"
    " WHEN 'running' THEN 0"
    " WHEN 'interrupted' THEN 1"
    " WHEN 'failed' THEN 2"
    " WHEN 'unknown' THEN 2"
    " WHEN 'cancelled' THEN 2"
    " WHEN 'queued' THEN 3"
    " WHEN 'stopped' THEN 4"
    " WHEN 'completed' THEN 5"
    " WHEN 'disabled' THEN 6"
    " ELSE 7 END"
)

# Wave D6: keep-set for prune is _CORE_CONFIG_KEYS ∪ VALID_CONFIG_KEYS.
# New tunables MUST be registered in tqdaemon.config.VALID_CONFIG_KEYS (and
# optionally _DEFAULT_CONFIG for a seeded default). Never add a config key
# only to _DEFAULT_CONFIG — seed will prune it on the next open_db.
_CORE_CONFIG_KEYS = (
    "cpu_limit_pct",
    "gpu_limit_pct",
    "ram_limit_pct",
    "ram_hard_limit_pct",
    "graceful_stop_sec",
    "scheduler_interval_sec",
    "heartbeat_sec",
    "frozen_threshold_sec",
    "web_port",
    "bind_host",
    "auth_token",
    "prevent_sleep",
    "gpu_first",
    "preempt_enabled",
    "preempt_cooldown_sec",
    "preempt_checkpoint_wait_sec",
    "gpu_temp_max_c",
    "cpu_temp_max_c",
    "commit_limit_pct",
    "cpu_speed_min_pct",
    "cpu_capacity_mode",
    "pause_on_battery",
    "slow_host_sec",
    "sample_off_tick",
    "pools",
    "admission_drain",
    "ollama_unload_url",
    "require_token_local",
    "cpu_charge_measured",
    "suspend_grace_sec",
    "schema_version",
    "priority_higher_wins",
    "notify_allow_remote",
    "max_running_tasks",
    "gpu_vram_limit_gib",
    "max_cpu_cores",
    "max_ram_gib",
    "operator_max_running",
    "operator_max_gpu_hours_day",
    "operator_max_failed_day",
    "operator_max_wall_hours_day",
    "fairshare_halflife_days",
    "fairshare_weight",
    "sched_w_nearly_done",
    "sched_w_short",
    "sched_w_spread",
    "sched_w_cpu_share",
    "sched_short_ref_sec",
    "triage_failed_after_days",
    "max_queued_tasks_per_project",
    "hung_task_k",
    # F-034: these were missing and got pruned on every restart
    "notify_on_attention",
    "toast_notifications",
    # Also in VALID_CONFIG_KEYS (string / enum). Listed here so _seed_config
    # does not prune them on restart (F-034).
    "notify_url",
    "frozen_action",
    "limit_decrease_policy",
    # Admission-control columns — must be listed here or
    # _seed_config prunes them on every restart (F-034).
    "default_task_ram_gib",
    "resource_predict_runs",
    "admit_max_per_tick",
    "admit_settle_sec",
    "max_concurrent_unknown",
    "settle_window_sec",
    "stop_max_per_tick",
    "recovery_cooldown_sec",
    "admission_shadow_mode",
    "service_probe_background",
    "adopt_on_restart",
    "submit_key_ttl_sec",
    "scavenger_preempt_cooldown_sec",
    # P6: reservation + backfill
    "reservation_max_ticks",
    # P7: live CPU gating
    "cpu_measure_ema_sec",
    # P8: VRAM pressure response
    "vram_hard_limit_pct",
    # F-001 anti-flap: limit auto-requeue after repeated clock-jump kills
    "clock_jump_threshold_sec",
    "clock_jump_max_requeue",
    "clock_jump_requeue_window_sec",
    # PC-1: remote best-fit placement
    "placement_mode",
    "placement_age_sec",
    "placement_shadow_mode",
    "placement_prefer_last_worker",
    # F-075: heartbeat warnings + local concurrency cap (docs say `tq config set`)
    "gpu_util_warn_pct",
    "ram_settle_sec",
    "ram_leak_warn_gib_per_hour",
    "max_concurrent_tasks",
    # admission candidate window (was in VALID_CONFIG_KEYS but missing here — pruned on restart)
    "admit_candidate_window",
)

_SCHEMA = """
-- SCHEMA POLICY: Fields are only ever ADDED with safe defaults, never removed or
-- repurposed. Bump schema_version in _DEFAULT_CONFIG for any structural change.

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS tasks (
    project             TEXT NOT NULL,
    task_id             TEXT NOT NULL,
    yaml_source         TEXT NOT NULL DEFAULT '',
    priority            INTEGER NOT NULL DEFAULT 50,
    status              TEXT NOT NULL DEFAULT 'queued',
    command             TEXT NOT NULL,
    args                TEXT NOT NULL DEFAULT '[]',
    resume_args         TEXT,
    wall_clock_cap_sec  INTEGER,
    ledger_subdir       TEXT,
    requires_paths      TEXT NOT NULL DEFAULT '[]',
    resources           TEXT NOT NULL DEFAULT '{}',
    exclusive           INTEGER NOT NULL DEFAULT 0,
    exclusive_project   INTEGER NOT NULL DEFAULT 0,
    description         TEXT NOT NULL DEFAULT '',
    enabled             INTEGER NOT NULL DEFAULT 1,
    stop_requested      INTEGER NOT NULL DEFAULT 0,
    depends_on          TEXT NOT NULL DEFAULT '[]',
    enqueued_at         TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    force_run           INTEGER NOT NULL DEFAULT 0,
    dispatch            TEXT NOT NULL DEFAULT 'local',
    requires            TEXT NOT NULL DEFAULT '{}',
    bundle_hash         TEXT,
    last_error_code     TEXT,
    block_reason        TEXT,
    started_by          TEXT,
    max_attempts        INTEGER NOT NULL DEFAULT 0,
    notify_url          TEXT,
    tags                TEXT NOT NULL DEFAULT '[]',
    suite               TEXT NOT NULL DEFAULT '',
    metadata            TEXT NOT NULL DEFAULT '{}',
    grp                 TEXT NOT NULL DEFAULT '',
    artifacts           TEXT NOT NULL DEFAULT '[]',
    artifacts_required  INTEGER NOT NULL DEFAULT 0,
    processed_at        TEXT,
    last_run_id         INTEGER REFERENCES runs(run_id),
    submitted_via       TEXT,
    submitted_by        TEXT,
    client_info         TEXT,
    total_run_count     INTEGER NOT NULL DEFAULT 0,
    completed_run_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project, task_id)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project         TEXT NOT NULL DEFAULT '',
    task_id         TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    exit_code       INTEGER,
    log_path        TEXT,
    status          TEXT NOT NULL,
    progress_pct    REAL,
    last_log_line   TEXT,
    peak_ram_gib    REAL,
    peak_private_gib REAL,
    peak_vram_gib   REAL,
    peak_cpu_pct    REAL,
    cpu_seconds     REAL,
    gpu_busy_seconds REAL,
    gpu_power_json  TEXT,  -- see tqdaemon.gpu_power; NULL = not measured
    worker_id       TEXT,
    last_error_code TEXT,
    lease_expires_at TEXT,
    pid             INTEGER,
    pid_create_time REAL,
    stopped_by      TEXT,
    error_category  TEXT
);

CREATE TABLE IF NOT EXISTS config (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workers (
    worker_id      TEXT PRIMARY KEY,
    os             TEXT NOT NULL,
    arch           TEXT NOT NULL,
    ram_gib        REAL NOT NULL,
    cpu_cores      INTEGER NOT NULL,
    gpu_vram_gib   REAL NOT NULL,
    tags           TEXT NOT NULL DEFAULT '[]',
    projects       TEXT NOT NULL DEFAULT '[]',
    last_seen      TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'online',
    gpus_json      TEXT NOT NULL DEFAULT '[]',
    load_json      TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS resource_history (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id  INTEGER NOT NULL,
    ts      INTEGER NOT NULL,
    cpu_pct REAL,
    ram_gib REAL,
    vram_gib REAL,
    gpu_util_pct REAL,
    power_w REAL,
    power_limit_w REAL,
    gpu_clock_mhz REAL
);

-- Schema 49: one row a minute of what the host reports (tqdaemon.host_signals); no program names.
CREATE TABLE IF NOT EXISTS host_samples (
    ts             INTEGER NOT NULL,
    cpu_pct        REAL,
    cpu_perf_pct   REAL,
    cpu_power_w    REAL,
    commit_pct     REAL,
    ram_pct        REAL,
    temp_c         REAL,
    disk_busy_pct  REAL,
    user_idle_sec  REAL,
    locked         INTEGER,
    running_tasks  INTEGER NOT NULL DEFAULT 0,
    declared_cores REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_host_samples_ts ON host_samples(ts);

CREATE INDEX IF NOT EXISTS idx_resource_history_run_ts ON resource_history(run_id, ts);
CREATE INDEX IF NOT EXISTS idx_resource_history_ts ON resource_history(ts);
CREATE INDEX IF NOT EXISTS idx_tasks_yaml_source ON tasks(yaml_source);

-- W0.1: runs indexes — these were absent; /api/queue did a full table scan (O(n²))
CREATE INDEX IF NOT EXISTS idx_runs_project_task ON runs(project, task_id, run_id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status_worker ON runs(status, worker_id);
CREATE INDEX IF NOT EXISTS idx_tasks_updated_at ON tasks(updated_at);
CREATE INDEX IF NOT EXISTS idx_tasks_priority_enqueued ON tasks(priority DESC, enqueued_at ASC);
CREATE INDEX IF NOT EXISTS idx_tasks_admission
    ON tasks(status, enabled, priority DESC, enqueued_at ASC);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project);

CREATE TABLE IF NOT EXISTS project_usage (
    project     TEXT NOT NULL PRIMARY KEY,
    gpu_seconds REAL NOT NULL DEFAULT 0,
    cpu_seconds REAL NOT NULL DEFAULT 0,
    updated_at  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS usage_snapshot (
    ts          INTEGER NOT NULL,
    project     TEXT NOT NULL,
    operator    TEXT,
    cpu_seconds REAL NOT NULL DEFAULT 0,
    gpu_seconds REAL NOT NULL DEFAULT 0,  -- VRAM GiB x seconds
    gpu_busy_seconds REAL,  -- GPU utilisation x seconds; NULL = not recorded (before schema 50)
    run_seconds REAL,  -- running time, kept here because runs are deleted with their task
    gpu_run_seconds REAL,
    PRIMARY KEY (ts, project, operator)
);

CREATE TABLE IF NOT EXISTS usage_forecast (
    ts          INTEGER NOT NULL,
    project     TEXT NOT NULL,
    hours       INTEGER NOT NULL,
    run_seconds REAL NOT NULL,
    cpu_seconds REAL NOT NULL,
    gpu_seconds REAL NOT NULL,
    PRIMARY KEY (ts, project)
);

CREATE TABLE IF NOT EXISTS project_steer (
    project     TEXT PRIMARY KEY,
    level       TEXT NOT NULL,  -- first | boost | normal | throttle | idle | hold (see steer.py)
    max_tasks   INTEGER NOT NULL DEFAULT 0,
    keep_tasks  INTEGER NOT NULL DEFAULT 0,  -- running tasks the stop-the-excess check leaves alone
    until_ts    REAL,
    until_empty INTEGER NOT NULL DEFAULT 0,
    set_by      TEXT,
    set_at      REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_usage_snapshot_ts ON usage_snapshot(ts);

CREATE TABLE IF NOT EXISTS master_lease (
    singleton  INTEGER NOT NULL DEFAULT 1 PRIMARY KEY CHECK (singleton = 1),
    holder     TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    epoch      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS daemon_events (
    event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL,
    kind         TEXT NOT NULL,
    pid          INTEGER,
    instance_id  TEXT,
    epoch        INTEGER,
    detail_json  TEXT
);

CREATE INDEX IF NOT EXISTS idx_daemon_events_ts ON daemon_events(ts);

CREATE TABLE IF NOT EXISTS alert_rules (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    kind          TEXT NOT NULL,
    threshold     REAL NOT NULL,
    window_sec    INTEGER NOT NULL DEFAULT 3600,
    project       TEXT,
    action        TEXT NOT NULL DEFAULT 'notify',
    enabled       INTEGER NOT NULL DEFAULT 1,
    fire_count    INTEGER NOT NULL DEFAULT 0,
    last_fired_at TEXT
);

CREATE TABLE IF NOT EXISTS system_alerts (
    key           TEXT PRIMARY KEY,
    enabled       INTEGER NOT NULL DEFAULT 1,
    windows_toast INTEGER NOT NULL DEFAULT 1,
    last_fired_at TEXT,
    fire_count    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS api_usage (
    bucket_ts   TEXT NOT NULL,
    channel     TEXT NOT NULL,
    client      TEXT NOT NULL DEFAULT '',
    operator    TEXT NOT NULL DEFAULT '',
    project     TEXT NOT NULL DEFAULT '',
    op          TEXT NOT NULL,
    error_code  TEXT NOT NULL DEFAULT '',
    calls       INTEGER NOT NULL DEFAULT 0,
    total_ms    INTEGER NOT NULL DEFAULT 0,
    max_ms      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (bucket_ts, channel, client, operator, project, op, error_code)
);
CREATE INDEX IF NOT EXISTS idx_api_usage_bucket ON api_usage(bucket_ts);

CREATE TABLE IF NOT EXISTS operator_audit (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,
    actor    TEXT NOT NULL,
    action   TEXT NOT NULL,
    project  TEXT,
    target   TEXT,
    detail   TEXT
);

CREATE INDEX IF NOT EXISTS idx_operator_audit_ts ON operator_audit(ts DESC);

-- Webhooks that exhausted their retries; replayable via /api/notify/dead/<id>/retry.
CREATE TABLE IF NOT EXISTS notify_dead (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    url       TEXT NOT NULL,
    payload   TEXT NOT NULL,
    error     TEXT,
    attempts  INTEGER NOT NULL DEFAULT 0,
    failed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_operator_audit_project_ts ON operator_audit(project, ts);

CREATE TABLE IF NOT EXISTS api_tokens (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    token_hash   TEXT NOT NULL UNIQUE,
    prefix       TEXT NOT NULL,
    scope        TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT,
    projects     TEXT,
    expires_at   TEXT
);

-- C-002 (schema 34): idempotent submits; a retry with the same client_key returns these task_ids.
-- Old project ids after a rename (tq project rename): the old name keeps resolving to the new one.
CREATE TABLE IF NOT EXISTS project_aliases (
    old        TEXT NOT NULL PRIMARY KEY,
    new        TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Project messaging (schema 38): every message tqdaemon sends to a project; the `ui` / `mcp` channels read it.
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    last_ts     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    severity    TEXT NOT NULL,
    project     TEXT NOT NULL,
    task_id     TEXT,
    run_id      INTEGER,
    title       TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    refs        TEXT NOT NULL DEFAULT '[]',
    dedupe_key  TEXT NOT NULL,
    count       INTEGER NOT NULL DEFAULT 1,
    needs_reply INTEGER NOT NULL DEFAULT 0,
    channels    TEXT NOT NULL DEFAULT '[]',
    deliveries  TEXT NOT NULL DEFAULT '{}',
    data        TEXT NOT NULL DEFAULT '{}',
    acked_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_project ON messages(project, id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_dedupe ON messages(project, dedupe_key, id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_kind_ts ON messages(project, kind, ts);  -- per-kind/day rate limit (F-333)
-- F-403: hot-path indexes (/api/status open-message count, cron scan, MCP my_tasks).
CREATE INDEX IF NOT EXISTS idx_messages_open ON messages(project, severity) WHERE acked_at IS NULL;

-- T-208: ad-hoc GPU leases (interactive GPU work admitted by the scheduler).
CREATE TABLE IF NOT EXISTS gpu_leases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    status      TEXT NOT NULL,
    vram_gib    REAL NOT NULL,
    ttl_sec     INTEGER NOT NULL,
    priority    INTEGER NOT NULL DEFAULT 0,
    holder      TEXT NOT NULL DEFAULT '',
    pid         INTEGER,
    pid_create_time REAL,
    holder_host TEXT NOT NULL DEFAULT '',
    holder_instance TEXT NOT NULL DEFAULT '',
    epoch       INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    acquired_at TEXT,
    expires_at  TEXT,
    released_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_gpu_leases_status ON gpu_leases(status);

CREATE TABLE IF NOT EXISTS spec_blocks (
    project     TEXT NOT NULL,
    task_id     TEXT NOT NULL,
    spec_sha    TEXT NOT NULL,
    reason      TEXT NOT NULL,
    blocked_at  TEXT NOT NULL,
    PRIMARY KEY (project, task_id)
);

CREATE TABLE IF NOT EXISTS submit_keys (
    project    TEXT NOT NULL,
    client_key TEXT NOT NULL,
    body_hash  TEXT NOT NULL,
    task_ids   TEXT,
    path       TEXT,
    created_at REAL NOT NULL,
    PRIMARY KEY (project, client_key)
);
"""

_DEFAULT_CONFIG: dict[str, Any] = {
    "cpu_limit_pct": 50,
    "gpu_limit_pct": 100,
    "ram_limit_pct": 80,
    "ram_hard_limit_pct": 95,
    "graceful_stop_sec": 30,
    "scheduler_interval_sec": 5,
    "heartbeat_sec": 30,
    "frozen_threshold_sec": 600,
    "web_port": 8765,
    "bind_host": "127.0.0.1",
    "auth_token": "",
    "prevent_sleep": 1,
    # Start GPU tasks before CPU tasks (whatever their priority) while no GPU task runs.
    "gpu_first": 1,
    "preempt_enabled": 0,
    "preempt_cooldown_sec": 60,
    "preempt_checkpoint_wait_sec": 900,
    "gpu_temp_max_c": 0,
    "cpu_temp_max_c": 0,
    "commit_limit_pct": 0,
    "cpu_speed_min_pct": 0,
    "cpu_capacity_mode": "logical",
    "pause_on_battery": 0,
    "slow_host_sec": 2.0,
    # Process / GPU / host-RAM sampling on its own thread: a slow host cannot stall the scheduler tick.
    "sample_off_tick": 1,
    "pools": "",
    # `tq drain on`: no new starts; running tasks finish.
    "admission_drain": 0,
    # T-209: empty = never unload Ollama models.
    "ollama_unload_url": "",
    # S3: 1 = loopback clients need the token as well.
    "require_token_local": 0,
    # F-298: extra Host names accepted while no auth_token is set (comma-separated).
    "allowed_hosts": "",
    # T-210: extra hosts whose URLs in task metadata the web UI renders as links (loopback always is).
    "link_hosts": "",
    # Opt-in: charge running tasks their measured cores when above declared cpu_cores.
    "cpu_charge_measured": 0,
    # Wall-clock window between the cooperative-suspend control-file write
    # and SIGTERM, so a task actually has time to checkpoint before being
    # killed. 0 = old behavior (SIGTERM immediately, best-effort only).
    "suspend_grace_sec": 10,
    # Allow notify_url hosts outside loopback (SSRF risk — off by default).
    "notify_allow_remote": 0,
    "max_running_tasks": 0,
    "gpu_vram_limit_gib": 0,
    "max_cpu_cores": 0,
    "max_ram_gib": 0,
    "operator_max_running": 0,
    "operator_max_gpu_hours_day": 0,
    "operator_max_failed_day": 0,
    "operator_max_wall_hours_day": 0,
    # I-17: number of consecutive no-progress ticks before a hung remote task is re-queued
    # (only applies to tasks with idempotent: true; 0 = disabled)
    "hung_task_k": 5,
    # R9: decayed fair-share — half-life for exponential decay of project GPU/CPU usage
    "fairshare_halflife_days": 7,
    # Weight multiplier applied to accumulated gpu_seconds when sorting queued tasks
    "fairshare_weight": 1e-6,
    # Automatic queue ordering (sched_score.py): priority points added to each task's own priority.
    "sched_w_nearly_done": 10,
    "sched_w_short": 10,
    "sched_w_spread": 5,
    "sched_w_cpu_share": 5,
    "sched_short_ref_sec": 1800,
    # Weekly project.triage_failed message for failed tasks older than this many days (0 = off).
    "triage_failed_after_days": 7,
    # W4.11: warn when a project's YAML queue exceeds this count (0 = disabled)
    "max_queued_tasks_per_project": 500,
    # F-034: keys in VALID_CONFIG_KEYS that need defaults to survive restart
    "notify_on_attention": 0,
    "toast_notifications": 0,
    # --- admission control ---
    # Floor estimate for tasks that declare no ram_gib and have no run history,
    # so an undeclared task is never accounted as free.
    "default_task_ram_gib": 1.0,
    "resource_predict_runs": 5,
    # Max tasks started per scheduler tick. 1 staggers starts so each task's
    # real footprint becomes visible before the next admit. 0 = unlimited.
    "admit_max_per_tick": 1,
    # Optional extra soak between starts within a tick (0 = off).
    "admit_settle_sec": 0.0,
    # Max tasks running at once with no declaration and no history. Guards
    # matrix: expansions, which produce N same-shaped zero-history tasks.
    "max_concurrent_unknown": 1,
    # How long a freshly started task's estimate is reserved above its measured
    # usage, while it ramps up (model load can take 30-120s).
    "settle_window_sec": 180,
    # Victims stopped per tick under memory pressure, and the admission freeze
    # afterwards while the OS reclaims.
    "stop_max_per_tick": 2,
    "recovery_cooldown_sec": 30,
    # T-204: min seconds between scavenger preemptions.
    "scavenger_preempt_cooldown_sec": 60,
    # Log admission decisions without enforcing them.
    "admission_shadow_mode": 0,
    # F-232: service / Ollama probes run off the scheduler tick (0 = probe inline).
    "service_probe_background": 1,
    # Wave 7: new runs start through tqdaemon.run_wrapper so `tq restart` can leave them running.
    "adopt_on_restart": 0,
    # C-002: how long a submit client_key keeps returning its first result.
    "submit_key_ttl_sec": 86400,
    # PC-1: remote placement — binpack skips claim if a fresher peer scores better;
    # aging lets any feasible worker take a long-waiting task (anti-starvation).
    "placement_mode": "binpack",
    "task_cpu_priority": "below_normal",
    "daemon_cpu_priority": "above_normal",
    "placement_age_sec": 120,
    "placement_shadow_mode": 0,
    "placement_prefer_last_worker": 1,
    # P6: how many consecutive ticks the top-priority resource-blocked task holds a
    # reservation before it expires (and the queue falls back to normal for one tick).
    # 60 ticks * 5s = 5 min default. Also used as wall-time budget for remote P6 hold.
    "reservation_max_ticks": 60,
    # P7: EMA half-window for smoothing the live host CPU reading (seconds).
    # The scheduler tick is ~5s so 30s ≈ 6 ticks of smoothing.
    "cpu_measure_ema_sec": 30,
    # P8: per-device VRAM threshold at which a running GPU task is stopped.
    # Mirrors ram_hard_limit_pct; 0 = disabled.
    "vram_hard_limit_pct": 95,
    # F-001: minimum wall-clock gap (seconds) that counts as a sleep/hibernate
    # wake. 0 = use auto (max(2*scheduler_interval, 30)). Raise this if lid-close
    # wakes are too aggressively killing tasks on a laptop.
    "clock_jump_threshold_sec": 0,
    # After this many clock-jump interrupts per task in the window, leave the task
    # interrupted instead of auto-requeueing (0 = unlimited / disabled).
    "clock_jump_max_requeue": 3,
    "clock_jump_requeue_window_sec": 3600,
    # F-075
    "gpu_util_warn_pct": 15,
    "ram_settle_sec": 1800,
    "ram_leak_warn_gib_per_hour": 1.0,
    "max_concurrent_tasks": 0,
}


_MIGRATE_THREAD_LOCK = threading.Lock()


@contextlib.contextmanager
def _migration_lock(db_path: Path):
    """Serialize schema migration across threads and processes.

    Two daemons/CLIs upgrading at once otherwise race on ``ALTER TABLE`` and fail
    with "duplicate column". The second opener waits, then finds the work done.
    """
    lock_path = db_path.with_name(db_path.name + ".migrate.lock")
    with _MIGRATE_THREAD_LOCK:
        fh = open(lock_path, "a+b")
        try:
            deadline = time.monotonic() + 180
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"schema migration lock {lock_path} held >180s by another process") from None
                    time.sleep(0.1)
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            fh.close()


def open_db(db_path: Path, *, migrate: bool = True) -> sqlite3.Connection:
    """Open the queue DB (migrations are serialized by a lock file).

    F-204: ``migrate=False`` still upgrades an outdated schema, but always under
    the migration lock (never race the daemon's migrator).
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Hot path: an up-to-date schema needs no lock, executescript or ALTER probes.
    if db_path.exists():
        conn = _open_if_current(db_path)
        if conn is not None:
            return _tune(conn)
        _refuse_newer_schema(db_path)
    # Outdated / missing version: always take the lock, even for migrate=False
    # callers (CLI/MCP reads) so concurrent ALTER probes cannot corrupt the DB.
    with _migration_lock(db_path):
        return _tune(_open_db_impl(db_path, migrate=True))


def _tune(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Per-connection pragmas. In WAL mode ``synchronous=NORMAL`` cannot corrupt the DB; it only
    risks the last commits on power loss, and avoids an fsync on every commit (progress writes
    run ~2/s per task)."""
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


class SchemaTooNewError(RuntimeError):
    """The DB was written by a newer tqdaemon; migrating it down would drop its settings."""


def _refuse_newer_schema(db_path: Path) -> None:
    """Never 'migrate' a DB whose schema is newer than this code: _seed_config would prune
    config keys this version does not know and write schema_version back down."""
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            row = conn.execute("SELECT value FROM config WHERE key='schema_version'").fetchone()
        finally:
            conn.close()
        stored = json.loads(row[0]) if row else None
    except (sqlite3.Error, ValueError, TypeError):
        return  # missing table / unreadable value: the normal migrate path handles it
    if isinstance(stored, int) and stored > SCHEMA_VERSION:
        raise SchemaTooNewError(
            f"{db_path} has schema {stored}, newer than this tqdaemon ({SCHEMA_VERSION}). "
            "Upgrade tqdaemon (pip install -U tqdaemon) instead of opening it with an older version."
        )


def _open_if_current(db_path: Path) -> sqlite3.Connection | None:
    """Connection when ``schema_version`` already equals ``SCHEMA_VERSION``, else None."""
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT value FROM config WHERE key='schema_version'").fetchone()
        if row and json.loads(row["value"]) == SCHEMA_VERSION:
            ensure_wal(conn)
            conn.execute("PRAGMA foreign_keys=ON")
            return conn
    except (sqlite3.Error, ValueError):
        pass
    conn.close()
    return None


def ensure_wal(conn: sqlite3.Connection) -> None:
    """Switch to WAL only when the file is not in WAL yet. The mode is stored in the database, and
    ``PRAGMA journal_mode=WAL`` on every new connection contends for locks with connections opening or
    closing at the same time (the daemon stalled in exactly that statement under load)."""
    mode = conn.execute("PRAGMA journal_mode").fetchone()
    if not mode or str(mode[0]).lower() != "wal":
        conn.execute("PRAGMA journal_mode=WAL")
    # F-350: after a checkpoint, truncate the WAL file back to 64 MiB instead of leaving it at its high-water mark.
    conn.execute("PRAGMA journal_size_limit = 67108864")


def _add_measured_usage(conn: sqlite3.Connection, run_columns: list[str]) -> None:
    """Schema 50: CPU and GPU time per run, GPU-busy time per hour; filled from the 7 days of samples there are."""
    snap_cols = {row["name"] for row in conn.execute("PRAGMA table_info(usage_snapshot)").fetchall()}
    fill = "cpu_seconds" not in run_columns
    _ensure_col(conn, run_columns, "runs", "cpu_seconds", "REAL")
    _ensure_col(conn, run_columns, "runs", "gpu_busy_seconds", "REAL")
    for name in ("gpu_busy_seconds", "run_seconds", "gpu_run_seconds"):
        _ensure_col(conn, snap_cols, "usage_snapshot", name, "REAL")
    if not fill:
        return
    # A sample stands for the time to the next one, at most two minutes (gaps: daemon down, computer asleep).
    conn.execute(
        "CREATE TEMP TABLE _measured AS SELECT run_id, ts, cpu_pct * dt / 100.0 * ? AS cpu_s, "
        "COALESCE(gpu_util_pct, 0) * dt / 100.0 AS gpu_s FROM (SELECT *, "
        "MIN(120, COALESCE(LEAD(ts) OVER (PARTITION BY run_id ORDER BY ts) - ts, 0)) AS dt FROM resource_history)",
        (os.cpu_count() or 1,),
    )
    conn.execute(
        "UPDATE runs SET cpu_seconds = m.c, gpu_busy_seconds = m.g FROM "
        "(SELECT run_id, SUM(cpu_s) AS c, SUM(gpu_s) AS g FROM _measured GROUP BY run_id) AS m "
        "WHERE runs.run_id = m.run_id"
    )
    # One row per hour and project may exist per operator: put the whole hour on one of them.
    conn.execute(
        "UPDATE usage_snapshot SET gpu_busy_seconds = m.g FROM (SELECT r.project, h.ts / 3600 * 3600 AS hour, "
        "SUM(h.gpu_s) AS g FROM _measured h JOIN runs r USING (run_id) GROUP BY 1, 2) AS m "
        "WHERE usage_snapshot.project = m.project AND usage_snapshot.ts = m.hour AND usage_snapshot.rowid = "
        "(SELECT MIN(u.rowid) FROM usage_snapshot u WHERE u.project = m.project AND u.ts = m.hour)"
    )
    conn.execute("DROP TABLE _measured")
    # Running time of the runs that still exist.
    seconds: dict[tuple[str, int], list[float]] = {}
    for project, start, end, vram in conn.execute(
        "SELECT project, unixepoch(started_at), unixepoch(finished_at), peak_vram_gib FROM runs "
        "WHERE unixepoch(finished_at) > unixepoch(started_at) AND worker_id IS NULL"
    ).fetchall():
        for hour in range(start // 3600 * 3600, end, 3600):
            part = min(end, hour + 3600) - max(start, hour)
            got = seconds.setdefault((project, hour), [0.0, 0.0])
            got[0] += part
            got[1] += part if (vram or 0) > 0.1 else 0.0
    conn.executemany(
        "UPDATE usage_snapshot SET run_seconds = ?, gpu_run_seconds = ? WHERE rowid = "
        "(SELECT MIN(rowid) FROM usage_snapshot WHERE project = ? AND ts = ?)",
        [(run, gpu, project, hour) for (project, hour), (run, gpu) in seconds.items()],
    )


def _ensure_col(conn: sqlite3.Connection, existing: Any, table: str, name: str, definition: str) -> None:
    """``ALTER TABLE ... ADD COLUMN`` when ``name`` is not in ``existing`` (the table's column names)."""
    if name not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _migrate_workers_columns(conn: sqlite3.Connection) -> None:
    """Schema step: ensure workers table has fencing / load / trust columns (D3)."""
    cursor = conn.execute("PRAGMA table_info(workers)")
    worker_columns = [row["name"] for row in cursor.fetchall()]
    if not worker_columns:
        return
    for name, definition in (
        ("projects", "TEXT NOT NULL DEFAULT '[]'"),
        ("gpus_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("version", "TEXT"),
        ("schema_version", "INTEGER"),
        ("registered_ip", "TEXT"),  # F-007
        ("load_json", "TEXT NOT NULL DEFAULT '{}'"),  # R-008
        ("session_id", "TEXT"),  # R-005
        ("worker_epoch", "INTEGER NOT NULL DEFAULT 0"),
        ("credential_hash", "TEXT"),  # C1
        ("trust", "TEXT NOT NULL DEFAULT 'trusted'"),  # C2
        ("instance_id", "TEXT"),  # C3
    ):
        if name not in worker_columns:
            conn.execute(f"ALTER TABLE workers ADD COLUMN {name} {definition}")


def _open_db_impl(db_path: Path, *, migrate: bool = True) -> sqlite3.Connection:
    """Open the queue DB.

    When ``migrate=False`` and ``schema_version`` already matches
    ``SCHEMA_VERSION``, skip executescript / ALTER probes / seed writes.
    Outdated or missing version always falls through to a full migrate.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    if not migrate:
        try:
            row = conn.execute("SELECT value FROM config WHERE key='schema_version'").fetchone()
            stored = json.loads(row["value"]) if row else None
            if stored == SCHEMA_VERSION:
                ensure_wal(conn)
                conn.execute("PRAGMA foreign_keys=ON")
                return conn
        except sqlite3.Error:
            pass  # fall through to full migrate
    conn.executescript(_SCHEMA)
    conn.commit()
    try:
        cursor = conn.execute("PRAGMA table_info(runs)")
        columns = [row["name"] for row in cursor.fetchall()]
        _ensure_col(conn, columns, "runs", "peak_ram_gib", "REAL")
        _ensure_col(conn, columns, "runs", "peak_private_gib", "REAL")  # F-275: commit/private bytes
        _ensure_col(conn, columns, "runs", "peak_vram_gib", "REAL")
        _ensure_col(conn, columns, "runs", "peak_cpu_pct", "REAL")
        _ensure_col(conn, columns, "runs", "worker_id", "TEXT")
        _ensure_col(conn, columns, "runs", "last_error_code", "TEXT")
        _ensure_col(conn, columns, "runs", "lease_expires_at", "TEXT")
        _ensure_col(conn, columns, "runs", "pid", "INTEGER")
        _ensure_col(conn, columns, "runs", "pid_create_time", "REAL")
        _ensure_col(conn, columns, "runs", "sleep_tier", "INTEGER")
        _ensure_col(conn, columns, "runs", "stopped_by", "TEXT")
        _ensure_col(conn, columns, "runs", "error_category", "TEXT")
        _ensure_col(conn, columns, "runs", "metrics_json", "TEXT")
        _ensure_col(conn, columns, "runs", "stop_reason", "TEXT")
        if "finalize_token" not in columns:
            # F-055: per-claim secret so only the claiming worker can finalize
            conn.execute("ALTER TABLE runs ADD COLUMN finalize_token TEXT")
        # P9: estimate telemetry — store predicted alongside peak so accuracy
        # is queryable without re-running the estimator.
        _ensure_col(conn, columns, "runs", "estimated_ram_gib", "REAL")
        _ensure_col(conn, columns, "runs", "estimated_vram_gib", "REAL")
        # C-033: content fingerprint for idempotent cache skip
        _ensure_col(conn, columns, "runs", "content_fingerprint", "TEXT")
        # F-150: durable remote log-chunk sequence (survives daemon restart).
        _ensure_col(conn, columns, "runs", "last_log_seq", "INTEGER")

        # Resource history — GPU util samples (nullable for older rows)
        rh_cols = {row["name"] for row in conn.execute("PRAGMA table_info(resource_history)").fetchall()}
        for name in ("gpu_util_pct", "power_w", "power_limit_w", "gpu_clock_mhz"):
            _ensure_col(conn, rh_cols, "resource_history", name, "REAL")
        _ensure_col(conn, columns, "runs", "gpu_power_json", "TEXT")  # schema 51
        _add_measured_usage(conn, columns)

        cursor = conn.execute("PRAGMA table_info(tasks)")
        task_columns = [row["name"] for row in cursor.fetchall()]
        _ensure_col(conn, task_columns, "tasks", "force_run", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "exclusive_project", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "dispatch", "TEXT NOT NULL DEFAULT 'local'")
        _ensure_col(conn, task_columns, "tasks", "requires", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_col(conn, task_columns, "tasks", "bundle_hash", "TEXT")
        _ensure_col(conn, task_columns, "tasks", "code_provider", "TEXT NOT NULL DEFAULT ''")
        _ensure_col(conn, task_columns, "tasks", "last_error_code", "TEXT")
        _ensure_col(conn, task_columns, "tasks", "block_reason", "TEXT")
        # v22: provenance (who/how a task was created) -- analytics only, nullable.
        for _col in ("submitted_via", "submitted_by", "client_info"):
            if _col not in task_columns:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {_col} TEXT")
        _ensure_col(conn, task_columns, "tasks", "started_by", "TEXT")
        _ensure_col(conn, task_columns, "tasks", "max_attempts", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "notify_url", "TEXT")
        _ensure_col(conn, task_columns, "tasks", "tags", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_col(conn, task_columns, "tasks", "suite", "TEXT NOT NULL DEFAULT ''")
        _ensure_col(conn, task_columns, "tasks", "env", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_col(conn, task_columns, "tasks", "idempotent", "INTEGER NOT NULL DEFAULT 0")
        if "execution_semantics" not in task_columns:
            # R-011: explicit attempt recovery policy (default non_idempotent)
            conn.execute("ALTER TABLE tasks ADD COLUMN execution_semantics TEXT NOT NULL DEFAULT 'non_idempotent'")
        _ensure_col(conn, task_columns, "tasks", "metadata", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_col(conn, task_columns, "tasks", "grp", "TEXT NOT NULL DEFAULT ''")
        _ensure_col(conn, task_columns, "tasks", "artifacts", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_col(conn, task_columns, "tasks", "artifacts_required", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "on_complete", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_col(conn, task_columns, "tasks", "on_fail", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_col(
            conn, task_columns, "tasks", "notify", "TEXT NOT NULL DEFAULT '[]'"
        )  # per-task message subscriptions
        _ensure_col(conn, task_columns, "tasks", "transfer", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_col(conn, task_columns, "tasks", "requires_services", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_col(conn, task_columns, "tasks", "overridable_args", "TEXT NOT NULL DEFAULT '[]'")
        if "args_override" not in task_columns:
            # R2: one-shot arg override written by tq retry --set, cleared after pickup
            conn.execute("ALTER TABLE tasks ADD COLUMN args_override TEXT")
        _ensure_col(conn, task_columns, "tasks", "processed_at", "TEXT")
        _ensure_col(conn, task_columns, "tasks", "hung_task_k", "INTEGER")
        _ensure_col(conn, task_columns, "tasks", "expected_duration_sec", "INTEGER")
        _ensure_col(conn, task_columns, "tasks", "run_window", "TEXT NOT NULL DEFAULT ''")
        _ensure_col(conn, task_columns, "tasks", "progress_timeout_sec", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "requires_approval", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "preempt", "TEXT NOT NULL DEFAULT '{}'")  # schema 44
        # schema 48: content cache is opt-in (YAML cache: content); an explicit retry bypasses it once.
        _ensure_col(conn, task_columns, "tasks", "content_cache", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "cache_bypass", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "approved", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "finished_at", "TEXT")
        _ensure_col(conn, task_columns, "tasks", "schedule", "TEXT")
        _ensure_col(conn, task_columns, "tasks", "rearm_on", "TEXT NOT NULL DEFAULT ''")
        _ensure_col(conn, task_columns, "tasks", "teardown", "TEXT")
        _ensure_col(conn, task_columns, "tasks", "yaml_num", "INTEGER")
        _ensure_col(conn, task_columns, "tasks", "auto_retry_on_cap", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "max_auto_retries", "INTEGER NOT NULL DEFAULT 20")
        if "retry_backoff_sec" not in task_columns:
            # schema 35: exponential backoff between re-admissions of a failing task
            conn.execute("ALTER TABLE tasks ADD COLUMN retry_backoff_sec INTEGER NOT NULL DEFAULT 0")
        if "min_trust" not in task_columns:
            # C2: minimum worker trust tier required for this task
            conn.execute("ALTER TABLE tasks ADD COLUMN min_trust TEXT NOT NULL DEFAULT ''")
        if "task_class" not in task_columns:
            # T-204: scheduling class (normal | scavenger)
            conn.execute("ALTER TABLE tasks ADD COLUMN task_class TEXT NOT NULL DEFAULT 'normal'")
        if "on_dependency_failure" not in task_columns:
            # T-206: block (default) | cancel dependents of a failed dependency
            conn.execute("ALTER TABLE tasks ADD COLUMN on_dependency_failure TEXT NOT NULL DEFAULT 'block'")
        _ensure_col(conn, task_columns, "tasks", "negative_exit_codes", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_col(conn, task_columns, "tasks", "on_dependency_negative", "TEXT NOT NULL DEFAULT 'run'")
        _ensure_col(conn, task_columns, "tasks", "cap_auto_retry_count", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "retry_attempt_baseline", "INTEGER NOT NULL DEFAULT 0")
        # T-202 / T-203: OR-deps + spawner lineage (runtime column; not wiped by sync)
        _ensure_col(conn, task_columns, "tasks", "depends_on_any", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_col(conn, task_columns, "tasks", "spawned_by", "TEXT")
        # D1: content-addressed data transfer block
        _ensure_col(conn, task_columns, "tasks", "data", "TEXT")
        # G3: p50 of last-N completed run durations for this task
        _ensure_col(conn, task_columns, "tasks", "predicted_duration_sec", "REAL")
        # P1: denormalized last run id — eliminates MAX(run_id) subquery in list
        if "last_run_id" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN last_run_id INTEGER REFERENCES runs(run_id)")
            conn.execute(
                "UPDATE tasks SET last_run_id = ("
                "  SELECT MAX(run_id) FROM runs"
                "  WHERE runs.project = tasks.project AND runs.task_id = tasks.task_id"
                ")"
            )
        # Hygiene / scale: denormalized run counts (avoids full runs GROUP BY on tq list)
        _ensure_col(conn, task_columns, "tasks", "total_run_count", "INTEGER NOT NULL DEFAULT 0")
        _ensure_col(conn, task_columns, "tasks", "completed_run_count", "INTEGER NOT NULL DEFAULT 0")
        # One-shot backfill when either column was just added or still all zeros with runs present.
        need_backfill = conn.execute(
            "SELECT 1 FROM tasks t WHERE EXISTS ("
            "  SELECT 1 FROM runs r WHERE r.project = t.project AND r.task_id = t.task_id"
            ") AND COALESCE(t.total_run_count, 0) = 0 LIMIT 1"
        ).fetchone()
        if need_backfill:
            conn.execute(
                "UPDATE tasks SET "
                "total_run_count = ("
                "  SELECT COUNT(*) FROM runs r "
                "  WHERE r.project = tasks.project AND r.task_id = tasks.task_id"
                "), "
                "completed_run_count = ("
                "  SELECT COUNT(*) FROM runs r "
                "  WHERE r.project = tasks.project AND r.task_id = tasks.task_id "
                "  AND r.status = 'completed'"
                ")"
            )

        # I-15: index for fast tag filtering
        # tags is a JSON string matched with LIKE/json: this index never helped and costs writes.
        conn.execute("DROP INDEX IF EXISTS idx_tasks_tags")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_finished_at ON runs(finished_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_started_at ON runs(started_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_grp ON tasks(grp)")
        # F-403: cron scan and MCP my_tasks (columns added by the migrations above).
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_schedule ON tasks(schedule) WHERE schedule IS NOT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_started_by ON tasks(started_by)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_submitted_by ON tasks(submitted_by)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project_status ON tasks(project, status)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tasks_admission ON tasks(status, enabled, priority DESC, enqueued_at ASC)"
        )

        # v40: the queue view's default sort (status rank, then newest update) as an expression
        # index, so /api/queue pages without a temp B-tree sort over every task.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tasks_status_rank ON tasks("
            + STATUS_RANK_SQL.replace("t.status", "status")
            + ", updated_at DESC)"
        )

        # resource_history already created in _SCHEMA above (W5.6: removed duplicate block)

        _migrate_workers_columns(conn)

        # F-428 / schema 45: fingerprint GPU lease holder against PID reuse.
        # C-044 / schema 46: host + instance uuid + fencing epoch on grant/release.
        _lease_cols = [row["name"] for row in conn.execute("PRAGMA table_info(gpu_leases)").fetchall()]
        _ensure_col(conn, _lease_cols, "gpu_leases", "pid_create_time", "REAL")
        _ensure_col(conn, _lease_cols, "gpu_leases", "holder_host", "TEXT NOT NULL DEFAULT ''")
        _ensure_col(conn, _lease_cols, "gpu_leases", "holder_instance", "TEXT NOT NULL DEFAULT ''")
        _ensure_col(conn, _lease_cols, "gpu_leases", "epoch", "INTEGER NOT NULL DEFAULT 0")

        # A1: Migrate requires_paths from absolute to relative (normalize separators)
        try:
            rows = conn.execute(
                "SELECT task_id, project, requires_paths FROM tasks WHERE requires_paths LIKE '%\\\\%'"
            ).fetchall()
            for row in rows:
                paths = json_list(row["requires_paths"])
                normalized = [str(p).replace("\\", "/") for p in paths]
                if paths and normalized != [str(p) for p in paths]:
                    conn.execute(
                        "UPDATE tasks SET requires_paths = ? WHERE project = ? AND task_id = ?",
                        (json.dumps(normalized), row["project"], row["task_id"]),
                    )
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - best-effort migration must never block opening the DB
            # Best-effort (paths stay un-normalised), but never silent.
            conn.rollback()
            print(f"[queue] warn: requires_paths normalisation skipped: {exc}", file=sys.stderr, flush=True)

        # Per-token project allowlist (JSON list; NULL/empty = unrestricted).
        _tok_cols = [row["name"] for row in conn.execute("PRAGMA table_info(api_tokens)").fetchall()]
        if _tok_cols and "projects" not in _tok_cols:
            conn.execute("ALTER TABLE api_tokens ADD COLUMN projects TEXT")
        if _tok_cols and "expires_at" not in _tok_cols:  # optional token lifetime (NULL = never expires)
            conn.execute("ALTER TABLE api_tokens ADD COLUMN expires_at TEXT")

        cursor = conn.execute("PRAGMA table_info(runs)")
        run_columns = [row["name"] for row in cursor.fetchall()]
        if "worker_session_id" not in run_columns and len(run_columns) > 0:
            conn.execute("ALTER TABLE runs ADD COLUMN worker_session_id TEXT")
        if "package_hash" not in run_columns and len(run_columns) > 0:
            conn.execute("ALTER TABLE runs ADD COLUMN package_hash TEXT")
        if "wall_sec" not in run_columns and len(run_columns) > 0:
            # G3: elapsed wall-clock seconds recorded at finalize time
            conn.execute("ALTER TABLE runs ADD COLUMN wall_sec INTEGER")
        if "git_state" not in run_columns and len(run_columns) > 0:
            conn.execute("ALTER TABLE runs ADD COLUMN git_state TEXT")  # schema 43
        # Run diff: spec snapshot (command, effective args, env *names* only - never values).
        for _col in ("spec_command", "args_json", "env_keys_json"):
            if _col not in run_columns and len(run_columns) > 0:
                conn.execute(f"ALTER TABLE runs ADD COLUMN {_col} TEXT")
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS trg_runs_spec_snapshot AFTER INSERT ON runs "
            "BEGIN "
            "UPDATE runs SET "
            "spec_command = (SELECT command FROM tasks WHERE project = NEW.project AND task_id = NEW.task_id), "
            "args_json = (SELECT COALESCE(args_override, args) FROM tasks "
            "WHERE project = NEW.project AND task_id = NEW.task_id), "
            "env_keys_json = (SELECT json_group_array(key) FROM json_each("
            "(SELECT CASE WHEN json_valid(env) THEN env ELSE '{}' END FROM tasks "
            "WHERE project = NEW.project AND task_id = NEW.task_id))) "
            "WHERE run_id = NEW.run_id; "
            "END"
        )

        # One approval, one start: any new run row (local or remote) uses it up.
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS trg_runs_consume_approval AFTER INSERT ON runs "
            "BEGIN UPDATE tasks SET approved = 0 WHERE project = NEW.project AND task_id = NEW.task_id AND approved = 1; END"
        )

        # F-058: fencing epoch for master_lease (daemon incarnation identity)
        lease_cols = [row["name"] for row in conn.execute("PRAGMA table_info(master_lease)").fetchall()]
        if lease_cols and "epoch" not in lease_cols:
            conn.execute("ALTER TABLE master_lease ADD COLUMN epoch INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    except Exception:
        # W0.4: migration failures must surface loudly — a silently-ignored failed
        # ALTER is worse than a crash because the DB appears valid while columns are missing.
        import logging as _logging

        _logging.getLogger(__name__).exception("open_db: migration failed — check schema")
        raise
    _seed_config(conn)
    try:
        from tqdaemon.system_alerts import seed_system_alerts

        seed_system_alerts(conn)
    except Exception:
        import logging as _logging

        _logging.getLogger(__name__).exception("open_db: system_alerts seed failed")
        raise
    # Only write schema_version when it differs — avoids a write on every CLI
    # invocation (tq status, tq list, …) which contended the WAL write lock with
    # the daemon and caused spurious "database is locked" errors.
    row = conn.execute("SELECT value FROM config WHERE key='schema_version'").fetchone()
    stored = json.loads(row["value"]) if row else None
    if stored != SCHEMA_VERSION:
        conn.execute(
            "INSERT OR REPLACE INTO config (key, value) VALUES ('schema_version', ?)",
            (json.dumps(SCHEMA_VERSION),),
        )
        conn.commit()
    return conn


def _seed_config(conn: sqlite3.Connection) -> None:
    from tqdaemon.config import VALID_CONFIG_KEYS as _VCK

    _keep = set(_CORE_CONFIG_KEYS) | set(_VCK.keys())
    # Read-only pre-check: skip all writes if the DB is already fully seeded and
    # contains no stale keys.  This matters for CLI commands (tq status, tq list,
    # etc.) that call open_db while the daemon may be mid-transaction: a pure read
    # never contends on the WAL write lock, avoiding spurious "database is locked".
    # Monotonic write-counter avoids false hits on 1-second mtime-resolution FSes.
    global _seed_config_writes
    try:
        db_path_str = conn.execute("PRAGMA database_list").fetchone()[2] or ""
    except (sqlite3.Error, TypeError, IndexError):
        db_path_str = ""

    if db_path_str and _seed_config_cache.get(db_path_str) == _seed_config_writes:
        return

    existing = {r["key"] for r in conn.execute("SELECT key FROM config").fetchall()}
    needs_insert = any(k not in existing for k in _DEFAULT_CONFIG) or "schema_version" not in existing
    stale = {
        k
        for k in existing
        if k not in _keep
        and not k.startswith("project_paused_")
        and not k.startswith("project_limit_")
        and not k.startswith("set_limit_")
        and not k.startswith("project_frozen_")
        and not k.startswith("project_color_")
        and not k.startswith("freeze_")
    }
    if not needs_insert and not stale:
        if db_path_str:
            _seed_config_cache[db_path_str] = _seed_config_writes
        return

    for key, value in _DEFAULT_CONFIG.items():
        conn.execute(
            "INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)",
            (key, json.dumps(value)),
        )
    conn.execute(
        "INSERT OR IGNORE INTO config (key, value) VALUES ('schema_version', ?)",
        (json.dumps(SCHEMA_VERSION),),
    )
    # F-034: keep-set is the union of hard-coded core keys and every key
    # reachable via `tq config set` (VALID_CONFIG_KEYS).  Any key not in
    # either bucket is pruned — this prevents accumulation of stale entries
    # without silently deleting operator-configured values.
    for k in stale:
        conn.execute("DELETE FROM config WHERE key = ?", (k,))
    conn.commit()
    _seed_config_writes += 1
    if db_path_str:
        _seed_config_cache[db_path_str] = _seed_config_writes


_seed_config_writes: int = 0
_seed_config_cache: dict[str, int] = {}


def bump_seed_config_writes() -> None:
    """Invalidate the "already seeded" cache after any config write (called by ``db.set_config``)."""
    global _seed_config_writes
    _seed_config_writes += 1
