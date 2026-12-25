// @ts-check
// Data refresh: /api/status polling, status pill/title/health indicators, offline + SSE indicators, live-update
// transport (SSE with polling heartbeat) and per-tab data loading. Views and helpers are imported explicitly
// (they used to be page globals resolved at call time). Refresh bookkeeping is module-local.
import { queueStatusParam, noteOpenViewMissing } from '../components/queuefilters.js';
import { S } from '../core/state.js';
import { tqPerfEnabled, tqDominantTimingPhase, tqEventSource, fetchJsonEtag as _fetchJsonEtag } from './api.js';
import { tqRefreshFitsNow } from '../components/fitsnow.js';
import { idleText, renderNeedsYou, silentAfterSec } from '../components/needsyou.js';
import { inputValue, dur, qrowId } from '../util/format.js';
import { loadFailureSummary } from '../components/failsummary.js';
import { _populateProjectChips, _populateProjectSelect, _populateWorkerSelect, _updateBrokenDepsBanner, _updateProjectChipStates, _updateTagChips, syncQueueProjects } from '../components/filterbars.js';
import { applyLogSearch as _applyLogSearch } from '../components/logpanel.js';
import { _fetchLog } from '../components/runlogs.js';
import { _etaRemainingSec, _gaugeStructureKey, _patchDashboardLive, _runningIdentity } from '../components/runmetrics.js';
import { _populateSetBar } from '../components/setfilter.js';
import { tqBusy, tqLoadTab, tqRefreshActivePage } from './loader.js';
import { _captureLogScrollStates, _pageSize, _restoreLogScrollStates, jumpToStatus, setQueueActive } from './nav.js';
import { renderGauges, renderWorkers } from '../views/machine.js';
import { _populateGroupChips, _updateGroupChips, loadGroups } from '../views/groups.js';
import { renderHistory } from '../views/history.js';
import { renderQueue } from '../views/queue.js';
import { loadResources } from '../views/resources.js';
import { loadSteering, syncSteerChip } from '../views/steering.js';
import { loadUsage } from '../views/usage.js';
import { showToast } from '../components/modals.js';

export function _loadTabData(name) {
  if (name === 'queue' || name === 'history' || name === 'workers') return refresh();
  if (name === 'groups') return loadGroups();
  if (name === 'resources') { tqRefreshFitsNow(true); return loadResources(); }
  if (name === 'usage') return loadUsage();
  if (name === 'steering') return loadSteering();
}

/** Load a tab's data with the loading indicator (tqBusy). */
export function tqLoadTabBusy(name) {
  return tqBusy(Promise.all([_loadTabData(name), tqLoadTab(name)]), name);
}

// ---- Data fetch ----

let _refreshInFlight = false;
let _refreshPending = false;   // a call arrived while in-flight; re-run once after
let _refreshFailStreak = 0;    // require consecutive failures before offline banner

// SSE must not hammer /api/dashboard on every data_version bump (daemon metrics writes).
const _QUEUE_REFRESH_MIN_MS = 15000;
let _lastQueueFullRefresh = 0;
let _queueRefreshTimer = null;

/** True when an SSE snapshot's data_version differs from the last one seen (or the server sends none); records it. */
export function _dataVersionChanged(dv) {
  if (dv != null && dv === S.lastDataVersion) return false;
  S.lastDataVersion = dv;
  return true;
}

/** Structural queue identity — ignores live elapsed/idle so SSE metrics do not force renderQueue. */
/** F-287: cheap project-list fingerprint (avoids JSON.stringify of the full array). */
export function _projectsFingerprint(projects) {
  if (!projects || !projects.length) return '';
  return projects.length + ':' + projects.join('\0');
}

/** Membership-only fingerprint for project sets (ignores live running/queued counts). */
export function _projectSetsMembershipKey(ps) {
  if (!ps || typeof ps !== 'object') return '';
  const flat = ps.flat || {};
  const parts = Object.keys(flat).sort().map(p => {
    const n = flat[p] || {};
    const direct = (n.direct_projects || []).slice().sort().join(',');
    return p + '=' + direct;
  });
  const unset = ((ps.unset && ps.unset.projects) || []).slice().sort().join(',');
  return parts.join('|') + '#unset:' + unset;
}

export function _queueStructuralKey(q, tasks) {
  const parts = (tasks || []).map(t =>
    [t.project, t.task_id, t.status, t.priority, ((S.status && S.status.steer) || {})[t.project] || '', t.run_id || '', t.enabled === false ? 0 : 1,
     t.last_error_code || '', t.block_reason || '', (t.missing_deps && t.missing_deps.length) || 0,
     // F-184: unmet dep fingerprint so name/status flips refresh the dep line.
     (t.depends_on || []).join(',') + '|' + Object.entries(t.dep_status || {}).map(([k, v]) => k + '=' + v).join(',')].join(':')
  );
  return String(q && q.total != null ? q.total : parts.length) + '#' + parts.join('|');
}

/** Structural history identity — avoids JSON.stringify of full run payloads. */
export function _historyStructuralKey(h) {
  const runs = Array.isArray(h) ? h : ((h && h.runs) || []);
  const head = [h && h.total, h && h.offset, h && h.limit].join('|');
  const body = runs.map(r =>
    [r.run_id, r.status, r.exit_code != null ? r.exit_code : '', r.worker_id || ''].join(':')
  ).join(',');
  return head + '#' + body;
}

