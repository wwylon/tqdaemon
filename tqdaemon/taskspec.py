"""Task YAML parsing and validation (extracted from db.py; db re-exports these names)."""

from __future__ import annotations

import itertools
import json
import re
import warnings
from dataclasses import replace as _dc_replace
from pathlib import Path
from typing import Any

from tqdaemon.config import Project
from tqdaemon.cron import parse_windows
from tqdaemon.models import QueueTask, TaskResources

# Top-level YAML keys a task may use (W6.12); anything else is rejected unless it starts with x-.
_KNOWN_YAML_KEYS = frozenset(
    {
        "task_id",
        "id",
        "command",
        "description",
        "args",
        "resume_args",
        "priority",
        "enabled",
        "exclusive",
        "exclusive_project",
        "resources",
        "requires_paths",
        "requires",
        "depends_on",
        "depends_on_any",
        "dispatch",
        "prefer",
        "wall_clock_cap_sec",
        "cpu_priority",
        "ledger_subdir",
        "bundle",
        "bundle_hash",
        "code",
        "max_attempts",
        "notify_url",
        "tags",
        "suite",
        "env",
        "idempotent",
        "cache",
        "execution_semantics",
        "metadata",
        "dry_run",
        "site_hooks",
        "group",
        "artifacts",
        "artifacts_required",
        "on_complete",
        "on_fail",
        "notify",
        "transfer",
        "requires_services",
        "overridable_args",
        "hung_task_k",
        "expected_duration_sec",
        "progress_timeout_sec",
        "requires_approval",
        "run_window",
        "schedule",
        "rearm_on",
        "teardown",
        "matrix",
        "auto_retry_on_cap",
        "max_auto_retries",
        "retry_backoff_sec",
        "min_trust",
        "data",
        "class",
        "on_dependency_failure",
        "negative_exit_codes",
        "on_dependency_negative",
        "preemptible",
        "preempt_mode",
        "preempt_min_priority_gap",
        "preempt_max_per_day",
        "preempt_min_runtime_sec",
    }
)

# Device names Windows refuses as file names (task ids become log/control file names).
# Variables tq sets for every task; a YAML ``env:`` block cannot replace them.
RESERVED_TASK_ENV = frozenset(
    {
        "TQ_HOME",
        "TQ_PROJECT",
        "TQ_TASK_ID",
        "TQ_CONTROL_FILE",
        "TQ_METRICS_PATH",
        "TQ_WORKSPACE",
        "TQ_PACKAGE_HASH",
    }
)

WIN_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
    }
)

_KNOWN_SERVICES: dict[str, dict] = {
    "ollama": {"name": "ollama", "health_url": "http://localhost:11434/api/version", "timeout_sec": 5},
    "docker": {"name": "docker", "health_url": "http://localhost:2375/version", "timeout_sec": 5},
    "comfyui": {"name": "comfyui", "health_url": "http://localhost:8188/system_stats", "timeout_sec": 5},
    "stable-diffusion-webui": {
        "name": "stable-diffusion-webui",
        "health_url": "http://localhost:7860/internal/sysinfo",
        "timeout_sec": 5,
    },
}


def _expand_service(s: object) -> dict:
    """Expand a string shorthand (e.g. 'ollama') to a full requires_services dict."""
    if isinstance(s, str):
        return _KNOWN_SERVICES.get(s, {"name": s})
    return dict(s)  # type: ignore[arg-type]


def _relativize_path(p_str: str, project: Project) -> Path:
    """Store requires_paths relative to project root (POSIX separators)."""
    try:
        abs_p = project.resolve(p_str)
        return Path(abs_p.relative_to(project.root.resolve()).as_posix())
    except ValueError:
        return Path(str(p_str).replace("\\", "/"))


# Shape of fields whose parser assumes a type; a wrong YAML type gives a clear ValueError
# naming the field instead of an AttributeError/TypeError deep in parsing (tests/test_taskspec_fuzz.py).
_LIST_FIELDS = (
    "args",
    "artifacts",
    "depends_on",
    "depends_on_any",
    "on_complete",
    "on_fail",
    "overridable_args",
    "requires_paths",
    "resume_args",
    "tags",
)
_MAP_FIELDS = ("env", "metadata")
_STR_FIELDS = ("execution_semantics",)
_NUMBER_FIELDS = ("hung_task_k", "max_auto_retries", "retry_backoff_sec")


