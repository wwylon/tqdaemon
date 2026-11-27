// @ts-check
// API tokens tab. Helpers are imported; i18n is the page's classic script.
import { escHtml, fmt } from '../util/format.js';
import { fetchJson, latest } from '../core/api.js';
import { _postJson, _sendJson } from '../components/cfgmodal.js';
import { openConfirm, showToast } from '../components/modals.js';
import { act as tqAct } from '../core/actions.js';
import { _showPageEmpty } from '../core/loader.js';

export async function loadApiTokens() {
  const live = latest('tokens');
  const data = await fetchJson('/api/tokens', 8000, true);
  if (!live()) return undefined;  // superseded by a newer load: not a failure (no back-off)
  if (!data) return false;
  const rows = data.tokens || [];
  const tb = document.getElementById('tokens-tbody');
  if (!tb) return;
  _showPageEmpty('tokens-empty', 'tokens-wrap', rows.length === 0);
  tb.innerHTML = rows.map(r => `<tr>
    <td>${escHtml(r.name)}</td>
    <td class="task-id-mono">${escHtml(r.prefix)}</td>
    <td>${escHtml(r.scope)}${r.projects && r.projects.length ? ' · ' + escHtml(r.projects.join(', ')) : ''}</td>
    <td>${escHtml(fmt(r.created_at))}</td>
    <td>${escHtml(r.last_used_at ? fmt(r.last_used_at) : '—')}</td>
    <td>${escHtml(_expiryText(r))}</td>
    <td>${escHtml(r.revoked_at ? fmt(r.revoked_at) : '')}</td>
    <td>${r.revoked_at ? '' : `<button type="button" class="cfg-btn" data-click="${tqAct([['tqRotateToken', Number(r.id)]])}">${escHtml(i18n.t('api.rotate'))}</button> <button type="button" class="cfg-btn" data-click="${tqAct([['tqRevokeToken', Number(r.id)]])}">${escHtml(i18n.t('api.revoke'))}</button>`}</td>
  </tr>`).join('');
}

/** "never", the expiry time, or "expired" (the daemon already refuses an expired token). */
export function _expiryText(r) {
  if (!r.expires_at) return '—';
  return Date.parse(r.expires_at) <= Date.now() ? i18n.t('api.expired') : fmt(r.expires_at);
}

/** F-409: show a new secret once - with a copy button - and wipe it from the page after 60 s. */
let _onceTimer = null;
export function _showOnce(token) {
  const once = document.getElementById('token-once');
  if (!once) return;
  once.hidden = false;
  once.innerHTML = `${escHtml(i18n.t('api.once'))} <code class="task-id-mono">${escHtml(token || '')}</code> `
    + `<button type="button" class="cfg-btn" data-click="${tqAct([['tqCopyOnceToken']])}">${escHtml(i18n.t('btn.copy'))}</button>`;
  once.dataset.token = token || '';
  if (_onceTimer) clearTimeout(_onceTimer);
  _onceTimer = setTimeout(() => { once.hidden = true; once.innerHTML = ''; once.dataset.token = ''; _onceTimer = null; }, 60000);
}

export function tqCopyOnceToken() {
  const once = document.getElementById('token-once');
  const token = once ? once.dataset.token || '' : '';
  if (!token || !navigator.clipboard) return;
  navigator.clipboard.writeText(token).then(() => showToast(i18n.t('api.copied'), 'ok')).catch(() => {});
}
export function tqCreateToken(ev) {
  if (ev) ev.preventDefault();
  _postJson('/api/tokens', {
    name: /** @type {HTMLInputElement} */ (document.getElementById('token-name')).value.trim(),
    scope: /** @type {HTMLInputElement} */ (document.getElementById('token-scope')).value,
    projects: (/** @type {HTMLInputElement} */ (document.getElementById('token-projects')).value || '').trim(),
    expires_in_days: (/** @type {HTMLInputElement | null} */ (document.getElementById('token-expires'))?.value || '').trim() || null,
  }).then(data => {
    _showOnce(data.token);
    const name = /** @type {HTMLInputElement | null} */ (document.getElementById('token-name'));
    if (name) name.value = '';
    loadApiTokens();
  }).catch(err => showToast(String(err.message || err), 'err'));
  return false;
}

/** New secret with the same name/scope/projects/lifetime; the old token stops working at once. */
export function tqRotateToken(id) {
  _postJson('/api/tokens/' + encodeURIComponent(id) + '/rotate', {})
    .then(data => {
      _showOnce(data.token);
      loadApiTokens();
    })
    .catch(err => showToast(String(err.message || err), 'err'));
}

/** F-409: revoking cannot be undone - ask first. */
export function tqRevokeToken(id) {
  openConfirm(i18n.t('api.revokeConfirm'), () => _sendJson('DELETE', '/api/tokens/' + encodeURIComponent(id))
    .then(() => loadApiTokens())
    .catch(err => showToast(String(err.message || err), 'err')));
}
