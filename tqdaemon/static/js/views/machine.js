// @ts-check
// Machine pages: load gauges with short history (Resources) and the workers table. Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { escHtml } from '../util/format.js';
import { tqRefreshFitsNow } from '../components/fitsnow.js';
import { _computeGaugeModel, _gaugeStructureKey, _runningIdentity } from '../components/runmetrics.js';
import { renderSideLoad } from '../components/sideload.js';
import { tqRecordSparks } from '../components/sparks.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';

/** Gauges at the top of the Machine page; rebuilt when tasks start or finish or a limit changes. */
export function renderGauges() {
  const g = _computeGaugeModel();
  const { sys, cfg, cpuLimit, gpuLimit, ramLimit, ramUsed, ramTotal, cpuUsed, gpuUsed, ramPct, ramColor } = g;

  renderSideLoad();
  const box = document.getElementById('gauges');
  if (!box) return;
  box.innerHTML = `
    <div class="gauge" data-gauge="cpu">
      <div class="gauge-label">${i18n.t('gauge.cpuCores')}</div>
      <div class="gauge-val" data-g="val">${cpuUsed.toFixed(0)} / ${cpuLimit.toFixed(0)}</div>
      <div class="gauge-sub" data-g="sub">${i18n.t('gauge.totalCores', {n: sys.cpu_total_cores||0})}</div>
      <div class="gauge-bar"><div class="gauge-bar-fill bar-cpu" data-g="fill" data-style="width:${Math.min(100,cpuUsed/Math.max(cpuLimit,1)*100)}%"></div></div>
      <svg class="spark" data-spark="cpu" viewBox="0 0 100 48" preserveAspectRatio="none" aria-hidden="true"></svg>
      <div class="spark-range" data-spark-cap="cpu"></div>
    </div>
    <div class="gauge" data-gauge="gpu">
      <div class="gauge-label">${i18n.t('gauge.gpuVram')}</div>
      <div class="gauge-val" data-g="val">${gpuUsed.toFixed(1)} / ${gpuLimit.toFixed(1)} GiB</div>
      <div class="gauge-sub" data-g="sub">${sys.gpu_name||i18n.t('gauge.noGpu')}</div>
      <div class="gauge-bar"><div class="gauge-bar-fill bar-gpu" data-g="fill" data-style="width:${gpuLimit?Math.min(100,gpuUsed/gpuLimit*100):0}%"></div></div>
      <svg class="spark" data-spark="gpu" viewBox="0 0 100 48" preserveAspectRatio="none" aria-hidden="true"></svg>
      <div class="spark-range" data-spark-cap="gpu"></div>
    </div>
    <div class="gauge" data-gauge="ram">
      <div class="gauge-label">${i18n.t('gauge.ramUsed')}</div>
      <div class="gauge-val" data-g="val" data-style="color:${ramColor}">${ramUsed.toFixed(1)} / ${ramLimit.toFixed(0)} GiB</div>
      <div class="gauge-sub" data-g="sub">${i18n.t('dash.ramGauge', {total: ramTotal.toFixed(0), limit: (cfg.ram_limit_pct||50)})}</div>
      <div class="gauge-bar"><div class="gauge-bar-fill bar-ram" data-g="fill" data-style="width:${ramPct.toFixed(1)}%"></div></div>
      <svg class="spark" data-spark="ram" viewBox="0 0 100 48" preserveAspectRatio="none" aria-hidden="true"></svg>
      <div class="spark-range" data-spark-cap="ram"></div>
    </div>
    <div class="gauge" data-gauge="queued">
      <div class="gauge-label">${i18n.t('gauge.queued')}</div>
      <div class="gauge-val" data-g="val">${S.status.queued_count||0}</div>
      <div class="gauge-sub" data-g="sub">${i18n.t('status.nRunning', {n: (S.status.running||[]).length})}</div>
      <div class="gauge-bar"><div class="gauge-bar-fill bar-cpu" data-style="width:0%"></div></div>
      <svg class="spark" data-spark="queued running" viewBox="0 0 100 48" preserveAspectRatio="none" aria-hidden="true"></svg>
      <div class="spark-range" data-spark-cap="queued running"></div>
      <div class="spark-legend"><span class="spark-key spark-key-queued">${i18n.t('filter.queued')}</span><span class="spark-key spark-key-running">${i18n.t('filter.running')}</span></div>
    </div>
    <div class="gauge" data-gauge="daemon">
      <div class="gauge-label">${i18n.t('gauge.daemon')}</div>
      <div class="gauge-val" data-g="val">${S.status.daemon_rss_mb != null ? S.status.daemon_rss_mb.toFixed(0)+' MB' : '—'}</div>
      <div class="gauge-sub" data-g="sub">${S.status.daemon_cpu_pct != null ? 'CPU '+S.status.daemon_cpu_pct+'%' : ''} RSS</div>
      <div class="gauge-bar"><div class="gauge-bar-fill bar-ram" data-g="fill" data-style="width:${Math.min(100,(S.status.daemon_rss_mb||0)/5).toFixed(1)}%"></div></div>
      <svg class="spark" data-spark="daemon" viewBox="0 0 100 48" preserveAspectRatio="none" aria-hidden="true"></svg>
      <div class="spark-range" data-spark-cap="daemon"></div>
    </div>`;
  tqRefreshFitsNow(true);  // a structural change (start / finish / limits) moves the headroom

  S.prevRunningStr = _runningIdentity(S.status.running, S.cfg);
  S.prevGaugeStructStr = _gaugeStructureKey(S.status, S.cfg);
  tqRecordSparks();
}

