// @ts-check
// Big version of the small curves in the task panel: every value of the run (GET /api/runs/<id>/series), earlier runs
// dashed, step / epoch / time across, smoothing, log scale, drag to zoom. Helpers are imported; i18n is the page's.
import { S } from '../core/state.js';
import { fetchJson, latest } from '../core/api.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';
import { escHtml, dur } from '../util/format.js';
import { linePath, nearest, niceTicks, scale, shortNum, smooth } from '../util/chart.js';

let W = 940, H = 440;  // drawing size; smaller on a phone, so the axis texts stay readable
const PAD = { l: 64, r: 28, t: 14, b: 34 };
const _AXES = ['step', 'epoch', 'time', 'run', 'n'];
const _LIVE_MS = 10000;
const _RUN_COLORS = 4;  // .mc-run0 ... .mc-run3 in app.css

const t = (key, vars) => i18n.t('metricChart.' + key, vars);
const _fresh = () => ({
  title: '', sub: '', runId: 0, key: '', axis: '', smooth: 0, log: false, live: false, note: '',
  /** @type {Record<string, any>} */ metrics: {},
  /** @type {{run_id: number, on: boolean, metrics: Record<string, any> | null, failed?: boolean}[]} */ others: [],
  /** @type {number[] | null} */ zoom: null,
  hover: /** @type {number | null} */ (null), dragFrom: /** @type {number | null} */ (null),
  geo: /** @type {any} */ (null), timer: 0,
});
let _m = _fresh();

/** The points of one metric for an axis, in rising order; values without a position are left out. */
export function axisPoints(metric, axis) {
  if (!metric || !metric[axis]) return { x: [], v: [] };
  const rows = metric[axis].map((x, i) => [x, metric.v[i]]).filter(p => p[0] != null && Number.isFinite(p[1]));
  rows.sort((a, b) => a[0] - b[0]);
  return { x: rows.map(p => p[0]), v: rows.map(p => p[1]) };
}

/** Axes this metric can be drawn on: only those whose value changes. */
export function axesOf(metric) {
  const usable = _AXES.filter(a => metric && metric[a] && new Set(metric[a].filter(x => x != null)).size > 1);
  return usable.length > 1 ? usable.filter(a => a !== 'n') : usable;
}

function _dialog() {
  let el = /** @type {HTMLDialogElement | null} */ (document.getElementById('metric-dialog'));
  if (el) return el;
  el = document.createElement('dialog');
  el.id = 'metric-dialog';
  el.className = 'metric-dialog';
  el.addEventListener('close', () => { clearTimeout(_m.timer); _m = _fresh(); });
  el.addEventListener('click', e => { if (e.target === el) el.close(); });
  el.addEventListener('keydown', e => {
    e.stopPropagation();  // the panel below must not react to Escape or shortcuts
    if (/** @type {HTMLElement} */ (e.target).closest('input, select')) return;
    const move = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key];
    if (!move) return;
    e.preventDefault();
    const keys = Object.keys(_m.metrics);
    tqMetricPick(keys[(keys.indexOf(_m.key) + move + keys.length) % keys.length]);
  });
  document.body.appendChild(el);
  return el;
}

/** Open the big chart of the drawer task's latest run at metric `key`. */
export async function tqOpenMetricChart(key) {
  const task = S.drawerTask;
  if (!task || !task.run_id) return;
  _m = { ..._fresh(), key, title: `${task.project}/${task.task_id}`, runId: Number(task.run_id), note: i18n.t('status.loading') };
  _m.sub = i18n.t('common.runNo', { id: task.run_id });
  _paint();
  const dlg = _dialog();
  if (!dlg.open) dlg.showModal();
  await _load(true);
  const runs = await fetchJson(`/api/tasks/${encodeURIComponent(task.project)}/${encodeURIComponent(task.task_id)}/runs?limit=6`, 8000, true);
  if (_m.runId !== Number(task.run_id)) return;
  _m.others = ((runs && runs.runs) || []).filter(r => Number(r.run_id) < _m.runId).slice(0, _RUN_COLORS)
    .map(r => ({ run_id: Number(r.run_id), on: false, metrics: null }));
  if (_m.others.length) await tqMetricCompare(_m.others[0].run_id); else _paint();
}

