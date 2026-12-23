// @ts-check
// Queue toolbar: saved filters, status chips, row selection, bulk actions, retry-all and CSV/JSON export.
// Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { csvCell, downloadBlob } from '../util/download.js';
import { _isRestartStatus } from '../core/nav.js';
import { _pollJob, _postJson } from './cfgmodal.js';
import { _populateProjectChips, _updateTagChips } from './filterbars.js';
import { openConfirm, openModal, showToast } from './modals.js';
import { _populateSetBar } from './setfilter.js';
import { postWithOwnership } from './taskactions.js';
import { act as tqAct, EVENT as TQ_EVENT, THIS as TQ_THIS } from '../core/actions.js';
import { fetchJson as _fetchJson } from '../core/api.js';
import { refresh } from '../core/refresh.js';
import { _syncUrl, setProject, tqViewLink } from '../core/url.js';
import { tqHiddenQueueCols, tqSetHiddenQueueCols } from './columns.js';
import { renderNeedsYou } from './needsyou.js';
import { copyText } from '../util/clipboard.js';
import { escHtml } from '../util/format.js';
import { _updateGroupChips } from '../views/groups.js';
import { _queueSelKey, _resetQueueSearchForFilter, _syncQueueSearchClear } from '../views/queue.js';

// v3 queue: saved filters, bulk actions, export, retry-all, empty state
const _SAVED_FILTER_SEEDS = [
  { id: 'seed-failed-today', status: 'failed', search: '', project: 'all', today: true },
  { id: 'seed-running', status: 'running', search: '', project: 'all' },
  { id: 'seed-ci', status: 'all', search: 'ci', project: 'all' },
  { id: 'seed-ml', status: 'all', search: 'ml', project: 'all' },
];

export function tqPersistSavedFilters() {
  try { localStorage.setItem('tq_saved_filters', JSON.stringify(S.savedFilters)); } catch (e) {}
}
export function tqLoadSavedFilters() {
  try {
    const raw = localStorage.getItem('tq_saved_filters');
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) { S.savedFilters = parsed; return; }
    }
  } catch (e) {}
  S.savedFilters = _SAVED_FILTER_SEEDS.map(s => Object.assign({}, s));
  tqPersistSavedFilters();
}
export function tqFilterLabel(f) {
  if (f.id === 'seed-failed-today') return i18n.t('queue.presetFailedToday');
  if (f.id === 'seed-running') return i18n.t('queue.presetRunning');
  if (f.id === 'seed-ci') return i18n.t('queue.presetCi');
  if (f.id === 'seed-ml') return i18n.t('queue.presetMl');
  return f.name || f.id;
}
export function tqRenderSavedFilters() {
  const pop = document.getElementById('saved-filters-pop');
  if (!pop) return;
  const linkBtn = (id, title) => `<button type="button" class="sf-link" data-click="${tqAct([['tqCopyViewLink', id, TQ_THIS, TQ_EVENT]])}" title="${escHtml(title)}" aria-label="${escHtml(title)}">🔗</button>`;
  const current = `<div class="sf-item sf-current">
      <span class="sf-apply">${escHtml(i18n.t('queue.currentView'))}</span>${linkBtn('', i18n.t('queue.copyViewLink'))}
    </div>`;
  if (!S.savedFilters.length) {
    pop.innerHTML = current + `<div class="sf-empty">${escHtml(i18n.t('queue.savedEmpty'))}</div>`;
    return;
  }
  pop.innerHTML = current + S.savedFilters.map(f => {
    const tip = f.today ? ` title="${escHtml(i18n.t('queue.failedTodayNote'))}"` : '';
    return `<div class="sf-item"${tip}>
      <button type="button" class="sf-apply" data-click="${tqAct([['tqApplySavedFilter', String(f.id)]])}">${escHtml(tqFilterLabel(f))}</button>
      ${linkBtn(String(f.id), i18n.t('queue.copyViewLink'))}
      <button type="button" class="sf-del" data-click="${tqAct([['tqDeleteSavedFilter', String(f.id), TQ_EVENT]])}" title="${escHtml(i18n.t('queue.deleteFilter'))}">×</button>
    </div>`;
  }).join('');
}

