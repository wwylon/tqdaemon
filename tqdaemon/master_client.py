"""HTTP client for the master daemon (gpt.md P6 / R-010).

CLI and MCP mutations should go through this API so the daemon is the only
ordinary SQLite writer. Direct DB access remains for offline repair when the
daemon is unreachable.

Master URL: ``TQ_MASTER`` (e.g. ``http://127.0.0.1:8766``) or
``http://127.0.0.1:<web_port>`` from this home's config.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def master_url(home: Path) -> str:
    env = (os.environ.get("TQ_MASTER") or "").strip().rstrip("/")
    if env:
        return env
    from tqdaemon._cli_helpers import _ui_url

    return _ui_url(home)


_IDENTITY: dict[str, str] = {"via": "cli", "client": ""}


def set_identity(via: str, client: str = "") -> None:
    """Declare which interface this process is (``cli`` default; MCP sets ``mcp``)."""
    _IDENTITY["via"] = via
    _IDENTITY["client"] = client


def identity_headers() -> dict[str, str]:
    """Provenance headers (analytics only; self-reported, never used for auth)."""
    from tqdaemon import __version__

    hdrs = {
        "X-TQ-Via": _IDENTITY["via"],
        "X-TQ-Client": _IDENTITY["client"] or f"tq-{_IDENTITY['via']}/{__version__}",
    }
    op = (os.environ.get("TQ_OPERATOR") or "").strip()
    if op:
        hdrs["X-TQ-Operator"] = op
    return hdrs


def _auth_headers(home: Path) -> dict[str, str]:
    from tqdaemon.auth import client_auth_headers

    token = (os.environ.get("TQ_AUTH_TOKEN") or "").strip()
    if not token and not _remote_master():
        # F-385: the local home's token belongs to the local daemon only; never send it to whatever
        # TQ_MASTER names (possibly another host over plain http).
        from tqdaemon.db import read_config

        token = str(read_config(home).get("auth_token") or "").strip()
    return client_auth_headers(token)


def _remote_master() -> bool:
    """True when ``TQ_MASTER`` names a host other than this machine's loopback."""
    from urllib.parse import urlparse

    url = (os.environ.get("TQ_MASTER") or "").strip()
    if not url:
        return False
    host = (urlparse(url if "://" in url else f"http://{url}").hostname or "").lower()
    return host not in ("127.0.0.1", "localhost", "::1", "")


def post_json(
    base_url: str, path: str, body: dict[str, Any] | None = None, *, token: str = "", timeout: float = 10.0
) -> dict[str, Any]:
    """POST JSON to an explicit master URL (worker admin commands). Raises on network errors.

    Unlike ``via_master`` this does not look up a local daemon: the caller names the master.
    HTTP error responses with a JSON body are returned as that body.
    """
    import urllib.error
    import urllib.request

    headers = {"Content-Type": "application/json", **identity_headers()}  # Wave E: same provenance as api_request
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-TQ-Token"] = token
    data = json.dumps(body or {}).encode()
    req = urllib.request.Request(f"{base_url.rstrip('/')}{path}", data=data, headers=headers, method="POST")  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode() or "{}")
        except ValueError:
            if not exc.headers.get("X-TQ-Service"):  # F-355: something else holds the port
                return _foreign_service(req.full_url, exc.code)
            return {"ok": False, "error": f"HTTP {exc.code}"}


def _foreign_service(url: str, status: int) -> dict[str, Any]:
    """F-355: the port answered, but not with tqdaemon's JSON API. Never treated as offline (no SQLite fallback)."""
    from urllib.parse import urlparse

    port = urlparse(url).port
    who = ""
    if port:
        from tqdaemon.netutil import foreign_listeners

        holders = foreign_listeners(port)
        if holders:
            who = " Listeners: " + ", ".join(f"pid {p} ({c})" for p, c in holders) + "."
    return {
        "ok": False,
        "error": f"{url} answered HTTP {status} but is not tqdaemon (another process holds the port).{who} "
        "Stop it, or move tqdaemon with `tq config set web_port N`.",
        "unreachable": True,
        "foreign_port_holder": True,
        "http_status": status,
    }


