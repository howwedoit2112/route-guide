// Task 6 — the service worker: what it caches, and what it must never cache.
//
// Two failure classes, both invisible until a driver is at a farm gate:
//
//   1. A shell file that is NOT precached (a renamed import, a forgotten lib
//      module) loads the app online and paints a BLANK screen offline. So the
//      diff is TWO-WAY: every src/href in index.html and every statically
//      imported module must be in the precache list, AND every precached URL
//      must exist on disk and be one the app actually uses (a stale entry is
//      a wasted request in a 2 MB data budget).
//   2. An API response served from the cache: a stale `/api/sync` snapshot
//      resurrects tombstones and hides a removed farm; a photo GET needs a
//      Bearer header the Cache API cannot key. `/api/*` must be bypassed at
//      the fetch handler — asserted from the handler's own source AND by
//      running that handler against a stub Request (M12: a test weaker than
//      the failure it guards is worse than none).
//
// M10: sw.js is a CLASSIC script — no import/export — so `node --check`'s
// classic parse is a valid syntax gate for it, and nothing here needs a
// bundler. The vm harness below runs the real source with stub globals; it
// never touches the network (fetch/caches are fakes defined in this file).

import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const PUBLIC = fileURLToPath(new URL('../public/', import.meta.url));
const swPath = path.join(PUBLIC, 'sw.js');
const sw = readFileSync(swPath, 'utf8');
const html = readFileSync(path.join(PUBLIC, 'index.html'), 'utf8');
const app = readFileSync(path.join(PUBLIC, 'app.js'), 'utf8');
const ui = readFileSync(path.join(PUBLIC, 'ui.js'), 'utf8');

