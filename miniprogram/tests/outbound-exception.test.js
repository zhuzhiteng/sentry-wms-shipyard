const test = require('node:test');
const assert = require('node:assert/strict');

const {
  installMemoryStorage,
  installMock,
  instantiate,
  loadPage,
} = require('./page-harness');
const { buildOutboundConfirmation } = require('../utils/payload');
const { readDraft } = require('../utils/workflow');

function sessionOf(role = 'SHIPYARD_MANAGER') {
  return { user: { username: 'manager', role }, warehouseId: 1, token: 't' };
}

function makeTask(overrides = {}) {
  return {
    task_id: 'task-1',
    status: 'PENDING',
    expected_tag_suffixes: ['1-1', '1-2', '1-3', '1-4'],
    expected_pallet_count: 4,
    planned_quantity: '4.000',
    ...overrides,
  };
}

function scanOf(suffix) {
  return {
    suffix,
    recognition: { recognition_id: `rec-${suffix}` },
    photo: { photo_id: `photo-${suffix}` },
  };
}

function exceptionOf(suffix, ready = true) {
  const photos = {
    PALLET: { photo_id: `${suffix}-physical`, localPath: `/tmp/${suffix}-1.jpg` },
    AREA: { photo_id: `${suffix}-area`, localPath: `/tmp/${suffix}-2.jpg` },
    EXCEPTION: { photo_id: `${suffix}-note`, localPath: `/tmp/${suffix}-3.jpg` },
  };
  return {
    suffix,
    reason: '吊牌破损',
    photos,
    photo_count: ready ? 3 : 1,
    ready,
  };
}

function setup({ role = 'SHIPYARD_MANAGER', request, upload } = {}) {
  const state = {
    toasts: [],
    modals: [],
    previews: [],
    choices: [],
    uploads: [],
    requests: [],
    mediaCalls: 0,
    reason: '吊牌破损',
    confirmModal: true,
    navigatedBack: false,
  };
  const wxMock = {
    showToast: (options) => state.toasts.push(options.title),
    showModal: (options) => {
      state.modals.push(options);
      if (typeof options.success !== 'function') return;
      if (options.editable) {
        options.success({
          confirm: state.confirmModal,
          content: state.reason,
        });
      } else {
        options.success({ confirm: true, cancel: false });
      }
    },
    previewImage: (options) => state.previews.push(options),
    showActionSheet: () => {},
    navigateBack: () => { state.navigatedBack = true; },
    redirectTo: () => {},
    chooseMedia: async () => {
      state.mediaCalls += 1;
      return {
        tempFiles: [{
          tempFilePath: state.choices.shift() || `/tmp/shot-${state.mediaCalls}.jpg`,
        }],
      };
    },
  };
  installMemoryStorage(wxMock);
  global.wx = wxMock;
  installMock('utils/session.js', {
    requireSession: () => sessionOf(role),
  });
  installMock('utils/request.js', {
    request: async (options) => {
      state.requests.push(options);
      return request ? request(options) : {};
    },
    upload: async (options) => {
      state.uploads.push(options);
      if (upload) return upload(options, state.uploads.length);
      return {
        photo: {
          photo_id: `photo-${options.formData.photo_kind}`,
          photo_kind: options.formData.photo_kind,
          tag_suffix: options.formData.tag_suffix,
        },
      };
    },
  });
  const page = instantiate(loadPage('pages/outbound/task.js'));
  page.data.session = sessionOf(role);
  return { page, state };
}

async function settle() {
  await new Promise((resolve) => setImmediate(resolve));
  await new Promise((resolve) => setImmediate(resolve));
}

test('the confirmation body carries the five exception keys verbatim', () => {
  const body = buildOutboundConfirmation('key-1', [], 'WX-1', [
    exceptionOf('1-4'),
  ]);

  assert.deepEqual(body.exceptions, [{
    tag_suffix: '1-4',
    reason: '吊牌破损',
    physical_photo_id: '1-4-physical',
    area_photo_id: '1-4-area',
    note_photo_id: '1-4-note',
  }]);
  assert.deepEqual(
    Object.keys(body.exceptions[0]),
    [
      'tag_suffix',
      'reason',
      'physical_photo_id',
      'area_photo_id',
      'note_photo_id',
    ],
  );
  assert.equal(body.pallets.length, 0);
});

