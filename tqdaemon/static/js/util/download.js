// @ts-check
/** Client-side file downloads (CSV/JSON exports, log saves). */

/** CSV cell: quoted when needed; formula-leading values neutralised (spreadsheet injection). */
export function csvCell(v) {
  let s = v == null ? '' : String(v);
  if (/^[=+\-@\t\r]/.test(s) && !/^-?\d+(\.\d+)?$/.test(s)) s = "'" + s;
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

/**
 * Save ``body`` as ``filename`` through a temporary object URL.
 * @param {BlobPart} body
 * @param {string} mime
 * @param {string} filename
 */
export function downloadBlob(body, mime, filename) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([body], { type: mime }));
  a.download = filename;
  const host = document.body;  // absent in headless test stubs
  if (host) host.appendChild(a);
  a.click();
  if (host) a.remove();
  // Revoke after the click has been handled (immediate revoke can cancel the download in some browsers).
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
