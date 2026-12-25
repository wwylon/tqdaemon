// @ts-check
// Timeline tab: per-project Gantt of running/queued/cron bars as inline SVG.
// The last good payload is module-local so a failed poll keeps the previous chart (marked stale).
import { escHtml, dur } from '../util/format.js';
import { projColor } from '../util/projcolor.js';
import { act as tqAct, EVENT as TQ_EVENT } from '../core/actions.js';
import { _showPageEmpty, tqLoop, tqProjectQuery } from '../core/loader.js';
import { fetchJson as _fetchJson } from '../core/api.js';

const _TL_COLOR = {
  running: '#ff7a33', completed: '#34d399', failed: '#f87171', queued: '#60a5fa',
  interrupted: '#94a3b8', stopped: '#94a3b8', suspended: '#fbbf24', unknown: '#94a3b8',
  cron: '#34d399',
};
const _TL_TIMEOUT_MS = 30000;
let _tlLast = null;       // last good payload (kept on failure)
let _tlStale = false;
export function _tlClock(d) {
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}
export function _tlDay(d) {
  return d.toLocaleDateString([], { weekday: 'short', day: 'numeric' });
}
export function _tlAt(iso, ref) {
  // HH:MM, prefixed by the weekday/day when it differs from the reference day.
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const r = ref ? new Date(ref) : new Date();
  const same = d.toDateString() === r.toDateString();
  return same ? _tlClock(d) : _tlDay(d) + ' ' + _tlClock(d);
}
export function _tlTicks(startMs, spanSec) {
  const h = spanSec / 3600;
  const stepMin = h <= 2 ? 15 : h <= 6 ? 30 : h <= 24 ? 120 : h <= 72 ? 360 : 1440;
  const stepMs = stepMin * 60000;
  const d0 = new Date(startMs);
  const mid = new Date(d0.getFullYear(), d0.getMonth(), d0.getDate()).getTime();
  const out = [];
  for (let t = mid + Math.ceil((startMs - mid) / stepMs) * stepMs; t <= startMs + spanSec * 1000; t += stepMs) out.push(t);
  return out;
}
export function loadTimeline(auto) {
  // auto=true comes from the periodic dashboard refresh and is rate-limited;
  // everything else (tab switch, Refresh, hours/project change, post-action) is immediate.
  return tqLoop('timeline', _loadTimelineNow, { minGapMs: 15000, force: !auto });
}
export async function _loadTimelineNow() {
  const hours = /** @type {any} */ ((document.getElementById('tl-hours') || {})).value || '1';
  const q = tqProjectQuery();
  const url = '/api/timeline' + (q ? q + '&' : '?') + 'hours=' + encodeURIComponent(hours);
  const data = await _fetchJson(url, _TL_TIMEOUT_MS, false);
  const ok = !!(data && Array.isArray(data.bars));
  _tlStale = !ok;
  if (ok) _tlLast = data;
  _renderTimeline(ok ? data : _tlLast, hours);
  return ok;
}
const _TL_NS_ORDER = ['paused', 'frozen', 'dead_dep', 'deps_unmet', 'beyond_window'];
/** "N queued not on the timeline" (collapsible, grouped by reason); '' when nothing is hidden. */
export function _tlNotShownHtml(list) {
  if (!Array.isArray(list) || !list.length) return '';
  const groups = {};
  for (const x of list) (groups[x.reason] = groups[x.reason] || []).push(x);
  const keys = Object.keys(groups).sort((a, b) => _TL_NS_ORDER.indexOf(a) - _TL_NS_ORDER.indexOf(b));
  let html = `<details class="tl-notshown"><summary>${escHtml(i18n.t('tl.notShown', { n: list.length }))}</summary>`;
  for (const k of keys) {
    html += `<div class="tl-ns-group"><b>${escHtml(i18n.t('tl.ns.' + k))}</b> (${groups[k].length})<ul>`;
    for (const x of groups[k]) {
      const click = tqAct([['tqOpenDrawer', String(x.project), String(x.task_id)]]);
      html += `<li><a href="#" data-click="${click}">${escHtml(x.project + '/' + x.task_id)}</a>`
        + (x.detail ? ` <span class="tl-axis">${escHtml(i18n.t('tl.ns.waitsOn', { dep: x.detail }))}</span>` : '') + '</li>';
    }
    html += '</ul></div>';
  }
  return html + '</details>';
}

