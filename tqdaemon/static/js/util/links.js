// @ts-check
// Task metadata -> display entries, with URLs turned into links only for trusted hosts.
// A task YAML is written by whoever submits it, so a link it carries must not lead off-box unless the
// operator allowed that host: loopback, the host serving this UI, and the `link_hosts` config are trusted.

const LOOPBACK = new Set(['localhost', '127.0.0.1', '[::1]', '::1']);

/** Parsed http(s) URL, or null for anything else (javascript:, file:, relative text, ...). */
function _httpUrl(text) {
  if (typeof text !== 'string' || !/^https?:\/\//i.test(text.trim())) return null;
  try {
    const u = new URL(text.trim());
    return (u.protocol === 'http:' || u.protocol === 'https:') ? u : null;
  } catch (_) { return null; }
}

/**
 * True when ``url`` is http(s) and its host is loopback, ``pageHost`` or in ``extraHosts``.
 * Uses the URL parser's hostname, so userinfo (`http://127.0.0.1@evil.com`) and look-alikes
 * (`http://127.0.0.1.evil.com`) resolve to their real host.
 * @param {string} url
 * @param {string[]} [extraHosts]
 * @param {string} [pageHost]
 */
export function safeLinkHost(url, extraHosts, pageHost) {
  const u = _httpUrl(url);
  if (!u) return false;
  const host = u.hostname.toLowerCase();
  if (LOOPBACK.has(host) || /^127(\.\d{1,3}){3}$/.test(host)) return true;
  if (pageHost && host === String(pageHost).toLowerCase()) return true;
  return (extraHosts || []).some(h => String(h).toLowerCase() === host);
}

/**
 * Display entries for a metadata object: {key, text, href} where href is set only for trusted URLs.
 * Links come first, then the other keys in their own order. Non-string values are shown as compact JSON.
 * @param {any} meta
 * @param {string[]} [extraHosts]
 * @param {string} [pageHost]
 * @returns {{key: string, text: string, href: string | null}[]}
 */
export function metadataEntries(meta, extraHosts, pageHost) {
  if (!meta || typeof meta !== 'object' || Array.isArray(meta)) return [];
  const out = Object.entries(meta).map(([key, v]) => {
    const text = typeof v === 'string' ? v : JSON.stringify(v);
    const href = typeof v === 'string' && safeLinkHost(v, extraHosts, pageHost) ? /** @type {URL} */ (_httpUrl(v)).href : null;
    return { key, text: text == null ? '' : text, href };
  });
  return [...out.filter(e => e.href), ...out.filter(e => !e.href)];
}
