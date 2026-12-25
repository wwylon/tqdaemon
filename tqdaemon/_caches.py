"""Registry of process-level caches (Wave 6 / F-audit4).

Many modules keep a module-level dict as a cache or de-duplication memory (parsed YAML, resolved paths, probe results,
status snapshots ...). Left alone they leak between tests (order-dependent failures) and nobody can see how big they
are. This table names them all: ``clear_all()`` resets them (tests, tools), ``sizes()`` reports entry counts.

Only modules that are already imported are touched, so listing a heavy module here costs nothing.
``tests/test_caches_registry.py`` fails when a new module-level ``*cache*`` dict is added without being listed.
"""

from __future__ import annotations

import sys
from typing import Any

# (module, attribute). Containers are cleared in place; see _SCALARS for plain values.
CACHES: tuple[tuple[str, str], ...] = (
    ("tqdaemon.yaml_sync", "_yaml_mtime_cache"),
    ("tqdaemon.filters", "_THERMAL_HOT"),
    ("tqdaemon.host_load", "_samples"),
    ("tqdaemon.host_load", "_state"),
    ("tqdaemon.host_signals", "_state"),
    ("tqdaemon.yaml_sync", "_FAILED_YAML"),
    ("tqdaemon.yaml_sync", "_SYNC_ERRORS_SEEN"),
    ("tqdaemon.lock_diag", "_LAST_REPORT"),
    ("tqdaemon.yaml_sync", "_RESOLVE_CACHE"),
    ("tqdaemon.yaml_sync", "_RESUME_AT"),
    ("tqdaemon.yaml_sync", "_empty_dir_warned"),
    ("tqdaemon.content_cache", "_hashing"),
    ("tqdaemon.messages", "_YAML_CACHE"),
    ("tqdaemon.queries", "_BROKEN_CACHE"),
    ("tqdaemon.scheduler", "_ollama_ps_cache"),
    ("tqdaemon.scheduler", "_svc_probe_cache"),
    ("tqdaemon.operator_features", "_CRON_FIRE_CACHE"),
    ("tqdaemon.timeline_forecast", "_cache"),
    ("tqdaemon.migrations", "_seed_config_cache"),
    ("tqdaemon.docs_loader", "_MANIFEST_CACHE"),
    ("tqdaemon.worker_api", "_QUEUED_SVC_CACHE"),
    ("tqdaemon.worker_api", "_CONFIG_CACHE"),
    ("tqdaemon.worker_api", "_OCC_CACHE"),
    ("tqdaemon.notify", "_toast_recent_cache"),
    ("tqdaemon.web.sse", "_status_snap_by_db"),
    ("tqdaemon.web.routes_read", "_LOCK_CONTENTION_CACHE"),
    ("tqdaemon.web.routes_read", "_dash_cache"),
    ("tqdaemon.web.routes_read", "_workers_cache_by_db"),
    ("tqdaemon.web.responses", "_projects_cache_by_db"),
    # Wave E: stores the old name-based test did not find.
    ("tqdaemon.jobs", "_jobs"),
    ("tqdaemon.ollama_unload", "_last_unload"),
    ("tqdaemon.placement", "_remote_reservation_by_db"),
    ("tqdaemon.resources", "_shared_probe"),
    ("tqdaemon.scheduler", "_estimate_cross_tick"),
    ("tqdaemon.sse_ticket", "_tickets"),
    ("tqdaemon.web.routes_worker", "_LOG_SEQ"),
    ("tqdaemon.web.handler", "_GZIP_CACHE"),
    ("tqdaemon.worker", "_gpu_free_cache"),
    # load-resilience (2026-12): HTTP read caches and the daemon tick profile.
    ("tqdaemon.health", "_ack_cache"),
    ("tqdaemon.queries", "_FRESH_HITS"),
    ("tqdaemon.tick_profile", "_counters"),
    ("tqdaemon.tick_profile", "_phases"),
    ("tqdaemon.tick_profile", "_api"),
)

# Caches that need more than .clear(): (module, function to call).
CLEAR_FUNCS: tuple[tuple[str, str], ...] = (
    ("tqdaemon.web.change_tracker", "clear_trackers"),
    ("tqdaemon.resources", "reset_ram_ws_cache"),
)

# Caches kept as plain values: (module, attribute, value after a reset).
_SCALARS: tuple[tuple[str, str, Any], ...] = (
    ("tqdaemon.message_signals", "_last_run", 0.0),
    ("tqdaemon.web.responses", "_projects_cache_ts", 0.0),
)

