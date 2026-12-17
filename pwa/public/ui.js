// ui.js — the DOM layer (Task 5). Screens, cards, sync bar.
//
// Thin on purpose: it owns elements and textContent, nothing else. Ordering,
// grouping, queue decisions and error wording come from `lib/` and are passed
// in. EVERY server-supplied string is written with textContent (never an
// HTML-injection sink — see no-innerhtml.test.js); image previews are canvases drawn
// from decoded blobs, because the static mount's CSP (`default-src 'self'`)
// does not allow blob: image URLs.

import { photoKey } from './lib/sync-merge.js';
import { routeDetailLine } from './lib/routes.js';

const SCREEN_NAMES = ['login', 'routes', 'download', 'stops', 'detail'];

function el(doc, tag, options = {}) {
  const node = doc.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = String(options.text);
  if (options.attrs) {
    for (const [name, value] of Object.entries(options.attrs)) {
      if (value === true) node.setAttribute(name, '');
      else if (value !== false && value !== null && value !== undefined) {
        node.setAttribute(name, String(value));
      }
    }
  }
  return node;
}

function field(doc, labelText, input) {
  const label = el(doc, 'label', { className: 'field' });
  label.append(el(doc, 'span', { className: 'field-label', text: labelText }), input);
  return label;
}

function button(doc, text, className = 'btn') {
  return el(doc, 'button', { className, text, attrs: { type: 'button' } });
}

function buildSyncbar(doc, bar) {
  bar.replaceChildren();
  const dot = el(doc, 'span', { className: 'dot phase-idle', attrs: { 'aria-hidden': 'true' } });
  const syncText = el(doc, 'span', { className: 'sync-text', text: 'not synced yet' });
  const pendingText = el(doc, 'span', { className: 'pending-text', text: '0 pending' });
  const persistText = el(doc, 'span', { className: 'persist-text', text: 'may be cleared' });
  const syncButton = button(doc, 'Sync now', 'btn btn-small');
  const signout = button(doc, 'Sign out', 'btn btn-small btn-ghost');
  bar.append(dot, syncText, pendingText, persistText, syncButton, signout);
  return { dot, syncText, pendingText, persistText, syncButton, signout };
}

function buildLogin(doc, section) {
  const form = el(doc, 'form', { className: 'stack', attrs: { novalidate: true } });
  const username = el(doc, 'input', {
    className: 'input',
    attrs: { name: 'username', autocomplete: 'username', autocapitalize: 'none', required: true },
  });
  const password = el(doc, 'input', {
    className: 'input',
    attrs: { name: 'password', type: 'password', autocomplete: 'current-password', required: true },
  });
  const signupCode = el(doc, 'input', {
    className: 'input',
    attrs: { name: 'signup_code', autocomplete: 'off', placeholder: 'new accounts only' },
  });
  const hint = el(doc, 'p', {
    className: 'hint',
    text: 'New driver? Enter the signup code your dispatcher gave you and sign in once.',
  });
  const submit = el(doc, 'button', { className: 'btn btn-primary', text: 'Sign in', attrs: { type: 'submit' } });
  const error = el(doc, 'p', { className: 'error', attrs: { role: 'alert' } });
  error.hidden = true;

  form.append(
    field(doc, 'Username', username),
    field(doc, 'Password', password),
    field(doc, 'Signup code', signupCode),
    hint,
    submit,
    error,
  );
  section.append(form);
  return { form, username, password, signupCode, submit, error, hint };
}

function buildRoutes(doc, section) {
  const list = el(doc, 'div', { className: 'route-list' });
  const empty = el(doc, 'p', { className: 'hint' });
  empty.hidden = true;
  section.append(list, empty);
  return { list, empty };
}

function buildDownload(doc, section) {
  const back = button(doc, '← Routes', 'btn btn-small btn-ghost');
  const toolbar = el(doc, 'div', { className: 'toolbar' });
  toolbar.append(back);
  const status = el(doc, 'p', { className: 'download-status', text: 'No route is saved on this device yet.' });
  const progress = el(doc, 'progress', { className: 'progress', attrs: { max: 1, value: 0 } });
  const detail = el(doc, 'p', { className: 'hint', text: '' });
  const message = el(doc, 'p', { className: 'message', attrs: { role: 'status' } });
  message.hidden = true;
  const start = el(doc, 'button', {
    className: 'btn btn-primary',
    text: 'Download for offline',
    attrs: { type: 'button' },
  });
  const continueButton = button(doc, 'Continue offline', 'btn btn-ghost');
  continueButton.hidden = true;

  section.append(toolbar, status, progress, detail, message, start, continueButton);
  return { back, status, progress, detail, message, start, continueButton };
}