def _check_field_shapes(raw: dict, name: str) -> None:
    def bad(key: str, want: str) -> ValueError:
        return ValueError(f"{name}: '{key}' must be {want}, got {type(raw[key]).__name__}")

    for key in _LIST_FIELDS:
        if raw.get(key) is not None and isinstance(raw[key], (bool, int, float)):
            raise bad(key, "a list (or a string)")
    for key in _MAP_FIELDS:
        if raw.get(key) is not None and not isinstance(raw[key], dict):
            raise bad(key, "a mapping")
    for key in _STR_FIELDS:
        if raw.get(key) is not None and not isinstance(raw[key], str):
            raise bad(key, "a string")
    for key in _NUMBER_FIELDS:
        if isinstance(raw.get(key), (list, dict)):
            raise bad(key, "a number")
    services = raw.get("requires_services")
    if isinstance(services, list):
        for item in services:
            if not isinstance(item, (str, dict)):
                raise ValueError(f"{name}: 'requires_services' items must be names or mappings, got {item!r}")


def validate_task_spec(raw: object, path: Path) -> None:
    """Reject malformed task mappings with a clear ValueError (KeyError for a missing id).

    Shared by the YAML parser; also usable for a dry-run validate endpoint.
    """
    name = getattr(path, "name", str(path))
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"{name}: task YAML is empty or not a mapping")
    raw_id = raw.get("task_id") or raw.get("id")
    if raw_id is None:
        raise KeyError("YAML must have 'task_id' (or 'id') field")
    _check_field_shapes(raw, name)
    tid = str(raw_id)
    if "\\" in tid or ".." in tid or any(ord(c) < 32 for c in tid):
        raise ValueError(f"{name}: task_id {tid!r} must not contain backslash, '..' or control characters")
    cmd = raw.get("command")
    if cmd is None or not str(cmd).strip():
        raise ValueError(f"{name}: 'command' is required and must not be empty")
    for key in ("wall_clock_cap_sec", "max_attempts"):
        val = raw.get(key)
        if val is None:
            continue
        try:
            ok = int(val) >= 0
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise ValueError(f"{name}: {key!r} must be a non-negative integer, got {val!r}")
    _prio = raw.get("priority")
    if _prio is not None:
        try:
            int(_prio)
        except (TypeError, ValueError):
            raise ValueError(f"{name}: 'priority' must be an integer, got {_prio!r}") from None
    _xfer = raw.get("transfer")
    if _xfer is not None:
        if not isinstance(_xfer, list) or not all(isinstance(e, dict) for e in _xfer):
            raise ValueError(f"{name}: 'transfer' must be a list of mappings")
    _sched = raw.get("schedule")
    if isinstance(_sched, dict) and _sched.get("cron"):
        from tqdaemon.cron import cron_valid

        if not cron_valid(_sched["cron"]):
            raise ValueError(f"{name}: schedule.cron {_sched['cron']!r} is not a valid 5-field cron expression")
    res = raw.get("resources")
    if isinstance(res, dict):
        unknown = sorted(str(k) for k in res if k not in _RESOURCE_KEYS)
        gpu_like = [k for k in unknown if k in _GPU_LIKE_KEYS]
        if gpu_like:
            # A silently ignored GPU declaration lets two GPU jobs share the card: hard error.
            raise ValueError(
                f"{name}: unknown resources key(s): {', '.join(gpu_like)} ({_resource_key_hint(gpu_like[0])}). "
                f"Allowed: {', '.join(sorted(_RESOURCE_KEYS))}"
            )
        if unknown:
            # Other typos (cpu, ram_gb, ...) are ignored by the scheduler; warn, do not break a whole queue.
            import warnings

            warnings.warn(
                f"{name}: unknown resources key(s) ignored: "
                + "; ".join(f"{k} ({_resource_key_hint(k)})" for k in unknown),
                UserWarning,
                stacklevel=2,
            )
        pools = res.get("pools")
        if pools is not None and not (
            isinstance(pools, dict) and all(type(v) is int and v >= 1 for v in pools.values())
        ):
            raise ValueError(f"{name}: resources.pools must map a pool name to a whole number >= 1, got {pools!r}")
        for key in ("cpu_cores", "ram_gib", "gpu_vram_gib"):
            val = res.get(key)
            if val is None:
                continue
            # C-022: ``auto`` means omit declaration — admission uses history p95 / default.
            if key in ("ram_gib", "gpu_vram_gib") and isinstance(val, str) and val.strip().lower() == "auto":
                continue
            try:
                ok = float(val) >= 0
            except (TypeError, ValueError):
                ok = False
            if not ok:
                raise ValueError(
                    f"{name}: resources.{key} must be a non-negative number or 'auto', got {val!r}"
                    if key in ("ram_gib", "gpu_vram_gib")
                    else f"{name}: resources.{key} must be a non-negative number, got {val!r}"
                )