test('a three-argument confirmation keeps the pre-B50 body byte for byte', () => {
  const body = buildOutboundConfirmation(
    'key-1',
    [scanOf('1-1')],
    'WX-1',
  );
  assert.equal(
    JSON.stringify(body),
    '{"idempotency_key":"key-1","client_device_id":"WX-1","pallets":['
      + '{"tag_suffix":"1-1","label_recognition_id":"rec-1-1",'
      + '"photo_id":"photo-1-1"}]}',
  );
  assert.equal('exceptions' in body, false);
  assert.equal(
    'exceptions' in buildOutboundConfirmation('key-1', [], 'WX-1', []),
    false,
  );
});

test('three scanned pallets plus one exception release form a complete ticket', async () => {
  const { page, state } = setup({
    request: async () => ({
      confirmation: { quantity: 4, location_path_snapshot: 'A 区 / A1' },
      order: { status: 'OUTBOUND' },
      exception_count: 1,
    }),
  });
  page.data.task = makeTask();
  page.data.scans = ['1-1', '1-2', '1-3'].map(scanOf);
  page.data.exceptions = [exceptionOf('1-4')];

  await page.confirmOutbound();

  assert.equal(state.requests.length, 1);
  const body = state.requests[0].data;
  assert.equal(body.pallets.length, 3);
  assert.deepEqual(body.exceptions, [{
    tag_suffix: '1-4',
    reason: '吊牌破损',
    physical_photo_id: '1-4-physical',
    area_photo_id: '1-4-area',
    note_photo_id: '1-4-note',
  }]);
  const modal = state.modals[state.modals.length - 1];
  assert.equal(modal.title, '整票出库完成');
  assert.match(modal.content, /异常放行 1 托/);
});

test('a missing pallet still blocks the ticket and unfinished releases are named', async () => {
  const { page, state } = setup();
  page.data.task = makeTask();
  page.data.scans = ['1-1', '1-2', '1-3'].map(scanOf);
  page.data.exceptions = [];

  await page.confirmOutbound();

  assert.equal(state.requests.length, 0);
  assert.equal(state.toasts.pop(), '整票未齐套，还缺 1 托');

  page.data.exceptions = [exceptionOf('1-4', false)];
  await page.confirmOutbound();

  assert.equal(state.requests.length, 0);
  assert.equal(
    state.toasts.pop(),
    '整票未齐套，还缺 1 托，其中 1 托待异常放行',
  );
});

test('only a manager sees the exception entry on the task screen', async () => {
  const { page: outsider } = setup({
    role: 'OUTBOUND',
    request: async () => ({ tasks: [makeTask()] }),
  });
  outsider.onLoad({ taskId: 'task-1', orderId: 'order-1' });
  await settle();

  assert.equal(outsider.data.canReportException, false);
  assert.equal(outsider.data.pending_suffixes.length, 4);
  assert.equal(outsider.data.ready_exceptions.length, 0);

  const { page: manager } = setup({
    role: 'SHIPYARD_MANAGER',
    request: async () => ({ tasks: [makeTask()] }),
  });
  manager.onLoad({ taskId: 'task-1', orderId: 'order-1' });
  await settle();

  assert.equal(manager.data.canReportException, true);
  assert.deepEqual(
    manager.data.pending_suffixes,
    ['1-1', '1-2', '1-3', '1-4'],
  );
});

test('a non-manager can never start a release even by calling the handler', async () => {
  const { page, state } = setup({ role: 'OUTBOUND' });
  page.data.task = makeTask();

  await page.startException({
    currentTarget: { dataset: { suffix: '1-3' } },
  });

  assert.equal(state.modals.length, 0);
  assert.equal(state.uploads.length, 0);
  assert.equal(state.toasts.pop(), '只有主管可以异常放行');
});

