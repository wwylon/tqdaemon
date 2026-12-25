// @ts-check
// Steering tab: which project gets the free slots first. Changes are collected (draft), previewed with the forecast
// and applied together. Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { latest } from '../core/api.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';
import { escHtml, fmtShort } from '../util/format.js';
import { projColor } from '../util/projcolor.js';
import { _postJson } from '../components/cfgmodal.js';
import { showToast } from '../components/modals.js';

export const STEER_LEVELS = ['first', 'boost', 'normal', 'throttle', 'idle', 'hold'];
const _LIFTED = ['first', 'boost'];
const _MAX_NOTES = 4;
const _MIN_SHIFT_MS = 15 * 60000;  // smaller shifts of a forecast mean nothing

/** @typedef {{level: string, max_tasks: number, until_ts: number | null, until_empty: boolean}} Level */
const _st = {
  data: /** @type {any} */ (null),
  /** @type {Record<string, Level>} */ draft: {},
  /** @type {any} */ preview: null,
  previewError: '',
  selected: new Set(),
  custom: new Set(),  // projects whose own end time is being typed
  query: '',
  all: false,
  timer: 0,
};

const t = (key, vars) => i18n.t('steer.' + key, vars);
const _same = (a, b) => a.level === b.level && a.max_tasks === b.max_tasks && a.until_ts === b.until_ts && a.until_empty === b.until_empty;
const _stored = r => ({ level: r.level, max_tasks: r.max_tasks || 0, until_ts: r.until_ts, until_empty: !!r.until_empty });
const _row = name => _st.data.projects.find(r => r.project === name);

/** The level a row shows: the draft, else what is stored. @returns {Level} */
function _now(r) { return _st.draft[r.project] || _stored(r); }

/** Tomorrow 08:00 as a Unix time. */
export function tomorrowMorning(now = new Date()) {
  return new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 8).getTime() / 1000;
}

function _put(name, patch) {
  const r = _row(name);
  if (!r) return;
  const next = { ..._now(r), ...patch };
  if (!_LIFTED.includes(next.level)) next.max_tasks = 0;
  if (next.level === 'normal') { next.until_ts = null; next.until_empty = false; }
  if (next.level === 'hold' || !r.waiting) next.until_empty = false;
  if (_same(next, _stored(r))) delete _st.draft[name]; else _st.draft[name] = next;
}

function _changed() {
  _render();
  _askPreview();
}

export function tqSteerLevel(name, level) {
  _st.custom.delete(name);
  _put(name, { level });
  _changed();
}

export function tqSteerTasks(name, el) {
  _put(name, { max_tasks: parseInt(el.value, 10) || 0 });
  _changed();
}

export function tqSteerEnd(name, el) {
  const kind = el.value;
  _st.custom.delete(name);
  if (kind === 'custom') { _st.custom.add(name); _render(); return; }
  if (kind === 'keep') { _render(); return; }
  const ts = kind === '2h' ? Math.round(Date.now() / 1000) + 7200 : (kind === 'morning' ? tomorrowMorning() : null);
  _put(name, { until_ts: ts, until_empty: kind === 'empty' });
  _changed();
}

export function tqSteerCustomEnd(name, el) {
  const ts = new Date(el.value).getTime() / 1000;
  if (!(ts > Date.now() / 1000)) { showToast(t('pastEnd'), 'fail'); return; }
  _st.custom.delete(name);
  _put(name, { until_ts: ts, until_empty: false });
  _changed();
}

export function tqSteerSearch(el) { _st.query = el.value; _render(); }
export function tqSteerShowAll() { _st.all = !_st.all; _render(); }
export function tqSteerPick(name, el) { _st.selected[el.checked ? 'add' : 'delete'](name); _render(); }

/** Tick (or untick) every project of a set, also of the sets below it. */
export function tqSteerPickSet(path) {
  const names = _st.data.projects.filter(r => r.set === path || String(r.set || '').startsWith(path + '/')).map(r => r.project);
  const on = names.some(n => !_st.selected.has(n));
  names.forEach(n => _st.selected[on ? 'add' : 'delete'](n));
  _render();
}

