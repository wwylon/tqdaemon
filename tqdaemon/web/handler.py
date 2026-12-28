"""Module-level HTTP Handler composed of route mixins."""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from tqdaemon import host_signals
from tqdaemon import tick_profile as _tick_profile
from tqdaemon._caches import bounds_maxsize, put_bounded
from tqdaemon.resources import nvml_status
from tqdaemon.sse_ticket import is_stream_path, redeem_ticket
from tqdaemon.yaml_sync import yaml_cache_stats

from .context import HandlerContext
from .deps import (
    _API_REGISTRY,
    _STATIC,
    _get_auth_config,
    _get_hardware_data,
    _redact_config,
    build_capacity,
    enable_task,
    extract_request_token,
    force_task,
    get_config,
    get_running_tasks,
    holds_master_lease,
    is_worker_path,
    json,
    parse_qs,
    pause_task,
    project_scope_allows,
    request_stop_with_control,
    resolve_access_with_projects,
    scope_allows,
    set_project_frozen,
    unquote,
    urlparse,
)
from .routes_leases import LeaseRoutes
from .routes_messages import MessageRoutes
from .routes_read import ReadRoutes
from .routes_transfer import TransferRoutes
from .routes_worker import WorkerRoutes
from .routes_write import WriteRoutes
from .sse import SSEMixin
from .sse import sse_stats as _sse_stats_now

_PROXY_HEADERS = ("X-Forwarded-For", "Forwarded", "X-Real-IP")


_log = logging.getLogger(__name__)


def _host_is_local_name(host_header: str) -> bool:
    """True when the Host header names this machine directly (not a rebound DNS name)."""
    import ipaddress
    import socket

    h = (host_header or "").strip().lower()
    if h.startswith("["):  # [::1]:8765
        h = h[1:].split("]")[0]
    elif h.count(":") == 1:
        h = h.split(":")[0]
    if not h:
        return False
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    try:
        return h in {socket.gethostname().lower(), socket.getfqdn().lower()}
    except OSError:
        return False


def split_host_port(host_header: str, default_port: int | None = None) -> tuple[str, int | None]:
    """F-384: one parser for ``Host`` values: ``[::1]:8765``, ``localhost``, ``1.2.3.4:80`` -> (host, port)."""
    h = (host_header or "").strip().lower()
    port_s = ""
    if h.startswith("["):
        host, _, rest = h[1:].partition("]")
        port_s = rest[1:] if rest.startswith(":") else ""
    elif h.count(":") == 1:
        host, port_s = h.split(":")
    else:
        host = h
    try:
        port = int(port_s) if port_s else default_port
    except ValueError:
        port = default_port
    return host, port


def origin_matches_host(origin: str, host_header: str) -> bool:
    """F-384: same host AND same port (default ports filled in), IPv6-aware. ``Origin: http://localhost``
    against ``Host: localhost:8765`` is a different origin (port 80), so it no longer slips through."""
    o = urlparse(origin)
    scheme_port = 443 if o.scheme == "https" else 80
    o_host = (o.hostname or "").lower()
    try:
        o_port = o.port or scheme_port
    except ValueError:
        return False
    h_host, h_port = split_host_port(host_header, scheme_port)
    return o_host == h_host and o_port == h_port


def host_gate_ok(cfg: dict, host_header: str) -> bool:
    """F-298: DNS-rebinding guard. With no ``auth_token`` the API is open, so a page that rebinds
    ``evil.com`` to 127.0.0.1 would get admin. Refuse API requests whose Host is not this machine
    (name, hostname, IP literal) or listed in ``allowed_hosts``. With a token set, the token is the gate.
    """
    from tqdaemon.auth import token_required

    if token_required(cfg) or _host_is_local_name(host_header):
        return True
    h = (host_header or "").strip().lower()
    h = h[1:].split("]")[0] if h.startswith("[") else (h.split(":")[0] if h.count(":") == 1 else h)
    extra = {x.strip().lower() for x in str(cfg.get("allowed_hosts") or "").split(",") if x.strip()}
    return h in extra


def _is_loopback_client(client_ip: str) -> bool:
    """F-345: 127.0.0.1, ::1 and the IPv4-mapped ``::ffff:127.0.0.1`` a dual-stack ``::`` bind reports."""
    import ipaddress

    if client_ip == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(client_ip.split("%", 1)[0])  # drop an IPv6 zone id
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


def local_bypass_allowed(cfg: dict, client_ip: str, headers: Any) -> bool:
    """S3: loopback clients skip the token unless ``require_token_local`` is on.

    With the opt-in set, every local process (other users, extensions, task scripts) must present
    the token like a remote client; the UI keeps it in localStorage (Preferences).
    """
    if int(cfg.get("require_token_local", 0) or 0):
        return False
    return _is_loopback_client(client_ip) and _loopback_bypass_ok(headers)


_query_token_warned = False


def _warn_query_token_once() -> None:
    """S4: a token in an API query string lands in logs, history and Referer headers."""
    global _query_token_warned
    if not _query_token_warned:
        _query_token_warned = True
        _log.warning(
            "API token received in the query string (deprecated; use Authorization: Bearer or "
            "X-TQ-Token — the UI already does, and SSE uses one-time tickets)"
        )


def _loopback_bypass_ok(headers: Any) -> bool:
    """Loopback clients skip token auth only for direct requests.

    A reverse proxy makes every client look like loopback, and a DNS-rebinding page
    reaches us with an attacker-chosen Host name; neither may use the bypass.
    """
    if any(headers.get(h) for h in _PROXY_HEADERS):
        return False
    return _host_is_local_name(headers.get("Host") or "")


# The UI is same-origin and has no inline scripts (theme-boot.js, data-click delegation).
# No inline styles: markup uses data-style, applied through CSSOM by static/js/util/inlinestyle.js.
_UI_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
    "worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'self'; "
    "frame-ancestors 'none'; form-action 'self'"
)


_GZIP_STATIC_MAX = 1024 * 1024  # with _GZIP_CACHE_MAX bounds the cache to ~128 MiB worst case
_GZIP_TYPES = frozenset(
    {"text/html", "text/css", "text/javascript", "application/javascript", "application/json", "image/svg+xml"}
)
_GZIP_CACHE: dict[str, tuple[str, bytes]] = {}  # path -> (etag, gzipped body)
_GZIP_CACHE_LOCK = threading.Lock()
_GZIP_CACHE_MAX = 128


def _etag_matches(header: str, etag: str) -> bool:
    """If-None-Match: a list of (possibly weak ``W/``) tags, or ``*``."""
    if not header:
        return False
    want = etag.strip()
    for tag in header.split(","):
        tag = tag.strip()
        if tag == "*" or tag.removeprefix("W/") == want:
            return True
    return False