function buildStops(doc, section) {
  const toolbar = el(doc, 'div', { className: 'toolbar' });
  const back = button(doc, '← Routes', 'btn btn-small btn-ghost');
  const refresh = button(doc, 'Update offline copy', 'btn btn-small btn-ghost');
  toolbar.append(back, refresh);
  const list = el(doc, 'div', { className: 'stop-list' });
  const empty = el(doc, 'p', { className: 'hint' });
  empty.hidden = true;
  section.append(toolbar, list, empty);
  return { back, refresh, list, empty };
}

function buildDetail(doc, section) {
  const back = button(doc, '← Stops', 'btn btn-small btn-ghost');
  const title = section.querySelector('h2');
  const meta = el(doc, 'div', { className: 'stop-meta' });
  const maps = el(doc, 'button', {
    className: 'btn btn-maps',
    text: 'Open in Maps',
    attrs: { type: 'button' },
  });

  const photosHeading = el(doc, 'h3', { className: 'section-title', text: 'Photos' });
  const grid = el(doc, 'div', { className: 'photo-grid' });
  const addRow = el(doc, 'div', { className: 'row' });
  const addCamera = button(doc, 'Take photo', 'btn btn-small');
  const addGallery = button(doc, 'Choose from gallery', 'btn btn-small');
  addRow.append(addCamera, addGallery);

  const notes = el(doc, 'textarea', { className: 'textarea', attrs: { rows: 3, name: 'notes' } });
  const directions = el(doc, 'textarea', {
    className: 'textarea',
    attrs: { rows: 3, name: 'directions_text' },
  });
  const save = el(doc, 'button', { className: 'btn btn-primary', text: 'Save notes', attrs: { type: 'button' } });
  const saveStatus = el(doc, 'p', { className: 'hint', attrs: { role: 'status' } });

  const toolbar = el(doc, 'div', { className: 'toolbar' });
  toolbar.append(back);

  section.append(
    meta,
    toolbar,
    maps,
    photosHeading,
    grid,
    addRow,
    el(doc, 'h3', { className: 'section-title', text: 'Notes' }),
    field(doc, 'Dispatch notes', notes),
    field(doc, 'Directions', directions),
    save,
    saveStatus,
  );
  return {
    back, title, meta, maps, photosHeading, grid, addCamera, addGallery,
    notes, directions, save, saveStatus,
  };
}

function buildUpdateBanner(doc) {
  // A new VERSION is installed and WAITING and this page is already controlled
  // (app.js decides visibility). The worker never skips waiting by itself; the
  // driver taps this, which messages the waiting worker, promotes it, and the
  // page reloads once.
  const banner = el(doc, 'div', {
    className: 'update-banner',
    attrs: { id: 'update-banner', role: 'status', 'aria-live': 'polite' },
  });
  banner.hidden = true;
  const text = el(doc, 'span', { className: 'update-text', text: 'A new version is ready.' });
  // NOT `const button = button(...)`: that shadows the helper in its own
  // initializer (TDZ ReferenceError inside mountUi -> boot() never finishes).
  const reload = button(doc, 'Reload for update', 'btn btn-small');
  banner.append(text, reload);
  doc.body.append(banner);
  return { banner, text, button: reload };
}

/** mountUi(doc) — fill the shell once; returns refs for the renderers. */
export function mountUi(doc = globalThis.document) {
  const ui = {
    doc,
    screens: {},
    titles: {},
  };
  for (const name of SCREEN_NAMES) {
    ui.screens[name] = doc.getElementById(`screen-${name}`);
  }
  ui.syncbar = doc.getElementById('syncbar');
  ui.offlineBanner = doc.getElementById('offline-banner');
  ui.updateBanner = buildUpdateBanner(doc);

  ui.bar = buildSyncbar(doc, ui.syncbar);
  ui.login = buildLogin(doc, ui.screens.login);
  ui.routes = buildRoutes(doc, ui.screens.routes);
  ui.download = buildDownload(doc, ui.screens.download);
  ui.stops = buildStops(doc, ui.screens.stops);
  ui.stops.title = doc.getElementById('screen-stops-title');
  ui.detail = buildDetail(doc, ui.screens.detail);
  ui.detail.title = doc.getElementById('screen-detail-title');

  setScreen(ui, 'login');
  ui.syncbar.hidden = true;
  return ui;
}