# C-040: documented maxsize / TTL for registered container caches (None = process-lifetime, bounded elsewhere).
# Values are the *intended* bounds; enforcement lives next to each cache. The test fails if a CACHES entry is absent.
BOUNDS: dict[tuple[str, str], dict[str, float | int | str | None]] = {
    ("tqdaemon.yaml_sync", "_yaml_mtime_cache"): {
        "maxsize": None,
        "ttl_sec": None,
        "note": "byte-budget _YAML_CACHE_MAX_BYTES",
    },
    ("tqdaemon.filters", "_THERMAL_HOT"): {"maxsize": 64, "ttl_sec": 30},
    ("tqdaemon.host_load", "_samples"): {"maxsize": 120, "ttl_sec": None},
    ("tqdaemon.host_load", "_state"): {"maxsize": 8, "ttl_sec": None},
    ("tqdaemon.host_signals", "_state"): {"maxsize": 16, "ttl_sec": None},
    ("tqdaemon.yaml_sync", "_FAILED_YAML"): {"maxsize": 256, "ttl_sec": None},
    ("tqdaemon.yaml_sync", "_SYNC_ERRORS_SEEN"): {"maxsize": 256, "ttl_sec": None},
    ("tqdaemon.lock_diag", "_LAST_REPORT"): {"maxsize": 1, "ttl_sec": 60},
    ("tqdaemon.yaml_sync", "_RESOLVE_CACHE"): {"maxsize": 4096, "ttl_sec": None},
    ("tqdaemon.yaml_sync", "_RESUME_AT"): {"maxsize": 256, "ttl_sec": None},
    ("tqdaemon.yaml_sync", "_empty_dir_warned"): {"maxsize": 256, "ttl_sec": None},
    ("tqdaemon.content_cache", "_hashing"): {"maxsize": 256, "ttl_sec": 60},
    ("tqdaemon.messages", "_YAML_CACHE"): {"maxsize": 64, "ttl_sec": 30},
    ("tqdaemon.queries", "_BROKEN_CACHE"): {"maxsize": 256, "ttl_sec": None},
    ("tqdaemon.scheduler", "_ollama_ps_cache"): {"maxsize": 32, "ttl_sec": 5},
    ("tqdaemon.scheduler", "_svc_probe_cache"): {"maxsize": 256, "ttl_sec": 30},
    ("tqdaemon.operator_features", "_CRON_FIRE_CACHE"): {"maxsize": 512, "ttl_sec": None},
    ("tqdaemon.timeline_forecast", "_cache"): {"maxsize": 8, "ttl_sec": 2},
    ("tqdaemon.migrations", "_seed_config_cache"): {"maxsize": 1, "ttl_sec": None},
    ("tqdaemon.docs_loader", "_MANIFEST_CACHE"): {"maxsize": 1, "ttl_sec": None},
    ("tqdaemon.worker_api", "_QUEUED_SVC_CACHE"): {"maxsize": 64, "ttl_sec": 30},
    ("tqdaemon.worker_api", "_CONFIG_CACHE"): {"maxsize": 8, "ttl_sec": 5},
    ("tqdaemon.worker_api", "_OCC_CACHE"): {"maxsize": 8, "ttl_sec": 2},
    ("tqdaemon.notify", "_toast_recent_cache"): {"maxsize": 128, "ttl_sec": 30},
    ("tqdaemon.web.sse", "_status_snap_by_db"): {"maxsize": 8, "ttl_sec": 2},
    ("tqdaemon.web.routes_read", "_LOCK_CONTENTION_CACHE"): {"maxsize": 16, "ttl_sec": 5},
    ("tqdaemon.web.routes_read", "_dash_cache"): {"maxsize": 64, "ttl_sec": 10},
    ("tqdaemon.web.routes_read", "_workers_cache_by_db"): {"maxsize": 8, "ttl_sec": 2},
    ("tqdaemon.web.responses", "_projects_cache_by_db"): {"maxsize": 8, "ttl_sec": 10},
    ("tqdaemon.jobs", "_jobs"): {"maxsize": 128, "ttl_sec": None},
    ("tqdaemon.ollama_unload", "_last_unload"): {"maxsize": 32, "ttl_sec": None},
    ("tqdaemon.placement", "_remote_reservation_by_db"): {"maxsize": 8, "ttl_sec": None},
    ("tqdaemon.resources", "_shared_probe"): {"maxsize": 1, "ttl_sec": 5},
    ("tqdaemon.scheduler", "_estimate_cross_tick"): {"maxsize": 4096, "ttl_sec": None},
    ("tqdaemon.sse_ticket", "_tickets"): {"maxsize": 256, "ttl_sec": 120},
    ("tqdaemon.web.routes_worker", "_LOG_SEQ"): {"maxsize": 256, "ttl_sec": None},
    ("tqdaemon.web.handler", "_GZIP_CACHE"): {"maxsize": 128, "ttl_sec": None},
    ("tqdaemon.worker", "_gpu_free_cache"): {"maxsize": 8, "ttl_sec": 2},
    ("tqdaemon.health", "_ack_cache"): {"maxsize": 64, "ttl_sec": None},
    ("tqdaemon.queries", "_FRESH_HITS"): {"maxsize": 256, "ttl_sec": None},
    ("tqdaemon.tick_profile", "_counters"): {"maxsize": 64, "ttl_sec": None},
    ("tqdaemon.tick_profile", "_phases"): {"maxsize": 64, "ttl_sec": None},
    ("tqdaemon.tick_profile", "_api"): {"maxsize": 300, "ttl_sec": None},
}