def _gzip_static(path: Path, etag: str) -> bytes | None:
    import gzip

    key = str(path)
    with _GZIP_CACHE_LOCK:
        hit = _GZIP_CACHE.get(key)
    if hit is not None and hit[0] == etag:
        return hit[1]
    try:
        body = gzip.compress(path.read_bytes(), compresslevel=6)
    except OSError:
        return None
    with _GZIP_CACHE_LOCK:
        if len(_GZIP_CACHE) >= _GZIP_CACHE_MAX:
            _GZIP_CACHE.pop(next(iter(_GZIP_CACHE)))
        _GZIP_CACHE[key] = (etag, body)
    return body


class Handler(
    ReadRoutes,
    WriteRoutes,
    WorkerRoutes,
    TransferRoutes,
    LeaseRoutes,
    MessageRoutes,
    SSEMixin,
    BaseHTTPRequestHandler,
):
    """HTTP handler. Bound subclasses set class attrs via ``make_handler``."""

    # Set by make_handler on BoundHandler
    _ctx: HandlerContext
    _db_path: Path
    _projects_ref: Callable[[], dict]
    _active_runs: dict
    _system_info: dict[str, Any]
    _bind_host: str
    _pending_sync: set[str]
    _pending_file_sync: set[str]
    _sse_semaphore: threading.Semaphore
    _tls: threading.local
    _conn: sqlite3.Connection  # original daemon conn (rarely used)
    _pending_commands: dict
    _commands_condition: threading.Condition

    # A client that stalls mid-request (or mid-read) must not pin a pool worker forever.
    # F-306: but waiting for the request line + headers (before auth) gets a much shorter budget, so a few idle
    # sockets from the LAN cannot hold every pool thread for minutes. Once headers are in, the body/stream budget applies.
    timeout = 10
    BODY_TIMEOUT_SEC = 120

    def _set_socket_timeout(self, seconds: float) -> None:
        settimeout = getattr(self.connection, "settimeout", None)  # in-process test handlers have no socket
        if settimeout is not None:
            try:
                settimeout(seconds)
            except OSError:
                pass

    def parse_request(self) -> bool:
        ok = super().parse_request()
        self._set_socket_timeout(self.BODY_TIMEOUT_SEC)
        return ok

    def handle_one_request(self) -> None:
        self._set_socket_timeout(self.timeout)  # next request's header wait (keep-alive)
        super().handle_one_request()

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            if getattr(self, "_lp_held", False):
                self._lp_held = False
                from tqdaemon.web.routes_worker import LONGPOLL_SLOTS

                LONGPOLL_SLOTS.release()

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def send_response(self, code: int, message: str | None = None) -> None:
        self._tq_status = code  # captured for usage counters
        super().send_response(code, message)

    @property
    def _home(self) -> Path:
        """State home of the daemon serving this request (F-222: never ``state_home()``,
        which follows the environment, not the daemon's ``--home``)."""
        return Path(type(self)._db_path).parent

    def _rconn(self) -> sqlite3.Connection:
        """Per-thread read connection — avoids races with the daemon's write conn."""
        from tqdaemon.db import open_db as _open_db

        tls = type(self)._tls
        if not getattr(tls, "conn", None):
            conn = _open_db(type(self)._db_path, migrate=False)
            # Read-side caches: keep hot pages in RAM so refreshes do not go to disk when the
            # machine is busy (16 MiB page cache per thread, 256 MiB mmap, in-memory sort temp tables).
            for pragma in ("cache_size=-16384", "mmap_size=268435456", "temp_store=MEMORY"):
                try:
                    conn.execute(f"PRAGMA {pragma}")
                except (sqlite3.Error, AttributeError):  # AttributeError: test doubles
                    pass
            tls.conn = conn
        return tls.conn

    def _clear_stale_txn(self) -> None:
        """Drop abandoned txns on reused ThreadPool threads."""
        tls = type(self)._tls
        for attr in ("conn", "wconn"):
            conn = getattr(tls, attr, None)
            if conn is not None and conn.in_transaction:
                conn.rollback()

    def _end_request_txns(self) -> None:
        """Roll back a transaction a request left open on this thread's reused connections.

        Pool threads keep their connections between requests. A route that wrote and then failed (or returned)
        without commit kept the write lock until this thread happened to serve another request, which on a quiet
        pool can be minutes; every other writer (scheduler tick, lease renewal, `tq add`) got "database is locked".
        """
        tls = type(self)._tls
        for attr in ("conn", "wconn"):
            conn = getattr(tls, attr, None)
            if conn is None or not getattr(conn, "in_transaction", False):
                continue
            if attr == "wconn":
                _log.warning("%s %s left a write transaction open; rolled back", self.command, self.path)
            try:
                conn.rollback()
            except sqlite3.Error:
                _log.debug("end-of-request rollback failed", exc_info=True)

    def _open_write_conn(self, timeout: float = 10.0) -> sqlite3.Connection:
        """W5.4: short-lived write connection that applies the same pragmas as open_db."""
        from tqdaemon.db import open_write_conn as _owc

        return _owc(type(self)._db_path, timeout)

    def _wconn(self) -> sqlite3.Connection:
        """Wave D4: per-thread write connection for mutating routes (not the read TLS conn)."""
        from tqdaemon.db import open_write_conn as _owc

        tls = type(self)._tls
        wconn = getattr(tls, "wconn", None)
        if wconn is None:
            tls.wconn = _owc(type(self)._db_path, timeout=10.0)
        return tls.wconn

    def _get_all_projects(self) -> list[str]:
        """Sorted list of all known projects (registered + ever seen in DB), cached 10s."""
        import time as _time

        from . import responses as _resp

        now = _time.monotonic()
        db_key = str(getattr(self, "_db_path", "") or "")
        with _resp._projects_lock:
            entry = _resp._projects_cache_by_db.get(db_key)
            if entry is not None and now - entry[0] < _resp._PROJECTS_CACHE_TTL:
                return list(entry[1])
        db_projects = {r[0] for r in self._rconn().execute("SELECT DISTINCT project FROM tasks").fetchall()}
        fresh = sorted(set(self._projects_ref().keys()) | db_projects)
        with _resp._projects_lock:
            put_bounded(
                _resp._projects_cache_by_db,
                db_key,
                (_time.monotonic(), fresh),
                maxsize=bounds_maxsize("tqdaemon.web.responses", "_projects_cache_by_db"),
            )
            # Keep legacy module attrs in sync for any external readers.
            _resp._projects_cache = fresh
            _resp._projects_cache_ts = _time.monotonic()
            return list(fresh)

    def _query(self) -> dict:
        """Parsed query string of the current request, cached per ``self.path``.

        Keyed by path because one handler object serves several keep-alive requests.
        Treat the result as read-only.
        """
        cached = self.__dict__.get("_query_cache")
        if cached is None or cached[0] != self.path:
            cached = (self.path, parse_qs(urlparse(self.path).query))
            self.__dict__["_query_cache"] = cached
        return cached[1]

    def _project_from_qs(self) -> str | None:
        qs = self._query()
        p = qs.get("project", [None])[0]
        return self._canonical_project(p) if p else p

    def _check_auth(self) -> bool:
        """Return False if response already sent (401/403)."""

        path = urlparse(self.path).path.rstrip("/") or "/"
        if not path.startswith("/api"):
            return True
        cfg = _get_auth_config(self._rconn(), self._db_path)

        if not host_gate_ok(cfg, self.headers.get("Host") or ""):
            self._send_error_json(421, "Host not allowed (DNS-rebinding guard); set auth_token or allowed_hosts")
            return False

        # W1.1 / F-064: CSRF — reject foreign Origin on state-changing methods.
        # GET /api/worker/next-task mutates queue state (claim), so it is included.
        # Browser same-origin requests typically omit Origin; cross-site navigations send it.
        needs_csrf = self.command in ("POST", "PUT", "PATCH", "DELETE") or path == "/api/worker/next-task"
        # Browsers label cross-site fetches; the UI is same-origin, so reject them for
        # reads too (otherwise any web page could read the API from a loopback daemon).
        if (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
            self._send_error_json(403, "Cross-site request rejected")
            return False
        if needs_csrf:
            origin = self.headers.get("Origin") or ""
            # F-054 / F-384: host and port must match (IPv6-aware, default ports filled in).
            if origin and not origin_matches_host(origin, self.headers.get("Host") or ""):
                self._send_error_json(403, "Cross-origin request rejected")
                return False

        # Same-machine localhost bypass: skip token check for loopback clients.
        client_ip = getattr(self, "client_address", (None,))[0] or ""
        if local_bypass_allowed(cfg, client_ip, self.headers):
            return True

        qs = self._query()
        qtok = (qs.get("tq_token") or qs.get("token") or [None])[0]
        if qtok and path != "/api/messages.atom":  # the feed token is made for the URL: readers cannot send headers
            _warn_query_token_once()
        provided = extract_request_token(dict(self.headers), qtok)
        ticket = (qs.get("tq_ticket") or [None])[0]
        if ticket and not provided and self.command == "GET" and is_stream_path(path):
            provided = redeem_ticket(ticket)
        scope, via, allowed = resolve_access_with_projects(cfg, self._rconn(), provided)
        if scope is None:
            body = b'{"error":"unauthorized","hint":"Authorization: Bearer <token> or X-TQ-Token"}'
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("WWW-Authenticate", "Bearer")
            self.end_headers()
            self.wfile.write(body)
            return False
        if via == "token" and is_worker_path(path):
            self._send_error_json(403, "workers and the master lease require auth_token")
            return False
        if not scope_allows(scope, self.command, path):
            self._send_error_json(403, "token scope does not allow this request")
            return False
        if via == "token":
            if allowed is not None and not project_scope_allows(allowed, self.command, path, qs):
                self._send_error_json(403, "token is limited to projects; only project-filtered reads are allowed")
                return False
        return True

    def _require_master_lease(self, *, next_task: bool = False) -> bool:
        """F-057: refuse worker mutations unless this process holds the lease."""
        if holds_master_lease(self._rconn()):
            return True
        payload: dict[str, Any] = {"ok": False, "error": "not master"}
        if next_task:
            payload["task"] = None
        self._json(payload, 503)
        return False

    def _send_error_json(self, code: int, msg: str) -> None:
        body = json.dumps({"error": msg}).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._clear_stale_txn()
        if not self._check_auth():
            return
        path = urlparse(self.path).path.rstrip("/") or "/"

        # Exact-match dispatch (O(1) lookup)
        route = _GET_EXACT.get(path)
        if route is not None:
            route(self)
            return

        # Prefix-match dispatch (ordered table; first match wins)
        if not _dispatch_get_prefix(self, path):
            self.send_error(404)

    def do_POST(self) -> None:
        self._clear_stale_txn()
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        # Exact-match dispatch
        route = _POST_EXACT.get(path)
        if route is not None:
            route(self)
            return

        # Prefix/suffix dispatch (ordered: first match wins; see _POST_PREFIX).
        for prefix, suffix, handler in _POST_PREFIX:
            if path.startswith(prefix) and path.endswith(suffix) and len(path) >= len(prefix) + len(suffix):
                handler(self, path[len(prefix) : len(path) - len(suffix)], path, qs)
                return
        self.send_error(404)

    # --- POST handlers that used to be inline in do_POST ---------------------------------
    def _post_retry_dead_notify(self, mid: str) -> None:
        try:
            self._retry_dead_notify(int(mid))
        except ValueError:
            self._error("bad id")

    def _post_legacy_retry(self, mid: str) -> None:
        # Wave E: thin-wrap legacy path onto the full /api/tasks/.../retry handler.
        proj, task_id = self._split2(mid)
        self.path = f"/api/tasks/{proj}/{task_id}/retry"
        self._task_retry(proj, task_id)

    def _owner_refused(self, proj: str, task_id: str, qs: dict | None = None) -> bool:
        """F-383: the cross-operator ownership check stop/hold/priority use; sends the 403 itself."""
        own_err = self._ownership_gate(proj, task_id, qs if qs is not None else self._query())
        if own_err:
            self._error(own_err, 403)
            return True
        return False

    def _post_force(self, mid: str, *, start_now: bool = False) -> None:
        proj, task_id = self._split2(mid)
        if self._owner_refused(proj, task_id):
            return
        if start_now:
            from tqdaemon.db import start_now_task

            err = start_now_task(self._wconn(), proj, task_id)
        else:
            err = force_task(self._wconn(), proj, task_id)
        if err is None:
            self._audit("start_now" if start_now else "force", proj, task_id)
        self._json({"ok": err is None, "error": err})

    def _post_enable(self, mid: str, qs: dict) -> None:
        proj, task_id = self._split2(mid)
        if self._owner_refused(proj, task_id, qs):
            return
        enabled_q = (qs.get("enabled", ["1"])[0] or "1").strip().lower()
        if enabled_q in ("0", "false", "no"):
            ok, err = pause_task(self._wconn(), proj, task_id)
            detail = "enabled=0"
        else:
            ok, err = enable_task(self._wconn(), proj, task_id)
            detail = "enabled=1"
        if ok:
            self._audit("enable", proj, task_id, detail)
        body: dict[str, Any] = {"ok": ok}
        if err:
            body["error"] = err
        self._json(body, status=(404 if err == "task not found" else 409) if not ok else 200)

    def _post_split_path(
        self, mid: str, fn: Callable[[str, str], None], missing: str, *, need_rest: bool = True
    ) -> None:
        """``<a>/<rest>`` routes (transfer put, CAS push, service proxy)."""
        first, sep, rest = mid.partition("/")
        if first and (sep or not need_rest):
            fn(first, rest)
        else:
            self._send_error_json(400, missing)

    def _post_task_pair(self, mid: str, fn: Callable[[str, str], None]) -> None:
        # F-340: unquote + resolve a renamed project's old id, like every other task route
        fn(*self._split2(mid))

    def _registered_project(self, mid: str) -> str | None:
        """F-386: decode, resolve a renamed project's old id, and require a registered project.

        Sends 400/404 itself and returns None; otherwise the canonical name. (Old ids used to answer ok
        with no effect, and any junk name got a stored flag.)
        """
        raw = unquote(mid or "").strip("/")
        if not raw or "/" in raw:
            self._send_error_json(400, "project name required")
            return None
        name = self._canonical_project(raw)
        if name not in self._projects_ref():
            self._send_error_json(404, f"unknown project: {raw}")
            return None
        return name

    def _post_project_flag(self, mid: str, flag: str, on: bool) -> None:
        """freeze / unfreeze / pause / resume one project."""
        proj_name = self._registered_project(mid)
        if proj_name is None:
            return
        from tqdaemon.db import set_project_paused

        setter = set_project_frozen if flag == "frozen" else set_project_paused
        setter(self._wconn(), proj_name, on)
        action = {("frozen", True): "freeze", ("frozen", False): "unfreeze", ("paused", True): "pause"}.get(
            (flag, on), "resume"
        )
        self._audit(action, proj_name, proj_name)
        self._json({"ok": True})

    def _post_project_named(self, mid: str, fn: Callable[[str], None]) -> None:
        # relocate / rename / release report unknown projects themselves (with their own status codes);
        # here only decode and resolve a renamed project's old id (F-386).
        raw = unquote(mid or "").strip("/")
        if not raw:
            self._send_error_json(400, "project name required")
            return
        fn(self._canonical_project(raw))

    def _post_project_stop_all(self, mid: str, qs: dict | None = None) -> None:
        proj_name = self._registered_project(mid)
        if proj_name is None:
            return
        hard = (((qs or {}).get("hard") or ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
        stopped = 0
        for row in get_running_tasks(self._rconn()):
            if row["project"] == proj_name:
                request_stop_with_control(
                    self._wconn(), Path(self._db_path).parent, proj_name, row["task_id"], hard=hard
                )
                stopped += 1
        self._audit("stop_all_hard" if hard else "stop_all", proj_name, proj_name, str(stopped))
        self._json({"ok": True, "stopped": stopped})

    def _post_project_set_route(self, mid: str) -> None:
        proj_name = mid.strip("/")
        if not proj_name or "/" in proj_name:
            self.send_error(400)
            return
        self._post_project_assign_set(unquote(proj_name))

    def do_PUT(self) -> None:
        """W9.10: PUT /api/tasks/<project>/<task_id>/yaml — save edited YAML."""
        self._clear_stale_txn()
        if not self._check_auth():
            return
        path = urlparse(self.path).path
        if path.startswith("/api/tasks/") and path.endswith("/yaml"):
            rest = path[len("/api/tasks/") : -len("/yaml")]
            if "/" in rest:
                self._task_save_yaml(*self._split2(rest))  # F-340: alias-aware, unquoted
                return
        self.send_error(404)

    def do_PATCH(self) -> None:
        self._clear_stale_txn()
        if not self._check_auth():
            return
        path = urlparse(self.path).path.rstrip("/") or "/"
        sys_prefix = "/api/alerts/system/"
        if path.startswith(sys_prefix):
            key = path[len(sys_prefix) :]
            if key:
                self._patch_system_alert(key)
                return
        prefix = "/api/alerts/"
        if path.startswith(prefix) and path[len(prefix) :].isdigit():
            self._patch_alert(path[len(prefix) :])
            return
        self.send_error(404)

    def do_DELETE(self) -> None:
        self._clear_stale_txn()
        if not self._check_auth():
            return
        path = urlparse(self.path).path.rstrip("/") or "/"
        for prefix, handler in (
            ("/api/alerts/", self._delete_alert),
            ("/api/tokens/", self._delete_token),
        ):
            rest = path[len(prefix) :] if path.startswith(prefix) else ""
            if rest.isdigit():
                handler(rest)
                return
        self.send_error(404)

    # ------------------------------------------------------------------
    # Extracted GET helpers (routes with non-trivial inline logic)
    # ------------------------------------------------------------------

    def _split2(self, s: str) -> tuple[str, str]:
        """Split 'project/task_id' — task_id may contain underscores, not '/'."""
        project, sep, task_id = s.partition("/")
        if not sep or not project or not task_id:
            raise BadRequest(f"expected project/task_id, got {s!r}")
        canon = getattr(self, "_canonical_project", None)  # absent on bare test doubles
        name = unquote(project)
        return (canon(name) if canon else name), unquote(task_id)

    def _canonical_project(self, name: str) -> str:
        """Current id for ``name`` (an old id after ``tq project rename`` resolves via project_aliases)."""
        if name in self._projects_ref():
            return name
        from tqdaemon.project_rename import resolve_project

        return resolve_project(self._rconn(), name)

    def _read_json(self, max_bytes: int = 1024 * 1024) -> dict[str, Any] | None:
        """Parse a JSON object body. Returns None if an error response was already sent.

        F-068: never return {} after rejecting an oversized/malformed body — callers
        must treat None as "stop handling this request".
        """
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or raw_len == "":
            return {}
        try:
            content_length = int(raw_len)
        except ValueError:
            self._send_error_json(400, "Invalid Content-Length")
            return None
        if content_length < 0:
            self._send_error_json(400, "Invalid Content-Length")
            return None
        if content_length == 0:
            return {}
        # W1.5: cap JSON bodies at 1 MiB — worker payloads are tiny.
        if content_length > max_bytes:
            self._send_error_json(413, "Request body too large")
            return None
        body = self.rfile.read(content_length)
        if len(body) != content_length:
            self._send_error_json(400, "Truncated request body")
            return None
        try:
            obj = json.loads(body.decode("utf-8"))
        except ValueError:
            self._send_error_json(400, "Invalid JSON")
            return None
        if not isinstance(obj, dict):
            self._send_error_json(400, "JSON object required")
            return None
        return obj

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """API paths get a JSON error body ({ok:false, error}) instead of the stdlib HTML page."""
        path = (getattr(self, "path", "") or "").split("?", 1)[0]
        if not path.startswith("/api/") or code < 400 or code in (204, 304):
            super().send_error(code, message, explain)
            return
        try:
            short, _long = self.responses.get(code, ("Error", ""))
        except (AttributeError, TypeError, ValueError):
            short = "Error"
        body = json.dumps({"ok": False, "error": message or short, "status": code}).encode()
        self.close_connection = True
        self.send_response(code, message)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if getattr(self, "command", "") != "HEAD":
            self.wfile.write(body)

    def end_headers(self) -> None:
        # Hardening headers on every response (API, static, SSE).
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        # F-355: lets a client tell tqdaemon from whatever else may be listening on the port.
        self.send_header("X-TQ-Service", f"tqdaemon; pid={os.getpid()}")
        super().end_headers()

    def _serve_file(self, path: Path, content_type: str) -> None:
        # Static assets revalidate (no-cache + ETag from size/mtime): a page load costs
        # one 304 per module instead of re-downloading ~40 files, and edits show at once.
        try:
            st = path.stat()
        except OSError:
            self.send_error(404)
            return
        etag = f'"{st.st_size:x}-{st.st_mtime_ns:x}"'
        if _etag_matches(self.headers.get("If-None-Match", ""), etag):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        # Small text assets (JS modules, CSS, locales, the help bundle) go out gzipped from an
        # in-memory cache keyed by the ETag; large or binary files keep streaming below.
        if (
            path.is_relative_to(_STATIC)  # UI assets only, never sync / data files
            and st.st_size <= _GZIP_STATIC_MAX
            and content_type.split(";")[0].strip() in _GZIP_TYPES
            and "gzip" in self.headers.get("Accept-Encoding", "").lower()
        ):
            gz = _gzip_static(path, etag)
            if gz is not None:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("Content-Length", str(len(gz)))
                self.send_header("Cache-Control", "no-cache")
                self.send_header("ETag", etag)
                if content_type.startswith("text/html"):
                    self.send_header("Content-Security-Policy", _UI_CSP)
                self.end_headers()
                self.wfile.write(gz)
                return
        # F-346: stream from the open file. reading the file whole put a sync/data file (up to 256 MiB, data files
        # uncapped) in memory per request; the length comes from the same handle that is sent.
        try:
            fh = open(path, "rb")
        except OSError:
            self.send_error(404)
            return
        try:
            size = os.fstat(fh.fileno()).st_size
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            if content_type.startswith("text/html"):
                self.send_header("Content-Security-Policy", _UI_CSP)
            self.end_headers()
            shutil.copyfileobj(fh, self.wfile, length=1 << 20)
        finally:
            fh.close()

    def _bulk(self, op: Any) -> None:
        """Run a bulk group/suite op; a refused op becomes its 4xx JSON body (nothing was changed)."""
        from tqdaemon.web.routes_write import BulkOpError

        try:
            result = op()
        except BulkOpError as exc:
            self._json(exc.payload, status=exc.status)
            return
        self._json(result)

    def _error(self, message: str, status: int = 400) -> None:
        """The error body every route uses: ``{"ok": false, "error": message}``."""
        self._json({"ok": False, "error": message}, status=status)

    def _path_id(self, raw: str) -> int | None:
        """The numeric id in a path like ``/api/alerts/<id>``; None after answering 400."""
        try:
            return int(raw)
        except ValueError:
            self._error(f"bad id: {raw!r} is not a number")
            return None

    def _json(self, data: Any, status: int = 200) -> None:
        if isinstance(data, dict) and "_http_status" in data:  # Wave E: a getter can mark a validation error
            data = dict(data)
            status = int(data.pop("_http_status"))
        body = json.dumps(data, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        enc = self.headers.get("Accept-Encoding", "")
        if "gzip" in enc.lower() and len(body) > 1024:
            import gzip

            body = gzip.compress(body, compresslevel=3)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _text(
        self,
        text: str,
        *,
        extra_headers: dict[str, str] | None = None,
        content_type: str = "text/plain; charset=utf-8",
    ) -> None:
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)


def _record_request(h: Handler, t0: float) -> None:
    """Count one API request into the usage accumulator. Fail-open, no payloads."""
    import time as _time
    from urllib.parse import urlparse

    from tqdaemon import usage_track as ut

    try:
        path = urlparse(h.path).path
        if not path.startswith("/api/"):
            return
        channel = ut.request_channel(h.headers, path)
        if channel is None:
            return
        tmpl, project = ut.route_template(h.command, path)
        client = (h.headers.get("X-TQ-Client") or "").strip()
        if not client:
            client = "browser" if channel == "ui" else (h.headers.get("User-Agent") or "").split(" ")[0]
        elapsed_ms = (_time.monotonic() - t0) * 1000.0
        _tick_profile.record_api(f"{h.command} {tmpl}", elapsed_ms)
        ut.RECORDER.record(
            channel,
            f"{h.command} {tmpl}",
            client=client,
            operator=h.headers.get("X-TQ-Operator") or "",
            project=project,
            ms=elapsed_ms,
            error_code=ut.error_for_status(getattr(h, "_tq_status", None)),
        )
        ut.RECORDER.maybe_flush(h._wconn)
    except Exception:  # noqa: BLE001 - usage tracking is best-effort
        _log.debug("usage tracking failed", exc_info=True)


# Exact-path routes, built once at import (was a dict of fresh lambdas per request).
# Each entry takes the request handler; prefix routes stay in do_GET / do_POST.
_GET_EXACT: dict[str, Callable[[Any], None]] = {
    "/": lambda h: h._serve_file(_STATIC / "index.html", "text/html"),
    "/index.html": lambda h: h._serve_file(_STATIC / "index.html", "text/html"),
    "/favicon.ico": lambda h: h._serve_favicon(),
    "/sw.js": lambda h: h._serve_service_worker(),
    "/manifest.webmanifest": lambda h: h._serve_file(_STATIC / "manifest.webmanifest", "application/manifest+json"),
    "/static/app.css": lambda h: h._serve_file(_STATIC / "app.css", "text/css"),
    "/static/i18n.js": lambda h: h._serve_file(_STATIC / "i18n.js", "application/javascript"),
    "/static/theme-boot.js": lambda h: h._serve_file(_STATIC / "theme-boot.js", "application/javascript"),
    "/static/error_labels.json": lambda h: h._serve_file(_STATIC / "error_labels.json", "application/json"),
    "/static/help-bundle.en.json": lambda h: h._serve_file(_STATIC / "help-bundle.en.json", "application/json"),
    "/api/help": lambda h: h._serve_help_api(),
    "/api/status": lambda h: h._json(h._get_status()),
    "/api/health": lambda h: h._json(
        {
            **h._get_health(),
            "sse": _sse_stats_now(),
            "daemon": {**_tick_profile.snapshot(), "yaml_cache": yaml_cache_stats(), "nvml": nvml_status()},
            "host_signals": host_signals.public(),
        }
    ),
    "/api/dashboard": lambda h: h._get_dashboard_route(),
    "/api/queue": lambda h: h._json(h._get_queue()),
    "/api/tags": lambda h: h._get_tags_route(),
    "/api/history": lambda h: h._json(h._get_history()),
    "/api/config": lambda h: h._json(_redact_config(get_config(h._rconn()))),
    "/api/groups": lambda h: h._json(h._get_groups()),
    "/api/suites": lambda h: h._json(h._get_suites()),
    "/api/projects": lambda h: h._json(list(h._projects_ref().keys())),
    "/api/project-sets": lambda h: h._json(h._get_project_sets()),
    "/api/my-projects": lambda h: h._get_my_projects_route(),
    "/api/project-limits": lambda h: h._json(h._get_project_limits_enriched()),
    "/api/set-limits": lambda h: h._json(h._get_set_limits()),
    "/api/limits/tree": lambda h: h._json(h._get_limit_tree()),
    "/api/config/schema": lambda h: h._json(h._get_config_schema()),
    "/api/locks": lambda h: h._json(h._get_locks()),
    "/api/project-roots": lambda h: h._get_project_roots_route(),
    "/api/workers": lambda h: h._json(h._get_workers()),
    "/api/worker-accept": lambda h: h._json(h._get_worker_accept()),
    "/api/attention": lambda h: h._json(h._get_attention()),
    "/api/failures/summary": lambda h: h._json(h._get_failure_summary()),
    "/api/capacity": lambda h: h._json(
        build_capacity(h._rconn(), get_config(h._rconn()), system=h._system_info or None)
    ),
    "/api/leases": lambda h: h._get_leases(),
    "/api/messages": lambda h: h._get_messages(),
    "/api/messages/config": lambda h: h._get_messages_config(),
    "/api/messages.atom": lambda h: h._get_messages_atom(),
    "/api/plan": lambda h: h._json(h._get_plan()),
    "/api/report": lambda h: h._json(h._get_report()),
    "/api/hygiene": lambda h: h._json(h._get_hygiene()),
    "/api/diagnose": lambda h: h._json(h._get_diagnose()),
    "/api/checkpoints": lambda h: h._json(h._get_checkpoints()),
    "/api/cost": lambda h: h._json(h._get_cost()),
    "/api/deps": lambda h: h._serve_deps(),
    "/api/notify/dead": lambda h: h._serve_notify_dead(),
    "/api/runs/diff": lambda h: h._serve_run_diff(),
    "/api/log-search": lambda h: h._serve_cross_log_search(),
    "/api/metrics": lambda h: h._serve_metrics(),
    "/api/hardware": lambda h: h._json(_get_hardware_data()),
    "/api/fits": lambda h: h._serve_fits(),
    "/api/steering": lambda h: h._get_steering_route(),
    "/api/usage": lambda h: h._get_usage_route(),
    "/api/usage/graphs": lambda h: h._get_usage_graphs_route(),
    "/api/task-stats": lambda h: h._get_task_stats_route(),
    "/api/agent-usage": lambda h: h._get_agent_usage_route(),
    "/api/timeline": lambda h: h._get_timeline_route(),
    "/api/schedules": lambda h: h._get_schedules_route(),
    "/api/alerts": lambda h: h._get_alerts_route(),
    "/api/alerts/system": lambda h: h._get_system_alerts_route(),
    "/api/audit": lambda h: h._get_audit_route(),
    "/api/tokens": lambda h: h._get_tokens_route(),
    "/api/notifications": lambda h: h._json(h._get_notifications()),
    "/api/events": lambda h: h._stream_sse(),
    "/api/docs": lambda h: h._serve_api_docs_html(),
    "/api/docs.json": lambda h: h._json({"endpoints": _API_REGISTRY}),
    "/api/tasks": lambda h: h._json(h._get_tasks_filtered()),
    "/api/worker/projects": lambda h: h._serve_projects_config(),
    "/api/worker/version": lambda h: h._serve_worker_version(),
    "/api/worker/wheel": lambda h: h._serve_worker_wheel(),
    "/api/worker/next-task": lambda h: h._worker_next_task(),
    "/api/worker/commands": lambda h: h._worker_commands(),
}


def _split2_or(h: Any, rest: str, fn: Callable[[str, str], None], *, json_error: str | None = None) -> None:
    """``a/b…`` → ``fn(a, b…)``; a missing ``/`` answers 400 (JSON when *json_error* is set)."""
    head, sep, tail = rest.partition("/")
    if sep:
        fn(head, tail)
    elif json_error:
        h._send_error_json(400, json_error)
    else:
        h.send_error(400)


def _exactly_two(h: Any, rest: str, fn: Callable[[str, str], None]) -> None:
    parts = rest.split("/")
    if len(parts) == 2:
        fn(parts[0], parts[1])
    else:
        h.send_error(400)


def _int_or_400(h: Any, raw: str, fn: Callable[[int], None]) -> None:
    try:
        n = int(raw)
    except ValueError:
        h.send_error(400)
        return
    fn(n)


def _logs_route(h: Any, rest: str, path: str) -> None:
    if rest.endswith("/stream"):
        _int_or_400(h, rest[: -len("/stream")], h._stream_log_sse)
    else:
        h._serve_logs(path)


def _why_route(h: Any, rest: str) -> None:
    from tqdaemon.why import explain_task

    if "/" not in rest:
        h.send_error(400)
        return
    proj, tid = h._split2(rest)  # F-340: an old project id resolves through the alias
    info = explain_task(h._rconn(), proj, tid, system=h._system_info or None)
    h._json(info, status=200 if info.get("ok") else 404)


def _task_detail_route(h: Any, rest: str) -> None:
    if "/" in rest:
        h._json(h._get_task_detail(*h._split2(rest)))  # F-340: alias-aware, unquoted
    else:
        h.send_error(400)


def _service_route(h: Any, rest: str) -> None:
    name, _sep, sub = rest.partition("/")
    if name:
        h._proxy_service_request(name, sub)
    else:
        h._send_error_json(400, "Missing service name")


# Prefix routes for GET, first match wins: (prefix, suffix, guard(rest) or None, handler(h, rest, path)).
# ``rest`` is the path between prefix and suffix. Order matters (e.g. /api/tasks/…/yaml before
# the bare /api/tasks/<p>/<t> detail route).
_GetRoute = tuple[str, str, Callable[[str], bool] | None, Callable[[Any, str, str], None]]
_GET_PREFIX: tuple[_GetRoute, ...] = (
    ("/docs/", "", None, lambda h, rest, path: h._serve_docs(path)),
    ("/static/locales/", "", None, lambda h, rest, path: h._serve_locale(path)),
    ("/static/js/", "", None, lambda h, rest, path: h._serve_js_module(path)),
    ("/api/jobs/", "", None, lambda h, rest, path: h._job_status(rest)),
    ("/api/leases/", "", None, lambda h, rest, path: h._get_lease(rest)),
    ("/api/bundle/", "", None, lambda h, rest, path: _exactly_two(h, rest, h._serve_bundle)),
    ("/api/package/", "", None, lambda h, rest, path: _exactly_two(h, rest, h._serve_package_overlay)),
    (
        "/api/transfer/get/",
        "",
        None,
        lambda h, rest, path: _split2_or(h, rest, h._serve_transfer_file, json_error="Missing path"),
    ),
    ("/api/data/blob/", "", None, lambda h, rest, path: h._serve_cas_blob(rest)),  # D1: CAS blob by sha256
    (
        "/api/data/snapshot/",  # D2: /api/data/snapshot/<run_id>/<rel_path>
        "",
        None,
        lambda h, rest, path: _split2_or(h, rest, h._serve_sqlite_snapshot, json_error="Missing db path"),
    ),
    ("/api/sync/fingerprint/", "", None, lambda h, rest, path: h._serve_sync_fingerprint(rest)),
    ("/api/sync/manifest/", "", None, lambda h, rest, path: h._serve_sync_manifest(rest)),
    (
        "/api/sync/file/",
        "",
        None,
        lambda h, rest, path: _split2_or(h, rest, h._serve_sync_file, json_error="Missing path"),
    ),
    (
        "/api/data/manifest/",  # D1 per-run manifest (numeric run_id) vs legacy project manifest
        "",
        None,
        lambda h, rest, path: h._serve_data_manifest_for_run(rest) if rest.isdigit() else h._serve_data_manifest(rest),
    ),
    ("/api/data/file/", "", None, lambda h, rest, path: _split2_or(h, rest, h._serve_data_file)),
    ("/api/logs/", "", None, lambda h, rest, path: _logs_route(h, rest, path)),
    ("/api/runs/", "", str.isdigit, lambda h, rest, path: h._serve_run_detail(int(rest))),
    ("/api/runs/", "/history", None, lambda h, rest, path: _int_or_400(h, rest, h._serve_run_history)),
    ("/api/runs/", "/series", None, lambda h, rest, path: _int_or_400(h, rest, h._serve_run_series)),
    ("/api/tasks/", "/yaml-history", None, lambda h, rest, path: _split2_or(h, rest, h._serve_yaml_history)),
    ("/api/tasks/", "/yaml", None, lambda h, rest, path: _split2_or(h, rest, h._serve_task_yaml)),
    ("/api/tasks/", "/log-search", None, lambda h, rest, path: _split2_or(h, rest, h._serve_log_search)),
    ("/api/tasks/", "/runs", None, lambda h, rest, path: _split2_or(h, rest, h._serve_task_runs)),
    ("/api/tasks/", "/why", None, lambda h, rest, path: _why_route(h, rest)),
    ("/api/service/", "", None, lambda h, rest, path: _service_route(h, rest)),  # D3: service broker proxy
    ("/api/tasks/", "", None, lambda h, rest, path: _task_detail_route(h, rest)),
)


def _dispatch_get_prefix(h: Any, path: str) -> bool:
    """Run the first matching prefix route; False when none matches (caller answers 404)."""
    for prefix, suffix, guard, handler in _GET_PREFIX:
        if not path.startswith(prefix) or (suffix and not path.endswith(suffix)):
            continue
        rest = path[len(prefix) : len(path) - len(suffix)] if suffix else path[len(prefix) :]
        if guard is not None and not guard(rest):
            continue
        handler(h, rest, path)
        return True
    return False


_POST_EXACT: dict[str, Callable[[Any], None]] = {
    "/api/config": lambda h: h._post_config(),
    "/api/cli/sync": lambda h: h._cli_sync(),
    "/api/cli/archive": lambda h: h._cli_archive(),
    "/api/cli/add": lambda h: h._cli_add(),
    "/api/cli/clone": lambda h: h._cli_clone(),
    "/api/checkpoints/restore": lambda h: h._post_checkpoints_restore(),
    "/api/validate": lambda h: h._validate_yaml(),
    "/api/project-set/freeze": lambda h: h._post_project_set_action("freeze"),
    "/api/project-set/unfreeze": lambda h: h._post_project_set_action("unfreeze"),
    "/api/project-set/pause": lambda h: h._post_project_set_action("pause"),
    "/api/project-set/resume": lambda h: h._post_project_set_action("resume"),
    "/api/project-set/stop-all": lambda h: h._post_project_set_action("stop-all"),
    "/api/project-sets/rename": lambda h: h._post_project_sets_rename(),
    "/api/project-sets/node": lambda h: h._post_set_node(),
    "/api/set-limits": lambda h: h._post_set_limits(),
    "/api/limits/node": lambda h: h._post_limit_node(),
    "/api/project-steer": lambda h: h._post_project_steer(),
    "/api/project-steer/clear": lambda h: h._post_project_steer_clear(),
    "/api/steering/preview": lambda h: h._post_steering_preview(),
    "/api/projects/bulk": lambda h: h._post_projects_bulk(),
    "/api/worker/register": lambda h: h._worker_register(),
    "/api/worker/heartbeat": lambda h: h._worker_heartbeat(),
    "/api/worker/log-chunk": lambda h: h._worker_log_chunk(),
    "/api/worker/finalize": lambda h: h._worker_finalize(),
    "/api/worker/deregister": lambda h: h._post_worker_deregister(),
    "/api/worker/rotate-credential": lambda h: h._worker_rotate_credential(),
    "/api/alerts": lambda h: h._post_alert(),
    "/api/health/ack": lambda h: h._post_health_ack(),
    "/api/tokens": lambda h: h._post_token(),
    "/api/sse-ticket": lambda h: h._post_sse_ticket(),
    "/api/yield-master": lambda h: h._post_yield_master(),
    "/api/leases": lambda h: h._post_lease(),
    "/api/message-subscriptions": lambda h: h._post_message_subscription(),
    "/api/messages/ack-all": lambda h: h._post_messages_ack_all(),
    "/api/messages/ack-kind": lambda h: h._post_messages_ack_kind(),
}


# Ordered prefix/suffix POST routes: (prefix, suffix, handler(h, middle, path, qs)).
# First match wins, so specific routes come first (e.g. /api/project/freeze/ before /api/project/<p>/set).
_POST_PREFIX: list[tuple[str, str, Callable[..., None]]] = [
    ("/api/leases/", "/release", lambda h, m, p, q: h._post_lease_release(m)),
    ("/api/messages/", "/ack", lambda h, m, p, q: h._post_message_ack(m)),
    ("/api/groups/", "/stop", lambda h, m, p, q: h._bulk(lambda: h._group_stop(unquote(m), q))),
    ("/api/groups/", "/retry", lambda h, m, p, q: h._bulk(lambda: h._group_retry(unquote(m), q))),
    ("/api/suites/", "/retry", lambda h, m, p, q: h._bulk(lambda: h._suite_retry(unquote(m), q))),
    ("/api/notify/dead/", "/retry", lambda h, m, p, q: h._post_retry_dead_notify(m)),
    ("/api/stop/", "", lambda h, m, p, q: h._post_stop(p, q)),
    ("/api/hold/", "", lambda h, m, p, q: h._post_hold(p, q)),
    ("/api/unhold/", "", lambda h, m, p, q: h._post_unhold(p, q)),
    ("/api/approve/", "", lambda h, m, p, q: h._post_approve(p, q)),
    ("/api/retry/", "", lambda h, m, p, q: h._post_legacy_retry(m)),
    ("/api/force/", "", lambda h, m, p, q: h._post_force(m)),
    ("/api/start-now/", "", lambda h, m, p, q: h._post_force(m, start_now=True)),
    ("/api/mark-processed/", "", lambda h, m, p, q: h._post_mark_processed(p, q)),
    ("/api/tokens/", "/rotate", lambda h, m, p, q: h._post_token_rotate(m)),
    ("/api/enable/", "", lambda h, m, p, q: h._post_enable(m, q)),
    ("/api/priority/", "", lambda h, m, p, q: h._post_priority(p, q)),
    ("/api/project-limits/", "", lambda h, m, p, q: h._post_project_limits(m)),
    ("/api/worker/sync/", "", lambda h, m, p, q: h._worker_sync(m)),
    ("/api/worker/file-sync/", "", lambda h, m, p, q: h._worker_file_sync(m)),
    ("/api/transfer/put/", "", lambda h, m, p, q: h._post_split_path(m, h._receive_transfer_file, "Missing path")),
    ("/api/data/upload/", "", lambda h, m, p, q: h._handle_data_upload(m)),
    # D1: CAS blob upload — /api/data/push/<run_id>/<rel_path>
    ("/api/data/push/", "", lambda h, m, p, q: h._post_split_path(m, h._receive_cas_blob, "Missing rel_path")),
    # D3: HTTP-proxy service broker — /api/service/<name>/<subpath>
    (
        "/api/service/",
        "",
        lambda h, m, p, q: h._post_split_path(m, h._proxy_service_request, "Missing service name", need_rest=False),
    ),
    ("/api/audit/", "/rollback", lambda h, m, p, q: h._post_audit_rollback(m)),
    ("/api/runs/", "/rerun", lambda h, m, p, q: h._post_run_rerun(m)),
    ("/api/tasks/bulk", "", lambda h, m, p, q: h.send_error(404) if m else h._post_tasks_bulk(q)),
    ("/api/tasks/retry-batch", "", lambda h, m, p, q: h.send_error(404) if m else h._task_retry_batch()),
    ("/api/tasks/", "/retry", lambda h, m, p, q: h._post_task_pair(m, h._task_retry)),
    ("/api/tasks/", "/claim", lambda h, m, p, q: h._post_task_pair(m, h._task_claim)),
    ("/api/tasks/", "/hint-reset", lambda h, m, p, q: h._post_task_pair(m, h._task_hint_reset)),
    ("/api/tasks/", "/patch", lambda h, m, p, q: h._post_task_pair(m, h._task_patch)),
    ("/api/tasks/", "/priority", lambda h, m, p, q: h._post_task_pair(m, h._task_set_priority)),
    ("/api/project/freeze/", "", lambda h, m, p, q: h._post_project_flag(m, "frozen", True)),
    ("/api/project/unfreeze/", "", lambda h, m, p, q: h._post_project_flag(m, "frozen", False)),
    ("/api/project/pause/", "", lambda h, m, p, q: h._post_project_flag(m, "paused", True)),
    ("/api/project/resume/", "", lambda h, m, p, q: h._post_project_flag(m, "paused", False)),
    ("/api/project/release/", "", lambda h, m, p, q: h._post_project_named(m, h._post_release_project)),
    ("/api/project/relocate/", "", lambda h, m, p, q: h._post_project_named(m, h._post_relocate_project)),
    ("/api/project/rename/", "", lambda h, m, p, q: h._post_project_named(m, h._post_rename_project)),
    ("/api/remove/", "", lambda h, m, p, q: h._post_remove_task(p, q)),
    ("/api/project/remove/", "", lambda h, m, p, q: h._post_remove_project(m, q)),
    ("/api/project/stop-all/", "", lambda h, m, p, q: h._post_project_stop_all(m, q)),
    ("/api/project/", "/set", lambda h, m, p, q: h._post_project_set_route(m)),
]


class BadRequest(ValueError):
    """Raised by request parsing helpers; the handler wrapper answers 400."""


def _instrument_handler() -> None:
    import time as _time

    for name in ("do_GET", "do_POST", "do_PUT", "do_PATCH", "do_DELETE"):
        orig = getattr(Handler, name)

        def make(orig=orig):
            def wrapper(self):
                t0 = _time.monotonic()
                try:
                    return orig(self)
                except BadRequest as exc:
                    self._send_error_json(400, str(exc))
                except (BrokenPipeError, ConnectionError, TimeoutError):
                    raise  # the client went away; the server's handle_error already treats this as normal
                except Exception as exc:  # noqa: BLE001 - last resort for a route bug: answer, do not drop the socket
                    # F-338: an uncaught exception used to close the connection with no response at all (the CLI then
                    # reported "master did not answer"). If nothing was sent yet, send a JSON 500.
                    _log.exception("unhandled error in %s %s", self.command, self.path)
                    if getattr(self, "_tq_status", None) is None:
                        try:
                            self._send_error_json(500, f"internal error ({type(exc).__name__}); see daemon.log")
                        except OSError:
                            pass
                finally:
                    _record_request(self, t0)
                    self._end_request_txns()

            wrapper.__name__ = orig.__name__
            return wrapper

        setattr(Handler, name, make())


_instrument_handler()


def make_handler(
    conn: sqlite3.Connection,
    active_runs: dict,
    system_info: dict[str, Any],
    projects_ref: Callable[[], dict],
    db_path: Path,
    bind_host: str = "127.0.0.1",
    *,
    release_project: Callable[[str], dict[str, Any]] | None = None,
    relocate_project: Callable[[str, str], dict[str, Any]] | None = None,
    rename_project: Callable[[str, str, bool, bool], dict[str, Any]] | None = None,
):
    import threading as _threading

    from .responses import SSE_MAX_STREAMS

    ctx = HandlerContext(
        conn=conn,
        active_runs=active_runs,
        system_info=system_info,
        projects_ref=projects_ref,
        db_path=db_path,
        bind_host=bind_host,
        pending_sync=set(),
        pending_file_sync=set(),
        # Streams hold a pool thread for their whole life: cap at a quarter of the HTTP pool so
        # long-lived SSE clients can never starve ordinary REST requests.
        sse_semaphore=_threading.Semaphore(SSE_MAX_STREAMS),
        tls=_threading.local(),
        release_project=release_project,
        relocate_project=relocate_project,
        rename_project=rename_project,
    )

    class BoundHandler(Handler):
        _ctx = ctx
        _db_path = db_path
        # staticmethod: plain function class attrs become bound methods on access
        _projects_ref = staticmethod(projects_ref)
        _active_runs = active_runs
        _system_info = system_info
        _bind_host = bind_host
        _pending_sync = ctx.pending_sync
        _pending_file_sync = ctx.pending_file_sync
        _sse_semaphore = ctx.sse_semaphore  # type: ignore[assignment]
        _tls = ctx.tls
        _conn = conn
        _pending_commands = ctx.pending_commands
        _commands_condition = ctx.commands_condition
        _release_project = staticmethod(release_project) if release_project else None
        _relocate_project = staticmethod(relocate_project) if relocate_project else None
        _rename_project = staticmethod(rename_project) if rename_project else None

    return BoundHandler
