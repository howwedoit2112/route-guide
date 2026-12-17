// sw.js — the service worker (Task 6).
//
// CLASSIC script on purpose (plan M10): no import/export, globals only, so
// `node --check`'s classic-script parse is a valid syntax gate and nothing
// needs a bundler. pwa/tests/sw.test.js runs this exact source in a vm with
// stub globals — it never touches the network.
//
// Policy, stated once (the fetch handler below is the single source of truth):
//
//   * `/api/*` is ALWAYS network-only. A cached `/api/sync` snapshot would
//     resurrect tombstones and hide a farm the dispatcher removed, and photo /
//     thumbnail GETs need a Bearer header the Cache API cannot key (deviation
//     b: photo bytes live in IndexedDB blobs, never in Cache Storage).
//   * the shell (PRECACHE) is cache-first from a VERSIONED cache, so a dead
//     radio still paints the app instead of a blank screen.
//   * everything else — other origins, non-GET, files not in the shell list —
//     is network-only. No opaque caching, no runtime blob cache.
//   * updates are CONSERVATIVE: a new VERSION installs and WAITS. The page
//     shows "Reload for update" (app.js + ui.js); the driver's tap posts
//     `{type:'SKIP_WAITING'}` to this worker — the ONLY skipWaiting path —
//     and the page reloads once on `controllerchange`. Nothing skips waiting
//     at install; there is no auto-reload loop.

const VERSION = 'v5';
const CACHE_PREFIX = 'route-guide-shell-';
const CACHE = `${CACHE_PREFIX}${VERSION}`;

// The shell: index.html's own references + every module the shipped scripts
// import statically. The two-way diff against index.html and the import graph
// is asserted by pwa/tests/sw.test.js — bump VERSION when this list changes.
const PRECACHE = [
  '/',
  '/app.js',
  '/ui.js',
  '/photos.js',
  '/idb.js',
  '/styles.css',
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-512.png',
  '/icons/apple-touch-icon-180.png',
  '/lib/errors.js',
  '/lib/fuel.js',
  '/lib/group.js',
  '/lib/order.js',
  '/lib/patch.js',
  '/lib/plan.js',
  '/lib/queue.js',
  '/lib/resize.js',
  '/lib/routes.js',
  '/lib/syncbar.js',
  '/lib/sync-merge.js',
  '/lib/urls.js',
];

const SHELL = new Set(PRECACHE);

/** `/api` and anything under it: never cached, never answered here. */
function isApiRequest(pathname) {
  return pathname === '/api' || pathname.startsWith('/api/');
}

/** A same-origin request for a file in the precache list. */
function isShellRequest(url) {
  return url.origin === self.location.origin && SHELL.has(url.pathname);
}

/** Cache-first, versioned. A miss fetches once and stores the copy. */
async function fromShellCache(url) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(url.pathname);
  if (cached) return cached;
  try {
    // no-cache: revalidate with the server instead of trusting a HTTP-cache
    // copy (the CDN rewrites the origin's no-cache to max-age=14400).
    const response = await fetch(url.pathname, { cache: 'no-cache' });
    if (response && response.ok) await cache.put(url.pathname, response.clone());
    return response;
  } catch {
    // Neither cached nor reachable: say so instead of inventing a page.
    return new Response('offline', {
      status: 503,
      headers: { 'Content-Type': 'text/plain; charset=utf-8' },
    });
  }
}

self.addEventListener('install', (event) => {
  // No skipWaiting here: a new version waits for the driver's
  // "Reload for update" (see the message handler below).
  //
  // Every entry is requested with `cache: 'reload'`: the CDN rewrites the
  // origin's `no-cache` to `Cache-Control: max-age=14400` on .js/.css, so a
  // plain addAll(PRECACHE) can fill a brand-new VERSION cache with the
  // PREVIOUS build's bytes out of the browser HTTP cache — new worker, old
  // app.js. Seen on the LG V60 2026-12-16: cache v2 held the v1 app.js while
  // the network was already serving v2.
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(
      PRECACHE.map((path) => new Request(new URL(path, self.location.origin), { cache: 'reload' })),
    )),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const names = await caches.keys();
      await Promise.all(
        names
          .filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE)
          .map((name) => caches.delete(name)),
      );
      await self.clients.claim();
    })(),
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return; // network-only
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return; // never intercept another origin
  if (isApiRequest(url.pathname)) return; // ALWAYS bypassed (M12)
  if (!isShellRequest(url)) return; // network-only
  event.respondWith(fromShellCache(url));
});

// The ONLY skipWaiting path in the worker. app.js posts this when the driver
// taps "Reload for update" on a page that is already controlled; install never
// calls it, so a waiting update can never yank a half-typed note.
self.addEventListener('message', (event) => {
  const data = event && event.data;
  if (data && data.type === 'SKIP_WAITING') self.skipWaiting();
});
