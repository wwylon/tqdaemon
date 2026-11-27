"""Embedded HTTP server for the queue web UI.

Serves static/index.html and a JSON API. Runs in a daemon thread.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Re-export submodule surfaces used by tests / patches
from . import api_docs as api_docs
from . import hardware as hardware
from . import responses as responses
from .api_docs import (
    _API_REGISTRY,
    _build_api_docs_html,
    _register_api_docs,
    api_doc,
)
from .context import HandlerContext
from .handler import Handler, make_handler

_log = logging.getLogger(__name__)
from .hardware import _get_hardware_data, _hw_cache, _hw_lock
from .responses import (
    _STATIC,
    _UNGROUPED,
    BoundedThreadingHTTPServer,
    _apply_deps_mode,
    _claim_next_remote_task,
    _get_auth_config,
    _get_cost_response,
    _get_deps_response,
    _get_groups_response,
    _get_history_response,
    _get_queue_response,
    _get_suites_response,
    _get_usage_response,
    _history_row_dict,
    _is_loopback,
    _queue_row_dict,
    _safe_resolve,
    _task_dict,
    relativize_requires_paths,
    stream_request_body_to_file,
)
from .standby import StandbyHandler


def bind_exclusive(server_cls: Any, bind_host: str, port: int, handler: Any, *, wait_sec: float = 15.0) -> Any:
    """F-354: bind ``port`` exclusively; fail loudly (naming the holder) instead of co-binding.

    A restart can find the old daemon's socket for a few seconds, so retry briefly before giving up.
    """
    import time

    deadline = time.monotonic() + wait_sec
    while True:
        try:
            return server_cls((bind_host, port), handler)
        except OSError as exc:
            if time.monotonic() >= deadline:
                from tqdaemon.netutil import foreign_listeners

                holders = ", ".join(f"pid {p} ({c})" for p, c in foreign_listeners(port)) or "unknown process"
                raise RuntimeError(
                    f"port {port} is already in use by {holders}: {exc}. "
                    "Stop it, or change web_port (tq config set web_port N; `ports.py free` picks an unused one)."
                ) from exc
            time.sleep(0.5)


def start_web_server(
    conn: sqlite3.Connection,
    active_runs: dict,
    system_info: dict[str, Any],
    projects_ref: Callable[[], dict],
    db_path: Path | None = None,
    port: int = 8765,
    bind_host: str = "127.0.0.1",
    *,
    release_project: Callable[[str], dict[str, Any]] | None = None,
    relocate_project: Callable[[str, str], dict[str, Any]] | None = None,
    rename_project: Callable[[str, str, bool, bool], dict[str, Any]] | None = None,
) -> threading.Thread:
    if db_path is None:
        from tqdaemon.config import db_path as _dbp
        from tqdaemon.config import state_home

        db_path = _dbp(state_home())

    # W1.1: non-loopback bind requires a token — refuse to start if unconfigured.
    if not _is_loopback(bind_host):
        from tqdaemon.db import get_config as _gcfg

        cfg = _gcfg(conn)
        if not (cfg.get("auth_token") or "").strip():
            raise RuntimeError(
                f"Refusing to bind to {bind_host}: auth_token is empty. "
                "Set auth_token in tq config before exposing the daemon on the network."
            )

    from tqdaemon.db import get_config as _gcfg2
    from tqdaemon.netutil import exposure_note

    _note = exposure_note(bind_host, bool(str(_gcfg2(conn).get("auth_token") or "").strip()))
    if _note:
        _log.warning(_note)
        print(f"[queue] WARNING: {_note}", file=sys.stderr, flush=True)

    handler = make_handler(
        conn,
        active_runs,
        system_info,
        projects_ref,
        db_path,
        bind_host,
        release_project=release_project,
        relocate_project=relocate_project,
        rename_project=rename_project,
    )
    # Pre-warm psutil cpu_percent baseline so first /api/hardware is not all zeros.
    try:
        import psutil as _psutil

        _psutil.cpu_percent(interval=0.1)
    except (ImportError, OSError):
        pass
    server = bind_exclusive(BoundedThreadingHTTPServer, bind_host, port, handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return t


def start_standby_server(
    conn: sqlite3.Connection,
    home: Path,
    *,
    port: int = 8765,
    bind_host: str = "127.0.0.1",
    promote_event: threading.Event | None = None,
) -> threading.Thread:
    """W7.3: Minimal HTTP server for standby mode.

    Serves GET /api/status, POST /api/import, and POST /api/promote.
    Does not claim the master lease or schedule tasks.
    When POST /api/promote is received, sets promote_event so run_standby
    can exit and transition to a full daemon.
    """
    if not _is_loopback(bind_host):
        from tqdaemon.db import get_config as _gcfg

        cfg = _gcfg(conn)
        if not (cfg.get("auth_token") or "").strip():
            raise RuntimeError(
                f"Refusing to bind standby to {bind_host}: auth_token is empty. "
                "Set auth_token in tq config before exposing standby on the network."
            )

    conn_box: list[sqlite3.Connection] = [conn]
    standby_home = home
    standby_promote = promote_event

    # Class bodies cannot read same-named enclosing locals (`_x = _x` raised NameError, so
    # `tq daemon --standby` crashed at startup); bind distinct names instead.
    class BoundStandby(StandbyHandler):
        _conn_box = conn_box
        _home = standby_home
        _promote_event = standby_promote

    server = bind_exclusive(BoundedThreadingHTTPServer, bind_host, port, BoundStandby)
    t = threading.Thread(target=server.serve_forever, daemon=True, name="tq-standby-http")
    # The caller must stop this server before promoting: the master binds the same port.
    t.server = server  # type: ignore[attr-defined]
    t.start()
    return t


__all__ = [
    "Handler",
    "HandlerContext",
    "StandbyHandler",
    "BoundedThreadingHTTPServer",
    "make_handler",
    "start_web_server",
    "start_standby_server",
    "api_doc",
    "_API_REGISTRY",
    "_STATIC",
    "_UNGROUPED",
    "_is_loopback",
    "_task_dict",
    "_claim_next_remote_task",
    "_get_queue_response",
    "_get_deps_response",
    "_get_suites_response",
    "_apply_deps_mode",
    "_get_cost_response",
    "_get_groups_response",
    "_get_usage_response",
    "_get_history_response",
    "_history_row_dict",
    "_queue_row_dict",
    "_safe_resolve",
    "relativize_requires_paths",
    "_get_hardware_data",
    "_build_api_docs_html",
]
