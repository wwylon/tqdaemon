// @ts-check
// Status badge, wait/error labels, resource tags, copy-name button and sort-header marks (small HTML helpers).
// Helpers are imported; i18n is the page's classic script.
import { escHtml } from './format.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';

export function badge(status, lastErrorCode, blockReason) {
  if (status === 'completed' && lastErrorCode === 'tq.run.negative') {
    // Expected "no" result (negative_exit_codes): completed, but visibly not a plain success.
    const t = globalThis.i18n ? globalThis.i18n.t('status.negativeTitle') : '';
    return `<span class="badge badge-completed badge-negative" title="${escHtml(t)}">${escHtml(globalThis.i18n ? globalThis.i18n.t('status.negative') : 'negative')}</span>`;
  }
  const waiting = status === 'queued' && lastErrorCode && String(lastErrorCode).startsWith('tq.block.');
  const label = waiting ? 'waiting' : status;
  let cls = waiting ? 'badge-waiting' : `badge-${String(status).replace(/[^A-Za-z0-9_-]/g, '')}`;
  if (waiting) {
    const kind = _waitKind(lastErrorCode, blockReason);
    if (kind === 'ok') cls += ' badge-waiting-ok';
    else if (kind === 'bad') cls += ' badge-waiting-bad';
    else cls += ' badge-waiting-attn';
  }
  const key = `filter.${label}`;
  const shown = globalThis.i18n ? globalThis.i18n.t(key) : key;
  return `<span class="badge ${cls}">${escHtml(shown === key ? label : shown)}</span>`;
}

/** Prefer human block_reason; never show a bare tq.* code as primary text.
 * Labels come from /static/error_labels.json (merged into i18n as errlabel.<code> at boot). */

const _WAIT_OK_CODES = new Set([
  'tq.block.resources', 'tq.block.exclusive', 'tq.block.exclusive_project', 'tq.block.mutex',
]);
const _WAIT_ATTN_CODES = new Set([
  'tq.block.frozen', 'tq.block.paused', 'tq.block.service_down', 'tq.block.service_vram',
  'tq.block.requires_paths', 'tq.block.vram_exceeds_system',
]);
export function _waitKind(code, reason) {
  const r = String(reason || '');
  const c = String(code || '');
  if (
    /dead dependency/i.test(r)
    || /\(not found\)/i.test(r)
    || /\[(failed|interrupted|stopped|disabled)\]/i.test(r)
  ) {
    return 'bad';
  }
  if (_WAIT_ATTN_CODES.has(c)) return 'attn';
  if (_WAIT_OK_CODES.has(c)) return 'ok';
  if (c === 'tq.block.deps') {
    if (/waiting on/i.test(r)) return 'ok';
    return 'attn';
  }
  if (c.startsWith('tq.block.')) return 'attn';
  return 'attn';
}
export function friendlyErrorText(code, reason) {
  const r = (reason || '').trim();
  if (r && !r.startsWith('tq.')) return r;
  if (code) {
    const key = 'errlabel.' + code;
    const labeled = i18n.t(key);
    if (labeled && labeled !== key) return labeled;
  }
  if (r) return r;
  return code || '';
}

/** C-038: short numeric wait chip (`VRAM 4.2`, `Cooling 82°C`, `Retry 30s`) from code+reason. */
export function blockerChip(code, reason) {
  const c = String(code || '');
  const r = String(reason || '');
  if (!c.startsWith('tq.block.') && !r) return '';
  let label = '';
  const cool = r.match(/GPU at\s+(\d+(?:\.\d+)?)\s*°?\s*C/i);
  if (c === 'tq.block.thermal' || cool) {
    const lim = r.match(/gpu_temp_max_c\s*=\s*(\d+(?:\.\d+)?)/i);
    if (cool && lim) {
      const open = Math.max(0, Number(lim[1]) - 3);
      label = `Cooling ${cool[1]}→${open}°C`;
    } else if (cool) label = `Cooling ${cool[1]}°C`;
    else label = 'Cooling';
  // Whole words only: every reason may end in `[est_ram=… est_vram=…]`, which names no blocker.
  } else if (!/\bRAM:/.test(r) && /\bVRAM\b|\bGPU:/.test(r) && /need\s+([\d.]+)/i.test(r)) {
    const need = r.match(/need\s+([\d.]+)/i);
    const free = r.match(/([\d.]+)\s+free/i);
    label = need && free ? `VRAM ${need[1]}/${free[1]}` : (need ? `VRAM ${need[1]}` : 'VRAM');
  } else if (/\bRAM\b/.test(r) && /need\s+([\d.]+)/i.test(r)) {
    const need = r.match(/need\s+([\d.]+)/i);
    const free = r.match(/([\d.]+)\s+free/i);
    label = need && free ? `RAM ${need[1]}/${free[1]}` : (need ? `RAM ${need[1]}` : 'RAM');
  } else if (c === 'tq.block.backoff' || /retry backoff/i.test(r)) {
    const sec = r.match(/(\d+)\s*s\s+left/i);
    label = sec ? `Retry ${sec[1]}s` : 'Retry';
  } else if (c === 'tq.block.pool' || /^pool /i.test(r)) {
    const m = r.match(/pool\s+([^\s:]+)/i);
    label = m ? `Pool ${m[1]}` : 'Pool';
  } else if (c.startsWith('tq.block.')) {
    label = c.slice('tq.block.'.length).replace(/_/g, ' ');
  }
  if (!label) return '';
  return `<span class="blocker-chip">${escHtml(label)}</span>`;
}