def api_request(
    home: Path,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    timeout: float = 8.0,
) -> dict[str, Any] | None:
    """POST/GET JSON. Returns parsed dict, or None if the daemon is unreachable."""
    url = master_url(home) + (path if path.startswith("/") else "/" + path)
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310
        url, data=data, method=method.upper(), headers={**identity_headers(), **_auth_headers(home)}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.strip():
                # F-355: empty body from a non-tqdaemon holder must not look like ok/offline.
                if not resp.headers.get("X-TQ-Service"):
                    return _foreign_service(url, getattr(resp, "status", 200))
                return {"ok": True}
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                if not resp.headers.get("X-TQ-Service"):
                    return _foreign_service(url, getattr(resp, "status", 200))
                return None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            # F-355: an HTML/plain 404 from something that is not tqdaemon (a stray http.server on the port).
            if not e.headers.get("X-TQ-Service"):
                return _foreign_service(url, e.code)
            parsed = {"error": raw or str(e)}
        if isinstance(parsed, dict):
            parsed.setdefault("ok", False)
            parsed.setdefault("http_status", e.code)
            return parsed
        return {"ok": False, "error": str(e), "http_status": e.code}
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


# Full-portfolio YAML sync can take minutes; keep this above typical host loads.
CLI_SYNC_TIMEOUT_SEC = 600.0

# Probe timeout used before any long-timeout call to avoid blocking on a stale PID.
_PROBE_TIMEOUT_SEC = 2.0
_PROBE_THRESHOLD_SEC = 10.0  # only probe when the caller's timeout exceeds this


def via_master(
    home: Path,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    timeout: float = 8.0,
) -> dict[str, Any] | None:
    """Call the master. None means offline — caller may fall back to SQLite.

    Does not contact a random localhost port: unless ``TQ_MASTER`` is set, the
    daemon pid for this home must be alive.

    ``timeout`` is the HTTP wait (seconds). Use ``CLI_SYNC_TIMEOUT_SEC`` for
    ``/api/cli/sync`` — the default 8s is too short for large operator queues.

    When ``timeout`` exceeds ``_PROBE_THRESHOLD_SEC`` a fast /api/status probe
    is sent first (2 s).  A stale PID after a reboot would otherwise hold the
    caller for the full timeout before falling through to offline mode.
    """
    local_daemon = False
    if not (os.environ.get("TQ_MASTER") or "").strip():
        from tqdaemon._cli_helpers import _daemon_running

        if _daemon_running(home) is None:
            return None
        local_daemon = True

    resp: dict[str, Any] | None
    probe: dict[str, Any] | None = {}
    if timeout > _PROBE_THRESHOLD_SEC and path != "/api/status":
        probe = api_request(home, "GET", "/api/status", timeout=_PROBE_TIMEOUT_SEC)
    if probe is None:
        # F-323: the probe only saves a long wait. A failed probe used to return None (= "offline"), which let
        # callers write SQLite directly next to a live (merely busy) daemon or an explicit TQ_MASTER. Fall through
        # to the same unreachable guards as a failed call.
        resp = None
    elif probe.get("foreign_port_holder"):
        # Something that is not tqdaemon holds the port: report that instead of sending it the real request and
        # turning its connection reset into a generic "did not answer".
        resp = probe
    else:
        resp = api_request(home, method, path, body=body, timeout=timeout)
    if resp is None and local_daemon:
        # The pid is alive, so the master owns the DB: a timeout must not make
        # callers fall back to writing SQLite directly (split brain).
        return {
            "ok": False,
            "error": "master is running but did not answer (timeout/connection error); "
            "not falling back to direct SQLite writes - retry shortly",
            "unreachable": True,
        }
    # F-155: explicit TQ_MASTER is authoritative — never fall back to a different
    # local SQLite when that endpoint is unreachable.
    if resp is None and (os.environ.get("TQ_MASTER") or "").strip():
        return {
            "ok": False,
            "error": "TQ_MASTER is set but the remote master did not answer; "
            "not falling back to local SQLite writes - fix TQ_MASTER or retry",
            "unreachable": True,
        }
    return resp
