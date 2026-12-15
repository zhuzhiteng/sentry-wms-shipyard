const test = require('node:test');
const assert = require('node:assert/strict');

const {
  installMemoryStorage,
  installMock,
  instantiate,
  loadPage,
} = require('./page-harness');

const HANDOVER_PATH = '/shipyard/outbound/orders/order-load/handovers';

function loadedDetail(overrides = {}) {
  return {
    order: {
      outbound_order_id: 'order-load',
      outbound_order_no: 'OUT-LOAD',
      status: 'LOADED',
      loading: {
        loaded_by: '张班长',
        loaded_at: '2026-12-14T15:00:00+08:00',
      },
    },
    summary: { task_count: 1, pending_task_count: 0, shortage_line_count: 0 },
    tasks: [],
    handovers: [],
    ...overrides,
  };
}

function handoverRecord(overrides = {}) {
  return {
    handover_id: 'handover-1',
    received_by: '张三',
    received_at: '2026-12-14T15:20:00+08:00',
    note: '车牌 鲁B-12345',
    photo: null,
    created_by: 'outbound',
    created_at: '2026-12-14T15:21:00+08:00',
    ...overrides,
  };
}

function setup({
  role = 'SHIPYARD_MANAGER',
  details = null,
  post = null,
  uploadResult = null,
} = {}) {
  const state = {
    toasts: [],
    previews: [],
    modals: [],
    requests: [],
    uploads: [],
    downloads: [],
    detailReads: 0,
    listReads: 0,
    mediaCalls: 0,
  };
  const session = { user: { username: 'outbound', role }, warehouseId: 1, token: 't' };
  const wxMock = {
    showToast: (options) => state.toasts.push(options.title),
    showModal: (options) => state.modals.push(options),
    previewImage: (options) => state.previews.push(options),
    downloadFile: (options) => {
      state.downloads.push(options);
      if (typeof options.success === 'function') {
        options.success({ statusCode: 200, tempFilePath: '/tmp/handover.jpg' });
      }
    },
    chooseMedia: async () => {
      state.mediaCalls += 1;
      return { tempFiles: [{ tempFilePath: '/tmp/receipt.jpg' }] };
    },
  };
  installMemoryStorage(wxMock);
  global.wx = wxMock;
  installMock('utils/session.js', {
    requireSession: () => session,
    getApiBase: () => 'https://api.test',
  });
  installMock('utils/request.js', {
    request: async (options) => {
      state.requests.push(options);
      if (options.path.includes('/outbound/mobile/orders/')) {
        state.detailReads += 1;
        if (typeof details === 'function') return details(state.detailReads);
        return details || loadedDetail();
      }
      if (options.path.includes('/outbound/mobile/orders?')) {
        state.listReads += 1;
        return { orders: [] };
      }
      if (post) return post(options);
      return {};
    },
    upload: async (options) => {
      state.uploads.push(options);
      return uploadResult || {};
    },
  });
  const page = instantiate(loadPage('pages/outbound/index.js'));
  page.data.session = session;
  page.data.warehouseId = 1;
  return { page, state };
}

async function settle() {
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
}

function handoverRequests(state) {
  return state.requests.filter((options) => options.path === HANDOVER_PATH);
}

function decodeBody(options) {
  return Buffer.from(options.data).toString('utf8');
}

test('a sign-off entry only appears for a LOADED order', async () => {
  const { page } = setup({ details: loadedDetail() });
  await page.openOrder('order-load');
  assert.equal(page.data.canHandover, true);

  const outbound = setup({
    details: loadedDetail({
      order: { outbound_order_id: 'order-load', status: 'OUTBOUND', loading: null },
    }),
  });
  await outbound.page.openOrder('order-load');
  assert.equal(outbound.page.data.canHandover, false);
});

test('receiver and admin roles do not see the sign-off entry', async () => {
  const { page } = setup({ role: 'RECEIVER' });
  await page.openOrder('order-load');
  assert.equal(page.data.canHandover, false);
});

test('outbound role can open the sign-off sheet and fields start empty', async () => {
  const { page } = setup({ role: 'OUTBOUND' });
  await page.openOrder('order-load');
  page.data.handoverReceivedBy = '旧值';
  page.openHandover();
  assert.equal(page.data.handoverVisible, true);
  assert.equal(page.data.handoverReceivedBy, '');
  assert.equal(page.data.handoverPhotoPath, '');
});

