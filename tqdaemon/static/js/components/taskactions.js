// @ts-check
// Task and project actions: stop/retry/force/mark-processed/enable, priority editing, project freeze/stop-all,
// worker sync and the project root bar.
import { S } from '../core/state.js';
import { fetchJson } from '../core/api.js';
import { qrowId, escHtml } from '../util/format.js';
import { openModal, openAlert, openConfirm, showToast, showUndoToast } from './modals.js';
import { copyText } from '../util/clipboard.js';
import { _postJson, toastResult } from './cfgmodal.js';
import { tqPaintDrawerBody, tqPaintDrawerHead } from './drawer.js';
import { _populateProjectChips } from './filterbars.js';
import { refresh } from '../core/refresh.js';
import { _dagRefreshAfterAction } from '../views/deps.js';
import { renderQueue } from '../views/queue.js';

// ---- Task actions ----

/** Prefs / localStorage operator (same as X-TQ-Operator on fetch). */
function _operatorName() {
  try {
    return String((S.operator || localStorage.getItem('tq_operator') || '')).trim();
  } catch (_) {
    return String(S.operator || '').trim();
  }
}

/**
 * F-260: append ?operator=&force= for ownership-gated mutations.
 * Preserves an existing query string. Exported for shortcuts / schedule.
 */
export function ownershipUrl(url, opts) {
  const force = !!(opts && opts.force);
  const base = 'http://tq.local';
  let u;
  try { u = new URL(String(url || ''), base); } catch (_) { return String(url || ''); }
  const op = _operatorName();
  if (op && !u.searchParams.has('operator')) u.searchParams.set('operator', op);
  if (force) u.searchParams.set('force', '1');
  return u.pathname + u.search + (u.hash || '');
}

function _isOwnershipErr(msg) {
  const s = String(msg || '');
  return s.includes('pass --force to override') || s.includes('owned by operator');
}

/** Confirm cross-operator override; resolves true/false. */
function _confirmOwnershipForce(detail) {
  return new Promise(resolve => {
    let settled = false;
    const done = (v) => { if (!settled) { settled = true; resolve(!!v); } };
    openConfirm(
      i18n.t('confirm.ownershipForce', { detail: String(detail || '') }),
      () => done(true),
      {
        title: i18n.t('modal.ownershipForceTitle'),
        confirmLabel: i18n.t('btn.forceOverride'),
        onCancel: () => done(false),
      },
    );
  });
}

class OwnershipCancelled extends Error {
  constructor() {
    super('ownership override cancelled');
    this.name = 'OwnershipCancelled';
  }
}

/**
 * POST JSON with ownership qs; on ownership 403, ask to force and retry once.
 * Cancel throws OwnershipCancelled (callers should not show a failure alert).
 */
export async function postWithOwnership(url, body) {
  try {
    return await _postJson(ownershipUrl(url), body);
  } catch (e) {
    const msg = String((e && e.message) || e);
    if (!_isOwnershipErr(msg)) throw e;
    if (!(await _confirmOwnershipForce(msg))) throw new OwnershipCancelled();
    return await _postJson(ownershipUrl(url, { force: true }), body);
  }
}

/** Raw fetch POST → {ok, status, data, cancelled?}; ownership force prompt when blocked. */
async function _fetchOwnedPost(url) {
  const once = async (u) => {
    const r = await fetch(u, { method: 'POST' });
    let data = {};
    try { data = await r.json(); } catch (_) {}
    return { r, data };
  };
  let res = await once(ownershipUrl(url));
  if (!(res.r.ok && res.data && res.data.ok) && _isOwnershipErr(res.data && res.data.error)) {
    if (!(await _confirmOwnershipForce(res.data.error))) {
      return { r: res.r, data: { ok: false, cancelled: true, error: res.data.error } };
    }
    res = await once(ownershipUrl(url, { force: true }));
  }
  return res;
}