/** Copy a shareable link: to saved view ``id``, or to the current view when ``id`` is empty. */
export async function tqCopyViewLink(id, btn, ev) {
  if (ev && ev.stopPropagation) ev.stopPropagation();
  const f = id ? S.savedFilters.find(x => x.id === id) : null;
  if (id && !f) return;
  const link = tqViewLink(f || undefined);
  try {
    await copyText(link);
    showToast(i18n.t('queue.linkCopied'), 'ok');
  } catch (_) {
    showToast(link, 'info');  // clipboard blocked (http, permissions): show it so it can be copied by hand
  }
}
export function tqToggleSavedFilters() {
  const pop = document.getElementById('saved-filters-pop');
  const btn = document.getElementById('saved-filters-btn');
  if (!pop || !btn) return;
  if (!pop.hidden) { pop.hidden = true; return; }
  tqRenderSavedFilters();
  const r = btn.getBoundingClientRect();
  pop.hidden = false;
  pop.style.position = 'fixed';
  pop.style.zIndex = '80';
  pop.style.top = (r.bottom + 4) + 'px';
  pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 240)) + 'px';
  pop.style.right = 'auto';
}
/** Statuses the default "open" view leaves out (server: ``status=open``). */
const NOT_OPEN = ['completed', 'disabled', 'cancelled'];
/** ``status=…`` for the queue API, or '' for no status filter. */
export function queueStatusParam() {
  const st = S.queueStatusFilter;
  if (!st || st === 'all' || (st === 'open' && S.openViewMissing)) return '';
  return `status=${encodeURIComponent(st)}`;
}
/** After an update the daemon can be older than this page until it restarts; it then answers status=open with nothing
 * although open tasks exist. True once when that is seen: load again without the filter (open tasks sort first). */
