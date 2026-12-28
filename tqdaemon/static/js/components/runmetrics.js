// @ts-check
// Running-task metrics: ETA, CPU formatting, usage/log-issue chips and in-place live patching of the dashboard gauges
// and run cards. Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { dur, escHtml } from '../util/format.js';
import { tqRefreshFitsNow } from './fitsnow.js';
import { _resourceModalBodyHtml, getResourceModalRunId } from './modals.js';
import { renderSideLoad } from './sideload.js';
import { tqRecordSparks } from './sparks.js';
import { act as tqAct } from '../core/actions.js';

/**
 * Seconds left for a running task, or null. Uses the whole running time — earlier runs it resumed
 * (prior_elapsed_sec) plus this run — so a restart does not reset the rate estimate.
 * Prior alone is enough right after a restart (current elapsed may still be ~0).
 */
export function _etaRemainingSec(t, elapsedSec, pct) {
  const el = (elapsedSec != null ? elapsedSec : t.elapsed_sec) || 0;
  const total = el + (t.prior_elapsed_sec || 0);
  if (!(pct > 0) || !total) return null;
  return total / (pct / 100) - total;
}

export function fmtCpu(pct) {
  return S.cpuTotalCores > 0 ? (pct / 100 * S.cpuTotalCores).toFixed(1) + ' cores' : pct.toFixed(0) + '%';
}

/** Fields that warrant rebuilding run cards / gauge chrome — not live RAM/CPU/progress. */
export function _runningIdentity(running, cfg) {
  const ft = parseFloat((cfg && cfg.frozen_threshold_sec) || 600);
  return JSON.stringify((running || []).map(t => ({
    project: t.project,
    task_id: t.task_id,
    run_id: t.run_id,
    status: t.status,
    worker_id: t.worker_id || null,
    isFrozen: (t.idle_sec || 0) > ft,
    pctKnown: t.progress_pct != null,
  })));
}

export function _gaugeStructureKey(s, cfg) {
  const sys = (s && s.system) || {};
  cfg = cfg || {};
  return JSON.stringify({
    cpu_total: sys.cpu_total_cores,
    ram_total: sys.ram_total_gib,
    gpu_total: sys.gpu_vram_total_gib,
    gpu_name: sys.gpu_name,
    cpu_limit_pct: cfg.cpu_limit_pct,
    gpu_limit_pct: cfg.gpu_limit_pct,
    ram_limit_pct: cfg.ram_limit_pct,
  });
}

export function _gpuBadgeHtml(t) {
  if (!t || !t.requires_gpu) return '';
  const g = t.resources && t.resources.gpu_vram_gib;
  const label = (g != null && g !== '') ? ('GPU ' + g + 'G') : 'GPU';
  return `<span class="gpu-badge" title="${escHtml(i18n.t('metrics.gpuRequested'))}">${escHtml(String(label))}</span>`;
}

/** "Preemptible" chip: the task may be paused for higher-priority work (``preemptible: true``). */
export function _preemptBadgeHtml(t) {
  if (!t || !t.preempt || !t.preempt.mode) return '';
  return `<span class="gpu-badge preempt-badge" title="${escHtml(i18n.t('task.preemptibleTitle'))}">${escHtml(i18n.t('task.preemptibleBadge'))}</span>`;
}