# Module-level names that look like caches but are intentionally not reset (documented here, checked by the test).
NOT_RESET: frozenset[tuple[str, str]] = frozenset(
    {
        ("tqdaemon.rows", "_admit_cols_cache"),  # schema-derived column list: constant for a process
        ("tqdaemon.resources", "_SYS_CACHE"),  # host measurements: a tuple, replaced wholesale
        ("tqdaemon.resources", "_ws_cache"),  # working-set sample: reset via CLEAR_FUNCS
        ("tqdaemon.web.api_docs", "_api_docs_html_cache"),  # rendered once from static route tables
        ("tqdaemon.web.hardware", "_hw_cache"),
        ("tqdaemon.web.hardware", "_win_counter_cache"),
        ("tqdaemon.web.responses", "_projects_cache"),
        ("tqdaemon.web.responses", "_wheel_sha_cache"),
        ("tqdaemon.web.routes_read", "_SW_VERSION_CACHE"),
        # in-flight coordination (leader/waiter events, per-db locks): reset mid-flight would strand waiters
        ("tqdaemon.resources", "_SYS_INFLIGHT"),
        ("tqdaemon.resources", "_shared_probe_flight"),
        ("tqdaemon.scheduler", "_ollama_ps_inflight"),
        ("tqdaemon.scheduler", "_svc_inflight"),
        ("tqdaemon.web.routes_read", "_dash_inflight"),
        ("tqdaemon.web.sse", "_status_compute_locks"),
        ("tqdaemon.web.api_docs", "_API_REGISTRY"),  # static route table, built at import
        ("tqdaemon.web.change_tracker", "_TRACKERS"),  # reset via CLEAR_FUNCS (closes connections)
    }
)


def _module_attr(module: str, attr: str) -> tuple[Any, bool]:
    mod = sys.modules.get(module)
    if mod is None or not hasattr(mod, attr):
        return None, False
    return getattr(mod, attr), True


def put_bounded(cache: Any, key: Any, value: Any, *, maxsize: int | None) -> None:
    """Insert ``cache[key]=value``, dropping ~10% of oldest keys when over ``maxsize``.

    ``maxsize is None`` or ``<=0`` means unbounded (caller already uses TTL-only eviction).
    Insertion order is used as approximate LRU for plain ``dict`` (CPython 3.7+).
    """
    if maxsize is not None and int(maxsize) > 0 and key not in cache:
        try:
            n = len(cache)
        except TypeError:
            n = 0
        if n >= int(maxsize):
            drop = max(1, int(maxsize) // 10)
            for old in list(cache.keys())[:drop]:
                try:
                    del cache[old]
                except KeyError:
                    pass
    cache[key] = value


def bounds_maxsize(module: str, attr: str) -> int | None:
    """Documented maxsize from ``BOUNDS``, or None if unlimited / unknown."""
    b = BOUNDS.get((module, attr)) or {}
    raw = b.get("maxsize")
    return int(raw) if raw is not None else None


def clear_all() -> int:
    """Reset every registered cache that exists in an already-imported module. Returns how many were reset."""
    n = 0
    for module, attr in CACHES:
        obj, found = _module_attr(module, attr)
        if found and hasattr(obj, "clear"):
            obj.clear()
            n += 1
    for module, attr, value in _SCALARS:
        mod = sys.modules.get(module)
        if mod is not None and hasattr(mod, attr):
            setattr(mod, attr, value)
            n += 1
    for module, fn in CLEAR_FUNCS:
        mod = sys.modules.get(module)
        if mod is not None and hasattr(mod, fn):
            getattr(mod, fn)()
            n += 1
    db = sys.modules.get("tqdaemon.db")
    if db is not None and hasattr(db, "clear_config_cache"):
        db.clear_config_cache()
    return n


def sizes() -> dict[str, int]:
    """Entry count of every registered container cache (for diagnostics)."""
    out: dict[str, int] = {}
    for module, attr in CACHES:
        obj, found = _module_attr(module, attr)
        if found:
            try:
                out[f"{module.removeprefix('tqdaemon.')}.{attr}"] = len(obj)
            except TypeError:
                continue
    return out