_RESOURCE_KEYS = frozenset({"cpu_cores", "ram_gib", "gpu_vram_gib", "locks", "pools"})
_GPU_LIKE_KEYS = frozenset({"gpu", "vram", "vram_gib", "gpu_gib", "gpu_vram", "gpus"})
_RESOURCE_KEY_HINTS = {
    "ram_gb": "use resources.ram_gib",
    "gpu_vram": "use resources.gpu_vram_gib",
    "gpus": "use resources.gpu_vram_gib",
    "gpu": "'gpu' is not a key — declare resources.gpu_vram_gib: <GiB of VRAM>",
    "vram_gib": "use resources.gpu_vram_gib",
    "vram": "use resources.gpu_vram_gib",
    "gpu_gib": "use resources.gpu_vram_gib",
    "ram": "use resources.ram_gib",
    "cpu": "use resources.cpu_cores",
    "cores": "use resources.cpu_cores",
    "lock": "use resources.locks (a list)",
}


def _resource_key_hint(key: str) -> str:
    return _RESOURCE_KEY_HINTS.get(key, f"{key!r} is ignored by the scheduler")


def _parse_resources(raw: dict, path: Path) -> TaskResources:
    """``resources:`` mapping -> TaskResources (cpu rounded up)."""
    from tqdaemon.rows import resources_dict_from_mapping

    res_raw = raw.get("resources", {})
    if not isinstance(res_raw, dict):
        raise ValueError(f"{path.name}: 'resources' must be a mapping, got {type(res_raw).__name__}")
    norm = resources_dict_from_mapping(res_raw)
    return TaskResources(
        cpu_cores=int(norm["cpu_cores"]),
        ram_gib=float(norm["ram_gib"]),
        gpu_vram_gib=float(norm["gpu_vram_gib"]),
        locks=tuple(norm["locks"]),
        pools=tuple(sorted(norm["pools"].items())),
    )


def _validated_task_id(raw: dict, path: Path) -> str:
    """task_id (or ``id``) with filesystem / Windows-reserved-name checks."""
    raw_id = raw.get("task_id") or raw.get("id")  # presence checked in validate_task_spec
    if "/" in str(raw_id):
        raise ValueError(f"task_id must not contain '/': {raw_id!r}")
    _stem = str(raw_id).split(".", 1)[0].rstrip(" .").upper()
    if str(raw_id).endswith((" ", ".")):
        raise ValueError(f"{path.name}: task_id {raw_id!r} must not end with a space or dot")
    if _stem in WIN_RESERVED_NAMES:
        raise ValueError(f"{path.name}: task_id {raw_id!r} is a reserved name on Windows")
    return str(raw_id)


def _parse_command(raw: dict, path: Path, project: Project) -> Path:
    """``command:`` -> resolved path (or bare name for PATH lookup)."""
    raw_cmd = str(raw["command"])
    # A2: Validate command uses forward slashes (only for relative/bare paths, not absolute)
    if raw_cmd and "\\" in raw_cmd and not Path(raw_cmd).is_absolute():
        raise ValueError(f"{path.name}: 'command' must use forward slashes (/), not backslashes: {raw_cmd!r}")
    # A2: Warn about Windows absolute paths that point *inside* the project (a relative path would do).
    # Paths outside the project root (shared tools, other repos) cannot be relative: no warning for those.
    _root = str(project.root).replace("\\", "/").rstrip("/").lower()
    for _i, _arg in enumerate(raw.get("args") or []):
        if len(str(_arg)) > 2 and str(_arg)[1] == ":" and str(_arg)[0].isalpha():
            _norm = str(_arg).replace("\\", "/").lower()
            if not (_norm == _root or _norm.startswith(_root + "/")):
                continue
            warnings.warn(
                f"{path.name}: arg[{_i}] looks like a Windows absolute path: {_arg!r}. "
                "Use project-relative paths for cross-platform compatibility.",
                stacklevel=2,
            )
    # Absolute path or contains a separator -> resolve vs project root.
    # Bare command name (no separators) -> keep bare so shutil.which resolves
    # it at preflight (e.g. "wsl", "python").
    if Path(raw_cmd).is_absolute() or "/" in raw_cmd or "\\" in raw_cmd:
        cmd_path = project.resolve(raw_cmd)
    else:
        cmd_path = Path(raw_cmd)
    return cmd_path


