// @ts-check
// Small pure helpers for SVG charts (big metric chart, Usage page): axis steps, number labels, scales, paths.

/** Round axis steps covering lo..hi. @returns {number[]} */
export function niceTicks(lo, hi, count = 5) {
  if (!(hi > lo)) return [lo];
  const raw = (hi - lo) / Math.max(1, count - 1);
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw * 0.999) || 10 * mag;
  const out = [];
  for (let i = Math.ceil(lo / step - 1e-9); i * step <= hi + step * 1e-9; i++) out.push(i === 0 ? 0 : i * step);
  return out;
}

/** Short number: 4 digits, thousands grouped, very small ones as 1.2e-5. */
export function shortNum(v) {
  if (v == null || !Number.isFinite(Number(v))) return '–';
  const n = Number(v), a = Math.abs(n);
  if (a && a < 0.001) return n.toExponential(1);
  return a >= 1000 ? Math.round(n).toLocaleString() : String(+n.toPrecision(4));
}

/** Moving average over `n` points on each side (0 = as it is). */
export function smooth(vals, n) {
  if (!n || vals.length < 3) return vals.slice();
  const sum = [0];
  vals.forEach((v, i) => sum.push(sum[i] + v));
  return vals.map((_, i) => {
    const a = Math.max(0, i - n), b = Math.min(vals.length, i + n + 1);
    return (sum[b] - sum[a]) / (b - a);
  });
}

/** Linear map from [d0, d1] to [r0, r1]. */
export function scale(d0, d1, r0, r1) {
  const k = d1 === d0 ? 0 : (r1 - r0) / (d1 - d0);
  return v => r0 + (v - d0) * k;
}

/** SVG path through the points. @param {number[][]} pts */
export function linePath(pts) {
  return pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join('');
}

/** Index of the value in a rising list that is closest to x (-1 for an empty list). */
export function nearest(xs, x) {
  if (!xs.length) return -1;
  let lo = 0, hi = xs.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (xs[m] <= x) lo = m; else hi = m; }
  return Math.abs(xs[hi] - x) < Math.abs(xs[lo] - x) ? hi : lo;
}
