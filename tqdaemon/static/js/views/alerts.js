// @ts-check
// Alerts tab: system alert toggles plus alert history. Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { escHtml, fmt } from '../util/format.js';
import { fetchJson, latest } from '../core/api.js';
import { projStyle } from '../util/projcolor.js';
import { _sendJson } from '../components/cfgmodal.js';
import { showToast } from '../components/modals.js';
import { tqAlertDetailHtml } from '../components/notifications.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';
import { _showPageEmpty } from '../core/loader.js';
import { refresh } from '../core/refresh.js';

// Keep in sync with SYSTEM_ALERT_KEYS in system_alerts.py (test_system_alerts enforces).
export const SYSTEM_ALERT_ORDER = ['any_failure', 'all_done', 'task_frozen', 'tq_stopped', 'run_anomaly', 'gpu_idle'];

export function tqPatchSystemAlert(key, field, checked) {
  const on = checked && typeof checked === 'object' ? checked.checked : checked;
  const body = {};
  body[field] = on ? 1 : 0;
  _sendJson('PATCH', '/api/alerts/system/' + encodeURIComponent(key), body)
    .then(() => { loadAlerts(); refresh(); })
    .catch(err => {
      // Server refused: put the checkbox back so the UI does not show a state that was not saved.
      if (checked && typeof checked === 'object' && 'checked' in checked) checked.checked = !on;
      showToast(String(err.message || err), 'err');
    });
}

/** Task start/finish Windows toasts (config toast_notifications) — not a system alert row. */
export function tqPatchTaskToasts(checked) {
  const on = checked && typeof checked === 'object' ? checked.checked : checked;
  return _sendJson('POST', '/api/config', { toast_notifications: on ? 1 : 0 })
    .then(() => {
      if (S.cfg) S.cfg.toast_notifications = on ? 1 : 0;
      showToast(i18n.t('alerts.taskToastsSaved'), 'ok');
      return loadAlerts();
    })
    .catch(err => {
      if (checked && typeof checked === 'object' && 'checked' in checked) checked.checked = !on;
      showToast(String(err.message || err), 'err');
    });
}

export function tqRequestNotifPermission() {
  if (!('Notification' in window)) { showToast(i18n.t('alerts.notSupported'), 'err'); return; }
  Notification.requestPermission().then(p => {
    showToast(p === 'granted' ? (i18n.t('alerts.notifGranted')) : (i18n.t('alerts.notifDenied')), p === 'granted' ? 'ok' : 'err');
    loadAlerts();
  });
}

