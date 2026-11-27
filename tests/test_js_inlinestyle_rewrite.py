"""Review of the CSP change: a rewritten data-style replaces the value an earlier data-style set."""

from __future__ import annotations

import json

from tests.test_js_modules import (
    JS,
    _run,
    pytestmark,  # noqa: F401
)


def test_rewritten_data_style_replaces_its_own_value_but_not_code_set_ones() -> None:
    mod = json.dumps((JS / "util" / "inlinestyle.js").as_uri())
    out = _run(f"""
const {{ applyDataStyles }} = await import({mod});
function el(attr) {{
  const props = {{}};
  let a = attr;
  return {{
    style: {{ getPropertyValue: p => props[p] || '', setProperty: (p, v) => {{ props[p] = v; }} }},
    getAttribute: n => (n === 'data-style' ? a : null), removeAttribute: () => {{ a = null; }},
    setAttr: v => {{ a = v; }}, props,
  }};
}}
const e = el('display:none');
applyDataStyles(e); e.setAttr('display:block'); applyDataStyles(e);
const c = el('display:none'); c.props.display = 'flex'; applyDataStyles(c);
const u = el('background:url(data:image/png;base64,AAA);color:red'); applyDataStyles(u);
console.log(JSON.stringify({{ e: e.props.display, c: c.props.display, bg: u.props.background, color: u.props.color }}));
""")
    assert out == {"e": "block", "c": "flex", "bg": "url(data:image/png;base64,AAA)", "color": "red"}