/** Merge SSE running[] into S.queue + patch progress DOM without a full table rebuild. */
export function _patchQueueLiveFromRunning(running) {
  if (!running || !running.length || !S.queue || !S.queue.length) return;
  const byKey = {};
  for (const t of running) byKey[t.project + '/' + t.task_id] = t;
  // Index mobile cards once per patch (was a full querySelectorAll per running task).
  const cards = {};
  document.querySelectorAll('[data-q-card]').forEach(el => { cards[el.getAttribute('data-q-card')] = el; });
  for (const t of S.queue) {
    const live = byKey[t.project + '/' + t.task_id];
    if (!live) continue;
    if (live.elapsed_sec != null) t.elapsed_sec = live.elapsed_sec;
    if (live.progress_pct != null) t.progress_pct = live.progress_pct;
    if (live.idle_sec != null) t.idle_sec = live.idle_sec;
    if (live.active_idle_sec != null) t.active_idle_sec = live.active_idle_sec;
    if (live.last_log_line != null) t.last_log_line = live.last_log_line;
    if (live.run_id != null) t.run_id = live.run_id;
    if (live.progress_health) t.progress_health = live.progress_health;
    // Desktop table row and/or mobile card (F-165).
    const row = typeof qrowId === 'function' ? document.getElementById(qrowId(t.project, t.task_id)) : null;
    const cardKey = String(t.project) + '/' + String(t.task_id);
    const card = cards[cardKey] || null;
    const roots = [row, card].filter(Boolean);
    if (!roots.length) continue;
    for (const root of roots) {
      const pbar = /** @type {HTMLElement | null} */ (root.querySelector('[data-q-pbar]'));
      if (pbar && live.progress_pct != null) pbar.style.width = Math.min(100, live.progress_pct) + '%';
      const eta = root.querySelector('[data-q-eta]');
      if (eta && live.progress_pct != null) {
        const rem = (typeof _etaRemainingSec === 'function')
          ? _etaRemainingSec(t, live.elapsed_sec, live.progress_pct) : null;
        eta.textContent = rem != null
          ? i18n.t('task.pctEta', { pct: live.progress_pct.toFixed(0), dur: dur(rem) })
          : (live.progress_pct.toFixed(0) + '%');
      }
      const idleEl = root.querySelector('[data-q-idle]');
      if (idleEl && live.idle_sec != null) {
        idleEl.textContent = idleText(live);
        idleEl.classList.toggle('q-silent', live.idle_sec > silentAfterSec());
      }
      const elapsedEl = root.querySelector('[data-q-elapsed]');
      if (elapsedEl && live.elapsed_sec != null) {
        elapsedEl.textContent = dur(live.elapsed_sec);
      }
      const logEl = root.querySelector('[data-q-log]');
      if (logEl && live.last_log_line != null) {
        logEl.textContent = live.last_log_line || (typeof i18n !== 'undefined' ? i18n.t('log.noOutput') : '');
      }
    }
  }
}

function _scheduleQueueRefresh(delayMs, forceSoon) {
  if (document.hidden) return;
  if (forceSoon) {
    if (_queueRefreshTimer) { clearTimeout(_queueRefreshTimer); _queueRefreshTimer = null; }
    _queueRefreshTimer = setTimeout(() => {
      _queueRefreshTimer = null;
      _lastQueueFullRefresh = Date.now();
      refresh();
    }, Math.max(0, delayMs));
    return;
  }
  if (_queueRefreshTimer) return;
  const since = Date.now() - _lastQueueFullRefresh;
  const wait = Math.max(delayMs || 0, _QUEUE_REFRESH_MIN_MS - since);
  _queueRefreshTimer = setTimeout(() => {
    _queueRefreshTimer = null;
    _lastQueueFullRefresh = Date.now();
    refresh();
  }, Math.max(0, wait));
}

/** Messages tab badge from the status payload: it used to change only while that tab was open. */
export function _applyMessagesBadge(n) {
  const badge = document.getElementById('nav-messages-badge');
  if (!badge || typeof n !== 'number') return;
  badge.textContent = String(n);
  badge.hidden = n === 0;
  badge.setAttribute('aria-label', `${n} open messages`);  // a bare number means nothing to a screen reader
  _syncInboxBadge();
}

/** Menu entry "Messages": open messages plus alerts, whose own numbers are on their tabs. */
function _syncInboxBadge() {
  const el = document.getElementById('nav-inbox-badge');
  if (!el) return;
  const n = ['nav-messages-badge', 'nav-alerts-badge'].reduce((sum, id) => {
    const b = document.getElementById(id);
    return sum + (b && !b.hidden ? Number(b.textContent) || 0 : 0);
  }, 0);
  el.textContent = String(n);
  el.hidden = n === 0;
}

export function _updateStatusPill(s) {
  if (!s || typeof s !== 'object') return;
  const counts = s.status_counts;
  if (counts && typeof counts === 'object') {
    const setCount = (id, n, hideWhenZero = false) => {
      const el = document.getElementById(id);
      if (!el) return;
      const v = Number(n) || 0;
      el.textContent = String(v);
      if (hideWhenZero) {
        const btn = el.closest('button');
        if (btn) btn.hidden = v === 0;
      }
    };
    setCount('sc-running', counts.running);
    setCount('sc-queued', counts.queued);
    setCount('sc-completed', counts.completed);
    setCount('sc-failed', counts.failed);
    setCount('sc-interrupted', counts.interrupted, true);
    setCount('sc-suspended', counts.suspended, true);
    setCount('sc-stopped', counts.stopped, true);
  }
  _updatePageTitle(s);
  _updateHealth(s.health);
  const badge = document.getElementById('nav-alerts-badge');
  if (badge && s.alert_firing != null) {
    const n = Number(s.alert_firing) || 0;
    badge.hidden = n <= 0;
    badge.textContent = String(n);
    _syncInboxBadge();
  }
  const n = (s.running || []).length;
  const pill = document.getElementById('daemon-pill');
  if (pill) {
    pill.className = 'status-pill ' + (n > 0 ? 'pill-ok' : 'pill-idle');
    pill.textContent = n > 0 ? i18n.t('status.nRunning', {n}) : i18n.t('status.idle');
  }
  const cfg = s.config || S.cfg || {};
  const maxTasks = parseInt(cfg.max_running_tasks) || 0;
  const overLimit = document.getElementById('over-limit-warn');
  if (overLimit) overLimit.style.display = (maxTasks > 0 && n > maxTasks) ? '' : 'none';
  const vbadge = document.getElementById('version-badge');
  if (vbadge && s.version) {
    const sha = s.git_sha && s.git_sha !== 'unknown' ? ` · ${s.git_sha}` : '';
    vbadge.textContent = i18n.t('app.versionBadge', {version: s.version, schema: s.schema_version}) + sha;
  }
}

