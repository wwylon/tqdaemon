// @ts-check
// Usage tab: CPU, GPU and running time per project for a chosen period (totals, graphs, table).
// Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { fetchJson, latest } from '../core/api.js';
import { escHtml } from '../util/format.js';
import { projColor as statusColor } from '../util/projcolor.js';
import { changeText, columns, forecastHtml, mainChartHtml, projectGraphsHtml, weekHtml } from './usagegraphs.js';
import { act as tqAct } from '../core/actions.js';

export const METRIC_FIELD = { cpu: 'cpu_hours', gpu: 'gpu_run_hours', time: 'run_hours' };
const _MAX_SERIES = 8;  // the rest is drawn as one series "other"
const _COLORS = ['#5b7cf6', '#2ecc71', '#e74c3c', '#f39c12', '#a855f7', '#06b6d4', '#fb923c', '#84cc16'];
const _OTHER = '\u0000other';
const _COLUMNS = [
  ['project', 'usage.thProject', ''],
  ['cpu_hours', 'usage.thCpuHours', 'usage.thCpuHint'],
  ['cpu_share_pct', 'usage.thShare', 'usage.thShareHint'],
  ['gpu_run_hours', 'usage.thGpuTask', 'usage.thGpuTaskHint'],
  ['gpu_busy_hours', 'usage.thGpuBusy', 'usage.thGpuBusyHint'],
  ['run_hours', 'usage.thTime', 'usage.thTimeHint'],
  ['lost_hours', 'usage.thLost', 'usage.thLostHint'],
  ['runs', 'usage.thRuns', ''],
  ['vram_gib_hours', 'usage.thGpuHours', 'usage.thVramHint'],
  ['today', 'usage.thGpuToday', 'usage.thGpuTodayHint'],
];

/** The page can load before the status that carries the colours, so the answer brings them too. */
function projColor(name) {
  return ((S.usageData && S.usageData.project_colors) || {})[name] || statusColor(name);
}

/** @returns {string} the value of a form field, or `fallback` */
function _value(id, fallback) {
  const el = /** @type {HTMLInputElement | null} */ (document.getElementById(id));
  return (el && el.value) || fallback;
}

