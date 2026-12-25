// @ts-check
// Queue tab: task table, mobile cards, search, filters, pagination, row flash and dependency jumps.
// Helpers are imported; i18n is the page's classic script.
import { steerTag } from './steering.js';
import { S } from '../core/state.js';
import { debounceSearch } from '../util/search.js';
import { _isRestartStatus, _requeueLabel, _pageSize, tab } from '../core/nav.js';
import { projStyle } from '../util/projcolor.js';
import { etaText, escHtml, taskKey, qrowId, domIdPart, fmt, fmtShort, dur, isMobileLayout, onLayoutChange, progressHealthHtml } from '../util/format.js';
import { _taskCopyIconBtn, badge, friendlyErrorText, needsApproval, waitReasonHtml, res, _updateSortTh } from '../util/labels.js';
import { showToast } from '../components/modals.js';
import { _isFirstRun, _onboardHtml } from '../components/onboard.js';
import { idleText, silentAfterSec } from '../components/needsyou.js';
import { _gpuBadgeHtml, _preemptBadgeHtml, _logChipsHtml, _etaRemainingSec } from '../components/runmetrics.js';
import { _ansiToHtml } from '../components/runlogs.js';
import { tqSyncDrawerLive } from '../components/drawer.js';
import { tqRenderBulkBar, tqSyncQueueChrome, tqSyncSelectAll, tqSyncStatusChips } from '../components/queuefilters.js';
import { act as tqAct, THIS as TQ_THIS, EVENT as TQ_EVENT } from '../core/actions.js';
import { refresh } from '../core/refresh.js';
import { _syncUrl, setProject } from '../core/url.js';

const GROUP_OF = {
  running: 'running', queued: 'waiting', suspended: 'waiting', failed: 'failed', unknown: 'failed', interrupted: 'interrupted', stopped: 'interrupted',
};
/** Heading a task belongs under when the list is sorted by status. */
export function queueGroupOf(status) { return GROUP_OF[status] || 'finished'; }

function _groupTotal(group) {
  const counts = S.queueStatusCounts;
  if (!counts || S.queueSearch) return null;  // the counts ignore the search text
  const only = S.queueStatusFilter;
  if (only !== 'open' && only !== 'all') return Number(counts[only]) || 0;  // one status picked: its own count
  return Object.entries(counts).reduce((n, [st, v]) => n + (queueGroupOf(st) === group ? Number(v) || 0 : 0), 0);
}

const _FOLD_KEY = 'tq_queue_folded';
const _FOLD_EXTRA_MAX = 400;  // tasks of folded sections loaded on top of a page

/** Sections fold only in a list with several of them; a picked status or a search always shows its tasks. */
function _canFold() {
  return S.queueSort.field === 'status' && !S.queueSearch && ['open', 'all'].includes(S.queueStatusFilter);
}

function _isFolded(group) { return _canFold() && S.queueFolded.includes(group); }

/** Tasks in folded sections (the finished one is last in the list, so it never pushes others off the page). */
export function foldedTotal() {
  const n = S.queueFolded.reduce((sum, g) => sum + (_isFolded(g) && g !== 'finished' ? _groupTotal(g) || 0 : 0), 0);
  return Math.min(n, _FOLD_EXTRA_MAX);
}

export function tqLoadQueueFolds() {
  try {
    const v = JSON.parse(localStorage.getItem(_FOLD_KEY) || '[]');
    S.queueFolded = Array.isArray(v) ? v.filter(g => GROUP_ORDER.includes(g)) : [];
  } catch (_) { S.queueFolded = []; }
}

/** Fold or open one section; its tasks are unselected, so a bulk action never reaches tasks that do not show. */
export function tqToggleQueueGroup(group) {
  const fold = !S.queueFolded.includes(group);
  S.queueFolded = fold ? [...S.queueFolded, group] : S.queueFolded.filter(g => g !== group);
  try { localStorage.setItem(_FOLD_KEY, JSON.stringify(S.queueFolded)); } catch (_) { /* storage off */ }
  if (fold) S.queue.filter(t => queueGroupOf(t.status) === group).forEach(t => S.queueSelection.delete(_queueSelKey(t.project, t.task_id)));
  S.queuePage = 0;
  S.forceQueueRender = true;
  renderQueue();
  tqRenderBulkBar();
  /** @type {HTMLElement | null} */ (document.querySelector(`#queue .q-fold[data-group="${group}"]`))?.focus();
  refresh();
}

/** The wait reason most queued rows share: said once in the heading, left out of those rows. */
export function sharedWait(rows) {
  /** @type {Record<string, { n: number, task: any }>} */
  const seen = {};
  rows.forEach(t => {
    const text = t.status === 'queued' && !needsApproval(t) ? friendlyErrorText(t.last_error_code || '', t.block_reason || '') : '';
    if (text) seen[text] = { n: ((seen[text] || {}).n || 0) + 1, task: t };
  });
  const top = Object.entries(seen).sort((a, b) => b[1].n - a[1].n)[0];
  return top && top[1].n > 1 ? { text: top[0], task: top[1].task } : null;
}

const GROUP_ORDER = ['running', 'waiting', 'interrupted', 'failed', 'finished'];
/** Rows with each group together, interrupted and failed ones by project, whatever order the daemon sent (one older than this page sorts by status). */
export function inGroupOrder(rows, dir) {
  const at = t => GROUP_ORDER.indexOf(queueGroupOf(t.status)) * (dir < 0 ? -1 : 1);
  const project = t => (['interrupted', 'failed'].includes(queueGroupOf(t.status)) ? String(t.project) : '');
  const cmp = (a, b) => (a < b ? -1 : Number(a > b));
  return rows.map((t, i) => ({ t, i })).sort((a, b) => at(a.t) - at(b.t) || cmp(project(a.t), project(b.t)) || a.i - b.i).map(x => x.t);
}