/** Browser tab title: tq {running}/{failed}/{queued} [project]. */
export function _updatePageTitle(s) {
  const c = (s && s.status_counts) || {};
  const running = Number(c.running) || 0;
  const failed = Number(c.failed) || 0;
  const queued = c.queued != null
    ? (Number(c.queued) || 0)
    : (Number(s && s.queued_count) || 0);
  let title = 'tq ' + running + '/' + failed + '/' + queued;
  const h = s && s.health;
  if (h && h.level !== 'green' && h.icons) title = h.icons.level[h.level] + ' ' + title;
  const proj = (S.selectedProject && S.selectedProject !== 'all') ? S.selectedProject : '';
  if (proj) title += ' ' + proj;
  document.title = title;
}
/** Queue health pill, favicon dot and Acknowledge button (tqdaemon/health.py). */
const _HEALTH_COLORS = {red: '#ef4444', amber: '#f59e0b', green: '#22c55e'};
let _health = null;
export function _updateHealth(h) {
  const pill = document.getElementById('health-pill');
  if (!pill || !h || !h.level) return;
  _health = h;
  S.health = h;
  renderNeedsYou();
  const icons = h.icons || {level: {}, parts: {}};
  // Blocked projects (frozen) are shown in the queue's "active" view, not in the header pill.
  const parts = (h.parts || []).filter(p => p.kind !== 'frozen');
  pill.hidden = false;
  pill.className = 'health-pill health-' + h.level;
  pill.textContent = (icons.level[h.level] || '') + ' ' + (parts.length
    ? parts.map(p => (icons.parts[p.kind] || '') + (p.kind === 'daemon_down' || p.kind === 'http_down' ? '' : p.count)).join(' ')
    : i18n.t('health.ok'));
  const lines = parts.map(p => (icons.parts[p.kind] || '') + ' ' + i18n.t('health.part.' + p.kind, {n: p.count}));
  const keys = [].concat(h.new_failed || [], h.interrupted || []);
  pill.title = (lines.length ? lines.join('\n') : i18n.t('health.ok')) + (keys.length ? '\n\n' + keys.join('\n') : '');
  const ack = document.getElementById('health-ack');
  if (ack) ack.hidden = !(h.counts && h.counts.new_failed);
  _setHealthFavicon(h.level);
}
let _faviconLevel = null;
export function _setHealthFavicon(level) {
  if (_faviconLevel === level) return;
  _faviconLevel = level;
  const link = /** @type {HTMLLinkElement | null} */ (document.querySelector('link[rel="icon"]'));
  if (!link) return;
  link.href = 'data:image/svg+xml,' + encodeURIComponent(
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><text y='26' font-size='28'>📋</text>"
    + "<circle cx='25' cy='7' r='7' fill='" + _HEALTH_COLORS[level] + "' stroke='#fff' stroke-width='1.5'/></svg>");
}
window.tqHealthClick = function () {
  const c = (_health && _health.counts) || {};
  // Failures: the "active" view (no frozen/paused projects), narrowed to what the badge counts.
  if (c.new_failed || c.failed) {
    setQueueActive();
    jumpToStatus('failed', { newFailed: !!c.new_failed });
  }
  else if (c.interrupted) jumpToStatus('interrupted');
  else if (c.frozen) jumpToStatus('running');
};
window.tqHealthAck = async function () {
  const r = await fetch('/api/health/ack', {method: 'POST'});
  if (!r.ok) {
    showToast(i18n.t('common.requestFailed'), 'err');
    return;
  }
  const d = await r.json().catch(() => ({}));
  if (d && d.health) _updateHealth(d.health);
  refresh();
};

window.tqUpdatePageTitle = function () {
  if (S.status) _updatePageTitle(S.status);
};

/** Project scope for header counts / dashboard status (matches refresh()). */
export function _statusScopeProject() {
  if (Array.isArray(S.selectedProjects) && S.selectedProjects.length === 1) {
    return S.selectedProjects[0];
  }
  if (Array.isArray(S.selectedProjects) && S.selectedProjects.length > 1) {
    return '';
  }
  if (S.selectedProject && S.selectedProject !== 'all') return S.selectedProject;
  if (S.queueProjectFilter && S.queueProjectFilter !== 'all') return S.queueProjectFilter;
  return '';
}

export function _appendProjectScopeParams(parts) {
  if (Array.isArray(S.selectedProjects) && S.selectedProjects.length > 1) {
    parts.push(`projects=${encodeURIComponent(S.selectedProjects.join(','))}`);
  } else {
    const proj = _statusScopeProject();
    if (proj) parts.push(`project=${encodeURIComponent(proj)}`);
  }
  if (S.setFilter) parts.push(`set=${encodeURIComponent(S.setFilter)}`);
}

/**
 * SSE /api/events is always fleet-wide. When a project chip is selected, keep
 * status_counts/queued_count from the last scoped /api/status refresh and filter
 * running[] — otherwise the top bar and dashboard flash between all vs project.
 */
export function _scopeStatusPayload(s) {
  if (s && typeof s === 'object') S.fleetRunning = s.running || [];  // the sidebar shows the whole computer
  const proj = _statusScopeProject();
  if (!proj || !s || typeof s !== 'object') return s;
  const prev = S.status || {};
  const out = Object.assign({}, s, {
    running: (s.running || []).filter(t => t.project === proj),
  });
  if (prev.status_counts && typeof prev.status_counts === 'object') {
    out.status_counts = prev.status_counts;
  }
  if (prev.queued_count != null) {
    out.queued_count = prev.queued_count;
  } else if (out.status_counts && out.status_counts.queued != null) {
    out.queued_count = Number(out.status_counts.queued) || 0;
  }
  return out;
}

// Expanded log/history panes are deleted on collapse, but rows that leave the page while open
// keep their entry. Keep the newest few (insertion order) so a long session cannot grow these.
const _UI_MAP_CAP = 40;
function _capUiMaps() {
  for (const m of [S.expandedLogs, S.expandedHistory, S.logSearch]) {
    if (!m) continue;
    const keys = Object.keys(m);
    for (let i = 0; i < keys.length - _UI_MAP_CAP; i++) delete m[keys[i]];
  }
}

const _SLOW_ERR = 'dashboard slow';

/** Change key for the workers table: the fields it renders, not a full JSON.stringify per refresh. */
function _workersKey(ws) {
  if (!Array.isArray(ws)) return '';
  return ws.map(w => [w.worker_id, w.status, w.last_seen, w.version, w.version_ok, w.version_note,
    w.schema_version, w.cpu_cores, w.ram_gib, w.gpu_vram_gib, w.os, w.arch,
    Array.isArray(w.projects) ? w.projects.join(',') : w.projects].join('')).join('');
}
const _DASH_SNAPSHOT_KEY = 'tq_dash_snapshot';

