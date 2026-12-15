const test = require('node:test');
const assert = require('node:assert/strict');
const {
  installMemoryStorage,
  installMock,
  instantiate,
  loadPage,
} = require('./page-harness');

test('receiving captures once and uses OCR without scanning a QR code', async () => {
  const uploads = [];
  const previews = [];
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => {
      throw new Error('normal receiving must not call the legacy scan API');
    },
    upload: async (options) => {
      uploads.push(options);
      return {
        matched: true,
        needs_suffix: false,
        recognized: {
          ship_no: 'HUX-01',
          material_code: 'MAT-01',
          item_name: '船用支架',
          tag_suffix: '1-1',
        },
        mismatches: [],
        recognition: { recognition_id: 'recognition-1' },
        photo: { photo_id: 'photo-1', file_name: 'label.jpg' },
      };
    },
  });

  global.wx = {
    chooseMedia: async () => ({
      tempFiles: [{ tempFilePath: '/tmp/label.jpg' }],
    }),
    previewImage: (options) => previews.push(options),
    showToast: () => {},
    showModal: () => {},
  };

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.data.selectedTicket = {
    ticket_id: 'ticket-1',
    declared_quantity: '4.000',
    received_quantity: '0.000',
    expected_pallet_count: 2,
    pallet_count: 0,
  };

  await page.captureLabel();

  assert.equal(uploads.length, 1);
  assert.equal(
    uploads[0].path,
    '/shipyard/inbound/tickets/ticket-1/label-recognition',
  );
  assert.equal(page.data.scans.length, 1);
  assert.equal(page.data.scans[0].recognition.recognition_id, 'recognition-1');
  assert.equal(page.data.scans[0].localPath, '/tmp/label.jpg');
  assert.equal(page.data.palletProgressText, '1 / 2 托');
  assert.equal(page.data.nextSuffix, '还差 1 托');

  page.previewScanPhoto({
    currentTarget: { dataset: { path: page.data.scans[0].localPath } },
  });
  assert.deepEqual(previews[0], {
    current: '/tmp/label.jpg',
    urls: ['/tmp/label.jpg'],
  });
});

test('receiving submits a short quantity with fewer pallets and its reason', async () => {
  const requests = [];
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async (options) => {
      requests.push(options);
      return {
        ticket: {
          item_name: '船用支架',
          received_quantity: '2.000',
        },
        receipt: {
          location_path_snapshot: 'A 区 / A1',
        },
      };
    },
    upload: async () => ({ photo: { photo_id: 'photo-1' } }),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.data.selectedTicket = {
    ticket_id: 'ticket-1',
    declared_quantity: '4.000',
    received_quantity: '0.000',
    expected_pallet_count: 2,
    pallet_count: 0,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];
  page.data.quantity = '2';
  page.data.differenceReason = '少 2 件，余货明天补到';

  await page.confirmReceipt();

  assert.equal(requests.length, 1);
  assert.equal(requests[0].path, '/shipyard/inbound/tickets/ticket-1/receipts');
  assert.equal(requests[0].data.received_quantity, 2);
  assert.equal(requests[0].data.pallets.length, 1);
  assert.equal(requests[0].data.pallets[0].label_recognition_id, 'recognition-1');
  assert.equal(requests[0].data.difference_reason, '少 2 件，余货明天补到');
});

test('outbound asks only for the remaining suffix when OCR misses it', async () => {
  const previews = [];
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({}),
    upload: async () => ({
      matched: false,
      needs_suffix: true,
      recognized: {
        material_code: 'MAT-01',
        item_name: '船用支架',
      },
      mismatches: [{ field: 'tag_suffix', reason: 'REQUIRED' }],
      recognition: { recognition_id: 'recognition-2' },
      photo: { photo_id: 'photo-2', file_name: 'label.jpg' },
    }),
  });
  global.wx = {
    chooseMedia: async () => ({
      tempFiles: [{ tempFilePath: '/tmp/label.jpg' }],
    }),
    previewImage: (options) => previews.push(options),
    showToast: () => {},
    showModal: () => {},
  };

  const page = instantiate(loadPage('pages/outbound/task.js'));
  page.data.session = session;
  page.data.task = {
    task_id: 'task-1',
    status: 'PENDING',
    expected_tag_suffixes: ['1-1', '1-2'],
    expected_pallet_count: 2,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];

  await page.captureLabel();

  assert.equal(page.data.suffixPickerVisible, true);
  assert.deepEqual(page.data.suffixChoices, ['1-2']);
  assert.equal(page.data.scans.length, 1);

  page.selectSuffix({ currentTarget: { dataset: { suffix: '1-2' } } });

  assert.equal(page.data.suffixPickerVisible, false);
  assert.equal(page.data.scans.length, 2);
  assert.equal(page.data.scans[1].recognition.recognition_id, 'recognition-2');
  assert.equal(page.data.scans[1].localPath, '/tmp/label.jpg');
  assert.equal(page.data.can_confirm, true);

  page.previewScanPhoto({
    currentTarget: { dataset: { path: page.data.scans[1].localPath } },
  });
  assert.deepEqual(previews[0], {
    current: '/tmp/label.jpg',
    urls: ['/tmp/label.jpg'],
  });
});