/** The peak-RAM curve: one point per run. */
export function tqOpenPeakRamChart() {
  const task = S.drawerTask, peak = S.drawerPeakRam;
  if (!task || !peak) return;
  const key = i18n.t('drawer.peakRamRuns');
  _m = { ..._fresh(), key, title: `${task.project}/${task.task_id}`, axis: 'run',
    metrics: { [key]: { v: peak.points.map(p => p[1]), run: peak.points.map(p => p[0]) } } };
  _paint();
  const dlg = _dialog();
  if (!dlg.open) dlg.showModal();
}

async function _load(first) {
  const live = latest('metric-chart'), id = _m.runId;
  const asked = performance.now();
  const d = await fetchJson(`/api/runs/${id}/series`, 20000, true);
  if (!live() || _m.runId !== id) return;
  if (!d || !d.metrics) { if (first) { _m.note = t('failed'); _paint(); } else _again(_LIVE_MS); return; }
  _m.metrics = d.metrics;
  _m.live = d.status === 'running';
  _m.note = [d.source === 'stored' ? t('storedOnly') : (d.partial ? t('partial') : ''), d.time_estimated ? t('timeEstimated') : ''].filter(Boolean).join(' ');
  if (!_m.metrics[_m.key]) _m.key = Object.keys(_m.metrics)[0] || '';
  if (!_m.key) _m.note = t('none');
  _paint();
  if (_m.live) _again(Math.max(_LIVE_MS, 20 * (performance.now() - asked)));  // a huge log is read less often
}

function _again(ms) {
  clearTimeout(_m.timer);
  _m.timer = window.setTimeout(() => {
    if (document.hidden || _m.dragFrom != null || _dialog().querySelector('input:active')) _again(1000);
    else _load(false);
  }, ms);
}

export function tqMetricPick(key) { _m.key = key; _m.zoom = null; _m.hover = null; _paint('pick:' + key); }
export function tqMetricAxis(el) { _m.axis = el.value; _m.zoom = null; _paint('axis'); }
export function tqMetricSmooth(el) { _m.smooth = Number(el.value) || 0; _paintMain(); }  // not the slider itself: it is being dragged
export function tqMetricLog() { _m.log = !_m.log; _paint('log'); }
export function tqMetricWhole() { _m.zoom = null; _paint('whole'); }
export function tqMetricClose() { _dialog().close(); }

export async function tqMetricCompare(runId) {
  const o = _m.others.find(x => x.run_id === runId);
  if (!o) return;
  o.on = !o.on;
  if (o.on && !o.metrics) {
    const d = await fetchJson(`/api/runs/${runId}/series`, 20000, true);
    if (!_m.others.includes(o)) return;
    o.metrics = (d && d.metrics) || {};
  }
  _paint('run:' + runId);
}

function _axis() {
  const can = axesOf(_m.metrics[_m.key]);
  return can.includes(_m.axis) ? _m.axis : (can[0] || 'n');
}

const _xText = (axis, x) => (axis === 'time' ? dur(x) : (axis === 'run' ? '#' + x : shortNum(x)));

/** Everything the chart draws, for one metric. */
function _model() {
  const axis = _axis();
  const own = axisPoints(_m.metrics[_m.key], axis);
  const others = _m.others.map((o, i) => ({ id: o.run_id, i, on: o.on, ...axisPoints(o.on && o.metrics ? o.metrics[_m.key] : null, axis) }));
  // The whole range of every run shown: a resumed run goes on where the one before it ended.
  const ends = [own, ...others].filter(s => s.x.length).flatMap(s => [s.x[0], s.x[s.x.length - 1]]);
  const [x0, x1] = _m.zoom || [Math.min(...ends), Math.max(...ends)];
  const cut = s => {  // one point beyond each edge, so lines run to the border
    const vals = smooth(s.v, Math.min(_m.smooth, Math.floor(s.v.length / 8))), out = [];
    s.x.forEach((x, i) => { if ((s.x[i + 1] ?? x) >= x0 && (s.x[i - 1] ?? x) <= x1) out.push([x, vals[i], s.v[i]]); });
    return out;
  };
  const main = cut(own), rest = others.map(o => ({ ...o, pts: cut(o) }));
  const seen = main.concat(...rest.map(o => o.pts)).filter(p => p[0] >= x0 && p[0] <= x1).flatMap(p => [p[1], p[2]]);
  const canLog = seen.length > 0 && Math.min(...seen) > 0;
  return { axis, own, main, rest, x0, x1, canLog, log: _m.log && canLog, lo: Math.min(...seen), hi: Math.max(...seen) };
}

