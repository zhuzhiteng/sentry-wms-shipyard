/**
 * V-021: tests for the friendly-error helper.
 *
 * The helper resolves messages through i18n, so assertions run against
 * the active locale: Chinese by default (DEC-06) and English after a
 * switch.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { friendlyError } from '../utils/friendlyError.js';
import i18n, { changeLocale } from '../i18n/index.js';

beforeEach(async () => {
  localStorage.clear();
  await changeLocale('zh-CN');
});

describe('friendlyError', () => {
  it('maps known error codes to localized strings (zh-CN)', () => {
    expect(friendlyError({ error: 'validation_error' })).toBe(
      '部分字段值不合法。'
    );
    expect(friendlyError({ error: 'Invalid username or password' })).toBe(
      '用户名或密码错误。'
    );
    expect(friendlyError({ error: 'CSRF token missing or invalid' })).toBe(
      '会话状态已失效，请刷新页面后重试。'
    );
  });

  it('maps known error codes after switching to en', async () => {
    await changeLocale('en');
    expect(i18n.language).toBe('en');

    expect(friendlyError({ error: 'validation_error' })).toBe(
      'One or more fields have invalid values.'
    );
    expect(friendlyError({ error: 'Invalid username or password' })).toBe(
      'Wrong username or password.'
    );
    expect(friendlyError({ error: 'CSRF token missing or invalid' })).toBe(
      'Your session is out of sync. Refresh the page and try again.'
    );
  });

  it('returns the localized fallback for unknown error codes', () => {
    expect(friendlyError({ error: 'some_internal_code' })).toBe(
      '出错了，请重试。'
    );
  });

  it('never echoes raw backend error strings', () => {
    const leakyPayload = {
      error: 'UNIQUE_CONSTRAINT_VIOLATION on users_username_key',
      stack: 'Traceback: /app/routes/admin_users.py line 42',
    };
    const result = friendlyError(leakyPayload);
    expect(result).not.toContain('UNIQUE_CONSTRAINT_VIOLATION');
    expect(result).not.toContain('Traceback');
    expect(result).not.toContain('admin_users.py');
  });

  it('uses the custom fallback when provided', () => {
    expect(friendlyError({ error: 'mystery' }, 'Could not save item.')).toBe(
      'Could not save item.'
    );
  });

  it('handles null/non-object payloads safely', () => {
    expect(friendlyError(null)).toBe('出错了，请重试。');
    expect(friendlyError(undefined)).toBe('出错了，请重试。');
    expect(friendlyError('some string')).toBe('出错了，请重试。');
  });

  it('handles payload with no error field', () => {
    expect(friendlyError({})).toBe('出错了，请重试。');
  });
});
