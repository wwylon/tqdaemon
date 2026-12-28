// @ts-check
// Task drawer (info / YAML / history / checkpoints / audit tabs, retry/force/stop/log actions). State lives in S.drawerTask, S.drawerTab,
// S.drawerYamlMtime. Uses globals at call time: i18n, badge, res, _fetchJson, _isRestartStatus,
// _progressPct, _lastRunProgressHtml, tqSetPriority, tqSetEnabled, retryTaskNew, forceTask, startNowTask, stopTask, killTask, tqQueueActive,
// toggleCardLog, toggleQueueLog, toggleHistoryCardLog, toggleHistoryLog, tqOpenLogPanel.
// tqAct is imported from core/actions.js.
import { S } from '../core/state.js';
import { latest, fetchJson as _fetchJson } from '../core/api.js';
import { _isRestartStatus, _requeueLabel } from '../core/nav.js';
import { escHtml, dur, fmt, qrowId, taskKey, etaText } from '../util/format.js';
import { gpuPowerText } from './runmetrics.js';
import { showToast, openModal, openCloneTaskModal, showResourceModal } from './modals.js';
import { _depMeta, _depTagsHtml, _progressPct, _lastRunProgressHtml, syncQueueColspans } from '../views/queue.js';
import { act as tqAct } from '../core/actions.js';
import { tqOpenLogPanel } from './logdock.js';
import { toggleHistoryCardLog, toggleHistoryLog, toggleQueueLog } from './logpanel.js';
import { toggleCardLog } from './runlogs.js';
import { tqQueueActive } from './shortcuts.js';
import { approveTask, forceTask, holdTask, killTask, retryTaskNew, startNowTask, stopTask, tqSetEnabled, tqSetPriority, unholdTask } from './taskactions.js';
import { badge, needsApproval, res } from '../util/labels.js';
import { metadataEntries } from '../util/links.js';

export function tqFindTask(project, taskId) {
  const hit = (list) => (list || []).find(t => t.project === project && t.task_id === taskId);
  return hit(S.queue) || hit(S.status && S.status.running) || hit(S.history) || { project, task_id: taskId };
}
export function tqOnTaskCellClick(ev, project, taskId) {
  if (ev.target.closest('button, a, input, .dep-tag')) return;
  tqOpenDrawer(project, taskId);
}
/** Inline SVG sparkline for [[ts, value], ...] (no axes; min/max shown next to it).
 * `prev` (optional) is the previous run's series for the same key: drawn dashed underneath on a shared
 * y-scale, each run stretched to the full width (runs differ in length; compare shape, not time). */
export function metricSparkSvg(points, w = 120, h = 24, prev = null) {
  const toVals = ps => (ps || []).map(p => Number(p[1])).filter(v => Number.isFinite(v));
  const vals = toVals(points);
  if (vals.length < 2) return '';
  const pvals = toVals(prev);
  const all = pvals.length >= 2 ? vals.concat(pvals) : vals;
  const lo = Math.min(...all), hi = Math.max(...all), span = hi - lo || 1;
  const line = vs => vs.map((v, i) => `${(i * w / (vs.length - 1)).toFixed(1)},${(h - 2 - ((v - lo) / span) * (h - 4)).toFixed(1)}`).join(' ');
  const under = pvals.length >= 2
    ? `<polyline class="tq-metric-prev-line" fill="none" stroke="currentColor" stroke-opacity="0.45" stroke-width="1" stroke-dasharray="3 2" points="${line(pvals)}"/>`
    : '';
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true">${under}<polyline fill="none" stroke="currentColor" stroke-width="1.5" points="${line(vals)}"/></svg>`;
}

/** TQ_METRIC series of the run before the drawer task's latest one (once per drawer open; it does not change). */
export async function tqDrawerLoadPrevSeries() {
  const t = S.drawerTask;
  if (!t || !t.run_id) return;
  const live = latest('drawer-prev-series');
  const runs = await _fetchJson(`/api/tasks/${encodeURIComponent(t.project)}/${encodeURIComponent(t.task_id)}/runs?limit=5`, 8000, true);
  const prev = ((runs && runs.runs) || []).find(r => Number(r.run_id) < Number(t.run_id));
  if (!prev || !live()) return;
  const d = await _fetchJson('/api/runs/' + encodeURIComponent(prev.run_id), 8000, true);
  if (!live() || !S.drawerTask || S.drawerTask.task_id !== t.task_id || S.drawerTask.project !== t.project) return;
  const series = d && d.metrics && d.metrics._series;
  S.drawerPrevSeries = series && Object.keys(series).length ? { runId: prev.run_id, series } : null;
  if (S.drawerTab === 'info' && S.drawerSeries) tqPaintDrawerBody();
}

/** Peak RAM across recent runs for a cross-run sparkline (and anomaly flags when the runs API includes them). */
export async function tqDrawerLoadPeakRam() {
  const t = S.drawerTask;
  if (!t) return;
  const live = latest('drawer-peak-ram');
  const data = await _fetchJson(
    `/api/tasks/${encodeURIComponent(t.project)}/${encodeURIComponent(t.task_id)}/runs?limit=20`,
    8000, true
  );
  if (!live() || !S.drawerTask || S.drawerTask.task_id !== t.task_id || S.drawerTask.project !== t.project) return;
  const runs = ((data && data.runs) || []).slice().reverse();
  const points = [];
  const flags = [];
  for (const r of runs) {
    const v = Number(r.peak_ram_gib);
    if (!Number.isFinite(v) || v <= 0) continue;
    points.push([Number(r.run_id), v]);
    const anom = (r.anomalies || []).some(a => a && (a.metric === 'ram' || a.metric === 'peak_ram_gib'));
    if (anom) flags.push(Number(r.run_id));
  }
  S.drawerPeakRam = points.length >= 2 ? { points, flags } : null;
  if (S.drawerTab === 'info') tqPaintDrawerBody();
}