/** Local date as YYYY-MM-DD. @param {Date} d */
export function usageDate(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

/** Query of the chosen period: `days=N`, or `from=&to=` for today and own dates. */
export function usagePeriodQuery(period, from, to, now = new Date()) {
  if (period === 'today') return 'from=' + usageDate(now);
  if (period !== 'custom') return 'days=' + (parseInt(period, 10) || 7);
  const parts = [];
  if (from) parts.push('from=' + encodeURIComponent(from));
  if (to) parts.push('to=' + encodeURIComponent(to));
  return parts.join('&') || 'days=7';
}

/** Hours, or the share of each project. */
export function setUsageView(view) {
  S.usageView = view;
  _renderGraphs();
}

/** CPU, GPU or running time (no request). */
export function setUsageMetric(metric) {
  S.usageMetric = metric;
  _renderTotals();
  _renderGraphs();
}

/** Click on a project's name: only that project; again: all. */
export function tqUsageProject(name) {
  const sel = /** @type {HTMLSelectElement | null} */ (document.getElementById('usage-project-select'));
  if (!sel) return;
  if (sel.value !== name && !Array.from(sel.options).some(o => o.value === name)) sel.add(new Option(name, name));
  sel.value = sel.value === name ? '' : name;
  return loadUsage();
}

export function tqUsageAllRows() {
  S.usageAllRows = !S.usageAllRows;
  _renderGraphs();
}

export function setUsageSort(field) {
  const same = S.usageSort.field === field;
  S.usageSort = { field, dir: same ? -S.usageSort.dir : (field === 'project' ? 1 : -1) };
  _renderSummary();
}

export function tqToggleUsageSeries(key) {
  S.usageToggle[key] = (S.usageToggle[key] === false ? undefined : false);
  _renderGraphs();
}

const _num = (v, digits = 1) => (v == null ? '–' : Number(v).toFixed(digits));

function _cell(row, field, maxCpu) {
  if (field === 'project') {
    return `<td><span class="usage-dot" data-style="background:${projColor(row.project)}"></span>${escHtml(row.project)}</td>`;
  }
  if (field === 'runs') return `<td class="num">${row.runs ?? '–'}</td>`;
  if (field === 'cpu_share_pct') return `<td class="num">${_num(row.cpu_share_pct)}%</td>`;
  if (field === 'today') {
    const g = ((S.usageData && S.usageData.gpu_today) || {})[row.project];
    const over = g && g.limit_hours > 0 && g.remaining_hours <= 0;
    const txt = g ? _num(g.used_hours, 2) + (g.limit_hours > 0 ? ' / ' + g.limit_hours : '') : '–';
    return `<td class="num${over ? ' usage-over' : ''}">${txt}</td>`;
  }
  if (field === 'cpu_hours') {
    const mark = row.cpu_approx ? `<span title="${escHtml(i18n.t('usage.approxHint'))}">≈</span>` : '';
    const w = maxCpu > 0 ? Math.max(1, Math.round(100 * row.cpu_hours / maxCpu)) : 0;
    return `<td class="num usage-cpu">${mark}${_num(row.cpu_hours)}<span class="usage-bar" data-style="width:${w}%;background:${projColor(row.project)}"></span></td>`;
  }
  return `<td class="num">${_num(row[field])}</td>`;
}

function _renderSummary() {
  const el = document.getElementById('usage-summary-table');
  const data = S.usageData;
  if (!el || !data) return;
  const { field, dir } = S.usageSort;
  const key = r => (field === 'today' ? ((data.gpu_today || {})[r.project] || {}).used_hours : r[field]);
  const rows = (data.summary || []).slice().sort((a, b) => {
    const x = key(a), y = key(b);
    if (x == null || y == null) return (x == null ? 1 : 0) - (y == null ? 1 : 0);  // unknown always last
    return dir * (typeof x === 'string' ? x.localeCompare(y) : x - y);
  });
  if (!rows.length) {
    el.innerHTML = `<div class="empty">${escHtml(i18n.t('usage.noData'))}</div>`;
    return;
  }
  const maxCpu = Math.max(...rows.map(r => r.cpu_hours || 0));
  const limited = Object.values(data.gpu_today || {}).some(g => g.limit_hours > 0);
  const columns = _COLUMNS.filter(([f]) => f !== 'today' || limited);  // only matters with a daily GPU limit
  const head = columns.map(([f, label, hint]) => {
    const arrow = f === field ? (dir > 0 ? ' ▲' : ' ▼') : '';
    const sort = f === field ? (dir > 0 ? 'ascending' : 'descending') : 'none';
    return `<th class="sortable${f === 'project' ? '' : ' num'}" aria-sort="${sort}" tabindex="0" data-click="${tqAct([['setUsageSort', f]])}"`
      + `${hint ? ` title="${escHtml(i18n.t(hint))}"` : ''}>${escHtml(i18n.t(label))}${arrow}</th>`;
  }).join('');
  el.innerHTML = `<table class="usage-table"><thead><tr>${head}</tr></thead><tbody>`
    + rows.map(r => `<tr>${columns.map(([f]) => _cell(r, f, maxCpu)).join('')}</tr>`).join('') + '</tbody></table>';
}

function _renderTotals() {
  const el = document.getElementById('usage-totals');
  if (el && S.usageData) el.innerHTML = (S.usageData.summary || []).length ? _totalsHtml(S.usageData) : '';
}

function _totalsHtml(data) {
  const t = data.totals, g = S.usageGraphs;
  const before = g && g.before ? g.before.totals : null;
  const field = METRIC_FIELD[S.usageMetric];
  /** @type {[string, string, string[]][]} */
  const items = [
    ['usage.thCpuHours', _num(t.cpu_hours), [changeText(t.cpu_hours, before && before.cpu_hours), i18n.t('usage.ofCpu', { pct: _num(t.cpu_share_pct) })]],
    ['usage.thGpuTask', _num(t.gpu_run_hours), [changeText(t.gpu_run_hours, before && before.gpu_run_hours), i18n.t('usage.busyPart', { hours: _num(t.gpu_busy_hours) })]],
    ['usage.thTime', _num(t.run_hours), [changeText(t.run_hours, before && before.run_hours), t.lost_hours ? i18n.t('usage.lostPart', { hours: _num(t.lost_hours) }) : '']],
  ];
  if (g && g.ahead) {
    const sum = Object.values(g.ahead.by_project).flat().reduce((a, p) => a + p[field], 0);
    items.push([g.ahead.hours > 24 ? 'usage.expectedDays' : 'usage.expectedDay', _num(sum), [i18n.t('usage.short.' + S.usageMetric)]]);
  }
  const notes = [];
  if (data.gpu_busy_since) notes.push(i18n.t('usage.busySince', { date: new Date(data.gpu_busy_since * 1000).toLocaleDateString() }));
  if (data.summary.some(r => r.runs == null)) notes.push(i18n.t('usage.runsGone'));
  if (t.remote_hours > 0) notes.push(i18n.t('usage.remoteNote', { hours: _num(t.remote_hours) }));
  if (before) notes.push(i18n.t('usage.against', { period: _day(g.before.from) === _day(g.before.to) ? _day(g.before.from) : `${_day(g.before.from)} – ${_day(g.before.to)}` }));
  return items.map(([k, v, sub]) => `<div class="usage-total"><span>${escHtml(i18n.t(k))}</span><b>${escHtml(v)}</b> <small>${escHtml(sub.filter(Boolean).join(' · '))}</small></div>`).join('')
    + notes.map(n => `<div class="usage-note">${escHtml(n)}</div>`).join('');
}

const _day = ts => new Date(ts * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });

