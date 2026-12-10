// Task 2 — the generated icon set and the installable manifest (M11, M4).
//
// Contract under test:
//   * `pwa/tools/make_icons.py` emits exactly four PNGs into `pwa/public/icons/`
//     (192, 512, maskable 512, apple-touch 180) with real IHDR dimensions;
//   * the manifest lists the three install icons with the correct `sizes` and
//     `purpose`, so the browser install audit accepts them;
//   * every icon index.html references resolves on disk (a dead favicon href
//     is a 404 on the live origin), and no generated icon goes unreferenced.
//
// Zero deps: the PNG header is parsed by hand (signature + IHDR width/height,
// big-endian at bytes 16..24). Run via `node --test "pwa/tests/*.test.js"`.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const PUBLIC = fileURLToPath(new URL('../public/', import.meta.url));
const ICONS_DIR = path.join(PUBLIC, 'icons');
const manifest = JSON.parse(
  readFileSync(path.join(PUBLIC, 'manifest.webmanifest'), 'utf8'),
);
const indexHtml = readFileSync(path.join(PUBLIC, 'index.html'), 'utf8');

const PNG_SIG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

function pngSize(file) {
  const buf = readFileSync(file);
  assert.ok(buf.subarray(0, 8).equals(PNG_SIG), `${file}: not a PNG (signature)`);
  assert.equal(buf.toString('ascii', 12, 16), 'IHDR', `${file}: IHDR is not first chunk`);
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

// The complete emitted set. `purpose: null` = not a manifest icon (Apple uses
// the <link rel="apple-touch-icon"> in the shell instead).
const EMITTED = new Map([
  ['icon-192.png', { size: 192, purpose: 'any' }],
  ['icon-512.png', { size: 512, purpose: 'any' }],
  ['icon-maskable-512.png', { size: 512, purpose: 'maskable' }],
  ['apple-touch-icon-180.png', { size: 180, purpose: null }],
]);

test('make_icons emits the four PNGs with real IHDR dimensions', () => {
  for (const [name, { size }] of EMITTED) {
    const dims = pngSize(path.join(ICONS_DIR, name));
    assert.deepEqual(dims, { width: size, height: size }, name);
  }
});

test('icons/ holds no PNG outside the generated set (no stray/unreferenced icons)', () => {
  const pngs = readdirSync(ICONS_DIR).filter((f) => f.endsWith('.png')).sort();
  assert.deepEqual(pngs, [...EMITTED.keys()].sort());
});

test('every icon the manifest lists exists on disk at its declared size', () => {
  assert.ok(Array.isArray(manifest.icons) && manifest.icons.length > 0);

  for (const icon of manifest.icons) {
    assert.equal(icon.type, 'image/png', `${icon.src}: type`);
    assert.match(icon.sizes, /^\d+x\d+$/, `${icon.src}: sizes format`);

    const file = path.join(PUBLIC, icon.src.replace(/^\//, ''));
    const { width, height } = pngSize(file);
    assert.equal(`${width}x${height}`, icon.sizes, `${icon.src}: sizes vs IHDR`);
  }
});

test('manifest declares the three install icons with the right purpose', () => {
  const declared = manifest.icons.map((i) => ({
    src: i.src,
    sizes: i.sizes,
    purpose: i.purpose,
  }));

  const expected = [...EMITTED.entries()]
    .filter(([, meta]) => meta.purpose !== null)
    .map(([name, meta]) => ({
      src: `/icons/${name}`,
      sizes: `${meta.size}x${meta.size}`,
      purpose: meta.purpose,
    }));

  assert.deepEqual(declared, expected);
});

test('every icon index.html references resolves on disk', () => {
  const hrefs = [...indexHtml.matchAll(/href="(\/icons\/[^"]+)"/g)].map((m) => m[1]);
  assert.ok(hrefs.length > 0, 'index.html references no icons');

  for (const href of hrefs) {
    const file = path.join(PUBLIC, href.replace(/^\//, ''));
    assert.doesNotThrow(() => readFileSync(file), `${href} does not resolve`);
  }
});

test('manifest is installable: identity, entry point, standalone portrait', () => {
  assert.equal(manifest.name, 'Route Guide');
  assert.equal(manifest.short_name, 'Routes');
  assert.equal(manifest.start_url, '/');
  assert.equal(manifest.display, 'standalone');
  assert.equal(manifest.orientation, 'portrait');
  assert.match(manifest.theme_color, /^#[0-9a-fA-F]{6}$/);
  assert.match(manifest.background_color, /^#[0-9a-fA-F]{6}$/);
});