// F2: retry with new endpoint (for failed/interrupted/stopped only)
export async function retryTaskNew(project, taskId, btn) {
  if (!_btnPending(btn, '…')) return;
  const qrow = document.getElementById(qrowId(project, taskId));
  const badgeEl = qrow && qrow.querySelector('.badge');
  const prevClass = badgeEl ? badgeEl.className : '';
  const prevText = badgeEl ? badgeEl.textContent : '';
  try {
    const { r, data } = await _fetchOwnedPost(
      `/api/tasks/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}/retry`,
    );
    if (data && data.cancelled) {
      // User declined Override — not a failure.
      if (badgeEl) { badgeEl.className = prevClass; badgeEl.textContent = prevText; }
      return;
    }
    if (r.ok && data.ok) {
      // Optimistic: flip badge
      if (badgeEl) { badgeEl.className = 'badge badge-queued'; badgeEl.textContent = 'queued'; }
      setTimeout(refresh, 500);
    } else {
      // F-130: restore optimistic badge on failure
      if (badgeEl) { badgeEl.className = prevClass; badgeEl.textContent = prevText; }
      openAlert(data.error || i18n.t('alert.retryFailed'), i18n.t('modal.retryFailedTitle'));
    }
  } catch (e) {
    if (badgeEl) { badgeEl.className = prevClass; badgeEl.textContent = prevText; }
    if (e && e.name === 'OwnershipCancelled') return;
    openAlert(String(e), i18n.t('modal.retryFailedTitle'));
  } finally {
    _btnDone(btn);
  }
}

export async function copyTaskYaml(project, taskId, btn) {
  try {
    const r = await fetch(`/api/tasks/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}/yaml`);
    if (!r.ok) { openAlert(i18n.t('task.yamlNotFound')); return; }
    const text = await r.text();
    await copyText(text, btn);
  } catch(e) {
    openAlert(i18n.t('modal.copyFailedMsg', {error: e}), i18n.t('modal.copyFailedTitle'));
  }
}

// N2: inline priority editor
export function startPrioEdit(span, project, taskId, currentPrio) {
  const inp = document.createElement('input');
  inp.type = 'number'; inp.min = '0'; inp.max = '100';
  inp.value = String(currentPrio);
  inp.style.cssText = 'width:50px;background:var(--bg3);border:1px solid var(--border);color:var(--text);padding:2px 6px;border-radius:5px;font-size:12px;text-align:center';
  span.replaceWith(inp);
  inp.focus(); inp.select();
  async function commit() {
    const newPrio = parseInt(inp.value);
    if (isNaN(newPrio) || newPrio < 0 || newPrio > 100) { revert(); return; }
    try {
      await postWithOwnership(
        `/api/tasks/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}/priority`,
        { priority: newPrio },
      );
      const t = S.queue.find(x => x.project === project && x.task_id === taskId);
      if (t) t.priority = newPrio;
      renderQueue();
      return;
    } catch(e) {}
    revert();
  }
  function revert() {
    const newSpan = document.createElement('span');
    newSpan.className = 'prio-span';
    newSpan.style.cssText = 'cursor:pointer;padding:2px 6px;border-radius:5px;background:var(--bg3);border:1px solid var(--border);font-size:12px';
    newSpan.title = i18n.t('task.editPriority');
    newSpan.textContent = currentPrio;
    newSpan.onclick = () => startPrioEdit(newSpan, project, taskId, currentPrio);
    inp.replaceWith(newSpan);
  }
  inp.addEventListener('blur', commit);
  inp.addEventListener('keydown', e => { if (e.key === 'Enter') { inp.blur(); } else if (e.key === 'Escape') { inp.removeEventListener('blur', commit); revert(); } });
}

