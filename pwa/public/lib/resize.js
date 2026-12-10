// resize.js — the client downscale decision (Task 4). PURE, no DOM.
//
// Client downscaling is bandwidth-only: the server re-encodes q85 and strips
// EXIF on whatever arrives (`exif_transpose` in photos.py), so the only thing a
// bad scale costs is upload time on a farm-gate signal. The cap is 2048 rather
// than the spec's ~1600 — a named deviation (M6a): 2048 keeps modern-phone
// detail while still cutting a 12 MP capture by 10x before it hits the radio.
//
// The function must never return 0, NaN or a negative scale: a zero-sized
// canvas throws and the fallback would then upload the untouched full-size
// original — exactly what the resize existed to avoid.

const DEFAULT_MAX_EDGE = 2048;

/**
 * chooseResize(width, height, maxEdge = 2048) -> {scale}
 *
 * `scale` is 1 when the longest edge already fits, otherwise
 * `maxEdge / longestEdge` (0 < scale < 1). Degenerate input is a no-op, never
 * a broken canvas.
 */
export function chooseResize(width, height, maxEdge = DEFAULT_MAX_EDGE) {
  const w = Number(width);
  const h = Number(height);
  const cap = Number(maxEdge);
  if (!Number.isFinite(w) || !Number.isFinite(h) || !Number.isFinite(cap)) return { scale: 1 };
  if (w <= 0 || h <= 0 || cap <= 0) return { scale: 1 };

  const longest = Math.max(w, h);
  if (longest <= cap) return { scale: 1 };
  return { scale: cap / longest };
}
