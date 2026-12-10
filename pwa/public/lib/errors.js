// errors.js — one renderer for BOTH server error envelopes (I5).
//
// `HTTPException` answers `{"detail": …}` (FastAPI 404/405, require_user's
// 401), while the server's `_error` helper answers `{"error": code}` (login's
// `401 {"error":"invalid_credentials"}`, register, uploads, PATCH). A renderer
// that reads only one shows `undefined` on a wrong password. This module is
// pure so the dual-envelope rule is a node test, not a browser session.

const CODE_MESSAGES = Object.freeze({
  invalid_credentials: 'wrong username or password',
  bad_signup_code: 'that signup code is not valid',
  duplicate_username: 'that username is already taken',
  missing_fields: 'fill in every field',
  invalid_field: 'that field cannot be changed',
  invalid_value: 'that value is not allowed',
  invalid_approach: 'that approach is not allowed',
  throttled: 'too many attempts — wait a few minutes and try again',
  not_found: 'that item no longer exists',
  not_uploader: 'you cannot change this photo',
  uuid_conflict: 'that photo belongs to another stop',
  admin_only: 'only a dispatcher can do that',
  'admin only': 'only a dispatcher can do that',
  file_too_large: 'that photo is too large',
  too_many_pixels: 'that photo has too many pixels',
  not_an_image: 'that file is not an image',
  tile_fetch_failed: 'that map thumbnail is unavailable right now',
  server_error: 'the server had a problem — try again',
  unauthorized: 'session expired — sign in again',
});

/** errorCode(body) — the code from EITHER envelope, or null. */
export function errorCode(body) {
  if (!body || typeof body !== 'object') return null;
  if (typeof body.error === 'string' && body.error) return body.error;
  if (typeof body.detail === 'string' && body.detail) return body.detail;
  return null;
}

/**
 * errorMessage(status, body) -> a human sentence. Always a string, never
 * `undefined`: both `{"detail"}` and `{"error"}` are read, known codes are
 * mapped, and an unknown code is humanized.
 */
export function errorMessage(status, body = null) {
  const code = errorCode(body);
  if (code && Object.prototype.hasOwnProperty.call(CODE_MESSAGES, code)) {
    return CODE_MESSAGES[code];
  }
  if (code) {
    // FastAPI's own HTTPException details arrive as prose, not codes.
    const lower = code.toLowerCase();
    if (lower === 'not found') return CODE_MESSAGES.not_found;
    if (lower === 'method not allowed') return 'the app is out of date — reload it';
    if (lower === 'unauthorized') return CODE_MESSAGES.unauthorized;
    const human = code.replaceAll('_', ' ').trim();
    if (human) return human;
  }
  if (status === 401) return 'session expired — sign in again';
  if (status === 403) return 'not allowed';
  if (status === 404) return 'that item no longer exists';
  if (status === 429) return 'too many attempts — wait a few minutes and try again';
  if (status >= 500) return 'the server had a problem — try again';
  if (status === null || status === undefined || status === 0) {
    return 'network unavailable — check the signal and try again';
  }
  return `request failed (${status})`;
}