/** Series of the chosen measure: the largest projects, the rest summed as "other". */
export function usageSeries(byProject, field, max = _MAX_SERIES) {
  const all = Object.entries(byProject || {})
    .map(([name, pts]) => ({ name, total: pts.reduce((a, p) => a + (p[field] || 0), 0), pts }))
    .filter(s => s.total > 0)
    .sort((a, b) => b.total - a.total);
  const shown = all.slice(0, max).map(s => ({ name: s.name, values: new Map(s.pts.map(p => [p.ts, p[field] || 0])) }));
  if (all.length > max) {
    const values = new Map();
    all.slice(max).forEach(s => s.pts.forEach(p => values.set(p.ts, (values.get(p.ts) || 0) + (p[field] || 0))));
    shown.push({ name: _OTHER, values });
  }
  return shown;
}

function _seriesLabel(name) { return name === _OTHER ? i18n.t('usage.other') : name; }

function _seriesColor(name, idx) {
  if (name === _OTHER) return '#94a3b8';
  const c = projColor(name);
  return c === '#94a3b8' ? _COLORS[idx % _COLORS.length] : c;
}

/** What the main chart shows: columns of time, and the past and expected hours of every series. */
function _buildChart() {
  const data = S.usageData, g = S.usageGraphs;
  const field = METRIC_FIELD[S.usageMetric];
  const ahead = g && g.ahead ? g.ahead.by_project : {};
  const past = data.by_project || {};
  const both = {};
  for (const name of new Set([...Object.keys(past), ...Object.keys(ahead)])) {
    both[name] = [...(past[name] || []), ...(ahead[name] || []).map(p => ({ ...p, ahead: true }))];
  }
  const series = usageSeries(both, field).map((s, i) => ({
    name: s.name, label: _seriesLabel(s.name), color: _seriesColor(s.name, i), off: S.usageToggle[s.name] === false,
  }));
  if (!series.length) return null;
  const named = new Set(series.map(s => s.name));
  const cols = columns(data, g && g.ahead ? g.ahead.hours : 0);
  for (const c of cols.list) { c.past = {}; c.next = {}; }
  Object.entries(both).forEach(([name, pts]) => pts.forEach(p => {
    const c = cols.at(p.ts);
    if (!c || !p[field]) return;
    const into = p.ahead ? c.next : c.past, key = named.has(name) ? name : _OTHER;
    into[key] = (into[key] || 0) + p[field];
  }));
  return { series, cols: cols.list, unit: cols.unit, share: S.usageView === 'share', metric: S.usageMetric, now: cols.now };
}

function _put(id, html) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