test('an empty or over-long reason sends nothing to the API', async () => {
  const { page, state } = setup();
  page.data.task = makeTask();

  state.reason = '   ';
  await page.startException({ currentTarget: { dataset: { suffix: '1-3' } } });

  assert.equal(state.uploads.length, 0);
  assert.equal(state.mediaCalls, 0);
  assert.equal(page.data.exceptions.length, 0);
  assert.equal(state.toasts.pop(), '请填写 1–500 字的异常原因');

  state.reason = 'x'.repeat(501);
  await page.startException({ currentTarget: { dataset: { suffix: '1-3' } } });

  assert.equal(state.uploads.length, 0);
  assert.equal(page.data.exceptions.length, 0);
});

test('the three photos are captured physical, area, note and carry the suffix', async () => {
  const { page, state } = setup();
  page.data.task = makeTask();
  state.choices.push('/tmp/physical.jpg', '/tmp/area.jpg', '/tmp/note.jpg');

  await page.startException({
    currentTarget: { dataset: { suffix: '1-4' } },
  });

  assert.equal(state.uploads.length, 3);
  assert.deepEqual(
    state.uploads.map((item) => item.formData.photo_kind),
    ['PALLET', 'AREA', 'EXCEPTION'],
  );
  assert.deepEqual(
    state.uploads.map((item) => item.formData.tag_suffix),
    ['1-4', '1-4', '1-4'],
  );
  assert.deepEqual(
    state.uploads.map((item) => item.path),
    [
      '/shipyard/outbound/tasks/task-1/exception-photos',
      '/shipyard/outbound/tasks/task-1/exception-photos',
      '/shipyard/outbound/tasks/task-1/exception-photos',
    ],
  );
  assert.deepEqual(
    state.uploads.map((item) => item.filePath),
    ['/tmp/physical.jpg', '/tmp/area.jpg', '/tmp/note.jpg'],
  );
  const record = page.data.exceptions.find((item) => item.suffix === '1-4');
  assert.equal(record.ready, true);
  assert.equal(record.photo_count, 3);
  assert.equal(page.data.can_confirm, false);
  assert.deepEqual(page.data.pending_suffixes, ['1-1', '1-2', '1-3']);

  const body = buildOutboundConfirmation('key', [], 'WX', [record]);
  assert.equal(body.exceptions[0].physical_photo_id, 'photo-PALLET');
  assert.equal(body.exceptions[0].area_photo_id, 'photo-AREA');
  assert.equal(body.exceptions[0].note_photo_id, 'photo-EXCEPTION');
});

test('a failed upload keeps the finished photos and retries only the rest', async () => {
  const { page, state } = setup({
    upload: async (options, index) => {
      if (index === 2) {
        const error = new Error('上传失败');
        error.statusCode = 0;
        error.networkError = true;
        throw error;
      }
      return { photo: { photo_id: `photo-${options.formData.photo_kind}` } };
    },
  });
  page.data.task = makeTask();

  await page.startException({ currentTarget: { dataset: { suffix: '1-4' } } });

  assert.equal(state.uploads.length, 2);
  assert.equal(state.toasts.pop(), '网络中断，照片未上传，请重试');
  assert.equal(page.data.exceptions.length, 1);
  assert.equal(page.data.exceptions[0].ready, false);
  assert.equal(page.data.exceptions[0].photo_count, 1);
  assert.equal(page.data.can_confirm, false);

  await page.startException({ currentTarget: { dataset: { suffix: '1-4' } } });

  assert.equal(state.modals.length, 1, 'the reason is asked only once');
  assert.equal(state.uploads.length, 4);
  assert.deepEqual(
    state.uploads.map((item) => item.formData.photo_kind),
    ['PALLET', 'AREA', 'AREA', 'EXCEPTION'],
  );
  assert.equal(page.data.exceptions.length, 1);
  assert.equal(page.data.exceptions[0].ready, true);
  assert.deepEqual(page.data.pending_suffixes, ['1-1', '1-2', '1-3']);
});

