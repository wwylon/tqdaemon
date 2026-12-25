// @ts-check
// Shareable UI URL state (page/project/status/q/group/tag/doc, queue sort and hidden columns), tab activation,
// and unified project selection.
// Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { inputValue } from '../util/format.js';
import { _updateTagChips } from '../components/filterbars.js';
import { QUEUE_OPTIONAL_COLS, tqHiddenQueueCols, tqSetHiddenQueueCols } from '../components/columns.js';
import { tqSyncStatusChips } from '../components/queuefilters.js';
import { _populateSetBar, _updateSetBulkBar } from '../components/setfilter.js';
import { tqCloseShortcuts, tqSyncHeaderMark } from '../components/shortcuts.js';
import { _showProjectRoot, _updateFreezeBtn } from '../components/taskactions.js';
import { tqBusy } from './loader.js';
import { tqSyncNav } from './nav.js';
import { _updatePageTitle, refresh } from './refresh.js';
import { loadDeps } from '../views/deps.js';
import { _activePageTab } from '../views/docs.js';
import { _updateGroupChips, loadGroups } from '../views/groups.js';
import { _resetQueueSearchForFilter, _syncQueueSearchClear } from '../views/queue.js';
import { loadTimeline } from '../views/timeline.js';

export const UI_TABS = ['queue','history','workers','groups','deps','resources','usage','steering','tasks','timeline','schedule','alerts','messages','audit','api','docs'];

export function _lsGet(k) {
  try { return localStorage.getItem(k); } catch (e) { return null; }
}

/** Parse shareable UI query params. page= is canonical; tab= is an older alias. */
export function _readUiUrl(search) {
  const sp = new URLSearchParams(
    search != null ? String(search).replace(/^\?/, '') : location.search
  );
  const out = {};
  const page = sp.get('page') || sp.get('tab');
  if (page === 'dashboard') out.tab = 'queue';  // merged into the queue page; old links keep working
  else if (page && UI_TABS.includes(page)) out.tab = page;
  const project = sp.get('project');
  if (project) out.project = project;
  const projects = sp.get('projects');
  if (projects) {
    out.projects = projects.split(',').map(s => s.trim()).filter(Boolean);
  }
  const status = sp.get('status');
  if (status) out.status = status;
  if (sp.has('q')) out.q = sp.get('q') || '';
  const group = sp.get('group');
  if (group) out.group = group;
  const set = sp.get('set');
  if (set) out.set = set;
  const tag = sp.get('tag');
  if (tag) out.tag = tag;
  const doc = sp.get('doc');
  if (doc) out.doc = doc;
  const section = sp.get('section');
  if (section) out.section = section;
  const sort = sp.get('sort');
  if (sort && /^[a-z_]{1,32}$/.test(sort)) out.sort = { field: sort, dir: sp.get('dir') === 'desc' ? -1 : 1 };
  if (sp.has('hide')) {
    out.hide = (sp.get('hide') || '').split(',').filter(k => QUEUE_OPTIONAL_COLS.some(c => c.key === k));
  }
  return out;
}

/** Query params of a queue view (saved filter or current state) - the shareable part of the URL. */
export function _queueViewParams(v) {
  const sp = new URLSearchParams();
  sp.set('page', v.tab || 'queue');
  if (v.project && v.project !== 'all') sp.set('project', v.project);
  if (v.status && v.status !== 'open') sp.set('status', v.status);  // open = the default view
  if (v.search) sp.set('q', v.search);
  if (v.sort && v.sort.field && !(v.sort.field === 'status' && v.sort.dir === 1)) {
    sp.set('sort', v.sort.field);
    if (v.sort.dir === -1) sp.set('dir', 'desc');
  }
  if (Array.isArray(v.hide) && v.hide.length) sp.set('hide', v.hide.join(','));
  return sp;
}

/** Absolute link that opens ``v`` (a saved view) or, without it, the current UI state. */
export function tqViewLink(v) {
  const sp = v ? _queueViewParams(v) : _buildUiSearchParams();
  return location.origin + location.pathname + '?' + sp.toString();
}