/** The common "every slot is taken" wait in plain words; other reasons as the daemon wrote them. */
function _sharedText(text) {
  const m = /^max_running_tasks=(\d+) reached/.exec(text);
  return m ? i18n.t('queue.slotsFull', { n: m[1] }) : text;
}

/** Heading of one group: name, total and (for waiting tasks) the shared reason with its button. */
function _groupHeadHtml(group, shared, statusMap) {
  const total = _groupTotal(group);
  const why = group === 'waiting' && shared
    ? `<span class="q-group-why">${escHtml(_sharedText(shared.text))}${blockerActionHtml(shared.task, statusMap)}</span>` : '';
  const name = escHtml(i18n.t('queue.group.' + group));
  const open = !_isFolded(group);
  const title = _canFold()
    ? `<button type="button" class="q-fold" data-group="${group}" aria-expanded="${open}" data-click="${tqAct([['tqToggleQueueGroup', group]])}">${name}</button>` : name;
  return `<h2>${title}</h2>${total == null ? '' : `<span class="q-group-n">${total}</span>`}${why}`;
}

/** Full-width rows (headings, open logs) span the columns that show: a larger colspan adds empty columns. */
export function syncQueueColspans() {
  const ths = Array.from(document.querySelectorAll('#queue .table-responsive th'));
  let n = 0;
  try { n = ths.filter(th => getComputedStyle(th).display !== 'none').length; } catch (_) {}
  document.querySelectorAll('#queue-tbody :is(.q-group > td, .inline-log-wrap)').forEach(td => td.setAttribute('colspan', String(n || QUEUE_COLS)));
}

/** Rows (or cards) with a heading before each group; no headings when the list is sorted another way. */
function _withGroups(rows, shared, statusMap, build, wrap) {
  if (S.queueSort.field !== 'status') return rows.map(build).join('');
  let last = '';
  return inGroupOrder(rows, S.queueSort.dir).map(t => {
    const g = queueGroupOf(t.status);
    const head = g === last ? '' : wrap(_groupHeadHtml(g, shared, statusMap));
    last = g;
    return head + (_isFolded(g) ? '' : build(t));
  }).join('');
}

/** Must match queue table <th> count in index.html (incl. Started / Finished). */
export const QUEUE_COLS = 9;
export const QUEUE_FLASH_MS = 12000;

export function onQueueSearchInput() {
  S.queuePage = 0;
  _syncQueueSearchClear();
  debounceSearch('queue-search', 'queueSearchDebounce', 350, () => {
    refresh();
    _syncUrl({ replace: true });
  });
}

export function _syncQueueSearchClear() {
  const inp = /** @type {HTMLInputElement | null} */ (document.getElementById('queue-search'));
  const btn = document.getElementById('queue-search-clear');
  if (!btn) return;
  const has = !!(inp && inp.value);
  btn.hidden = !has;
}

export function _resetQueueSearchForFilter() {
  if (S.queueSearchDebounce) {
    clearTimeout(S.queueSearchDebounce);
    S.queueSearchDebounce = null;
  }
  const inp = /** @type {HTMLInputElement | null} */ (document.getElementById('queue-search'));
  if (inp) {
    inp.value = '';
    inp.classList.remove('tq-searching');
  }
  _syncQueueSearchClear();
}

export function clearQueueSearch() {
  const inp = /** @type {HTMLInputElement | null} */ (document.getElementById('queue-search'));
  if (!inp) return;
  if (!inp.value) {
    _syncQueueSearchClear();
    return;
  }
  inp.value = '';
  _syncQueueSearchClear();
  if (S.queueSearchDebounce) {
    clearTimeout(S.queueSearchDebounce);
    S.queueSearchDebounce = null;
  }
  inp.classList.remove('tq-searching');
  S.queuePage = 0;
  refresh();
  _syncUrl({ replace: true });
  inp.focus();
}

export function setQueueFilter(status, btn, opts) {
  S.queueStatusFilter = status;
  S.queueNewFailedOnly = !!(opts && opts.newFailed);
  S.savedToday = false;
  S.forceQueueRender = true;
  S.queuePage = 0;
  _resetQueueSearchForFilter();
  try { localStorage.setItem('tq_queue_status', status); } catch(e) {}
  tqSyncStatusChips();
  if (btn) btn.classList.add('active');
  refresh();
  if (!S.applyingUrl) _syncUrl({ replace: false });
}

export function setQueueProject(proj, btn) {
  S.queueProjectFilter = proj;
  S.queuePage = 0;
  S.historyPage = 0;
  S.historyLimit = S.historyPageSize;
  _resetQueueSearchForFilter();
  document.querySelectorAll('#queue-proj-bar .filter-chip').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  refresh();
}

export function sortQueue(field) {
  // Unscoped deps/order sorts refuse past ~2k tasks server-side — nudge to pick a project.
  if ((field === 'deps' || field === 'order')
      && (!S.selectedProject || S.selectedProject === 'all')
      && (S.queueTotal || 0) > 2000) {
    try {
      showToast(i18n.t('queue.heavySortNeedProject'), 'warn');
    } catch (_) {}
    return;
  }
  if (S.queueSort.field === field) S.queueSort.dir *= -1;
  else { S.queueSort.field = field; S.queueSort.dir = 1; }
  S.queuePage = 0;
  if (!S.applyingUrl) _syncUrl({ replace: true });
  refresh();
}

