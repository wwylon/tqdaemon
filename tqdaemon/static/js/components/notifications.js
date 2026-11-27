// @ts-check
// In-UI notification bell: unseen badge, panel, alert toasts and alert detail html.
// Repeats are collapsed: one toast per alert kind + error code per 10 minutes, and consecutive identical
// panel rows show once with a ×N count. Quiet hours (prefs) mute desktop notifications and show on the bell.
// Helpers are imported; i18n is the page's classic script.
import { tqInQuietHours } from './prefs.js';
import { escHtml, dur, fmt } from '../util/format.js';
import { dismissOnOutsideClick } from '../util/popover.js';
import { showToast } from './modals.js';
import { STATUS_HEX } from '../util/colors.js';
import { projStyle } from '../util/projcolor.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';
import { tab } from '../core/nav.js';
import { friendlyErrorText } from '../util/labels.js';

// W6.5: in-UI notification bell
let _notifSince = '';
try { _notifSince = localStorage.getItem('tq_notif_since') || ''; } catch(e) {}
let _notifPanelOpen = false;

export function toggleNotifPanel() {
  _notifPanelOpen = !_notifPanelOpen;
  const p = document.getElementById('notif-panel');
  if (p) p.style.display = _notifPanelOpen ? 'block' : 'none';
  if (_notifPanelOpen) { tqSyncQuietIndicator(); _fetchNotifications(true); }
}

function _quietSpec() {
  try { return localStorage.getItem('tq_quiet_hours') || ''; } catch (_) { return ''; }
}

/** Bell + panel show when quiet hours are active (desktop notifications are muted then). */
export function tqSyncQuietIndicator(now) {
  const spec = _quietSpec();
  const quiet = tqInQuietHours(spec, now || new Date());
  const range = spec.replace(/\s+/g, '');
  const bell = document.getElementById('notif-bell');
  if (bell) {
    bell.classList.toggle('notif-quiet', quiet);
    const base = i18n.t('notif.title');
    bell.title = quiet ? base + ' — ' + i18n.t('notif.quietUntil', { t: range.split('-')[1] || '' }) : base;
  }
  const banner = document.getElementById('notif-quiet');
  if (banner) {
    banner.hidden = !quiet;
    banner.textContent = quiet ? i18n.t('notif.quietOn', { range }) : '';
  }
  return quiet;
}

/** Dedupe key: kind of event + error code (+ project for panel rows). */
export function tqNotifKey(ev, withProject) {
  const d = ev.detail || {};
  const code = d.error_code || ev.last_error_code || '';
  const proj = withProject ? String(ev.project || d.project || '') : '';
  return [String(ev.status || ''), code, proj].join('|');
}

const TOAST_DEDUPE_MS = 10 * 60 * 1000;
const _toastSeen = new Map();  // key -> { at: ms of last toast, held: alerts swallowed since }

/** Group new alert events by kind + error code; return the ones to toast, each with how many it stands for. */
export function tqDedupeAlertToasts(events, nowMs) {
  const groups = new Map();
  for (const e of events) {
    const k = tqNotifKey(e, false);
    const g = groups.get(k);
    if (g) { g.n++; g.ev = e; } else groups.set(k, { ev: e, n: 1 });
  }
  const out = [];
  for (const [k, g] of groups) {
    const seen = _toastSeen.get(k);
    if (seen && nowMs - seen.at < TOAST_DEDUPE_MS) { seen.held += g.n; continue; }
    out.push({ ev: g.ev, n: g.n + (seen ? seen.held : 0) });
    _toastSeen.set(k, { at: nowMs, held: 0 });
  }
  return out;
}

export function _notifMarkRead() {
  const evs = _notifLastEvents || [];
  if (evs.length) {
    const latest = evs[evs.length - 1].ts || '';
    if (latest > _notifSince) {
      _notifSince = latest;
      try { localStorage.setItem('tq_notif_since', _notifSince); } catch(e) {}
    }
  }
  const badge = document.getElementById('notif-badge');
  if (badge) badge.style.display = 'none';
}

let _notifLastEvents = [];
let _notifTypeFilter = 'all';   // all | alert | task
let _notifProjectFilter = '';   // '' = all projects
// ISO watermark of alert events already shown (toast + desktop notification). Kept in localStorage so a
// reload neither repeats them nor misses alerts that arrived while the page was closed. null = first visit:
// the first poll only sets the watermark.
let _notifToastSince = null;
try { _notifToastSince = localStorage.getItem('tq_notif_toast_since'); } catch (e) {}

