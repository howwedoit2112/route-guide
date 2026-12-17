// Phone gate 2026-12-16 (LG V60): after a download completed while the stop list
// was the visible screen, all 9 cards still read "no map" — the blobs were in IDB
// (`createImageBitmap` on loc:N:thumb succeeds) but buildThumbTiles() had run
// before they existed and nothing re-rendered. The only refresh was the download
// screen's own auto-advance (`setTimeout … state.screen === 'download'`), so a
// driver who tapped "Continue offline" mid-download kept stale cards until the
// next navigation. A stored blob must refresh whatever screen is showing, through
// the one helper that already knows how (refreshScreen()).
//
// Like app-wiring.test.js this is a source-grep binding: no node test imports
// app.js (no DOM/IDB in the suite — the device gate exercises the shell), so the
// shape that makes the refresh reachable is asserted here.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const PUBLIC = fileURLToPath(new URL('../public/', import.meta.url));
const app = readFileSync(path.join(PUBLIC, 'app.js'), 'utf8');

function slice(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  assert.ok(start >= 0, `app.js no longer contains ${startMarker}`);
  const end = source.indexOf(endMarker, start + startMarker.length);
  assert.ok(end > start, `app.js no longer contains ${endMarker} after ${startMarker}`);
  return source.slice(start, end);
}

const startDownload = () => slice(
  app,
  'async function startDownload',
  '\n// ------------------------------------------------------------ sync / push ---',
);

test('startDownload records whether any blob was stored', () => {
  assert.match(startDownload(), /let storedAny = false/, 'startDownload must track stored blobs');
});

test('the store hook sets the flag when a blob lands in IDB', () => {
  assert.match(
    startDownload(),
    /outcome\.kind === 'stored'\)\s*\{\s*done \+= 1;\s*storedAny = true;/,
    'the onEntry hook must set storedAny on a stored outcome',
  );
});

test('a download that stored blobs refreshes the visible screen', () => {
  const fn = startDownload();
  assert.match(
    fn,
    /if \(storedAny\)[\s\S]{0,120}?await refreshScreen\(\)/,
    'a stored blob must re-render the screen the driver is looking at (no-op on the download screen)',
  );
  assert.match(
    fn,
    /state\.screen === 'download'\) showStops\(\)/,
    'the download screen auto-advance behaviour must stay',
  );
});

test('refreshScreen() still redraws both screens it knows', () => {
  const fn = slice(app, 'async function refreshScreen', '\n// ------------------------------------------------------------------ auth ----');
  assert.match(fn, /if \(state\.screen === 'stops'\) await showStops\(\)/);
  assert.match(fn, /state\.screen === 'detail'/);
});