export function renderQueue() {
  // F-258: worker filter is applied server-side via ?worker= (refresh.js).
  let rows = [...S.queue];
  if (S.savedToday) {
    const start = new Date();
    start.setHours(0, 0, 0, 0);
    const end = start.getTime() + 86400000;
    rows = rows.filter(t => {
      const ms = Date.parse(t.finished_at || '');
      return !isNaN(ms) && ms >= start.getTime() && ms < end;
    });
  }
  S.queueExportRows = rows.filter(t => !_isFolded(queueGroupOf(t.status)));  // the tasks that show: select all, export

  const heading = document.getElementById('queue-all-tasks-heading');
  if (heading) {
    const pageStart = S.queuePage * _pageSize() + 1;
    const pageEnd = Math.min((S.queuePage + 1) * _pageSize(), S.queueTotal);
    heading.textContent = S.queueTotal <= _pageSize()
      ? i18n.t('queue.allTasksCount', {n: S.queueTotal})
      : i18n.t('queue.allTasksRange', {from: pageStart, to: pageEnd, total: S.queueTotal});
  }
  const todayNote = document.getElementById('queue-today-note');
  if (todayNote) {
    todayNote.hidden = !S.savedToday;
    todayNote.textContent = S.savedToday ? i18n.t('queue.failedTodayNote') : '';
  }
  tqSyncQueueChrome();

  _updateSortTh('q', S.queueSort.field, S.queueSort.dir);

  const tableWrap = /** @type {HTMLElement | null} */ (document.querySelector('#queue .table-responsive'));
  const emptyEl = document.getElementById('queue-empty');
  const onboardEl = document.getElementById('queue-onboard');
  const mobileCards = document.getElementById('queue-mobile-cards');
  if (!rows.length) {
    const headingEmpty = document.getElementById('queue-all-tasks-heading');
    if (headingEmpty) headingEmpty.textContent = i18n.t('queue.allTasksEmpty', {total: S.queueTotal});
    if (tableWrap) tableWrap.style.display = 'none';
    if (mobileCards) { mobileCards.innerHTML = ''; mobileCards.style.display = 'none'; }
    const first = _isFirstRun();
    if (emptyEl) emptyEl.hidden = first;
    if (onboardEl) { onboardEl.hidden = !first; onboardEl.innerHTML = first ? _onboardHtml() : ''; }
    const tbodyEmpty = /** @type {HTMLElement | null} */ (document.getElementById('queue-tbody'));
    if (tbodyEmpty) { tbodyEmpty.innerHTML = ''; /** @type {any} */ (tbodyEmpty)._rowsSig = null; }
    _renderQueuePagination();
    tqSyncSelectAll(rows);
    return;
  }
  if (tableWrap) tableWrap.style.display = '';
  if (mobileCards) mobileCards.style.display = '';
  if (emptyEl) emptyEl.hidden = true;
  if (onboardEl) onboardEl.hidden = true;

  const tbody = /** @type {HTMLElement | null} */ (document.getElementById('queue-tbody'));
  const statusMap = {};
  (S.queue || []).forEach(t => { statusMap[`${t.project}/${t.task_id}`] = t.status; });
  (S.status.running || []).forEach(r => { statusMap[taskKey(r.project, r.task_id)] = 'running'; });
  const liveMap = Object.fromEntries((S.status.running || []).map(r => [taskKey(r.project, r.task_id), r]));
  // Build only the layout CSS shows (table on desktop, cards on mobile).
  const mobile = isMobileLayout();
  // Identical markup => keep the existing rows (no teardown, keeps selection/scroll/focus).
  const grouped = S.queueSort.field === 'status';
  const shared = grouped ? sharedWait(rows) : null;
  const page = document.getElementById('queue');
  if (page) page.classList.toggle('grouped', grouped);
  const rowsHtml = mobile ? '' : _withGroups(rows, shared, statusMap, t => _buildQueueRow(t, statusMap, shared),
    head => `<tr class="q-group"><td colspan="${QUEUE_COLS}"><div>${head}</div></td></tr>`);
  if (/** @type {any} */ (tbody)._rowsSig !== rowsHtml || !tbody.firstChild) {
    tbody.innerHTML = '';
    if (rowsHtml) tbody.insertAdjacentHTML('beforeend', rowsHtml);
    /** @type {any} */ (tbody)._rowsSig = rowsHtml;
  }

  syncQueueColspans();

  // Mobile card view (liveMap carries running progress fields)
  if (mobileCards) {
    mobileCards.innerHTML = mobile
      ? _withGroups(rows, shared, statusMap, t => _buildQueueCard(t, liveMap, statusMap, shared), head => `<div class="q-group">${head}</div>`) : '';
  }

  // Do not overwrite S.prevQueueStr here — refresh() owns the identity key
  // (live fields stripped). Overwriting with raw S.queue forced perpetual rebuilds.
  _renderQueuePagination();
  _reapplyQueueFlash();
  tqSyncSelectAll(S.queueExportRows);
  tqSyncDrawerLive();
}

export function _renderQueuePagination() {
  const totalPages = Math.ceil(S.queueTotal / _pageSize());
  const html = totalPages <= 1 ? '' : (() => {
    const prev = S.queuePage > 0;
    const next = S.queuePage < totalPages - 1;
    const btnStyle = 'padding:4px 12px;border:1px solid var(--border);border-radius:4px;background:var(--bg3);color:var(--text);cursor:pointer;font-size:12px';
    const disStyle = 'padding:4px 12px;border:1px solid var(--border);border-radius:4px;background:var(--bg2);color:var(--muted);font-size:12px;cursor:default';
    const pageNums = [];
    let last = -1;
    const w = 3;
    for (let p = 0; p < totalPages; p++) {
      if (p === 0 || p === totalPages - 1 || (p >= S.queuePage - w && p <= S.queuePage + w)) {
        pageNums.push(p);
      }
    }
    const items = [];
    for (const p of pageNums) {
      if (last >= 0 && p > last + 1) items.push('…');
      const active = p === S.queuePage;
      items.push(`<button data-style="${active ? btnStyle + ';background:var(--accent);color:#fff;font-weight:700;border-color:var(--accent)' : btnStyle}" data-click="${tqAct([['goQueuePage', p]])}">${p + 1}</button>`);
      last = p;
    }
    return `<div data-style="display:flex;align-items:center;gap:6px;padding:8px 12px;font-size:12px;flex-wrap:wrap">
      <button data-style="${prev ? btnStyle : disStyle}" ${prev ? `data-click="${tqAct([['goQueuePage', S.queuePage - 1]])}"` : 'disabled'}>${i18n.t('queue.prev')}</button>
      <span class="mob-pag-pages" data-style="display:contents">${items.join('')}</span>
      <button data-style="${next ? btnStyle : disStyle}" ${next ? `data-click="${tqAct([['goQueuePage', S.queuePage + 1]])}"` : 'disabled'}>${i18n.t('queue.next')}</button>
      <span data-style="color:var(--muted);margin-left:4px">${S.queuePage + 1} / ${totalPages} · ${S.queueTotal}</span>
    </div>`;
  })();
  document.querySelectorAll('.queue-pagination-ctrl').forEach(el => { el.innerHTML = html; });
}

