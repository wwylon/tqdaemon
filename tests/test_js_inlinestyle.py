"""util/inlinestyle.js: data-style moves into el.style (CSSOM) without overriding what code already set."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

MOD = (Path(__file__).resolve().parent.parent / "tqdaemon" / "static" / "js" / "util" / "inlinestyle.js").as_uri()

SCRIPT = (
    f"import {{ applyDataStyles }} from {json.dumps(MOD)};\n"
    + r"""
function el(attr, preset = {}) {
  const props = { ...preset };
  const attrs = { 'data-style': attr };
  return {
    props, attrs,
    style: { getPropertyValue: p => props[p] || '', setProperty: (p, v, prio) => { props[p] = prio ? v + '!' : v; } },
    getAttribute: n => (n in attrs ? attrs[n] : null),
    removeAttribute: n => { delete attrs[n]; },
  };
}
const a = el('display:none; color: var(--muted) ;width:calc(100% - 4px);top:1px !important;bad;');
const b = el('display:none;font-size:11px', { display: 'block' });
const root = { querySelectorAll: () => [a, b] };
applyDataStyles(root);
console.log(JSON.stringify({ a: a.props, aAttr: a.attrs, b: b.props }));
"""
)


def test_apply_data_styles_parses_declarations_keeps_preset_and_drops_attribute():
    out = subprocess.run(
        ["node", "--input-type=module", "-e", SCRIPT], capture_output=True, text=True, timeout=60, check=True
    )
    r = json.loads(out.stdout.strip().splitlines()[-1])
    assert r["a"] == {"display": "none", "color": "var(--muted)", "width": "calc(100% - 4px)", "top": "1px!"}
    assert r["aAttr"] == {}
    assert r["b"] == {"display": "block", "font-size": "11px"}  # code set display first: it wins