test('outbound list refreshes whenever the task screen returns', () => {
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({ orders: [] }),
    upload: async () => ({}),
  });
  global.wx = {};

  const page = instantiate(loadPage('pages/outbound/index.js'));
  let loads = 0;
  page.loadOrders = async () => {
    loads += 1;
  };

  page.onLoad();
  assert.equal(loads, 0);
  page.onShow();
  assert.equal(loads, 1);
  page.onShow();
  assert.equal(loads, 2);
});

test('receiving reuses the same idempotency key after an unknown network outcome', async () => {
  const requests = [];
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async (options) => {
      requests.push(options);
      if (requests.length === 1) {
        const error = new Error('request:fail timeout');
        error.statusCode = 0;
        error.networkError = true;
        throw error;
      }
      return {
        ticket: { item_name: '船用支架', received_quantity: '2.000' },
        receipt: { location_path_snapshot: 'A 区 / A1' },
      };
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };
  const storage = installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.data.selectedTicket = {
    ticket_id: 'ticket-1',
    declared_quantity: '4.000',
    received_quantity: '0.000',
    expected_pallet_count: 2,
    pallet_count: 0,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];
  page.data.quantity = '2';
  page.data.differenceReason = '少 2 件';

  await page.confirmReceipt();
  assert.equal(page.data.submitUncertain, true);
  assert.ok(storage.size > 0);

  await page.confirmReceipt();
  assert.equal(requests.length, 2);
  assert.equal(
    requests[1].data.idempotency_key,
    requests[0].data.idempotency_key,
  );
  assert.equal(page.data.submitUncertain, false);
});

test('receiving restores an unsent draft after the page is reopened', async () => {
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  const manifestId = 'manifest-1';
  const ticketId = 'ticket-1';
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async ({ path }) => {
      if (path.startsWith('/shipyard/inbound/manifests?')) {
        return {
          manifests: [{
            manifest_id: manifestId,
            manifest_no: 'IN-1',
            status: 'CONFIRMED',
            pending_ticket_count: 1,
          }],
        };
      }
      return {
        manifest: {
          manifest_id: manifestId,
          manifest_no: 'IN-1',
          status: 'CONFIRMED',
        },
        tickets: [{
          ticket_id: ticketId,
          ticket_no: 'T-1',
          status: 'EXPECTED',
          declared_quantity: '4.000',
          received_quantity: '0.000',
          expected_pallet_count: 2,
          pallet_count: 0,
          item_name: '船用支架',
          location_path_snapshot: 'A 区 / A1',
        }],
      };
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.draftScope = `receipt:receiver:1`;
  const workflow = require('../utils/workflow');
  workflow.writeDraft(page.draftScope, {
    manifest_id: manifestId,
    ticket_id: ticketId,
    scans: [{
      suffix: '1-1',
      recognition: { recognition_id: 'recognition-1' },
      photo: { photo_id: 'photo-1' },
    }],
    quantity: '2',
    difference_reason: '少 2 件，余货补发',
    submit_uncertain: false,
  });
  page.pendingDraft = workflow.readDraft(page.draftScope);

  await page.loadManifests();

  assert.equal(page.data.selectedTicket.ticket_id, ticketId);
  assert.equal(page.data.scans.length, 1);
  assert.equal(page.data.quantity, '2');
  assert.equal(page.data.differenceReason, '少 2 件，余货补发');
});

test('starting a new receipt clears a stale successful submission key', () => {
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({}),
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    pageScrollTo: () => {},
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.draftScope = 'receipt:receiver:1';
  page.data.selectedManifest = {
    tickets: [{
      ticket_id: 'ticket-1',
      status: 'PARTIAL',
      declared_quantity: '4.000',
      received_quantity: '2.000',
      expected_pallet_count: 2,
      pallet_count: 1,
    }],
  };
  const workflow = require('../utils/workflow');
  workflow.getOrCreateSubmissionKey(
    'receipt-submit:receiver:ticket-1',
    'receipt',
  );

  page.startTicket({
    currentTarget: { dataset: { id: 'ticket-1' } },
  });

  assert.equal(
    workflow.hasSubmissionKey('receipt-submit:receiver:ticket-1'),
    false,
  );
});

test('receiving cannot switch tickets while a submission is in flight', () => {
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({}),
    upload: async () => ({}),
  });
  const toasts = [];
  global.wx = {
    showToast: (options) => toasts.push(options.title),
    pageScrollTo: () => {},
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.draftScope = 'receipt:receiver:1';
  page.data.busy = true;
  page.data.selectedManifest = {
    tickets: [{
      ticket_id: 'ticket-1',
      status: 'EXPECTED',
      declared_quantity: '4.000',
      received_quantity: '0.000',
      expected_pallet_count: 2,
      pallet_count: 0,
    }],
  };
  const workflow = require('../utils/workflow');
  workflow.getOrCreateSubmissionKey(
    'receipt-submit:receiver:ticket-1',
    'receipt',
  );

  page.startTicket({
    currentTarget: { dataset: { id: 'ticket-1' } },
  });

  assert.equal(page.data.selectedTicket, null);
  assert.match(toasts.at(-1), /正在提交/);
  assert.equal(
    workflow.hasSubmissionKey('receipt-submit:receiver:ticket-1'),
    true,
  );
});