export function goQueuePage(p) {
  S.queuePage = p;
  refresh();
  const el = document.getElementById('queue-tbody');
  if (el) el.closest('.card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function _approveBtnHtml(t) {
  return `<button class="action-btn blue" data-click="${tqAct([['approveTask', TQ_THIS, String(t.project), String(t.task_id)]])}">${i18n.t('btn.approve')}</button>`;
}

/** Force button, or a disabled "Starting…" one while a confirmed Force waits for admission. */
export function _forceBtnHtml(t) {
  if (S.forceStarting && S.forceStarting[t.project + '/' + t.task_id]) {
    return `<button class="action-btn blue" disabled aria-busy="true"><span class="tq-spin" aria-hidden="true"></span> ${i18n.t('btn.starting')}</button>`;
  }
  return `<button class="action-btn blue" data-click="${tqAct([['forceTask', TQ_THIS, String(t.project), String(t.task_id)]])}">${i18n.t('btn.force')}</button>`;
}

/** Resolve dep statuses/counts for a task. statusMap is optional (drawer may pass {}). */
export function _depMeta(t, statusMap) {
  const depsAll = Array.isArray(t.depends_on) ? t.depends_on : [];
  const depsAny = Array.isArray(t.depends_on_any) ? t.depends_on_any : [];
  const deps = depsAll.length ? depsAll : depsAny;
  const missingSet = new Set(Array.isArray(t.missing_deps) ? t.missing_deps : []);
  // Server-resolved status first: the loaded queue page does not hold deps that sit on other pages.
  const depSt = t.dep_status || {};
  const map = statusMap || {};
  const stOf = d => depSt[d] || map[`${t.project}/${d}`] || map[d] || '';
  const deadish = st => ['failed', 'stopped', 'interrupted', 'disabled', 'cancelled'].includes(st);
  const okCount = deps.filter(d => stOf(d) === 'completed').length;
  const deadCount = deps.filter(d => missingSet.has(d) || deadish(stOf(d))).length;
  // F-182/F-183: unmet = not completed. For depends_on_any alone, once any peer
  // completed the gate is satisfied — treat as no unmet waiters.
  let unmet = [];
  if (depsAny.length && !depsAll.length) {
    if (!depsAny.some(d => stOf(d) === 'completed')) {
      unmet = depsAny.filter(d => stOf(d) !== 'completed');
    }
  } else {
    unmet = depsAll.filter(d => stOf(d) !== 'completed');
  }
  unmet.sort((a, b) => {
    const da = missingSet.has(a) || deadish(stOf(a));
    const db = missingSet.has(b) || deadish(stOf(b));
    return (db ? 1 : 0) - (da ? 1 : 0);
  });
  const countLabel = !deps.length ? '' : (deadCount
    ? i18n.t('task.depsCountDead', {ok: okCount, dead: deadCount, total: deps.length})
    : i18n.t('task.depsCount', {met: okCount, total: deps.length}));
  return { deps, missingSet, stOf, okCount, deadCount, countLabel, unmet };
}

/** Clickable status chips for every dependency (Details drawer). */
export function _depTagsHtml(t, statusMap) {
  const { deps, missingSet, stOf } = _depMeta(t, statusMap);
  if (!deps.length) return '';
  return deps.map(d => {
    const upStatus = stOf(d);
    let cls = 'dep-tag wait';
    let tip = upStatus || 'pending';
    if (missingSet.has(d)) {
      cls = 'dep-tag dead';
      tip = i18n.t('queue.depBroken');
    } else if (upStatus === 'completed') {
      cls = 'dep-tag ok';
      tip = 'completed';
    } else if (['failed', 'stopped', 'interrupted', 'disabled'].includes(upStatus)) {
      cls = 'dep-tag dead';
      tip = i18n.t('queue.depDead', {status: upStatus});
    } else if (upStatus) {
      cls = 'dep-tag wait';
      tip = upStatus;
    }
    return `<button type="button" class="${cls}" title="${i18n.t('queue.goToDep', {tip})}" data-click="${tqAct([['gotoQueueDep', String(t.project), String(d)]])}">${escHtml(d)}</button>`;
  }).join('');
}

/** A button next to a wait reason when there is something to do about it: drop a dead dependency,
 * open the limit that blocks, or show what holds the GPU memory. */
export function blockerActionHtml(t, statusMap) {
  if (t.status !== 'queued') return '';
  const reason = String(t.block_reason || '');
  const btn = (calls, key) => ` <button type="button" class="cfg-btn blocker-action" data-click="${tqAct(calls)}" data-click-stop>${escHtml(i18n.t(key))}</button>`;
  const { deps, missingSet, stOf } = _depMeta(t, statusMap);
  const dead = deps.filter(d => missingSet.has(d) || ['disabled', 'cancelled'].includes(stOf(d)));
  const all = new Set((t.depends_on || []).map(String));
  const drop = dead.filter(d => all.has(d));
  if (drop.length) return btn([['tqDropDeps', String(t.project), String(t.task_id), drop]], 'blocker.dropDep');
  if (/ reached \(/.test(reason)) {
    const set = reason.match(/^set (\S+) /);
    return btn([['openCfg', /^project /.test(reason) ? 'project:' + t.project : (set ? set[1] : 'all')]], 'blocker.openLimit');
  }
  if (/VRAM|GPU: no device/.test(reason)) return btn([['tqShowVramHolders']], 'blocker.vramHolders');
  return '';
}

/** Resources tab, at the list of programs that hold GPU memory. */
export function tqShowVramHolders() {
  const nav = document.querySelector('nav button[data-tab="resources"]');
  if (nav) tab('resources', nav);
  const hw = document.getElementById('hw-card');
  if (hw) hw.scrollIntoView({ block: 'start' });
}

/** Queue row/card: count + up to 3 unmet dep names (F-182); full chips in Details. */
export function _queueDepHtml(t, statusMap) {
  const { deps, countLabel, unmet, missingSet, stOf } = _depMeta(t, statusMap);
  if (!deps.length) return '';
  const show = (unmet || []).slice(0, 3);
  const more = (unmet || []).length > 3;
  const chips = show.map(d => {
    const dead = missingSet.has(d) || ['failed', 'stopped', 'interrupted', 'disabled', 'cancelled'].includes(stOf(d));
    const cls = dead ? 'dep-tag dead' : 'dep-tag wait';
    const tip = dead ? (missingSet.has(d) ? 'missing' : stOf(d)) : (stOf(d) || 'waiting');
    return `<button type="button" class="${cls}" data-style="max-width:7rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:middle"
      title="${escHtml(tip)} — ${escHtml(d)}" data-click="${tqAct([['gotoQueueDep', String(t.project), String(d)]])}">${escHtml(d)}</button>`;
  }).join(' ');
  const moreBit = more ? ` <span class="dep-more" title="${escHtml(i18n.t('task.depsMore'))}">…</span>` : '';
  const forecast = (t.forecast_order != null)
    ? ` <span class="dep-count" title="${escHtml(i18n.t('queue.forecastOrderTitle'))}">#${escHtml(String(t.forecast_order))}</span>`
    : '';
  return `<div class="dep-line"><span class="dep-count">${countLabel}</span>${forecast}${chips ? ' ' + chips : ''}${moreBit}</div>`;
}

export function _queueSelKey(project, taskId) { return project + '\0' + taskId; }

export function _queueCheckHtml(t) {
  const on = S.queueSelection.has(_queueSelKey(t.project, t.task_id)) ? ' checked' : '';
  return `<input type="checkbox" class="q-row-check" data-project="${escHtml(t.project)}" data-task="${escHtml(t.task_id)}"${on} data-click="${tqAct([])}" data-click-stop>`;
}

/** Buttons of a row or card: what one does with a task in this state. The rest is in the details panel. */
export function _queueActions(t) {
  const acts = [];
  const p = String(t.project), id = String(t.task_id);
  if (t.status === 'queued') acts.push(needsApproval(t) ? _approveBtnHtml(t) : _forceBtnHtml(t));
  if (t.status === 'running' || t.status === 'queued') {
    acts.push(`<button class="action-btn q-stop" data-click="${tqAct([['stopTask', TQ_THIS, p, id]])}">${i18n.t('btn.stop')}</button>`);
  }
  if (_isRestartStatus(t.status) || ['failed', 'completed'].includes(t.status)) {
    const label = _requeueLabel(t.status);
    acts.push(`<button class="action-btn" title="${label}" id="retry-btn-${domIdPart(t.project)}-${domIdPart(t.task_id)}" data-click="${tqAct([['retryTaskNew', p, id, TQ_THIS]])}">${label}</button>`);
  }
  if (t.status === 'completed') {
    acts.push(t.processed_at
      ? `<span class="tq-xs-muted" title="${escHtml(i18n.t('queue.processedAt', { when: fmt(t.processed_at) }))}">${i18n.t('status.processed')}</span>`
      : `<button class="action-btn" title="${i18n.t('queue.markProcessedTitle')}" data-click="${tqAct([['markProcessed', TQ_THIS, p, id]])}">${i18n.t('btn.markDone')}</button>`);
  }
  if (t.status === 'disabled') {
    acts.push(`<button class="action-btn green" data-click="${tqAct([['enableTask', p, id, TQ_THIS]])}">${i18n.t('btn.enable')}</button>`);
  }
  return acts;
}

/** Task name as the button that opens the details panel. */
function _openBtnHtml(t) {
  return `<button type="button" class="task-id-mono task-open" data-click="${tqAct([['tqOpenDrawer', String(t.project), String(t.task_id)]])}" data-click-stop>${escHtml(t.task_id)}</button>`;
}

function _isOpenInDrawer(t) {
  return !!S.drawerTask && S.drawerTask.project === t.project && S.drawerTask.task_id === t.task_id;
}

/** Wait reason and its button, unless the group heading already says it. */
function _whyHtml(t, statusMap, shared) {
  if (shared && t.status === 'queued' && friendlyErrorText(t.last_error_code || '', t.block_reason || '') === shared.text) return '';
  return waitReasonHtml(t) + blockerActionHtml(t, statusMap);
}

export function _buildQueueRow(t, statusMap, shared) {
    const actions = _queueActions(t);
    const rowId = `q-log-row-${t.run_id || escHtml(t.task_id)}`;
    const logOpen = t.run_id && !!S.expandedLogs[`q:${t.run_id}`];
    if (t.run_id && t.status !== 'queued') {
      actions.unshift(`<button class="action-btn" id="q-logbtn-${t.run_id}" data-click="${tqAct([['toggleQueueLog', t.run_id, String(rowId), t.status==='running']])}">${logOpen ? i18n.t('btn.hideLog') : i18n.t('btn.log')}</button>`);
    }
    const depHtml = _queueDepHtml(t, statusMap);

    const logRowHtml = t.run_id ? `<tr class="inline-log-row${S.expandedLogs[`q:${t.run_id}`]?' open':''}" id="${rowId}">
      <td colspan="${QUEUE_COLS}" class="inline-log-wrap">
        <div class="inline-log-toolbar">
          <span>${i18n.t('common.runNo', {id: t.run_id})} · ${escHtml(t.project)}/${escHtml(t.task_id)}</span>
          <label data-style="display:flex;align-items:center;gap:4px;font-size:11px;color:var(--muted);cursor:pointer">
            <input type="checkbox" id="q-log-follow-${t.run_id}" checked> ${i18n.t('log.follow')}
          </label>
          <button class="action-btn" data-click="${tqAct([['_fetchLog', t.run_id, `q-log-pre-${t.run_id}`]])}">${i18n.t('btn.refresh')}</button>
          <button class="action-btn" data-click="${tqAct([['tailQueueLog', t.run_id]])}">${i18n.t('btn.tail')}</button>
          <button class="action-btn" data-click="${tqAct([['copyLogTail', t.run_id, `q-log-pre-${t.run_id}`, TQ_THIS]])}" title="${i18n.t('log.copyTitle')}">${i18n.t('btn.copyLog')}</button>
          <button class="action-btn tq-ml-auto" data-click="${tqAct([['toggleQueueLog', t.run_id, String(rowId), t.status==='running']])}">×</button>
          <div class="log-search-row">
            <input type="text" class="log-search-input tq-input-sm" id="log-search-inp-q-log-pre-${t.run_id}" placeholder="${i18n.t('log.searchPlaceholder')}" data-input="${tqAct([['searchLog', TQ_THIS, t.run_id, `q-log-pre-${t.run_id}`]])}">
            <button class="action-btn" data-click="${tqAct([['logSearchNav', `q-log-pre-${t.run_id}`, -1]])}" title="${i18n.t('log.prevMatch')}">↑</button>
            <button class="action-btn" data-click="${tqAct([['logSearchNav', `q-log-pre-${t.run_id}`, 1]])}" title="${i18n.t('log.nextMatch')}">↓</button>
            <span id="log-search-count-q-log-pre-${t.run_id}" class="tq-xs-muted"></span>
          </div>
        </div>
        <pre class="inline-pre" id="q-log-pre-${t.run_id}">${S.expandedLogs[`q:${t.run_id}`] ? _ansiToHtml(S.expandedLogs[`q:${t.run_id}`].content || i18n.t('log.loading')) : i18n.t('log.loading')}</pre>
      </td>
    </tr>` : '';

    const activeRun = (S.status.running || []).find(r => r.project === t.project && r.task_id === t.task_id);
    // Show worker badge: purple for workers, grey for master; use last_worker_id for completed/failed tasks
    const _workerLabel = activeRun ? (activeRun.worker_id || null) : (t.last_worker_id || null);
    const workerTag = _workerLabel ? `<span class="worker-tag" data-style="background:${_workerLabel !== null ? '#4F46E5' : '#6B7280'};color:#fff;font-size:9px;padding:1px 4px;border-radius:3px;font-weight:bold;margin-left:4px" title="${i18n.t('queue.ranOn', {worker: escHtml(_workerLabel)})}">@${escHtml(_workerLabel)}</span>` : '';
    // J2: worker health chip for remote tasks
    let workerHealthChip = '';
    if (t.status === 'running' && activeRun && activeRun.worker_id) {
      const ageSec = activeRun.worker_last_seen_age_sec;
      if (ageSec != null) {
        const wColor = ageSec < 30 ? '#22c55e' : ageSec < 120 ? '#f59e0b' : '#ef4444';
        const truncId = activeRun.worker_id.length > 12 ? activeRun.worker_id.slice(0,12)+'…' : activeRun.worker_id;
        workerHealthChip = `<span title="${i18n.t('queue.lastSeen', {s: ageSec.toFixed(0)})}" data-style="background:var(--bg3);border:1px solid ${wColor};color:${wColor};font-size:9px;padding:1px 5px;border-radius:8px;margin-left:4px">${escHtml(truncId)}</span>`;
      }
    }
    const qrowIdAttr = escHtml(qrowId(t.project, t.task_id));
    const gpuBadge = _gpuBadgeHtml(t) + _preemptBadgeHtml(t);
    const logSrc = (activeRun && activeRun.log) ? activeRun.log : t.log;
    const logChips = t.run_id ? _logChipsHtml(
      { log: logSrc, run_id: t.run_id, project: t.project, task_id: t.task_id },
      { panel: 'q', runId: t.run_id, rowId, project: t.project, taskId: t.task_id, isRunning: t.status === 'running' }
    ) : '';

    // N2: priority cell — click to edit
    const prioCell = `<td class="mob-hide"><span class="prio-span" data-style="cursor:pointer;padding:2px 6px;border-radius:5px;background:var(--bg3);border:1px solid var(--border);font-size:12px" title="${i18n.t('task.editPriority')}" data-click="${tqAct([['startPrioEdit', TQ_THIS, String(t.project), String(t.task_id), t.priority]])}">${t.priority}</span></td>`;

    return `<tr id="${qrowIdAttr}" data-project="${escHtml(t.project)}" data-task="${escHtml(t.task_id)}" data-status="${escHtml(t.status)}" class="${S.kbdTaskKey === _queueSelKey(t.project, t.task_id) ? 'qrow-kbd' : ''}${_isOpenInDrawer(t) ? ' qrow-open' : ''}">
      <td class="q-check">${_queueCheckHtml(t)}</td>
      ${prioCell}
      <td class="task-cell" title="${escHtml(t.project)}/${escHtml(t.task_id)}" data-click="${tqAct([['tqOnTaskCellClick', TQ_EVENT, String(t.project), String(t.task_id)]])}"><div class="task-line">${_openBtnHtml(t)}${_taskCopyIconBtn(t.project, t.task_id)}</div><span class="proj-tag" data-style="${projStyle(t.project)}">${escHtml(t.project)}</span>${steerTag(t)}${gpuBadge}${workerTag}${workerHealthChip}${logChips ? ' ' + logChips : ''}${depHtml}</td>
      <td class="q-status">${badge(t.status, t.last_error_code, t.block_reason)}${_whyHtml(t, statusMap, shared)}${
        // W3.7: progress bar + ETA in queue table
        t.status === 'running' && t.progress_pct != null
          ? `<div class="pbar-wrap pbar-3"><div class="pbar" data-q-pbar data-style="width:${t.progress_pct.toFixed(1)}%"></div></div>`
            + `<span data-q-eta class="tq-xs-muted">${
                _etaRemainingSec(t, t.elapsed_sec, t.progress_pct) != null
                  ? i18n.t('task.pctEta', { pct: t.progress_pct.toFixed(0), dur: dur(_etaRemainingSec(t, t.elapsed_sec, t.progress_pct)) })
                  : `${t.progress_pct.toFixed(0)}%`
              }</span>`
            + progressHealthHtml(t.progress_health)
          : (_progressPct(t) != null ? _lastRunProgressHtml(t, _progressPct(t)) : '') + _stopEtaHtml(t)
            + (t.status === 'running' ? _idleHtml(activeRun || t) : '')
      }</td>
      <td class="mob-hide q-time" title="${fmt(t.started_at)}">${fmtShort(t.started_at)}</td>
      <td class="mob-hide q-time" title="${t.finished_at ? fmt(t.finished_at) : ''}">${t.finished_at ? fmtShort(t.finished_at) : ''}</td>
      <td class="mob-hide">${res(t.resources, t.peak_ram_gib, t.peak_vram_gib)}</td>
      <td class="mob-hide desc-cell" title="${escHtml(t.description || '')}"><div class="desc-line">${escHtml(t.description || '')}</div></td>
      <td class="q-actions" data-click="${tqAct([])}" data-click-stop><div>${actions.join('')}</div></td>
    </tr>${logRowHtml}`;
}

function _idleHtml(r) {
  return `<span data-q-idle class="q-idle${Number(r.idle_sec) > silentAfterSec() ? ' q-silent' : ''}">${escHtml(idleText(r))}</span>`;
}

export function _progressPct(t) {
  if (!t || t.progress_pct == null || t.status === 'completed') return null;
  const pct = Number(t.progress_pct);
  if (!isFinite(pct)) return null;
  if (t.status === 'running') return pct;
  if (t.status === 'queued' || t.status === 'disabled') return pct > 0 && pct < 100 ? pct : null;
  return pct;
}

/** Time a run that ended early still needed to finish (server `eta` block, `at_stop`). */
export function _stopEtaHtml(t) {
  // Not for failed rows: a failure is not a pause, so "time left" would mislead.
  const eta = ['running', 'completed', 'failed'].includes(t.status) ? null : t.eta;
  if (!eta || !eta.at_stop || !(eta.remaining_sec > 0)) return '';
  const tip = [etaText(eta), eta.basis ? i18n.t('eta.basis.' + eta.basis) : ''].filter(Boolean).join(' · ');
  return `<div class="tq-xs-muted" title="${escHtml(tip)}">${escHtml(i18n.t('eta.leftNoAt', { left: dur(eta.remaining_sec) }))}</div>`;
}

export function _lastRunProgressHtml(t, pct) {
  return `<div class="pbar-wrap pbar-3 pbar-last" title="${escHtml(i18n.t('progress.lastRunTitle'))}"><div class="pbar pbar-${escHtml(t.status)}" data-style="width:${Math.min(pct, 100).toFixed(1)}%"></div></div>`
    + `<span class="tq-xs-muted">${pct.toFixed(0)}% · ${escHtml(i18n.t('progress.lastRun'))}</span>`;
}

/** Phone: one compact card; tapping the name opens the details panel. */
export function _buildQueueCard(t, liveMap, statusMap, shared) {
  const live = (liveMap || {})[taskKey(t.project, t.task_id)] || {};
  const isRunning = t.status === 'running';
  const merged = isRunning && live.run_id ? Object.assign({}, t, live) : t;
  const pct = _progressPct(merged);
  const rem = isRunning && pct != null ? _etaRemainingSec(merged, merged.elapsed_sec, pct) : null;
  const silent = isRunning && Number(merged.idle_sec) > silentAfterSec();
  const cardLogKey = `qc:${t.run_id}`;
  const cardLogOpen = t.run_id && !!S.expandedLogs[cardLogKey];
  const acts = _queueActions(t);
  if (t.run_id && t.status !== 'queued') {
    acts.unshift(`<button class="action-btn" id="qc-logbtn-${t.run_id}" data-click="${tqAct([['toggleCardLog', t.run_id, String(t.project), String(t.task_id), isRunning]])}">${cardLogOpen ? i18n.t('btn.hideLog') : i18n.t('btn.log')}</button>`);
  }

  // Embedded log panel (card-scoped IDs: qc- prefix)
  const cardLogHtml = t.run_id ? `<div id="qc-log-wrap-${t.run_id}" data-style="display:${cardLogOpen?'block':'none'};margin-top:8px">
    <div class="inline-log-toolbar">
      <span>${i18n.t('common.runNo', {id: t.run_id})} · ${escHtml(t.project)}/${escHtml(t.task_id)}</span>
      <button class="action-btn" data-click="${tqAct([['_fetchLog', t.run_id, `qc-log-pre-${t.run_id}`]])}">${i18n.t('btn.refresh')}</button>
      <button class="action-btn" data-click="${tqAct([['copyLogTail', t.run_id, `qc-log-pre-${t.run_id}`, TQ_THIS]])}" title="${i18n.t('log.copyTitle')}">${i18n.t('btn.copyLog')}</button>
      <button class="action-btn tq-ml-auto" data-click="${tqAct([['toggleCardLog', t.run_id, String(t.project), String(t.task_id), false]])}">×</button>
      <div class="log-search-row">
        <input type="text" class="log-search-input tq-input-sm" id="log-search-inp-qc-log-pre-${t.run_id}" placeholder="${i18n.t('log.searchPlaceholder')}" data-input="${tqAct([['searchLog', TQ_THIS, t.run_id, `qc-log-pre-${t.run_id}`]])}">
        <button class="action-btn" data-click="${tqAct([['logSearchNav', `qc-log-pre-${t.run_id}`, -1]])}">↑</button>
        <button class="action-btn" data-click="${tqAct([['logSearchNav', `qc-log-pre-${t.run_id}`, 1]])}">↓</button>
        <span id="log-search-count-qc-log-pre-${t.run_id}" class="tq-xs-muted"></span>
      </div>
    </div>
    <pre class="inline-pre" id="qc-log-pre-${t.run_id}">${cardLogOpen ? _ansiToHtml(S.expandedLogs[cardLogKey].content || i18n.t('log.loading')) : ''}</pre>
  </div>` : '';

  // data-q-*: live-patched by _patchQueueLiveFromRunning (F-165).
  const state = isRunning
    ? (pct != null
      ? `<div class="pbar-wrap pbar-3"><div class="pbar" data-q-pbar data-style="width:${Math.min(pct, 100)}%"></div></div>`
        + `<span data-q-eta>${rem != null ? i18n.t('task.pctEta', { pct: pct.toFixed(0), dur: dur(rem) }) : pct.toFixed(0) + '%'}</span>`
      : '') + (pct == null || silent ? _idleHtml(merged) : '')
    : badge(t.status, t.last_error_code, t.block_reason) + (pct != null ? _lastRunProgressHtml(t, pct) : '') + _stopEtaHtml(t);
  return `<div class="run-card q-card${silent ? ' frozen' : ''}" data-status="${escHtml(t.status)}"${isRunning ? ` data-q-card="${escHtml(t.project)}/${escHtml(t.task_id)}" data-run-id="${merged.run_id || ''}"` : ''}>
    <div class="q-card-top">
      ${_queueCheckHtml(t)}
      ${_openBtnHtml(t)}
      ${isRunning && merged.elapsed_sec ? `<span class="q-card-time" data-q-elapsed>${dur(merged.elapsed_sec)}</span>` : ''}
    </div>
    <div class="q-card-sub"><span class="run-proj">${escHtml(t.project)}</span>${_gpuBadgeHtml(t)}<div class="q-card-state">${state}</div></div>
    ${_whyHtml(t, statusMap, shared)}
    ${_queueDepHtml(t, statusMap || {})}
    <div class="q-card-acts">${acts.join('')}</div>
    ${cardLogHtml}
  </div>`;
}

// F-207: removed dead _flushQueueBatch (referenced undeclared module locals).

export function _flashQueueRow(project, taskId, { smooth = true } = {}) {
  S.queueFlashKey = project + '\0' + taskId;
  if (S.queueFlashTimer) clearTimeout(S.queueFlashTimer);
  S.queueFlashTimer = setTimeout(() => {
    S.queueFlashKey = null;
    S.queueFlashTimer = null;
    const el = document.getElementById(qrowId(project, taskId));
    if (el) el.classList.remove('qrow-flash');
  }, QUEUE_FLASH_MS);
  const el = document.getElementById(qrowId(project, taskId));
  if (!el) return;
  el.classList.add('qrow-flash');
  el.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'center' });
}

