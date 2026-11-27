// @ts-check
// Queue panel "top failures" strip: failed tasks of the last 24 h grouped by error code
// (GET /api/failures/summary), with "retry all with this code" via /api/tasks/retry-batch.
// Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { fetchJson } from '../core/api.js';
import { escHtml } from '../util/format.js';
import { openConfirm, showToast } from './modals.js';
import { _postJson } from './cfgmodal.js';
import { _appendProjectScopeParams, refresh } from '../core/refresh.js';
import { act as tqAct } from '../core/actions.js';

const MIN_GAP_MS = 30000;  // failures change slowly; the strip refetches at most this often
let _lastFetch = 0;
let _lastKey = '';
let _lastHtml = '';
/** @type {{ code: string, count: number, tasks: string[], projects: string[] }[]} */
let _codes = [];

/**
 * Refetch when the failed count or project scope changed, or MIN_GAP_MS passed.
 * @param {boolean} [force]
 */
export async function loadFailureSummary(force) {
  const el = document.getElementById('fail-summary');
  if (!el) return;
  const parts = ['hours=24'];
  _appendProjectScopeParams(parts);
  const failed = Number((S.status && S.status.status_counts && S.status.status_counts.failed) || 0);
  const key = parts.join('&') + '|' + failed;
  if (!force && key === _lastKey && Date.now() - _lastFetch < MIN_GAP_MS) return;
  _lastKey = key;
  _lastFetch = Date.now();
  const data = await fetchJson('/api/failures/summary?' + parts.join('&'), 8000, true);
  _codes = (data && Array.isArray(data.codes)) ? data.codes : [];
  renderFailureSummary();
}

export function renderFailureSummary() {
  const el = document.getElementById('fail-summary');
  if (!el) return;
  if (!_codes.length) { el.style.display = 'none'; el.innerHTML = ''; _lastHtml = ''; return; }
  const chips = _codes.slice(0, 5).map((g, i) => {
    const title = escHtml(g.projects.join(', '));
    return `<span class="fail-code" title="${title}"><code>${escHtml(g.code)}</code> × ${g.count}`
      + ` <button type="button" class="action-btn" data-click="${tqAct([['tqRetryFailureCode', i]])}">`
      + `${escHtml(i18n.t('failSummary.retry', { n: g.tasks.length }))}</button></span>`;
  }).join('');
  const html = `<span class="fail-summary-label">${escHtml(i18n.t('failSummary.title'))}</span>${chips}`;
  // Same content: keep the DOM (a rebuild mid-click swallowed the click on "retry").
  if (html !== _lastHtml || !el.firstChild) { el.innerHTML = html; _lastHtml = html; }
  el.style.display = 'flex';
}

/** Retry every listed task of one error code after a confirm. @param {number} idx */
export function tqRetryFailureCode(idx) {
  const g = _codes[Number(idx)];
  if (!g || !g.tasks.length) return;
  openConfirm(i18n.t('failSummary.confirm', { n: g.tasks.length, code: g.code }), async () => {
    try {
      await _postJson('/api/tasks/retry-batch', { task_ids: g.tasks });  // throws on !ok
      showToast(i18n.t('failSummary.done', { n: g.tasks.length }), 'ok');
      _lastKey = '';  // next refresh refetches
      refresh();
    } catch (e) {
      showToast(i18n.t('toast.actionFailed', { error: String((e && e.message) || e) }), 'err');
    }
  });
}