function _svg(d) {
  const f = d.log ? Math.log10 : (v => v);
  let lo = f(d.lo), hi = f(d.hi);
  const room = (hi - lo) * 0.05 || Math.abs(hi) * 0.05 || 1;
  lo -= room; hi += room;
  const X = scale(d.x0, d.x1, PAD.l, W - PAD.r), Yf = scale(lo, hi, H - PAD.b, PAD.t), Y = v => Yf(f(v));
  _m.geo = { ...d, X, Y };
  const yt = niceTicks(lo, hi, 6), xt = niceTicks(d.x0, d.x1, W < 700 ? 4 : 7);
  const line = (pts, k) => linePath(pts.map(p => [X(p[0]), Y(p[k])]));
  return `<svg id="metric-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="${escHtml(t('aria', { name: _m.key, v: shortNum(d.own.v[d.own.v.length - 1]) }))}">
    <defs><clipPath id="metric-clip"><rect x="${PAD.l}" y="0" width="${W - PAD.l - PAD.r}" height="${H - PAD.b + 2}"/></clipPath></defs>
    ${yt.map(v => `<line class="mc-grid" x1="${PAD.l}" x2="${W - PAD.r}" y1="${Yf(v).toFixed(1)}" y2="${Yf(v).toFixed(1)}"/><text class="mc-axis" x="${PAD.l - 8}" y="${(Yf(v) + 4).toFixed(1)}" text-anchor="end">${escHtml(shortNum(d.log ? Math.pow(10, v) : v))}</text>`).join('')}
    ${xt.map(v => `<text class="mc-axis" x="${X(v).toFixed(1)}" y="${H - 10}" text-anchor="middle">${escHtml(_xText(d.axis, v))}</text>`).join('')}
    <g clip-path="url(#metric-clip)">${d.rest.map(o => (o.pts.length ? `<path class="mc-other mc-run${o.i}" d="${line(o.pts, 1)}"/>` : '')).join('')}
    ${_m.smooth ? `<path class="mc-raw" d="${line(d.main, 2)}"/>` : ''}<path class="mc-line" d="${line(d.main, 1)}"/></g>
    <g id="metric-hover"></g></svg>`;
}

/** Hover line, dot and the dragged area; the values go to the read-out above the chart. */
function _paintHover() {
  const g = document.getElementById('metric-hover'), read = document.getElementById('metric-read');
  if (!g || !_m.geo) return;
  const { X, Y, main, rest, axis } = _m.geo;
  if (_m.hover == null || !main.length) { g.innerHTML = ''; if (read) read.textContent = ''; return; }
  const line = [main, ...rest.map(o => o.pts)].find(p => p.length && p[0][0] <= _m.hover && _m.hover <= p[p.length - 1][0]) || main;
  const at = line[nearest(line.map(p => p[0]), _m.hover)];
  let html = `<line class="mc-cursor" x1="${X(at[0])}" x2="${X(at[0])}" y1="${PAD.t}" y2="${H - PAD.b}"/><circle class="mc-dot" cx="${X(at[0])}" cy="${Y(at[1])}" r="4.5"/>`;
  if (_m.dragFrom != null) {
    const a = X(Math.min(_m.dragFrom, _m.hover)), b = X(Math.max(_m.dragFrom, _m.hover));
    html = `<rect class="mc-sel" x="${a}" y="${PAD.t}" width="${b - a}" height="${H - PAD.b - PAD.t}"/>` + html;
  }
  g.innerHTML = html;
  const where = `${t('axis.' + axis)} ${_xText(axis, at[0])}`;
  const parts = [line === main ? `${where}: ${shortNum(at[2])}` : where];
  rest.filter(o => o.pts.length && o.x[0] <= at[0] && at[0] <= o.x[o.x.length - 1]).forEach(o => {
    const p = o.pts[nearest(o.pts.map(q => q[0]), at[0])];
    parts.push(`#${o.id}: ${shortNum(p[2])}`);
  });
  if (read) read.textContent = parts.join('  ·  ');
}