test('receiving blocks refresh and manifest switching while submitting', () => {
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({}),
    upload: async () => ({}),
  });
  let stoppedRefreshes = 0;
  const toasts = [];
  global.wx = {
    stopPullDownRefresh: () => { stoppedRefreshes += 1; },
    showToast: (options) => toasts.push(options.title),
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.busy = true;
  let loads = 0;
  let opens = 0;
  page.loadManifests = async () => { loads += 1; };
  page.openManifest = async () => { opens += 1; };

  page.onPullDownRefresh();
  page.onManifestTap({ currentTarget: { dataset: { id: 'manifest-2' } } });

  assert.equal(stoppedRefreshes, 1);
  assert.equal(loads, 0);
  assert.equal(opens, 0);
  assert.equal(toasts.length, 2);
});

test('outbound restores photographed pallets before confirmation', async () => {
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({
      order: {
        outbound_order_id: 'order-1',
        outbound_order_no: 'OUT-1',
        status: 'PENDING',
      },
      summary: {},
      tasks: [{
        task_id: 'task-1',
        task_no: 'TASK-1',
        status: 'PENDING',
        expected_tag_suffixes: ['1-1', '1-2'],
        expected_pallet_count: 2,
        planned_quantity: '4.000',
        pallets: [],
      }],
    }),
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/outbound/task.js'));
  page.data.session = session;
  page.data.taskId = 'task-1';
  page.data.orderId = 'order-1';
  page.draftScope = 'outbound:outbound:task-1';
  const workflow = require('../utils/workflow');
  workflow.writeDraft(page.draftScope, {
    task_id: 'task-1',
    order_id: 'order-1',
    scans: [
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
    submit_uncertain: false,
  });
  page.pendingDraft = workflow.readDraft(page.draftScope);

  await page.loadTask();

  assert.equal(page.data.scans.length, 2);
  assert.equal(page.data.can_confirm, true);
  assert.equal(page.data.nextSuffix, '');
});

test('loading confirmation reuses its key after an unknown network outcome', async () => {
  const requests = [];
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async (options) => {
      requests.push(options);
      if (requests.length === 1) {
        const error = new Error('request:fail timeout');
        error.statusCode = 0;
        error.networkError = true;
        throw error;
      }
      return {
        order: {
          outbound_order_id: 'order-1',
          outbound_order_no: 'OUT-1',
          status: 'LOADED',
        },
        summary: {},
        tasks: [],
      };
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: (options) => {
      if (options.success && options.title.includes('确认整单装车')) {
        options.success({ confirm: true, content: '沪A12345' });
      }
    },
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/outbound/index.js'));
  page.data.session = session;
  page.data.selectedOrder = {
    order: {
      outbound_order_id: 'order-1',
      outbound_order_no: 'OUT-1',
      status: 'OUTBOUND',
    },
    tasks: [],
  };
  page.loadOrders = async () => {};

  page.confirmLoading();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(requests.length, 1);
  assert.equal(page.data.loadingUncertain, true);

  page.confirmLoading();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(requests.length, 2);
  assert.equal(
    requests[1].data.idempotency_key,
    requests[0].data.idempotency_key,
  );
  assert.equal(page.data.loadingUncertain, false);
});

test('receiving success cannot recreate its draft when the page closes', async () => {
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({
      ticket: { item_name: '船用支架', received_quantity: '2.000' },
      receipt: { location_path_snapshot: 'A 区 / A1' },
    }),
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };
  const storage = installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.draftScope = 'receipt:receiver:1';
  page.data.selectedManifestId = 'manifest-1';
  page.data.selectedTicket = {
    ticket_id: 'ticket-1',
    declared_quantity: '4.000',
    received_quantity: '0.000',
    expected_pallet_count: 2,
    pallet_count: 0,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];
  page.data.quantity = '2';
  page.data.differenceReason = '少 2 件';

  await page.confirmReceipt();
  page.onHide();
  page.onUnload();

  const workflow = require('../utils/workflow');
  assert.equal(workflow.readDraft(page.draftScope), null);
  assert.equal(storage.size, 0);
});

test('receiving conflict clears the old draft and refreshes the task list', async () => {
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => {
      const error = new Error('receipt state changed');
      error.statusCode = 409;
      throw error;
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };
  const storage = installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.draftScope = 'receipt:receiver:1';
  page.data.selectedManifestId = 'manifest-1';
  page.data.selectedTicket = {
    ticket_id: 'ticket-1',
    declared_quantity: '4.000',
    received_quantity: '0.000',
    expected_pallet_count: 2,
    pallet_count: 0,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];
  page.data.quantity = '2';
  page.data.differenceReason = '少 2 件';
  let refreshes = 0;
  page.loadManifests = async () => {
    refreshes += 1;
  };

  await page.confirmReceipt();

  assert.equal(refreshes, 1);
  assert.equal(page.data.submitUncertain, false);
  assert.equal(storage.size, 0);
});

test('outbound success cannot recreate its draft when the page closes', async () => {
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({
      confirmation: {
        quantity: '2.000',
        location_path_snapshot: 'A 区 / A1',
      },
      order: { status: 'OUTBOUND' },
    }),
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
    navigateBack: () => {},
  };
  const storage = installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/outbound/task.js'));
  page.data.session = session;
  page.data.taskId = 'task-1';
  page.data.orderId = 'order-1';
  page.draftScope = 'outbound:outbound:task-1';
  page.data.task = {
    task_id: 'task-1',
    status: 'PENDING',
    expected_tag_suffixes: ['1-1'],
    expected_pallet_count: 1,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];

  await page.confirmOutbound();
  page.onHide();
  page.onUnload();

  const workflow = require('../utils/workflow');
  assert.equal(workflow.readDraft(page.draftScope), null);
  assert.equal(storage.size, 0);
});

