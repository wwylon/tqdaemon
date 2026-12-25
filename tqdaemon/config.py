"""State home resolution and project registry.

All daemon state lives in one directory (default ``~/.tqdaemon``, override
with the ``TQDAEMON_HOME`` environment variable):

    ~/.tqdaemon/
      projects.yaml     # project registry (see Project)
      queue.db          # one SQLite DB, all projects
      daemon.pid
      daemon.log
      logs/<project>/<task_id>_<ts>.log
      locks/gpu.lock    # present while a local GPU task runs (F-241)

``projects.yaml`` format::

    projects:
      cardgame:
        root: /path/to/cardgame
        queue_dir: experiments/operator_queue     # optional, this is the default
        set: games/card                          # optional project-set path (tree)
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_QUEUE_DIR = "experiments/operator_queue"
ENV_HOME = "TQDAEMON_HOME"
# Rename compat (taskqueue -> tqdaemon): the new names are honoured first, the legacy ones still work.
ENV_HOME_LEGACY = "TASKQUEUE_HOME"
HOME_DIRNAMES = (".tqdaemon", ".taskqueue")  # lookup order under ~
DEFAULT_HOME_DIRNAME = ".tqdaemon"  # what a fresh install creates
PROJECT_DIRNAMES = (".tqdaemon", ".taskqueue")  # per-project config dir, lookup order
DEFAULT_PROJECT_DIRNAME = ".tqdaemon"


def env_home_value() -> str | None:
    """``$TQDAEMON_HOME`` if set, else the legacy ``$TASKQUEUE_HOME``."""
    return os.environ.get(ENV_HOME) or os.environ.get(ENV_HOME_LEGACY) or None


# Master↔worker / client control protocol major version (bump on breaking changes).
PROTOCOL_VERSION = 1
MIN_SUPPORTED_PROTOCOL = 1
MAX_SUPPORTED_PROTOCOL = PROTOCOL_VERSION

# Remote run lease TTL (seconds). Heartbeat / log-chunk renews the lease.
LEASE_TTL_SEC = 90
# Worker stops the child this many seconds before lease expiry if heartbeats fail (R-012).
LEASE_SAFETY_MARGIN_SEC = 15
# Workers with last_seen older than this are marked offline.
WORKER_OFFLINE_SEC = 90
# Heartbeat interval (seconds). Halved from 30s to 15s alongside G1 command long-poll.
WORKER_HEARTBEAT_SEC = 15
# R-007: max seconds a worker may long-poll GET /api/worker/next-task?wait=
WORK_LONGPOLL_MAX_SEC = 30
# F-074: master fencing lease (daemon incarnation). Longer than run leases so a
# blocked scheduler tick / heavy sync cannot expire fencing within ~90s and 503
# all worker register/heartbeat/next-task calls ("not master").
MASTER_LEASE_TTL_SEC = 600
MASTER_LEASE_RENEW_SEC = 60

VALID_CONFIG_KEYS = {
    "cpu_limit_pct": (int, 10, 100),
    "gpu_limit_pct": (int, 0, 100),
    "ram_limit_pct": (int, 10, 100),
    "ram_hard_limit_pct": (int, 10, 100),
    "graceful_stop_sec": (int, 5, 300),
    "scheduler_interval_sec": (int, 1, 60),
    "heartbeat_sec": (int, 5, 300),
    "frozen_threshold_sec": (int, 60, 3600),
    "web_port": (int, 1024, 65535),
    # Slice H publish
    "bind_host": (str, 1, 253),  # length bounds
    "auth_token": (str, 0, 256),
    "prevent_sleep": (int, 0, 1),
    "gpu_first": (int, 0, 1),
    "preempt_enabled": (int, 0, 1),
    "preempt_cooldown_sec": (int, 0, 3600),
    "preempt_checkpoint_wait_sec": (int, 0, 7200),
    "gpu_temp_max_c": (int, 0, 110),
    "cpu_temp_max_c": (int, 0, 110),
    "commit_limit_pct": (int, 0, 100),
    "cpu_speed_min_pct": (int, 0, 100),
    "cpu_capacity_mode": (str, 1, 32),
    "pause_on_battery": (int, 0, 1),
    "slow_host_sec": (float, 0.0, 60.0),
    "sample_off_tick": (int, 0, 1),
    "pools": (str, 0, 500),
    "admission_drain": (int, 0, 1),
    "ollama_unload_url": (str, 0, 253),
    "require_token_local": (int, 0, 1),
    "allowed_hosts": (str, 0, 500),
    "link_hosts": (str, 0, 500),
    "cpu_charge_measured": (int, 0, 1),
    "suspend_grace_sec": (int, 0, 600),
    "notify_allow_remote": (int, 0, 1),
    "max_running_tasks": (int, 0, 256),
    "gpu_vram_limit_gib": (float, 0.0, 1000.0),
    "max_cpu_cores": (int, 0, 1024),
    "max_ram_gib": (float, 0.0, 10000.0),
    # C-036: per-operator/agent quotas (0 = off); keyed by tasks.started_by
    "operator_max_running": (int, 0, 256),
    "operator_max_gpu_hours_day": (float, 0.0, 10000.0),
    "operator_max_failed_day": (int, 0, 100000),
    "operator_max_wall_hours_day": (float, 0.0, 10000.0),
    "notify_on_attention": (int, 0, 1),
    "toast_notifications": (int, 0, 1),
    "max_queued_tasks_per_project": (int, 0, 10000),
    # F-046: these were in _DEFAULT_CONFIG but missing here — couldn't be set via `tq config set`
    "fairshare_halflife_days": (float, 0.1, 365.0),
    "fairshare_weight": (float, 0.0, 1.0),
    "sched_w_nearly_done": (float, 0.0, 100.0),
    "sched_w_short": (float, 0.0, 100.0),
    "sched_w_spread": (float, 0.0, 100.0),
    "sched_w_cpu_share": (float, 0.0, 100.0),
    "sched_short_ref_sec": (float, 1.0, 604800.0),
    "triage_failed_after_days": (int, 0, 365),
    "hung_task_k": (int, 0, 100),
    # scheduler_resources.md — admission control
    "default_task_ram_gib": (float, 0.0, 1000.0),
    "resource_predict_runs": (int, 1, 100),
    "admit_max_per_tick": (int, 0, 256),
    "admit_candidate_window": (int, 0, 10000),
    "admit_settle_sec": (float, 0.0, 60.0),
    "max_concurrent_unknown": (int, 0, 256),
    "settle_window_sec": (int, 0, 3600),
    "stop_max_per_tick": (int, 1, 32),
    "recovery_cooldown_sec": (int, 0, 3600),
    "scavenger_preempt_cooldown_sec": (int, 0, 3600),
    "admission_shadow_mode": (int, 0, 1),
    "service_probe_background": (int, 0, 1),
    "adopt_on_restart": (int, 0, 1),
    "submit_key_ttl_sec": (int, 60, 30 * 86400),
    # P6-P8
    "reservation_max_ticks": (int, 0, 3600),
    "cpu_measure_ema_sec": (float, 1.0, 600.0),
    "vram_hard_limit_pct": (int, 0, 100),
    # F-001: 0 = auto (max(2*scheduler_interval, 30)); >0 = explicit seconds
    "clock_jump_threshold_sec": (int, 0, 86400),
    "clock_jump_max_requeue": (int, 0, 1000),
    "clock_jump_requeue_window_sec": (int, 60, 86400),
    # F-075: documented tunables that cfg.get reads but `tq config set` rejected
    "gpu_util_warn_pct": (float, 0.0, 100.0),
    "ram_settle_sec": (float, 0.0, 86400.0),
    "ram_leak_warn_gib_per_hour": (float, 0.0, 1000.0),
    "max_concurrent_tasks": (int, 0, 256),
    # PC-1: remote best-fit placement (plan/placement_capacity.md)
    "placement_mode": (str, 1, 32),
    # OS priority for task processes; below_normal keeps the daemon/UI responsive under load.
    "task_cpu_priority": (str, 1, 32),
    "daemon_cpu_priority": (str, 1, 32),
    "placement_age_sec": (int, 0, 86400),
    "placement_shadow_mode": (int, 0, 1),
    "placement_prefer_last_worker": (int, 0, 1),
    # String enums used by the web config modal (saveCfg POSTs these with
    # the numeric globals; rejecting them 400s the whole /api/config body).
    "limit_decrease_policy": (str, 1, 32),
    "frozen_action": (str, 1, 32),
    "notify_url": (str, 0, 2048),
    "notify_default": (int, 0, 1),  # 1 (default): every terminal task writes notify.jsonl
    # ds2 §7.28: retention keys were missing — `tq config set retention_enabled true` failed
    "retention_enabled": (int, 0, 1),
    "retention_log_days": (int, 0, 36500),
    "retention_run_days": (int, 0, 36500),
    "retention_projects": (str, 0, 4096),
    # 0 = off; when set, finished task logs larger than this are truncated to a byte tail.
    "retention_log_max_bytes": (int, 0, 64 * 1024 * 1024),
    # 0 = off; finished logs older than this many days are gzipped (readers decompress transparently).
    "retention_log_gzip_days": (int, 0, 36500),
    # Aggregated agent/API usage counters (api_usage); see docs/security.md.
    "usage_tracking": (int, 0, 1),
    "retention_usage_days": (int, 1, 36500),
    "retention_audit_days": (int, 1, 36500),
}

_ENUM_CONFIG: dict[str, frozenset[str]] = {
    "limit_decrease_policy": frozenset({"ignore", "evict", "block"}),
    "frozen_action": frozenset({"log", "stop", "restart"}),
    "placement_mode": frozenset({"binpack", "first_fit"}),
    "cpu_capacity_mode": frozenset({"logical", "weighted"}),
    "task_cpu_priority": frozenset({"normal", "below_normal", "idle"}),
    "daemon_cpu_priority": frozenset({"normal", "above_normal"}),
}

_FALSE_STRINGS = frozenset({"", "0", "false", "no", "off"})


def cfg_bool(cfg: dict | None, key: str, default: bool = False) -> bool:
    """Coerce a daemon config flag to bool (F-414).

    ``bool("0")`` is True in Python, so string values from raw SQL or older
    stores must not enable SSRF-sensitive flags like ``notify_allow_remote``.
    Integers and real bools use the usual 0/1 truth table.
    """
    if cfg is None:
        return default
    raw = cfg.get(key, default)
    if isinstance(raw, str):
        return raw.strip().lower() not in _FALSE_STRINGS
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    try:
        return int(raw) != 0
    except (TypeError, ValueError):
        return bool(raw)


def exposure_error(before: dict, changes: dict) -> str | None:
    """F-300: refuse a config change that leaves a non-loopback bind without an auth token.

    The daemon checks this only at startup, so a runtime ``auth_token=""`` (or ``bind_host=0.0.0.0`` with no
    token) would silently open the API to the whole LAN. ``before`` is the current config, ``changes`` the new values.
    """
    from tqdaemon.netutil import is_loopback_host

    host = str(changes.get("bind_host", before.get("bind_host")) or "127.0.0.1")
    token = str(changes.get("auth_token", before.get("auth_token")) or "").strip()
    if not is_loopback_host(host) and not token:
        return (
            f"refused: bind_host={host} is reachable from the network, so auth_token must not be empty "
            "(set an auth_token first, or bind_host=127.0.0.1)"
        )
    return None


def limit_notes(cfg: dict) -> list[dict[str, Any]]:
    """Memory limits that contradict each other or have no effect.

    ``{"key", "level", "text", "soft", "hard"}``: level warn or info, soft and hard in percent.
    """

    def pct(key: str, default: float) -> float:
        try:
            return float(cfg.get(key, default))
        except (TypeError, ValueError):
            return default

    notes: list[dict[str, Any]] = []
    soft, hard = pct("ram_limit_pct", 80), pct("ram_hard_limit_pct", 95)
    if soft >= hard:
        notes.append(
            {
                "key": "ram_limit_pct",
                "level": "warn",
                "text": f"ram_limit_pct {soft:g} is not below ram_hard_limit_pct {hard:g}: tasks are admitted right up "
                f"to the point where running tasks are stopped. Leave a margin, for example ram_limit_pct={hard - 7:g}",
                "soft": soft,
                "hard": hard,
            }
        )
    gpu_soft, gpu_hard = pct("gpu_limit_pct", 100), pct("vram_hard_limit_pct", 95)
    if gpu_hard > 0 and gpu_soft >= 100:
        notes.append(
            {
                "key": "vram_hard_limit_pct",
                "level": "info",
                "text": f"the hard VRAM stop is off: it stops tasks until usage is below gpu_limit_pct, which is "
                f"{gpu_soft:g}. It works only with gpu_limit_pct below 100",
                "soft": gpu_soft,
                "hard": gpu_hard,
            }
        )
    return notes


def validate_config(key: str, val: any) -> str | None:
    """Return error message if invalid, else None."""
    if key not in VALID_CONFIG_KEYS:
        return f"Unknown config key '{key}'"
    expected_type, min_val, max_val = VALID_CONFIG_KEYS[key]
    try:
        if expected_type is int:
            parsed = int(val)
        elif expected_type is float:
            parsed = float(val)
        else:
            parsed = str(val)
    except (TypeError, ValueError):
        return f"Invalid value '{val}' for '{key}' (expected {expected_type.__name__})"
    if expected_type in (int, float):
        if parsed < min_val or parsed > max_val:
            return f"Value {parsed} for '{key}' must be between {min_val} and {max_val}"
    else:
        if len(parsed) < min_val or len(parsed) > max_val:
            return f"Length of '{key}' must be between {min_val} and {max_val}"
        if key == "bind_host" and not parsed.strip():
            return "bind_host must be non-empty (e.g. 127.0.0.1 or 0.0.0.0)"
    allowed = _ENUM_CONFIG.get(key)
    if allowed is not None and parsed not in allowed:
        return f"Value {parsed!r} for '{key}' must be one of {', '.join(sorted(allowed))}"
    return None


def state_home() -> Path:
    env = env_home_value()
    if env:
        return Path(env)
    for name in HOME_DIRNAMES:  # an existing home wins, new name first (a junction at the old name is fine)
        cand = Path.home() / name
        if cand.exists():
            return cand
    return Path.home() / DEFAULT_HOME_DIRNAME


def db_path(home: Path) -> Path:
    return home / "queue.db"


def pid_path(home: Path) -> Path:
    return home / "daemon.pid"


def clean_shutdown_path(home: Path) -> Path:
    """Marker written only on clean daemon exit; consumed on next boot."""
    return home / "daemon.clean"


def logs_dir(home: Path, project: str) -> Path:
    return home / "logs" / project


def controls_dir(home: Path) -> Path:
    return home / "controls"


def locks_dir(home: Path) -> Path:
    """Directory for host-local lock files (F-241 gpu.lock, …)."""
    return home / "locks"


def gpu_lock_path(home: Path) -> Path:
    """Presence file while any local (or this-host worker) GPU task is running."""
    return locks_dir(home) / "gpu.lock"


def control_path(home: Path, project: str, task_id: str) -> Path:
    """Per-run cooperative control file (suspend request, etc.)."""
    # project/task_id can come from URLs: never let separators or ".." leave controls/.
    safe = re.sub(r"[\\/:]", "_", f"{project}__{task_id}").replace("..", "__") + ".json"
    return controls_dir(home) / safe


def registry_path(home: Path) -> Path:
    return home / "projects.yaml"


def replace_registry(current: dict, fresh: dict) -> None:
    """Swap project-registry contents in place (web/daemon share this dict by reference).

    Lives here (not ``daemon``) so HTTP reload paths never import the daemon package —
    that import pulled ``HostSleepState`` through ``daemon`` → ``power`` and broke
    ``tq sync`` of newly registered projects on a dirty/stale boot (nnlab 2026-12-01).
    """
    current.update(fresh)
    for name in [k for k in current if k not in fresh]:
        current.pop(name, None)


@dataclass(frozen=True)
class Project:
    name: str
    root: Path
    queue_dir: Path  # absolute
    git_url: str | None = None
    remote: bool = False
    """When True, workers may claim tasks and allowlisted file sync is enabled."""
    sync_push: tuple[str, ...] = ()
    """Allowlisted globs (relative to root) for master→worker file sync."""
    set_path: str | None = None
    """Optional project-set slash path (e.g. ``games/card``); see ``project_sets``."""

    def resolve(self, rel: str | Path) -> Path:
        """Resolve a path from a task YAML: absolute stays, relative is vs root."""
        p = Path(rel)
        return p if p.is_absolute() else self.root / p


def project_config_path(root: Path) -> Path:
    """Committed per-project tqdaemon config: ``<root>/.tqdaemon/project.yaml``."""
    for name in PROJECT_DIRNAMES:
        cand = root / name / "project.yaml"
        if cand.is_file():
            return cand
    return root / DEFAULT_PROJECT_DIRNAME / "project.yaml"


def load_project_file_config(root: Path) -> dict:
    """Load ``.tqdaemon/project.yaml`` if present. Returns empty dict if missing."""
    import yaml

    path = project_config_path(root)
    if not path.is_file():
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _parse_sync_push(file_cfg: dict, registry_cfg: dict) -> tuple[str, ...]:
    """Prefer registry ``sync.push`` override; else project file ``sync.push``."""
    for src in (registry_cfg, file_cfg):
        sync = src.get("sync") if isinstance(src, dict) else None
        if not isinstance(sync, dict):
            continue
        push = sync.get("push")
        if push is None:
            continue
        if isinstance(push, str):
            return (push,)
        if isinstance(push, (list, tuple)):
            return tuple(str(p) for p in push if str(p).strip())
    return ()


def load_projects(home: Path) -> dict[str, Project]:
    """Load the registry. Missing file -> empty registry (daemon idles).

    Unknown keys (e.g. legacy ``plan_files``) are ignored.
    Loads sync allowlists from ``<root>/.tqdaemon/project.yaml`` when present.
    """
    import yaml

    path = registry_path(home)
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    projects: dict[str, Project] = {}
    for name, cfg in (raw.get("projects") or {}).items():
        cfg = cfg or {}
        if "root" not in cfg:
            raise ValueError(f"projects.yaml: project '{name}' has no 'root'")
        root = Path(str(cfg["root"]))
        queue_rel = str(cfg.get("queue_dir", DEFAULT_QUEUE_DIR))
        queue_dir = Path(queue_rel) if Path(queue_rel).is_absolute() else root / queue_rel
        git_url = cfg.get("git_url")
        if git_url is not None:
            git_url = str(git_url)
        remote = bool(cfg.get("remote", False))
        file_cfg = load_project_file_config(root)
        sync_push = _parse_sync_push(file_cfg, cfg)
        from tqdaemon.project_sets import normalize_path

        raw_set = cfg.get("set")
        set_path = normalize_path(str(raw_set) if raw_set is not None else None)
        projects[str(name)] = Project(
            name=str(name),
            root=root,
            queue_dir=queue_dir,
            git_url=git_url,
            remote=remote,
            sync_push=sync_push,
            set_path=set_path,
        )
    return projects
