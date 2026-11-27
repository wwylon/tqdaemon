// @ts-check
// One "close this popover when the user clicks outside it" listener (it used to be pasted three times).

/**
 * @param {string} popId id of the popover element
 * @param {string} btnId id of the button that toggles it (clicks on it are not "outside")
 * @param {{ isOpen?: (pop: HTMLElement) => boolean, close?: (pop: HTMLElement) => void }} [opts]
 *   defaults: open = not `hidden`, close = set `hidden`
 */
export function dismissOnOutsideClick(popId, btnId, opts = {}) {
  if (typeof document === 'undefined' || !document.addEventListener) return;
  const isOpen = opts.isOpen || (pop => !pop.hidden);
  const close = opts.close || (pop => { pop.hidden = true; });
  document.addEventListener('click', e => {
    const pop = document.getElementById(popId);
    const btn = document.getElementById(btnId);
    if (!pop || !isOpen(pop)) return;
    const target = /** @type {Node} */ (e.target);
    if (pop.contains(target) || (btn && btn.contains(target))) return;
    close(pop);
  });
}
