// @ts-check
// Filter bars: header project/worker selects, queue/history project chips, tag chips and the broken-deps banner.
// Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { escHtml } from '../util/format.js';
import { showToast } from './modals.js';
import { _updateSetBulkBar, projectsInSetFilter, setProjectSet } from './setfilter.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';
import { setQueueActive } from '../core/nav.js';
import { refresh } from '../core/refresh.js';
import { _syncProjSelect, _syncUrl, setProject } from '../core/url.js';
import { _resetQueueSearchForFilter } from '../views/queue.js';

/** Tasks per project for the queue's other filters; null = not on the Queue page (or an older daemon): the full list. */
function _queueCounts() {
  const page = document.getElementById('queue');
  return S.queueProjectCounts && page && page.classList.contains('active') ? S.queueProjectCounts : null;
}

/** Projects with a task that matches the queue's filters; the chosen ones always stay. */
function _matchingProjects(projects) {
  const counts = _queueCounts();
  if (!counts || !S.queueNarrowed) return projects;
  const chosen = _selectedSet();
  return projects.filter(p => counts[p] > 0 || chosen.has(p));
}

/** " (53)" behind a project or a set (sum of its projects) on the Queue page. @param {string[]} projects */
function _countLabel(projects) {
  const counts = _queueCounts();
  return counts ? ` (${projects.reduce((n, p) => n + (counts[p] || 0), 0)})` : '';
}

let _queueProjectsKey = '';
let _projectSelectOpen = false;

/** Rebuild the project list and chips when the queue's filters (or the page) change what belongs in them. */
export function syncQueueProjects() {
  if (_projectSelectOpen || !Array.isArray(S.projects) || !S.projects.length) return;
  const counts = _queueCounts();
  const key = counts ? JSON.stringify([S.queueNarrowed, counts, [..._selectedSet()]]) : '';
  if (key === _queueProjectsKey) return;
  _queueProjectsKey = key;
  _populateProjectSelect(S.projects);
  _populateProjectChips(S.projects);
}

/** While the list is open it must not change under the pointer. @param {HTMLElement} sel */
function _watchProjectSelect(sel) {
  if (sel.dataset.watched) return;
  sel.dataset.watched = '1';
  // No rebuild here: the choice is read from the list right after (the refresh that follows rebuilds it).
  const closed = () => { _projectSelectOpen = false; };
  sel.addEventListener('mousedown', () => { _projectSelectOpen = true; });
  sel.addEventListener('change', closed);
  sel.addEventListener('blur', () => { closed(); syncQueueProjects(); });
  sel.addEventListener('keydown', e => { if (e.key === 'Escape' || e.key === 'Enter') closed(); });
}

export function _populateProjectSelect(projects) {
  const sel = document.getElementById('project-select');
  const list = Array.isArray(projects) ? projects : [];
  // D1: validate stored project still exists; reset silently if not.
  if (S.selectedProject !== 'all' && !list.includes(S.selectedProject)) {
    S.selectedProject = 'all';
    S.queueProjectFilter = 'all';
    try { localStorage.setItem('tq_project', 'all'); } catch(e) {}
    if (!S.applyingUrl) _syncUrl({ replace: true });
  }
  _watchProjectSelect(sel);
  sel.innerHTML = `<option value="">${i18n.t('filter.all')}</option>` +
    `<option value="active" data-i18n="filter.active">${i18n.t('filter.active')}</option>` +
    _groupedProjectOptionsHtml(_matchingProjects(list));
  _syncProjSelect();
}