export function setScreen(ui, name) {
  for (const key of SCREEN_NAMES) {
    if (ui.screens[key]) ui.screens[key].hidden = key !== name;
  }
  const main = ui.doc.getElementById('main');
  if (main && typeof main.scrollIntoView === 'function') {
    main.scrollIntoView({ block: 'start' });
  }
}

// ------------------------------------------------------------- renderers ----

export function renderLogin(ui, { busy = false, error = null } = {}) {
  ui.login.submit.disabled = busy;
  ui.login.submit.textContent = busy ? 'Signing in…' : 'Sign in';
  if (error) {
    ui.login.error.textContent = error;
    ui.login.error.hidden = false;
  } else {
    ui.login.error.textContent = '';
    ui.login.error.hidden = true;
  }
}

export function renderRoutes(ui, { summaries = [] } = {}) {
  ui.routes.list.replaceChildren();
  ui.routes.empty.hidden = summaries.length > 0;
  ui.routes.empty.textContent = summaries.length
    ? ''
    : 'No routes saved on this device yet — connect and sync to fetch them.';

  for (const summary of summaries) {
    const card = el(ui.doc, 'button', {
      className: 'route-card',
      attrs: { type: 'button' },
    });
    card.dataset.routeId = String(summary.id);

    const head = el(ui.doc, 'span', { className: 'route-head' });
    head.append(
      el(ui.doc, 'span', { className: 'route-code', text: summary.code }),
      el(ui.doc, 'span', { className: 'route-chevron', text: '›', attrs: { 'aria-hidden': 'true' } }),
    );
    const detail = el(ui.doc, 'span', { className: 'route-detail', text: routeDetailLine(summary) });
    const status = el(ui.doc, 'span', {
      className: summary.cached ? 'route-status saved' : 'route-status',
      text: summary.cached ? '✓ saved for offline' : 'not downloaded — needs signal',
    });
    card.append(head, detail, status);
    ui.routes.list.append(card);
  }
}

export function renderDownload(ui, {
  busy = false, status = '', done = 0, total = 0, message = null, showContinue = false,
} = {}) {
  ui.download.status.textContent = status;
  ui.download.start.disabled = busy;
  ui.download.start.textContent = busy ? 'Downloading…' : 'Download for offline';
  ui.download.progress.max = Math.max(1, total);
  ui.download.progress.value = Math.min(done, Math.max(1, total));
  ui.download.detail.textContent = total > 0 ? `${done} of ${total} saved` : '';
  ui.download.continueButton.hidden = !showContinue;
  if (message) {
    ui.download.message.textContent = message;
    ui.download.message.hidden = false;
  } else {
    ui.download.message.textContent = '';
    ui.download.message.hidden = true;
  }
}

function approachLabel(approach) {
  return approach === null || approach === undefined || approach === '' ? 'no approach' : approach;
}

function approachClass(approach) {
  const known = ['pull-in', 'back-in', 'drive-through'];
  return `badge approach-${known.includes(approach) ? approach : 'unknown'}`;
}

function stopTitle(stop, location) {
  return (location && location.name) || `Stop ${stop.id}`;
}