test('an empty receiver name is blocked before any request', async () => {
  const { page, state } = setup();
  await page.openOrder('order-load');
  page.openHandover();
  page.data.handoverReceivedBy = '   ';

  await page.submitHandover();

  assert.equal(state.requests.filter((o) => o.path === HANDOVER_PATH).length, 0);
  assert.equal(state.uploads.length, 0);
  assert.equal(page.data.handoverError, '请填写签收人姓名');
  assert.equal(page.data.handoverVisible, true);
});

test('a photo is optional: the photo-less branch posts multipart without a file part', async () => {
  const { page, state } = setup();
  await page.openOrder('order-load');
  page.openHandover();
  page.data.handoverReceivedBy = ' 张三 ';
  page.data.handoverNote = '  车牌 鲁B-12345  ';

  await page.submitHandover();

  const [posted] = handoverRequests(state);
  assert.ok(posted, 'handover request');
  assert.match(
    posted.header['content-type'],
    /^multipart\/form-data; boundary=wxhandover/,
  );
  const body = decodeBody(posted);
  assert.match(posted.header['content-type'], new RegExp(body.split('\r\n')[0].slice(2)));
  assert.ok(body.includes('name="received_by"'));
  assert.ok(body.includes('\r\n\r\n张三\r\n'));
  assert.ok(body.includes('name="note"'));
  assert.ok(body.includes('车牌 鲁B-12345'));
  assert.equal(body.includes('name="file"'), false);
  assert.equal(body.includes('received_at'), false);
  assert.equal(state.uploads.length, 0);
  assert.equal(posted.method, 'POST');
});

test('a chosen photo goes through wx.uploadFile with the same two fields', async () => {
  const { page, state } = setup();
  await page.openOrder('order-load');
  page.openHandover();
  page.data.handoverReceivedBy = '张三';
  page.data.handoverNote = '回单已盖章';
  await page.chooseHandoverPhoto();
  assert.equal(page.data.handoverPhotoPath, '/tmp/receipt.jpg');

  await page.submitHandover();

  assert.equal(handoverRequests(state).length, 0);
  assert.equal(state.uploads.length, 1);
  assert.equal(state.uploads[0].path, HANDOVER_PATH);
  assert.equal(state.uploads[0].filePath, '/tmp/receipt.jpg');
  assert.deepEqual(state.uploads[0].formData, {
    received_by: '张三',
    note: '回单已盖章',
  });
});

test('a second tap while submitting does not send another handover', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const { page, state } = setup({ post: async () => gate });
  await page.openOrder('order-load');
  page.openHandover();
  page.data.handoverReceivedBy = '张三';

  const first = page.submitHandover();
  await settle();
  await page.submitHandover();
  release({});
  await first;

  assert.equal(handoverRequests(state).length, 1);
});

test('success closes the sheet, refreshes the order and shows the signed line', async () => {
  const { page, state } = setup({
    details: (read) => (read === 1
      ? loadedDetail()
      : loadedDetail({ handovers: [handoverRecord()] })),
  });
  await page.openOrder('order-load');
  page.openHandover();
  page.data.handoverReceivedBy = '张三';

  await page.submitHandover();
  await settle();

  assert.equal(page.data.handoverVisible, false);
  assert.equal(page.data.handoverReceivedBy, '');
  assert.ok(state.detailReads >= 2, 'detail refreshed');
  assert.ok(state.listReads >= 1, 'order list refreshed');
  assert.ok(state.toasts.includes('已登记签收'));
  assert.equal(page.data.latestHandoverText, '已签收：张三 · 12-14 15:20');
});

test('a 409 keeps the sheet open with a local message', async () => {
  const { page, state } = setup({
    post: async () => {
      const error = new Error('backend says outbound_order_state_conflict');
      error.statusCode = 409;
      throw error;
    },
  });
  await page.openOrder('order-load');
  page.openHandover();
  page.data.handoverReceivedBy = '张三';

  await page.submitHandover();

  assert.equal(handoverRequests(state).length, 1);
  assert.equal(page.data.handoverError, '单据未装车，刷新后重试');
  assert.equal(page.data.handoverVisible, true);
  assert.equal(page.data.handoverBusy, false);
});