export function tqSetNotifTypeFilter(kind) {
  _notifTypeFilter = kind === 'alert' || kind === 'task' ? kind : 'all';
  document.querySelectorAll('#notif-filter-bar [data-notif-type]').forEach(b => {
    b.classList.toggle('active', b.getAttribute('data-notif-type') === _notifTypeFilter);
  });
  _renderNotifPanel(_notifLastEvents);
}
export function tqSetNotifProjectFilter(el) {
  _notifProjectFilter = (el && el.value) ? String(el.value) : '';
  _renderNotifPanel(_notifLastEvents);
}
function _notifPassesFilters(ev) {
  const st = String(ev.status || '');
  const isAlert = st.startsWith('alert:');
  if (_notifTypeFilter === 'alert' && !isAlert) return false;
  if (_notifTypeFilter === 'task' && isAlert) return false;
  if (_notifProjectFilter) {
    const proj = String(ev.project || (ev.detail && ev.detail.project) || '');
    if (proj !== _notifProjectFilter) return false;
  }
  return true;
}
function _syncNotifProjectOptions(events) {
  const sel = document.getElementById('notif-proj-filter');
  if (!sel) return;
  const projs = new Set();
  (events || []).forEach(ev => {
    const p = ev.project || (ev.detail && ev.detail.project);
    if (p) projs.add(String(p));
  });
  const cur = _notifProjectFilter;
  const opts = ['<option value="">' + escHtml(i18n.t('notif.allProjects')) + '</option>'];
  [...projs].sort().forEach(p => {
    opts.push(`<option value="${escHtml(p)}"${p === cur ? ' selected' : ''}>${escHtml(p)}</option>`);
  });
  sel.innerHTML = opts.join('');
}

export function tqAlertDetailHtml(ev) {
  const d = ev.detail || {};
  const rows = [];
  const add = (k, v) => { if (v != null && v !== '') rows.push(`<div><span class="tq-muted">${escHtml(k)}:</span> ${escHtml(String(v))}</div>`); };
  if (d.project && d.task_id) {
    rows.push(
      `<div><span class="tq-muted">task:</span> `
      + `<span class="proj-tag" data-style="display:inline;${projStyle(d.project)}">${escHtml(d.project)}</span>`
      + `/<span class="task-id-mono">${escHtml(d.task_id)}</span></div>`
    );
  }
  add('error', d.error_label && d.error_code ? d.error_label + ' (' + d.error_code + ')' : (d.error_code || d.error_label));
  add(i18n.t('notif.exitCode'), d.exit_code);
  add(i18n.t('notif.stopReason'), d.stop_reason);
  add('attempt', d.attempt != null ? d.attempt + (d.max_attempts ? '/' + d.max_attempts : '') : '');
  add('elapsed', d.elapsed_sec != null ? dur(d.elapsed_sec) : '');
  add('started', d.started_at ? fmt(d.started_at) : '');
  add('worker', d.worker);
  add(i18n.t('notif.blockReason'), d.block_reason);
  add('run', d.run_id);
  if (d.failed_tasks && d.failed_tasks.length) add(i18n.t('notif.failedTasks'), d.failed_tasks.join(', '));
  if (d.last_hour_runs) add(i18n.t('notif.runsLastHour'), Object.entries(d.last_hour_runs).map(([k, v]) => k + ' ' + v).join(', '));
  const tail = (d.log_tail || []).length
    ? `<pre data-style="margin:6px 0 0;padding:6px 8px;background:var(--bg3);border-radius:4px;white-space:pre-wrap;font-size:11px">${escHtml(d.log_tail.join('\n'))}</pre>` : '';
  const open = (d.project && d.task_id)
    ? `<div data-style="margin-top:6px"><button type="button" class="cfg-btn" data-click="${tqAct([['tqOpenDrawer', String(d.project), String(d.task_id)]])}" data-click-stop>${escHtml(i18n.t('btn.detail'))}</button></div>` : '';
  return `<div data-style="font-size:12px;line-height:1.5">${rows.join('')}${tail}${open}</div>`;
}
export function tqToggleAlertDetail(el) {
  const d = el.querySelector('.alert-detail');
  if (d) d.hidden = !d.hidden;
}
export function _openAlertsTab() {
  const b = document.querySelector('[data-tab="alerts"]');
  if (b) tab('alerts', b);
}

// Browser notification for a new alert event. Only events newer than the first poll reach here,
// so a page reload does not re-fire old alerts; `tag` also lets the OS collapse duplicates.
function _desktopNotify(ev, title, body) {
  const N = typeof window !== 'undefined' ? window.Notification : undefined;
  if (typeof N !== 'function' || N.permission !== 'granted') return;
  try { if (tqInQuietHours(localStorage.getItem('tq_quiet_hours'), new Date())) return; } catch (_) {}
  try { new N(title, { body, tag: 'tq-' + String(ev.status || '') + '-' + String(ev.ts || '') }); } catch (_) {}
}