test('outbound conflict clears the old draft and refreshes the task', async () => {
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => {
      const error = new Error('outbound state changed');
      error.statusCode = 409;
      throw error;
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };
  const storage = installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/outbound/task.js'));
  page.data.session = session;
  page.data.taskId = 'task-1';
  page.data.orderId = 'order-1';
  page.draftScope = 'outbound:outbound:task-1';
  page.data.task = {
    task_id: 'task-1',
    status: 'PENDING',
    expected_tag_suffixes: ['1-1'],
    expected_pallet_count: 1,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];
  let refreshes = 0;
  page.loadTask = async () => {
    refreshes += 1;
  };

  await page.confirmOutbound();

  assert.equal(refreshes, 1);
  assert.equal(page.data.submitUncertain, false);
  assert.equal(storage.size, 0);
});

test('loading conflict clears its key and refreshes the order list', async () => {
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => {
      const error = new Error('order state changed');
      error.statusCode = 409;
      throw error;
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: (options) => {
      if (options.success && options.title.includes('确认整单装车')) {
        options.success({ confirm: true, content: '' });
      }
    },
  };
  const storage = installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/outbound/index.js'));
  page.data.session = session;
  page.data.selectedOrder = {
    order: {
      outbound_order_id: 'order-1',
      outbound_order_no: 'OUT-1',
      status: 'OUTBOUND',
    },
    tasks: [],
  };
  let refreshes = 0;
  page.loadOrders = async () => {
    refreshes += 1;
  };

  page.confirmLoading();
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.equal(refreshes, 1);
  assert.equal(page.data.loadingUncertain, false);
  assert.equal(storage.size, 0);
});