test('a 415 splits the two backend photo messages', async () => {
  const resolution = setup({
    post: async () => {
      const error = new Error('照片分辨率过大（12000×9000），请压缩后重试');
      error.statusCode = 415;
      throw error;
    },
  });
  await resolution.page.openOrder('order-load');
  resolution.page.openHandover();
  resolution.page.data.handoverReceivedBy = '张三';
  await resolution.page.submitHandover();
  assert.equal(
    resolution.page.data.handoverError,
    '回单照片分辨率过大，请压缩后重拍',
  );

  const undecodable = setup({
    post: async () => {
      const error = new Error('照片无法解析，请重新拍摄或换一张');
      error.statusCode = 415;
      throw error;
    },
  });
  await undecodable.page.openOrder('order-load');
  undecodable.page.openHandover();
  undecodable.page.data.handoverReceivedBy = '张三';
  await undecodable.page.submitHandover();
  assert.equal(
    undecodable.page.data.handoverError,
    '回单照片无法解析，请重拍或换一张',
  );
});

test('403 and a broken network each get a local message', async () => {
  const forbidden = setup({
    post: async () => {
      const error = new Error('backend says role_forbidden');
      error.statusCode = 403;
      throw error;
    },
  });
  await forbidden.page.openOrder('order-load');
  forbidden.page.openHandover();
  forbidden.page.data.handoverReceivedBy = '张三';
  await forbidden.page.submitHandover();
  assert.equal(
    forbidden.page.data.handoverError,
    '当前账号没有签收权限，请联系主管',
  );

  const offline = setup({
    post: async () => {
      const error = new Error('request:fail timeout');
      error.statusCode = 0;
      throw error;
    },
  });
  await offline.page.openOrder('order-load');
  offline.page.openHandover();
  offline.page.data.handoverReceivedBy = '张三';
  await offline.page.submitHandover();
  assert.equal(
    offline.page.data.handoverError,
    '网络连接失败，请检查网络后重试',
  );
});

test('timestamps render in Beijing time even when the process runs in another zone', async () => {
  const { page } = setup({
    details: loadedDetail({
      tasks: [{
        task_id: 'task-1',
        status: 'OUTBOUND',
        confirmation: { outbound_by: '李四', outbound_at: '2026-12-14T06:05:00Z' },
      }],
      handovers: [handoverRecord({ received_at: '2026-12-14T07:20:00Z' })],
    }),
  });
  await page.openOrder('order-load');
  await settle();

  assert.equal(page.data.selectedOrder.tasks[0].outbound_at_text, '12-14 14:05');
  assert.equal(page.data.selectedOrder.handovers[0].time_text, '12-14 15:20');
  assert.equal(page.data.latestHandoverText, '已签收：张三 · 12-14 15:20');
  assert.equal(page.data.selectedOrder.order.loading.loaded_at_text, '12-14 15:00');
});

test('records list the sign-off and an authenticated photo download can be previewed', async () => {
  const { page, state } = setup({
    details: loadedDetail({
      handovers: [
        handoverRecord({
          photo: { photo_id: 'photo-h1', file_name: 'receipt.jpg' },
        }),
      ],
    }),
  });
  await page.openOrder('order-load');
  await settle();

  assert.equal(state.downloads.length, 1);
  assert.equal(
    state.downloads[0].url,
    'https://api.test/shipyard/outbound/photos/photo-h1',
  );
  assert.equal(state.downloads[0].header.Authorization, 'Bearer t');
  assert.equal(page.data.latestHandoverText, '已签收：张三 · 12-14 15:20');
  assert.equal(page.data.selectedOrder.order.loading.loaded_at_text, '12-14 15:00');
  assert.equal(page.data.selectedOrder.handovers[0].local_path, '/tmp/handover.jpg');

  page.previewHandoverPhoto({ currentTarget: { dataset: { id: 'handover-1' } } });
  assert.deepEqual(state.previews[0], {
    current: '/tmp/handover.jpg',
    urls: ['/tmp/handover.jpg'],
  });
});