/** Load TQ_METRIC series of the drawer task's latest run (at most every 10 s while it runs). */
export async function tqDrawerLoadSeries(force) {
  const t = S.drawerTask;
  if (!t || !t.run_id) { S.drawerSeries = null; return; }
  if (!force && Date.now() - S.drawerSeriesAt < 10000) return;
  S.drawerSeriesAt = Date.now();
  const live = latest('drawer-series');
  const d = await _fetchJson('/api/runs/' + encodeURIComponent(t.run_id), 8000, true);
  if (!live() || !S.drawerTask || S.drawerTask.run_id !== t.run_id) return;
  const series = d && d.metrics && d.metrics._series;
  S.drawerSeries = series && Object.keys(series).length ? series : null;
  if (S.drawerTab === 'info') tqPaintDrawerBody();
}

let _drawerReturnFocus = null;

/** Wide screens: the panel stands beside the page instead of covering it (app.css, body.tq-docked). */
export function drawerDocks() {
  try { return !!(typeof window !== 'undefined' && window.matchMedia && window.matchMedia('(min-width: 1200px)').matches); }
  catch (_) { return false; }
}
if (typeof window !== 'undefined' && window.matchMedia) {
  // Window resized across the limit with the panel open.
  try { window.matchMedia('(min-width: 1200px)').addEventListener('change', () => _syncDock()); } catch (_) {}
}
function _syncDock() {
  const docked = !!S.drawerTask && drawerDocks();
  document.body.classList.toggle('tq-docked', docked);
  const panel = document.getElementById('tq-drawer');
  if (panel) {
    panel.setAttribute('role', docked ? 'complementary' : 'dialog');
    if (docked) panel.removeAttribute('aria-modal'); else panel.setAttribute('aria-modal', 'true');
  }
  const key = S.drawerTask ? qrowId(S.drawerTask.project, S.drawerTask.task_id) : '';
  document.querySelectorAll('#queue-tbody tr[data-project]').forEach(r => r.classList.toggle('qrow-open', r.id === key));
  syncQueueColspans();
}

