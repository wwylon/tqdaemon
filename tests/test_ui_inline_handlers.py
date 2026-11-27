"""XSS regression: inline handler arguments must be JS-string-escaped, not just HTML-escaped."""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "tqdaemon" / "static"


_INLINE = re.compile(
    r"""[\s"'`]on(?:click|dblclick|change|input|keydown|keyup|submit|contextmenu|mouse[a-z]+|focus|blur)=["'$]"""
)


def test_no_inline_event_handler_attributes() -> None:
    """Handlers are data-<event> JSON delegated by js/core/actions.js (arguments are data, never code)."""
    files = [STATIC / "index.html", *sorted((STATIC / "js").rglob("*.js"))]
    bad = []
    for f in files:
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if _INLINE.search(line):
                bad.append(f"{f.name}:{n}")
    assert not bad, f"inline handlers found, use data-<event>=tqAct([[fn, ...args]]): {bad}"


# Behavior-level checks (data-action targets, single SSE stream, status-checked mutations, log cap, fmtCpu)
# live in tests/test_js_app.py, which boots js/main.js under a DOM stub.


_STYLE_ATTR = re.compile(r"""[\s`'"]style=["'$]""")


def test_no_inline_style_attributes_and_csp_forbids_them() -> None:
    """Markup writes data-style (applied via CSSOM by js/util/inlinestyle.js), so style-src needs no 'unsafe-inline'."""
    from tqdaemon.web.handler import _UI_CSP

    files = [STATIC / "index.html", *sorted((STATIC / "js").rglob("*.js"))]
    bad = [
        f"{f.name}:{n}"
        for f in files
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
        if _STYLE_ATTR.search(line) and not line.lstrip().startswith("//")
    ]
    assert not bad, f"inline style attributes found, use data-style: {bad}"
    assert "unsafe-inline" not in _UI_CSP
    assert "createElement('style')" not in "".join(f.read_text(encoding="utf-8") for f in files)