def _parse_semantics(raw: dict, path: Path) -> tuple[str, bool]:
    """(execution_semantics, idempotent) with the idempotent column kept in sync."""
    from tqdaemon.fencing import SEM_AT_MOST_ONCE, resolve_execution_semantics, semantics_implies_idempotent

    idempotent_flag = bool(raw.get("idempotent", False))
    declared = raw.get("execution_semantics")
    # A written ``idempotent: false`` (a release, say) means "not safe to repeat", so tq must not restart it by
    # itself. A file that says nothing keeps the restartable default, and so does one that can resume.
    resumes = (
        raw.get("resume_args") or raw.get("preemptible") or str(raw.get("class") or "").strip().lower() == "scavenger"
    )
    if not declared and raw.get("idempotent") is False and not resumes:
        declared = SEM_AT_MOST_ONCE
    try:
        execution_semantics = resolve_execution_semantics(
            declared,
            idempotent=idempotent_flag,
        )
    except ValueError as e:
        raise ValueError(f"{path.name}: {e}") from e
    # Keep idempotent column in sync for victim selection / hung paths.
    idempotent_flag = semantics_implies_idempotent(execution_semantics)
    return execution_semantics, idempotent_flag


def _parse_dependency_policy(raw: dict, path: Path) -> tuple[str, tuple, str]:
    """(on_dependency_failure, negative_exit_codes, on_dependency_negative)."""
    # T-206: what to do when a dependency dies
    on_dep_failure = str(raw.get("on_dependency_failure") or "block").strip().lower()
    if on_dep_failure not in ("block", "cancel"):
        raise ValueError(f"{path.name}: on_dependency_failure must be 'block' or 'cancel', got {on_dep_failure!r}")
    # Negative results: exit codes that mean "ran fine, answer is no".
    _neg_raw = raw.get("negative_exit_codes") or []
    if not isinstance(_neg_raw, list) or not all(isinstance(c, int) and not isinstance(c, bool) for c in _neg_raw):
        raise ValueError(f"{path.name}: negative_exit_codes must be a list of integers")
    if 0 in _neg_raw:
        raise ValueError(f"{path.name}: negative_exit_codes cannot contain 0")
    negative_exit_codes = tuple(sorted(set(_neg_raw)))
    on_dep_negative = str(raw.get("on_dependency_negative") or "run").strip().lower()
    if on_dep_negative not in ("run", "cancel"):
        raise ValueError(f"{path.name}: on_dependency_negative must be 'run' or 'cancel', got {on_dep_negative!r}")
    return on_dep_failure, negative_exit_codes, on_dep_negative


def _parse_notify(raw: dict, path: Path) -> tuple[dict, ...] | None:
    """Per-task message subscriptions: ``notify: false`` (None) or a list of ``{channel, mask, min_severity}``."""
    value = raw.get("notify")
    if value is None:
        return ()
    if value is False:
        return None
    if not isinstance(value, list):
        raise ValueError(f"{path.name}: notify must be a list of {{channel, mask}} or false")
    from tqdaemon.messages import SEVERITIES

    out: list[dict] = []
    for item in value:
        if not isinstance(item, dict) or not str(item.get("channel") or "").strip():
            raise ValueError(f"{path.name}: each notify entry needs a 'channel'")
        mask = item.get("mask", [])
        if isinstance(mask, str):
            mask = [mask]
        if not isinstance(mask, list):
            raise ValueError(f"{path.name}: notify mask must be a list")
        sev = str(item.get("min_severity") or "info")
        if sev not in SEVERITIES:
            raise ValueError(f"{path.name}: notify min_severity must be one of {SEVERITIES}")
        out.append({"channel": str(item["channel"]).strip(), "mask": [str(m) for m in mask], "min_severity": sev})
    return tuple(out)


def _parse_run_window(raw: dict, path: Path) -> str:
    """``run_window``: "HH:MM-HH:MM" or a list; stored as a JSON list of strings ("" when unset)."""
    val = raw.get("run_window")
    if val is None:
        return ""
    try:
        parse_windows(val)
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from None
    return json.dumps([val] if isinstance(val, str) else [str(v) for v in val])


def _parse_expected_duration(raw: dict, path: Path) -> int | None:
    val = raw.get("expected_duration_sec")
    if val is None:
        return None
    try:
        sec = int(val)
    except (TypeError, ValueError):
        raise ValueError(f"{path.name}: expected_duration_sec must be a whole number of seconds, got {val!r}") from None
    if sec <= 0:
        raise ValueError(f"{path.name}: expected_duration_sec must be > 0, got {sec}")
    return sec


def _parse_progress_timeout(raw: dict, path: Path) -> int:
    val = raw.get("progress_timeout_sec") or 0
    if isinstance(val, bool) or not isinstance(val, int) or val < 0 or 0 < val < 60:
        raise ValueError(f"{path.name}: progress_timeout_sec must be 0 or a whole number of seconds >= 60, got {val!r}")
    return val


_CPU_PRIORITIES = frozenset({"normal", "below_normal", "idle"})