export function _fetchNotifications(showAll) {
  if (!showAll && typeof document !== 'undefined' && document.hidden) return;
  // While the panel is open the list keeps showing everything; the poll only feeds toasts and the badge.
  const listAll = showAll || _notifPanelOpen;
  const since = listAll ? '' : _notifSince;
  fetch('/api/notifications?limit=50' + (since ? '&since=' + encodeURIComponent(since) : ''))
    .then(r => r.json())
    .then(data => {
      const events = data.events || [];
      if (!showAll) {
        if (_notifToastSince !== null) {
          const fresh = events.filter(e => (e.ts || '') > _notifToastSince && String(e.status || '').startsWith('alert:'));
          tqDedupeAlertToasts(fresh, Date.now()).forEach(({ ev: e, n }) => {
            const st = String(e.status || '');
            const more = n > 1 ? '\n' + i18n.t('notif.similar', { n: n - 1 }) : '';
            const msg = (e.description || (e.project + '/' + e.task_id + ' ' + st)) + more;
            const kind = (st === 'alert:any_failure' || st === 'alert:tq_stopped' || st === 'alert:task_frozen' || st === 'alert:run_anomaly')
              ? 'err' : 'info';
            const ttl = e.detail && e.detail.title;
            showToast((ttl ? ttl + '\n' : '') + msg, kind, 9000, _openAlertsTab);
            _desktopNotify(e, ttl || st, msg);
          });
        }
        tqSyncQuietIndicator();
        let latest = _notifToastSince || '';
        events.forEach(e => {
          if ((e.ts || '') > latest) latest = e.ts;
        });
        _notifToastSince = latest || '';
        try { localStorage.setItem('tq_notif_toast_since', _notifToastSince); } catch (e) {}
      }
      _notifLastEvents = events;
      // Count unseen
      const unseen = _notifLastEvents.filter(e => (e.ts || '') > _notifSince).length;
      const badge = document.getElementById('notif-badge');
      if (badge) {
        badge.textContent = unseen > 99 ? '99+' : String(unseen || '');
        badge.style.display = unseen > 0 ? 'inline-block' : 'none';
      }
      if (_notifPanelOpen) _renderNotifPanel(_notifLastEvents);
    }).catch(() => {});
}

export function _renderNotifPanel(events) {
  const list = document.getElementById('notif-list');
  if (!list) return;
  _syncNotifProjectOptions(events);
  const filtered = (events || []).filter(_notifPassesFilters);
  if (!filtered.length) {
    list.innerHTML = `<div data-style="padding:16px;color:var(--muted);text-align:center">${i18n.t('notif.noNotifications')}</div>`;
    return;
  }
  const STATUS_ICON = {completed:'✓', failed:'✗', interrupted:'⚠', suspended:'⏸', stopped:'⏹', started:'▶'};
  const STATUS_CLR = STATUS_HEX;
  // Newest first; a run of identical events (same kind, error code and project) shows once with ×N.
  const rows = [];
  for (const ev of [...filtered].reverse()) {
    const prev = rows[rows.length - 1];
    if (prev && tqNotifKey(prev.ev, true) === tqNotifKey(ev, true)) { prev.n++; prev.unseen = prev.unseen || (ev.ts || '') > _notifSince; continue; }
    rows.push({ ev, n: 1, unseen: (ev.ts || '') > _notifSince });
  }
  list.innerHTML = rows.map(({ ev, n, unseen }) => {
    const st = String(ev.status || '');
    const isAlert = st.startsWith('alert:');
    const icon = isAlert ? '!' : (STATUS_ICON[ev.status] || '•');
    const clr = isAlert ? '#f59e0b' : (STATUS_CLR[ev.status] || '#6b7280');
    const d = ev.ts ? new Date(ev.ts).toLocaleTimeString() : '';
    const count = n > 1 ? `<span class="notif-count" title="${escHtml(i18n.t('notif.repeatTitle', { n }))}">×${n}</span>` : '';
    const label = isAlert
      ? `<strong>${escHtml((ev.detail && ev.detail.title) || st)}</strong><div data-style="white-space:pre-line;font-size:12px">${escHtml(ev.description || '')}</div>
         <div class="alert-detail" hidden>${tqAlertDetailHtml(ev)}</div>`
      : `<strong><span class="proj-tag" data-style="display:inline;${projStyle(ev.project||'')}">${escHtml(ev.project||'')}</span>/${escHtml(ev.task_id||'')}</strong>
      <span class="notif-status" data-style="color:${clr}">${escHtml(ev.status||'')}</span>`;
    const err = (!isAlert && ev.last_error_code)
      ? `<span class="notif-err" title="${escHtml(ev.last_error_code)}">${escHtml(friendlyErrorText(ev.last_error_code, ev.block_reason || ''))}</span>` : '';
    return `<div class="notif-row${unseen ? ' unseen' : ''}${isAlert ? ' clickable' : ''}" ${isAlert ? `data-click="${tqAct([['tqToggleAlertDetail', TQ_THIS]])}"` : ''}>
      <span class="notif-icon" data-style="color:${clr}">${icon}</span>
      <div class="notif-body">${label}${err}</div>
      <span class="notif-time">${count}${d}</span>
    </div>`;
  }).join('');
}

// Close panel on outside click
dismissOnOutsideClick('notif-panel', 'notif-bell', {
  isOpen: () => _notifPanelOpen,
  close: panel => { _notifPanelOpen = false; panel.style.display = 'none'; },
});
