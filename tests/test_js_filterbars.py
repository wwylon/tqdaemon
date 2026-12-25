"""Behavior tests for components/filterbars.js (project/worker selects, project and tag chips, broken-deps banner)."""

from __future__ import annotations

from tests.test_js_app import run_js
from tests.test_js_smoke import EV

PRE = """
const { g, doc, S } = await setup({ app: true, routes: {} });
await g.flush();
const toasts = []; g.showToast = (m, k) => toasts.push([m, k]);
const r = {};
const $ = id => doc.getElementById(id) || doc.add(id);
"""


def _js(body: str) -> str:
    return EV + PRE + body + "\nconsole.log('RESULT:' + JSON.stringify(r));\n"


def test_project_select_resets_missing_project_and_worker_select_keeps_choice():
    out = run_js(
        _js("""
$('project-select'); $('worker-select');
g._syncProjSelect = () => { r.synced = true; };
const urls = []; g._syncUrl = o => urls.push(o);
S.selectedProject = 'gone'; S.queueProjectFilter = 'gone'; S.applyingUrl = false;
g._populateProjectSelect(['a<b', 'c']);
const html = $('project-select').innerHTML;
r.sel = [S.selectedProject, S.queueProjectFilter, g.localStorage.getItem('tq_project'), urls.slice(), html.includes('a&lt;b'), html.includes('filter.active')];
S.selectedProject = 'c'; urls.length = 0;
g._populateProjectSelect(['a<b', 'c']);
r.kept = [S.selectedProject, urls.length];
$('worker-select').value = 'w2';
g._populateWorkerSelect([{ worker_id: 'w1' }, { worker_id: 'w2' }]);
const wh = $('worker-select').innerHTML;
r.workers = [wh.includes('value="master"'), wh.includes('value="w2" selected'), wh.includes('value="w1">')];
g._populateWorkerSelect(null);
r.noWorkers = !$('worker-select').innerHTML.includes('w1');
""")
    )
    assert out["sel"] == ["all", "all", "all", [{"replace": True}], True, True]
    assert out["kept"] == ["c", 0] and out["synced"] is True
    assert out["workers"] == [True, True, True] and out["noWorkers"] is True


def test_project_select_nests_projects_under_sets_like_config_tree():
    out = run_js(
        _js("""
$('project-select');
g._syncProjSelect = () => {};
S.projectSets = {
  flat: {
    games: { direct_projects: [], subtree_projects: ['cardgame'], subtree_count: 1 },
    'games/card': { direct_projects: ['cardgame'], subtree_projects: ['cardgame'], subtree_count: 1 },
  },
  unset: { path: '__unset__', projects: ['solo'], subtree_count: 1 },
};
S.projectSetMap = { cardgame: 'games/card' };
g._populateProjectSelect(['cardgame', 'solo', 'a<b']);
const html = $('project-select').innerHTML;
r.hasSets = html.includes('filter.setsGroup') && html.includes('value="set:games"') && html.includes('value="set:games/card"');
r.nested = html.includes('value="cardgame"') && html.indexOf('set:games/card') < html.indexOf('value="cardgame"');
r.noFlatDup = (html.match(/value="cardgame"/g) || []).length === 1;
r.unset = html.includes('limits.noSet') && html.includes('value="set:__unset__"') && html.includes('value="solo"') && html.includes('a&lt;b');
S.projectSets = null; S.projectSetMap = {};
g._populateProjectSelect(['solo']);
r.flatFallback = $('project-select').innerHTML.includes('filter.projectsGroup') && $('project-select').innerHTML.includes('value="solo"');
""")
    )
    assert out["hasSets"] is True and out["nested"] is True and out["noFlatDup"] is True
    assert out["unset"] is True and out["flatFallback"] is True


def test_project_and_worker_change_handlers_dispatch():
    out = run_js(
        _js("""
const calls = [];
g.setQueueActive = () => calls.push('active'); g.setProject = p => calls.push('p:' + p);
g.renderQueue = () => calls.push('q'); g.renderHistory = () => calls.push('h'); g.renderGauges = () => calls.push('d');
$('project-select').value = 'active'; g.onProjectChange();
$('project-select').value = 'x'; g.onProjectChange();
$('project-select').value = ''; g.onProjectChange();
$('worker-select').value = 'w1'; g.onWorkerChange();
r.calls = calls; r.worker = S.globalWorkerFilter;
""")
    )
    # F-258: worker change resets pages and calls refresh() (not local render*).
    assert out["calls"] == ["active", "p:x", "p:all"] and out["worker"] == "w1"


def test_project_chips_filter_by_tag_mark_active_and_frozen():
    out = run_js(
        _js("""
$('queue-proj-bar'); $('history-proj-bar'); $('groups-proj-bar');
S.selectedProject = 'b'; S.queueActiveOnly = false; S.cfg = { project_frozen_b: true };
S.tagFilter = 'gpu'; S.allTagProjects = { gpu: ['b'] };
g._populateProjectChips(['a', 'b']);
const q = $('queue-proj-bar').innerHTML, h = $('history-proj-bar').innerHTML, gr = $('groups-proj-bar').innerHTML;
r.queue = [q.includes('data-project="a"'), q.includes('chip-frozen'), q.includes('❄ b'), q.includes('filter-chip active chip-frozen" data-project="b"')];
r.history = [h.includes('data-project="a"'), h.includes('chip-frozen'), h.includes('data-project="b"')];
r.groups = [gr.includes('data-project="a"'), gr.includes('chip-frozen'), gr.includes('data-project="b"'), gr.includes('data-groups-view="active"')];
S.tagFilter = null; S.queueActiveOnly = true; g._populateProjectChips(['a', 'b']);
r.activeOnly = [$('queue-proj-bar').innerHTML.includes('active" data-queue-view="active"'), $('queue-proj-bar').innerHTML.includes('data-project="a"')];
r.groupsActive = $('groups-proj-bar').innerHTML.includes('active" data-groups-view="active"');
""")
    )
    assert out["queue"] == [False, True, True, True]
    assert out["history"] == [True, False, True]
    assert out["groups"] == [True, False, True, True]
    assert out["activeOnly"] == [True, True]
    assert out["groupsActive"] is True