/** Header picker: same set → project nesting as Settings → Limits (not a flat projects list). */
function _groupedProjectOptionsHtml(projects) {
  const flat = (S.projectSets && S.projectSets.flat) || {};
  const paths = Object.keys(flat).sort();
  const known = new Set(projects);
  const seen = new Set();

  if (!paths.length) {
    if (!projects.length) return '';
    return `<optgroup label="${escHtml(i18n.t('filter.projectsGroup'))}">` +
      projects.map(p => `<option value="${escHtml(p)}">${escHtml(p)}${_countLabel([p])}</option>`).join('') +
      '</optgroup>';
  }

  const opts = [];
  for (const p of paths) {
    const depth = p.split('/').length - 1;
    const name = p.split('/').pop();
    const members = (flat[p] && flat[p].subtree_projects) || [];
    if (_queueCounts() && S.queueNarrowed && S.setFilter !== p && !members.some(m => known.has(m))) continue;
    const label = _countLabel(members) || ` (${(flat[p] && flat[p].subtree_count) || 0})`;
    opts.push(`<option value="set:${escHtml(p)}">${'  '.repeat(depth)}▸ ${escHtml(name)}${label}</option>`);
    const direct = ((flat[p] && flat[p].direct_projects) || []).slice().sort();
    for (const proj of direct) {
      if (!known.has(proj)) continue;
      seen.add(proj);
      opts.push(`<option value="${escHtml(proj)}">${'  '.repeat(depth + 1)}• ${escHtml(proj)}${_countLabel([proj])}</option>`);
    }
  }

  // Projects whose set path is known but missing from flat.direct_projects.
  const map = (S.status && S.status.project_set_map) || S.projectSetMap || {};
  for (const proj of projects) {
    if (seen.has(proj)) continue;
    const sp = map[proj];
    if (!sp) continue;
    seen.add(proj);
    const depth = String(sp).split('/').length;
    opts.push(`<option value="${escHtml(proj)}">${'  '.repeat(depth)}• ${escHtml(proj)}${_countLabel([proj])}</option>`);
  }

  let html = `<optgroup label="${escHtml(i18n.t('filter.setsGroup'))}">${opts.join('')}</optgroup>`;

  const unsetApi = ((S.projectSets && S.projectSets.unset) || {}).projects;
  const unset = (Array.isArray(unsetApi) ? unsetApi.filter(p => known.has(p)) : [])
    .concat(projects.filter(p => !seen.has(p)));
  const unsetFinal = [...new Set(unset)].sort();
  if (unsetFinal.length) {
    html += `<optgroup label="${escHtml(i18n.t('limits.noSet'))}">`
      + `<option value="set:__unset__">${escHtml(i18n.t('setfilter.unsetCount', { n: _countLabel(unsetFinal).slice(2, -1) || unsetFinal.length }))}</option>`
      + unsetFinal.map(p => `<option value="${escHtml(p)}">${escHtml(p)}${_countLabel([p])}</option>`).join('')
      + '</optgroup>';
  }
  return html;
}

export function _populateWorkerSelect(workers) {
  const sel = /** @type {HTMLInputElement | null} */ (document.getElementById('worker-select'));
  if (!sel) return;
  const prev = sel.value;
  const ids = (Array.isArray(workers) ? workers : []).map(w => w.worker_id);
  if (prev && prev !== 'master' && !ids.includes(prev)) ids.push(prev);  // an active filter stays visible
  sel.innerHTML = `<option value="">${i18n.t('filter.all')}</option>` +
    `<option value="master"${prev === 'master' ? ' selected' : ''}>master</option>` +
    ids.map(id => `<option value="${escHtml(id)}"${id===prev?' selected':''}>${escHtml(id)}</option>`).join('');
}

export function onProjectChange() {
  // The header select also offers the "active" view, which is not a project.
  const v = /** @type {HTMLInputElement} */ (document.getElementById('project-select')).value;
  if (v === 'active') return setQueueActive();
  if (v.startsWith('set:')) {
    // A set node selects its whole subtree; the queue/project chips follow the set filter.
    setProject('all', { keepGroup: true });
    return setProjectSet(v.slice(4));
  }
  setProject(v || 'all');
  if (!v && S.setFilter) setProjectSet('');  // "all" means all projects, not "all in the set"
}

export function onWorkerChange() {
  S.globalWorkerFilter = /** @type {HTMLInputElement} */ (document.getElementById('worker-select')).value;
  // F-258: server-side ?worker= — reset pages and refetch.
  S.queuePage = 0;
  S.historyOffset = 0;
  S.historyPage = 0;
  refresh();
}