export function _btnPending(btn, label) {
  if (!btn) return false;
  if (btn.disabled) return false;
  btn.disabled = true;
  btn._origText = btn.textContent;
  btn.textContent = label || '…';
  // Safety timeout: re-enable after 8s in case of error / no refresh
  clearTimeout(btn._pendingTimer);
  btn._pendingTimer = setTimeout(() => {
    btn.disabled = false;
    btn.textContent = btn._origText;
  }, 8000);
  return true;
}
export function _btnDone(btn) {
  if (!btn) return;
  clearTimeout(btn._pendingTimer);
  btn.disabled = false;
  if (btn._origText != null) btn.textContent = btn._origText;
}
export function _optimisticQueueStatus(project, taskId, status) {
  const t = (S.queue || []).find(x => x.project === project && x.task_id === taskId);
  if (t) t.status = status;
  renderQueue();
}
/** History: re-queue a run's task with the args that run used (POST /api/runs/<id>/rerun). */
export function tqRerunRun(runId) {
  openConfirm(i18n.t('history.rerunConfirm').replace('{id}', runId), () =>
    toastResult(postWithOwnership(`/api/runs/${encodeURIComponent(runId)}/rerun`), i18n.t('toast.retried'), () => refresh()));
}

// Stop is sent after a short grace period with an Undo toast (a stopped run cannot be resumed
// mid-step). window.tqStopUndoMs overrides the delay; 0 sends at once.
function _stopUndoMs() {
  const v = typeof window !== 'undefined' ? /** @type {any} */ (window).tqStopUndoMs : undefined;
  return v == null ? 5000 : Number(v) || 0;
}

/** Preset stop reasons (sent as ?reason=). "other" uses the custom field. */
export const STOP_REASON_PRESETS = [
  { id: 'owner_request', labelKey: 'stopReason.owner_request' },
  { id: 'gate:lagging', labelKey: 'stopReason.gate_lagging' },
  { id: 'wrong_params', labelKey: 'stopReason.wrong_params' },
  { id: 'superseded', labelKey: 'stopReason.superseded' },
  { id: 'resource_conflict', labelKey: 'stopReason.resource_conflict' },
  { id: 'other', labelKey: 'stopReason.other' },
];

function _promptStopReason() {
  // Tests / automation: set window.tqStopReasonDefault (string or null to cancel).
  if (typeof window !== 'undefined' && Object.prototype.hasOwnProperty.call(window, 'tqStopReasonDefault')) {
    return Promise.resolve(/** @type {any} */ (window).tqStopReasonDefault);
  }
  return new Promise(resolve => {
    const chips = STOP_REASON_PRESETS.map((p, i) =>
      `<label class="stop-reason-chip" data-style="display:inline-flex;align-items:center;gap:4px;margin:2px 6px 2px 0;cursor:pointer">
        <input type="radio" name="tq-stop-reason" value="${escHtml(p.id)}"${i === 0 ? ' checked' : ''}>
        ${escHtml(i18n.t(p.labelKey) || p.id)}</label>`
    ).join('');
    const body = document.createElement('div');
    body.innerHTML = `<div data-style="margin-bottom:8px">${escHtml(i18n.t('stopReason.prompt'))}</div>
      <div data-style="margin-bottom:8px">${chips}</div>
      <input id="tq-stop-reason-custom" type="text" maxlength="200" placeholder="${escHtml(i18n.t('stopReason.customPlaceholder'))}"
        data-style="width:100%;box-sizing:border-box;padding:6px 8px">`;
    let settled = false;
    const finish = (val) => { if (!settled) { settled = true; resolve(val); } };
    openModal({
      title: i18n.t('stopReason.title'),
      body,
      onDismiss: () => finish(null),
      actions: [
        { label: i18n.t('btn.cancel'), onClick: () => finish(null) },
        { label: i18n.t('btn.stop'), primary: true, onClick: () => {
          const picked = /** @type {HTMLInputElement | null} */ (body.querySelector('input[name="tq-stop-reason"]:checked'));
          const id = picked ? picked.value : 'owner_request';
          const custom = /** @type {any} */ ((body.querySelector('#tq-stop-reason-custom') || {})).value || '';
          const detail = String(custom).trim().slice(0, 180);
          if (id === 'other') finish(detail || 'other');
          else finish(detail ? `${id}: ${detail}` : id);
        } },
      ],
    });
  });
}

