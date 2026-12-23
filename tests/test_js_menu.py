"""Menu: sections and their tabs, the old dashboard link, the first-run hint and the load of this computer."""

from __future__ import annotations

from tests.test_js_app import pytestmark, run_js  # noqa: F401 - skips without node


def test_section_tabs_follow_the_page_and_old_dashboard_links_open_the_queue():
    out = run_js("""
const { g, doc } = await setup({ app: true, url: 'http://localhost:8765/?page=dashboard' });
await g.flush();
const r = {};
const on = () => doc.querySelectorAll('#side-nav button').filter(b => b.classList.has('on')).map(b => b.getAttribute('data-nav') || b.getAttribute('data-nav-page'));
const tabs = () => doc.querySelectorAll('#page-tabs button').filter(b => !b.hidden).map(b => b.getAttribute('data-tab'));
r.boot = [(doc.querySelector('.page.active') || {}).id, on(), doc.getElementById('page-tabs').hidden];
g.tab('deps'); r.deps = [(doc.querySelector('.page.active') || {}).id, on(), tabs(), doc.getElementById('page-tabs').hidden];
g.tab('docs'); r.docs = [on(), tabs()];
g.jumpToStatus('failed'); r.jump = [on(), doc.getElementById('page-tabs').hidden];
console.log('RESULT:' + JSON.stringify(r));
""")
    assert out["boot"] == ["queue", ["queue"], True]
    assert out["deps"] == ["deps", ["timeline"], ["timeline", "deps", "groups", "schedule"], False]
    assert out["docs"] == [["more", "docs"], ["audit", "api", "docs"]]
    assert out["jump"] == [["queue"], True]


def test_side_load_counts_every_project_and_first_run_needs_an_empty_queue():
    out = run_js("""
const { g, S } = await setup({ app: true });
S.cfg = { max_running_tasks: 4 };
S.status = { system: { cpu_total_cores: 22, ram_total_gib: 64, ram_used_gib: 48 }, running: [] };
S.selectedProject = 'a';
g._scopeStatusPayload({ running: [{ project: 'a', resources: { cpu_cores: 8 } }, { project: 'b', resources: { cpu_cores: 2 } }] });
const r = { load: g.sideLoadModel().map(m => [m.key, m.used, m.total]) };
S.status.system.gpu_vram_total_gib = 6; r.gpu = g.sideLoadModel().length;
S.selectedProject = 'all'; S.selectedProjects = [];
S.queueStatusCounts = { completed: 3 }; r.used = g._isFirstRun();
S.queueStatusCounts = { completed: 0 }; r.fresh = g._isFirstRun();
S.queueStatusCounts = null; r.unknown = g._isFirstRun();
console.log('RESULT:' + JSON.stringify(r));
""")
    assert out["load"] == [["load.tasks", 2, 4], ["load.cpu", 10, 22], ["load.memory", 48, 64]]
    assert out["gpu"] == 4
    assert [out["used"], out["fresh"], out["unknown"]] == [False, True, False]


def test_filters_of_every_page_survive_a_refresh_and_a_link_sort_wins():
    out = run_js("""
const { g, S, doc } = await setup({ app: true });
const el = id => doc.getElementById(id);
el('history-search').value = 'abc'; el('tl-hours').value = '24'; el('deps-show-failed').checked = false;
S.historyStatusFilter = 'failed'; S.globalWorkerFilter = 'w1'; S.queueSort = { field: 'priority', dir: -1 }; S.queueNewFailedOnly = true;
g.tqSaveViewFilters();
const wipe = () => {
  el('history-search').value = ''; el('tl-hours').value = '1'; el('deps-show-failed').checked = true;
  S.historyStatusFilter = 'all'; S.globalWorkerFilter = ''; S.queueSort = { field: 'status', dir: 1 }; S.queueNewFailedOnly = false;
};
const read = () => [el('history-search').value, el('tl-hours').value, el('deps-show-failed').checked, S.historyStatusFilter,
  S.globalWorkerFilter, S.queueSort.field, S.queueNewFailedOnly];
const r = {};
wipe(); g.tqRestoreViewFilters(false); r.back = read();
wipe(); g.tqRestoreViewFilters(true); r.linkSort = S.queueSort.field;
wipe(); g.sessionStorage.setItem('tq_view_filters', '{broken'); g.tqRestoreViewFilters(false); r.broken = read();
console.log('RESULT:' + JSON.stringify(r));
""")
    assert out["back"] == ["abc", "24", False, "failed", "w1", "priority", True]
    assert out["linkSort"] == "status"
    assert out["broken"] == ["", "1", True, "all", "", "status", False]


def test_queue_sections_fold_stay_out_of_select_all_and_open_for_a_search():
    out = run_js("""
const { g, S, doc } = await setup({ app: true });
g.innerWidth = 1200; g.window.innerWidth = 1200;
const task = (id, status) => ({ project: 'p', task_id: id, status, resources: {}, tags: [] });
S.queue = [task('r1', 'running'), task('w1', 'queued'), task('w2', 'queued'), task('i1', 'interrupted')];
S.status = { running: [] }; S.queueTotal = 4; S.queueStatusCounts = { running: 1, queued: 2, interrupted: 1 };
S.queueSort = { field: 'status', dir: 1 }; S.queueStatusFilter = 'open'; S.queueSelection = new Set(['p\\0w1']);
const shown = () => S.queueExportRows.map(t => t.task_id);
const r = { groups: ['failed', 'interrupted', 'stopped', 'queued'].map(g.queueGroupOf), size0: g._pageSize() };
g.renderQueue(); r.open = shown();
g.tqToggleQueueGroup('waiting');
const html = doc.getElementById('queue-tbody').innerHTML;
r.folded = shown(); r.head = html.includes('aria-expanded="false"'); r.row = html.includes('w1');
r.selected = S.queueSelection.size; r.size1 = g._pageSize(); r.saved = g.localStorage.getItem('tq_queue_folded');
S.queueSearch = 'w'; g.renderQueue(); r.search = shown(); S.queueSearch = '';
S.queueStatusFilter = 'queued'; g.renderQueue(); r.picked = shown(); S.queueStatusFilter = 'open';
S.queueFolded = []; g.tqLoadQueueFolds(); r.loaded = S.queueFolded;
console.log('RESULT:' + JSON.stringify(r));
""")
    assert out["groups"] == ["failed", "interrupted", "interrupted", "waiting"]
    assert out["open"] == ["r1", "w1", "w2", "i1"] and out["folded"] == ["r1", "i1"]
    assert out["head"] is True and out["row"] is False and out["selected"] == 0
    assert out["size1"] == out["size0"] + 2  # folded tasks do not use up the page
    assert out["search"] == out["picked"] == out["open"]
    assert out["saved"] == '["waiting"]' and out["loaded"] == ["waiting"]


def test_history_request_carries_only_its_own_status():
    out = run_js("""
const { g, S } = await setup({ app: true });
const urls = []; const real = g.fetch;
g.fetch = (u, o) => { urls.push(String(u)); return real(u, o); };
S.queueStatusFilter = 'open'; S.historyStatusFilter = 'failed';
g.tab('history'); await g.flush(); await g.refresh(); await g.flush();
const h = urls.filter(u => u.includes('/api/dashboard') && u.includes('tab=history')).pop() || '';
console.log('RESULT:' + JSON.stringify({ status: new URLSearchParams(h.split('?')[1]).getAll('status') }));
""")
    assert out["status"] == ["failed"]