const readPublic = (urlPath) => readFileSync(path.join(PUBLIC, urlPath.replace(/^\//, '')), 'utf8');

// ---------------------------------------------------------------- helpers ---

/** The precache list, parsed from sw.js source (never from prose). */
function precacheList() {
  const match = sw.match(/const PRECACHE\s*=\s*\[([\s\S]*?)\];/);
  assert.ok(match, 'sw.js must declare `const PRECACHE = [ … ];`');
  return [...match[1].matchAll(/'([^']+)'/g)].map((entry) => entry[1]);
}

/** Same-origin asset references in the shell (href/src="/…"). */
function shellRefs() {
  const refs = [];
  const pattern = /\b(?:href|src)="([^"]+)"/g;
  let match;
  while ((match = pattern.exec(html))) {
    const ref = match[1];
    if (!ref.startsWith('/') || ref.startsWith('//')) continue;
    refs.push(ref);
  }
  return refs;
}

/** Every module reachable by a static `import … from './…'` from the entry. */
function importGraph(entry) {
  const seen = new Set();
  const queue = [entry];
  const specifier = /\bfrom\s+'([^']+)'|\bimport\s+'([^']+)'/g;
  while (queue.length > 0) {
    const urlPath = queue.shift();
    if (seen.has(urlPath)) continue;
    seen.add(urlPath);
    const source = readPublic(urlPath);
    let match;
    specifier.lastIndex = 0;
    while ((match = specifier.exec(source))) {
      const spec = match[1] || match[2];
      if (!spec.startsWith('.')) continue; // no bare specifiers may ship
      const resolved = path.posix.normalize(
        path.posix.join(path.posix.dirname(urlPath), spec),
      );
      assert.ok(!resolved.startsWith('..'), `${urlPath} imports outside the public root: ${spec}`);
      queue.push(resolved);
    }
  }
  return seen;
}

const onDisk = (urlPath) => path.join(PUBLIC, urlPath === '/' ? 'index.html' : urlPath.replace(/^\//, ''));

// ------------------------------------------------------------------ parse ---

test('sw.js parses as a classic script (`node --check`; import-free by design, M10)', () => {
  assert.doesNotThrow(
    () => execFileSync(process.execPath, ['--check', swPath], { stdio: 'pipe' }),
    'sw.js does not parse — a syntax error means NO service worker at all',
  );
  assert.doesNotMatch(sw, /^\s*(?:import|export)\s/m, 'sw.js must stay import/export-free (M10)');
  assert.doesNotMatch(sw, /self\.skipWaiting\(/, 'the worker must never force activation (conservative)');
});

// --------------------------------------------------------- two-way diff -----

test('every src/href in index.html is precached (an uncached shell asset is a blank offline screen)', () => {
  const precache = new Set(precacheList());
  const refs = shellRefs();
  assert.ok(refs.length >= 7, `expected the shell's asset references, found ${refs.length}`);
  for (const ref of refs) {
    assert.ok(precache.has(ref), `index.html references ${ref} but the precache list omits it`);
  }
});

test('every precached URL exists on disk', () => {
  const precache = precacheList();
  assert.ok(precache.length >= 15, `expected the shell list, found ${precache.length} entries`);
  for (const urlPath of precache) {
    const file = onDisk(urlPath);
    assert.ok(
      existsSync(file) && statSync(file).isFile(),
      `precache entry ${urlPath} is not a shipped file`,
    );
  }
});

test('the precache covers the FULL import graph (a renamed module is a blank screen offline)', () => {
  const precache = new Set(precacheList());
  const graph = new Set(importGraph('/app.js'));
  assert.ok(graph.size >= 14, `expected the shipped module graph, walked ${graph.size} modules`);

  for (const moduleUrl of [...graph].sort()) {
    assert.ok(
      precache.has(moduleUrl),
      `${moduleUrl} is imported by the shipped app but missing from the precache list`,
    );
  }

  // And the other direction: nothing is precached that the app does not use.
  const used = new Set([...shellRefs(), ...graph, '/']);
  for (const urlPath of precacheList()) {
    assert.ok(used.has(urlPath), `precache entry ${urlPath} is not referenced by the shell or any import`);
  }
});

// ------------------------------------------------------------- /api bypass --

test('/api/* is always bypassed — read from the fetch handler source, not from prose', () => {
  assert.match(
    sw,
    /function isApiRequest\(pathname\)\s*\{[^}]*startsWith\('\/api\/'\)/,
    'the API bypass must be one named predicate matching /api/',
  );
  const handler = sw.slice(sw.indexOf("addEventListener('fetch'"));
  assert.ok(handler.length > 0, 'sw.js has no fetch listener');
  assert.match(handler, /isApiRequest\(url\.pathname\)\)\s*return;/, 'the fetch handler must return before any cache');
  const bypassAt = handler.indexOf('isApiRequest(url.pathname)');
  const cacheAt = handler.indexOf('respondWith');
  assert.ok(bypassAt >= 0 && cacheAt > bypassAt, 'the bypass must precede respondWith');
});

async function harness() {
  const handlers = {};
  const cacheStore = new Map();
  const calls = { fetched: [], put: [], deleted: [], added: [], opened: [], claimed: 0, skipWaiting: 0 };

  const cacheApi = {
    open: async (name) => {
      calls.opened.push(name);
      return {
        match: async (key) => cacheStore.get(key),
        put: async (key, value) => { calls.put.push(key); cacheStore.set(key, value); },
        addAll: async (entries) => { calls.added.push(...entries); },
      };
    },
    keys: async () => ['route-guide-shell-v0', 'route-guide-shell-stale', 'unrelated-cache'],
    delete: async (name) => { calls.deleted.push(name); return true; },
  };

  const sandbox = {
    self: {
      location: { origin: 'http://127.0.0.1:9125' },
      addEventListener: (type, fn) => { handlers[type] = fn; },
      clients: { claim: async () => { calls.claimed += 1; } },
      skipWaiting: async () => { calls.skipWaiting += 1; },
    },
    caches: cacheApi,
    fetch: async (url) => {
      calls.fetched.push(url);
      return { ok: true, clone() { return this; }, body: `network:${url}` };
    },
    Response,
    URL,
    Promise,
    console,
  };
  const context = vm.createContext(sandbox);
  vm.runInContext(sw, context, { filename: 'sw.js' });

  const dispatchFetch = async (request) => {
    let responded = null;
    handlers.fetch({ request, respondWith: (promise) => { responded = promise; } });
    return responded ? await responded : null;
  };

  return { context, handlers, calls, cacheStore, dispatchFetch };
}

test('the running handler NEVER answers /api/* (no 200 JSON, no photo, no thumbs)', async () => {
  const h = await harness();
  h.cacheStore.set('/api/sync', { body: 'stale snapshot' });

  for (const request of [
    { method: 'GET', url: 'http://127.0.0.1:9125/api/sync' },
    { method: 'GET', url: 'http://127.0.0.1:9125/api/locations/1/map-thumb' },
    { method: 'GET', url: 'http://127.0.0.1:9125/api/photos/1/thumb' },
    { method: 'GET', url: 'http://127.0.0.1:9125/api' },
    { method: 'POST', url: 'http://127.0.0.1:9125/api/stops/4' },
  ]) {
    const response = await h.dispatchFetch(request);
    assert.equal(response, null, `${request.method} ${request.url} must go to the network untended`);
  }
  assert.equal(h.calls.fetched.length, 0, 'the page fetches these itself, with its Bearer token');
});

test('the shell is cache-first from the VERSIONED cache; other origins/files are network-only', async () => {
  const h = await harness();

  // a miss fetches once and stores under the versioned cache
  const miss = await h.dispatchFetch({ method: 'GET', url: 'http://127.0.0.1:9125/app.js' });
  assert.equal(miss.body, 'network:/app.js');
  assert.deepEqual(h.calls.fetched, ['/app.js']);
  assert.deepEqual(h.calls.put, ['/app.js']);
  const version = vm.runInContext('VERSION', h.context);
  assert.deepEqual(h.calls.opened, [`route-guide-shell-${version}`], 'the cache name carries VERSION');

  // a hit is served from the cache with no request at all
  h.calls.fetched.length = 0;
  const hit = await h.dispatchFetch({ method: 'GET', url: 'http://127.0.0.1:9125/app.js' });
  assert.equal(hit.body, 'network:/app.js');
  assert.equal(h.calls.fetched.length, 0, 'a cached shell file must not cost a request');

  for (const request of [
    { method: 'GET', url: 'http://127.0.0.1:9125/not-a-shell-file.png' },
    { method: 'GET', url: 'https://tile.openstreetmap.org/9/1/1.png' },
    { method: 'POST', url: 'http://127.0.0.1:9125/app.js' },
  ]) {
    const response = await h.dispatchFetch(request);
    assert.equal(response, null, `${request.method} ${request.url} is network-only`);
  }
});

test('install precaches exactly the shell list; activate prunes only older shells (and never skipWaiting)', async () => {
  const h = await harness();
  const settle = async (type) => {
    let pending = null;
    h.handlers[type]({ waitUntil: (promise) => { pending = promise; } });
    assert.ok(pending, `${type} handler must keep its work alive with waitUntil`);
    await pending;
  };

  await settle('install');
  assert.deepEqual(h.calls.added, precacheList(), 'install must cache every shell entry, no more');

  await settle('activate');
  assert.deepEqual(
    h.calls.deleted.sort(),
    ['route-guide-shell-stale', 'route-guide-shell-v0'],
    'activate drops previous shell caches and nothing else',
  );
  assert.equal(h.calls.claimed, 1, 'the activated worker takes over open pages');
  assert.equal(h.calls.skipWaiting, 0, 'updates are conservative — no auto-skipWaiting loop');
});

test('VERSION is present and the cache name is derived from it (bump-detectable)', () => {
  // Read through a context so the lexical `const`s are in scope (a const in a
  // vm script is not a property of the sandbox object).
  const context = vm.createContext({
    self: { location: { origin: 'http://x' }, addEventListener: () => {}, clients: {} },
    caches: {},
    fetch: () => {},
    Response,
    URL,
  });
  vm.runInContext(sw, context);
  const value = vm.runInContext('VERSION', context);
  const cacheName = vm.runInContext('CACHE', context);
  assert.match(String(value), /^v\d+$/, 'VERSION must be a simple bumpable token');
  assert.equal(cacheName, `route-guide-shell-${value}`, 'the cache name must include VERSION');
  assert.equal(vm.runInContext('CACHE_PREFIX', context), 'route-guide-shell-');
});

// --------------------------------------------------------------- the shell --

test('app.js registers the worker and offers "Reload for update" from the banner (no auto-reload)', () => {
  assert.match(app, /'serviceWorker' in navigator/, 'registration must be feature-detected');
  assert.match(app, /navigator\.serviceWorker\.register\('\/sw\.js'/, 'app.js must register /sw.js');
  assert.match(app, /updatefound/, 'a new VERSION must be detected');
  assert.match(app, /renderUpdateBanner/, 'the page must offer the update');
  assert.match(
    app,
    /ui\.updateBanner\.button\.addEventListener\('click', \(\) => window\.location\.reload\(\)\)/,
    'the reload is the DRIVER\'s tap, wired to the banner button',
  );
  assert.doesNotMatch(app, /\.skipWaiting\(/, 'the page must not force activation (conservative)');
  assert.doesNotMatch(app, /registration\.waiting\.postMessage/, 'no skipWaiting message loop');
  assert.match(ui, /update-banner/, 'ui.js owns the banner element');
  assert.match(ui, /Reload for update/, 'the banner says what the tap does');
});