export function tqSteerPickNone() { _st.selected.clear(); _render(); }

export function tqSteerSelected(level) {
  _st.selected.forEach(n => { _st.custom.delete(n); _put(n, { level }); });
  _st.selected.clear();
  _changed();
}

export function tqSteerDiscard() {
  _st.draft = {};
  _st.preview = null;
  _st.custom.clear();
  _render();
}

const _changes = () => Object.entries(_st.draft).map(([project, l]) => ({ project, ...l }));

function _askPreview() {
  clearTimeout(_st.timer);
  _st.preview = null;
  _st.previewError = '';
  const live = latest('steer-preview');
  if (!Object.keys(_st.draft).length) return;
  _st.timer = setTimeout(() => _postJson('/api/steering/preview', { changes: _changes() }).then(p => {
    if (!live()) return;
    _st.preview = p;
    _render();
  }).catch(e => {
    if (!live()) return;
    _st.previewError = String((e && e.message) || e);
    _render();
  }), 400);
}

export async function tqSteerApply() {
  try {
    await _postJson('/api/project-steer', { changes: _changes() });
    showToast(t('applied'), 'ok');
    tqSteerDiscard();
  } catch (e) { showToast(String((e && e.message) || e), 'fail'); }
  return loadSteering();
}

export async function tqSteerReset() {
  try {
    await _postJson('/api/project-steer/clear', {});
    showToast(t('resetDone'), 'ok');
    tqSteerDiscard();
  } catch (e) { showToast(String((e && e.message) || e), 'fail'); }
  return loadSteering();
}

/** "Queue done" of one project. @param {any} done */
export function steerDoneText(done, waiting) {
  if (!done || !waiting) return '–';
  if (done.late) return t('doneLate', { days: Math.round(((_st.data && _st.data.hours) || 168) / 24) });
  if (done.at) return fmtShort(done.at);
  return t('doneStuck');
}

const _at = d => (!d ? null : (d.late ? Infinity : (d.at ? Date.parse(d.at) : null)));

/** Milliseconds between two forecasts of a queue's end (Infinity: only one of them ends). */
function _shift(was, next) {
  const a = _at(was), b = _at(next);
  return a === b ? 0 : Math.abs((b == null ? Infinity : b) - (a == null ? 0 : a));
}

/** Lines "render-farm: Sun 02:00 instead of Sat 11:20": the changed projects first, then the most shifted others. */
export function steerEffects(rows, preview, changed) {
  return rows.filter(r => r.waiting).map(r => {
    const next = preview.done[r.project] || null;
    const a = _at(r.done), b = _at(next), shift = _shift(r.done, next);
    return { project: r.project, mine: changed.includes(r.project), shift, was: r.done, next, later: b == null || b > (a == null ? 0 : a) };
  }).filter(x => x.shift >= _MIN_SHIFT_MS)
    .sort((x, y) => Number(y.mine) - Number(x.mine) || (x.shift === y.shift ? 0 : y.shift - x.shift));
}

function _levelButtons(name, level) {
  return `<div class="seg" role="group" aria-label="${escHtml(t('levelOf', { project: name }))}">` + STEER_LEVELS.map(l =>
    `<button type="button" class="seg-opt${l === level ? ' active' : ''}" aria-pressed="${l === level}" title="${escHtml(t('hint.' + l))}" data-k="${escHtml(name)}:${l}" data-click="${tqAct([['tqSteerLevel', name, l]])}">${escHtml(t('level.' + l))}</button>`).join('') + '</div>';
}