const _tlH = v => Number(v || 0).toFixed(1);
/** Expected CPU, GPU and running time per project (foldable); '' without a forecast. */
export function _tlUsageHtml(usage, windowStart, open) {
  if (!usage || !usage.projects || !usage.projects.length) return '';
  const T = usage.totals;
  const row = (name, r, done) => `<tr><td>${name}</td><td class="num">${r.tasks}</td><td class="num">${_tlH(r.run_hours)}</td>`
    + `<td class="num">${_tlH(r.cpu_hours)}</td><td class="num">${_tlH(r.gpu_hours)}</td><td>${done}</td></tr>`;
  const rows = usage.projects.map(r => {
    const guess = r.uncertain ? `<span title="${escHtml(i18n.t('tl.usage.guess'))}">~</span>` : '';
    const dot = `<span class="usage-dot" data-style="background:${projColor(r.project)}"></span>`;
    const done = r.beyond_window ? i18n.t('tl.usage.later') : _tlAt(r.end_at, windowStart);
    return row(dot + guess + escHtml(r.project), r, escHtml(done));
  }).join('');
  const head = ['usage.thProject', 'tl.usage.tasks', 'usage.thTime', 'usage.thCpuHours', 'usage.thGpuBusy', 'tl.usage.done']
    .map((k, i) => `<th${i > 0 && i < 5 ? ' class="num"' : ''}>${escHtml(i18n.t(k))}</th>`).join('');
  const sum = i18n.t('tl.usage.title', { cpu: _tlH(T.cpu_hours), gpu: _tlH(T.gpu_hours), time: _tlH(T.run_hours) });
  const notes = [];
  if (usage.projects.some(r => r.uncertain)) notes.push('~ ' + i18n.t('tl.usage.guess'));
  if (usage.not_included) notes.push(i18n.t('tl.usage.notIncluded', { n: usage.not_included }));
  return `<details class="tl-usage"${open ? ' open' : ''}><summary>${escHtml(sum)}</summary>`
    + `<div class="table-responsive"><table class="usage-table"><thead><tr>${head}</tr></thead><tbody>${rows}`
    + `${row(`<b>${escHtml(i18n.t('tl.usage.total'))}</b>`, T, '')}</tbody></table></div>`
    + notes.map(n => `<div class="usage-note">${escHtml(n)}</div>`).join('') + '</details>';
}

/** Cores and GPU in use over the window, on the same time axis as the bars. */
export function _tlLoadSvg(load, x0, plotW, span, top) {
  if (!load || !load.cores || !load.cores.length) return '';
  const strip = (values, max, y, h, cls, label, tip) => {
    let out = `<text x="4" y="${y + h - 5}" class="tl-label">${escHtml(label)}</text>`;
    values.forEach((v, i) => {
      if (v <= 0) return;
      const x = x0 + (i * load.step_sec / span) * plotW;
      const w = Math.min(load.step_sec / span * plotW, x0 + plotW - x);
      const bh = Math.max(1, Math.min(1, v / max) * h);
      if (w > 0) out += `<rect class="${cls}" x="${x.toFixed(1)}" y="${(y + h - bh).toFixed(1)}" width="${w.toFixed(1)}" height="${bh.toFixed(1)}"><title>${escHtml(tip(v))}</title></rect>`;
    });
    return out + `<line class="tl-grid" x1="${x0}" y1="${y + h}" x2="${x0 + plotW}" y2="${y + h}"/>`;
  };
  return strip(load.cores, load.threads, top, 26, 'tl-load-cpu', i18n.t('tl.load.cpu', { n: load.threads }), v => i18n.t('tl.load.cpuTip', { v: v.toFixed(1), n: load.threads }))
    + strip(load.gpu, 1, top + 32, 14, 'tl-load-gpu', i18n.t('tl.load.gpu'), v => i18n.t('tl.load.gpuTip', { v: Math.round(v * 100) }));
}