PREEMPT_DEFAULTS: dict[str, Any] = {
    "mode": "suspend",
    "min_priority_gap": 10,
    "max_per_day": 3,
    "min_runtime_sec": 600,
}
_PREEMPT_MODES = ("suspend", "at_checkpoint")


def _parse_cache(raw: dict, path: Path, execution_semantics: str) -> bool:
    """``cache: content`` opts an idempotent task into the content cache (skip when inputs match the last green run).

    Off by default: the fingerprint covers command, args and ``requires_paths`` files only, not env, databases
    or network data, so a task that reads anything else must not be skipped (globeflo, 2026-12-21).
    """
    value = raw.get("cache")
    if value is None or value is False or str(value).strip().lower() in ("", "off", "none", "false"):
        return False
    if str(value).strip().lower() != "content":
        raise ValueError(f"{path.name}: cache must be 'content' or 'off', got {value!r}")
    if not raw.get("idempotent") and execution_semantics != "idempotent":
        raise ValueError(f"{path.name}: cache: content needs idempotent: true (a skipped run must be safe to skip)")
    return True


def _parse_preempt(raw: dict, path: Path, execution_semantics: str) -> dict[str, Any]:
    """``preemptible`` and its knobs as one dict ({} when the task is not preemptible; plan/priority_preemption.md).

    A preemptible task is paused for higher-priority work and resumed, so it must be able to resume:
    ``resume_args`` or ``idempotent: true``, and not ``execution_semantics: at_most_once``.
    """
    knobs = [k for k in raw if str(k).startswith("preempt_")]
    if not raw.get("preemptible"):
        if knobs:
            raise ValueError(f"{path.name}: {', '.join(sorted(knobs))} need preemptible: true")
        return {}
    if not raw.get("resume_args") and not raw.get("idempotent") and execution_semantics != "idempotent":
        raise ValueError(
            f"{path.name}: preemptible: true needs resume_args (or idempotent: true): "
            "a paused run must be able to continue from its checkpoint"
        )
    if execution_semantics == "at_most_once":
        raise ValueError(f"{path.name}: preemptible: true contradicts execution_semantics: at_most_once")
    out = dict(PREEMPT_DEFAULTS)
    mode = str(raw.get("preempt_mode") or out["mode"]).strip().lower()
    if mode not in _PREEMPT_MODES:
        raise ValueError(f"{path.name}: preempt_mode must be one of {list(_PREEMPT_MODES)}, got {mode!r}")
    out["mode"] = mode
    for key, low in (("min_priority_gap", 1), ("max_per_day", 0), ("min_runtime_sec", 0)):
        val = raw.get(f"preempt_{key}")
        if val is None:
            continue
        if isinstance(val, bool) or not isinstance(val, int) or val < low:
            raise ValueError(f"{path.name}: preempt_{key} must be an integer >= {low}, got {val!r}")
        out[key] = val
    return out


def _parse_class_and_trust(raw: dict, path: Path, execution_semantics: str) -> tuple[str, str]:
    """(task_class, min_trust) with the scavenger/at_most_once conflict check."""
    # T-204: scheduling class
    task_class = str(raw.get("class") or "normal").strip().lower()
    if task_class not in ("normal", "scavenger"):
        raise ValueError(f"{path.name}: class must be 'normal' or 'scavenger', got {task_class!r}")
    if task_class == "scavenger" and execution_semantics == "at_most_once":
        raise ValueError(
            f"{path.name}: class: scavenger is preempted and restarted, which "
            "contradicts execution_semantics: at_most_once"
        )
    # C2: min_trust — minimum worker trust tier required
    min_trust = str(raw.get("min_trust") or "").strip().lower()
    _VALID_TRUST = {"", "trusted", "lab", "spot", "untrusted"}
    if min_trust not in _VALID_TRUST:
        raise ValueError(f"{path.name}: min_trust must be one of {sorted(_VALID_TRUST)!r}, got {min_trust!r}")
    return task_class, min_trust


