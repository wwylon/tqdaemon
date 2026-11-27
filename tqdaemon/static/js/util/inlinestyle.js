// @ts-check
// Markup never carries style="..." (the UI CSP has no 'unsafe-inline' for styles). Templates write
// data-style="..." instead; this moves it into el.style (CSSOM, allowed by CSP) and drops the attribute.
// A declaration the code already set on the element (e.g. style.display right after innerHTML) wins; one that an
// earlier data-style set is replaced when the attribute is rewritten.

/** Values each element got from data-style, so a rewritten attribute can replace them. */
const _fromData = new WeakMap();

/** @param {Element} el */
function _apply(el) {
  const decl = el.getAttribute('data-style');
  el.removeAttribute('data-style');
  const style = /** @type {HTMLElement} */ (el).style;
  if (!decl || !style) return;
  const mine = _fromData.get(el) || {};
  _fromData.set(el, mine);
  for (const part of decl.split(/;(?![^(]*\))/)) {  // a ';' inside url(...) / data: URIs is not a separator
    const i = part.indexOf(':');
    if (i < 0) continue;
    const prop = part.slice(0, i).trim();
    let val = part.slice(i + 1).trim();
    if (!prop || !val) continue;
    let prio = '';
    if (/!important$/i.test(val)) { prio = 'important'; val = val.replace(/\s*!important$/i, ''); }
    if (typeof style.setProperty !== 'function') { /** @type {any} */ (style)[prop] = val; continue; }
    const cur = style.getPropertyValue(prop);
    if (!cur || mine[prop] === cur) {
      style.setProperty(prop, val, prio);
      mine[prop] = style.getPropertyValue(prop);
    }
  }
}

/** Apply data-style on root (when it is an element) and every descendant that has one. */
export function applyDataStyles(root) {
  if (!root) return;
  if (typeof root.getAttribute === 'function' && root.getAttribute('data-style') != null) _apply(root);
  if (typeof root.querySelectorAll === 'function') root.querySelectorAll('[data-style]').forEach(_apply);
}

/** Apply now, then on every node added later (MutationObserver callbacks run before the next paint). */
export function watchDataStyles(doc) {
  applyDataStyles(doc.documentElement || doc.body);
  if (typeof MutationObserver === 'undefined' || !doc.documentElement) return;
  new MutationObserver(records => {
    for (const r of records) {
      if (r.type === 'attributes') { applyDataStyles(r.target); continue; }
      r.addedNodes.forEach(n => { if (n.nodeType === 1) applyDataStyles(n); });
    }
  }).observe(doc.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-style'] });
}