export async function stopTask(btn, project, taskId) {
  if (!_btnPending(btn, i18n.t('btn.stopping'))) return;
  const reason = await _promptStopReason();
  if (reason == null) {
    _btnDone(btn);
    return;
  }
  const delay = _stopUndoMs();
  if (delay > 0) {
    const undone = await new Promise(resolve => {
      let settled = false;
      showUndoToast(i18n.t('toast.stopPending').replace('{task}', project + '/' + taskId),
        () => { if (!settled) { settled = true; resolve(true); } }, delay);
      setTimeout(() => { if (!settled) { settled = true; resolve(false); } }, delay);
    });
    if (undone) {
      _btnDone(btn);
      showToast(i18n.t('toast.stopUndone'), 'info');
      return;
    }
  }
  try {
    const q = reason ? `?reason=${encodeURIComponent(reason)}` : '';
    await postWithOwnership(`/api/stop/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}${q}`);
    showToast(i18n.t('toast.stopped'), 'ok');
  } catch (e) {
    if (!(e && e.name === 'OwnershipCancelled')) showToast(String(e.message || e), 'err');
  } finally { _btnDone(btn); }
  refresh();
}
/** Hard stop: kill the process tree now (no checkpoint grace). Always confirms — progress is lost. */
export function killTask(btn, project, taskId) {
  if (!_btnPending(btn, i18n.t('btn.stopping'))) return;
  let settled = false;
  const release = () => { if (!settled) { settled = true; _btnDone(btn); } };
  openConfirm(i18n.t('confirm.killNow', {project, taskId}), async () => {
    try {
      await postWithOwnership(`/api/stop/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}?hard=1`);
      showToast(i18n.t('toast.killed'), 'ok');
    } catch (e) {
      if (!(e && /** @type {any} */ (e).name === 'OwnershipCancelled')) {
        showToast(String(/** @type {any} */ (e).message || e), 'err');
      }
    } finally { release(); }
    refresh();
  }, { title: i18n.t('modal.killTitle'), confirmLabel: i18n.t('btn.killNow'), onCancel: release });
}
export async function holdTask(btn, project, taskId, durationSec) {
  if (!_btnPending(btn, i18n.t('btn.hold'))) return;
  let sec = Number(durationSec);
  if (!(sec > 0)) {
    if (typeof window !== 'undefined' && /** @type {any} */ (window).tqHoldDurationDefault != null) {
      sec = Number(/** @type {any} */ (window).tqHoldDurationDefault) || 600;
    } else {
      const picked = await new Promise(resolve => {
        openModal({
          title: i18n.t('holdReason.title'),
          body: `<div data-style="margin-bottom:8px">${escHtml(i18n.t('holdReason.prompt'))}</div>
            <label><input type="radio" name="tq-hold-dur" value="300" checked> ${escHtml(i18n.t('hold.duration.5m'))}</label><br>
            <label><input type="radio" name="tq-hold-dur" value="900"> ${escHtml(i18n.t('hold.duration.15m'))}</label><br>
            <label><input type="radio" name="tq-hold-dur" value="3600"> ${escHtml(i18n.t('hold.duration.1h'))}</label>`,
          onDismiss: () => resolve(null),
          actions: [
            { label: i18n.t('btn.cancel'), onClick: () => resolve(null) },
            { label: i18n.t('btn.hold'), primary: true, onClick: () => {
              const el = /** @type {HTMLInputElement | null} */ (document.querySelector('input[name="tq-hold-dur"]:checked'));
              resolve(el ? Number(el.value) : 600);
            } },
          ],
        });
      });
      if (picked == null) { _btnDone(btn); return; }
      sec = picked;
    }
  }
  try {
    await postWithOwnership(`/api/hold/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}?duration_sec=${encodeURIComponent(sec)}`);
    showToast(i18n.t('toast.held'), 'ok');
  } catch (e) {
    if (!(e && e.name === 'OwnershipCancelled')) showToast(String(e.message || e), 'err');
  } finally { _btnDone(btn); }
  refresh();
}

