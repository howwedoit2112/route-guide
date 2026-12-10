// Task 4 — chooseResize: the client downscale decision, isolated and pure.
//
// The cap is bandwidth-only: the server re-encodes q85 and strips EXIF on
// whatever arrives (`exif_transpose` in photos.py), so a poor decision costs
// upload time on a farm-gate signal, never image fidelity. That is why the cap
// is 2048 and not the spec's ~1600 — a named deviation (M6a) — and why this
// function must stay PURE: a scale of 0, NaN or a negative number would hand
// the canvas a zero-sized bitmap, and the fallback would then upload the
// original 12 MP file over 3G.

import test from 'node:test';
import assert from 'node:assert/strict';

import { chooseResize } from '../public/lib/resize.js';

test('an image within the cap is a no-op', () => {
  assert.deepEqual(chooseResize(1600, 1200), { scale: 1 });
  assert.deepEqual(chooseResize(1200, 1600), { scale: 1 });
  assert.deepEqual(chooseResize(2048, 2048), { scale: 1 }, 'the cap itself is under the cap');
  assert.deepEqual(chooseResize(1, 1), { scale: 1 });
});

test('a landscape shot above the cap scales its longest edge exactly to the cap', () => {
  const { scale } = chooseResize(4096, 3072);
  assert.equal(scale, 0.5);
  assert.equal(Math.round(4096 * scale), 2048);
  assert.equal(Math.round(3072 * scale), 1536);
});

test('a portrait shot above the cap uses the height as the longest edge', () => {
  const { scale } = chooseResize(3000, 4000);
  assert.equal(scale, 2048 / 4000);
  assert.equal(Math.round(4000 * scale), 2048);
  assert.ok(Math.round(3000 * scale) <= 2048);
});

test('an explicit maxEdge is honoured (the cap is a parameter, not a constant)', () => {
  const { scale } = chooseResize(4032, 3024, 1600);
  assert.equal(scale, 1600 / 4032);
  assert.equal(Math.round(4032 * scale), 1600);
});

test('the return shape is exactly {scale} and the inputs are not mutated', () => {
  const width = 4640;
  const height = 3472;
  const result = chooseResize(width, height);
  assert.deepEqual(Object.keys(result), ['scale']);
  assert.equal(width, 4640);
  assert.equal(height, 3472);
  assert.equal(result.scale, 2048 / 4640, 'a 48 MP phone shot lands exactly on the cap');
});

test('degenerate dimensions never produce 0, NaN or a negative scale', () => {
  for (const [w, h] of [
    [0, 0],
    [0, 500],
    [500, 0],
    [-4, 10],
    [10, -4],
    [Number.NaN, 100],
    [100, Number.NaN],
    [Number.POSITIVE_INFINITY, 100],
    [undefined, undefined],
    [null, null],
    ['abc', 'def'],
  ]) {
    const { scale } = chooseResize(w, h);
    assert.ok(Number.isFinite(scale), `${String(w)}x${String(h)} produced ${scale}`);
    assert.ok(scale > 0 && scale <= 1, `${String(w)}x${String(h)} produced ${scale}`);
  }
});

test('a scale never upscales a small image', () => {
  for (const [w, h] of [[800, 600], [100, 2048], [2048, 100], [1600, 1200]]) {
    assert.equal(chooseResize(w, h).scale, 1);
  }
});