test('receiving persists an in-flight marker before awaiting the response', async () => {
  let releaseRequest;
  let markStarted;
  const started = new Promise((resolve) => {
    markStarted = resolve;
  });
  const session = {
    user: { username: 'receiver' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => {
      markStarted();
      return new Promise((resolve) => {
        releaseRequest = resolve;
      });
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.draftScope = 'receipt:receiver:1';
  page.data.selectedManifestId = 'manifest-1';
  page.data.selectedTicket = {
    ticket_id: 'ticket-1',
    declared_quantity: '4.000',
    received_quantity: '0.000',
    expected_pallet_count: 2,
    pallet_count: 0,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];
  page.data.quantity = '2';
  page.data.differenceReason = '少 2 件';

  const confirmation = page.confirmReceipt();
  await started;

  const workflow = require('../utils/workflow');
  assert.equal(
    workflow.readDraft(page.draftScope).submission_pending,
    true,
  );

  releaseRequest({
    ticket: { item_name: '船用支架', received_quantity: '2.000' },
    receipt: { location_path_snapshot: 'A 区 / A1' },
  });
  await confirmation;
  assert.equal(workflow.readDraft(page.draftScope), null);
});

test('outbound persists an in-flight marker before awaiting the response', async () => {
  let releaseRequest;
  let markStarted;
  const started = new Promise((resolve) => {
    markStarted = resolve;
  });
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => {
      markStarted();
      return new Promise((resolve) => {
        releaseRequest = resolve;
      });
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
    navigateBack: () => {},
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/outbound/task.js'));
  page.data.session = session;
  page.data.taskId = 'task-1';
  page.data.orderId = 'order-1';
  page.draftScope = 'outbound:outbound:task-1';
  page.data.task = {
    task_id: 'task-1',
    status: 'PENDING',
    expected_tag_suffixes: ['1-1'],
    expected_pallet_count: 1,
  };
  page.data.scans = [{
    suffix: '1-1',
    recognition: { recognition_id: 'recognition-1' },
    photo: { photo_id: 'photo-1' },
  }];

  const confirmation = page.confirmOutbound();
  await started;

  const workflow = require('../utils/workflow');
  assert.equal(
    workflow.readDraft(page.draftScope).submission_pending,
    true,
  );

  releaseRequest({
    confirmation: {
      quantity: '2.000',
      location_path_snapshot: 'A 区 / A1',
    },
    order: { status: 'OUTBOUND' },
  });
  await confirmation;
  assert.equal(workflow.readDraft(page.draftScope), null);
});

test('loading restores the uncertain state from its persisted key', async () => {
  const session = {
    user: { username: 'outbound' },
    warehouseId: 1,
  };
  installMock('utils/session.js', {
    requireSession: () => session,
  });
  installMock('utils/request.js', {
    request: async () => ({
      order: {
        outbound_order_id: 'order-1',
        outbound_order_no: 'OUT-1',
        status: 'OUTBOUND',
      },
      summary: {},
      tasks: [],
    }),
    upload: async () => ({}),
  });
  global.wx = {
    showToast: () => {},
    showModal: () => {},
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/outbound/index.js'));
  page.data.session = session;
  const workflow = require('../utils/workflow');
  workflow.getOrCreateSubmissionKey(
    'loading-submit:outbound:order-1',
    'loading',
  );

  await page.openOrder('order-1');

  assert.equal(page.data.loadingUncertain, true);
});

function splitScan(suffix, binId, binPath) {
  const scan = {
    suffix,
    recognition: { recognition_id: `recognition-${suffix}` },
    photo: { photo_id: `photo-${suffix}` },
  };
  if (binId) {
    scan.bin_id = binId;
    scan.bin_path = binPath;
  }
  return scan;
}

function receivingFixture({
  scans,
  quantity,
  reason,
  ticket,
  bins = [],
  postResult,
  postError,
}) {
  const session = { user: { username: 'receiver' }, warehouseId: 1 };
  const requests = [];
  const modals = [];
  const toasts = [];
  installMock('utils/session.js', { requireSession: () => session });
  installMock('utils/request.js', {
    request: async (options) => {
      requests.push(options);
      if (options.path.startsWith('/shipyard/inbound/receiving-bins')) {
        return { bins };
      }
      if (options.method === 'POST') {
        if (postError) throw postError;
        return {
          ticket: { item_name: '船用支架', received_quantity: '2.000' },
          receipt: {
            location_path_snapshot: 'A 区 / A1',
            received_quantity: '2.000',
          },
          splits: [],
          ...(postResult || {}),
        };
      }
      return { manifests: [], tickets: [] };
    },
    upload: async () => ({}),
  });
  global.wx = {
    showToast: (options) => toasts.push(options),
    showModal: (options) => modals.push(options),
    navigateBack: () => {},
  };
  installMemoryStorage(global.wx);

  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.data.warehouseId = 1;
  page.draftScope = 'receipt:receiver:1';
  page.data.selectedManifestId = 'manifest-1';
  page.data.selectedTicket = {
    ticket_id: 'ticket-1',
    declared_quantity: '4.000',
    received_quantity: '0.000',
    expected_pallet_count: 2,
    pallet_count: 0,
    ...(ticket || {}),
  };
  page.data.scans = scans;
  page.data.quantity = quantity;
  page.data.differenceReason = reason;
  return {
    page, requests, modals, toasts,
  };
}

test('receiving sends no splits key when every pallet stays in its bin', async () => {
  const { page, requests } = receivingFixture({
    scans: [splitScan('1-1')],
    quantity: '2',
    reason: '少 2 件，余货明天补到',
  });

  await page.confirmReceipt();

  assert.equal(requests.length, 1);
  assert.deepEqual(Object.keys(requests[0].data), [
    'idempotency_key',
    'received_quantity',
    'client_device_id',
    'pallets',
    'difference_reason',
  ]);
});

test('receiving merges pallets moved to the same bin into one split group', async () => {
  const { page, requests } = receivingFixture({
    scans: [
      splitScan('1-1', 7, 'B 区 / B1'),
      splitScan('1-2', 7, 'B 区 / B1'),
    ],
    quantity: '2',
    reason: 'B 区放不下',
  });

  await page.confirmReceipt();

  assert.deepEqual(requests[0].data.splits, [{
    bin_id: 7,
    tag_suffixes: ['1-1', '1-2'],
    reason: 'B 区放不下',
  }]);
});

test('receiving sends one split group per target bin', async () => {
  const { page, requests } = receivingFixture({
    scans: [
      splitScan('1-1', 7, 'B 区 / B1'),
      splitScan('1-2', 9, 'C 区 / C1'),
    ],
    quantity: '2',
    reason: '两个库位各放一托',
  });

  await page.confirmReceipt();

  assert.deepEqual(requests[0].data.splits, [
    { bin_id: 7, tag_suffixes: ['1-1'], reason: '两个库位各放一托' },
    { bin_id: 9, tag_suffixes: ['1-2'], reason: '两个库位各放一托' },
  ]);
});

test('receiving blocks a split without a reason before touching the API', async () => {
  const { page, requests, modals } = receivingFixture({
    scans: [splitScan('1-1', 7, 'B 区 / B1')],
    quantity: '4',
    reason: '',
    ticket: { declared_quantity: '4.000', expected_pallet_count: 1 },
  });

  await page.confirmReceipt();

  assert.equal(requests.length, 0);
  assert.equal(modals.length, 1);
  assert.match(modals[0].content, /差异原因/);
});

test('receiving refuses more than five target bins', async () => {
  const scans = ['1-1', '1-2', '1-3', '1-4', '1-5', '1-6'].map(
    (suffix, index) => splitScan(suffix, index + 1, `库位 ${index + 1}`),
  );
  const { page, requests, modals } = receivingFixture({
    scans,
    quantity: '6',
    reason: '六个库位',
    ticket: { declared_quantity: '6.000', expected_pallet_count: 6 },
  });

  await page.confirmReceipt();

  assert.equal(requests.length, 0);
  assert.match(modals[0].content, /一次最多拆 5 个库位，请分批收货/);
});

test('receiving success text counts the pallets moved to other bins', async () => {
  const { page, modals } = receivingFixture({
    scans: [splitScan('1-1', 7, 'B 区 / B1')],
    quantity: '2',
    reason: 'B 区放不下',
    postResult: {
      splits: [{ quantity: '1.000', bin_code: 'B1' }],
    },
  });

  await page.confirmReceipt();

  assert.equal(modals[0].title, '收货已完成');
  assert.match(modals[0].content, /本次共收 3 件，其中拆到别处 1 件（1 个库位）/);
});

test('receiving explains an emptied source ticket in its own words', async () => {
  const error = new Error('本次实收全部被拆走，原票必须保留本次收货数量');
  error.statusCode = 422;
  error.code = 'ticket_split_would_empty_source';
  const { page, modals } = receivingFixture({
    scans: [splitScan('1-1', 7, 'B 区 / B1')],
    quantity: '2',
    reason: 'B 区放不下',
    postError: error,
  });

  await page.confirmReceipt();

  assert.equal(modals[0].title, '拆票未通过');
  assert.equal(modals[0].content, '原票不能全部拆走，请留至少 1 件/1 托');
  const workflow = require('../utils/workflow');
  assert.equal(
    workflow.readDraft(page.draftScope).split_targets[0].bin_id,
    7,
  );
});

test('receiving never shows backend split validation text', async () => {
  const error = new Error('拆票目标库位不存在或不属于当前仓库');
  error.statusCode = 422;
  error.code = 'pallet_validation_failed';
  const { page, modals } = receivingFixture({
    scans: [splitScan('1-1', 7, 'B 区 / B1')],
    quantity: '2',
    reason: 'B 区放不下',
    postError: error,
  });

  await page.confirmReceipt();

  assert.equal(modals[0].content, '拆票信息有误，请检查勾选的托盘与库位');
  assert.doesNotMatch(modals[0].content, /不属于当前仓库/);
});

test('receiving picks a target bin from the inbound receiving bins', async () => {
  const { page, requests } = receivingFixture({
    scans: [splitScan('1-1')],
    quantity: '2',
    reason: '少 2 件',
    bins: [
      {
        bin_id: 7,
        bin_code: 'B1',
        zone_code: 'B 区',
        location_path: 'B 区 / B1',
      },
      {
        bin_id: 9,
        bin_code: 'C1',
        zone_code: 'C 区',
        location_path: 'C 区 / C1',
      },
    ],
  });

  await page.openBinPicker({ currentTarget: { dataset: { suffix: '1-1' } } });

  assert.equal(
    requests[0].path,
    '/shipyard/inbound/receiving-bins?warehouse_id=1',
  );
  assert.deepEqual(page.data.bins.map((item) => item.bin_id), [7, 9]);

  page.chooseBin({ currentTarget: { dataset: { bin: 7 } } });

  assert.equal(page.data.scans[0].bin_id, 7);
  assert.equal(page.data.scans[0].bin_path, 'B 区 / B1');
  assert.equal(page.data.binPickerVisible, false);

  const workflow = require('../utils/workflow');
  assert.deepEqual(workflow.readDraft(page.draftScope).split_targets, [{
    suffix: '1-1',
    bin_id: 7,
    bin_path: 'B 区 / B1',
  }]);

  page.clearBinTarget({ currentTarget: { dataset: { suffix: '1-1' } } });

  assert.equal('bin_id' in page.data.scans[0], false);
  assert.equal(workflow.readDraft(page.draftScope).split_targets.length, 0);
});

test('receiving restores split targets with the rest of its draft', async () => {
  const { page } = receivingFixture({
    scans: [],
    quantity: '2',
    reason: 'B 区放不下',
    ticket: { status: 'EXPECTED' },
  });
  const workflow = require('../utils/workflow');
  workflow.writeDraft('receipt:receiver:1', {
    manifest_id: 'manifest-1',
    ticket_id: 'ticket-1',
    scans: [splitScan('1-1')],
    split_targets: [{ suffix: '1-1', bin_id: 7, bin_path: 'B 区 / B1' }],
    quantity: '2',
    difference_reason: 'B 区放不下',
    submit_uncertain: false,
    submission_pending: false,
  });
  page.openManifest = async () => {
    page.data.selectedManifest = {
      tickets: [page.data.selectedTicket],
    };
    return true;
  };

  await page.restoreDraft(workflow.readDraft('receipt:receiver:1'));

  assert.equal(page.data.scans[0].bin_id, 7);
  assert.equal(page.data.scans[0].bin_path, 'B 区 / B1');
});
