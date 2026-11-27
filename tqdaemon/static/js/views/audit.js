// @ts-check
// Audit tab: operator audit log table, config rollback and CSV export.
// Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { csvCell as _csvCell, downloadBlob } from '../util/download.js';
import { escHtml, fmt } from '../util/format.js';
import { fetchJson, latest } from '../core/api.js';
import { projStyle } from '../util/projcolor.js';
import { showToast } from '../components/modals.js';
import { act as tqAct } from '../core/actions.js';
import { _showPageEmpty } from '../core/loader.js';


export async function loadAudit() {
  const live = latest('audit');
  const data = await fetchJson('/api/audit?limit=200', 8000, true);
  if (!live()) return undefined;  // superseded by a newer load: not a failure (no back-off)
  if (!data) return false;
  S.auditRows = data.events || [];
  const tb = document.getElementById('audit-tbody');
  if (!tb) return;
  _showPageEmpty('audit-empty', 'audit-wrap', S.auditRows.length === 0);
  tb.innerHTML = S.auditRows.map(r => {
    const pj = r.project
      ? `<span class="proj-tag" data-style="${projStyle(r.project)}">${escHtml(r.project)}</span>`
      : '';
    return `<tr>
    <td>${escHtml(fmt(r.ts))}</td>
    <td>${escHtml(r.actor)}</td>
    <td>${escHtml(r.action)}</td>
    <td>${pj}</td>
    <td>${escHtml(r.target || '')}</td>
    <td>${auditDetailHtml(r)}</td>
  </tr>`;
  }).join('');
}

/** Config events carry JSON {changes:{key:{old,new}}}: render a diff and a rollback button. */
export function auditDetailHtml(r) {
  let ch = null;
  if (r.action === 'config' || r.action === 'config_rollback') {
    try { ch = JSON.parse(r.detail || '').changes; } catch (e) { ch = null; }
  }
  if (!ch) return escHtml(r.detail || '');
  const rows = Object.keys(ch).map(k =>
    `<div><code>${escHtml(k)}</code>: ${escHtml(JSON.stringify(ch[k].old))} → ${escHtml(JSON.stringify(ch[k].new))}</div>`).join('');
  const id = Number(r.id);
  return rows + (r.action === 'config' && id
    ? `<button class="btn btn-sm" data-click="${tqAct([['tqRollbackConfig', id]])}">${escHtml(i18n.t('audit.rollback'))}</button>` : '');
}

export async function tqRollbackConfig(id) {
  if (!confirm(i18n.t('audit.rollbackConfirm'))) return;
  const r = await fetch(`/api/audit/${id}/rollback`, { method: 'POST' });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || !j.ok) { showToast(j.error || ('HTTP ' + r.status), 'err'); return; }
  showToast(i18n.t('audit.rollbackDone') + ': ' + (j.restored || []).join(', '), 'ok');
  loadAudit();
}

export function tqExportAudit() {
  const header = ['ts', 'actor', 'action', 'project', 'target', 'detail'];
  const lines = [header.join(',')];
  for (const r of S.auditRows) {
    lines.push(header.map(k => _csvCell(r[k])).join(','));
  }
  downloadBlob(lines.join('\n'), 'text/csv', 'operator-audit.csv');
}
