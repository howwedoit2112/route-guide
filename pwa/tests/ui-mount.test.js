// Task 7 fix round — mountUi() is EXERCISED, not just grepped.
//
// The device gate (2026-12-10) found the shipped app renders nothing on prod:
// `const button = button(doc, …)` inside buildUpdateBanner shadowed the helper
// in its own initializer (TDZ ReferenceError). It threw inside mountUi(), the
// first statement of boot(), and `boot().catch()` swallowed the rejection — so
// no screen, no service worker, no console error, and 159 green tests. Every
// existing suite exercised renderers and lib/ only; nothing called mountUi().
//
// This file closes that hole two ways:
//
//   1. BEHAVIOURAL — the real ui.js runs against a minimal document stub, so a
//      TDZ (or any other throw) in mountUi() is a red test, not a blank screen
//      at a farm gate. The banner's hidden/visible contract rides that run.
//   2. STRUCTURAL — a sweep of every shipped script for the same bug CLASS
//      (`const x = x(…)` / `let x = x(…)`), because a helper name can be
//      shadowed anywhere, not just in the banner.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { mountUi, renderUpdateBanner } from '../public/ui.js';

const PUBLIC = fileURLToPath(new URL('../public/', import.meta.url));

// --------------------------------------------------------------- DOM stub ---

/** Just enough of an Element for ui.js: children, text, class, attrs, hidden. */
function makeNode(tag = 'div') {
  const node = {
    tagName: String(tag).toUpperCase(),
    className: '',
    textContent: '',
    hidden: false,
    disabled: false,
    value: '',
    dataset: {},
    children: [],
    attrs: {},
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; },
    setAttribute(name, value) { this.attrs[name] = value; },
    addEventListener() {},
    querySelector(selector) { return makeNode(selector); },
  };
  return node;
}

/** A document whose getElementById always answers a fresh node (never null). */
function makeDocument() {
  const byId = new Map();
  const doc = {
    body: makeNode('body'),
    createElement: (tag) => makeNode(tag),
    getElementById(id) {
      if (!byId.has(id)) byId.set(id, makeNode('div'));
      return byId.get(id);
    },
  };
  return doc;
}

// ------------------------------------------------------------ behavioural ---

test('mountUi() builds the whole shell — the banner TDZ must never throw again', () => {
  const doc = makeDocument();
  let ui;
  assert.doesNotThrow(() => { ui = mountUi(doc); }, 'mountUi() threw — boot() would render NOTHING');

  assert.ok(ui.updateBanner, 'mountUi must return the update-banner refs');
  assert.equal(ui.updateBanner.banner.hidden, true, 'the banner starts hidden');
  assert.ok(doc.body.children.includes(ui.updateBanner.banner), 'the banner is appended to the body');

  // The tap target is a REAL node appended to the banner — the exact shape
  // buildUpdateBanner returns ({banner, text, button}).
  assert.ok(ui.updateBanner.button, 'the banner must expose its reload button');
  assert.equal(ui.updateBanner.button.tagName, 'BUTTON', 'the reload ref must be a <button>, not the helper');
  assert.equal(ui.updateBanner.button.textContent, 'Reload for update', 'the tap says what it does');
  assert.ok(
    ui.updateBanner.banner.children.includes(ui.updateBanner.text)
      && ui.updateBanner.banner.children.includes(ui.updateBanner.button),
    'text and button must be inside the banner',
  );

  for (const name of ['login', 'download', 'stops', 'detail']) {
    assert.ok(ui.screens[name], `screen-${name} must be wired`);
  }
  assert.ok(ui.bar.syncButton, 'the sync bar must be wired');
});

test('renderUpdateBanner toggles the banner both ways (visibility is not sticky)', () => {
  const ui = mountUi(makeDocument());

  renderUpdateBanner(ui, { visible: true });
  assert.equal(ui.updateBanner.banner.hidden, false);

  renderUpdateBanner(ui, { visible: false });
  assert.equal(ui.updateBanner.banner.hidden, true, 'a hidden offer must actually hide');
});

// -------------------------------------------------------------- structural ---

function walk(dir, found = []) {
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    if (statSync(full).isDirectory()) walk(full, found);
    else if (entry.endsWith('.js')) found.push(full);
  }
  return found;
}

/** Comments never execute — the sweep reads code only (a comment may name the bug). */
function stripComments(source) {
  return source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/[^\n]*/g, '$1');
}

test('no shipped script shadows an identifier in its own initializer (TDZ boot-blocker sweep)', () => {
  // `const button = button(…)` reads the NEW binding (in its temporal dead
  // zone), never the helper: a ReferenceError wherever it runs.
  const SELF_CALL = /\b(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*\1\s*\(/g;
  const files = walk(PUBLIC);
  assert.ok(files.length >= 8, `expected the shipped scripts, found ${files.length}`);

  const hits = [];
  for (const file of files) {
    const source = stripComments(readFileSync(file, 'utf8'));
    for (const match of source.matchAll(SELF_CALL)) {
      hits.push(`${path.relative(PUBLIC, file).replaceAll('\\', '/')}: ${match[0]}`);
    }
  }
  assert.deepEqual(hits, [], `self-shadowing initializer(s) — these throw at runtime:\n${hits.join('\n')}`);
});