export function _mergedUiState() {
  const fromUrl = _readUiUrl();
  const lastTab = _lsGet('tq_last_tab');
  const tag = fromUrl.tag || _lsGet('tq_tag') || null;
  return {
    tab: fromUrl.tab || ((lastTab && UI_TABS.includes(lastTab)) ? lastTab : 'queue'),
    project: fromUrl.project || ((_lsGet('tq_project') && _lsGet('tq_project') !== 'all') ? _lsGet('tq_project') : 'all'),
    projects: Array.isArray(fromUrl.projects) ? fromUrl.projects : null,
    status: fromUrl.status || _lsGet('tq_queue_status') || 'open',
    active: _lsGet('tq_queue_active') === '1',
    q: Object.prototype.hasOwnProperty.call(fromUrl, 'q') ? fromUrl.q : '',
    group: fromUrl.group || null,
    set: fromUrl.set || null,
    tag: tag || null,
    doc: fromUrl.doc || _lsGet('tq_last_doc') || null,
    section: fromUrl.section || null,
    sort: fromUrl.sort || null,
    hide: fromUrl.hide || null,
  };
}

/** Build query string for the current UI. Always includes page=. */
export function _buildUiSearchParams() {
  const sp = new URLSearchParams();
  let tabName = _activePageTab();
  if (!tabName || !UI_TABS.includes(tabName)) tabName = 'queue';
  sp.set('page', tabName);
  if (Array.isArray(S.selectedProjects) && S.selectedProjects.length > 1) {
    sp.set('projects', S.selectedProjects.join(','));
  } else if (Array.isArray(S.selectedProjects) && S.selectedProjects.length === 1) {
    sp.set('project', S.selectedProjects[0]);
  } else if (S.selectedProject && S.selectedProject !== 'all') {
    sp.set('project', S.selectedProject);
  }
  if (S.queueStatusFilter && S.queueStatusFilter !== 'open') sp.set('status', S.queueStatusFilter);
  const q = (inputValue('queue-search') || '').trim();
  if (q) sp.set('q', q);
  if (S.groupFilter) sp.set('group', S.groupFilter);
  if (S.setFilter) sp.set('set', S.setFilter);
  if (S.tagFilter) sp.set('tag', S.tagFilter);
  if (tabName === 'docs' && S.docsCurrentId) sp.set('doc', S.docsCurrentId);
  if (tabName === 'docs' && S.docsSectionId) sp.set('section', S.docsSectionId);
  if (tabName === 'queue') {
    const view = _queueViewParams({ sort: S.queueSort, hide: tqHiddenQueueCols() });
    for (const k of ['sort', 'dir', 'hide']) if (view.has(k)) sp.set(k, view.get(k) || '');
  }
  return sp;
}

export function _syncUrl(opts) {
  opts = opts || {};
  if (S.applyingUrl) return;
  const next = _buildUiSearchParams().toString();
  const cur = location.search.replace(/^\?/, '');
  if (next === cur) return;
  const url = next ? ('?' + next) : location.pathname;
  if (opts.replace) history.replaceState({ tqUi: 1 }, '', url);
  else history.pushState({ tqUi: 1 }, '', url);
}

export function _activateTabFromUrl(name) {
  if (!UI_TABS.includes(name)) name = 'queue';
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  const page = document.getElementById(name);
  if (page) page.classList.add('active');
  tqSyncNav(name);
  try { localStorage.setItem('tq_last_tab', name); } catch (_) {}
  if (name !== 'queue') tqCloseShortcuts();
  tqSyncHeaderMark();
  return name;
}