function _tasksHtml(r, l) {
  if (!_LIFTED.includes(l.level)) {
    const n = l.level === 'hold' ? 0 : (l.level === 'throttle' ? 1 : r.own_limit);
    return `<span class="steer-muted">${n || (l.level === 'hold' ? 0 : '–')}</span>`;
  }
  if (!r.own_limit) return `<span class="steer-muted">${escHtml(t('noLimit'))}</span>`;
  const max = Math.max(4, _st.data.max_running || 0, l.max_tasks);
  const opts = [`<option value="0"${l.max_tasks ? '' : ' selected'}>${escHtml(t('ownLimit', { n: r.own_limit }))}</option>`];
  for (let i = 1; i <= max; i++) if (i !== r.own_limit || i === l.max_tasks) opts.push(`<option value="${i}"${i === l.max_tasks ? ' selected' : ''}>${i}</option>`);
  return `<select data-k="${escHtml(r.project)}:n" aria-label="${escHtml(t('tasksOf', { project: r.project }))}" data-change="${tqAct([['tqSteerTasks', r.project, TQ_THIS]])}">${opts.join('')}</select>`;
}

function _endHtml(r, l) {
  if (l.level === 'normal') return '<span class="steer-muted">–</span>';
  const typing = _st.custom.has(r.project);
  const cur = typing ? 'custom' : (l.until_empty ? 'empty' : (l.until_ts ? 'keep' : ''));
  const opts = [['', t('end.none')], ['2h', t('end.2h')], ['morning', t('end.morning')]];
  if (r.waiting && l.level !== 'hold') opts.push(['empty', t('end.empty')]);
  if (l.until_ts) opts.push(['keep', t('end.at', { time: fmtShort(new Date(l.until_ts * 1000).toISOString()) })]);
  opts.push(['custom', t('end.custom')]);
  const label = escHtml(t('endOf', { project: r.project }));
  return `<select data-k="${escHtml(r.project)}:e" aria-label="${label}" data-change="${tqAct([['tqSteerEnd', r.project, TQ_THIS]])}">`
    + opts.map(([v, text]) => `<option value="${v}"${v === cur ? ' selected' : ''}>${escHtml(text)}</option>`).join('') + '</select>'
    + (typing ? `<input type="datetime-local" data-k="${escHtml(r.project)}:c" aria-label="${label}" data-change="${tqAct([['tqSteerCustomEnd', r.project, TQ_THIS]])}">` : '');
}

function _noteHtml(r, l) {
  if (!_LIFTED.includes(l.level)) return '';
  const want = l.max_tasks || r.own_limit;
  const cap = r.set_limit;
  if (!cap || (want && want <= cap.max_tasks)) return '';
  return `<div class="steer-note">${escHtml(t('setLimit', { set: cap.set, n: cap.max_tasks }))}</div>`;
}

function _doneHtml(r) {
  if (_now(r).level === 'hold') return `<span class="steer-muted">${escHtml(t('level.hold'))}</span>`;
  const was = steerDoneText(r.done, r.waiting);
  const next = _st.preview ? steerDoneText(_st.preview.done[r.project], r.waiting) : was;
  if (next === was || _shift(r.done, _st.preview.done[r.project]) < _MIN_SHIFT_MS) return escHtml(was);
  return `<b>${escHtml(next)}</b><div class="steer-muted">${escHtml(t('was', { time: was }))}</div>`;
}

function _rowHtml(r, maxCpu) {
  const l = _now(r), name = r.project;
  const w = maxCpu > 0 ? Math.round(100 * r.cpu_pct / maxCpu) : 0;
  const set = r.set ? `<button type="button" class="steer-set" title="${escHtml(t('pickSet'))}" data-click="${tqAct([['tqSteerPickSet', r.set]])}">${escHtml(r.set)}</button>` : '';
  return `<tr class="${_st.draft[name] ? 'steer-draft' : ''}">
    <td><input type="checkbox" data-k="${escHtml(name)}:s" aria-label="${escHtml(t('pick', { project: name }))}"${_st.selected.has(name) ? ' checked' : ''} data-change="${tqAct([['tqSteerPick', name, TQ_THIS]])}"></td>
    <th scope="row"><span class="usage-dot" data-style="background:${projColor(name)}"></span>${escHtml(name)}${set}</th>
    <td data-label="${escHtml(t('thWork'))}"><b>${r.running}</b> <span class="steer-muted">/ ${r.waiting}</span></td>
    <td data-label="${escHtml(t('thCpu'))}"><div class="steer-cpu"><span><i data-style="width:${w}%;background:${projColor(name)}"></i></span>${r.cpu_pct.toFixed(0)}%</div></td>
    <td data-label="${escHtml(t('thLevel'))}">${_levelButtons(name, l.level)}${_noteHtml(r, l)}</td>
    <td data-label="${escHtml(t('thTasks'))}">${_tasksHtml(r, l)}</td>
    <td data-label="${escHtml(t('thEnds'))}">${_endHtml(r, l)}</td>
    <td data-label="${escHtml(t('thDone'))}">${_doneHtml(r)}</td></tr>`;
}