export async function unholdTask(btn, project, taskId) {
  if (!_btnPending(btn, i18n.t('btn.unhold'))) return;
  try {
    await postWithOwnership(`/api/unhold/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}`);
    showToast(i18n.t('toast.unheld'), 'ok');
  } catch (e) {
    if (!(e && e.name === 'OwnershipCancelled')) showToast(String(e.message || e), 'err');
  } finally { _btnDone(btn); }
  refresh();
}

/** Remove dependencies that can never finish (disabled, cancelled, missing) from the task's YAML; asks first. */
export function tqDropDeps(project, taskId, deps) {
  openConfirm(i18n.t('blocker.dropConfirm', { task: `${project}/${taskId}`, deps: deps.join(', ') }), async () => {
    try {
      await postWithOwnership(`/api/tasks/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}/patch`,
        { updates: { drop_dependencies: deps } });
      showToast(i18n.t('blocker.dropped'), 'ok');
      refresh();
    } catch (e) {
      if (!(e && e.name === 'OwnershipCancelled')) showToast(String(e.message || e), 'err');
    }
  }, { confirmLabel: i18n.t('blocker.dropDep') });
}
export async function retryTask(project, taskId, btn) {
  if (!_btnPending(btn, i18n.t('btn.retrying'))) return;
  try {
    await postWithOwnership(`/api/retry/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}`);
    _optimisticQueueStatus(project, taskId, 'queued');
    showToast(i18n.t('toast.retried'), 'ok');
    _btnDone(btn);
    refresh();
  } catch(e) {
    if (!(e && e.name === 'OwnershipCancelled')) showToast(String(e.message || e), 'err');
    _btnDone(btn);
  }
}
const FORCE_WAIT_MS = 60000;
const FORCE_POLL_MS = 1000;

/** After a confirmed Force: show "Starting…" in place of the button, poll until the task runs (or give up). */
function _watchForce(project, taskId) {
  const key = project + '/' + taskId;
  S.forceStarting[key] = Date.now();
  const repaint = () => { try { renderQueue(); } catch (e) {} try { globalThis.tqPaintDrawerHead && globalThis.tqPaintDrawerHead(); } catch (e) {} };
  const stop = (toastKey) => {
    delete S.forceStarting[key];
    repaint();
    if (toastKey) showToast(i18n.t(toastKey), 'info');
  };
  repaint();
  const tick = async () => {
    if (!S.forceStarting[key]) return;
    try { await refresh(); } catch (e) {}
    // F-131: do not rely on scoped S.status.running (project filter can hide the task).
    let live = ((S.status && S.status.running) || []).some(r => r.project === project && r.task_id === taskId);
    let row = (S.queue || []).find(x => x.project === project && x.task_id === taskId);
    if (!live) {
      try {
        const detail = await fetchJson(`/api/tasks/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}`);
        const st = detail && detail.task && detail.task.status;
        if (st === 'running') live = true;
        else if (st && st !== 'queued') row = { status: st };
      } catch (e) {}
    }
    if (live || (row && row.status !== 'queued')) { stop(live ? 'toast.forceStarted' : null); return; }
    if (Date.now() - S.forceStarting[key] > FORCE_WAIT_MS) { stop('toast.forceTimeout'); return; }
    setTimeout(tick, FORCE_POLL_MS);
  };
  setTimeout(tick, FORCE_POLL_MS);
}