/** Last dashboard body for this exact request URL (per tab session), or null. */
function _readDashSnapshot(url) {
  try {
    const raw = sessionStorage.getItem(_DASH_SNAPSHOT_KEY);
    if (!raw) return null;
    const snap = JSON.parse(raw);
    return snap && snap.url === url && snap.data && snap.data.status ? snap.data : null;
  } catch (_) { return null; }
}

function _writeDashSnapshot(url, data) {
  try { sessionStorage.setItem(_DASH_SNAPSHOT_KEY, JSON.stringify({ url, data })); } catch (_) { /* quota / private mode */ }
}

export async function refresh() {
  if (_refreshInFlight) { _refreshPending = true; return; }
  _refreshInFlight = true;
  try {
    const proj = _statusScopeProject();
    const parts = [];
    _appendProjectScopeParams(parts);
    const onHistory = !!document.getElementById('history')?.classList.contains('active');
    // One status per request (the server reads the first): the queue's own must not reach History.
    if (!onHistory && queueStatusParam()) parts.push(queueStatusParam());
    if (!proj && !(S.selectedProjects || []).length && S.queueActiveOnly) parts.push('hide_blocked=1');
    if (!onHistory && S.queueNewFailedOnly && S.queueStatusFilter === 'failed') parts.push('new_failed=1');
    if (S.tagFilter) parts.push(`tag=${encodeURIComponent(S.tagFilter)}`);
    if (S.groupFilter) parts.push(`group=${encodeURIComponent(S.groupFilter)}`);
    // R8: mine scope → started_by (operator from prefs / TQ_OPERATOR equivalent).
    if (S.mineOnly && S.operator) parts.push(`started_by=${encodeURIComponent(S.operator)}`);
    // Determine active tab for /api/dashboard so it bundles the right payload.
    const _wrkEl = document.getElementById('workers');
    const dashTab = onHistory ? 'history'
      : (_wrkEl && _wrkEl.classList.contains('active')) ? 'workers' : 'queue';
    // The server reads the first value of each param, so send queue OR history
    // search/limit/offset — never both (a duplicate made History ignore its own).
    if (dashTab === 'history') {
      const _hSearch = inputValue('history-search');
      if (_hSearch.trim()) parts.push(`search=${encodeURIComponent(_hSearch.trim())}`);
      if (S.historyStatusFilter && S.historyStatusFilter !== 'all') {
        parts.push(`status=${encodeURIComponent(S.historyStatusFilter)}`);
      }
      // F-258: server-side sort across pages
      parts.push(`sort=${encodeURIComponent(S.historySort.field || 'run_id')}`);
      parts.push(`sort_dir=${S.historySort.dir > 0 ? 'asc' : 'desc'}`);
      if (S.globalWorkerFilter) {
        parts.push(`worker=${encodeURIComponent(S.globalWorkerFilter)}`);
      }
      // Offset paging (fixed page size) — avoid cumulative re-fetch up to 1000.
      const _hLim = S.historyPageSize || 20;
      parts.push(`limit=${_hLim}`);
      parts.push(`offset=${S.historyOffset || 0}`);
    } else {
      const _qSearch = inputValue('queue-search');
      if (_qSearch.trim()) parts.push(`search=${encodeURIComponent(_qSearch.trim())}`);
      parts.push(`sort=${encodeURIComponent(S.queueSort.field)}`);
      parts.push(`sort_dir=${S.queueSort.dir > 0 ? 'asc' : 'desc'}`);
      // An extra flag, not sort=group: a daemon older than this page ignores it and still sorts by status.
      if (S.queueSort.field === 'status') parts.push('grouped=1');
      // F-258: server-side worker filter (paged)
      if (S.globalWorkerFilter) {
        parts.push(`worker=${encodeURIComponent(S.globalWorkerFilter)}`);
      }
      parts.push(`limit=${_pageSize()}`);
      parts.push(`offset=${S.queuePage * _pageSize()}`);
    }
    const narrowed = parts.some(p => /^(status|search|worker|tag|group|started_by|hide_blocked|new_failed)=/.test(p));
    parts.push(`tab=${dashTab}`);
    const _perfOn = tqPerfEnabled();
    if (_perfOn) parts.push('timing=1');

    const dashUrl = '/api/dashboard?' + parts.join('&');
    // First paint: show the last snapshot of this view from sessionStorage at once, then fetch
    // the live one right after (a busy daemon can take seconds to answer).
    const cached = !S.lastRefreshTime ? _readDashSnapshot(dashUrl) : null;
    if (cached) _refreshPending = true;
    const fetched = cached
      ? { data: cached, etag: '', notModified: false, wallMs: 0, serverTiming: '', status: 200, timedOut: false }
      : await _fetchJsonEtag(dashUrl, 15000, S.dashboardEtagUrl === dashUrl && !S.forceQueueRender ? S.dashboardEtag : '');
    const { data: resp, etag: newEtag, notModified, wallMs, serverTiming, status: httpStatus, timedOut } = fetched;
    if (timedOut) throw new Error(_SLOW_ERR);

    function _tqPerfNote(base) {
      if (!_perfOn) return base;
      const dom = tqDominantTimingPhase(serverTiming || '');
      const bit = (wallMs != null ? wallMs + 'ms' : '') + (dom ? ' · ' + dom : '');
      return bit ? (base + ' · ' + bit) : base;
    }

    if (notModified) {
      // Nothing changed — update timestamps and bail early.
      _refreshFailStreak = 0;
      S.lastRefreshTime = Date.now();
      S.sseState = 'live';
      _updateSseIndicator();
      const el = document.getElementById('last-updated');
      if (el) el.textContent = _tqPerfNote(i18n.t('status.updatedJustNow'));
      const resolvers = S.refreshResolvers.splice(0);
      resolvers.forEach(fn => fn());
      return;
    }

    if (httpStatus === 401 || httpStatus === 403) {
      // The daemon is up but wants a token: say so instead of "offline / connecting".
      _refreshFailStreak = 0;
      const pill = document.getElementById('daemon-pill');
      if (pill) {
        pill.className = 'status-pill pill-fail';
        pill.textContent = i18n.t('status.tokenRequired');
        pill.title = i18n.t('status.tokenRequiredTitle');
      }
      // Wave G: persistent auth banner until a token is saved.
      _setAuthBanner(true);
      S.sseState = 'error';
      _updateSseIndicator();
      S.refreshResolvers.splice(0).forEach(fn => fn());
      _promptApiTokenOnce();
      return;
    }
    if (!resp || typeof resp !== 'object' || !resp.status) {
      throw new Error('dashboard unreachable');
    }

    if (!cached) {
      S.dashboardEtag = newEtag || '';
      S.dashboardEtagUrl = dashUrl;
      _writeDashSnapshot(dashUrl, resp);
    }
    const s = resp.status;
    const q = resp.queue || {};
    if (noteOpenViewMissing(q)) _refreshPending = true;
    const h = resp.history || {};
    const w = resp.workers || null;
    const tg = resp.tags || {};
    const pr = resp.project_roots || null;

    _refreshFailStreak = 0;
    S.status = s;
    S.cfg = s.config || {};
    _applyMessagesBadge(s.unacked_messages);
    syncSteerChip(s.steer);
    _updateStatusPill(s);
    _setOffline(false);
    _setHealthBanner(false);
    const sseFull = !!(s.sse && s.sse.max > 0 && s.sse.open >= s.sse.max);
    _setLifecycle({ ...(s.lifecycle || {}), sse_full: sseFull }, Array.isArray(s.running) ? s.running.length : 0);
    const dotEarly = document.getElementById('live-dot');
    if (dotEarly) dotEarly.classList.add('live');
    if (tg && tg.tags) { S.allTags = tg.tags || []; S.allTagProjects = tg.tag_projects || {}; }
    if (pr && typeof pr === 'object') S.projectRoots = pr;
    // Apply set membership before rebuilding the header select (projects nest under sets).
    let setsMembershipChanged = false;
    if (resp.project_sets && typeof resp.project_sets === 'object') {
      setsMembershipChanged = _projectSetsMembershipKey(resp.project_sets) !== _projectSetsMembershipKey(S.projectSets);
      S.projectSets = resp.project_sets;
      _populateSetBar();
    }
    if (s.project_set_map && typeof s.project_set_map === 'object') {
      S.projectSetMap = s.project_set_map;
    }

    let projectsChanged = false;
    if (s.projects && _projectsFingerprint(s.projects) !== _projectsFingerprint(S.projects)) {
      S.projects = s.projects;
      projectsChanged = true;
    }
    if (Array.isArray(resp.my_projects)) {
      if (resp.my_projects.join('') !== (S.myProjects || []).join('')) {
        S.myProjects = resp.my_projects;
        projectsChanged = true;
      }
    } else if (!S.mineOnly) {
      S.myProjects = [];
    }
    if ((projectsChanged || setsMembershipChanged) && S.projects) _populateProjectSelect(S.projects);
    if (projectsChanged && S.projects) _populateProjectChips(S.projects);
    else _updateProjectChipStates();

    const tasks = Array.isArray(q) ? q : (q.tasks || []);
    // Only the active tab's section is bundled; keep the other sections' last state.
    const hasQueue = resp.queue != null;
    const hasHistory = resp.history != null;
    // Cheap structural key (not full JSON.stringify) — live elapsed/progress ignored.
    const queueStr = hasQueue ? _queueStructuralKey(q, tasks) : S.prevQueueStr;
    const historyStr = hasHistory ? _historyStructuralKey(h) : S.prevHistoryStr;
    const workersStr = w != null ? _workersKey(w) : S.prevWorkersStr;

    const runningIdentity = _runningIdentity(s.running, s.config || S.cfg);
    const gaugeStruct = _gaugeStructureKey(s, s.config || S.cfg);

    let queueChanged = hasQueue && queueStr !== S.prevQueueStr;
    let historyChanged = hasHistory && historyStr !== S.prevHistoryStr;
    let workersChanged = w != null && workersStr !== S.prevWorkersStr;
    let dashStructureChanged = runningIdentity !== S.prevRunningStr
      || gaugeStruct !== S.prevGaugeStructStr
      || !document.querySelector('#gauges [data-gauge]');

    if (hasQueue) {
      S.queue = Array.isArray(q) ? q : (q.tasks || []); S.queueTotal = q.total || S.queue.length;
      S.queueStatusCounts = (!Array.isArray(q) && q.status_counts) || null;
      S.queueProjectCounts = (!Array.isArray(q) && q.project_counts) || null;
      S.queueNarrowed = narrowed;
      syncQueueProjects();
      // The first load does not know how many tasks the folded sections hold: load the full page once it does.
      if (dashTab === 'queue' && S.queueFolded.length && Number(q.limit) < _pageSize()) _refreshPending = true;
      S.brokenDeps = Array.isArray(q) ? [] : (q.broken_deps || []);
      _updateBrokenDepsBanner();
      if (!Array.isArray(q) && q.error === 'project_required_for_sort') {
        try { showToast(q.message || i18n.t('queue.pickProjectSort'), 'warn'); } catch (_) {}
        // Fall back to status sort so the next refresh is usable.
        S.queueSort = { field: 'status', dir: 1 };
      }
    }
    if (hasHistory) { S.history = Array.isArray(h) ? h : (h.runs || []); S.historyTotal = h.total || S.history.length; }
    if (w != null) S.workers = w;
    S.prevQueueStr = queueStr;
    S.prevHistoryStr = historyStr;
    if (w != null) S.prevWorkersStr = workersStr;
    S.prevRunningStr = runningIdentity;
    S.prevGaugeStructStr = gaugeStruct;
    _lastQueueFullRefresh = Date.now();
    // F-174: refresh group chips only when the project scope changes (not every refresh).
    const chipScope = S.selectedProject || 'all';
    if (chipScope !== S._groupChipScope) {
      S._groupChipScope = chipScope;
      _populateGroupChips();
    } else {
      _updateGroupChips();
    }
    if (workersChanged) {
      _populateWorkerSelect(S.workers);
    }
    const scrollStates = _captureLogScrollStates();

    if (dashStructureChanged) {
      try { renderGauges(); } catch(e2) { console.error('[tq] renderGauges threw:', e2); throw new Error('renderGauges: ' + e2.message, { cause: e2 }); }
    } else {
      _patchDashboardLive();
    }

    if (queueChanged || S.forceQueueRender) {
      S.forceQueueRender = false;
      try {
        renderQueue();
        for (const [preId, state] of Object.entries(S.logSearch)) {
          if (state && state.query && document.getElementById(preId)) {
            _applyLogSearch(preId, state.query, state.current || 0);
            const inp = /** @type {HTMLInputElement | null} */ (document.getElementById('log-search-inp-' + preId));
            if (inp) inp.value = state.query;
          }
        }
      } catch(e2) { console.error('[tq] renderQueue threw:', e2); throw new Error('renderQueue: ' + e2.message, { cause: e2 }); }
    } else if (hasQueue) {
      _patchQueueLiveFromRunning(s.running);
    }
    if (hasQueue) loadFailureSummary().catch(() => {});  // throttled inside; never blocks the refresh
    _updateTagChips();

    if (historyChanged) {
      try { renderHistory(); } catch(e2) { console.error('[tq] renderHistory threw:', e2); throw new Error('renderHistory: ' + e2.message, { cause: e2 }); }
    }

    if (workersChanged) {
      try { renderWorkers(); } catch(e2) { console.error('[tq] renderWorkers threw:', e2); throw new Error('renderWorkers: ' + e2.message, { cause: e2 }); }
    }

    _restoreLogScrollStates(scrollStates);

    S.lastRefreshTime = Date.now();
    _capUiMaps();
    tqRefreshActivePage();
    S.sseState = 'live';  // I1
    _updateSseIndicator();
    const el = document.getElementById('last-updated');
    if (el) el.textContent = _tqPerfNote(i18n.t('status.updatedJustNow'));
    // Resolve B4/setProjectAndWait resolvers
    const resolvers = S.refreshResolvers.splice(0);
    resolvers.forEach(fn => fn());
  } catch(e) {
    console.error('[tq] refresh() threw:', e, e && e.stack);
    // Waiters (setProjectAndWait) must not hang until the daemon comes back.
    S.refreshResolvers.splice(0).forEach(fn => fn());
    // A render threw after the change-detection keys were stored: reset them so the next refresh re-renders instead of freezing.
    S.prevQueueStr = S.prevHistoryStr = S.prevWorkersStr = S.prevRunningStr = S.prevGaugeStructStr = '';
    S.dashboardEtag = '';  // a 304 next time would skip the re-render and freeze the UI
    // F-207: render bugs must not flip the UI to offline (that is for network/auth).
    const msg = String((e && e.message) || e || '');
    if (msg === _SLOW_ERR) {
      // Reachable but slow: keep the data on screen, warn amber, never flip to offline.
      _refreshFailStreak = 0;
      _setHealthBanner(true, 'slow');
    } else if (msg.startsWith('renderQueue:') || msg.startsWith('renderGauges:') || msg.startsWith('renderHistory:') || msg.startsWith('renderWorkers:')) {
      _refreshFailStreak = 0;
    } else {
      _refreshFailStreak += 1;
      if (_refreshFailStreak >= 3) {
        _setOffline(true);
        _setHealthBanner(true, 'offline');
        const pill = document.getElementById('daemon-pill');
        if (pill) {
          pill.className = 'status-pill pill-fail';
          pill.textContent = i18n.t('status.connecting');
        }
        const dot = document.getElementById('live-dot');
        if (dot) dot.classList.remove('live');
        S.sseState = 'error';
        _updateSseIndicator();
      } else if (_refreshFailStreak >= 2) {
        _setHealthBanner(true, 'streak');
      }
    }
  } finally {
    _refreshInFlight = false;
    if (_refreshPending) { _refreshPending = false; refresh(); }
  }
}