export function tqOpenDrawer(project, taskId) {
  S.drawerTask = tqFindTask(project, taskId);
  S.drawerTab = 'info';
  S.drawerYamlMtime = null;
  S.drawerSeries = null;
  S.drawerSeriesAt = 0;
  S.drawerPrevSeries = null;
  S.drawerPeakRam = null;
  S.drawerMeta = null;
  // F-284: remember focus and move into the drawer dialog.
  if (!_drawerReturnFocus) _drawerReturnFocus = document.activeElement;
  const back = document.getElementById('tq-drawer-back');
  if (back) back.hidden = false;
  _syncDock();
  tqPaintDrawerHead();
  tqPaintDrawerBody();
  const panel = document.getElementById('tq-drawer');
  if (panel && !drawerDocks()) {
    try { /** @type {HTMLElement} */ (panel.querySelector('button, [href], input') || panel).focus(); } catch (_) {}
  }
  tqDrawerLoadSeries(true);
  tqDrawerLoadPrevSeries();
  tqDrawerLoadPeakRam();
  // If the task isn't in the live caches (e.g. opened from task-stats), fetch full task data.
  // Always refresh detail so stop_reason / stop_summary land for terminal tasks.
  _fetchJson(
    '/api/tasks/' + encodeURIComponent(project) + '/' + encodeURIComponent(taskId),
    8000, true
  ).then(data => {
    if (data && data.task && S.drawerTask && S.drawerTask.task_id === taskId) {
      const knewRun = !!S.drawerTask.run_id;
      S.drawerTask = Object.assign({}, S.drawerTask, data.task, { project, task_id: taskId });
      if (!knewRun && data.task.last_run_id) S.drawerTask.run_id = data.task.last_run_id;
      if (!knewRun && S.drawerTask.run_id) { tqDrawerLoadSeries(true); tqDrawerLoadPrevSeries(); }  // not in the open list
      // Kept apart from drawerTask: the live sync swaps in the slim queue row, which has no metadata.
      S.drawerMeta = { key: taskKey(project, taskId), metadata: data.task.metadata || {}, hosts: data.link_hosts || [],
        errorExcerpt: data.task.error_excerpt || '', gpuPower: data.task.gpu_power || null };
      if (S.drawerTab === 'history') tqDrawerLoadHistory();
      tqPaintDrawerHead();
      tqPaintDrawerBody();
    }
  });
}
export function tqCloseDrawer() {
  const back = document.getElementById('tq-drawer-back');
  if (back) back.hidden = true;
  S.drawerTask = null;
  _syncDock();
  // F-284: restore focus to the opener.
  const backFocus = _drawerReturnFocus;
  _drawerReturnFocus = null;
  if (backFocus && typeof backFocus.focus === 'function') {
    try { backFocus.focus(); } catch (_) {}
  }
}
export function tqSyncDrawerLive() {
  if (!S.drawerTask) return;
  const fresh = tqFindTask(S.drawerTask.project, S.drawerTask.task_id);
  if (fresh && fresh.status) S.drawerTask = fresh;
  tqPaintDrawerHead();
  if (S.drawerTab === 'info') tqPaintDrawerBody();
  if (S.drawerTask.status === 'running') tqDrawerLoadSeries(false);
}
export function tqPaintDrawerHead() {
  const t = S.drawerTask;
  if (!t) return;
  const idEl = document.getElementById('tq-drawer-id');
  const sub = document.getElementById('tq-drawer-sub');
  const badgeEl = document.getElementById('tq-drawer-badge');
  if (idEl) idEl.textContent = t.task_id || '';
  if (sub) sub.textContent = (t.project || '') + (t.priority != null ? ' · ' + i18n.t('drawer.priority') + ' ' + t.priority : '');
  if (badgeEl) badgeEl.innerHTML = t.status ? badge(t.status, t.last_error_code) : '';
  document.querySelectorAll('.tq-drawer-tabs button').forEach(b => {
    const on = b.getAttribute('data-dtab') === S.drawerTab;
    b.classList.toggle('active', on);
    // F-284: tablist ARIA.
    b.setAttribute('role', 'tab');
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const retry = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-retry'));
  const force = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-force'));
  const stop = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-stop'));
  if (retry) {
    retry.disabled = !(_isRestartStatus(t.status) || ['failed','completed'].includes(t.status));
    retry.textContent = _isRestartStatus(t.status) ? i18n.t('drawer.restart') : i18n.t('drawer.retry');
  }
  if (force) {
    const starting = !!(S.forceStarting && S.forceStarting[t.project + '/' + t.task_id]);
    force.disabled = starting || t.status !== 'queued';
    force.textContent = starting ? i18n.t('btn.starting') : i18n.t('drawer.force');
  }
  const approve = document.getElementById('tq-drawer-approve');
  if (approve) approve.style.display = needsApproval(t) ? '' : 'none';
  const startNow = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-startnow'));
  if (startNow) {
    const starting = !!(S.forceStarting && S.forceStarting[t.project + '/' + t.task_id]);
    startNow.disabled = starting || !t.status || t.status === 'running';
  }
  if (stop) stop.disabled = !(t.status === 'running' || t.status === 'queued');
  const kill = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-kill'));
  if (kill) kill.disabled = t.status !== 'running';
  const metrics = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-metrics'));
  if (metrics) metrics.disabled = !t.run_id;
  const why = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-why'));
  if (why) why.disabled = t.status !== 'queued';
  const log = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-log'));
  if (log) log.disabled = !t.run_id;
  const hold = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-hold'));
  const unhold = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-unhold'));
  if (hold) hold.disabled = t.status !== 'running';
  if (unhold) unhold.disabled = t.status !== 'running';
  const en = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-enable'));
  if (en) {
    en.disabled = !t.status || t.status === 'running';
    en.textContent = t.status === 'disabled' ? (i18n.t('ctx.enable')) : (i18n.t('ctx.disable'));
  }
}
export function tqDrawerPrio(delta, absolute) {
  const t = S.drawerTask;
  if (!t) return;
  const inp = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-prio'));
  const cur = inp ? parseInt(inp.value, 10) || 0 : (Number(t.priority) || 0);
  const next = absolute ? cur : (Number(t.priority) || 0) + delta;
  tqSetPriority(t.project, t.task_id, next);
}
export function tqDrawerToggleEnabled() {
  const t = S.drawerTask;
  if (!t) return;
  tqSetEnabled(t.project, t.task_id, t.status === 'disabled' ? 1 : 0);
}
export function tqDrawerTab(name) {
  S.drawerTab = name;
  tqPaintDrawerHead();
  tqPaintDrawerBody();
}
/** Metadata entries of the open task (links only for trusted hosts, see util/links.js). */
function _drawerMetaEntries(t) {
  const m = S.drawerMeta;
  if (!m || !t || m.key !== taskKey(t.project, t.task_id)) return [];
  return metadataEntries(m.metadata, m.hosts, typeof location !== 'undefined' ? location.hostname : '');
}
function _metaValueHtml(e) {
  return e.href
    ? `<a class="tq-meta-link" href="${escHtml(e.href)}" target="_blank" rel="noopener noreferrer" title="${escHtml(i18n.t('drawer.openLink'))}">${escHtml(e.text)}</a>`
    : `<span class="tq-meta-text">${escHtml(e.text)}</span>`;
}
/** Info tab: every metadata key; trusted URLs are links. */
export function tqDrawerMetaCardHtml(t) {
  const entries = _drawerMetaEntries(t);
  if (!entries.length) return '';
  return `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('drawer.metadata'))}</div>${
    entries.map(e => `<div class="tq-meta-row"><span class="tq-meta-key">${escHtml(e.key)}</span>${_metaValueHtml(e)}</div>`).join('')
  }</div>`;
}
/** History tab: just the links, above the runs. */
function _drawerMetaLinksHtml(t) {
  const links = _drawerMetaEntries(t).filter(e => e.href);
  if (!links.length) return '';
  return `<div class="tq-meta-links">${links.map(e => `<span class="tq-meta-key">${escHtml(e.key)}</span>${_metaValueHtml(e)}`).join('')}</div>`;
}

export function tqInfoCard(label, value) {
  return `<div class="tq-info-card"><div class="k">${escHtml(label)}</div><div class="v">${value || '—'}</div></div>`;
}
/** The log line that most likely names why the last run failed (from the task detail fetch). */
export function tqDrawerErrorCardHtml(t) {
  const m = S.drawerMeta;
  if (!m || !m.errorExcerpt || m.key !== taskKey(t.project, t.task_id)) return '';
  if (t.status === 'running' || t.status === 'completed') return '';
  return `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('drawer.errorExcerpt'))}</div><div class="v tq-audit-err">${escHtml(m.errorExcerpt)}</div></div>`;
}

/** Power limit and slowed-down time of the GPU in the last run; live values while it runs. */
export function tqDrawerPowerCardHtml(t) {
  const live = ((S.status && S.status.running) || []).find(r => r.project === t.project && r.task_id === t.task_id);
  const m = S.drawerMeta && S.drawerMeta.key === taskKey(t.project, t.task_id) ? S.drawerMeta : null;
  const p = gpuPowerText((live && live.gpu_power) || (m && m.gpuPower));
  if (!p.text) return '';
  return `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('gpuPower.label'))}</div><div class="v"${p.low ? ' data-style="color:var(--warn)"' : ''}>${escHtml(p.text)}</div></div>`;
}

export function tqPaintDrawerBody() {
  const body = document.getElementById('tq-drawer-body');
  const t = S.drawerTask;
  if (!body || !t) return;
  if (S.drawerTab === 'info') {
    // Live sync repaints this card; keep a priority the user is still typing.
    const _prioEl = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-prio'));
    const _prioTyping = _prioEl && document.activeElement === _prioEl ? _prioEl.value : null;
    const drawerPct = _progressPct(t);
    const prog = drawerPct == null ? '' : (t.status === 'running'
      ? `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('drawer.progress'))}</div><div class="pbar-wrap pbar-3"><div class="pbar" data-style="width:${drawerPct.toFixed(1)}%"></div></div><div class="v">${drawerPct.toFixed(0)}%</div></div>`
      : `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('drawer.progress'))}</div>${_lastRunProgressHtml(t, drawerPct)}</div>`);
    const statusMap = {};
    (S.queue || []).forEach(q => { statusMap[`${q.project}/${q.task_id}`] = q.status; });
    ((S.status && S.status.running) || []).forEach(r => { statusMap[taskKey(r.project, r.task_id)] = 'running'; });
    const depMeta = _depMeta(t, statusMap);
    const depCard = !depMeta.deps.length ? '' : `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('drawer.deps'))} · ${depMeta.countLabel}</div><div class="dep-line dep-line-drawer">${_depTagsHtml(t, statusMap)}</div></div>`;
    const stopCards = (t.stop_summary || t.stop_reason || t.stopped_by)
      ? `${t.stop_summary ? tqInfoCard(i18n.t('drawer.stopSummary'), escHtml(t.stop_summary)) : ''}
         ${t.stop_reason && t.stop_reason !== t.stop_summary ? tqInfoCard(i18n.t('drawer.stopReason'), escHtml(t.stop_reason)) : ''}
         ${t.stopped_by ? tqInfoCard(i18n.t('drawer.stoppedBy'), escHtml(t.stopped_by)) : ''}`
      : '';
    // Tasks are mostly stopped for being too slow: show time left, or how much was left at the stop.
    const etaLine = t.status === 'completed' ? '' : etaText(t.eta);
    const etaCard = etaLine
      ? `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('drawer.eta'))}</div><div class="v" title="${escHtml(t.eta.basis ? i18n.t('eta.basis.' + t.eta.basis) : '')}">${escHtml(etaLine)}</div></div>`
      : '';
    const lastLine = t.status === 'running' ? (((S.status && S.status.running) || []).find(r => r.project === t.project && r.task_id === t.task_id) || t).last_log_line : '';
    const outCard = lastLine ? `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('drawer.lastOutput'))}</div><div class="v tq-last-line">${escHtml(lastLine)}</div></div>` : '';
    body.innerHTML = `<div class="tq-info-grid">
      ${prog}
      ${etaCard}
      ${tqInfoCard(i18n.t('drawer.status'), t.status ? badge(t.status, t.last_error_code) : '—')}
      ${tqInfoCard(i18n.t('drawer.priority'), `<span data-style="display:inline-flex;gap:4px;align-items:center">
        <button type="button" class="cfg-btn" data-click="${tqAct([['tqDrawerPrio', -10]])}">−10</button>
        <input id="tq-drawer-prio" type="number" min="0" max="100" value="${t.priority != null ? Number(t.priority) : 0}" data-style="width:64px"
          data-keydown="${tqAct([['tqDrawerPrio', 0, true]])}" data-keydown-key="Enter">
        <button type="button" class="cfg-btn" data-click="${tqAct([['tqDrawerPrio', 10]])}">+10</button>
        <button type="button" class="cfg-btn" data-click="${tqAct([['tqDrawerPrio', 0, true]])}">${escHtml(i18n.t('btn.set'))}</button></span>`)}
      ${tqInfoCard(i18n.t('queue.thQueued'), escHtml(fmt(t.enqueued_at)))}
      ${tqInfoCard(i18n.t('queue.thStarted'), escHtml(fmt(t.started_at)))}
      ${tqInfoCard(i18n.t('queue.thFinished'), t.finished_at ? escHtml(fmt(t.finished_at)) : '—')}
      ${tqInfoCard(i18n.t('queue.thResources'), res(t.resources, t.peak_ram_gib, t.peak_vram_gib) || '—')}
      ${tqDrawerPowerCardHtml(t)}
      ${stopCards}
      ${tqDrawerErrorCardHtml(t)}
      <div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('queue.thDescription'))}</div><div class="v">${escHtml(t.description || '—')}</div></div>
      ${tqDrawerMetaCardHtml(t)}
      ${depCard}
      ${outCard}
      ${S.drawerPeakRam ? `<div class="tq-info-card wide"><div class="k">${escHtml(i18n.t('drawer.peakRamRuns'))}${
        S.drawerPeakRam.flags && S.drawerPeakRam.flags.length
          ? ` <span class="anomaly-badge" title="${escHtml(i18n.t('drawer.peakRamAnomaly'))}" data-style="font-size:10px;color:#f59e0b">⚠</span>`
          : ''
      }</div><div class="tq-metric-row"><button type="button" class="tq-spark-btn" title="${escHtml(i18n.t('metricChart.open'))}" aria-label="${escHtml(i18n.t('metricChart.open'))}: ${escHtml(i18n.t('drawer.peakRamRuns'))}" data-click="${tqAct([['tqOpenPeakRamChart']])}">${metricSparkSvg(S.drawerPeakRam.points, 160, 28)}</button><span class="tq-metric-val">${escHtml(
        (() => { const last = S.drawerPeakRam.points[S.drawerPeakRam.points.length - 1]; return last ? Number(last[1]).toFixed(1) + ' GiB' : ''; })()
      )}</span></div></div>` : ''}
      ${S.drawerSeries ? `<div class="tq-info-card wide"><div class="k" data-style="display:flex;align-items:center;gap:6px">${escHtml(i18n.t('drawer.metrics'))}<button type="button" class="cfg-btn" data-style="font-size:10px;padding:1px 6px" title="${escHtml(i18n.t('drawer.metricsHelpTitle'))}" data-click="${tqAct([['tqOpenGuide', 'web-ui', 'tq-metric']])}">?</button></div>${
        Object.entries(S.drawerSeries).map(([k, pts]) => {
          const num = v => (v == null ? '' : String(+Number(v).toPrecision(4)));
          const last = pts.length ? pts[pts.length - 1][1] : null;
          const prevPts = S.drawerPrevSeries && S.drawerPrevSeries.series[k];
          const prevLast = prevPts && prevPts.length ? prevPts[prevPts.length - 1][1] : null;
          const prevTxt = prevLast == null ? ''
            : `<span class="tq-metric-prev" title="${escHtml(i18n.t('drawer.metricPrevTitle', {n: S.drawerPrevSeries.runId}))}">${escHtml(i18n.t('drawer.metricPrev', {v: num(prevLast)}))}</span>`;
          return `<div class="tq-metric-row"><span class="tq-metric-key">${escHtml(k)}</span><button type="button" class="tq-spark-btn" title="${escHtml(i18n.t('metricChart.open'))}" aria-label="${escHtml(i18n.t('metricChart.open'))}: ${escHtml(k)}" data-click="${tqAct([['tqOpenMetricChart', k]])}">${metricSparkSvg(pts, 120, 24, prevPts)}</button><span class="tq-metric-val">${escHtml(num(last))}</span>${prevTxt}</div>`;
        }).join('')}</div>` : ''}
    </div>`;
    if (_prioTyping !== null) {
      const el = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-drawer-prio'));
      if (el) { el.value = _prioTyping; el.focus(); }
    }
    return;
  }
  if (S.drawerTab === 'yaml') {
    body.innerHTML = `<div data-style="display:flex;gap:6px;margin-bottom:8px">
      <button type="button" class="cfg-btn" id="tq-yaml-edit" data-click="${tqAct([['tqDrawerToggleYaml']])}">${escHtml(i18n.t('btn.edit'))}</button>
      <button type="button" class="cfg-btn" id="tq-yaml-save" data-click="${tqAct([['tqDrawerSaveYaml']])}" data-style="display:none">${escHtml(i18n.t('btn.save'))}</button>
      <button type="button" class="cfg-btn" data-click="${tqAct([['tqDrawerCopyYaml']])}">${escHtml(i18n.t('btn.copy'))}</button>
    </div>
    <pre id="tq-yaml-pre" class="tq-yaml-pre">…</pre>
    <textarea id="tq-yaml-editbox" class="tq-yaml-edit" data-style="display:none"></textarea>
    <div id="tq-yaml-err" data-style="color:#f87171;font-size:12px;display:none;margin-top:6px"></div>`;
    tqDrawerLoadYaml();
    return;
  }
  if (S.drawerTab === 'checkpoints') {
    body.innerHTML = `<div class="tq-muted">${escHtml(i18n.t('drawer.checkpointsLoading'))}</div>`;
    tqDrawerLoadCheckpoints();
    return;
  }
  if (S.drawerTab === 'audit') {
    body.innerHTML = `<div class="tq-muted">${escHtml(i18n.t('drawer.auditLoading'))}</div>`;
    tqDrawerLoadAudit();
    return;
  }
  body.innerHTML = `<div data-style="color:var(--muted);font-size:12px">${escHtml(i18n.t('drawer.historyLoading'))}</div>`;
  tqDrawerLoadHistory();
}

/** C-045: list checkpoint-like files under the project root; restore copies over a path. */
export async function tqDrawerLoadCheckpoints() {
  const t = S.drawerTask;
  const body = document.getElementById('tq-drawer-body');
  if (!t || !body || S.drawerTab !== 'checkpoints') return;
  const live = latest('drawer-ckpt');
  try {
    const q = `project=${encodeURIComponent(t.project)}&limit=50`;
    const data = await _fetchJson('/api/checkpoints?' + q, 8000, true);
    if (!live() || S.drawerTask !== t || S.drawerTab !== 'checkpoints') return;
    const items = (data && data.checkpoints) || [];
    if (!items.length) {
      body.innerHTML = `<div class="tq-muted">${escHtml(i18n.t('drawer.checkpointsEmpty'))}</div>`;
      return;
    }
    body.innerHTML = items.map(c => {
      const path = String(c.path || '');
      const size = c.size != null ? `${Math.round(Number(c.size) / 1024)} KiB` : '';
      const keys = Array.isArray(c.keys) && c.keys.length ? ` · ${c.keys.slice(0, 6).join(', ')}` : '';
      return `<div class="tq-audit-row">
        <div class="tq-audit-detail"><code>${escHtml(path)}</code>${escHtml(keys)}</div>
        <span class="tq-audit-ts">${escHtml(fmt(c.mtime))} · ${escHtml(size)}</span>
        <button type="button" class="cfg-btn" data-click="${tqAct([['tqDrawerRestoreCheckpoint', path]])}">${escHtml(i18n.t('drawer.checkpointRestore'))}</button>
      </div>`;
    }).join('');
  } catch (e) {
    if (!live()) return;
    body.innerHTML = `<div class="tq-audit-err">${escHtml(String(e.message || e))}</div>`;
  }
}

export function tqDrawerRestoreCheckpoint(sourcePath) {
  const t = S.drawerTask;
  if (!t || !sourcePath) return;
  const body = document.createElement('div');
  body.innerHTML =
    `<p class="muted"><code>${escHtml(String(sourcePath))}</code></p>`
    + `<label class="cfg-label" for="ckpt-dest">${escHtml(i18n.t('drawer.checkpointDest'))}</label>`
    + `<input id="ckpt-dest" type="text" class="cfg-input" value="${escHtml(String(sourcePath))}" autocomplete="off">`;
  openModal({
    title: i18n.t('drawer.checkpointRestoreTitle'),
    body,
    actions: [
      { label: i18n.t('btn.cancel') },
      {
        label: i18n.t('drawer.checkpointRestore'),
        primary: true,
        onClick: async () => {
          const dest = (/** @type {HTMLInputElement | null} */ (document.getElementById('ckpt-dest'))?.value || '').trim();
          if (!dest) {
            showToast(i18n.t('drawer.checkpointDest'), 'info');
            return;
          }
          const r = await fetch('/api/checkpoints/restore', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-TQ-Via': 'web' },
            body: JSON.stringify({ project: t.project, source: sourcePath, dest }),
          });
          const j = await r.json().catch(() => ({}));
          if (!r.ok || !j.ok) {
            showToast(j.error || i18n.t('modal.httpError', { status: r.status }), 'err');
            return;
          }
          showToast(i18n.t('drawer.checkpointRestored', { path: j.path || dest }), 'ok');
        },
      },
    ],
  });
}

/** Audit tab: operator actions recorded for this task (retry, stop, priority, hold, ...), newest first. */
export async function tqDrawerLoadAudit() {
  const t = S.drawerTask;
  const body = document.getElementById('tq-drawer-body');
  if (!t || !body || S.drawerTab !== 'audit') return;
  const live = latest('drawer-audit');
  try {
    const q = `project=${encodeURIComponent(t.project)}&target=${encodeURIComponent(t.task_id)}&limit=50`;
    const resp = await fetch('/api/audit?' + q);
    if (!resp.ok) throw new Error(i18n.t('common.requestFailed') + ' (HTTP ' + resp.status + ')');
    const data = await resp.json();
    if (!live() || S.drawerTask !== t || S.drawerTab !== 'audit') return;
    const events = data.events || [];
    if (!events.length) {
      body.innerHTML = `<div class="tq-muted">${escHtml(i18n.t('drawer.noAudit'))}</div>`;
      return;
    }
    body.innerHTML = events.map(e => `<div class="tq-audit-row">
      <span class="tq-audit-ts" title="${escHtml(String(e.ts || ''))}">${escHtml(fmt(e.ts))}</span>
      <span class="tq-audit-action">${escHtml(String(e.action || ''))}</span>
      <span class="tq-audit-actor">${escHtml(String(e.actor || ''))}</span>
      ${e.detail ? `<div class="tq-audit-detail">${escHtml(String(e.detail))}</div>` : ''}
    </div>`).join('');
  } catch (e) {
    if (!live()) return;
    body.innerHTML = `<div class="tq-audit-err">${escHtml(String(e.message || e))}</div>`;
  }
}
export async function tqDrawerLoadYaml() {
  const t = S.drawerTask;
  const pre = document.getElementById('tq-yaml-pre');
  const err = document.getElementById('tq-yaml-err');
  if (!t || !pre) return;
  const live = latest('drawer-yaml');
  try {
    const r = await fetch(`/api/tasks/${encodeURIComponent(t.project)}/${encodeURIComponent(t.task_id)}/yaml`);
    if (!live() || S.drawerTask !== t) return;
    if (!r.ok) {
      pre.textContent = '';
      if (err) { err.style.display = 'block'; err.textContent = i18n.t('drawer.httpError', { status: r.status }); }
      return;
    }
    const mtime = r.headers.get('X-File-Mtime-Ns');
    const text = await r.text();
    if (!live() || S.drawerTask !== t) return;
    S.drawerYamlMtime = mtime;
    pre.textContent = text;
  } catch (e) {
    if (err) { err.style.display = 'block'; err.textContent = String(e.message || e); }
  }
}
export function tqDrawerToggleYaml() {
  const pre = document.getElementById('tq-yaml-pre');
  const ta = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-yaml-editbox'));
  const edit = document.getElementById('tq-yaml-edit');
  const save = document.getElementById('tq-yaml-save');
  if (!pre || !ta) return;
  const editing = ta.style.display !== 'none';
  if (!editing) {
    ta.value = pre.textContent;
    ta.style.display = 'block';
    pre.style.display = 'none';
    if (edit) edit.textContent = i18n.t('btn.cancel');
    if (save) save.style.display = '';
  } else {
    ta.style.display = 'none';
    pre.style.display = '';
    if (edit) edit.textContent = i18n.t('btn.edit');
    if (save) save.style.display = 'none';
  }
}
export async function tqDrawerSaveYaml() {
  const t = S.drawerTask;
  const ta = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-yaml-editbox'));
  const err = document.getElementById('tq-yaml-err');
  const save = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-yaml-save'));
  if (!t || !ta) return;
  if (err) err.style.display = 'none';
  if (save) { save.disabled = true; save.textContent = i18n.t('btn.saving'); }
  try {
    const hdrs = { 'Content-Type': 'text/plain' };
    if (S.drawerYamlMtime) hdrs['X-If-Mtime-Ns'] = S.drawerYamlMtime;
    const r = await fetch(`/api/tasks/${encodeURIComponent(t.project)}/${encodeURIComponent(t.task_id)}/yaml`, {
      method: 'PUT', headers: hdrs, body: ta.value,
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) {
      if (err) { err.style.display = 'block'; err.textContent = j.error || (i18n.t('common.requestFailed') + ' (HTTP ' + r.status + ')'); }
    } else {
      const pre = document.getElementById('tq-yaml-pre');
      if (pre) pre.textContent = ta.value;
      const r2 = await fetch(`/api/tasks/${encodeURIComponent(t.project)}/${encodeURIComponent(t.task_id)}/yaml`);
      if (r2.ok) S.drawerYamlMtime = r2.headers.get('X-File-Mtime-Ns');
      tqDrawerToggleYaml();
      showToast(i18n.t('drawer.yamlSaved'), 'ok');
    }
  } catch (e) {
    if (err) { err.style.display = 'block'; err.textContent = String(e.message || e); }
  } finally {
    if (save) { save.disabled = false; save.textContent = i18n.t('btn.save'); }
  }
}
export async function tqDrawerCopyYaml() {
  const pre = document.getElementById('tq-yaml-pre');
  const ta = /** @type {HTMLInputElement | null} */ (document.getElementById('tq-yaml-editbox'));
  const text = (ta && ta.style.display !== 'none') ? ta.value : (pre ? pre.textContent : '');
  try {
    await navigator.clipboard.writeText(text);
    showToast(i18n.t('btn.copied'), 'ok');
  } catch (e) {
    showToast(String(e.message || e), 'err');
  }
}
export async function tqDrawerLoadHistory() {
  const t = S.drawerTask;
  const body = document.getElementById('tq-drawer-body');
  if (!t || !body || S.drawerTab !== 'history') return;
  const live = latest('drawer-history');
  try {
    const resp = await fetch(`/api/tasks/${encodeURIComponent(t.project)}/${encodeURIComponent(t.task_id)}/runs?limit=5`);
    if (!resp.ok) throw new Error(i18n.t('common.requestFailed') + ' (HTTP ' + resp.status + ')');
    const data = await resp.json();
    if (!live() || S.drawerTask !== t || S.drawerTab !== 'history') return;
    const runs = (data.runs || []).slice(0, 5);
    const links = _drawerMetaLinksHtml(t);
    if (!runs.length) {
      body.innerHTML = links + `<div data-style="color:var(--muted);font-size:12px">${escHtml(i18n.t('drawer.noRuns'))}</div>`;
      return;
    }
    body.innerHTML = links + runs.map(r => {
      const startedMs = r.started_at ? new Date(r.started_at).getTime() : null;
      const finishedMs = r.finished_at ? new Date(r.finished_at).getTime() : null;
      const elapsed = (startedMs && finishedMs) ? Math.round((finishedMs - startedMs) / 1000) : null;
      return `<div class="tq-hist-row"><span class="tq-muted">#${escHtml(String(r.run_id))}</span>${badge(r.status)}<span>${escHtml(elapsed != null ? dur(elapsed) : '—')}</span><span data-style="margin-left:auto;color:var(--muted)">${escHtml(fmt(r.started_at))}</span></div>`;
    }).join('');
  } catch (e) {
    body.innerHTML = `<div data-style="color:#f87171;font-size:12px">${escHtml(String(e.message || e))}</div>`;
  }
}
const _WHY_RESOURCES = [['cpu_cores', 'CPU', 'cores'], ['ram_gib', 'RAM', 'GiB'], ['gpu_vram_gib', 'VRAM', 'GiB']];

/** One "RAM: needs 20 GiB, 10 GiB free" line per resource the task declares (dry-run need vs headroom). */
export function _whyNeedFreeLines(plan) {
  if (!plan || !plan.need || !plan.free) return [];
  const n = v => (Math.round(Number(v || 0) * 10) / 10).toString();
  return _WHY_RESOURCES
    .filter(([k]) => Number(plan.need[k] || 0) > 0)
    .map(([k, label, unit]) => i18n.t('drawer.whyNeedFree', {res: label, need: n(plan.need[k]) + ' ' + unit, free: n(plan.free[k]) + ' ' + unit}));
}

/** Build RAM-hint provenance lines from explain_ram_hint / why JSON (no HTTP reset endpoint yet). */
export function _whyRamHintLines(hint, key) {
  if (!hint) return [];
  const lines = [
    i18n.t('drawer.whyRamHint', {
      gib: Number(hint.ram_gib).toFixed(1),
      src: hint.source || '—',
      key,
    }),
  ];
  if (hint.declared_ram_gib != null && Number(hint.declared_ram_gib) > 0) {
    lines.push(i18n.t('drawer.whyRamDeclared', {gib: Number(hint.declared_ram_gib).toFixed(1)}));
  }
  const peaks = (hint.own_peaks_gib || []).filter(v => Number(v) > 0).map(v => Number(v).toFixed(1));
  if (peaks.length) lines.push(i18n.t('drawer.whyRamPeaks', {peaks: peaks.join(', ')}));
  if (hint.dropped_outlier != null && Number(hint.dropped_outlier) > 0) {
    lines.push(i18n.t('drawer.whyRamOutlier', {gib: Number(hint.dropped_outlier).toFixed(1)}));
  }
  return lines;
}

/** Measured CPU cores when why/plan already carries them (Wave 7 field; shown only if present). */
export function _whyMeasuredCpuLine(info) {
  const plan = info && info.plan;
  const measured = info && (
    info.measured_cpu_cores ?? info.cpu_measured ?? info.measured_cpu
    ?? (plan && (plan.measured_cpu_cores ?? plan.cpu_measured ?? plan.measured_cpu))
  );
  if (measured == null || !Number.isFinite(Number(measured))) return '';
  const declared = plan && plan.need && plan.need.cpu_cores != null ? Number(plan.need.cpu_cores) : null;
  return i18n.t('drawer.whyMeasuredCpu', {
    measured: Number(measured).toFixed(1),
    declared: declared != null ? Number(declared).toFixed(1) : '—',
  });
}

/** "Why not running?": the scheduler's last decision plus a dry-run verdict (GET /api/tasks/<p>/<t>/why). */
export async function tqDrawerWhy() {
  const t = S.drawerTask;
  if (!t) return;
  try {
    const r = await fetch('/api/tasks/' + encodeURIComponent(t.project) + '/' + encodeURIComponent(t.task_id) + '/why');
    const info = await r.json();
    if (!r.ok || !info.ok) throw new Error(info.error || ('HTTP ' + r.status));
    const key = t.project + '/' + t.task_id;
    const lines = (info.reasons || []).map(x => '• ' + x);
    if (info.plan && !(info.reasons || []).some(x => String(x).startsWith('dry run'))) {
      lines.push(i18n.t('drawer.whyDryRun') + ': ' + info.plan.verdict + (info.plan.reason ? ' — ' + info.plan.reason : ''));
    }
    lines.push(..._whyNeedFreeLines(info.plan).map(x => '  ' + x));
    const measured = _whyMeasuredCpuLine(info);
    if (measured) lines.push(measured);
    lines.push(..._whyRamHintLines(info.ram_hint, key));
    /** @type {{ label: string, primary?: boolean, onClick?: () => (void | Promise<void>) }[]} */
    const actions = [{ label: i18n.t('btn.ok'), primary: true }];
    if (info.ram_hint) {
      actions.unshift({
        label: i18n.t('drawer.whyResetHint'),
        onClick: async () => {
          try {
            const rr = await fetch(
              '/api/tasks/' + encodeURIComponent(t.project) + '/' + encodeURIComponent(t.task_id) + '/hint-reset',
              { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' },
            );
            const jj = await rr.json().catch(() => ({}));
            if (!rr.ok || !jj.ok) throw new Error(jj.error || ('HTTP ' + rr.status));
            showToast(i18n.t('drawer.whyResetHintDone', {n: jj.cleared || 0}), 'ok');
          } catch (e) {
            showToast(String(e.message || e), 'err');
          }
        },
      });
    }
    openModal({
      title: i18n.t('drawer.whyTitle') + ' ' + key,
      body: `<div data-style="white-space:pre-line">${escHtml(lines.join('\n'))}</div>`,
      actions,
    });
  } catch (e) {
    showToast(String(e.message || e), 'err');
  }
}

export function tqDrawerAction(kind) {
  const t = S.drawerTask;
  if (!t) return;
  if (kind === 'metrics') { if (t.run_id) showResourceModal(t.run_id); return; }
  if (kind === 'log') {
    if (!drawerDocks()) tqCloseDrawer();
    if (!t.run_id) { showToast(i18n.t('drawer.noLog'), 'err'); return; }
    if (tqQueueActive()) {
      const cards = document.getElementById('queue-mobile-cards');
      const useCards = cards && getComputedStyle(cards).display !== 'none';
      if (useCards && document.getElementById(`qc-log-wrap-${t.run_id}`)) {
        if (!S.expandedLogs[`qc:${t.run_id}`]) toggleCardLog(t.run_id, t.project, t.task_id, t.status === 'running');
        return;
      }
      const rowId = `q-log-row-${t.run_id}`;
      if (document.getElementById(rowId)) {
        if (!S.expandedLogs[`q:${t.run_id}`]) toggleQueueLog(t.run_id, rowId, t.status === 'running');
        else document.getElementById(rowId).scrollIntoView({ block: 'nearest' });
        return;
      }
    }
    const hist = document.getElementById('history');
    if (hist && hist.classList.contains('active')) {
      const cards = document.getElementById('history-mobile-cards');
      const useCards = cards && getComputedStyle(cards).display !== 'none';
      if (useCards && document.getElementById(`hc-log-wrap-${t.run_id}`)) {
        if (!S.expandedLogs[`h:${t.run_id}`]) toggleHistoryCardLog(t.run_id, t.status === 'running');
        return;
      }
      const rowId = `h-log-row-${t.run_id}`;
      if (document.getElementById(rowId)) {
        if (!S.expandedLogs[`h:${t.run_id}`]) toggleHistoryLog(t.run_id, rowId, t.status === 'running');
        else document.getElementById(rowId).scrollIntoView({ block: 'nearest' });
        return;
      }
    }
    tqOpenLogPanel(t.run_id, t.project, t.task_id, t.status === 'running');
    return;
  }
  const btn = document.getElementById('tq-drawer-' + kind);
  if (kind === 'retry') retryTaskNew(t.project, t.task_id, btn);
  else if (kind === 'clone') openCloneTaskModal(t.project, t.task_id);
  else if (kind === 'force') forceTask(btn, t.project, t.task_id);
  else if (kind === 'approve') approveTask(btn, t.project, t.task_id);
  else if (kind === 'startnow') startNowTask(btn, t.project, t.task_id);
  else if (kind === 'stop') stopTask(btn, t.project, t.task_id);
  else if (kind === 'kill') killTask(btn, t.project, t.task_id);
  else if (kind === 'hold') holdTask(btn, t.project, t.task_id);
  else if (kind === 'unhold') unholdTask(btn, t.project, t.task_id);
}

/** F-410: Tab / Shift+Tab stay inside the open drawer (it is a modal dialog). */
export function _drawerTrapTab(ev) {
  if (ev.key !== 'Tab' || !S.drawerTask || drawerDocks()) return;
  const panel = document.getElementById('tq-drawer');
  if (!panel || typeof panel.querySelectorAll !== 'function') return;
  const items = Array.from(panel.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'))
    .filter(el => !(/** @type {HTMLElement} */ (el).hidden));
  if (!items.length) return;
  const first = /** @type {HTMLElement} */ (items[0]);
  const last = /** @type {HTMLElement} */ (items[items.length - 1]);
  const active = document.activeElement;
  if (ev.shiftKey && (active === first || !panel.contains(active))) { ev.preventDefault(); last.focus(); }
  else if (!ev.shiftKey && (active === last || !panel.contains(active))) { ev.preventDefault(); first.focus(); }
}
if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('keydown', _drawerTrapTab);
}