/** Operator "Start now": first in line, ignores RAM/VRAM held for other tasks (no confirm — it never overcommits). */
export async function startNowTask(btn, project, taskId) {
  if (!_btnPending(btn, i18n.t('btn.starting'))) return;
  try {
    await _postJson(`/api/start-now/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}`);
    _optimisticQueueStatus(project, taskId, 'queued');
    showToast(i18n.t('toast.startNowWaiting'), 'info');
    _watchForce(project, taskId);
  } catch (e) {
    showToast(String(/** @type {any} */ (e).message || e), 'err');
  } finally {
    _btnDone(btn);
  }
}

/** Grant one start to a `requires_approval` task. */
export function approveTask(btn, project, taskId) {
  if (!_btnPending(btn, i18n.t('btn.approve'))) return;
  openConfirm(i18n.t('confirm.approve', {project, taskId}), async () => {
    try {
      await _postJson(`/api/approve/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}`);
      showToast(i18n.t('toast.approved'), 'ok');
      S.forceQueueRender = true;
      refresh();
    } catch (e) {
      showToast(String(e.message || e), 'err');
    }
    _btnDone(btn);
  }, {
    title: i18n.t('modal.approveTitle'),
    confirmLabel: i18n.t('btn.approve'),
    onCancel: () => _btnDone(btn),
  });
}

export function forceTask(btn, project, taskId) {
  // Disable immediately so repeated clicks can't open another confirm / re-fire.
  if (!_btnPending(btn, i18n.t('btn.forcing'))) return;
  let settled = false;
  const release = () => {
    if (settled) return;
    settled = true;
    _btnDone(btn);
  };
  openConfirm(i18n.t('confirm.forceRun', {project, taskId}), async () => {
    try {
      await _postJson(`/api/force/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}`);
      _optimisticQueueStatus(project, taskId, 'queued');
      showToast(i18n.t('toast.forceWaiting'), 'info');
      release();
      _watchForce(project, taskId);
    } catch (e) {
      showToast(String(e.message || e), 'err');
      openAlert(String(e.message || e), i18n.t('modal.forceRunTitle'));
      release();
    }
  }, {
    title: i18n.t('modal.forceRunTitle'),
    confirmLabel: i18n.t('btn.force'),
    onCancel: release,
  });
}
export async function markProcessed(btn, project, taskId) {
  if (!_btnPending(btn, '…')) return;
  try {
    await _postJson(`/api/mark-processed/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}`);
  } catch (e) {
    showToast(String(e.message || e), 'err');
  } finally { _btnDone(btn); }
  setTimeout(refresh, 500);
}
export async function enableTask(project, taskId, btn) {
  if (!_btnPending(btn, '…')) return;
  try {
    await postWithOwnership(`/api/enable/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}`);
    setTimeout(refresh, 500);
  } catch (e) {
    if (!(e && e.name === 'OwnershipCancelled')) {
      openAlert(String((e && e.message) || e || i18n.t('alert.enableFailed')), i18n.t('modal.enableFailedTitle'));
    }
  } finally { _btnDone(btn); }
}
export async function setPriority(project, taskId, prio) {
  await postWithOwnership(`/api/priority/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}/${parseInt(prio)}`);
}

// W9.5: project freeze / stop-all
export function _updateFreezeBtn() {
  const pbtn = document.getElementById('proj-pause-btn');
  if (pbtn && S.selectedProject !== 'all') {
    const paused = !!(S.cfg && S.cfg[`project_paused_${S.selectedProject}`]);
    pbtn.textContent = paused ? i18n.t('btn.resumeProject') : i18n.t('btn.pauseProject');
    pbtn.style.color = paused ? 'var(--ok)' : '';
  }
  const btn = document.getElementById('proj-freeze-btn');
  if (!btn || S.selectedProject === 'all') return;
  // Frozen state stored in config as project_frozen_<name>
  const frozen = !!(S.cfg && S.cfg[`project_frozen_${S.selectedProject}`]);
  btn.textContent = frozen ? i18n.t('btn.unfreeze') : i18n.t('btn.freeze');
  btn.style.color = frozen ? 'var(--ok)' : '';
}