function _wire() {
  const svg = /** @type {SVGSVGElement | null} */ (/** @type {unknown} */ (document.getElementById('metric-svg')));
  if (!svg) return;
  const xAt = e => {
    const r = svg.getBoundingClientRect(), { x0, x1 } = _m.geo;
    const px = (e.clientX - r.left) / r.width * W;
    return Math.min(x1, Math.max(x0, x0 + (px - PAD.l) / (W - PAD.l - PAD.r) * (x1 - x0)));
  };
  svg.onpointermove = e => { _m.hover = xAt(e); _paintHover(); };
  svg.onpointerleave = () => { if (_m.dragFrom == null) { _m.hover = null; _paintHover(); } };
  svg.onpointerdown = e => { e.preventDefault(); try { svg.setPointerCapture(e.pointerId); } catch (_) {} _m.dragFrom = _m.hover = xAt(e); };
  svg.onpointercancel = () => { _m.dragFrom = null; _paintHover(); };
  svg.onpointerup = e => {
    const from = _m.dragFrom, to = xAt(e);
    _m.dragFrom = null;
    if (from != null && Math.abs(to - from) > (_m.geo.x1 - _m.geo.x0) * 0.02) {
      _m.zoom = [Math.min(from, to), Math.max(from, to)];
      _m.hover = null;
      _paint();
    } else _paintHover();
  };
}

function _spark(metric) {
  const v = metric.v.length > 60 ? metric.v.filter((_, i) => i % Math.ceil(metric.v.length / 60) === 0) : metric.v;
  if (v.length < 2) return '';
  const lo = Math.min(...v), X = scale(0, v.length - 1, 1, 71), Y = scale(lo, Math.max(...v), 23, 3);
  return `<svg width="72" height="26" viewBox="0 0 72 26" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.5" d="${linePath(v.map((x, i) => [X(i), Y(x)]))}"/></svg>`;
}

function _stats(d) {
  const { x, v } = d.own;
  if (!v.length) return '';
  let lo = 0, hi = 0;
  v.forEach((n, i) => { if (n < v[lo]) lo = i; if (n > v[hi]) hi = i; });
  const at = i => `<span class="mc-muted">${escHtml(t('at', { axis: t('axis.' + d.axis), x: _xText(d.axis, x[i]) }))}</span>`;
  const end = x[x.length - 1];
  const prev = d.rest.find(o => o.x.length && o.x[0] <= end && end <= o.x[o.x.length - 1]);
  const before = prev ? `<span><span class="mc-muted">${escHtml(t('before', { id: prev.id }))}</span> <b>${escHtml(shortNum(prev.v[nearest(prev.x, end)]))}</b></span>` : '';
  return `<span><span class="mc-muted">${escHtml(t(_m.live ? 'now' : 'last'))}</span> <b class="mc-big">${escHtml(shortNum(v[v.length - 1]))}</b></span>
    <span><span class="mc-muted">${escHtml(t('lowest'))}</span> <b>${escHtml(shortNum(v[lo]))}</b> ${at(lo)}</span>
    <span><span class="mc-muted">${escHtml(t('highest'))}</span> <b>${escHtml(shortNum(v[hi]))}</b> ${at(hi)}</span>${before}`;
}

