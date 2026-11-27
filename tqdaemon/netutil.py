"""Small network helpers shared by the web layer, scheduler probes and notify."""

from __future__ import annotations

import ipaddress
import urllib.error
import urllib.request
from urllib.parse import urlparse


def is_loopback_host(host: str) -> bool:
    """True for ``localhost``, ``::1`` and 127.0.0.0/8 (an optional ``:port`` suffix is ignored).

    F-228: an IP check, not a prefix match — ``127.evil.example`` is a DNS name that can
    resolve anywhere, so it is not loopback.
    """
    h = (host or "").strip().lower()
    if h.startswith("["):  # [::1] or [::1]:port
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:  # host:port (a bare IPv6 address has several colons)
        h = h.split(":", 1)[0]
    if h == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


class ProbeBlocked(urllib.error.URLError):
    """A probe URL (or a redirect hop) points at a host the policy does not allow."""


def check_probe_url(url: str, *, allow_remote: bool) -> str | None:
    """Why *url* may not be fetched, or None when it may."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return f"unparseable URL {url!r}"
    if parsed.scheme not in ("http", "https"):
        return f"unsupported scheme {parsed.scheme!r} in {url!r}"
    host = (parsed.hostname or "").lower()
    if not host:
        return f"URL {url!r} has no host"
    if not allow_remote and not is_loopback_host(host):
        return f"non-loopback host {host!r} blocked (SSRF guard); set notify_allow_remote=1 to allow"
    return None


def loopback_opener(*, allow_remote: bool = False) -> urllib.request.OpenerDirector:
    """urllib opener that re-validates every redirect hop *before* following it."""

    class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            why = check_probe_url(newurl, allow_remote=allow_remote)
            if why:
                raise ProbeBlocked(f"redirect blocked: {why}")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    return urllib.request.build_opener(_ValidatingRedirectHandler())


def _open(req: urllib.request.Request, *, timeout: float, allow_remote: bool):
    """Open *req* with redirect validation (test seam for probe stubs)."""
    return loopback_opener(allow_remote=allow_remote).open(req, timeout=timeout)


def probe_post_json(url: str, payload: dict, *, allow_remote: bool, timeout: float) -> tuple[int, bytes]:
    """POST a JSON body under the same SSRF policy as ``probe_get`` (used for Ollama unload)."""
    import json

    why = check_probe_url(url, allow_remote=allow_remote)
    if why:
        raise ProbeBlocked(why)
    req = urllib.request.Request(  # noqa: S310
        url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with _open(req, timeout=timeout, allow_remote=allow_remote) as resp:
            return int(getattr(resp, "status", 200) or 200), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""


def probe_get(url: str, *, allow_remote: bool, timeout: float) -> tuple[int, bytes]:
    """GET a health / VRAM probe URL under the SSRF policy (F-229).

    The URL and every redirect hop are checked before any connection is made to them.
    Returns ``(status, body)``; raises ``ProbeBlocked`` for a disallowed host and the
    usual ``urllib`` errors otherwise (HTTP >= 400 is returned, not raised).
    """
    why = check_probe_url(url, allow_remote=allow_remote)
    if why:
        raise ProbeBlocked(why)
    req = urllib.request.Request(url, method="GET")  # noqa: S310
    try:
        with _open(req, timeout=timeout, allow_remote=allow_remote) as resp:
            return int(getattr(resp, "status", 200) or 200), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""


def free_port(start: int = 8700, end: int = 8799) -> int:
    """First TCP port in ``start..end`` that nothing is bound to (checked exclusively, like the daemon binds).

    House projects use ``devkit/tools/ports.py free`` instead, which also respects the registry.
    """
    import os
    import socket

    for port in range(start, end + 1):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError(f"no free TCP port in {start}-{end}")


def exposure_note(bind_host: str, auth_on: bool) -> str | None:
    """F-299: one line for doctor and the startup log when the daemon is reachable beyond this machine."""
    if is_loopback_host(bind_host):
        return None
    base = (
        f"bind_host={bind_host} makes the daemon reachable from the network: the web UI shell and docs are open, "
        "/api needs the auth_token. Use 127.0.0.1 unless remote workers or clients need access"
    )
    if not auth_on:
        return base + " - and auth_token is EMPTY, so the whole API is open (set one now)."
    return base + " (`tq config set bind_host=127.0.0.1`, then `tq restart`)."


def foreign_listeners(port: int, *, exclude_pid: int | None = None) -> list[tuple[int, str]]:
    """Other processes listening on ``port`` as ``[(pid, short command line)]``.

    On Windows two processes can listen on one port (SO_REUSEADDR), and the OS then splits connections between them,
    which looks like an intermittently dead or 404-ing daemon. Best effort: returns ``[]`` when psutil cannot tell.
    """
    import os

    try:
        import psutil
    except ImportError:
        return []
    mine = {os.getpid(), exclude_pid or -1}
    found: dict[int, str] = {}
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status != psutil.CONN_LISTEN or not c.laddr or c.laddr.port != int(port) or not c.pid:
                continue
            if c.pid in mine or c.pid in found:
                continue
            try:
                found[c.pid] = " ".join(psutil.Process(c.pid).cmdline())[:120]
            except (psutil.Error, OSError):
                found[c.pid] = "?"
    except (psutil.Error, OSError):
        return []
    return sorted(found.items())