// W9.9: project root discovery
export async function _showProjectRoot(projName) {
  const bar = document.getElementById('proj-root-bar');
  const txt = document.getElementById('proj-root-text');
  if (!bar || !txt) return;
  if (projName === 'all') { bar.style.display = 'none'; return; }
  if (!Object.keys(S.projectRoots).length) {
    try {
      const r = await fetch('/api/project-roots');
      S.projectRoots = await r.json();
    } catch(e) { S.projectRoots = {}; }
  }
  const root = S.projectRoots[projName];
  const frozen = !!(S.cfg && S.cfg[`project_frozen_${projName}`]);
  const freezeNote = frozen ? ` · ${i18n.t('freeze.blockedBanner')}` : '';
  if (root) {
    txt.textContent = i18n.t('task.rootPath', {project: projName, root}) + freezeNote;
    bar.style.display = '';
    bar.style.color = frozen ? 'var(--warn)' : '';
  } else {
    txt.textContent = i18n.t('task.noRootPath', {project: projName}) + freezeNote;
    bar.style.display = '';
    bar.style.color = frozen ? 'var(--warn)' : '';
  }
}

export async function toggleProjectFreeze() {
  if (S.selectedProject === 'all') return;
  const btn = document.getElementById('proj-freeze-btn');
  const frozen = !!(S.cfg && S.cfg[`project_frozen_${S.selectedProject}`]);
  const action = frozen ? 'unfreeze' : 'freeze';
  if (!_btnPending(btn, action === 'freeze' ? i18n.t('btn.freezing') : i18n.t('btn.unfreezing'))) return;
  try {
    await _postJson(`/api/project/${action}/${encodeURIComponent(S.selectedProject)}`);
    // Dashboard cache/ETag used to ignore config-only writes for ~10s, so refresh could
    // paint the old label. Keep the intended flag locally and re-assert after refresh.
    const key = `project_frozen_${S.selectedProject}`;
    const wantFrozen = action === 'freeze';
    if (!S.cfg) S.cfg = {};
    if (wantFrozen) S.cfg[key] = 1;
    else delete S.cfg[key];
    S.dashboardEtag = '';
    _updateFreezeBtn();
    _populateProjectChips(S.projects || []);
    showToast(wantFrozen ? i18n.t('toast.projectBlocked') : i18n.t('toast.projectUnblocked'), 'ok');
    await refresh();
    if (!S.cfg) S.cfg = {};
    if (wantFrozen) S.cfg[key] = 1;
    else delete S.cfg[key];
    _updateFreezeBtn();
    _populateProjectChips(S.projects || []);
  } catch(e) {
    showToast(String(e), 'err');
    openAlert(i18n.t('status.errorMsg', {error: e}));
  } finally {
    _btnDone(btn);
    _updateFreezeBtn();
  }
}

/** Pause/resume the selected project: queued tasks wait, running ones continue (POST /api/project/pause|resume). */
export async function toggleProjectPause() {
  if (S.selectedProject === 'all') return;
  const btn = document.getElementById('proj-pause-btn');
  const paused = !!(S.cfg && S.cfg[`project_paused_${S.selectedProject}`]);
  const action = paused ? 'resume' : 'pause';
  if (!_btnPending(btn, '…')) return;
  try {
    await _postJson(`/api/project/${action}/${encodeURIComponent(S.selectedProject)}`);
    if (!S.cfg) S.cfg = {};
    if (paused) delete S.cfg[`project_paused_${S.selectedProject}`];
    else S.cfg[`project_paused_${S.selectedProject}`] = 1;
    S.dashboardEtag = '';
    _updateFreezeBtn();
    showToast(i18n.t(paused ? 'toast.projectResumed' : 'toast.projectPaused'), 'ok');
    await refresh();
  } catch (e) {
    showToast(String(e.message || e), 'err');
  } finally {
    _btnDone(btn);
    _updateFreezeBtn();
  }
}

