"""Saved views shareable as URLs: sort and hidden columns travel in the link and in saved filters."""

from __future__ import annotations

from pathlib import Path

from tests.test_js_app import run_js
from tests.test_js_smoke import EV

QUEUE_JS = (Path(__file__).resolve().parent.parent / "tqdaemon" / "static" / "js" / "views" / "queue.js").as_uri()


def test_url_carries_sort_and_hidden_columns_and_links_reopen_the_view():
    out = run_js(
        EV
        + """
const { g, doc, S } = await setup({ app: true, url: 'http://127.0.0.1:8765/?page=queue&sort=started&dir=desc&hide=description,bogus', routes: {} });
await g.flush();
"""
        + f"const {{ sortQueue }} = await import({QUEUE_JS!r});\n"
        + """
const r = {};
r.boot = { sort: { ...S.queueSort }, hidden: g.tqHiddenQueueCols(), cls: doc.getElementById('queue').classList.contains('qhide-description') };
r.parsed = g._readUiUrl('?sort=x-y&hide=');
// sorting and column changes rewrite the URL in place
sortQueue('priority');
r.afterSort = g.location.search;
g.tqSetQueueColumn('status', false);
r.afterCols = g.location.search;
// a saved view remembers sort + columns, its link reproduces them
const written = [];
g.navigator.clipboard.writeText = async t => { written.push(t); };
S.savedFilters = [{ id: 'v1', name: 'mine', status: 'failed', search: 'ml', project: 'p', sort: { field: 'started', dir: -1 }, hide: ['resources'] }];
await g.tqCopyViewLink('v1', null, { stopPropagation() {} });
await g.tqCopyViewLink('', null, null);
r.links = written;
g.tqApplySavedFilter('v1'); await g.flush();
r.applied = { sort: { ...S.queueSort }, hidden: g.tqHiddenQueueCols(), status: S.queueStatusFilter };
console.log('RESULT:' + JSON.stringify(r));
"""
    )
    assert out["boot"] == {"sort": {"field": "started", "dir": -1}, "hidden": ["description"], "cls": True}
    assert out["parsed"] == {"hide": []}  # malformed sort is ignored, empty hide means "show all"
    assert "sort=priority" in out["afterSort"] and "dir=desc" not in out["afterSort"]
    assert "hide=status%2Cdescription" in out["afterCols"] or "hide=description%2Cstatus" in out["afterCols"]
    saved, current = out["links"]
    assert saved.startswith("http://127.0.0.1:8765/?page=queue")
    for part in ("project=p", "status=failed", "q=ml", "sort=started", "dir=desc", "hide=resources"):
        assert part in saved
    assert "page=queue" in current and "sort=priority" in current
    assert out["applied"] == {"sort": {"field": "started", "dir": -1}, "hidden": ["resources"], "status": "failed"}


def test_saving_a_filter_stores_sort_and_columns():
    out = run_js(
        EV
        + """
const { g, doc, S } = await setup({ app: true, routes: {} });
await g.flush();
S.queueSort = { field: 'finished', dir: -1 };
g.tqSetHiddenQueueCols(['priority']);
const p = g.tqSaveCurrentFilter();
await g.flush();
doc.getElementById('tq-save-filter-name').value = 'by finish';
await doc.getElementById('gen-modal-footer').children[1].onclick();
await p;
const f = S.savedFilters[S.savedFilters.length - 1];
console.log('RESULT:' + JSON.stringify({ name: f.name, sort: f.sort, hide: f.hide }));
"""
    )
    assert out == {"name": "by finish", "sort": {"field": "finished", "dir": -1}, "hide": ["priority"]}