/** Apply project, status, search, and related filters without fetching. */
export function _applyUiVars(state) {
  state = state || {};
  if (Array.isArray(state.projects) && state.projects.length) {
    S.selectedProjects = state.projects.slice();
    S.selectedProject = state.projects.length === 1 ? state.projects[0] : 'all';
  } else {
    const proj = (state.project && state.project !== 'all') ? state.project : 'all';
    S.selectedProject = proj;
    S.selectedProjects = proj === 'all' ? [] : [proj];
  }
  S.queueProjectFilter = S.selectedProject;
  if (state.active !== undefined) S.queueActiveOnly = !!state.active && S.selectedProject === 'all' && !(S.selectedProjects || []).length;
  _syncProjSelect();
  const multi = Array.isArray(S.selectedProjects) && S.selectedProjects.length > 1;
  const isSpecific = !multi && S.selectedProject !== 'all';
  const fb = document.getElementById('proj-freeze-btn');
  const sb = document.getElementById('proj-stopall-btn');
  const pb = document.getElementById('proj-pause-btn');
  if (pb) pb.style.display = isSpecific ? '' : 'none';
  if (fb) fb.style.display = isSpecific ? '' : 'none';
  const steerBtn = document.getElementById('proj-steer-btn');
  if (steerBtn) steerBtn.style.display = isSpecific ? '' : 'none';
  const lb = document.getElementById('proj-limits-btn');
  if (lb) lb.style.display = isSpecific ? '' : 'none';
  const ab = document.getElementById('proj-archive-btn');
  if (ab) ab.style.display = isSpecific ? '' : 'none';
  const rb = document.getElementById('proj-rename-btn');
  if (rb) rb.style.display = isSpecific ? '' : 'none';
  if (sb) sb.style.display = isSpecific ? '' : 'none';
  _updateFreezeBtn();
  _showProjectRoot(S.selectedProject);
  _syncProjBarChips();
  S.queueStatusFilter = state.status || 'open';
  S.savedToday = false;
  tqSyncStatusChips();
  S.groupFilter = state.group || null;
  S.setFilter = state.set || null;
  S.tagFilter = state.tag || null;
  if (S.tagFilter) {
    const tagBar = document.getElementById('queue-tag-bar');
    if (tagBar) tagBar.dataset.expanded = '1';
  }
  if (S.groupFilter) {
    const groupBar = document.getElementById('queue-group-bar');
    if (groupBar) groupBar.dataset.expanded = '1';
  }
  _updateTagChips();
  _populateSetBar();
  const inp = /** @type {HTMLInputElement | null} */ (document.getElementById('queue-search'));
  if (inp) inp.value = state.q != null ? state.q : '';
  _syncQueueSearchClear();
  S.docsCurrentId = state.doc || null;
  S.docsSectionId = state.section || null;
  // A link that names a sort / hidden columns sets them; one that does not keeps this browser's own.
  if (state.sort) S.queueSort = { field: state.sort.field, dir: state.sort.dir === -1 ? -1 : 1 };
  if (Array.isArray(state.hide)) tqSetHiddenQueueCols(state.hide);
  try { localStorage.setItem('tq_project', S.selectedProject); } catch (e) {}
  try { localStorage.setItem('tq_queue_status', S.queueStatusFilter); } catch (e) {}
  try { localStorage.setItem('tq_tag', S.tagFilter || ''); } catch (e) {}
  if (S.docsCurrentId) {
    try { localStorage.setItem('tq_last_doc', S.docsCurrentId); } catch (e) {}
  }
}

let _setProjectFetchResolvers = [];
export function setProject(val, opts) {
  opts = opts || {};
  const _newProject = val === '' ? 'all' : val;
  if (_newProject !== S.selectedProject && S.groupFilter && !opts.keepGroup) {
    S.groupFilter = null;
    _updateGroupChips();
  }
  S.selectedProject = _newProject;
  S.selectedProjects = _newProject === 'all' ? [] : [_newProject];
  if (!opts.keepActive) S.queueActiveOnly = false;
  if (!opts.keepActive) S.queueNewFailedOnly = false;
  S.queuePage = 0;
  S.historyPage = 0;
  if (!opts.keepSearch) _resetQueueSearchForFilter();
  _syncProjSelect();
  try { localStorage.setItem('tq_project', S.selectedProject); } catch(e) {}
  try { localStorage.setItem('tq_queue_active', S.queueActiveOnly ? '1' : '0'); } catch(e) {}
  const isSpecific = S.selectedProject !== 'all';
  const fb = document.getElementById('proj-freeze-btn');
  const sb = document.getElementById('proj-stopall-btn');
  const pb = document.getElementById('proj-pause-btn');
  if (pb) pb.style.display = isSpecific ? '' : 'none';
  if (fb) fb.style.display = isSpecific ? '' : 'none';
  const steerBtn = document.getElementById('proj-steer-btn');
  if (steerBtn) steerBtn.style.display = isSpecific ? '' : 'none';
  const lb = document.getElementById('proj-limits-btn');
  if (lb) lb.style.display = isSpecific ? '' : 'none';
  const ab = document.getElementById('proj-archive-btn');
  if (ab) ab.style.display = isSpecific ? '' : 'none';
  const rb = document.getElementById('proj-rename-btn');
  if (rb) rb.style.display = isSpecific ? '' : 'none';
  if (sb) sb.style.display = isSpecific ? '' : 'none';
  _updateFreezeBtn();
  _showProjectRoot(S.selectedProject);
  S.historyLimit = S.historyPageSize;
  if (S.status) _updatePageTitle(S.status);
  else _updatePageTitle({});
  const depsAllEl = /** @type {HTMLInputElement | null} */ (document.getElementById('deps-all-projects'));
  if (depsAllEl) depsAllEl.checked = (S.selectedProject === 'all');
  tqBusy(Promise.all([refresh(), loadDeps(), loadGroups()]));
  const _activePage = document.querySelector('.page.active');
  if (_activePage && _activePage.id === 'timeline') loadTimeline();
  _syncProjBarChips();
  _updateSetBulkBar();
  S.queueProjectFilter = S.selectedProject;
  const resolvers = _setProjectFetchResolvers.splice(0);
  resolvers.forEach(fn => fn());
  if (!S.applyingUrl) _syncUrl({ replace: false });
}