export function stopAllProject() {
  if (S.selectedProject === 'all') return;
  const btn = document.getElementById('proj-stopall-btn');
  if (!_btnPending(btn, i18n.t('btn.stopping'))) return;
  let settled = false;
  const release = () => {
    if (settled) return;
    settled = true;
    _btnDone(btn);
  };
  const project = S.selectedProject;
  const run = async (/** @type {boolean} */ hard) => {
    try {
      const r = await fetch(`/api/project/stop-all/${encodeURIComponent(project)}${hard ? '?hard=1' : ''}`, {method:'POST'});
      const j = await r.json().catch(()=>({}));
      openAlert(i18n.t('alert.stoppedTasks', {n: j.stopped||0}));
      refresh();
    } catch(e) {
      openAlert(i18n.t('status.errorMsg', {error: e}));
    } finally {
      release();
    }
  };
  const om = typeof globalThis.openModal === 'function' ? globalThis.openModal : openModal;
  om({
    title: i18n.t('modal.stopProjectTitle'),
    body: `<div>${escHtml(i18n.t('task.stopAllInProject', {project}))}</div>`,
    onDismiss: release,
    actions: [
      { label: i18n.t('btn.cancel'), onClick: release },
      { label: i18n.t('btn.killAll'), onClick: () => run(true) },
      { label: i18n.t('btn.stopAll'), primary: true, onClick: () => run(false) },
    ],
  });
}

export async function workerSync(btn, workerId) {
  if (!_btnPending(btn, '…')) return;
  try {
    const r = await fetch(`/api/worker/sync/${encodeURIComponent(workerId)}`, {method:'POST'});
    const j = await r.json().catch(()=>({}));
    if (j.ok) {
      openAlert(i18n.t('modal.syncQueued', {id: workerId}), i18n.t('modal.syncQueuedTitle'));
    } else {
      openAlert(i18n.t('modal.syncFailed', {error: j.error || i18n.t('common.unknownError')}), i18n.t('modal.syncFailedTitle'));
    }
  } finally {
    _btnDone(btn);
  }
}

export function tqSetPriority(project, taskId, prio) {
  prio = Math.max(0, Math.min(100, parseInt(prio, 10) || 0));
  return _postJson(`/api/priority/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}/${prio}`)
    .then(() => {
      showToast((i18n.t('ctx.prioSet')).replace('{n}', prio), 'ok');
      if (S.drawerTask && S.drawerTask.project === project && S.drawerTask.task_id === taskId) {
        S.drawerTask.priority = prio; tqPaintDrawerHead(); tqPaintDrawerBody();
      }
      S.forceQueueRender = true; refresh();
      _dagRefreshAfterAction();
    })
    .catch(err => showToast(String(err.message || err), 'err'));
}
export function tqPromptPriority(project, taskId, cur) {
  // F-285: modal instead of window.prompt.
  openModal({
    title: i18n.t('ctx.promptPriority'),
    body: `<input id="tq-prio-input" type="number" min="0" max="100" value="${escHtml(String(cur))}" data-style="width:100%">`,
    actions: [
      { label: i18n.t('btn.cancel') || 'Cancel', onClick: () => {} },
      { label: i18n.t('btn.save') || 'Save', primary: true, onClick: () => {
        const el = document.getElementById('tq-prio-input');
        // Return the promise so openModal awaits the POST (F-295).
        return el ? tqSetPriority(project, taskId, /** @type {HTMLInputElement} */ (el).value) : undefined;
      } },
    ],
  });
}
export function tqSetEnabled(project, taskId, on) {
  return postWithOwnership(`/api/enable/${encodeURIComponent(project)}/${encodeURIComponent(taskId)}?enabled=${on ? 1 : 0}`)
    .then(() => { refresh(); _dagRefreshAfterAction(); })
    .catch(err => {
      if (err && err.name === 'OwnershipCancelled') return;
      showToast(String(err.message || err), 'err');
    });
}
