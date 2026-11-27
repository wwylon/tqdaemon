// @ts-check
/** Clipboard copy with the standard "copied" button feedback. */

/**
 * Copy ``text``; when ``btn`` is given, show the "copied" label on it for 1.5 s.
 * Rejects like ``navigator.clipboard.writeText`` so callers keep their own error UI.
 * @param {string} text
 * @param {HTMLElement | null | undefined} [btn]
 */
export async function copyText(text, btn) {
  await navigator.clipboard.writeText(text);
  if (!btn) return;
  if (btn.dataset.tqCopyOrig == null) btn.dataset.tqCopyOrig = btn.textContent || '';
  btn.textContent = i18n.t('btn.copied');
  setTimeout(() => {
    btn.textContent = btn.dataset.tqCopyOrig || '';
    delete btn.dataset.tqCopyOrig;
  }, 1500);
}