test('cancelling the camera keeps the reason and the photos already uploaded', async () => {
  let cancelled = false;
  const { page, state } = setup({
    upload: async (options) => {
      if (options.formData.photo_kind === 'AREA' && !cancelled) {
        cancelled = true;
        const error = new Error('cancel');
        error.errMsg = 'chooseMedia:fail cancel';
        throw error;
      }
      return { photo: { photo_id: `photo-${options.formData.photo_kind}` } };
    },
  });
  page.data.task = makeTask();
  state.choices.push('/tmp/physical.jpg');

  await page.startException({ currentTarget: { dataset: { suffix: '1-4' } } });

  const record = page.data.exceptions.find((item) => item.suffix === '1-4');
  assert.equal(record.reason, '吊牌破损');
  assert.equal(record.photo_count, 1);
  assert.equal(record.ready, false);
  assert.equal(page.data.resumable_exceptions.length, 1);
  assert.deepEqual(page.data.pending_suffixes, ['1-1', '1-2', '1-3']);
  assert.equal(page.data.can_confirm, false);

  await page.startException({ currentTarget: { dataset: { suffix: '1-4' } } });
  assert.equal(page.data.exceptions[0].ready, true);
});

test('revoking a release returns the pallet to the unreleased list', async () => {
  const { page, state } = setup();
  page.data.task = makeTask();
  page.data.scans = ['1-1', '1-2', '1-3'].map(scanOf);
  page.data.exceptions = [exceptionOf('1-4')];
  Object.assign(page.data, {
    can_confirm: true,
    done_count: 4,
    pending_suffixes: [],
    ready_exceptions: [exceptionOf('1-4')],
  });

  page.removeException({ currentTarget: { dataset: { suffix: '1-4' } } });

  assert.equal(page.data.exceptions.length, 0);
  assert.equal(page.data.can_confirm, false);
  assert.deepEqual(page.data.pending_suffixes, ['1-4']);
  assert.equal(page.data.done_count, 3);
  assert.deepEqual(state.toasts.pop(), '托盘 1-4 已撤销异常放行');
});

test('confirmation failures use local wording instead of backend text', async () => {
  const cases = [
    [403, 'exception_role_forbidden', '只有主管可以异常放行'],
    [400, 'exception_evidence_invalid', '异常证据不完整，请补齐三张照片'],
    [400, 'outbound_evidence_required', '这一票还没有出库证据，请先拍吊牌或补异常照片'],
    [422, 'outbound_validation_failed', '整票托盘未齐套'],
  ];
  for (const [statusCode, code, expected] of cases) {
    const { page, state } = setup({
      request: async () => {
        const error = new Error('backend raw text');
        error.statusCode = statusCode;
        error.code = code;
        throw error;
      },
    });
    page.data.task = makeTask();
    page.data.scans = ['1-1', '1-2', '1-3'].map(scanOf);
    page.data.exceptions = [exceptionOf('1-4')];

    await page.confirmOutbound();

    assert.equal(state.toasts.pop(), expected, `${code} local text`);
  }
});

test('a half-finished release is restored from the draft when the screen reopens', async () => {
  const { page } = setup({ request: async () => ({ tasks: [makeTask()] }) });
  page.draftScope = 'outbound:manager:task-1';
  page.data.taskId = 'task-1';
  page.data.orderId = 'order-1';
  page.data.task = makeTask();
  page.data.scans = [scanOf('1-1')];
  page.data.exceptions = [exceptionOf('1-4', false)];
  page.persistDraft();

  const draft = readDraft(page.draftScope);
  assert.equal(draft.exceptions.length, 1);

  page.data = { ...page.data, task: null };
  page.pendingDraft = draft;
  await page.loadTask();

  assert.equal(page.data.exceptions.length, 1);
  assert.equal(page.data.exceptions[0].suffix, '1-4');
  assert.equal(page.data.exceptions[0].photo_count, 1);
  assert.equal(page.data.resumable_exceptions.length, 1);
  assert.equal(page.data.can_confirm, false);
  assert.equal(page.data.nextSuffix, '1-2');
});
