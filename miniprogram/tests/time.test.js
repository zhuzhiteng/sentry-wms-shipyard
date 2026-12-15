const test = require('node:test');
const assert = require('node:assert/strict');

const { formatBeijing } = require('../utils/time');

test('a UTC timestamp is shifted to Beijing time', () => {
  // 07:20Z is 15:20 in Beijing; a device (or CI) running in UTC must still see
  // 15:20, which is exactly what the fixed +8 shift guarantees.
  assert.equal(formatBeijing('2026-12-14T07:20:00Z'), '12-14 15:20');
});

test('a timestamp that already carries +08:00 is left at the same wall clock', () => {
  assert.equal(formatBeijing('2026-12-14T15:20:00+08:00'), '12-14 15:20');
});

test('a UTC evening timestamp rolls over to the next Beijing day', () => {
  assert.equal(formatBeijing('2026-12-14T23:30:00Z'), '12-15 07:30');
});

test('month, day, hour and minute are all zero padded', () => {
  assert.equal(formatBeijing('2026-01-05T00:05:00Z'), '01-05 08:05');
});

test('empty and unparsable values are passed through, never shown as now', () => {
  assert.equal(formatBeijing(''), '');
  assert.equal(formatBeijing(null), '');
  assert.equal(formatBeijing(undefined), '');
  assert.equal(formatBeijing('not-a-date'), 'not-a-date');
});