export function renderWorkers() {
  const tbody = document.getElementById('workers-tbody');
  if (!S.workers || S.workers.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" class="tq-empty-cell">${i18n.t('workers.noWorkers')}</td></tr>`;
    return;
  }
  const _jl = v => { if (Array.isArray(v)) return v; try { const x = JSON.parse(v || '[]'); return Array.isArray(x) ? x : []; } catch (_) { return []; } };
  const _n = v => { const x = Number(v); return Number.isFinite(x) ? x : 0; };
  // Group once per render (was a scan of running + queue per worker: O(workers x tasks)).
  const runsByWorker = new Map();
  for (const r of (S.status.running || [])) {
    if (!runsByWorker.has(r.worker_id)) runsByWorker.set(r.worker_id, []);
    runsByWorker.get(r.worker_id).push(r);
  }
  const queuedByProject = new Map();
  for (const t of (S.queue || [])) {
    if (t.status === 'queued') queuedByProject.set(t.project, (queuedByProject.get(t.project) || 0) + 1);
  }
  tbody.innerHTML = S.workers.map(w => { try {
    const projects = _jl(w.projects);
    const isOnline = w.status === 'online';
    const statusColor = isOnline ? '#10B981' : '#EF4444';
    const lastSeenStr = w.last_seen ? escHtml(new Date(w.last_seen).toLocaleString()) : escHtml(i18n.t('workers.never'));
    
    const runsOnWorker = runsByWorker.get(w.worker_id) || [];
    const coresUsed = runsOnWorker.reduce((sum, r) => sum + (r.resources?.cpu_cores || 1), 0);
    const ramUsed = runsOnWorker.reduce((sum, r) => sum + (r.resources?.ram_gib || 0.0), 0);
    const vramUsed = runsOnWorker.reduce((sum, r) => sum + (r.current_vram_gib != null ? r.current_vram_gib : (r.resources?.gpu_vram_gib || 0.0)), 0);
    
    const queuedCount = projects.reduce((n, p) => n + (queuedByProject.get(p) || 0), 0);
    
    const versionBadge = w.version
      ? (w.version_ok === false
          ? `<span data-style="color:#ef4444;font-size:11px" title="${escHtml(w.version_note||'')}">⚠ ${escHtml(w.version||'')} ${i18n.t('dash.schemaSuffix', {schema: escHtml(String(w.schema_version||'?'))})}</span>`
          : (w.version_note
              ? `<span data-style="color:#f59e0b;font-size:11px" title="${escHtml(w.version_note)}">${escHtml(w.version||'')} ↑</span>`
              : `<span class="tq-sm tq-text2">${escHtml(w.version||'')} ${i18n.t('dash.schemaSuffix', {schema: escHtml(String(w.schema_version||'?'))})}</span>`))
      : '<span class="tq-sm tq-text2">—</span>';
    const syncBtn = `<button data-click="${tqAct([['workerSync', TQ_THIS, String(w.worker_id)]])}" data-style="font-size:10px;padding:2px 7px;border:none;border-radius:4px;background:#3b82f6;color:#fff;cursor:pointer;margin-left:4px" title="${i18n.t('workers.syncTitle')}">${escHtml(i18n.t('workers.sync'))}</button>`;
    return `
      <tr data-style="border-bottom:1px solid var(--border)">
        <td data-style="padding:12px 5px;font-weight:bold;color:var(--text);flex:1 1 100%">${escHtml(w.worker_id)}${syncBtn} <span data-style="font-weight:normal;color:${statusColor}">${escHtml(w.status)}</span> ${versionBadge}</td>
        <td class="tq-cell"><span class="tq-xs-muted">OS </span>${escHtml(w.os)} ${escHtml(w.arch)}</td>
        <td class="tq-cell"><span class="tq-xs-muted">CPU </span>${coresUsed.toFixed(0)}/${escHtml(String(w.cpu_cores ?? '?'))}</td>
        <td class="tq-cell"><span class="tq-xs-muted">RAM </span>${ramUsed.toFixed(1)}/${_n(w.ram_gib).toFixed(1)} GB</td>
        <td class="tq-cell"><span class="tq-xs-muted">VRAM </span>${vramUsed.toFixed(1)}/${_n(w.gpu_vram_gib).toFixed(1)} GB</td>
        <td class="tq-cell"><span class="tq-xs-muted">${escHtml(i18n.t('workers.tasksLabel'))} </span>${i18n.t('dash.runQueued', {run: runsOnWorker.length, queued: queuedCount})}</td>
        <td class="mob-hide tq-cell tq-text2">${escHtml(projects.join(', '))}</td>
        <td class="mob-hide tq-cell tq-text2">${lastSeenStr}</td>
      </tr>
    `;
  } catch (e) {
    console.error('[tq] renderWorkers row failed:', e);
    return `<tr><td colspan="8" data-style="padding:8px;color:var(--text2)">${i18n.t('dash.workerRenderError', {id: escHtml(String(w && w.worker_id))})}</td></tr>`;
  } }).join('');
}