export function _logChipsHtml(t, ctx) {
  const log = (t && t.log) || {};
  const w = log.warnings || 0, e = log.errors || 0, o = log.other || 0;
  if (!w && !e && !o) return '';
  const title = i18n.t('metrics.logLevelsTitle');
  const runId = (ctx && ctx.runId != null) ? ctx.runId : (t && t.run_id);
  const panel = ctx && ctx.panel;
  const clickable = !!(runId && panel);
  const project = (ctx && ctx.project) || (t && t.project) || '';
  const taskId = (ctx && ctx.taskId) || (t && t.task_id) || '';
  const rowId = (ctx && ctx.rowId) || (runId ? `q-log-row-${runId}` : '');
  const isRunning = (ctx && ctx.isRunning) ? 1 : 0;
  const chip = (label, color, kind) => {
    const onclick = clickable
      ? ` data-click="${tqAct([['openLogIssue', runId, panel, kind, String(project), String(taskId), String(rowId), isRunning]])}" data-click-stop`
      : '';
    const cls = clickable ? ' class="log-issue-chip"' : '';
    return `<span${cls} data-style="background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:2px 8px;white-space:nowrap" title="${title}"${onclick}>` +
      `<span data-style="color:${color};font-weight:600;font-size:11px">${label}</span></span>`;
  };
  const parts = [];
  if (w) parts.push(chip(w + ' warn', 'var(--warn)', 'warn'));
  if (e) parts.push(chip(e + ' err', 'var(--fail)', 'err'));
  if (o) parts.push(chip(o + ' issue', 'var(--muted)', 'other'));
  return parts.join('');
}

/**
 * Power of the card during a run: "19 W, limit 20 W instead of 35 W, slowed down 3m00s by the power limit".
 * Empty when nothing was measured. `low`: the limit was below normal.
 */
export function gpuPowerText(p) {
  if (!p || p.power_limit_w == null) return { text: '', low: false };
  const low = !!p.power_default_w && p.power_limit_w < 0.9 * p.power_default_w;
  const w = (v) => String(Math.round(v));
  const parts = [];
  if (p.avg_power_w != null) parts.push(i18n.t('gpuPower.avg', { w: w(p.avg_power_w) }));
  parts.push(low
    ? i18n.t('gpuPower.limitLow', { w: w(p.power_limit_w), normal: w(p.power_default_w) })
    : i18n.t('gpuPower.limit', { w: w(p.power_limit_w) }));
  const s = p.throttled_sec || {};
  // Reasons overlap in time: name the longest one instead of adding them up.
  const power = Math.max(s.sw_power_cap || 0, s.hw_power_brake || 0), heat = Math.max(s.sw_thermal || 0, s.hw_thermal || 0);
  if (Math.max(power, heat) >= 1)
    parts.push(i18n.t(heat > power ? 'gpuPower.slowedHeat' : 'gpuPower.slowedPower', { dur: dur(Math.max(power, heat)) }));
  return { text: parts.join(', '), low };
}

