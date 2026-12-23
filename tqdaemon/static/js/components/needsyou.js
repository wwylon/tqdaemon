// @ts-check
// Queue page, one line for what needs a person: new failures, interrupted tasks, silent runs, a stopped daemon.
// Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { act as tqAct } from '../core/actions.js';
import { dur, escHtml } from '../util/format.js';

let _lastHtml = '';

/** Seconds without output after which a running task counts as silent. */
export function silentAfterSec() { return parseFloat(S.cfg && S.cfg.frozen_threshold_sec) || 600; }

/** Running tasks that printed nothing for longer than the "frozen" limit. @returns {any[]} */
export function silentRuns() {
  const limit = silentAfterSec();
  return ((S.status && S.status.running) || []).filter(r => Number(r.idle_sec) > limit);
}

/** Text for a running task that reports no percentage. */
export function idleText(r) {
  const idle = Number(r && r.idle_sec) || 0;
  if (idle > silentAfterSec()) return i18n.t('queue.silentFor', { dur: dur(idle) });
  if (!r || !r.last_log_line) return i18n.t('log.noOutput');
  return i18n.t('task.lastOutputAgo', { dur: dur(idle) });
}

/** Repaint the line from the last health answer (S.health) and the running tasks. */
export function renderNeedsYou() {
  const el = document.getElementById('needs-you');
  if (!el) return;
  // Acknowledged failures are known already: they do not need anyone.
  const parts = ((S.health && S.health.parts) || []).filter(p => p.kind !== 'failed')
    .map(p => `<span>${escHtml(i18n.t('health.part.' + p.kind, { n: p.count }))}</span>`);
  const silent = silentRuns();
  if (silent.length) {
    parts.push(`<button type="button" class="needs-link" data-click="${tqAct([['tqOpenDrawer', String(silent[0].project), String(silent[0].task_id)]])}">`
      + `${escHtml(i18n.t('queue.silentCount', { n: silent.length }))}</button>`);
  }
  let html = '';
  if (parts.length) {
    const c = (S.health && S.health.counts) || {};
    html = `<strong>${escHtml(i18n.t('queue.needsYou'))}</strong>${parts.join('')}<span class="needs-actions">`
      + (c.new_failed ? `<button type="button" class="cfg-btn" data-click="${tqAct([['tqHealthClick']])}">${escHtml(i18n.t('queue.reviewFailures'))}</button>`
        + `<button type="button" class="cfg-btn" title="${escHtml(i18n.t('health.ackTitle'))}" data-click="${tqAct([['tqHealthAck']])}">${escHtml(i18n.t('health.ack'))}</button>` : '')
      + '</span>';
  }
  el.hidden = !html;
  if (html !== _lastHtml) { el.innerHTML = html; _lastHtml = html; }  // same content: a click in progress survives
}
