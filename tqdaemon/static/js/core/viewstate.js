// @ts-check
// Filters that survive a page refresh. The address and localStorage hold the queue's project, status, search,
// tag, group and sort; this keeps the filters of the other pages, per browser tab (sessionStorage).
// Helpers are imported.
import { S } from './state.js';
import { _syncHistorySearchClear } from '../views/history.js';
import { _syncTasksSearchClear } from '../views/taskstats.js';
import { _updateSortTh } from '../util/labels.js';

const _KEY = 'tq_view_filters';
const _FIELDS = ['history-search', 'tasks-search', 'tl-hours', 'worker-select', 'usage-project-select',
  'messages-info', 'messages-all', 'deps-all-projects', 'deps-show-files'];
const _STATE = ['historyStatusFilter', 'historySort', 'globalWorkerFilter', 'dagFocus', 'usageDays', 'usageChartType', 'usageToggle'];

/** @returns {HTMLInputElement[]} */
function _inputs() {
  const own = _FIELDS.map(id => document.getElementById(id));
  return /** @type {HTMLInputElement[]} */ ([...own, ...document.querySelectorAll('.deps-status-cb')].filter(Boolean));
}

/** Remember the filters of every page (called when the page is left or hidden). */
export function tqSaveViewFilters() {
  const fields = {};
  _inputs().forEach(el => { fields[el.id] = el.getAttribute('type') === 'checkbox' ? el.checked : el.value; });
  const state = {};
  _STATE.forEach(k => { state[k] = S[k]; });
  const queue = { url: location.search, sort: S.queueSort, newFailed: S.queueNewFailedOnly, today: S.savedToday };
  try { sessionStorage.setItem(_KEY, JSON.stringify({ fields, state, queue })); } catch (_) { /* storage off or full */ }
}

/** Put them back before the first load. @param {boolean} urlHasSort the address names a queue sort, which wins */
export function tqRestoreViewFilters(urlHasSort) {
  let saved = null;
  try { saved = JSON.parse(sessionStorage.getItem(_KEY) || 'null'); } catch (_) { /* unreadable: start clean */ }
  if (!saved || !saved.fields || !saved.state) return;
  _inputs().forEach(el => {
    const v = saved.fields[el.id];
    if (typeof v === 'boolean') { el.checked = v; return; }
    if (typeof v !== 'string') return;
    el.value = v;
    if (v && el.tagName === 'SELECT' && el.value !== v) {  // its options load later: keep the choice until then
      const o = document.createElement('option');
      o.value = v;
      o.textContent = v;
      el.appendChild(o);
      el.value = v;
    }
  });
  _STATE.forEach(k => { if (saved.state[k] != null) S[k] = saved.state[k]; });
  const q = saved.queue || {};
  if (!urlHasSort && q.sort && q.sort.field) S.queueSort = q.sort;
  if (q.url === location.search) {  // the same view, not another link opened in this tab
    S.queueNewFailedOnly = !!q.newFailed;
    S.savedToday = !!q.today;
  }
  _syncHistorySearchClear();
  _syncTasksSearchClear();
  _updateSortTh('h', S.historySort.field, S.historySort.dir);
  document.querySelectorAll('#history-filter-bar .filter-chip').forEach(b => {
    b.classList.toggle('active', (b.getAttribute('data-click') || '').includes(`"setHistoryFilter","${S.historyStatusFilter}"`));
  });
  ['1d', '7d', '30d'].forEach(k => {
    const b = document.getElementById('usage-range-' + k);
    if (b) b.style.fontWeight = parseInt(k) === S.usageDays ? '700' : '400';
  });
  ['line', 'area', 'bar'].forEach(k => {
    const b = document.getElementById('usage-type-' + k);
    if (b) b.style.fontWeight = k === S.usageChartType ? '700' : '';
  });
}