export function _usageHtml(t, ctx) {
  const cpu = t.current_cpu_pct;
  const peakCpu = t.peak_cpu_pct;
  const ram = t.current_ram_gib;
  const vram = t.current_vram_gib;
  const peakRam = t.peak_ram_gib;
  const peakVram = t.peak_vram_gib;
  const chip = (label, val, peak, color) =>
    `<span data-style="background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:2px 8px;white-space:nowrap">` +
    `<span class="tq-xs-muted">${label} </span>` +
    `<span data-style="color:${color};font-weight:600">${val}</span>` +
    (peak ? `<span class="tq-xs-muted"> ${i18n.t('metrics.peakSuffix', {v: peak})}</span>` : '') +
    `</span>`;
  const parts = [];
  if (cpu != null) {
    const coresUsed = fmtCpu(cpu);
    const peakStr = peakCpu != null ? fmtCpu(peakCpu) : null;
    const cpuTitle = S.cpuTotalCores > 0 ? i18n.t('gauge.cpuTitle', { pct: cpu.toFixed(1), cores: S.cpuTotalCores }) : '';
    parts.push(`<span data-style="background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:2px 8px;white-space:nowrap" title="${cpuTitle}">` +
      `<span class="tq-xs-muted">CPU </span>` +
      `<span data-style="color:${cpu > 80 ? 'var(--warn)' : 'var(--text)'};font-weight:600">${coresUsed}</span>` +
      (peakStr ? `<span class="tq-xs-muted"> ${i18n.t('metrics.peakSuffix', {v: peakStr})}</span>` : '') +
      `</span>`);
  } else if (peakCpu != null) {
    const peakStr = fmtCpu(peakCpu);
    parts.push(chip(i18n.t('runmetric.cpuPeak'), peakStr, null, 'var(--text2)'));
  }
  if (ram != null)
    parts.push(chip('RAM', `${ram.toFixed(1)} GiB`, peakRam != null ? peakRam.toFixed(1) + ' GiB' : null, ram > 0.5 ? 'var(--text)' : 'var(--text2)'));
  else if (peakRam != null)
    parts.push(chip(i18n.t('runmetric.ramPeak'), `${peakRam.toFixed(1)} GiB`, null, 'var(--text2)'));
  const wantVram = !!t.requires_gpu || (vram != null && vram > 0) || (peakVram != null && peakVram > 0);
  if (wantVram) {
    if (vram != null)
      parts.push(chip('VRAM', `${vram.toFixed(1)} GiB`, (peakVram != null && peakVram > 0) ? peakVram.toFixed(1) + ' GiB' : null, '#a855f7'));
    else if (peakVram != null && peakVram > 0)
      parts.push(chip(i18n.t('runmetric.vramPeak'), `${peakVram.toFixed(1)} GiB`, null, '#a855f7'));
    else
      parts.push(chip('VRAM', '0.0 GiB', null, '#a855f7'));
  }
  const gpu = t.current_gpu_util_pct;
  const avgGpu = t.avg_gpu_util_pct;
  if (gpu != null)
    parts.push(chip('GPU', `${gpu.toFixed(0)}%`, avgGpu != null ? i18n.t('runmetric.avgPct', { pct: avgGpu.toFixed(0) }) : null, '#f472b6'));
  else if (avgGpu != null)
    parts.push(chip(i18n.t('runmetric.gpuAvg'), `${avgGpu.toFixed(0)}%`, null, '#f472b6'));
  const power = gpuPowerText(t.gpu_power);
  if (power.text) parts.push(chip(escHtml(i18n.t('gpuPower.label')), escHtml(power.text), null, power.low ? 'var(--warn)' : 'var(--text2)'));
  const logCtx = Object.assign({
    runId: t.run_id,
    project: t.project,
    taskId: t.task_id,
  }, ctx || {});
  const logChips = _logChipsHtml(t, logCtx);
  if (logChips) parts.push(logChips);
  const isLive = (S.status && S.status.running || []).some(r => r.run_id === t.run_id);
  return parts.length ? parts.join('') : `<span class="tq-xs-muted">${isLive ? i18n.t('status.usagePending') : '—'}</span>`;
}

export function _computeGaugeModel() {
  const sys = (S.status && S.status.system) || {};
  const cfg = S.cfg || {};
  const cpuLimit = (sys.cpu_total_cores || 1) * (cfg.cpu_limit_pct || 50) / 100;
  const gpuLimit = (sys.gpu_vram_total_gib || 0) * (cfg.gpu_limit_pct || 100) / 100;
  const ramLimit = (sys.ram_total_gib || 0) * (cfg.ram_limit_pct || 50) / 100;
  const ramUsed = sys.ram_used_gib || 0;
  const ramTotal = sys.ram_total_gib || 0;
  let cpuUsed = 0, gpuUsed = 0;
  for (const t of ((S.status && S.status.running) || [])) {
    const r = t.resources || {};
    cpuUsed += r.cpu_cores || 1;
    gpuUsed += (t.current_vram_gib != null ? t.current_vram_gib : (r.gpu_vram_gib || 0));
  }
  const ramPct = ramTotal > 0 ? Math.min(100, ramUsed / ramTotal * 100) : 0;
  const ramColor = ramPct > 85 ? 'var(--fail)' : ramPct > 60 ? 'var(--warn)' : 'var(--ok)';
  return { sys, cfg, cpuLimit, gpuLimit, ramLimit, ramUsed, ramTotal, cpuUsed, gpuUsed, ramPct, ramColor };
}