export function toggleProjectChip(name) {
  if (!name || name === 'all') return setProject('all');
  const cur = Array.isArray(S.selectedProjects) ? S.selectedProjects.slice() : [];
  const i = cur.indexOf(name);
  if (i >= 0) cur.splice(i, 1);
  else cur.push(name);
  S.selectedProjects = cur;
  S.selectedProject = cur.length === 1 ? cur[0] : 'all';
  S.queueActiveOnly = false;
  S.queueNewFailedOnly = false;
  S.queuePage = 0;
  S.historyPage = 0;
  if (S.groupFilter && cur.length !== 1) {
    S.groupFilter = null;
    _updateGroupChips();
  }
  _resetQueueSearchForFilter();
  _syncProjSelect();
  try { localStorage.setItem('tq_project', S.selectedProject); } catch (e) {}
  const multi = cur.length > 1;
  const isSpecific = !multi && S.selectedProject !== 'all';
  const fb = document.getElementById('proj-freeze-btn');
  const sb = document.getElementById('proj-stopall-btn');
  const pb = document.getElementById('proj-pause-btn');
  if (pb) pb.style.display = isSpecific ? '' : 'none';
  if (fb) fb.style.display = isSpecific ? '' : 'none';
  const steerBtn = document.getElementById('proj-steer-btn');
  if (steerBtn) steerBtn.style.display = isSpecific ? '' : 'none';
  const lb = document.getElementById('proj-limits-btn');
  if (lb) lb.style.display = isSpecific ? '' : 'none';
  const ab = document.getElementById('proj-archive-btn');
  if (ab) ab.style.display = isSpecific ? '' : 'none';
  const rb = document.getElementById('proj-rename-btn');
  if (rb) rb.style.display = isSpecific ? '' : 'none';
  if (sb) sb.style.display = isSpecific ? '' : 'none';
  _updateFreezeBtn();
  _showProjectRoot(S.selectedProject);
  S.historyLimit = S.historyPageSize;
  if (S.status) _updatePageTitle(S.status);
  else _updatePageTitle({});
  tqBusy(Promise.all([refresh(), loadDeps(), loadGroups()]));
  _syncProjBarChips();
  _updateSetBulkBar();
  S.queueProjectFilter = S.selectedProject;
  if (!S.applyingUrl) _syncUrl({ replace: false });
}

export function _syncProjBarChips() {
  const selected = new Set(
    (Array.isArray(S.selectedProjects) && S.selectedProjects.length)
      ? S.selectedProjects
      : (S.selectedProject && S.selectedProject !== 'all' ? [S.selectedProject] : [])
  );
  /** @type {NodeListOf<HTMLElement>} */ (document.querySelectorAll('#queue-proj-bar .filter-chip, #history-proj-bar .filter-chip, #groups-proj-bar .filter-chip')).forEach(b => {
    const on = b.dataset.queueView === 'active' || b.dataset.historyView === 'active' || b.dataset.groupsView === 'active'
      ? S.queueActiveOnly
      : (!S.queueActiveOnly && (
          (b.dataset.project === 'all' && selected.size === 0)
          || (b.dataset.project && selected.has(b.dataset.project))
        ));
    b.classList.toggle('active', on);
  });
}

export function _syncProjSelect() {
  const sel = /** @type {HTMLSelectElement | null} */ (document.getElementById('project-select'));
  if (!sel) return;
  if (Array.isArray(S.selectedProjects) && S.selectedProjects.length > 1) {
    sel.value = '';
    return;
  }
  if (!S.queueActiveOnly && S.selectedProject === 'all' && S.setFilter) {
    sel.value = 'set:' + S.setFilter;
    if (sel.value) return;
  }
  const want = S.queueActiveOnly ? 'active' : (S.selectedProject === 'all' ? '' : S.selectedProject);
  sel.value = want;
  if (want && sel.value !== want) {
    // Picked elsewhere while the queue's filters leave it out of the list: the choice stays visible.
    const o = document.createElement('option');
    o.value = want;
    o.textContent = want;
    sel.appendChild(o);
    sel.value = want;
  }
}

export function setProjectAndWait(project, opts) {
  setProject(project, opts);
  return new Promise(resolve => { S.refreshResolvers.push(resolve); });
}