export async function loadAlerts() {
  const live = latest('alerts');
  const [data, histData] = await Promise.all([
    fetchJson('/api/alerts/system', 8000, true),
    fetchJson('/api/notifications?kind=alert&limit=100', 8000, true),
  ]);
  if (!live()) return undefined;  // superseded by a newer load: not a failure (no back-off)
  if (!data) return false;
  S.systemAlerts = data.alerts || [];
  const hist = ((histData && histData.events) || []).slice().reverse();   // newest first
  const lastByKey = {};
  hist.forEach(ev => { const k = String(ev.status || '').replace('alert:', ''); if (!lastByKey[k]) lastByKey[k] = ev; });
  const tb = document.getElementById('alerts-tbody');
  if (!tb) return;
  const byKey = {};
  S.systemAlerts.forEach(a => { byKey[a.key] = a; });
  // Prefer known order; append any new API keys so a missing SYSTEM_ALERT_ORDER entry cannot hide a toggle.
  const seen = new Set();
  const rows = [];
  for (const k of SYSTEM_ALERT_ORDER) {
    if (byKey[k]) { rows.push(byKey[k]); seen.add(k); }
  }
  for (const a of S.systemAlerts) {
    if (a && a.key && !seen.has(a.key)) rows.push(a);
  }

  // Desktop notifications fire from the global notification poll (components/notifications.js),
  // once per new alert event, whichever tab is open.

  // Task start/finish Windows toasts (config) — independent of the system-alert rows.
  const taskToast = /** @type {HTMLInputElement | null} */ (document.getElementById('alerts-task-toast'));
  if (taskToast) {
    const v = S.cfg && S.cfg.toast_notifications;
    taskToast.checked = v === 1 || v === '1' || v === true || v === 'true' || v === 'yes';
  }

  // permission prompt banner
  const notifBanner = document.getElementById('alerts-notif-banner');
  if (notifBanner) {
    const perm = 'Notification' in window ? Notification.permission : 'unsupported';
    notifBanner.hidden = perm === 'granted' || perm === 'unsupported';
  }

  _showPageEmpty('alerts-empty', 'alerts-wrap', rows.length === 0);
  tb.innerHTML = rows.map(a => {
    const title = escHtml(i18n.t('alerts.sys.' + a.key));
    const desc = escHtml(i18n.t('alerts.sys.' + a.key + '.desc'));
    const key = escHtml(a.key);
    return `<tr>
      <td><div class="alert-sys-title">${title}</div><div class="alert-sys-desc">${desc}</div></td>
      <td><input type="checkbox" ${a.enabled ? 'checked' : ''}
        data-change="${tqAct([['tqPatchSystemAlert', key, 'enabled', TQ_THIS]])}"
        aria-label="${escHtml(i18n.t('alerts.enabled'))}"></td>
      <td><input type="checkbox" ${a.windows_toast ? 'checked' : ''}
        data-change="${tqAct([['tqPatchSystemAlert', key, 'windows_toast', TQ_THIS]])}"
        aria-label="${escHtml(i18n.t('alerts.windowsToast'))}"></td>
      <td>${a.firing ? escHtml(i18n.t('alerts.firing')) : '—'}</td>
      <td>${escHtml(String(a.fire_count != null ? a.fire_count : 0))}</td>
      <td>${a.last_fired_at ? escHtml(fmt(a.last_fired_at)) : '—'}${lastByKey[a.key] ? `<div class="alert-sys-desc" data-style="white-space:pre-line">${escHtml(String(lastByKey[a.key].description || '').split('\n')[0])}</div>` : ''}</td>
    </tr>`;
  }).join('');
  const hb = document.getElementById('alerts-hist-tbody');
  if (hb) {
    // Keep expanded history rows expanded across the periodic re-render.
    const openTs = new Set([...(hb.querySelectorAll ? hb.querySelectorAll('tr[data-ts]') : [])]
      .filter(tr => { const d = /** @type {HTMLElement | null} */ (tr.querySelector('.alert-detail')); return d && !d.hidden; })
      .map(tr => tr.getAttribute('data-ts')));
    _showPageEmpty('alerts-hist-empty', 'alerts-hist-wrap', hist.length === 0);
    hb.innerHTML = hist.map(ev => {
      const k = String(ev.status || '').replace('alert:', '');
      const d = ev.detail || {};
      const taskHtml = (d.project && d.task_id)
        ? `<span class="proj-tag" data-style="display:inline;${projStyle(d.project)}">${escHtml(d.project)}</span>/<span class="task-id-mono">${escHtml(d.task_id)}</span>`
        : '';
      const lines = String(ev.description || '').split('\n');
      const isOpen = openTs.has(String(ev.ts || ''));
      return `<tr data-style="cursor:pointer" data-ts="${escHtml(String(ev.ts || ''))}" data-click="${tqAct([['tqToggleAlertDetail', TQ_THIS]])}">
        <td>${escHtml(fmt(ev.ts))}</td>
        <td>${escHtml(i18n.t('alerts.sys.' + k) || k)}</td>
        <td>${taskHtml}</td>
        <td><div>${escHtml(lines[0])}</div>${lines.slice(1).map(l => `<div data-style="color:var(--text2);font-size:12px">${escHtml(l)}</div>`).join('')}
          <div class="alert-detail"${isOpen ? '' : ' hidden'} data-style="margin-top:6px">${tqAlertDetailHtml(ev)}</div></td>
      </tr>`;
    }).join('');
  }
}
