// Task 3 — the XSS exfil tripwire (security review #6): ZERO innerHTML.
//
// The bearer token lives in IndexedDB, and driver-writable notes/ directions
// are synced to every device. One `<img onerror=…>` rendered via innerHTML
// steals every device's token on the next sync, and the service worker keeps
// it. `textContent` only — and nothing may sneak in through
// insertAdjacentHTML/document.write either (same sink class).

import test from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const PUBLIC = fileURLToPath(new URL('../public/', import.meta.url));

function walk(dir, found = []) {
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    if (statSync(full).isDirectory()) walk(full, found);
    else if (entry.endsWith('.js')) found.push(full);
  }
  return found;
}

const files = walk(PUBLIC);
// A detector regex, not usage: these words only ever appear here as patterns.
const SINKS = /\binnerHTML\b|\binsertAdjacentHTML\b|\bouterHTML\b|\bdocument\.write\b/;

test('every browser script under pwa/public avoids the HTML-injection sinks', () => {
  assert.ok(files.length >= 8, `expected the shipped scripts, found ${files.length}`);
  for (const file of files) {
    const source = readFileSync(file, 'utf8');
    assert.doesNotMatch(
      source,
      SINKS,
      `${path.relative(PUBLIC, file)} uses an HTML sink — use textContent`,
    );
  }
});

test('the pure-core modules are present (the grep is not vacuous)', () => {
  const names = files.map((file) => path.relative(PUBLIC, file).replaceAll('\\', '/'));
  for (const expected of [
    'lib/sync-merge.js',
    'lib/queue.js',
    'lib/order.js',
    'lib/plan.js',
    'lib/syncbar.js',
    'lib/urls.js',
    'lib/group.js',
    'lib/patch.js',
    'idb.js',
  ]) {
    assert.ok(names.includes(expected), `missing ${expected}`);
  }
});
