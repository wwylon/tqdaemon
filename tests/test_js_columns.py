"""Behavior tests for components/columns.js (Queue column chooser)."""

from __future__ import annotations

from tests.test_js_app import run_js
from tests.test_js_smoke import EV


def test_hidden_columns_persist_and_toggle_queue_classes():
    out = run_js(
        EV
        + """
const { g, doc } = await setup({ app: true, routes: {} });
await g.flush();
g.tqSetQueueColumn('description', false);
g.tqSetQueueColumn('priority', false);
g.tqSetQueueColumn('priority', true);
const q = doc.getElementById('queue'); const classes = ['qhide-description', 'qhide-priority'].filter(c => q.classList.contains(c));
console.log('RESULT:' + JSON.stringify({ hidden: g.tqHiddenQueueCols(), classes, stored: g.localStorage.getItem('tq_queue_hidden_cols') }));
"""
    )
    assert out["hidden"] == ["description"]
    assert "qhide-description" in out["classes"] and "qhide-priority" not in out["classes"]
    assert out["stored"] == '["description"]'
