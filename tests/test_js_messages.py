"""Messages tab: rows are escaped, acknowledged ones lose the button, the nav badge counts open warnings."""

from __future__ import annotations

import json

from tests.test_js_app import run_js
from tests.test_js_smoke import EV

MESSAGES = [
    {
        "id": 7, "ts": "2026-11-17T10:00:00Z", "project": "p<b>", "severity": "warn", "kind": "spec.warning",
        "title": "<img src=x onerror=1>", "summary": "a & b", "count": 3, "channels": ["ui", "mcp"], "acked_at": None,
    },
    {
        "id": 8, "ts": "2026-11-17T10:00:00Z", "project": "p", "severity": "info", "kind": "task.failed",
        "title": "t", "summary": "", "count": 1, "channels": [], "acked_at": "2026-11-17T11:00:00Z",
    },
]  # fmt: skip


def test_messages_page_renders_escaped_rows_and_badge() -> None:
    body = f"""
const {{ g, doc }} = await setup({{ app: true, routes: {{ '/api/messages': {{ messages: {json.dumps(MESSAGES)} }} }} }});
await g.flush();
const r = {{}};
await g.loadMessages();
await g.flush();
const tb = doc.getElementById('messages-tbody');
r.html = tb.innerHTML;
const badge = doc.getElementById('nav-messages-badge');
r.badge = [badge.textContent, badge.hidden];
console.log('RESULT:' + JSON.stringify(r));
"""
    out = run_js(EV + body)
    html = out["html"]
    assert "<img" not in html and "&lt;img" in html and "p&lt;b&gt;" in html
    assert "×3" in html and "ui, mcp" in html
    assert html.count("tqAckMessage") == 1  # only the open message has the ack button
    assert out["badge"] == ["1", False]


def test_subscriptions_panel_renders_editable_rows_and_saves() -> None:
    cfg = {
        "ok": True, "project": "demo", "warnings": ["x <y>"],
        "channels": {
            "inbox": {"type": "dir", "defined_by": "messaging.yaml", "path": "D:/in/{project}", "exists": False,
                      "mask": ["advice", "project"], "min_severity": "warn"},
            "ui": {"type": "ui", "defined_by": "built-in", "mask": [], "min_severity": "info"},
        },
    }  # fmt: skip
    body = f"""
const {{ g, doc, S }} = await setup({{ app: true, routes: {{
  '/api/messages/config': {json.dumps(cfg)},
  '/api/messages': {{ messages: [] }},
  '/api/message-subscriptions': {{ ok: true }},
}} }});
await g.flush();
S.selectedProject = 'demo';
const r = {{}};
await g.loadSubscriptions();
await g.flush();
r.html = doc.getElementById('subs-body').innerHTML;
const feed = doc.getElementById('messages-feed');
r.feed = feed.href || (feed.attrs && feed.attrs.href) || '';
console.log('RESULT:' + JSON.stringify(r));
"""
    out = run_js(EV + body)
    html = out["html"]
    assert 'id="sub-mask-inbox"' in html and 'value="advice project"' in html
    assert "messages.noMailbox" in html and "x &lt;y&gt;" in html and "tqSaveSubscription" in html
    assert "project=demo" in out["feed"]
