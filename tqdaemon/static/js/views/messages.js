// @ts-check
// Messages tab: what tqdaemon told projects (tqdaemon.messages), with acknowledge.
// Helpers are imported; i18n is the page's classic script.
import { escHtml, fmt } from '../util/format.js';
import { fetchJson, latest } from '../core/api.js';
import { projStyle } from '../util/projcolor.js';
import { tqHeaderProject, _showPageEmpty } from '../core/loader.js';
import { openConfirm, showToast } from '../components/modals.js';
import { act as tqAct } from '../core/actions.js';

const SEV_CLASS = { action: 'err', warn: 'warn', info: '' };

/** Keys (project + kind) of the message groups that are unfolded. */
const _openGroups = new Set();

/** Newest first, what needs a person on top; open messages of one project and kind fold into one entry.
 * @param {any[]} rows @returns {{ key: string, head: any, rest: any[] }[]} */
export function groupMessages(rows) {
  /** @type {Map<string, { key: string, head: any, rest: any[] }>} */
  const groups = new Map();
  for (const m of rows) {
    const key = m.acked_at ? 'id:' + m.id : m.project + ' ' + m.kind;
    const g = groups.get(key);
    if (g) g.rest.push(m);
    else groups.set(key, { key, head: m, rest: [] });
  }
  const urgent = g => (g.head.severity === 'action' && !g.head.acked_at ? 0 : 1);
  return [...groups.values()].sort((a, b) => urgent(a) - urgent(b));
}

export function tqToggleMessageGroup(key) {
  if (!_openGroups.delete(key)) _openGroups.add(key);
  loadMessages();
}

export async function loadMessages() {
  const live = latest('messages');
  const box = /** @type {HTMLInputElement | null} */ (document.getElementById('messages-all'));
  const proj = tqHeaderProject();
  const info = /** @type {HTMLInputElement | null} */ (document.getElementById('messages-info'));
  const qs = 'newest=1&limit=500' + (info && info.checked ? '' : '&attention=1') + (box && box.checked ? '&all=1' : '') + (proj ? '&project=' + encodeURIComponent(proj) : '');
  const data = await fetchJson('/api/messages?' + qs, 8000, true);
  if (!live()) return undefined;  // superseded by a newer load: not a failure (no back-off)
  if (!data) return false;
  const rows = (data.messages || []).slice().reverse();
  const tb = document.getElementById('messages-tbody');
  if (!tb) return;
  _showPageEmpty('messages-empty', 'messages-wrap', rows.length === 0);
  tb.innerHTML = groupMessages(rows).map(g => messageRowHtml(g.head, g)
    + (_openGroups.has(g.key) ? g.rest.map(m => messageRowHtml(m)).join('') : '')).join('');
  loadSubscriptions();
  // F-408: the nav badge has one writer - the live SSE count (refresh.js); this tab only shows <=500 filtered rows.
}

/** One table row; text fields are escaped, the ack button is a delegated action. ``group``: the row heads a fold. */
export function messageRowHtml(m, group) {
  const rest = group ? group.rest.length : 0;
  const fold = rest ? ` <button type="button" class="cfg-btn msg-fold" data-click="${tqAct([['tqToggleMessageGroup', group.key]])}" aria-expanded="${_openGroups.has(group.key) ? 'true' : 'false'}">${escHtml(i18n.t('messages.similar', { n: rest }))}</button>` : '';
  const ackKind = rest ? ` <button class="cfg-btn" data-click="${tqAct([['tqAckMessageKind', String(m.project), String(m.kind)]])}">${escHtml(i18n.t('messages.ackKind'))}</button>` : '';
  const pj = `<span class="proj-tag" data-style="${projStyle(m.project)}">${escHtml(m.project)}</span>`;
  const count = m.count > 1 ? ` <span class="muted">×${Number(m.count)}</span>` : '';
  const sent = (m.channels || []).map(c => escHtml(c)).join(', ');
  const ack = m.acked_at
    ? `<span class="muted">${escHtml(i18n.t('messages.acked'))}</span>`
    : `<button class="cfg-btn" data-click="${tqAct([['tqAckMessage', Number(m.id)]])}">${escHtml(i18n.t('messages.ack'))}</button>`;
  const summary = m.summary ? `<div class="muted">${escHtml(m.summary)}</div>` : '';
  return `<tr>
    <td>${escHtml(fmt(m.ts))}</td>
    <td>${pj}</td>
    <td><span class="sev ${SEV_CLASS[m.severity] || ''}">${escHtml(m.severity)}</span></td>
    <td><code>${escHtml(m.kind)}</code></td>
    <td><strong>${escHtml(m.title)}</strong>${count}${fold}${summary}</td>
    <td>${sent}</td>
    <td>${ack}${ackKind}</td>
  </tr>`;
}