export function noteOpenViewMissing(queue) {
  if (S.openViewMissing || S.queueStatusFilter !== 'open' || !queue || queue.total !== 0) return false;
  const open = Object.entries(queue.status_counts || {}).some(([k, v]) => !NOT_OPEN.includes(k) && Number(v) > 0);
  if (open) S.openViewMissing = true;
  return open;
}
/** Everything but the status tabs (other statuses, sets, projects, tags, tools) opens behind one button. */
export function tqToggleMobFilters() {
  const page = document.getElementById('queue');
  const btn = document.getElementById('queue-filters-btn');
  if (!page) return;
  const open = page.classList.toggle('filters-open');
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}
export function tqSyncStatusChips() {
  const page = document.getElementById('queue');
  if (page) {
    page.classList.toggle('view-failed', S.queueStatusFilter === 'failed');
    page.classList.toggle('view-open', S.queueStatusFilter === 'open');
  }
  document.querySelectorAll('#queue-filter-bar .filter-chip').forEach(b => {
    b.classList.toggle('active', /** @type {HTMLElement} */ (b).dataset.status === S.queueStatusFilter);
  });
  document.querySelectorAll('#status-counts .sc').forEach(b => {
    b.classList.toggle('active', /** @type {HTMLElement} */ (b).dataset.status === S.queueStatusFilter);
  });
}
/** Show per-status task counts (current view, ignoring the status filter) on the status chips. */
export function tqSyncStatusChipCounts() {
  const counts = S.queueStatusCounts;
  document.querySelectorAll('#queue-filter-bar .filter-chip[data-status]').forEach(el => {
    const b = /** @type {HTMLElement} */ (el);
    if (!counts) { delete b.dataset.count; return; }
    const st = b.dataset.status || '';
    const n = st === 'all' || st === 'open'
      ? Object.entries(counts).reduce((a, [k, v]) => a + (st === 'open' && NOT_OPEN.includes(k) ? 0 : Number(v) || 0), 0)
      : (Number(counts[st]) || 0);
    b.dataset.count = String(n);
    b.classList.toggle('chip-zero', n === 0);
  });
}
export function tqApplySavedFilter(id) {
  const f = S.savedFilters.find(x => x.id === id);
  const pop = document.getElementById('saved-filters-pop');
  if (pop) pop.hidden = true;
  if (!f) return;
  S.savedToday = !!f.today;
  S.queueStatusFilter = f.status || 'all';
  S.forceQueueRender = true;
  S.queuePage = 0;
  try { localStorage.setItem('tq_queue_status', S.queueStatusFilter); } catch (e) {}
  const search = /** @type {HTMLInputElement | null} */ (document.getElementById('queue-search'));
  if (search) search.value = f.search || '';
  _syncQueueSearchClear();
  tqSyncStatusChips();
  if (f.sort && f.sort.field) S.queueSort = { field: f.sort.field, dir: f.sort.dir === -1 ? -1 : 1 };
  if (Array.isArray(f.hide)) tqSetHiddenQueueCols(f.hide);
  const proj = f.project || 'all';
  if (proj !== S.selectedProject) setProject(proj, { keepSearch: true });
  else refresh();
  if (!S.applyingUrl) _syncUrl({ replace: false });
}
export function tqDeleteSavedFilter(id, ev) {
  if (ev) ev.stopPropagation();
  S.savedFilters = S.savedFilters.filter(f => f.id !== id);
  tqPersistSavedFilters();
  tqRenderSavedFilters();
}
export async function tqSaveCurrentFilter() {
  const searchEl = /** @type {HTMLInputElement | null} */ (document.getElementById('queue-search'));
  const search = searchEl ? searchEl.value.trim() : '';
  const suggested = [S.queueStatusFilter, search, S.selectedProject].filter(Boolean).join(' · ');
  // F-285: modal prompt instead of window.prompt.
  const name = await new Promise((resolve) => {
    openModal({
      title: i18n.t('queue.saveFilterPrompt'),
      body: `<input id="tq-save-filter-name" type="text" value="${escHtml(suggested)}" data-style="width:100%">`,
      actions: [
        { label: i18n.t('btn.cancel') || 'Cancel', onClick: () => resolve(null) },
        { label: i18n.t('btn.save') || 'Save', primary: true, onClick: () => {
          const el = document.getElementById('tq-save-filter-name');
          resolve(el ? /** @type {HTMLInputElement} */ (el).value : suggested);
        } },
      ],
      onDismiss: () => resolve(null),
    });
  });
  if (!name || !String(name).trim()) return;
  S.savedFilters.push({
    id: 'f-' + Date.now(),
    name: String(name).trim(),
    status: S.queueStatusFilter,
    search: search,
    project: S.selectedProject,
    today: !!S.savedToday,
    sort: { field: S.queueSort.field, dir: S.queueSort.dir },
    hide: tqHiddenQueueCols(),
  });
  tqPersistSavedFilters();
  showToast(i18n.t('queue.filterSaved'), 'ok');
}
export function tqClearQueueFilter() {
  S.savedToday = false;
  S.queueStatusFilter = 'all';
  S.queueActiveOnly = false;
  S.queueNewFailedOnly = false;
  S.forceQueueRender = true;
  S.queuePage = 0;
  S.tagFilter = null;
  S.groupFilter = null;
  S.setFilter = null;
  try {
    localStorage.setItem('tq_queue_status', 'all');
    localStorage.setItem('tq_tag', '');
    localStorage.setItem('tq_queue_active', '0');
  } catch (e) {}
  _resetQueueSearchForFilter();
  tqSyncStatusChips();
  _updateTagChips();
  _updateGroupChips();
  _populateSetBar();
  if (!S.applyingUrl) _syncUrl({ replace: false });
  if (S.selectedProject !== 'all') {
    setProject('all');
  } else {
    _populateProjectChips(S.projects);
    tqRenderFilterSummary();
    refresh();
  }
}
/** Active filter chips + clear-all (project / active / mine / status / tag / group / search). */
export function tqRenderFilterSummary() {
  const el = document.getElementById('queue-filter-summary');
  if (!el) return;
  const chips = [];
  const add = (label, clearCall) => {
    chips.push(
      `<span class="fs-chip">${escHtml(label)}`
      + (clearCall
        ? ` <button type="button" class="cfg-btn" data-style="padding:0 4px;font-size:11px" data-click="${tqAct(clearCall)}" aria-label="${escHtml(i18n.t('queue.deleteFilter'))}">×</button>`
        : '')
      + `</span>`
    );
  };
  if (S.mineOnly && S.operator) add(i18n.t('filter.mine'), [['tqSetMineScope', false]]);
  if (S.queueActiveOnly) add(i18n.t('filter.active'), [['setProject', 'all']]);
  if (S.selectedProject && S.selectedProject !== 'all') {
    add((i18n.t('filter.labelProject')) + ' ' + S.selectedProject, [['setProject', 'all']]);
  }
  if (S.queueStatusFilter && S.queueStatusFilter !== 'all' && (S.queueStatusFilter !== 'open' || S.queueSearch)) {
    add((i18n.t('filter.labelStatus')) + ' ' + S.queueStatusFilter,
      [['setQueueFilter', 'all', null]]);
  }
  if (S.tagFilter) add('tag ' + S.tagFilter, [['toggleTagFilter', S.tagFilter]]);
  if (S.groupFilter) add('group ' + S.groupFilter, [['setGroupFilter', '']]);
  if (S.setFilter) add('set ' + S.setFilter, [['setProjectSet', '']]);
  const search = (/** @type {any} */ ((document.getElementById('queue-search') || {})).value || S.queueSearch || '').trim();
  if (search) add('“' + search + '”', [['clearQueueSearch']]);
  if (!chips.length) { el.hidden = true; el.innerHTML = ''; return; }
  el.hidden = false;
  el.innerHTML = chips.join('')
    + `<button type="button" class="cfg-btn fs-clear" data-click="${tqAct([['tqClearQueueFilter']])}">${escHtml(i18n.t('queue.clearAllFilters'))}</button>`;
}
export function tqSyncQueueChrome() {
  const btn = document.getElementById('retry-all-failed-btn');
  if (btn) {
    const restart = _isRestartStatus(S.queueStatusFilter);
    const show = (S.queueStatusFilter === 'failed' || restart) && S.queueTotal > 0;
    btn.style.display = show ? '' : 'none';
    btn.textContent = restart
      ? i18n.t('queue.restartAll', { n: S.queueTotal })
      : i18n.t('queue.retryAllFailed', { n: S.queueTotal });
    btn.title = (!restart && S.savedToday) ? i18n.t('queue.retryAllQueryHint') : '';
  }
  tqRenderBulkBar();
  tqRenderFilterSummary();
  tqSyncStatusChipCounts();
  renderNeedsYou();
}
export function tqSyncSelectAll(rows) {
  const all = /** @type {HTMLInputElement | null} */ (document.getElementById('q-select-all'));
  if (!all) return;
  const keys = (rows || []).map(t => _queueSelKey(t.project, t.task_id));
  const n = keys.filter(k => S.queueSelection.has(k)).length;
  all.checked = keys.length > 0 && n === keys.length;
  all.indeterminate = n > 0 && n < keys.length;
}
export function tqSetRowSelected(project, taskId, on) {
  const key = _queueSelKey(project, taskId);
  if (on) S.queueSelection.add(key);
  else S.queueSelection.delete(key);
  tqRenderBulkBar();
  tqSyncSelectAll(S.queueExportRows);
}
export function tqToggleSelectVisible(on) {
  (S.queueExportRows || []).forEach(t => {
    const key = _queueSelKey(t.project, t.task_id);
    if (on) S.queueSelection.add(key);
    else S.queueSelection.delete(key);
  });
  document.querySelectorAll('#queue .q-row-check').forEach(cb => { /** @type {HTMLInputElement} */ (cb).checked = !!on; });
  tqRenderBulkBar();
  tqSyncSelectAll(S.queueExportRows);
}
export function tqClearSelection() {
  S.queueSelection.clear();
  document.querySelectorAll('#queue .q-row-check').forEach(cb => { /** @type {HTMLInputElement} */ (cb).checked = false; });
  const all = /** @type {HTMLInputElement | null} */ (document.getElementById('q-select-all'));
  if (all) { all.checked = false; all.indeterminate = false; }
  tqRenderBulkBar();
}
export function tqRenderBulkBar() {
  const bar = document.getElementById('queue-bulk-bar');
  if (!bar) return;
  const n = S.queueSelection.size;
  if (!n) { bar.hidden = true; bar.innerHTML = ''; return; }
  bar.hidden = false;
  const dis = S.bulkBusy ? ' disabled' : '';
  // Offer the whole filtered result (all pages) once the visible page is selected.
  const more = S.queueTotal > n && S.queueTotal <= 5000
    ? `<button type="button" class="cfg-btn"${dis} data-click="${tqAct([['tqSelectAllMatching']])}">${escHtml(i18n.t('queue.selectAllMatching', {n: S.queueTotal}))}</button>` : '';
  bar.innerHTML = `<span class="bulk-count">${n}</span>${more}
    <button type="button" class="cfg-btn bulk-retry"${dis} data-click="${tqAct([['tqBulkAction', 'retry']])}">${escHtml(i18n.t('queue.bulkRetry', {n}))}</button>
    <button type="button" class="cfg-btn bulk-stop"${dis} data-click="${tqAct([['tqBulkAction', 'stop']])}">${escHtml(i18n.t('queue.bulkStop', {n}))}</button>
    <button type="button" class="cfg-btn"${dis} data-click="${tqAct([['tqBulkAction', 'requeue']])}">${escHtml(i18n.t('queue.bulkRequeue', {n}))}</button>
    <button type="button" class="cfg-btn" data-click="${tqAct([['tqClearSelection']])}">${escHtml(i18n.t('queue.bulkDeselect'))}</button>`;
}