function _changesHtml() {
  const names = Object.keys(_st.draft);
  if (!names.length) return '';
  const what = names.map(n => {
    const l = _st.draft[n];
    return `${n}: ${t('level.' + l.level)}${l.max_tasks ? ', ' + t('atOnce', { n: l.max_tasks }) : ''}`;
  }).join('; ');
  let effect = `<p class="steer-muted">${escHtml(_st.previewError || t('previewing'))}</p>`;
  if (_st.preview) {
    const all = steerEffects(_st.data.projects, _st.preview, names);
    const lines = all.slice(0, _MAX_NOTES).map(x => `<li>${escHtml(t('effect', {
      project: x.project, time: _now(_row(x.project)).level === 'hold' ? t('level.hold') : steerDoneText(x.next, 1), was: steerDoneText(x.was, 1) }))}</li>`);
    if (all.length > _MAX_NOTES) lines.push(`<li>${escHtml(t('effectMore', { n: all.length - _MAX_NOTES }))}</li>`);
    const first = _st.preview.first_start_at ? `<p class="steer-muted">${escHtml(t('nextSlot', { time: fmtShort(_st.preview.first_start_at) }))}</p>` : '';
    effect = (lines.length ? `<ul>${lines.join('')}</ul>` : `<p>${escHtml(t('noEffect'))}</p>`) + first;
  }
  return `<div class="card steer-changes"><div><h2>${escHtml(t('changesTitle'))}</h2><p>${escHtml(what)}</p>${effect}</div>
    <div class="steer-actions"><button type="button" class="cfg-btn" data-click="${tqAct([['tqSteerDiscard']])}">${escHtml(t('discard'))}</button>
    <button type="button" class="cfg-btn steer-go" data-k="apply" data-click="${tqAct([['tqSteerApply']])}">${escHtml(t('apply'))}</button></div></div>`;
}

function _summaryHtml(d) {
  const parts = d.projects.filter(r => r.cpu_pct > 0).sort((a, b) => b.cpu_pct - a.cpu_pct);
  return `<div class="card steer-summary"><span><b>${escHtml(d.max_running ? t('ofMax', { n: d.running, max: d.max_running }) : String(d.running))}</b> ${escHtml(t('running'))}</span>
    <span><b>${d.waiting}</b> ${escHtml(t('waiting'))}</span>
    <div class="steer-share"><span class="steer-muted">${escHtml(t('share'))}</span><div>${parts.map(r =>
      `<i title="${escHtml(r.project)} ${r.cpu_pct.toFixed(0)}%" data-style="width:${r.cpu_pct}%;background:${projColor(r.project)}"></i>`).join('')}</div></div></div>`;
}

function _shownRows() {
  const q = _st.query.trim().toLowerCase();
  return _st.data.projects.filter(r => (q ? `${r.project} ${r.set || ''}`.toLowerCase().includes(q)
    : (_st.all || r.running || r.waiting || r.level !== 'normal' || _st.draft[r.project])))
    .sort((a, b) => Number(b.level !== 'normal') - Number(a.level !== 'normal')
      || Number(b.running + b.waiting > 0) - Number(a.running + a.waiting > 0) || b.cpu_pct - a.cpu_pct || a.project.localeCompare(b.project));
}

