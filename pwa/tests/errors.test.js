// Task 5 STEP 0.5 — the dual-envelope error renderer (I5).
//
// A wrong password answers `401 {"error":"invalid_credentials"}` (the `_error`
// helper), while FastAPI's own failures answer `{"detail": …}`. A renderer
// that knows only one prints `undefined` at exactly the moment a driver needs
// to know why the gate did not open.

import test from 'node:test';
import assert from 'node:assert/strict';

import { errorCode, errorMessage } from '../public/lib/errors.js';

test('the _error envelope (login 401) renders a real sentence', () => {
  const message = errorMessage(401, { error: 'invalid_credentials' });
  assert.equal(message, 'wrong username or password');
  assert.doesNotMatch(message, /undefined/);
});

test('the HTTPException envelope (detail) is read too', () => {
  assert.equal(errorMessage(404, { detail: 'Not Found' }), 'that item no longer exists');
  assert.equal(errorMessage(405, { detail: 'Method Not Allowed' }), 'the app is out of date — reload it');
  assert.equal(errorCode({ detail: 'nope' }), 'nope');
});

test('known codes map and unknown codes are humanized, never undefined', () => {
  assert.equal(errorMessage(400, { error: 'bad_signup_code' }), 'that signup code is not valid');
  assert.equal(errorMessage(403, { error: 'admin only' }), 'only a dispatcher can do that');
  assert.equal(errorMessage(400, { error: 'some_new_code' }), 'some new code');
  assert.equal(errorMessage(409, { error: 'uuid_conflict' }), 'that photo belongs to another stop');
  for (const [status, body] of [
    [401, { error: 'invalid_credentials' }],
    [404, { detail: 'Not Found' }],
    [418, null],
    [500, { error: 'kaboom_new' }],
    [null, null],
  ]) {
    const message = errorMessage(status, body);
    assert.equal(typeof message, 'string');
    assert.ok(message.length > 0);
    assert.doesNotMatch(message, /undefined/);
  }
});

test('no body falls back to the status, not to an empty string', () => {
  assert.match(errorMessage(401, null), /sign in/);
  assert.match(errorMessage(503, null), /server/);
  assert.match(errorMessage(0, null), /network/);
  assert.match(errorMessage(418, null), /418/);
});