/** Close every open message of the selected project, or of all projects (`tq messages ack --all [--project P]`).
 * F-408: asks first, and respects the project picked in the header. */
export function tqAckAllMessages() {
  const proj = tqHeaderProject();
  _ackMany(proj ? i18n.t('messages.ackAllProjectConfirm', { project: proj }) : i18n.t('messages.ackAllConfirm'), proj, '');
}

/** Close every open message of one project and kind. */
export function tqAckMessageKind(project, kind) {
  _ackMany(i18n.t('messages.ackKindConfirm', { project, kind }), project, kind);
}

function _ackMany(msg, project, kind) {
  openConfirm(msg, async () => {
    const qs = new URLSearchParams();
    if (project) qs.set('project', project);
    if (kind) qs.set('kind', kind);
    // A path of its own: an older daemon answers 404 instead of ignoring the kind and closing everything.
    const url = (kind ? '/api/messages/ack-kind' : '/api/messages/ack-all') + (qs.toString() ? '?' + qs : '');
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) { showToast(j.error || ('HTTP ' + r.status), 'err'); return; }
    loadMessages();
  });
}

export async function tqAckMessage(id) {
  const r = await fetch(`/api/messages/${Number(id)}/ack`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || !j.ok) { showToast(j.error || ('HTTP ' + r.status), 'err'); return; }
  loadMessages();
}

export function tqToggleMessagesAll() { loadMessages(); }

// --- Subscriptions panel: which kinds each channel of the selected project receives (writes messaging.yaml) ---

export async function loadSubscriptions() {
  const box = document.getElementById('subs-body');
  const hint = document.getElementById('subs-hint');
  if (!box) return;
  const proj = tqHeaderProject();
  const feed = /** @type {HTMLAnchorElement | null} */ (document.getElementById('messages-feed'));
  if (feed) feed.href = '/api/messages.atom' + (proj ? '?project=' + encodeURIComponent(proj) : '');
  if (!proj) { box.innerHTML = ''; if (hint) hint.hidden = false; return; }
  if (hint) hint.hidden = true;
  const cfg = await fetchJson('/api/messages/config?project=' + encodeURIComponent(proj), 8000, true);
  if (!cfg) return;
  box.innerHTML = subscriptionsHtml(cfg);
}

/** Table of channels with an editable mask and minimum severity per channel (text is escaped). */
export function subscriptionsHtml(cfg) {
  const rows = Object.keys(cfg.channels || {}).map(name => {
    const c = cfg.channels[name];
    const sev = ['info', 'warn', 'action'].map(s =>
      `<option value="${s}"${s === (c.min_severity || 'info') ? ' selected' : ''}>${escHtml(s)}</option>`).join('');
    const where = c.path || c.url || '';
    const missing = c.exists === false ? ` <span class="sev warn">${escHtml(i18n.t('messages.noMailbox'))}</span>` : '';
    return `<tr>
      <td><code>${escHtml(name)}</code></td>
      <td>${escHtml(c.type)}${where ? `<div class="muted">${escHtml(where)}${missing}</div>` : ''}</td>
      <td>${escHtml(c.defined_by || '')}</td>
      <td><input type="text" id="sub-mask-${escHtml(name)}" value="${escHtml((c.mask || []).join(' '))}" size="34" aria-label="${escHtml(i18n.t('messages.mask'))}"></td>
      <td><select id="sub-sev-${escHtml(name)}">${sev}</select></td>
      <td><button class="cfg-btn" data-click="${tqAct([['tqSaveSubscription', cfg.project, name]])}">${escHtml(i18n.t('messages.save'))}</button></td>
    </tr>`;
  }).join('');
  const warns = (cfg.warnings || []).map(w => `<div class="muted">⚠ ${escHtml(w)}</div>`).join('');
  return `<div class="table-responsive"><table>
    <thead><tr><th>${escHtml(i18n.t('messages.colChannel'))}</th><th>${escHtml(i18n.t('messages.colType'))}</th>
    <th>${escHtml(i18n.t('messages.colDefinedBy'))}</th><th>${escHtml(i18n.t('messages.mask'))}</th>
    <th>${escHtml(i18n.t('messages.colSeverity'))}</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>${warns}`;
}

export async function tqSaveSubscription(project, channel) {
  const mask = /** @type {HTMLInputElement | null} */ (document.getElementById('sub-mask-' + channel));
  const sev = /** @type {HTMLSelectElement | null} */ (document.getElementById('sub-sev-' + channel));
  const body = { project, channel, mask: (mask ? mask.value : '').split(/[\s,]+/).filter(Boolean), min_severity: sev ? sev.value : 'info' };
  const r = await fetch('/api/message-subscriptions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || !j.ok) { showToast(j.error || ('HTTP ' + r.status), 'err'); return; }
  showToast(i18n.t('messages.saved'), 'ok');
  loadSubscriptions();
}