let _isOffline = false;
let _offlineSince = 0;     // Date.now() when the offline banner went up
let _nextRetryAt = 0;      // when the heartbeat will try again (0 = unknown)
let _wakeHeartbeat = null; // resolves the heartbeat's current wait ("Retry now")
let _retryTick = 0;
/** Countdown line in the offline banner: "Retrying in 12s". Re-arms itself once a second while offline. */
function _paintRetryCountdown() {
  if (_retryTick) clearTimeout(_retryTick);
  _retryTick = 0;
  const el = document.getElementById('offline-retry-in');
  if (!_isOffline) { if (el) el.textContent = ''; return; }
  const sec = Math.max(0, Math.ceil((_nextRetryAt - Date.now()) / 1000));
  if (el) el.textContent = _nextRetryAt ? i18n.t('header.retryIn', { s: sec }) : '';
  _retryTick = setTimeout(_paintRetryCountdown, 1000);
}
/** "Retry now" in the offline banner: end the heartbeat's back-off wait and refresh at once. */
export function tqRetryNow() {
  if (_wakeHeartbeat) { const w = _wakeHeartbeat; _wakeHeartbeat = null; w(); return; }
  refresh();
}
/** Show the daemon's own state: shutdown stage (stopping or handing over tasks) or drain mode (no new starts). */
export function _setLifecycle(info, runningCount) {
  const banner = document.getElementById('lifecycle-banner');
  if (!banner) return;
  const i = info || {};
  let key = '';
  if (i.shutting_down) key = i.keep_runs ? 'lifecycle.shutdownHandover' : 'lifecycle.shutdownStopping';
  else if (i.draining) key = 'lifecycle.draining';
  else if (i.sse_full) key = 'lifecycle.sseFull';  // every live-stream slot is taken: more tabs/log views get refused
  if (!key) { banner.style.display = 'none'; banner.textContent = ''; _syncBannerLayout(); return; }
  banner.textContent = i18n.t(key, { n: Number(runningCount || 0) });
  banner.style.display = '';
  _syncBannerLayout();
  _a11yAnnounce(banner.textContent);
}
let _a11yLast = '';
function _a11yAnnounce(msg) {
  const live = document.getElementById('tq-a11y-live');
  if (!live || !msg || msg === _a11yLast) return;
  _a11yLast = msg;
  // Direct set (no rAF): avoids 0ms timer noise in tests and duplicate announces.
  live.textContent = msg;
}
export function _setOffline(offline) {
  if (offline === _isOffline) return;
  _isOffline = offline;
  const banner = document.getElementById('offline-banner');
  if (banner) banner.style.display = offline ? '' : 'none';
  _syncBannerLayout();
  if (offline) {
    _offlineSince = Date.now();
    if (!_retryTick) _paintRetryCountdown();
  } else {
    _paintRetryCountdown();  // clears the countdown line and stops its timer
    const away = _offlineSince ? Math.round((Date.now() - _offlineSince) / 1000) : 0;
    _offlineSince = 0;
    showToast(i18n.t('status.reconnected', { s: away }), 'ok');
  }
  _a11yAnnounce(offline
    ? (i18n.t('header.offlineBanner'))
    : (i18n.t('status.online')));
  // Do not call refresh() here — caller already refreshed / is about to.
}