export function renderStops(ui, {
  stops = [], locations = new Map(), groups = null, pendingEdits = new Map(), thumbTiles = new Map(),
  routeCode = null,
} = {}) {
  if (ui.stops.title) ui.stops.title.textContent = routeCode ? `Stops — ${routeCode}` : 'Stops';
  ui.stops.list.replaceChildren();
  ui.stops.empty.hidden = stops.length > 0;
  ui.stops.empty.textContent = stops.length
    ? ''
    : 'No route is saved on this device yet — download it for offline use.';

  for (const stop of stops) {
    const location = locations.get(stop.location_id) || null;
    const card = el(ui.doc, 'button', {
      className: 'stop-card',
      attrs: { type: 'button' },
    });
    card.dataset.stopId = String(stop.id);

    const tile = thumbTiles.get(stop.location_id);
    let thumb;
    if (tile) {
      thumb = el(ui.doc, 'span', { className: 'thumb' });
      thumb.append(tile);
    } else {
      thumb = el(ui.doc, 'span', { className: 'thumb thumb-empty', text: 'no map' });
    }
    const body = el(ui.doc, 'span', { className: 'stop-card-body' });
    body.append(
      el(ui.doc, 'span', { className: 'stop-name', text: stopTitle(stop, location) }),
      el(ui.doc, 'span', { className: approachClass(stop.approach), text: approachLabel(stop.approach) }),
    );

    const count = groups && groups.counts ? (groups.counts[stop.id] || 0) : 0;
    const pendingPhotos = groups && groups.pendingByStop ? (groups.pendingByStop[stop.id] || 0) : 0;
    const pending = pendingPhotos + (pendingEdits.get(stop.id) || 0);
    const meta = el(ui.doc, 'span', { className: 'stop-meta-line' });
    meta.append(
      el(ui.doc, 'span', { className: 'photo-count', text: `${count} photo${count === 1 ? '' : 's'}` }),
    );
    if (pending > 0) {
      meta.append(el(ui.doc, 'span', { className: 'pending-badge', text: `${pending} pending` }));
    }
    body.append(meta);
    card.append(thumb, body);
    ui.stops.list.append(card);
  }
}

function tileFor(ui, previewTiles, photo) {
  const key = photo.key || photoKey(photo);
  const tile = previewTiles.get(key);
  if (tile) return tile;
  return el(ui.doc, 'span', { className: 'tile tile-empty', text: 'no preview' });
}

export function renderDetail(ui, {
  stop = null, location = null, photos = [], previewTiles = new Map(),
  pendingCount = 0, saveStatus = '', mapsLink = null,
} = {}) {
  if (!stop) return;
  ui.detail.title.textContent = stopTitle(stop, location);
  ui.detail.meta.replaceChildren(
    el(ui.doc, 'span', { className: approachClass(stop.approach), text: approachLabel(stop.approach) }),
    el(ui.doc, 'span', { className: 'hint', text: location && location.address ? location.address : '' }),
  );

  ui.detail.maps.disabled = !mapsLink;
  ui.detail.maps.textContent = mapsLink ? 'Open in Maps' : 'No map link';

  ui.detail.photosHeading.textContent = `Photos (${photos.length})`;
  ui.detail.grid.replaceChildren();
  for (const photo of photos) {
    ui.detail.grid.append(tileFor(ui, previewTiles, photo));
  }
  if (photos.length === 0) {
    ui.detail.grid.append(el(ui.doc, 'p', { className: 'hint', text: 'No photos yet.' }));
  }

  ui.detail.notes.value = stop.notes ?? '';
  ui.detail.directions.value = stop.directions_text ?? '';
  ui.detail.saveStatus.textContent = pendingCount > 0
    ? `${saveStatus || 'saved on this device'} — ${pendingCount} pending`
    : saveStatus || '';
}

export function renderSyncBar(ui, state) {
  const bar = ui.bar;
  bar.dot.className = `dot phase-${state.phase}`;
  bar.syncText.textContent = state.lastSyncAt
    ? `last sync ${new Date(state.lastSyncAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`
    : 'not synced yet';
  bar.pendingText.textContent = `${state.pending} pending`;
  bar.persistText.textContent = state.persistence;
  bar.syncButton.disabled = state.syncing;
  bar.syncButton.textContent = state.syncing ? 'Syncing…' : 'Sync now';
}

export function renderOfflineBanner(ui, { visible = false, text = null } = {}) {
  ui.offlineBanner.hidden = !visible;
  if (text) ui.offlineBanner.textContent = text;
}

/**
 * renderUpdateBanner(ui, {visible}) — show/hide "Reload for update".
 *
 * Conservative by construction: this only makes the offer. The tap is the
 * driver's (app.js wires it): it messages the waiting worker to skip waiting,
 * the promoted worker fires `controllerchange`, and the page reloads ONCE. A
 * half-typed note is never yanked by an automatic reload.
 */
export function renderUpdateBanner(ui, { visible = false } = {}) {
  if (!ui.updateBanner) return;
  ui.updateBanner.banner.hidden = !visible;
}
