// @ts-check
/** Debounced search boxes (queue, history, task stats): spinner class while typing, then fire. */
import { S } from '../core/state.js';

/**
 * Restart the debounce timer for a search input; ``onFire`` runs once typing pauses.
 * The timer handle lives in ``S[timerKey]`` so other code can cancel or detect a pending search.
 * @param {string} inputId
 * @param {string} timerKey
 * @param {number} ms
 * @param {() => void} onFire
 */
export function debounceSearch(inputId, timerKey, ms, onFire) {
  const st = /** @type {Record<string, any>} */ (S);
  const inp = document.getElementById(inputId);
  if (inp) inp.classList.add('tq-searching');
  if (st[timerKey]) clearTimeout(st[timerKey]);
  st[timerKey] = setTimeout(() => {
    st[timerKey] = null;
    if (inp) inp.classList.remove('tq-searching');
    onFire();
  }, ms);
}