export function _reapplyQueueFlash() {
  if (!S.queueFlashKey) return;
  const sep = S.queueFlashKey.indexOf('\0');
  if (sep < 0) return;
  const el = document.getElementById(qrowId(S.queueFlashKey.slice(0, sep), S.queueFlashKey.slice(sep + 1)));
  if (el) el.classList.add('qrow-flash');
}

export function gotoQueueDep(project, depTaskId) {
  let depId = depTaskId;
  let depProj = project;
  if (depTaskId.includes('/')) {
    const parts = depTaskId.split('/');
    depProj = parts[0];
    depId = parts.slice(1).join('/');
  }
  const search = /** @type {HTMLInputElement | null} */ (document.getElementById('queue-search'));
  if (search) search.value = depId;
  S.queueStatusFilter = 'all';
  S.savedToday = false;
  S.forceQueueRender = true;
  S.groupFilter = null;
  S.queuePage = 0;
  document.querySelectorAll('#queue-filter-bar .filter-chip').forEach(b => b.classList.remove('active'));
  const allBtn = document.querySelector('#queue-filter-bar .filter-chip');
  if (allBtn) allBtn.classList.add('active');
  if (depProj && depProj !== S.selectedProject) {
    setProject(depProj, { keepSearch: true });
  } else {
    refresh().then(() => _flashQueueRow(depProj, depId));
    if (!S.applyingUrl) _syncUrl({ replace: false });
  }
}

export function gotoQueueProject(project) {
  if (!project) return;
  setProject(project);
  tab('queue');
}

onLayoutChange(() => { try { renderQueue(); } catch (_) {} });