/** Query string for the current Queue filters (project, status, search, tag, group). */
function _queueFilterQuery(limit) {
  const parts = [`limit=${limit}`, 'offset=0'];
  if (queueStatusParam()) parts.push(queueStatusParam());
  if (Array.isArray(S.selectedProjects) && S.selectedProjects.length > 1) {
    parts.push(`projects=${encodeURIComponent(S.selectedProjects.join(','))}`);
  } else if (Array.isArray(S.selectedProjects) && S.selectedProjects.length === 1) {
    parts.push(`project=${encodeURIComponent(S.selectedProjects[0])}`);
  } else if (S.selectedProject && S.selectedProject !== 'all') {
    parts.push(`project=${encodeURIComponent(S.selectedProject)}`);
  }
  const search = (/** @type {any} */ ((document.getElementById('queue-search') || {})).value || '').trim();
  if (search) parts.push(`search=${encodeURIComponent(search)}`);
  if (S.tagFilter) parts.push(`tag=${encodeURIComponent(S.tagFilter)}`);
  if (S.groupFilter) parts.push(`group=${encodeURIComponent(S.groupFilter)}`);
  if (S.setFilter) parts.push(`set=${encodeURIComponent(S.setFilter)}`);
  return parts.join('&');
}

/** Select every task matching the current filters, across pages (server query, max 5000). */
export async function tqSelectAllMatching() {
  if (S.bulkBusy) return;
  const q = await _fetchJson('/api/queue?' + _queueFilterQuery(5000), 20000, true);
  if (!q) { showToast(i18n.t('sse.error'), 'err'); return; }
  (q.tasks || []).forEach(t => S.queueSelection.add(_queueSelKey(t.project, t.task_id)));
  S.bulkRows = Object.fromEntries((q.tasks || []).map(t => [_queueSelKey(t.project, t.task_id), t.status]));
  tqRenderBulkBar();
}

