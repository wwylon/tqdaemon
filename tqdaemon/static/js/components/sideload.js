// @ts-check
// "This computer" in the sidebar: task slots, CPU cores, memory and GPU memory in use.
// Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { escHtml } from '../util/format.js';

let _lastHtml = '';

/** One meter per limit: [label key, used, total, unit, digits]. The project filter does not change them. */
export function sideLoadModel() {
  const sys = (S.status && S.status.system) || {};
  const running = S.fleetRunning || (S.status && S.status.running) || [];
  const cores = running.reduce((n, t) => n + (Number((t.resources || {}).cpu_cores) || 1), 0);
  const vram = running.reduce((n, t) => n + (Number(t.current_vram_gib != null ? t.current_vram_gib : (t.resources || {}).gpu_vram_gib) || 0), 0);
  const rows = [
    { key: 'load.tasks', used: running.length, total: Number((S.cfg || {}).max_running_tasks) || 0, unit: '' },
    { key: 'load.cpu', used: cores, total: Number(sys.cpu_total_cores) || 0, unit: '' },
    { key: 'load.memory', used: Number(sys.ram_used_gib) || 0, total: Number(sys.ram_total_gib) || 0, unit: ' GiB' },
  ];
  if (Number(sys.gpu_vram_total_gib) > 0) rows.push({ key: 'load.gpu', used: vram, total: Number(sys.gpu_vram_total_gib), unit: ' GiB' });
  return rows;
}

export function renderSideLoad() {
  const el = document.getElementById('side-load');
  if (!el || !S.status || !S.status.system) return;
  const html = `<span class="side-load-title">${escHtml(i18n.t('load.title'))}</span>` + sideLoadModel().map(r => {
    const n = v => String(Math.round(v));
    const pct = r.total ? Math.min(100, r.used / r.total * 100) : 0;
    const text = (r.total ? i18n.t('load.of', { used: n(r.used), total: n(r.total) }) : n(r.used)) + r.unit;
    return `<span class="side-load-row"><span>${escHtml(i18n.t(r.key))}</span><span>${escHtml(text)}</span></span>`
      + (r.total ? `<span class="side-load-bar"><span class="${pct >= 90 ? 'full' : ''}" data-style="width:${pct.toFixed(0)}%"></span></span>` : '');
  }).join('');
  el.hidden = false;
  if (html !== _lastHtml) { el.innerHTML = html; _lastHtml = html; }
}