export function waitReasonHtml(t) {
  const code = t.last_error_code || '';
  const reason = t.block_reason || '';
  // Show context for queued/stopped/interrupted — not only soft waits
  if (!['queued', 'stopped', 'interrupted', 'failed', 'suspended', 'cancelled'].includes(t.status)) return '';
  if (!code && !reason) {
    if (t.status === 'suspended') {
      return `<div class="wait-reason wait-ok" title="${i18n.t('labels.checkpointed')}">${i18n.t('task.suspendedCooperative')}</div>`;
    }
    return '';
  }
  const text = friendlyErrorText(code, reason);
  if (!text) return '';
  const tip = [code, reason].filter(Boolean).join(' — ');
  const kind = _waitKind(code, reason);
  const kindCls = kind === 'ok' ? 'wait-ok' : (kind === 'bad' ? 'wait-bad' : 'wait-attn');
  const chip = t.status === 'queued' ? blockerChip(code, reason) : '';
  // Queued rows: hover asks the scheduler for the live "why" (components/whyhover.js).
  const why = t.status === 'queued' && t.project && t.task_id ? ` data-why="${escHtml(t.project + '/' + t.task_id)}"` : '';
  return `<div class="wait-reason ${kindCls}" title="${escHtml(tip)}"${why}>${chip}${escHtml(text)}</div>`;
}
export function res(resources, peakRam = null, peakVram = null) {
  const parts = [];
  if (resources) {
    if (resources.cpu_cores) parts.push(i18n.t('res.cpuN', { n: resources.cpu_cores }));
    if (resources.gpu_vram_gib) parts.push(i18n.t('res.gpuG', { n: resources.gpu_vram_gib }));
    if (resources.ram_gib) parts.push(i18n.t('res.ramG', { n: resources.ram_gib }));
  }
  const hasPeaks = peakRam !== null || peakVram;
  let resHtml = parts.length ? `<span class="res-tag">${parts.join(' ')}</span>` : (hasPeaks ? '' : '—');
  if (hasPeaks) {
    const peaks = [];
    if (peakRam !== null) peaks.push(i18n.t('res.ramG', { n: peakRam.toFixed(1) }));
    if (peakVram) peaks.push(i18n.t('res.vramG', { n: peakVram.toFixed(1) }));
    resHtml += `<div data-style="font-size:10px;color:var(--muted);margin-top:2px;">${escHtml(i18n.t('res.peak', { list: peaks.join(' / ') }))}</div>`;
  }
  return resHtml || '—';
}

export function _taskCopyIconBtn(project, taskId) {
  const title = escHtml(i18n.t('task.copyNameTitle'));
  return `<button type="button" class="task-copy-btn" title="${title}" aria-label="${title}" data-click="${tqAct([['copyTaskName', String(project), String(taskId), TQ_THIS]])}" data-click-stop><svg width="12" height="12" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M4 1.5h7A1.5 1.5 0 0 1 12.5 3V4h.5A1.5 1.5 0 0 1 14 5.5v7A1.5 1.5 0 0 1 12.5 14h-7A1.5 1.5 0 0 1 4 12.5V12H3.5A1.5 1.5 0 0 1 2 10.5v-7A1.5 1.5 0 0 1 3.5 2H4v-.5zm1 1.5v8h7v-8H5zm-2 2v7h.5v-7H3z"/></svg></button>`;
}

// ---- Sort helpers ----

export function _updateSortTh(prefix, field, dir) {
  ['priority','yaml_num','status','run_id','started_at','finished_at','duration','enqueued_at','task_id','project','description'].forEach(f => {
    const el = document.getElementById(`${prefix}th-${f}`);
    if (!el) return;
    el.classList.remove('sort-asc','sort-desc');
    if (f === field) el.classList.add(dir > 0 ? 'sort-asc' : 'sort-desc');
  });
}

/** A queued task the scheduler is holding until someone approves it. */
export function needsApproval(t) {
  return t.status === 'queued' && t.last_error_code === 'tq.block.approval';
}