/** Projects of the queue bar: the picked set, tag and "mine" scope. */
function _visibleProjects(projects) {
  let out = projectsInSetFilter(projects);
  if (S.tagFilter && S.allTagProjects[S.tagFilter]) {
    const taggedSet = new Set(S.allTagProjects[S.tagFilter]);
    out = out.filter(p => taggedSet.has(p));
  }
  if (S.mineOnly && S.operator && Array.isArray(S.myProjects)) {
    const mine = new Set(S.myProjects);
    out = out.filter(p => mine.has(p));
  }
  return out;
}

export function _populateProjectChips(projects) {
  const visibleProjects = _visibleProjects(projects);
  const mineChip = (S.operator)
    ? `<button class="filter-chip${S.mineOnly ? ' active' : ''}" data-scope="mine" data-click="${tqAct([['tqSetMineScope', true]])}" data-i18n="filter.mine" data-i18n-title="filter.mineTitle" title="${escHtml(i18n.t('filter.mineTitle'))}">mine</button>` +
      `<button class="filter-chip${!S.mineOnly ? ' active' : ''}" data-scope="all" data-click="${tqAct([['tqSetMineScope', false]])}" data-i18n="filter.viewAll" data-i18n-title="filter.viewAllTitle" title="${escHtml(i18n.t('filter.viewAllTitle'))}">all ops</button>`
    : '';
  const selected = _selectedSet();
  const allActive = selected.size === 0 && !S.queueActiveOnly;
  const inMine = list => (S.mineOnly && S.operator && Array.isArray(S.myProjects))
    ? list.filter(p => S.myProjects.includes(p)) : list;
  const runProjects = inMine(projectsInSetFilter(projects));
  _projectBar('queue', _matchingProjects(visibleProjects), { mineChip, selected, allActive, states: true });
  _projectBar('history', runProjects, { mineChip, selected, allActive });
  _projectBar('groups', runProjects, { mineChip, selected, allActive });
  _chipKey = _collapsedKey(_matchingProjects(visibleProjects), selected);
  _updateSetBulkBar();
}

/** More projects than this: show the selected and the busy or failing ones, the rest behind "+N more". */
export const PROJ_CHIP_CAP = 12;
let _chipKey = '';

/** @param {string[]} projects @param {Set<string>} selected */
function _chipsToShow(projects, selected) {
  if (projects.length <= PROJ_CHIP_CAP || S.projBarExpanded) return projects;
  const states = (S.status && S.status.project_states) || {};
  const rank = p => (selected.has(p) ? -1 : ['failed', 'interrupted', 'running', 'waiting'].indexOf(states[p]));
  const wanted = projects.filter(p => selected.has(p) || rank(p) >= 0);
  const kept = new Set(wanted.slice().sort((x, y) => rank(x) - rank(y)).slice(0, PROJ_CHIP_CAP + 4));
  return wanted.filter(p => kept.has(p) || selected.has(p));
}

function _selectedSet() {
  return new Set(Array.isArray(S.selectedProjects) && S.selectedProjects.length
    ? S.selectedProjects
    : (S.selectedProject && S.selectedProject !== 'all' ? [S.selectedProject] : []));
}

function _collapsedKey(projects, selected) { return S.projBarExpanded ? '' : _chipsToShow(projects, selected).join('\n'); }