/** Wave G: show a persistent auth banner when the daemon wants a token. */
export function _setAuthBanner(on) {
  let banner = document.getElementById('auth-banner');
  if (!banner && on) {
    banner = document.createElement('div');
    banner.id = 'auth-banner';
    banner.className = 'tq-banner tq-banner-warn';
    banner.setAttribute('role', 'status');
    banner.innerHTML = `<span>${i18n.t('status.tokenRequiredTitle') || 'API token required — open Prefs or the login prompt.'}</span>`
      + ` <button type="button" class="btn-link" id="auth-banner-login">${i18n.t('auth.tokenPromptTitle') || 'Authenticate'}</button>`;
    const host = document.getElementById('offline-banner')?.parentElement || document.body;
    host.insertBefore(banner, host.firstChild);
    banner.querySelector('#auth-banner-login')?.addEventListener('click', () => {
      try { localStorage.removeItem('tq_token'); } catch (_) {}
      _promptApiTokenOnce();
    });
  }
  if (banner) banner.style.display = on ? '' : 'none';
  if (!on && banner && banner.parentElement) {
    /* keep element for next 401 */
  }
  _syncBannerLayout();
}

let _healthBannerOn = false;
/** Amber banner for high refresh-fail streak or SSE starvation (offline uses #offline-banner). */
export function _setHealthBanner(on, kind) {
  const banner = document.getElementById('health-banner');
  if (!banner) return;
  const show = !!on && !_isOffline;
  if (show === _healthBannerOn && !kind) {
    _syncBannerLayout();
    return;
  }
  _healthBannerOn = show;
  banner.style.display = show ? '' : 'none';
  if (show) {
    const span = banner.querySelector('span') || banner;
    span.textContent = i18n.t(kind === 'streak' ? 'header.offlineBanner'
      : kind === 'slow' ? 'header.slowBanner' : 'header.sseStarveBanner');
    _a11yAnnounce(span.textContent);
  }
  _syncBannerLayout();
}

