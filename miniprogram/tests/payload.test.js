const test = require('node:test');
const assert = require('node:assert/strict');

const {
  buildOutboundConfirmation,
  buildReceiptConfirmation,
} = require('../utils/payload');

test('outbound confirmation requires every local evidence item', () => {
  const body = buildOutboundConfirmation(
    'outbound-1',
    [
      {
        suffix: '1-1',
        recognition: { recognition_id: 'recognition-1' },
        photo: { photo_id: 'photo-1' },
      },
      {
        suffix: '1-2',
        recognition: { recognition_id: 'recognition-2' },
        photo: { photo_id: 'photo-2' },
      },
    ],
    'WX-1',
  );

  assert.equal(body.pallets.length, 2);
  assert.deepEqual(
    body.pallets.map((item) => item.photo_id),
    ['photo-1', 'photo-2'],
  );
  assert.deepEqual(
    body.pallets.map((item) => item.label_recognition_id),
    ['recognition-1', 'recognition-2'],
  );
});

test('receipt confirmation carries shortage reason without changing quantity', () => {
  const body = buildReceiptConfirmation({
    idempotencyKey: 'receipt-1',
    quantity: 3,
    evidence: [
      {
        suffix: '1-1',
        recognition: { recognition_id: 'recognition-1' },
        photo: { photo_id: 'photo-1' },
      },
    ],
    differenceReason: '少 1 件',
    deviceId: 'WX-1',
  });

  assert.equal(body.received_quantity, 3);
  assert.equal(body.difference_reason, '少 1 件');
  assert.equal('splits' in body, false);
});

test('receipt confirmation carries split groups once pallets move bins', () => {
  const body = buildReceiptConfirmation({
    idempotencyKey: 'receipt-1',
    quantity: 3,
    evidence: [
      {
        suffix: '1-1',
        recognition: { recognition_id: 'recognition-1' },
        photo: { photo_id: 'photo-1' },
      },
      {
        suffix: '1-2',
        recognition: { recognition_id: 'recognition-2' },
        photo: { photo_id: 'photo-2' },
      },
    ],
    differenceReason: 'B 区放不下',
    deviceId: 'WX-1',
    splits: [
      {
        bin_id: '7',
        tag_suffixes: ['1-1', '1-2'],
        reason: 'B 区放不下',
        location_path: 'B 区 / B1',
      },
    ],
  });

  assert.deepEqual(body.splits, [
    {
      bin_id: 7,
      tag_suffixes: ['1-1', '1-2'],
      reason: 'B 区放不下',
    },
  ]);
});

test('receipt confirmation ignores an empty split list', () => {
  const body = buildReceiptConfirmation({
    idempotencyKey: 'receipt-1',
    quantity: 1,
    evidence: [
      {
        suffix: '1-1',
        recognition: { recognition_id: 'recognition-1' },
        photo: { photo_id: 'photo-1' },
      },
    ],
    splits: [],
  });

  assert.equal('splits' in body, false);
});