/** In-place sidebar load, gauges and open metrics dialog — avoids innerHTML wipe that flashes the UI. */
export function _patchDashboardLive() {
  tqRefreshFitsNow();  // throttled; live ticks only keep the strip from going stale
  renderSideLoad();
  const g = _computeGaugeModel();
  const setText = (sel, text) => { const el = document.querySelector(sel); if (el) el.textContent = text; };
  const setWidth = (sel, pct) => { const el = document.querySelector(sel); if (el) el.style.width = pct + '%'; };
  const setColor = (sel, color) => { const el = document.querySelector(sel); if (el) el.style.color = color; };

  if (document.querySelector('#gauges [data-gauge="cpu"]')) {
    setText('#gauges [data-gauge="cpu"] [data-g="val"]', `${g.cpuUsed.toFixed(0)} / ${g.cpuLimit.toFixed(0)}`);
    setText('#gauges [data-gauge="cpu"] [data-g="sub"]', i18n.t('gauge.totalCores', {n: g.sys.cpu_total_cores || 0}));
    setWidth('#gauges [data-gauge="cpu"] [data-g="fill"]', Math.min(100, g.cpuUsed / Math.max(g.cpuLimit, 1) * 100));

    setText('#gauges [data-gauge="gpu"] [data-g="val"]', `${g.gpuUsed.toFixed(1)} / ${g.gpuLimit.toFixed(1)} GiB`);
    setText('#gauges [data-gauge="gpu"] [data-g="sub"]', g.sys.gpu_name || i18n.t('gauge.noGpu'));
    setWidth('#gauges [data-gauge="gpu"] [data-g="fill"]', g.gpuLimit ? Math.min(100, g.gpuUsed / g.gpuLimit * 100) : 0);

    setText('#gauges [data-gauge="ram"] [data-g="val"]', `${g.ramUsed.toFixed(1)} / ${g.ramLimit.toFixed(0)} GiB`);
    setColor('#gauges [data-gauge="ram"] [data-g="val"]', g.ramColor);
    setText('#gauges [data-gauge="ram"] [data-g="sub"]', i18n.t('dash.ramGauge', { total: g.ramTotal.toFixed(0), limit: (g.cfg.ram_limit_pct || 50) }));
    setWidth('#gauges [data-gauge="ram"] [data-g="fill"]', g.ramPct);

    setText('#gauges [data-gauge="queued"] [data-g="val"]', String(S.status.queued_count || 0));
    setText('#gauges [data-gauge="queued"] [data-g="sub"]', i18n.t('status.nRunning', { n: ((S.status && S.status.running) || []).length }));

    const rss = S.status.daemon_rss_mb;
    setText('#gauges [data-gauge="daemon"] [data-g="val"]', rss != null ? rss.toFixed(0) + ' MB' : '—');
    setText('#gauges [data-gauge="daemon"] [data-g="sub"]',
      (S.status.daemon_cpu_pct != null ? 'CPU ' + S.status.daemon_cpu_pct + '%' : '') + ' RSS');
    setWidth('#gauges [data-gauge="daemon"] [data-g="fill"]', Math.min(100, (rss || 0) / 5));
    tqRecordSparks();
  }

  const running = (S.status && S.status.running) || [];
  // Keep open metrics modal in sync without wiping unchanged DOM (avoids flash).
  const _mrid = getResourceModalRunId();
  if (_mrid != null) {
    const modal = document.getElementById('resource-modal');
    if (modal && modal.style.display !== 'none') {
      const cur = running.find(r => r.run_id === _mrid);
      if (cur) {
        const body = document.getElementById('resource-modal-body');
        if (body) {
          const html = _resourceModalBodyHtml(cur);
          if (body.dataset.lastHtml !== html) {
            body.innerHTML = html;
            body.dataset.lastHtml = html;
          }
        }
      }
    }
  }
}

export function _updateRunningTimes() { _patchDashboardLive(); }
