/**
 * Language-pack drift guard (batch 04-F).
 *
 * The en / zh-CN packs must stay in lockstep: identical leaf-key sets,
 * no empty values, and no duplicated key inside the same JSON object.
 * Also checks that a key present only in en falls back to English when
 * the active locale is zh-CN.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import i18n from '../i18n/index.js';
import en from '../i18n/en.json';
import zh from '../i18n/zh-CN.json';

function leaves(obj, prefix = '') {
  const out = [];
  for (const [key, value] of Object.entries(obj)) {
    const path = `${prefix}${key}`;
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      out.push(...leaves(value, `${path}.`));
    } else {
      out.push([path, value]);
    }
  }
  return out;
}

/**
 * Walk the raw JSON text and collect duplicate keys per object path.
 * JSON.parse silently keeps the last duplicate, so it cannot detect this.
 */
function duplicateKeys(raw) {
  const dups = [];
  let i = 0;

  const skipWs = () => { while (i < raw.length && /\s/.test(raw[i])) i += 1; };

  function parseString() {
    const start = i;
    i += 1;
    while (i < raw.length) {
      if (raw[i] === '\\') { i += 2; } else if (raw[i] === '"') { i += 1; break; } else { i += 1; }
    }
    return JSON.parse(raw.slice(start, i));
  }

  function parseValue(path) {
    skipWs();
    if (raw[i] === '{') { parseObject(path); return; }
    if (raw[i] === '[') { parseArray(path); return; }
    if (raw[i] === '"') { parseString(); return; }
    while (i < raw.length && !/[,\]}]/.test(raw[i])) i += 1;
  }

  function parseObject(path) {
    i += 1;
    const seen = new Set();
    skipWs();
    while (i < raw.length && raw[i] !== '}') {
      skipWs();
      const key = parseString();
      if (seen.has(key)) dups.push(`${path}${key}`);
      seen.add(key);
      skipWs();
      i += 1; // ':'
      parseValue(`${path}${key}.`);
      skipWs();
      if (raw[i] === ',') i += 1;
    }
    i += 1;
  }

  function parseArray(path) {
    i += 1;
    skipWs();
    while (i < raw.length && raw[i] !== ']') {
      parseValue(path);
      skipWs();
      if (raw[i] === ',') i += 1;
    }
    i += 1;
  }

  parseValue('');
  return dups;
}

const read = (name) => readFileSync(path.resolve(process.cwd(), 'src/i18n', name), 'utf8');

const enLeaves = leaves(en);
const zhLeaves = leaves(zh);

describe('language pack parity', () => {
  it('en and zh-CN expose the same leaf keys', () => {
    const enKeys = enLeaves.map(([k]) => k).sort();
    const zhKeys = zhLeaves.map(([k]) => k).sort();
    expect(enKeys.filter((k) => !zhKeys.includes(k))).toEqual([]);
    expect(zhKeys.filter((k) => !enKeys.includes(k))).toEqual([]);
    expect(zhKeys).toEqual(enKeys);
  });

  it('has no empty or whitespace-only values', () => {
    for (const [, value] of [...enLeaves, ...zhLeaves]) {
      expect(typeof value).toBe('string');
      expect(value.trim()).not.toBe('');
    }
  });

  it('has no duplicated key inside the same object', () => {
    expect(duplicateKeys(read('en.json'))).toEqual([]);
    expect(duplicateKeys(read('zh-CN.json'))).toEqual([]);
  });

  it('falls back to en when zh-CN is missing a key', () => {
    i18n.addResource('en', 'translation', 'dashboard.fallbackProbe', 'EN probe');
    expect(i18n.t('dashboard.fallbackProbe', { lng: 'zh-CN' })).toBe('EN probe');
    delete i18n.store.data.en.translation['dashboard.fallbackProbe'];
  });
});
