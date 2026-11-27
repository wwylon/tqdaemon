// @ts-check
// "Why is this waiting?" on hover: a queued row's wait reason (data-why="project/task") gets the
// scheduler's live answer from GET /api/tasks/<p>/<t>/why in its tooltip, without opening the drawer.
// Uses the page global i18n at call time.

const HOVER_MS = 350;   // ignore a mouse just passing over the column
const CACHE_MS = 15000; // one /why per task per 15 s, however often it is hovered
/** @type {Map<string, { at: number, text: string }>} */
const _cache = new Map();
let _timer = /** @type {ReturnType<typeof setTimeout> | null} */ (null);
let _installed = false;

/** Tooltip text from a /why response. @param {any} info */
export function whyTooltipText(info) {
  if (!info || !info.ok) return '';
  const lines = (info.reasons || []).map(/** @param {any} x */ x => '• ' + x);
  if (info.plan && !(info.reasons || []).some(/** @param {any} x */ x => String(x).startsWith('dry run'))) {
    lines.push(i18n.t('drawer.whyDryRun') + ': ' + info.plan.verdict + (info.plan.reason ? ' — ' + info.plan.reason : ''));
  }
  return lines.join('\n');
}

/** @param {HTMLElement} el */
async function _fill(el) {
  const key = el.dataset.why || '';
  const slash = key.indexOf('/');
  if (slash < 1) return;
  const hit = _cache.get(key);
  if (hit && Date.now() - hit.at < CACHE_MS) { if (hit.text) el.title = hit.text; return; }
  if (!el.dataset.whyBase) el.dataset.whyBase = el.title || '';
  try {
    const url = '/api/tasks/' + encodeURIComponent(key.slice(0, slash)) + '/' + encodeURIComponent(key.slice(slash + 1)) + '/why';
    const r = await fetch(url);
    const info = await r.json().catch(() => null);
    const live = r.ok ? whyTooltipText(info) : '';
    const text = live ? (el.dataset.whyBase ? el.dataset.whyBase + '\n\n' : '') + live : '';
    _cache.set(key, { at: Date.now(), text });
    if (text) el.title = text;
  } catch (_) { /* keep the stored reason as the tooltip */ }
}

/** Install the delegated hover listener once (boot). @param {Document} doc */
export function installWhyHover(doc) {
  if (_installed || !doc || typeof doc.addEventListener !== 'function') return;
  _installed = true;
  doc.addEventListener('mouseover', e => {
    const t = /** @type {HTMLElement | null} */ (e.target instanceof Element ? e.target.closest('[data-why]') : null);
    if (_timer) { clearTimeout(_timer); _timer = null; }
    if (t) _timer = setTimeout(() => { _timer = null; _fill(t); }, HOVER_MS);
  });
}