export function _renderTimeline(data, hours) {
  const host = document.getElementById('tl-scroll');
  const bunchEl = document.getElementById('tl-bunch');
  const staleEl = document.getElementById('tl-stale');
  if (staleEl) {
    staleEl.hidden = !_tlStale;
    staleEl.textContent = i18n.t('tl.stale');
  }
  if (!host || !data) return;
  const nsEl = document.getElementById('tl-notshown');
  if (nsEl) nsEl.innerHTML = _tlNotShownHtml(data.not_shown);
  const usageEl = document.getElementById('tl-usage');
  if (usageEl) {
    const was = usageEl.querySelector && /** @type {HTMLDetailsElement | null} */ (usageEl.querySelector('details'));
    usageEl.innerHTML = _tlUsageHtml(data.usage, data.window_start, was ? was.open : false);
  }
  const bars = data.bars || [];
  _showPageEmpty('tl-empty', 'tl-scroll', bars.length === 0);
  if (bunchEl) {
    if (data.bunch_end_at && bars.length) {
      const tpl = i18n.t('tl.drainedAt');
      let txt = tpl.replace('{time}', _tlAt(data.bunch_end_at, data.window_start));
      if (data.truncated) txt += ' · ' + (data.total_bars + ' ' + (i18n.t('tl.tasks')));
      bunchEl.textContent = txt;
      bunchEl.hidden = false;
    } else {
      bunchEl.hidden = true;
      bunchEl.textContent = '';
    }
  }
  if (!bars.length) { host.innerHTML = ''; return; }
  const span = Number(data.span_sec) || (Number(hours) * 3600);
  const startMs = new Date(data.window_start).getTime();
  const labelW = 300;
  const plotW = Math.max(720, Math.min(1400, Math.round(span / 60)));
  const endPad = 70;
  const loadH = data.load && bars.length ? 54 : 0;
  const hdrH = 22 + loadH;
  const rowH = 22;
  const h = hdrH + bars.length * rowH + 8;
  const ticks = _tlTicks(startMs, span);
  let svg = `<svg class="tl-svg" width="${labelW + plotW + endPad}" height="${h}" role="img">`;
  ticks.forEach(t => {
    const x = labelW + ((t - startMs) / 1000 / span) * plotW;
    const d = new Date(t);
    const midnight = d.getHours() === 0 && d.getMinutes() === 0;
    const lbl = midnight ? _tlDay(d) : _tlClock(d);
    svg += `<line class="tl-grid" x1="${x.toFixed(1)}" y1="20" x2="${x.toFixed(1)}" y2="${h - 4}"/>`;
    if (x - labelW > 90) svg += `<text class="tl-axis" x="${x.toFixed(1)}" y="14" text-anchor="middle">${escHtml(lbl)}</text>`;
  });
  svg += `<text class="tl-axis tl-now" x="${labelW}" y="14" text-anchor="start">${escHtml((i18n.t('tl.axisNow')) + ' ' + _tlClock(new Date(startMs)))}</text>`;
  svg += `<line class="tl-grid tl-nowline" x1="${labelW}" y1="20" x2="${labelW}" y2="${h - 4}"/>`;
  svg += `<line class="tl-grid" x1="${labelW}" y1="${hdrH - 2}" x2="${labelW + plotW}" y2="${hdrH - 2}"/>`;
  svg += _tlLoadSvg(loadH ? data.load : null, labelW, plotW, span, 24);
  bars.forEach((b, i) => {
    const y = hdrH + i * rowH;
    const x = labelW + (Number(b.start_sec) / span) * plotW;
    const w = Math.max(4, ((Number(b.end_sec) - Number(b.start_sec)) / span) * plotW);
    const fill = b.kind === 'cron' ? _TL_COLOR.cron
      : (_TL_COLOR[b.status] || _TL_COLOR[b.kind] || '#94a3b8');
    const label = (b.project ? b.project + '/' : '') + b.task_id;
    const labelTrunc = label.length > 26 ? label.slice(0, 25) + '…' : label;
    const est = b.estimate_source && b.estimate_source !== 'history' ? '~' : '';
    const range = (b.start_at && b.end_at)
      ? _tlAt(b.start_at, data.window_start) + '–' + est + _tlAt(b.end_at, b.start_at) : '';
    const tip = [
      label,
      b.kind || '',
      b.status || '',
      range,
      'est ' + dur(b.duration_sec) + ' (' + (b.estimate_source || '?') + ')',
      b.cpu_hours != null ? i18n.t('tl.tipUsage', { cores: b.cores.toFixed(1), cpu: b.cpu_hours.toFixed(1), gpu: b.gpu_hours.toFixed(1) }) : '',
      b.priority != null ? 'prio ' + b.priority : '',
      b.clipped ? 'clipped' : '',
    ].filter(Boolean).join(' · ');
    const can = b.project && b.task_id;
    const attrs = can
      ? ` data-click="${tqAct([['tqOpenDrawer', String(b.project), String(b.task_id)]])}" data-contextmenu="${tqAct([['showDagCtxMenu', TQ_EVENT, String(b.project), String(b.task_id), b.status || '', {timeline: true, priority: Number(b.priority) || 0}]])}" data-style="cursor:pointer"`
      : '';
    svg += `<rect x="0" y="${y}" width="${labelW + plotW + endPad}" height="${rowH}" fill="transparent"${attrs}/>`;
    svg += `<text x="4" y="${y + 14}" class="tl-label" data-style="fill:${projColor(b.project)}"${attrs}>${escHtml(labelTrunc)}</text>`;
    if (range) svg += `<text x="${labelW - 6}" y="${y + 14}" class="tl-axis" text-anchor="end"${attrs}>${escHtml(range)}</text>`;
    svg += `<rect x="${x.toFixed(1)}" y="${y + 4}" width="${w.toFixed(1)}" height="14" rx="3" fill="${fill}" stroke="${projColor(b.project)}" stroke-width="2" opacity="${b.kind === 'running' ? '0.9' : '0.7'}"${attrs}><title>${escHtml(tip)}</title></rect>`;
    if (b.end_at) {
      const ex = x + w + 4;
      svg += `<text class="tl-axis" x="${ex.toFixed(1)}" y="${y + 15}"${attrs}>${escHtml('→ ' + est + _tlAt(b.end_at, b.start_at))}</text>`;
    }
  });
  svg += '</svg>';
  host.innerHTML = svg;
}