def _parse_raw_task_dict(
    raw: dict | None,
    path: Path,
    project: Project,
    *,
    allow_remote_notify: bool = False,
) -> QueueTask:
    """Parse a single already-loaded YAML mapping into a QueueTask."""
    from tqdaemon.notify import validate_notify_url

    validate_task_spec(raw, path)

    # W6.12: Reject unknown top-level YAML keys; x-* and metadata: are escape hatches.
    _unknown = [k for k in (raw or {}) if k not in _KNOWN_YAML_KEYS and not str(k).startswith("x-")]
    if _unknown:
        from tqdaemon.yaml_legacy import suggest_unknown_key

        suggestions = [suggest_unknown_key(str(uk), _KNOWN_YAML_KEYS) for uk in _unknown]
        raise ValueError(f"{path.name}: unknown YAML key(s):\n" + "\n".join(suggestions))

    _rs_raw = raw.get("requires_services")
    if _rs_raw is not None and not isinstance(_rs_raw, list):
        raise ValueError(f"{path.name}: 'requires_services' must be a list, got {type(_rs_raw).__name__}")
    resources = _parse_resources(raw, path)
    raw_requires_paths = raw.get("requires_paths", []) or []
    # A2: Validate requires_paths use forward slashes
    for _rp in raw_requires_paths:
        if "\\" in str(_rp):
            raise ValueError(f"{path.name}: 'requires_paths' entries must use forward slashes: {_rp!r}")
    raw_args = raw.get("args", []) or []
    raw_resume = raw.get("resume_args")
    if raw_args and raw_resume and str(raw_resume[0]) != str(raw_args[0]):
        import warnings

        warnings.warn(
            f"{path.name}: resume_args replaces args on a resume, but it does not start with args[0] "
            f"({raw_args[0]!r}); repeat the full args and add the resume flag, e.g. "
            f"{[*map(str, raw_args), '--resume']!r}",
            UserWarning,
            stacklevel=2,
        )

    raw_id = _validated_task_id(raw, path)

    cmd_path = _parse_command(raw, path, project)

    raw_depends = raw.get("depends_on") or []
    raw_depends_any = raw.get("depends_on_any") or []
    # Fleet projects (remote: true): omitted dispatch → any so workers can claim.
    # Explicit dispatch: local still pins the task to the master.
    # C-035: prefer: local|remote|any fills dispatch when dispatch is omitted.
    prefer = str(raw.get("prefer") or "").strip().lower()
    if prefer and prefer not in ("local", "remote", "any"):
        raise ValueError(f"{path.name}: prefer must be local|remote|any, got {prefer!r}")
    if "dispatch" in raw:
        raw_dispatch = str(raw.get("dispatch") or "local")
    elif prefer:
        raw_dispatch = prefer
    elif getattr(project, "remote", False):
        raw_dispatch = "any"
    else:
        raw_dispatch = "local"
    raw_requires_constraints = raw.get("requires") or {}
    if not isinstance(raw_requires_constraints, dict):
        raw_requires_constraints = {}

    raw_bundle_hash = (
        raw.get("bundle", {}).get("hash") if isinstance(raw.get("bundle"), dict) else raw.get("bundle_hash")
    )
    if raw_bundle_hash is not None:
        raw_bundle_hash = str(raw_bundle_hash)

    raw_code = raw.get("code") if isinstance(raw.get("code"), dict) else {}
    raw_code_provider = str(raw_code.get("provider") or "").strip().lower()
    if raw_code_provider:
        from tqdaemon.provision import VALID_CODE_PROVIDERS

        if raw_code_provider not in VALID_CODE_PROVIDERS:
            raise ValueError(
                f"{path.name}: code.provider must be one of {sorted(VALID_CODE_PROVIDERS)}, got {raw_code_provider!r}"
            )

    max_attempts = int(raw.get("max_attempts") or 0)

    auto_retry_on_cap = bool(raw.get("auto_retry_on_cap", False))
    if raw.get("max_auto_retries") is not None:
        max_auto_retries = int(raw["max_auto_retries"])
        if max_auto_retries < 0:
            raise ValueError(f"{path.name}: max_auto_retries must be >= 0")
    else:
        max_auto_retries = 20
    retry_backoff_sec = int(raw.get("retry_backoff_sec") or 0)
    if retry_backoff_sec < 0:
        raise ValueError(f"{path.name}: retry_backoff_sec must be >= 0")

    notify_url = None
    raw_notify = raw.get("notify_url")
    if raw_notify is not None and str(raw_notify).strip():
        if not isinstance(raw_notify, str):
            raise ValueError("notify_url must be a string")
        notify_url = validate_notify_url(raw_notify, allow_remote=bool(allow_remote_notify))

    raw_tags = raw.get("tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]

    env = {str(k): str(v) for k, v in (raw.get("env") or {}).items()}
    if bool(raw.get("dry_run", False)):
        env.setdefault("TQ_DRY_RUN", "1")
    # Windows: skip PYTHONPATH sitecustomize (nested CREATE_NO_WINDOW) when false.
    if "site_hooks" in raw and not bool(raw.get("site_hooks")):
        env["TQ_SITE_HOOKS"] = "0"
    raw_prio = raw.get("cpu_priority")
    if raw_prio is not None:
        if str(raw_prio) not in _CPU_PRIORITIES:
            raise ValueError(f"{path.name}: cpu_priority must be one of {sorted(_CPU_PRIORITIES)}, got {raw_prio!r}")
        env["TQ_TASK_CPU_PRIORITY"] = str(raw_prio)

    execution_semantics, idempotent_flag = _parse_semantics(raw, path)

    # A2: Validate transfer src/dst use forward slashes
    for _t in raw.get("transfer") or []:
        for _tf in ("src", "dst"):
            if _t.get(_tf) and "\\" in str(_t[_tf]):
                raise ValueError(f"{path.name}: transfer.{_tf} must use forward slashes: {_t[_tf]!r}")

    raw_data = raw.get("data")
    if raw_data is not None and not isinstance(raw_data, dict):
        raise ValueError(f"{path.name}: 'data' must be a mapping")

    on_dep_failure, negative_exit_codes, on_dep_negative = _parse_dependency_policy(raw, path)
    task_class, min_trust = _parse_class_and_trust(raw, path, execution_semantics)

    return QueueTask(
        project=project.name,
        task_id=str(raw_id),
        description=str(raw.get("description", "")),
        command=cmd_path,
        args=tuple(str(a) for a in raw_args),
        resume_args=tuple(str(a) for a in raw_resume) if raw_resume else None,
        wall_clock_cap_sec=int(raw["wall_clock_cap_sec"]) if raw.get("wall_clock_cap_sec") is not None else None,
        ledger_subdir=raw.get("ledger_subdir"),
        requires_paths=tuple(_relativize_path(str(p), project) for p in raw_requires_paths),
        resources=resources,
        priority=max(0, min(100, int(50 if raw.get("priority") is None else raw["priority"]))),
        exclusive=bool(raw.get("exclusive", False)),
        exclusive_project=bool(raw.get("exclusive_project", False)),
        enabled=bool(raw.get("enabled", True)),
        yaml_source=str(path),
        depends_on=tuple(str(d) for d in raw_depends),
        depends_on_any=tuple(str(d) for d in raw_depends_any),
        dispatch=raw_dispatch,
        requires=raw_requires_constraints,
        bundle_hash=raw_bundle_hash,
        code_provider=raw_code_provider,
        max_attempts=max_attempts,
        notify_url=notify_url,
        tags=tuple(str(t) for t in raw_tags),
        suite=str(raw.get("suite", "") or ""),
        env=env,
        idempotent=idempotent_flag,
        execution_semantics=execution_semantics,
        metadata=dict(raw.get("metadata") or {}),
        dry_run=bool(raw.get("dry_run", False)),
        group=str(raw.get("group") or ""),
        artifacts=tuple(str(a) for a in (raw.get("artifacts") or [])),
        artifacts_required=bool(raw.get("artifacts_required", False)),
        on_complete=tuple(str(t) for t in (raw.get("on_complete") or [])),
        on_fail=tuple(str(t) for t in (raw.get("on_fail") or [])),
        notify=_parse_notify(raw, path),
        transfer=tuple(dict(e) for e in (raw.get("transfer") or [])),
        requires_services=tuple(_expand_service(s) for s in (raw.get("requires_services") or [])),
        overridable_args=tuple(str(a) for a in (raw.get("overridable_args") or [])),
        hung_task_k=int(raw["hung_task_k"]) if raw.get("hung_task_k") is not None else None,
        expected_duration_sec=_parse_expected_duration(raw, path),
        progress_timeout_sec=_parse_progress_timeout(raw, path),
        requires_approval=bool(raw.get("requires_approval", False)),
        run_window=_parse_run_window(raw, path),
        schedule=dict(raw["schedule"]) if isinstance(raw.get("schedule"), dict) else None,
        rearm_on=str(raw.get("rearm_on") or ""),
        teardown=dict(raw["teardown"]) if isinstance(raw.get("teardown"), dict) else None,
        auto_retry_on_cap=auto_retry_on_cap,
        max_auto_retries=max_auto_retries,
        retry_backoff_sec=retry_backoff_sec,
        data=raw_data,
        min_trust=min_trust,
        task_class=task_class,
        preempt=_parse_preempt(raw, path, execution_semantics),
        content_cache=_parse_cache(raw, path, execution_semantics),
        on_dependency_failure=on_dep_failure,
        negative_exit_codes=negative_exit_codes,
        on_dependency_negative=on_dep_negative,
    )


def parse_task_yaml(
    path: Path,
    project: Project,
    *,
    allow_remote_notify: bool = False,
) -> QueueTask:

    docs = _load_yaml_docs(path.read_text(encoding="utf-8"))
    if len(docs) > 1:
        raise ValueError(
            f"{path.name}: contains {len(docs)} YAML documents separated by '---'; "
            "use parse_task_yaml_many() to load all tasks from a multi-document file"
        )
    return _parse_raw_task_dict(docs[0] if docs else None, path, project, allow_remote_notify=allow_remote_notify)


def _load_yaml_docs(text: str) -> list:
    """``yaml.safe_load_all`` through libyaml's C loader when present (several times faster)."""
    import yaml

    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    return list(yaml.load_all(text, Loader=loader))


def parse_task_yaml_many(
    path: Path,
    project: Project,
    *,
    allow_remote_notify: bool = False,
    text: str | None = None,
) -> list[QueueTask]:
    """R10: Parse a YAML file, expanding `matrix:` or multi-document format into multiple QueueTask objects.

    Without `matrix:` and without `---` separators, returns a single-element list.
    With `matrix: {key: [v1, v2, ...]}`, returns one task per combination.
    With `---`-separated documents, returns one task per document (multi-document format).
    Task IDs become `{base_id}_{key}{value}` (single axis) or `{base_id}_{idx}` (multi-axis).
    Each matrix value is appended to `args` as `--{key}={value}` and stored in `metadata`.
    ``text``: the file's content when the caller has read it already.
    """

    docs = _load_yaml_docs(path.read_text(encoding="utf-8") if text is None else text)

    # Multi-document YAML: each --- document is an independent task.
    if len(docs) > 1:
        return [
            _parse_raw_task_dict(doc, path, project, allow_remote_notify=allow_remote_notify) for doc in docs if doc
        ]

    raw = docs[0] if docs else None
    matrix = raw.get("matrix") if raw else None
    if not matrix or not isinstance(matrix, dict):
        return [_parse_raw_task_dict(raw, path, project, allow_remote_notify=allow_remote_notify)]

    base = _parse_raw_task_dict(raw, path, project, allow_remote_notify=allow_remote_notify)
    matrix = dict(matrix)
    reduce = matrix.pop("reduce", None)
    max_parallel = matrix.pop("max_parallel", None)
    if max_parallel is not None and (
        isinstance(max_parallel, bool) or not isinstance(max_parallel, int) or max_parallel < 1
    ):
        raise ValueError(f"{path.name}: matrix.max_parallel must be a whole number of at least 1")
    if reduce is not None and (not isinstance(reduce, dict) or not reduce.get("command") or not matrix):
        raise ValueError(f"{path.name}: matrix.reduce needs a command, next to at least one axis")
    axes = [(k, list(v) if isinstance(v, (list, tuple)) else [v]) for k, v in matrix.items()]
    for k, vals in axes:
        if not vals:
            raise ValueError(f"matrix axis {k!r} is empty — refuse zero-task expansion")
        if len(vals) != len(set(map(str, vals))):
            raise ValueError(f"matrix axis {k!r} has duplicate values — task ids would collide")
    keys = [k for k, _ in axes]
    combos = list(itertools.product(*[vals for _, vals in axes]))
    # F-158: hard cap so a modest multi-axis matrix cannot exhaust memory.
    _MATRIX_MAX = 500
    if len(combos) > _MATRIX_MAX:
        raise ValueError(
            f"matrix expands to {len(combos)} tasks (cap {_MATRIX_MAX}) — split the axes or submit fewer values"
        )

    tasks: list[QueueTask] = []
    resources = base.resources
    if max_parallel is not None:
        # A pool sized by its own name: at most max_parallel expansions run at once.
        pool = (f"matrix:{project.name}/{base.task_id}#{max_parallel}", 1)
        resources = _dc_replace(base.resources, pools=(*base.resources.pools, pool))

    def _safe_matrix_part(val: object) -> str:
        s = str(val)
        if re.search(r"[/\s\\]", s):
            raise ValueError(f"matrix value {s!r} contains '/', backslash, or whitespace — invalid in a task_id")
        return s

    for idx, combo in enumerate(combos):
        suffix = f"_{keys[0]}{_safe_matrix_part(combo[0])}" if len(keys) == 1 else f"_{idx}"
        extra_args = tuple(f"--{k}={v}" for k, v in zip(keys, combo))
        merged_meta = {**base.metadata, **dict(zip(keys, combo))}
        tasks.append(
            _dc_replace(
                base,
                task_id=f"{base.task_id}{suffix}",
                args=base.args + extra_args,
                metadata=merged_meta,
                resources=resources,
            )
        )
    if reduce is not None:
        # The reduce step is the base task with its own command, started after every expansion completed.
        step = {k: v for k, v in raw.items() if k not in ("matrix", "resume_args", "depends_on_any")}
        step.update(
            {
                "args": [],
                **reduce,
                "task_id": f"{base.task_id}_reduce",
                "depends_on": [t.task_id for t in tasks],
            }
        )
        tasks.append(_parse_raw_task_dict(step, path, project, allow_remote_notify=allow_remote_notify))
    return tasks
