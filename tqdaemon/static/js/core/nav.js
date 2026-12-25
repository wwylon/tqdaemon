// @ts-check
// Navigation helpers: tab switching, header-count -> queue jumps, page size, restart-status labels and the
// log <pre> scroll-state capture used around re-renders. Other helpers (tqSyncHeaderMark, _syncUrl, setQueueFilter, ...)
// are app.js / other-module globals resolved at call time.
import { S } from './state.js';
import { _updateTagChips, syncQueueProjects } from '../components/filterbars.js';
import { tqCloseShortcuts, tqSyncHeaderMark } from '../components/shortcuts.js';
import { tqLoadTabBusy } from './refresh.js';
import { _syncUrl, setProject } from './url.js';
import { _updateGroupChips } from '../views/groups.js';
import { _resetQueueSearchForFilter, foldedTotal, setQueueFilter } from '../views/queue.js';

const _QUEUE_PAGE_SIZE = 50;
const _QUEUE_PAGE_SIZE_MOB = 10;

/** Tasks per queue page; tasks of folded sections come on top, so they do not use up the page. */
export function _pageSize() { return (window.innerWidth <= 768 ? _QUEUE_PAGE_SIZE_MOB : _QUEUE_PAGE_SIZE) + foldedTotal(); }
/** "active" chip: every project except frozen/paused ones (queued waits stay visible). */
export function setQueueActive() {
  S.queueActiveOnly = true;
  setProject('all', { keepActive: true });
}

export function _captureLogScrollStates() {
  const states = {};
  document.querySelectorAll('pre').forEach(pre => {
    if (pre.id) {
      const isAtBottom = pre.scrollHeight - pre.clientHeight <= pre.scrollTop + 30;
      states[pre.id] = {
        scrollTop: pre.scrollTop,
        isAtBottom: isAtBottom
      };
    }
  });
  return states;
}

export function _restoreLogScrollStates(states) {
  for (const id in states) {
    const pre = document.getElementById(id);
    if (pre) {
      const state = states[id];
      if (state.isAtBottom) {
        pre.scrollTop = pre.scrollHeight;
      } else {
        pre.scrollTop = state.scrollTop;
      }
    }
  }
}

/** Phone layout: the "More" button of the bottom bar opens every page and the settings row. @param {boolean} [on] */
export function tqToggleNavMore(on) {
  const bar = document.getElementById('sidebar');
  const btn = document.getElementById('nav-more');
  if (!bar) return;
  const open = bar.classList.toggle('more-open', on);
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}

/**
 * Mark the page in the menu: its sidebar entry, its tab, and the tabs of its section (hidden when it is alone there).
 * @param {string} name @param {Element | null} [btn] the button of the page, when it is not in the menu
 */
export function tqSyncNav(name, btn) {
  syncQueueProjects();  // only the Queue page narrows the project list
  document.querySelectorAll('nav button').forEach(b => {
    b.classList.remove('active');
    b.classList.remove('on');
    b.removeAttribute('aria-current');
  });
  const own = document.querySelector('nav button[data-tab="' + name + '"]') || btn;
  if (!own) return;
  own.classList.add('active');
  own.setAttribute('aria-current', 'page');  // a11y: the active page is announced, not only coloured
  const group = own.getAttribute('data-group') || own.getAttribute('data-nav') || '';
  const entry = document.querySelector('#side-nav button[data-nav="' + group + '"]');
  if (entry) entry.classList.add('on');
  const sub = document.querySelector('#side-nav button[data-nav-page="' + name + '"]');
  if (sub) sub.classList.add('on');
  const strip = document.getElementById('page-tabs');
  if (!strip) return;
  let shown = 0;
  document.querySelectorAll('#page-tabs button').forEach(b => {
    const on = b.getAttribute('data-group') === group;
    /** @type {HTMLElement} */ (b).hidden = !on;
    if (on) shown++;
  });
  strip.hidden = shown < 2;
}

/** @param {string} name @param {Element | null} [btn] */
export function tab(name, btn) {
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  document.getElementById(name).classList.add('active');
  tqToggleNavMore(false);
  tqSyncNav(name, btn);
  // W3.8: persist last-visited tab for restore on next load.
  try { localStorage.setItem('tq_last_tab', name); } catch(_) {}
  if (name !== 'queue') tqCloseShortcuts();
  tqSyncHeaderMark();
  // W0.2: switching tabs triggers a fresh fetch so the 30 s interval worst-case
  // doesn't apply to the first view of a tab after switching.
  tqLoadTabBusy(name);
  if (!S.applyingUrl) _syncUrl({ replace: false });
}

/** Header count → queue filtered to that status. Clears search/tag/group so the list matches the count. */
export function jumpToStatus(status, opts) {
  _resetQueueSearchForFilter();
  if (S.tagFilter) {
    S.tagFilter = null;
    try { localStorage.setItem('tq_tag', ''); } catch (e) {}
    _updateTagChips();
  }
  if (S.groupFilter) {
    S.groupFilter = null;
    _updateGroupChips();
  }
  const queuePage = document.getElementById('queue');
  if (queuePage && !queuePage.classList.contains('active')) {
    document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
    queuePage.classList.add('active');
    tqSyncNav('queue');
    try { localStorage.setItem('tq_last_tab', 'queue'); } catch (_) {}
    tqSyncHeaderMark();
  }
  const chip = document.querySelector('#queue-filter-bar .filter-chip[data-status="' + status + '"]');
  setQueueFilter(status, chip, opts);
}

const _RESTART_STATUSES = ['stopped', 'interrupted', 'suspended', 'cancelled'];
export function _isRestartStatus(status) { return _RESTART_STATUSES.includes(status); }
export function _requeueLabel(status) {
  return _isRestartStatus(status) ? i18n.t('btn.restart') : i18n.t('btn.retry');
}