/** Selected keys as "project/task_id" (selection keys are NUL-separated). */
function _selectedTaskIds() {
  return [...S.queueSelection].map(k => {
    const sep = k.indexOf('\0');
    return [k.slice(0, sep), k.slice(sep + 1), k];
  });
}

// One request per bulk action: /api/tasks/bulk (stop) or /api/tasks/retry-batch (retry/requeue),
// instead of one POST per selected task. Confirm dialog shows the affected count first.
export async function tqBulkAction(kind) {
  if (S.bulkBusy || !S.queueSelection.size) return;
  const n = S.queueSelection.size;
  const labels = {
    stop: i18n.t('queue.bulkStopConfirm', { n }) || `Stop ${n} selected tasks?`,
    retry: i18n.t('queue.bulkRetryConfirm', { n }) || `Retry ${n} selected tasks?`,
    requeue: i18n.t('queue.bulkRequeueConfirm', { n }) || `Re-queue ${n} selected tasks?`,
  };
  const msg = labels[kind] || i18n.t('queue.bulkApplyConfirm', { n });
  const confirmLabel = kind === 'stop'
    ? (i18n.t('btn.stop'))
    : (i18n.t('btn.retry'));
  openConfirm(msg, () => _tqBulkActionRun(kind), { confirmLabel });
}
async function _tqBulkActionRun(kind) {
  if (S.bulkBusy || !S.queueSelection.size) return;
  S.bulkBusy = true;
  tqRenderBulkBar();
  let ok = 0, failed = 0, skipped = 0;
  try {
    const sel = _selectedTaskIds();
    if (kind === 'stop') {
      const statusOf = key => {
        const row = (S.queue || []).find(t => _queueSelKey(t.project, t.task_id) === key);
        return row ? row.status : (S.bulkRows || {})[key];
      };
      const stoppable = sel.filter(([, , key]) => {
        const st = statusOf(key);
        return st === undefined || st === 'running' || st === 'queued';
      });
      skipped = sel.length - stoppable.length;
      if (stoppable.length) {
        const res = await _postJson('/api/tasks/bulk', { action: 'stop', tasks: stoppable.map(([p, t]) => `${p}/${t}`) });
        ok = (res.results || []).filter(r => r.ok).length;
        failed = (res.results || []).length - ok;
      }
    } else {
      // F-283: async job when >20 keys (same as archive); poll until done.
      const ids = sel.map(([p, t]) => `${p}/${t}`);
      const body = /** @type {Record<string, unknown>} */ ({ task_ids: ids });
      if (ids.length > 20) body.async = true;
      let res = await postWithOwnership('/api/tasks/retry-batch', body);
      if (res && res.job) {
        res = await _pollJob(res.job) || {};
      }
      ok = (res.requeued || []).length;
      skipped = (res.skipped || []).length;
    }
  } catch (e) {
    failed = S.queueSelection.size - ok - skipped;
    if (e && e.message && !failed) failed = 1;
  } finally {
    S.bulkBusy = false;
  }
  showToast(i18n.t('queue.bulkDone', { ok, failed, skipped }), failed ? 'err' : 'ok');
  if (kind !== 'stop') tqClearSelection();
  else tqRenderBulkBar();
  refresh();
}
export async function tqRetryAllFailed() {
  const st = S.queueStatusFilter;
  const restart = _isRestartStatus(st);
  if ((st !== 'failed' && !restart) || !S.queueTotal || S.bulkBusy) return;
  const total = S.queueTotal;
  const run = async () => {
    S.bulkBusy = true;
    const btn = /** @type {HTMLInputElement | null} */ (document.getElementById('retry-all-failed-btn'));
    if (btn) btn.disabled = true;
    try {
      const proj = S.selectedProject !== 'all' ? S.selectedProject : '';
      const parts = [`status=${encodeURIComponent(st)}`, `limit=${Math.min(total, 5000)}`, 'offset=0'];
      if (proj) parts.push(`project=${encodeURIComponent(proj)}`);
      const search = (/** @type {any} */ ((document.getElementById('queue-search') || {})).value || '').trim();
      if (search) parts.push(`search=${encodeURIComponent(search)}`);
      if (S.tagFilter) parts.push(`tag=${encodeURIComponent(S.tagFilter)}`);
      if (S.groupFilter) parts.push(`group=${encodeURIComponent(S.groupFilter)}`);
  if (S.setFilter) parts.push(`set=${encodeURIComponent(S.setFilter)}`);
      const q = await _fetchJson('/api/queue?' + parts.join('&'), 20000, true);
      if (!q) { showToast(i18n.t('sse.error'), 'err'); return; }
      const tasks = q.tasks || [];
      let ok = 0, failed = 0;
      if (tasks.length) {
        try {
          const ids = tasks.map(t => `${t.project}/${t.task_id}`);
          const body = /** @type {Record<string, unknown>} */ ({ task_ids: ids });
          if (ids.length > 20) body.async = true;
          let res = await postWithOwnership('/api/tasks/retry-batch', body);
          if (res && res.job) {
            res = await _pollJob(res.job) || {};
          }
          ok = (res.requeued || []).length;
          failed = tasks.length - ok - (res.skipped || []).length;
        } catch (e) { failed = tasks.length; }
      }
      showToast(
        restart
          ? i18n.t('queue.restartAllDone', { ok, failed })
          : i18n.t('queue.retryAllDone', { ok, failed }),
        failed ? 'err' : 'ok'
      );
      refresh();
    } finally {
      S.bulkBusy = false;
      if (btn) btn.disabled = false;
    }
  };
  if (total > 500) {
    openConfirm(
      restart
        ? i18n.t('queue.restartAllConfirm', { n: total })
        : i18n.t('queue.retryAllConfirm', { n: total }),
      run,
      { confirmLabel: restart ? i18n.t('btn.restart') : i18n.t('btn.retry') }
    );
  } else {
    run();
  }
}
export { csvCell as _csvCell };  // kept for existing importers / window shim
export function tqExportQueue(kind) {
  const rows = S.queueExportRows || [];
  const fields = ['project', 'task_id', 'status', 'priority', 'description', 'enqueued_at', 'started_at', 'finished_at', 'progress_pct'];
  let body, mime, ext;
  if (kind === 'json') {
    body = JSON.stringify(rows.map(t => {
      const o = {};
      fields.forEach(k => { o[k] = t[k] == null ? null : t[k]; });
      return o;
    }), null, 2);
    mime = 'application/json';
    ext = 'json';
  } else {
    body = fields.join(',') + '\n' + rows.map(t => fields.map(k => csvCell(t[k])).join(',')).join('\n');
    mime = 'text/csv';
    ext = 'csv';
  }
  downloadBlob(body, mime, 'queue.' + ext);
}