function _render() {
  const el = document.getElementById('steering-body');
  if (!el || !_st.data) return;
  const focus = document.activeElement && el.contains(document.activeElement) ? document.activeElement.getAttribute('data-k') : null;
  const d = _st.data, rows = _shownRows();
  const maxCpu = Math.max(0, ...rows.map(r => r.cpu_pct));
  const all = /** @type {HTMLElement | null} */ (document.getElementById('steering-all'));
  if (all) all.textContent = _st.all ? t('onlyWork') : t('showAll', { n: d.projects.length });
  const n = _st.selected.size;
  const bulk = n ? `<div class="card steer-bulk"><b>${escHtml(t('selected', { n }))}</b><div class="seg">${STEER_LEVELS.map(l =>
    `<button type="button" class="seg-opt" title="${escHtml(t('hint.' + l))}" data-click="${tqAct([['tqSteerSelected', l]])}">${escHtml(t('level.' + l))}</button>`).join('')}</div>
    <button type="button" class="cfg-btn" data-click="${tqAct([['tqSteerPickNone']])}">${escHtml(t('pickNone'))}</button></div>` : '';
  const head = ['thProject', 'thWork', 'thCpu', 'thLevel', 'thTasks', 'thEnds', 'thDone'].map(k => `<th scope="col">${escHtml(t(k))}</th>`).join('');
  el.innerHTML = _summaryHtml(d) + _changesHtml() + bulk
    + (rows.length ? `<div class="card steer-card"><table class="steer-table"><thead><tr><th></th>${head}</tr></thead><tbody>${rows.map(r => _rowHtml(r, maxCpu)).join('')}</tbody></table></div>`
      : `<div class="empty">${escHtml(t('nothing'))}</div>`)
    + `<div class="steer-legend">${STEER_LEVELS.filter(l => l !== 'normal').map(l => `<span><b>${escHtml(t('level.' + l))}</b> ${escHtml(t('hint.' + l))}</span>`).join('')}</div>`;
  if (focus) {
    const back = Array.from(el.querySelectorAll('[data-k]')).find(x => x.getAttribute('data-k') === focus);
    if (back) /** @type {HTMLElement} */ (back).focus();
  }
}

export function loadSteering() {
  const live = latest('steering');
  return fetch('/api/steering').then(async r => {
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.error || i18n.t('common.requestFailed') + ' (HTTP ' + r.status + ')');
    return body;
  }).then(data => {
    if (!live()) return;
    _st.data = data;
    Object.keys(_st.draft).forEach(n => { const r = _row(n); if (!r || _same(_st.draft[n], _stored(r))) delete _st.draft[n]; });
    const el = document.activeElement;  // an open list must not be closed by a refresh
    if (!(el && el.tagName === 'SELECT' && el.closest('#steering-body'))) _render();
  }).catch(e => {
    if (!live()) return;
    const box = document.getElementById('steering-body');
    if (box && !_st.data) box.innerHTML = `<div class="empty">${escHtml(e.message)}</div>`; else showToast(e.message, 'fail');
  });
}

/** Open the tab for one project (Queue page button). */
export function tqOpenSteering(name) {
  const project = name || (S.selectedProject !== 'all' ? S.selectedProject : '');
  _st.query = project || '';
  const box = /** @type {HTMLInputElement | null} */ (document.getElementById('steering-search'));
  if (box) box.value = _st.query;
  const btn = /** @type {HTMLElement | null} */ (document.querySelector('#page-tabs [data-tab="steering"]'));
  if (btn) btn.click();
}

/** Header mark: how many projects are steered, so that no boost is forgotten. */
export function syncSteerChip(levels) {
  const el = document.getElementById('steer-chip');
  if (!el) return;
  const names = Object.keys(levels || {});
  el.hidden = !names.length;
  if (!names.length) return;
  el.textContent = t('chip', { n: names.length });
  el.title = names.map(n => `${n}: ${t('level.' + levels[n])}`).join('\n');
}

/** Small mark on a waiting task's row. */
export function steerTag(row) {
  const level = ((S.status && S.status.steer) || {})[row.project];
  if (!level || !STEER_LEVELS.includes(level) || !['queued', 'stopped'].includes(row.status)) return '';
  return `<span class="steer-tag steer-${level}" title="${escHtml(t('hint.' + level))}">${escHtml(t('level.' + level))}</span>`;
}