function _syncBannerLayout() {
  const header = document.getElementById('main-header');
  if (!header) return;
  const offline = document.getElementById('offline-banner');
  const health = document.getElementById('health-banner');
  const life = document.getElementById('lifecycle-banner');
  let top = 0;
  if (offline && offline.style.display !== 'none') top += 36;
  if (health && health.style.display !== 'none') top += 36;
  if (life && life.style.display !== 'none') top += 36;
  header.style.marginTop = top ? top + 'px' : '0';
}

let _tokenPromptOpen = false;
/** One-shot token prompt when the daemon rejects the request (stores localStorage tq_token for api.js). */
export function _promptApiTokenOnce() {
  if (_tokenPromptOpen) return;
  let have = '';
  try { have = localStorage.getItem('tq_token') || ''; } catch (_) {}
  if (have) return;
  const om = typeof globalThis.openModal === 'function' ? globalThis.openModal : null;
  if (!om) return;
  _tokenPromptOpen = true;
  const body = document.createElement('div');
  body.innerHTML = `<p>${(globalThis.i18n ? globalThis.i18n.t('auth.tokenPrompt') : 'API token required')}</p>`
    + `<input id="tq-auth-token" type="password" autocomplete="off" data-style="width:100%;box-sizing:border-box" maxlength="256">`;
  om({
    title: globalThis.i18n ? globalThis.i18n.t('auth.tokenPromptTitle') : 'Authentication',
    body,
    onDismiss: () => { _tokenPromptOpen = false; },
    actions: [
      { label: globalThis.i18n ? globalThis.i18n.t('btn.cancel') : 'Cancel', onClick: () => { _tokenPromptOpen = false; } },
      {
        label: globalThis.i18n ? globalThis.i18n.t('btn.ok') : 'OK',
        primary: true,
        onClick: () => {
          const inp = /** @type {HTMLInputElement | null} */ (body.querySelector('#tq-auth-token'));
          const v = (inp && inp.value || '').trim();
          _tokenPromptOpen = false;
          if (!v) return;
          try { localStorage.setItem('tq_token', v); } catch (_) {}
          _setAuthBanner(false);
          try { sessionStorage.setItem('tq_token', v); } catch (_) {}
          if (typeof globalThis.showToast === 'function') {
            globalThis.showToast(globalThis.i18n ? globalThis.i18n.t('auth.tokenSaved') : 'Token saved', 'ok');
          }
          if (typeof refresh === 'function') refresh();
        },
      },
    ],
  });
}

// I1/I2: SSE connection indicator
export function _updateSseIndicator() {
  const dot = document.getElementById('sse-dot');
  if (!dot) return;
  let title;
  if (S.sseState === 'live') {
    dot.style.background = 'var(--ok)'; title = i18n.t('sse.live');
  } else if (S.sseState === 'polling') {
    dot.style.background = '#f59e0b'; title = i18n.t('sse.polling');
  } else if (S.sseState === 'error') {
    dot.style.background = 'var(--fail)'; title = i18n.t('sse.error');
  } else if (S.sseState === 'paused') {
    dot.style.background = 'var(--muted)'; title = i18n.t('sse.paused');
  } else {
    dot.style.background = 'var(--muted)'; title = i18n.t('sse.connecting');
  }
  // Announce only on change (deduped in _a11yAnnounce).
  if (dot.title !== title) _a11yAnnounce(title);
  dot.title = title;
}

export const SSE_HIDDEN_CLOSE_MS = 120000;

// F-256: coalesce SSE-driven DOM work so it never races a concurrent refresh().
let _uiUpdateRaf = 0;
let _pendingSsePayload = null;

function _applySseUi(s) {
  if (_refreshInFlight) {
    // refresh() owns the next paint; keep S mutated by the caller and skip DOM.
    return;
  }
  const prevRunIdentity = S.prevRunningStr;
  const runIdentity = _runningIdentity(s.running, s.config || S.cfg);
  const gaugeStruct = _gaugeStructureKey(s, s.config || S.cfg);
  const structural = runIdentity !== prevRunIdentity;
  if (structural || gaugeStruct !== S.prevGaugeStructStr
      || !document.querySelector('#gauges [data-gauge]')) {
    S.prevRunningStr = runIdentity;
    S.prevGaugeStructStr = gaugeStruct;
    renderGauges();
  } else {
    _patchDashboardLive();
  }
  _patchQueueLiveFromRunning(s.running);
  _updateStatusPill(s);
  // Full queue/history refetch: soon on membership change; else at most every 15s on data_version.
  if (_dataVersionChanged(s.data_version)) {
    if (structural) _scheduleQueueRefresh(400, true);
    else _scheduleQueueRefresh(1000, false);
  }
}

