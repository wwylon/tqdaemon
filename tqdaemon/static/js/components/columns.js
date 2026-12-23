// @ts-check
// Queue column chooser: hide optional columns of the Queue table. The choice is per browser
// (localStorage) and applied as qhide-<key> classes on #queue (rules in app.css), so re-renders need no extra work.
// Helpers are imported; i18n is the page's classic script.
import { escHtml } from '../util/format.js';
import { dismissOnOutsideClick } from '../util/popover.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';
import { S } from '../core/state.js';
import { syncQueueColspans } from '../views/queue.js';
import { _syncUrl } from '../core/url.js';

// nth-child positions in the Queue table (1 = select box, 3 = Project/Task, 9 = Actions stay visible).
export const QUEUE_OPTIONAL_COLS = [
  { n: 2, key: 'priority', label: 'queue.thPriority' },
  { n: 4, key: 'status', label: 'queue.thStatus' },
  { n: 5, key: 'started', label: 'queue.thStarted' },
  { n: 6, key: 'finished', label: 'queue.thFinished' },
  { n: 7, key: 'resources', label: 'queue.thResources' },
  { n: 8, key: 'description', label: 'queue.thDescription' },
];
const _KEY = 'tq_queue_hidden_cols';

export function tqHiddenQueueCols() {
  try {
    const v = JSON.parse(localStorage.getItem(_KEY) || '[]');
    return Array.isArray(v) ? v.filter(k => QUEUE_OPTIONAL_COLS.some(c => c.key === k)) : [];
  } catch (_) { return []; }
}

/** Classes on #queue that hide the given columns (app.css: header and task rows; log/history sub-rows keep their colspan cell). */
export function tqQueueColumnClasses(hidden) {
  return QUEUE_OPTIONAL_COLS.filter(c => hidden.includes(c.key)).map(c => `qhide-${c.key}`);
}

export function tqApplyQueueColumns() {
  const q = document.getElementById('queue');
  if (!q) return;
  const on = new Set(tqQueueColumnClasses(tqHiddenQueueCols()));
  for (const c of QUEUE_OPTIONAL_COLS) q.classList.toggle(`qhide-${c.key}`, on.has(`qhide-${c.key}`));
  syncQueueColspans();
}

/** Replace the hidden-column set (unknown keys dropped), persist it and apply it. */
export function tqSetHiddenQueueCols(keys) {
  const hidden = QUEUE_OPTIONAL_COLS.map(c => c.key).filter(k => (keys || []).includes(k));
  try { localStorage.setItem(_KEY, JSON.stringify(hidden)); } catch (_) {}
  tqApplyQueueColumns();
}

export function tqSetQueueColumn(key, visible) {
  const hidden = new Set(tqHiddenQueueCols());
  if (visible) hidden.delete(key); else hidden.add(key);
  tqSetHiddenQueueCols([...hidden]);
  if (!S.applyingUrl) _syncUrl({ replace: true });
}

export function tqToggleColumnsMenu() {
  const pop = document.getElementById('queue-cols-pop');
  if (!pop) return;
  if (!pop.hidden) { pop.hidden = true; return; }
  const hidden = tqHiddenQueueCols();
  pop.innerHTML = QUEUE_OPTIONAL_COLS.map(c => `<label class="tq-col-opt"><input type="checkbox" ${hidden.includes(c.key) ? '' : 'checked'}
    data-change="${tqAct([['tqSetQueueColumnFromBox', c.key, TQ_THIS]])}"> ${escHtml(i18n.t(c.label))}</label>`).join('');
  pop.hidden = false;
}

export function tqSetQueueColumnFromBox(key, box) {
  tqSetQueueColumn(key, !!(box && box.checked));
}

dismissOnOutsideClick('queue-cols-pop', 'queue-cols-btn');
