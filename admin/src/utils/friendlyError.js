/**
 * V-021: map backend error responses to user-friendly strings.
 *
 * The admin SPA used to render `data.error` verbatim, which surfaced
 * backend internals (SQL constraint names, Python exception reprs) to
 * end users. This helper converts a response payload to a finite,
 * human-readable message. Anything not explicitly mapped falls back to
 * a generic message and never echoes the raw backend string.
 *
 * Messages are resolved through i18n at call time, so the output follows
 * the active locale. The public signature stays friendlyError(payload,
 * fallback) for existing callers: an explicit fallback is returned as-is;
 * without one, the translated generic message is used.
 */

import i18n from '../i18n/index.js';

// Backend-defined `error` values that are safe to surface as-is because
// they are end-user oriented (not internal diagnostics). Keys map to the
// i18n key of the user-facing string the UI should show.
const KEY_BY_ERROR_CODE = {
  validation_error: 'errors.validation_error',
  unsupported_media_type: 'errors.unsupported_media_type',
  'Invalid username or password': 'errors.invalid_credentials',
  'Account disabled or deleted': 'errors.account_disabled',
  'Token expired': 'errors.token_expired',
  Unauthorized: 'errors.unauthorized',
  Forbidden: 'errors.forbidden',
  'CSRF token missing or invalid': 'errors.csrf_invalid',
  'Access denied for this warehouse': 'errors.warehouse_denied',
  'Current password is incorrect': 'errors.current_password_incorrect',
  'User not found': 'errors.user_not_found',
  "Password cannot be 'admin'": 'errors.password_is_admin',
  'Password must be at least 8 characters': 'errors.password_too_short',
  'Password must contain at least one letter': 'errors.password_needs_letter',
  'Password must contain at least one digit': 'errors.password_needs_digit',
  password_change_required: 'errors.password_change_required',
};

export function friendlyError(payload, fallback) {
  if (!payload || typeof payload !== 'object') {
    return fallback ?? i18n.t('errors.generic');
  }
  const code = payload.error;
  if (code && Object.prototype.hasOwnProperty.call(KEY_BY_ERROR_CODE, code)) {
    return i18n.t(KEY_BY_ERROR_CODE[code]);
  }
  return fallback ?? i18n.t('errors.generic');
}

/**
 * Resolve a friendly error from a fetch Response. Reads the JSON body
 * (if any) and maps via friendlyError. Use this when you have a non-ok
 * Response and want the right user-facing string.
 */
export async function friendlyErrorFromResponse(res, fallback) {
  let body = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  return friendlyError(body, fallback);
}