function scheduleUiUpdate(s) {
  _pendingSsePayload = s;
  if (_uiUpdateRaf) return;
  _uiUpdateRaf = requestAnimationFrame(() => {
    _uiUpdateRaf = 0;
    const payload = _pendingSsePayload;
    _pendingSsePayload = null;
    if (payload) _applySseUi(payload);
  });
}

/** Connect the live event stream and start the polling heartbeat. Called once from boot. */
export function startLiveUpdates() {
  // I-10: "X seconds ago" counter (started here, not at import, so tests can load the module)
  setInterval(function() {
    if (!S.lastRefreshTime || S.sseState === 'paused') return;  // a hidden tab is not "daemon unreachable"
    const sec = Math.round((Date.now() - S.lastRefreshTime) / 1000);
    const el = document.getElementById('last-updated');
    if (el) el.textContent = sec <= 2 ? i18n.t('status.updatedJustNow') : i18n.t('status.updatedAgo', {n: sec});
    // I1: flag error after 30s with no update (visible tabs only — F-255 follow-on)
    if (document.hidden) return;
    if (sec > 30 && S.sseState !== 'error' && S.sseState !== 'paused') {
      S.sseState = 'error'; _updateSseIndicator();
    }
    if (sec > 30 && S.sseState !== 'paused') {
      _setHealthFavicon('red');
      _setHealthBanner(true, 'sse');
    } else if (sec <= 30 && S.sseState === 'live') {
      _setHealthBanner(false);
    }
  }, 1000);
  let _sse = null;
  let _sseActive = false;
  function _onSSEMessage(s) {
    if (!s || typeof s !== 'object' || !('running' in s)) return;
    s = _scopeStatusPayload(s);
    // Mutate state immediately; schedule one rAF for DOM (F-256).
    S.status = s;
    S.cfg = s.config || {};
    _applyMessagesBadge(s.unacked_messages);
    syncSteerChip(s.steer);
    if (s.projects && _projectsFingerprint(s.projects) !== _projectsFingerprint(S.projects)) {
      S.projects = s.projects;
      _populateProjectSelect(S.projects);
      _populateProjectChips(S.projects);
    } else {
      _updateProjectChipStates();
    }
    S.lastRefreshTime = Date.now();
    _refreshFailStreak = 0;
    S.sseState = 'live'; _updateSseIndicator();
    _setOffline(false);
    _setHealthBanner(false);
    const dot = document.getElementById('live-dot');
    if (dot) dot.classList.add('live');
    scheduleUiUpdate(s);
  }
  // F-255: openStream owns reconnect; outer handler only updates UI indicators.
  function startSSE() {
    if (_sse) { _sse.onopen = _sse.onmessage = _sse.onerror = null; _sse.close(); _sse = null; }
    try {
      const es = tqEventSource('/api/events');
      _sse = es;
      es.onopen = function() { _sseActive = true; S.sseState = 'live'; _updateSseIndicator(); };
      es.onmessage = function(ev) {
        try { _onSSEMessage(JSON.parse(ev.data)); } catch(e) {}
      };
      es.addEventListener('transition', function() {
        _scheduleQueueRefresh(400, true);
        if (typeof window.tqNotifOnLiveEvent === 'function') {
          try { window.tqNotifOnLiveEvent(); } catch (_) {}
        }
      });
      es.onerror = function() {
        if (_sse !== es) return;
        const wasActive = _sseActive;
        _sseActive = false; S.sseState = 'error'; _updateSseIndicator();
        // The heartbeat may be in its 120 s live-SSE wait: start the polling fallback now, not minutes later.
        if (wasActive && _wakeHeartbeat) { const w = _wakeHeartbeat; _wakeHeartbeat = null; w(); }
        // Do not close or schedule a second reconnect — openStream already remints/reconnects.
      };
    } catch(e) {
      S.sseState = 'polling'; _updateSseIndicator();
    }
  }
  // Heartbeat: when SSE is live, soft fallback only every 120s (F-132).
  // When SSE is down, poll every 5s as the sole update source. Hidden tabs skip both.
  (async function heartbeat() {
    while (true) {
      // SSE down: 5 s, doubling per consecutive failed refresh up to 60 s, with jitter so many
      // tabs do not hit a struggling daemon in lockstep.
      const backoff = Math.min(60000, 5000 * 2 ** Math.min(_refreshFailStreak, 4));
      const wait = _sseActive ? 120000 : backoff + Math.random() * 1000;
      _nextRetryAt = Date.now() + wait;
      if (_isOffline) _paintRetryCountdown();
      await new Promise(r => { _wakeHeartbeat = r; setTimeout(r, wait); });
      _wakeHeartbeat = null;
      if (!document.hidden) await refresh();
    }
  })();
  if (typeof EventSource !== 'undefined') {
    startSSE();
  } else {
    S.sseState = 'polling'; _updateSseIndicator();
  }
  // A tab hidden for SSE_HIDDEN_CLOSE_MS drops its stream (the daemon serializes a
  // snapshot per client per tick); becoming visible refreshes and reconnects.
  let _hiddenCloseTimer = null;
  function _pauseSSE() {
    _hiddenCloseTimer = null;
    if (!document.hidden) return;
    if (_sse) { _sse.onopen = _sse.onmessage = _sse.onerror = null; _sse.close(); _sse = null; }
    // F-347: a hidden tab also holds log streams; each one is a daemon SSE slot (there are only a few).
    for (const m of [S.logSseMap, S.cardLogSseMap]) {
      for (const k of Object.keys(m)) { try { m[k].close(); } catch (_) { /* already closed */ } delete m[k]; }
    }
    _sseActive = false; S.sseState = 'paused'; _updateSseIndicator();
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      if (!_hiddenCloseTimer) _hiddenCloseTimer = setTimeout(_pauseSSE, SSE_HIDDEN_CLOSE_MS);
      return;
    }
    if (_hiddenCloseTimer) { clearTimeout(_hiddenCloseTimer); _hiddenCloseTimer = null; }
    refresh();
    if (!_sse && typeof EventSource !== 'undefined') startSSE();
  });
}
