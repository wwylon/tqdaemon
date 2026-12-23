"""API documentation registry and HTML renderer."""

from __future__ import annotations

from tqdaemon.db import SCHEMA_VERSION
from tqdaemon.web.api_docs_data import ENDPOINTS

_API_REGISTRY = ENDPOINTS
_api_docs_html_cache: str | None = None


def _build_api_docs_html() -> str:
    """Render /api/docs as a self-contained HTML page (no CDN)."""
    global _api_docs_html_cache
    if _api_docs_html_cache is not None:
        return _api_docs_html_cache
    rows = []
    methods_seen: set[str] = set()
    for e in _API_REGISTRY:
        m = e["method"]
        methods_seen.add(m)
        colour = {"GET": "#2a7", "POST": "#a72", "PATCH": "#75a", "DELETE": "#a22"}.get(m, "#555")
        params_html = ""
        if e.get("params"):
            prows = "".join(f"<tr><td><code>{k}</code></td><td>{v}</td></tr>" for k, v in e["params"].items())
            params_html = f"<table class='params'><tr><th>Param</th><th>Description</th></tr>{prows}</table>"
        body_html = f"<p class='body'>Body: {e['body']}</p>" if e.get("body") else ""
        ret_html = f"<p class='ret'>Returns: {e['returns']}</p>" if e.get("returns") else ""
        auth_badge = "" if e.get("auth") else "<span class='no-auth'>no auth</span>"
        rows.append(
            f"<tr>"
            f"<td><span class='method' style='background:{colour}'>{m}</span></td>"
            f"<td><code>{e['path']}</code> {auth_badge}</td>"
            f"<td>{e['summary']}{params_html}{body_html}{ret_html}</td>"
            f"</tr>"
        )
    table = "\n".join(rows)
    from tqdaemon import __version__

    html = f"""<!doctype html><html><head><meta charset=utf-8>
<title>tqdaemon API v{__version__}</title>
<style>
body{{font-family:monospace;margin:2rem;background:#1a1a1a;color:#ddd}}
h1{{color:#eee}}table{{border-collapse:collapse;width:100%}}
th,td{{text-align:left;padding:.4rem .7rem;border-bottom:1px solid #333}}
th{{background:#2a2a2a;color:#aaa}}.method{{padding:.2rem .5rem;border-radius:3px;
color:#fff;font-weight:bold;font-size:.85em}}.params{{margin:.3rem 0 0 0;font-size:.85em}}
.params th,.params td{{border-color:#444;padding:.2rem .4rem}}code{{color:#8df}}
.body,.ret{{margin:.2rem 0;font-size:.85em;color:#aaa}}.no-auth{{color:#a72;font-size:.8em}}
</style></head><body>
<h1>tqdaemon API</h1>
<p>Version: <code>{__version__}</code> &nbsp; Schema: <code>{SCHEMA_VERSION}</code></p>
<p><a href="/docs/errors?format=json">Error codes</a> · <a href="/docs/security?format=json">Security</a></p>
<table><tr><th>Method</th><th>Path</th><th>Description</th></tr>
{table}
</table></body></html>"""
    _api_docs_html_cache = html
    return html