def test_tag_chips_toggle_and_filter_persist():
    out = run_js(
        _js("""
const bar = $('queue-tag-bar');
S.selectedProject = 'p';  // tags are hidden for "all" projects
S.allTags = [];
g._updateTagChips(); r.hidden = bar.style.display;
S.allTags = ['gpu', 'a<b'];
g._updateTagChips();
r.collapsed = [bar.style.display, bar.innerHTML.includes('filter-chip'), bar.innerHTML.includes('filter.tagsLabel'), bar.dataset.expanded];
g._toggleTagBar();
r.expanded = [bar.dataset.expanded, bar.innerHTML.includes('a&lt;b'), bar.innerHTML.includes('filter.tagsLabel')];
let refreshed = 0; g.refresh = () => { refreshed++; };
g._resetQueueSearchForFilter = () => {}; const urls = []; g._syncUrl = o => urls.push(o);
let chips = 0; g._populateProjectChips = () => { chips++; };
S.projects = ['p']; S.applyingUrl = false; S.queuePage = 4;
g.toggleTagFilter('gpu');
r.on = [S.tagFilter, S.queuePage, g.localStorage.getItem('tq_tag'), refreshed, urls.slice(), bar.innerHTML.includes('filter-chip active')];
g.toggleTagFilter('gpu');
r.off = [S.tagFilter, g.localStorage.getItem('tq_tag')];
""")
    )
    assert out["hidden"] == "none" and out["collapsed"][:3] == ["", False, True] and out["collapsed"][3] != "1"
    assert out["expanded"] == ["1", True, True]
    assert out["on"] == ["gpu", 0, "gpu", 1, [{"replace": False}], True]
    assert out["off"] == [None, ""]


def test_broken_deps_banner_lists_dismisses_and_toasts_once():
    out = run_js(
        _js("""
const el = $('broken-deps-banner');
g.sessionStorage.removeItem('tq_broken_deps_toasted');
S.brokenDeps = []; S.brokenDepsBannerDismissedCount = 3;
g._updateBrokenDepsBanner();
r.none = [el.style.display, S.brokenDepsBannerDismissedCount];
S.brokenDeps = Array.from({ length: 7 }, (_, i) => ({ project: 'p', task_id: 't' + i }));
g._updateBrokenDepsBanner();
r.shown = [el.style.display, el.innerHTML.includes('p/t0'), el.innerHTML.includes('p/t4'), !el.innerHTML.includes('p/t5'), el.innerHTML.includes('banner.brokenDepsMore'), toasts.slice()];
g._updateBrokenDepsBanner();
r.once = toasts.length;
g.dismissBrokenDepsBanner();
r.dismissed = [el.style.display, S.brokenDepsBannerDismissedCount];
el.style.display = 'flex'; g._updateBrokenDepsBanner();
r.stayHidden = el.style.display;
S.brokenDeps.push({ project: 'p', task_id: 'new' }); g._updateBrokenDepsBanner();
r.reshown = el.style.display;
""")
    )
    assert out["none"] == ["none", None]
    assert out["shown"][:5] == ["flex", True, True, True, True] and out["shown"][5] == [["toast.brokenDeps", "err"]]
    assert out["once"] == 1
    assert out["dismissed"] == ["none", 7] and out["stayHidden"] == "none" and out["reshown"] == "flex"


def test_project_list_follows_the_queue_filters():
    out = run_js(
        _js("""
const sel = $('project-select'), bar = $('queue-proj-bar'), page = $('queue');
page.classList.add('active');
S.projects = ['a', 'b', 'c', 'solo']; S.selectedProject = 'all'; S.selectedProjects = []; S.setFilter = null;
S.projectSets = { flat: {
  games: { direct_projects: ['a', 'b'], subtree_projects: ['a', 'b'], subtree_count: 2 },
  med: { direct_projects: ['c'], subtree_projects: ['c'], subtree_count: 1 },
}, unset: { projects: ['solo'] } };
const opts = () => (sel.innerHTML.match(/<option[^>]*>[^<]*/g) || []).map(x => x.replace(/.*>/, '').trim()).slice(2);
const chips = () => (bar.innerHTML.match(/data-project="(a|b|c|solo)"/g) || []).length;
S.queueProjectCounts = { a: 3, solo: 1 }; S.queueNarrowed = true; g.syncQueueProjects();
r.running = opts(); r.chips = chips();
S.selectedProjects = ['c']; S.selectedProject = 'c'; g.syncQueueProjects(); r.chosen = opts();
S.selectedProjects = []; S.selectedProject = 'all'; S.queueNarrowed = false; g.syncQueueProjects(); r.all = opts();
page.classList.remove('active'); g.syncQueueProjects(); r.otherPage = opts();
S.queueProjectCounts = null; page.classList.add('active'); g._populateProjectSelect(S.projects); r.oldDaemon = opts();
""")
    )
    assert out["running"] == ["▸ games (3)", "• a (3)", "setfilter.unsetCount", "solo (1)"] and out["chips"] == 2
    assert "• c (0)" in out["chosen"] and "• b (0)" not in out["chosen"]
    assert "• b (0)" in out["all"] and len(out["all"]) == 7
    assert out["otherPage"] == out["oldDaemon"] and "▸ games (2)" in out["otherPage"] and "• b" in out["otherPage"]
