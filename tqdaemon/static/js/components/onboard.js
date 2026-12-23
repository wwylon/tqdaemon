// @ts-check
// First-run hint on an empty queue. Helpers are imported; i18n is the page's classic script.
import { S } from '../core/state.js';
import { act as tqAct, THIS as TQ_THIS } from '../core/actions.js';
import { copyText } from '../util/clipboard.js';
import { escHtml } from '../util/format.js';

const _FIRST_RUN_CMD = 'tq run --ram 1 -- python -c "print(42)"';

/** Copy the first-run sample command, with "copied" feedback on the button. */
export function tqCopyFirstRun(btn) {
  copyText(_FIRST_RUN_CMD, btn).catch(() => {});
}

/** True when the daemon has never had a job: no task of any status in any project. */
export function _isFirstRun() {
  const known = S.queueStatusCounts;  // every status, not only the ones the filter shows
  return !!known && !Object.values(known).some(n => Number(n) > 0)
    && !(S.status.running || []).length && !S.queueSearch
    && (S.selectedProject || 'all') === 'all' && !(S.selectedProjects || []).length;
}

export function _onboardHtml() {
  return `<div class="onboard">
    <h3 class="onboard-title">${i18n.t('onboard.title')}</h3>
    <p class="onboard-body">${i18n.t('onboard.body')}</p>
    <div class="onboard-cmd"><code>${escHtml(_FIRST_RUN_CMD)}</code>
      <button type="button" class="cfg-btn" data-click="${tqAct([['tqCopyFirstRun', TQ_THIS]])}">${i18n.t('btn.copy')}</button></div>
    <p class="onboard-hint">${i18n.t('onboard.yamlHint')}</p>
  </div>`;
}
