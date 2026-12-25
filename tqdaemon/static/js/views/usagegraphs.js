// @ts-check
// Graphs of the Usage page as HTML/SVG strings: main chart with the expected hours, small graphs per project, busy
// hours of the week, forecast against reality. No page state here; i18n is the page's classic script.
import { act as tqAct } from '../core/actions.js';
import { escHtml } from '../util/format.js';
import { linePath, niceTicks, scale, shortNum } from '../util/chart.js';

const _FIELDS = [['cpu_hours', 'usage.thCpuHours'], ['gpu_run_hours', 'usage.thGpuTask'], ['run_hours', 'usage.thTime']];
const _MAX_ROWS = 12;
const _phone = () => window.innerWidth < 700;

/** Start of the local day of a time in seconds. */
function _midnight(ts) { const d = new Date(ts * 1000); d.setHours(0, 0, 0, 0); return d.getTime() / 1000; }

const _weekday = (ts, long) => new Date(ts * 1000).toLocaleDateString(undefined, long
  ? { weekday: 'short', month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric' });

/**
 * The columns of the main chart: clock hours for up to two days, else local days, going on into the expected hours.
 * @param {{from: number, to: number, by_project: Record<string, {ts: number}[]>}} data
 * @returns {{list: any[], unit: string, now: number, at: (ts: number) => any}}
 */
export function columns(data, aheadHours) {
  const unit = data.to - data.from <= 2 * 86400 ? 'hour' : 'day';
  const start = ts => (unit === 'day' ? _midnight(ts) : Math.floor(ts / 3600) * 3600);
  let first = Infinity;
  Object.values(data.by_project || {}).forEach(pts => pts.forEach(p => { first = Math.min(first, p.ts); }));
  const end = data.to + aheadHours * 3600;
  const list = [], index = new Map();
  let t = start(Number.isFinite(first) ? Math.max(data.from, first) : data.from);
  while (t < end && list.length < 800) {
    const d = new Date(t * 1000), hour = String(d.getHours()).padStart(2, '0') + ':00';
    index.set(t, list.length);
    list.push({ ts: t, label: unit === 'day' ? _weekday(t, false) : hour, title: _weekday(t, true) + (unit === 'day' ? '' : ' ' + hour) });
    if (unit === 'day') { d.setDate(d.getDate() + 1); t = d.getTime() / 1000; } else t += 3600;
  }
  // Where "now" stands, in columns; -1 when nothing is expected after the period.
  const last = index.get(start(data.to));
  const length = unit === 'day' ? 86400 : 3600;
  const now = aheadHours && last !== undefined ? last + Math.min(1, (data.to - list[last].ts) / length) : -1;
  return { list, unit, now, at: ts => list[index.get(start(ts)) ?? -1] };
}

/** "▲ 35%", "▼ 4%", "new", or "" when it cannot be compared. */
export function changeText(now, before) {
  if (before == null || now == null) return '';
  if (before < 0.05) return now >= 0.05 ? i18n.t('usage.new') : '';
  const pct = Math.round(100 * (now - before) / before);
  if (Math.abs(pct) >= 1000) return `▲ ×${Math.round(now / before)}`;
  return pct ? `${pct > 0 ? '▲' : '▼'} ${Math.abs(pct)}%` : '= 0%';
}

/** Stacked columns; expected hours are pale with a dashed edge. */
export function mainChartHtml(c) {
  const W = _phone() ? 420 : 1270, H = _phone() ? 260 : 290, L = 46, R = 8, T = 20, B = 30;
  const shown = c.series.filter(s => !s.off);
  const sum = v => shown.reduce((a, s) => a + (v[s.name] || 0), 0);
  const top = c.share ? 100 : (Math.max(...c.cols.map(k => sum(k.past) + sum(k.next))) || 1);
  const ticks = c.share ? [0, 25, 50, 75, 100] : niceTicks(0, top, 5);
  const Y = scale(0, Math.max(top, ticks[ticks.length - 1]), H - B, T);
  const slot = (W - L - R) / c.cols.length, w = Math.max(1, slot * 0.82);
  const bars = [];
  c.cols.forEach((k, i) => {
    const all = sum(k.past) + sum(k.next), x = (L + i * slot + (slot - w) / 2).toFixed(1);
    let base = 0;
    for (const [values, next] of /** @type {[Record<string, number>, boolean][]} */ ([[k.past, false], [k.next, true]])) {
      for (const s of shown) {
        const v = c.share ? 100 * (values[s.name] || 0) / (all || 1) : (values[s.name] || 0);
        const h = Y(base) - Y(base + v);
        if (h > 0.3) bars.push(`<rect x="${x}" y="${Y(base + v).toFixed(1)}" width="${w.toFixed(1)}" height="${h.toFixed(1)}" fill="${s.color}"${next ? ` fill-opacity="0.22" stroke="${s.color}" stroke-dasharray="4 3"` : ''}/>`);
        base += v;
      }
    }
  });
  const every = Math.ceil(c.cols.length / (_phone() ? 5 : 14));
  const title = i18n.t(c.unit === 'day' ? 'usage.perDay' : 'usage.perHour', { what: i18n.t('usage.short.' + c.metric) });
  const nowX = L + c.now * slot;
  return `<svg id="usage-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="${escHtml(title)}">
    ${ticks.map(v => `<line class="mc-grid" x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"/><text class="mc-axis" x="${L - 6}" y="${(Y(v) + 4).toFixed(1)}" text-anchor="end">${escHtml(shortNum(v))}${c.share ? '%' : ''}</text>`).join('')}
    ${bars.join('')}
    ${c.cols.map((k, i) => (i % every ? '' : `<text class="mc-axis" x="${(L + (i + 0.5) * slot).toFixed(1)}" y="${H - 9}" text-anchor="middle">${escHtml(k.label)}</text>`)).join('')}
    ${c.now >= 0 ? `<line class="usage-now" x1="${nowX.toFixed(1)}" x2="${nowX.toFixed(1)}" y1="6" y2="${H - B}"/><text class="usage-now-text" x="${(nowX - 6).toFixed(1)}" y="14" text-anchor="end">${escHtml(i18n.t('usage.now'))}</text>` : ''}
    ${c.cols.map((_, i) => `<rect data-col="${i}" x="${(L + i * slot).toFixed(1)}" y="0" width="${slot.toFixed(1)}" height="${H - B}" fill="transparent"/>`).join('')}</svg>
    <div class="usage-legend">${c.series.map(s => `<button type="button" class="usage-legend-item${s.off ? ' off' : ''}" aria-pressed="${!s.off}" data-click="${tqAct([['tqToggleUsageSeries', s.name]])}"><span class="usage-dot" data-style="background:${s.color}"></span>${escHtml(s.label)}</button>`).join('')}</div>`;
}

/** One row per project: three small graphs on a common scale, and the change against the period before. */
export function projectGraphsHtml(data, graphs, { color, project, all }) {
  const rows = (data.summary || []).filter(r => r.cpu_hours >= 0.05 || r.run_hours >= 0.05);
  if (!rows.length) return '';
  const cols = columns(data, 0), before = graphs && graphs.before;
  const values = rows.map(r => _FIELDS.map(([f]) => {
    const out = cols.list.map(() => 0);
    (data.by_project[r.project] || []).forEach(p => { const c = cols.at(p.ts); if (c) out[cols.list.indexOf(c)] += p[f] || 0; });
    return out;
  }));
  const peak = _FIELDS.map((_, k) => Math.max(...values.map(v => Math.max(...v[k])), 1e-9));
  const graph = (v, k, c) => {
    const X = scale(0, Math.max(1, v.length - 1), 1, 199), Y = scale(0, peak[k], 32, 3);
    const line = linePath((v.length > 1 ? v : [v[0], v[0]]).map((y, i) => [X(i), Y(y)]));
    return `<svg viewBox="0 0 200 34" width="200" height="34" aria-hidden="true"><path d="${line}L199 33L1 33Z" fill="${c}" opacity="0.28"/><path d="${line}" fill="none" stroke="${c}" stroke-width="1.6"/></svg>`;
  };
  const shown = all ? rows : rows.slice(0, _MAX_ROWS);
  const body = shown.map((r, i) => {
    const c = color(r.project, i), was = before && (before.projects[r.project] || { cpu_hours: 0, gpu_run_hours: 0, run_hours: 0 });
    return `<tr><th scope="row"><button type="button" class="usage-name" aria-pressed="${project === r.project}" data-click="${tqAct([['tqUsageProject', r.project]])}"><span class="usage-dot" data-style="background:${c}"></span>${escHtml(r.project)}</button></th>`
      + _FIELDS.map(([f], k) => `<td><div class="usage-spark"><span><b>${r[f] >= 0.05 ? escHtml(Number(r[f]).toFixed(1)) : '–'}</b><small>${escHtml(was ? changeText(r[f], was[f]) : '')}</small></span>${r[f] >= 0.05 ? graph(values[i][k], k, c) : ''}</div></td>`).join('') + '</tr>';
  }).join('');
  const more = rows.length > _MAX_ROWS ? `<button type="button" class="cfg-btn" data-click="${tqAct([['tqUsageAllRows']])}">${escHtml(all ? i18n.t('usage.showFewer') : i18n.t('usage.showAll', { n: rows.length }))}</button>` : '';
  return `<div class="table-responsive"><table class="usage-table usage-graphs"><thead><tr><th scope="col">${escHtml(i18n.t('usage.thProject'))}</th>${_FIELDS.map(([, label]) => `<th scope="col">${escHtml(i18n.t(label))}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>${more}`;
}

/** Weekday by hour. CPU for the measures CPU and time, else GPU; darkest = the busiest hour. */
export function weekHtml(week, metric) {
  const kind = metric === 'gpu' ? 'gpu' : 'cpu';
  const cells = week[kind], flat = cells.flat().filter(v => v != null);
  if (!flat.length) return `<p class="empty">${escHtml(i18n.t('usage.noDataYet'))}</p>`;
  const max = Math.max(...flat, 1);
  const day = d => new Date(2024, 0, 1 + d).toLocaleDateString(undefined, { weekday: 'short' });  // 1 Jan 2024: Monday
  const name = i18n.t('usage.short.' + kind);
  const hh = h => String(h).padStart(2, '0');
  let quiet = [0, 0], low = Infinity;  // the quietest four hours in a row
  cells.forEach((row, d) => {
    for (let h = 0; h <= 20; h++) {
      const four = row.slice(h, h + 4);
      const sum = four.some(v => v == null) ? Infinity : four.reduce((a, v) => a + v, 0);
      if (sum < low) { low = sum; quiet = [d, h]; }
    }
  });
  const about = i18n.t('usage.weekHint', { what: name, from: _weekday(week.from, false), to: _weekday(week.to, false), max: Math.round(max) })
    + (low < Infinity ? ' ' + i18n.t('usage.quiet', { when: `${day(quiet[0])} ${hh(quiet[1])}–${hh(quiet[1] + 4)}` }) : '');
  return `<p class="usage-note">${escHtml(about)}</p><svg viewBox="0 0 612 206" role="img" aria-label="${escHtml(i18n.t('usage.week'))}. ${escHtml(about)}">`
    + cells.map((row, d) => `<text class="mc-axis" x="0" y="${20 + d * 26}">${escHtml(day(d))}</text>` + row.map((v, h) => (v == null ? ''
      : `<rect class="usage-heat" x="${46 + h * 23.4}" y="${4 + d * 26}" width="21" height="23" rx="3" fill-opacity="${(0.05 + 0.95 * v / max).toFixed(2)}"><title>${escHtml(`${day(d)} ${hh(h)}:00: ${v}% ${name}`)}</title></rect>`)).join('')).join('')
    + [0, 3, 6, 9, 12, 15, 18, 21].map(h => `<text class="mc-axis" x="${48 + h * 23.4}" y="202">${hh(h)}</text>`).join('') + '</svg>';
}

/** Outline = forecast the day before, filled = what happened. */
export function forecastHtml(days, metric) {
  const f = { cpu: 'cpu_hours', gpu: 'gpu_hours', time: 'run_hours' }[metric] || 'cpu_hours';
  const rows = (days || []).slice(-14);
  if (!rows.length) return `<p class="empty">${escHtml(i18n.t('usage.noForecastYet'))}</p>`;
  const top = Math.max(...rows.map(r => Math.max(r.predicted[f], r.actual[f])), 0.1);
  const off = rows.filter(r => r.actual[f] > 0.05).map(r => Math.abs(r.predicted[f] - r.actual[f]) / r.actual[f]).sort((a, b) => a - b);
  const slot = Math.min(80, 566 / rows.length), ticks = niceTicks(0, top, 5);
  const Y = scale(0, Math.max(top, ticks[ticks.length - 1]), 180, 6);
  const what = i18n.t('usage.' + (metric === 'gpu' ? 'gpuBusyShort' : 'short.' + metric));
  const about = i18n.t('usage.forecastHint', { what }) + (off.length ? ' ' + i18n.t('usage.usualError', { pct: Math.round(100 * off[Math.floor(off.length / 2)]) }) : '');
  return `<p class="usage-note">${escHtml(about)}</p><svg viewBox="0 0 612 206" role="img" aria-label="${escHtml(i18n.t('usage.forecastReal'))}. ${escHtml(about)}">`
    + ticks.map(v => `<line class="mc-grid" x1="46" x2="612" y1="${Y(v)}" y2="${Y(v)}"/><text class="mc-axis" x="40" y="${Y(v) + 4}" text-anchor="end">${escHtml(shortNum(v))}</text>`).join('')
    + rows.map((r, i) => {
      const x = 46 + i * slot, p = r.predicted[f], a = r.actual[f];
      return `<g><title>${escHtml(`${_weekday(r.ts, true)}: ${i18n.t('usage.expected')} ${p.toFixed(1)} h, ${i18n.t('usage.used')} ${a.toFixed(1)} h`)}</title><rect class="usage-real" x="${(x + slot * 0.24).toFixed(1)}" y="${Y(a)}" width="${(slot * 0.52).toFixed(1)}" height="${180 - Y(a)}"/><rect class="usage-guess" x="${(x + slot * 0.14).toFixed(1)}" y="${Y(p)}" width="${(slot * 0.72).toFixed(1)}" height="${180 - Y(p)}"/>${i % Math.ceil(rows.length / 7) ? '' : `<text class="mc-axis" x="${(x + slot / 2).toFixed(1)}" y="200" text-anchor="middle">${escHtml(_weekday(r.ts, false))}</text>`}</g>`;
    }).join('') + '</svg>';
}