/** Project filter bar of one page (queue, history, groups). */
function _projectBar(view, projects, { mineChip, selected, allActive, states = false }) {
  const bar = document.getElementById(view + '-proj-bar');
  if (!bar) return;
  const shown = _chipsToShow(projects, selected);
  const hidden = projects.length - shown.length;
  const chip = p => {
    const froz = states && !!(S.cfg && S.cfg[`project_frozen_${p}`]);
    return `<button class="filter-chip${selected.has(p) ? ' active' : ''}${froz ? ' chip-frozen' : ''}${states ? _projStateClass(p) : ''}" data-project="${escHtml(p)}" data-click="${tqAct([['toggleProjectChip', String(p)]])}">${froz ? '❄ ' : ''}${escHtml(p)}${states ? _countLabel([p]) : ''}</button>`;
  };
  const more = hidden > 0 || (S.projBarExpanded && projects.length > PROJ_CHIP_CAP)
    ? `<button class="filter-chip chip-more" data-click="${tqAct([['tqToggleProjectBar']])}" aria-expanded="${S.projBarExpanded ? 'true' : 'false'}">${escHtml(hidden > 0 ? i18n.t('filter.moreProjects', { n: hidden }) : i18n.t('filter.fewerProjects'))}</button>` : '';
  const search = S.projBarExpanded && projects.length > PROJ_CHIP_CAP
    ? `<input type="search" class="proj-chip-search" data-input="${tqAct([['tqFilterProjectChips', TQ_THIS]])}" placeholder="${escHtml(i18n.t('filter.findProject'))}" aria-label="${escHtml(i18n.t('filter.findProject'))}">` : '';
  bar.innerHTML = `<span class="filter-label">${i18n.t('filter.labelProject')}</span>` + mineChip
    + `<button class="filter-chip${allActive ? ' active' : ''}" data-project="all" data-click="${tqAct([['setProject', 'all']])}">${i18n.t('filter.all')}</button>`
    + `<button class="filter-chip${S.queueActiveOnly ? ' active' : ''}" data-${view}-view="active" data-click="${tqAct([['setQueueActive']])}" title="${escHtml(i18n.t('filter.activeTitle'))}" data-i18n="filter.active" data-i18n-title="filter.activeTitle">${i18n.t('filter.active')}</button>`
    + search + shown.map(chip).join('') + more;
}

/** "+N more" / "Fewer": all project chips, with a search box. */
export function tqToggleProjectBar() {
  S.projBarExpanded = !S.projBarExpanded;
  _populateProjectChips(S.projects);
}

/** Search box of the expanded project bar: hide the chips that do not match. @param {HTMLInputElement} input */
export function tqFilterProjectChips(input) {
  const q = input.value.trim().toLowerCase();
  const bar = input.closest('.filter-bar');
  if (!bar) return;
  bar.querySelectorAll('[data-project]').forEach(el => {
    const p = el.getAttribute('data-project') || '';
    /** @type {HTMLElement} */ (el).hidden = !!q && p !== 'all' && !p.toLowerCase().includes(q);
  });
}

const _PROJECT_STATES = ['failed', 'interrupted', 'running', 'waiting', 'completed'];

/** Queue project chip colour = the project's worst live state (API ``project_states``). */
function _projStateClass(p) {
  const st = ((S.status && S.status.project_states) || {})[p];
  return _PROJECT_STATES.includes(st) ? ` chip-st chip-st-${st}` : '';
}

/** Re-colour existing chips on each status refresh without rebuilding the bar. */
export function _updateProjectChipStates() {
  const states = (S.status && S.status.project_states) || {};
  if (S.projects && S.projects.length > PROJ_CHIP_CAP && !S.projBarExpanded
      && _collapsedKey(_matchingProjects(_visibleProjects(S.projects)), _selectedSet()) !== _chipKey) {
    _populateProjectChips(S.projects);  // a project started, failed or recovered: the short list changes
    return;
  }
  document.querySelectorAll('#queue-proj-bar [data-project]').forEach(el => {
    const p = el.getAttribute('data-project');
    for (const st of _PROJECT_STATES) el.classList.remove('chip-st-' + st);
    const st = states[p];
    if (_PROJECT_STATES.includes(st)) el.classList.add('chip-st', 'chip-st-' + st);
    else el.classList.remove('chip-st');
  });
}

/** Groups/tags only make sense once a scope is picked (project, set or selection), not for "all". */
export function isAllProjectsScope() {
  return S.selectedProject === 'all' && !(Array.isArray(S.selectedProjects) && S.selectedProjects.length) && !S.setFilter;
}