/** Values, chart and the runs to compare with. */
function _paintMain(d = _m.metrics[_m.key] ? _model() : null) {
  const el = _dialog().querySelector('.mc-main');
  if (!el) return;
  const drawn = d && d.own.x.length > 1;
  _m.geo = null;
  el.innerHTML = `${d ? `<div class="mc-stats">${_stats(d)}<span id="metric-read"></span></div>` : ''}
        ${drawn ? _svg(d) : (d ? `<p class="empty">${escHtml(t('onePoint'))}</p>` : '')}
        <div class="mc-foot">${_m.others.length ? `<span class="mc-muted">${escHtml(t('compare'))}</span>` + _m.others.map((o, i) =>
          _btn('run:' + o.run_id, [['tqMetricCompare', o.run_id]], '#' + o.run_id + (o.on && o.metrics && !o.metrics[_m.key] ? ' ' + t('noData') : ''), o.on).replace('class="', `class="mc-run${i} mc-run `)).join('') : ''}
          ${drawn ? `<span class="mc-muted mc-hint">${escHtml(t('dragHint'))}</span>` : ''}</div>
        ${_m.note ? `<p class="mc-muted" role="status">${escHtml(_m.note)}</p>` : ''}`;
  _wire();
  _paintHover();
}

function _btn(k, call, label, on = false, off = false) {
  return `<button type="button" class="cfg-btn${on ? ' mc-on' : ''}" data-k="${k}"${on || k === 'log' ? ` aria-pressed="${on}"` : ''}${off ? ' disabled' : ''} data-click="${tqAct(call)}">${escHtml(label)}</button>`;
}

function _paint(focus = '') {
  const phone = window.innerWidth < 700;
  W = phone ? 420 : 940;
  H = phone ? 320 : 440;
  const el = _dialog();
  const back = focus || (el.contains(document.activeElement) ? (document.activeElement && document.activeElement.getAttribute('data-k')) || '' : '');
  const metric = _m.metrics[_m.key];
  const d = metric ? _model() : null;
  const axes = axesOf(metric), axis = d ? d.axis : '';
  el.setAttribute('aria-label', _m.key || t('title'));
  el.innerHTML = `<div class="mc-head"><div class="mc-title"><h2>${escHtml(_m.key || t('title'))}</h2><p>${escHtml([_m.title, _m.sub, _m.live ? t('running') : ''].filter(Boolean).join(' · '))}</p></div>
      ${axes.length > 1 ? `<label>${escHtml(t('across'))} <select data-k="axis" data-change="${tqAct([['tqMetricAxis', TQ_THIS]])}">${axes.map(a => `<option value="${a}"${a === axis ? ' selected' : ''}>${escHtml(t('axis.' + a))}</option>`).join('')}</select></label>` : ''}
      <label>${escHtml(t('smooth'))} <input type="range" min="0" max="20" value="${_m.smooth}" data-k="smooth" data-input="${tqAct([['tqMetricSmooth', TQ_THIS]])}"></label>
      ${_btn('log', [['tqMetricLog']], t('log'), !!(d && d.log), !(d && d.canLog))}
      ${_btn('whole', [['tqMetricWhole']], t('whole'), false, !_m.zoom)}
      <button type="button" class="cfg-btn" data-k="close" aria-label="${escHtml(i18n.t('btn.close'))}" data-click="${tqAct([['tqMetricClose']])}">✕</button></div>
    <div class="mc-body">${Object.keys(_m.metrics).length > 1 ? `<nav class="mc-list" aria-label="${escHtml(t('list'))}">${Object.entries(_m.metrics).map(([k, m]) =>
      `<button type="button" class="${k === _m.key ? 'mc-on' : ''}" aria-pressed="${k === _m.key}" data-k="pick:${escHtml(k)}" data-click="${tqAct([['tqMetricPick', k]])}"><span><i>${escHtml(k)}</i><b>${escHtml(shortNum(m.v[m.v.length - 1]))}</b></span>${_spark(m)}</button>`).join('')}</nav>` : ''}
      <div class="mc-main"></div></div>`;
  _paintMain(d);
  if (back) {
    const f = Array.from(el.querySelectorAll('[data-k]')).find(x => x.getAttribute('data-k') === back);
    if (f) /** @type {HTMLElement} */ (f).focus({ preventScroll: true });
  }
}
