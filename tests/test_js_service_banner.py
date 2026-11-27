"""Wave F: the standby / foreign-port banner from core/api.js noteServiceHeader."""

from __future__ import annotations

import json

from tests.test_js_modules import (  # noqa: F401 - NODE drives the module-level skip
    JS,
    NODE,
    _run,
    pytestmark,  # noqa: F401
)


def _script(header: str | None, ok: bool, status: int) -> str:
    api = json.dumps((JS / "core" / "api.js").as_uri())
    hdr = json.dumps(header)
    return f"""
const els = {{}};
globalThis.window = globalThis;
globalThis.fetch = async () => ({{ ok: true, status: 200, headers: {{ get: () => null }}, json: async () => ({{}}) }});
globalThis.document = {{
  body: {{ firstChild: null, insertBefore(el) {{ els[el.id] = el; }} }},
  getElementById: id => els[id] || null,
  createElement: () => ({{ id: '', hidden: false, textContent: '', className: '', setAttribute() {{}} }}),
}};
globalThis.i18n = {{ t: k => k }};
const {{ noteServiceHeader }} = await import({api});
noteServiceHeader({{ ok: {str(ok).lower()}, status: {status}, headers: {{ get: () => {hdr} }} }}, '/api/status');
const b = els['tq-service-banner'];
console.log(JSON.stringify({{ text: b ? b.textContent : null, hidden: b ? b.hidden : null }}));
"""


def test_standby_header_shows_banner() -> None:
    out = _run(_script("tqdaemon; pid=1; mode=standby", True, 200))
    assert out == {"text": "service.standby", "hidden": False}


def test_foreign_404_shows_banner() -> None:
    assert _run(_script(None, False, 404))["text"] == "service.foreign"


def test_normal_daemon_has_no_banner() -> None:
    assert _run(_script("tqdaemon; pid=1", True, 200))["text"] is None