export const TAG_CHIP_CAP = 60;

export function _updateTagChips() {
  const bar = document.getElementById('queue-tag-bar');
  if (!bar) return;
  if (isAllProjectsScope()) {
    S.tagFilter = null;  // a hidden filter must not keep narrowing the queue
    bar.style.display = 'none';
    return;
  }
  if (!S.allTags.length) { bar.style.display = 'none'; return; }
  const expanded = bar.dataset.expanded === '1';
  // A few thousand tasks can carry hundreds of tags: cap the chips (the active tag always stays visible).
  const shown = S.allTags.slice(0, TAG_CHIP_CAP);
  if (S.tagFilter && !shown.includes(S.tagFilter) && S.allTags.includes(S.tagFilter)) shown.push(S.tagFilter);
  const chips = shown.map(tag => {
    const active = S.tagFilter === tag;
    return `<button class="filter-chip${active ? ' active' : ''}" data-click="${tqAct([['toggleTagFilter', String(tag)]])}">${escHtml(tag)}</button>`;
  }).join('') + (S.allTags.length > shown.length
    ? `<span class="filter-label">${i18n.t('filter.tagsMore', {n: S.allTags.length - shown.length})}</span>` : '');
  bar.innerHTML = `<span class="filter-label" data-click="${tqAct([['_toggleTagBar']])}" data-style="cursor:pointer;user-select:none">${i18n.t('filter.tagsLabel', {arrow: expanded ? '▴' : '▾'})}</span>`
    + (expanded ? chips : '');
  bar.style.display = '';
}

export function _toggleTagBar() {
  const bar = document.getElementById('queue-tag-bar');
  if (!bar) return;
  bar.dataset.expanded = bar.dataset.expanded === '1' ? '0' : '1';
  _updateTagChips();
}

export function toggleTagFilter(tag) {
  S.tagFilter = (S.tagFilter === tag) ? null : tag;
  S.queuePage = 0;
  _resetQueueSearchForFilter();
  try { localStorage.setItem('tq_tag', S.tagFilter || ''); } catch(e) {}
  _updateTagChips();
  if (S.projects && S.projects.length) _populateProjectChips(S.projects);
  refresh();
  if (!S.applyingUrl) _syncUrl({ replace: false });
}





export function _updateBrokenDepsBanner() {
  const el = document.getElementById('broken-deps-banner');
  if (!el) return;
  const items = Array.isArray(S.brokenDeps) ? S.brokenDeps : [];
  const n = items.length;
  if (!n) {
    el.style.display = 'none';
    S.brokenDepsBannerDismissedCount = null;
    return;
  }
  if (S.brokenDepsBannerDismissedCount === n) {
    el.style.display = 'none';
    return;
  }
  const names = items.slice(0, 5).map(b => `${b.project}/${b.task_id}`).join(', ');
  const more = n > 5 ? i18n.t('banner.brokenDepsMore', {n: n - 5}) : '';
  el.innerHTML = `<span>${i18n.t('banner.brokenDeps', {n})} — ${escHtml(names)}${more ? ' ' + escHtml(more) : ''}</span>`
    + `<button type="button" class="action-btn tq-ml-auto" data-click="${tqAct([['dismissBrokenDepsBanner']])}">${i18n.t('banner.dismiss')}</button>`;
  el.style.display = 'flex';
  try {
    if (!sessionStorage.getItem('tq_broken_deps_toasted')) {
      sessionStorage.setItem('tq_broken_deps_toasted', '1');
      showToast(i18n.t('toast.brokenDeps', {n}), 'err');
    }
  } catch (e) {
    showToast(i18n.t('toast.brokenDeps', {n}), 'err');
  }
}

export function dismissBrokenDepsBanner() {
  S.brokenDepsBannerDismissedCount = Array.isArray(S.brokenDeps) ? S.brokenDeps.length : 0;
  const el = document.getElementById('broken-deps-banner');
  if (el) el.style.display = 'none';
}