function _renderGraphs() {
  const data = S.usageData;
  if (!data) return;
  document.querySelectorAll('[data-usage-metric]').forEach(b => _press(b, b.getAttribute('data-usage-metric') === S.usageMetric));
  document.querySelectorAll('[data-usage-view]').forEach(b => _press(b, b.getAttribute('data-usage-view') === S.usageView));
  const project = _value('usage-project-select', ''), g = S.usageGraphs;
  S.usageChart = _buildChart();
  _put('usage-chart', S.usageChart ? mainChartHtml(S.usageChart) : `<div class="empty">${escHtml(i18n.t('usage.noDataYet'))}</div>`);
  _put('usage-projects', projectGraphsHtml(data, g, { color: (n, i) => _seriesColor(n, i), project, all: !!S.usageAllRows }));
  _put('usage-week', g ? weekHtml(g.week, S.usageMetric) : '');
  _put('usage-forecast', g ? forecastHtml(g.forecast_days, S.usageMetric) : '');
  _setupUsageHover();
}

function _press(btn, on) {
  btn.classList.toggle('active', on);
  btn.setAttribute('aria-pressed', String(on));
}

/** Values of the column under the pointer. */
function _setupUsageHover() {
  const svg = document.getElementById('usage-svg'), tt = document.getElementById('usage-tooltip');
  if (!svg || !tt) return;
  let last = -1;
  svg.onpointerleave = () => { tt.style.display = 'none'; last = -1; };
  svg.onpointermove = e => {
    const c = S.usageChart;
    const hit = /** @type {Element} */ (e.target).closest('[data-col]');
    if (!c || !hit) return;
    const idx = Number(hit.getAttribute('data-col'));
    if (idx === last) return;
    last = idx;
    const col = c.cols[idx];
    const part = (values, title) => {
      const got = c.series.filter(s => !s.off && values[s.name] >= 0.05).sort((a, b) => values[b.name] - values[a.name]);
      if (!got.length) return '';
      const sum = got.reduce((a, s) => a + values[s.name], 0);
      return `<div><strong>${escHtml(title)} ${sum.toFixed(1)} h</strong></div>` + got.map(s =>
        `<div><span class="usage-dot" data-style="background:${s.color}"></span>${escHtml(s.label)}: ${values[s.name].toFixed(1)} h (${Math.round(100 * values[s.name] / sum)}%)</div>`).join('');
    };
    tt.innerHTML = `<div>${escHtml(col.title)}</div>` + (part(col.past, i18n.t('usage.used')) + part(col.next, i18n.t('usage.expected')) || '–');
    tt.style.display = 'block';
    const box = svg.getBoundingClientRect(), at = hit.getBoundingClientRect();
    const x = at.left - box.left, w = tt.offsetWidth || 180;
    tt.style.top = '4px';
    tt.style.left = (x > box.width / 2 ? Math.max(0, x - w - 8) : x + at.width + 8) + 'px';
  };
}

function _fillProjects(names) {
  const sel = /** @type {HTMLSelectElement | null} */ (document.getElementById('usage-project-select'));
  if (!sel || !names || sel.value) return;  // a filtered answer names only its own project
  while (sel.options.length > 1) sel.remove(1);
  names.forEach(p => {
    const o = document.createElement('option');
    o.value = p; o.textContent = p;
    sel.appendChild(o);
  });
}

export function loadUsage() {
  const period = _value('usage-period', '7');
  const dates = document.getElementById('usage-dates');
  if (dates) dates.hidden = period !== 'custom';
  const proj = _value('usage-project-select', '');
  const query = usagePeriodQuery(period, _value('usage-from', ''), _value('usage-to', ''))
    + (proj ? '&project=' + encodeURIComponent(proj) : '');
  const live = latest('usage');
  const err = document.getElementById('usage-error');
  return fetch('/api/usage?' + query).then(async r => {
    if (r.ok) return r.json();
    const body = await r.json().catch(() => ({}));
    throw new Error(body.error || i18n.t('common.requestFailed') + ' (HTTP ' + r.status + ')');
  }).then(data => {
    if (!live()) return;
    if (err) err.hidden = true;
    S.usageData = data;
    _fillProjects(data.projects);
    S.usageGraphs = null;
    _renderSummary();
    _renderTotals();
    _renderGraphs();
    return fetchJson('/api/usage/graphs?' + query, 30000, true).then(g => {  // slower: it includes the forecast
      if (!live() || !g || g.error) return;
      S.usageGraphs = g;
      _renderTotals();
      _renderGraphs();
    });
  }).catch(e => {
    if (!live() || !err) return;
    err.textContent = e.message;
    err.hidden = false;
  });
}
