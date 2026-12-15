const test = require('node:test');
const assert = require('node:assert/strict');
const {
  installMemoryStorage,
  installMock,
  instantiate,
  loadPage,
} = require('./page-harness');

const SUMMARY_PATH = '/shipyard/inbound/summary?warehouse_id=1';

function makePage(handler) {
  const session = { user: { username: 'receiver' }, warehouseId: 1 };
  installMock('utils/session.js', { requireSession: () => session });
  const calls = [];
  installMock('utils/request.js', {
    request: async (options) => {
      calls.push(options);
      return handler(options, calls);
    },
    upload: async () => ({}),
  });
  const toasts = [];
  const modals = [];
  global.wx = {
    showModal: (options) => modals.push(options),
    showToast: (options) => toasts.push(options),
    stopPullDownRefresh: () => {},
  };
  installMemoryStorage(global.wx);
  const page = instantiate(loadPage('pages/receive/index.js'));
  page.data.session = session;
  page.data.warehouseId = 1;
  return { page, calls, toasts, modals, session };
}

function summaryPayload(overrides = {}) {
  return {
    as_of: '2026-12-11',
    pending_ticket_count: 2,
    pending_quantity: '3.000',
    partial_line_count: 1,
    overdue_ticket_count: 0,
    ...overrides,
  };
}

function ticketPayload(overrides = {}) {
  return {
    ticket_id: 'ticket-1',
    ticket_no: 'T-1',
    item_name: '船用支架',
    item_spec: '80x80',
    declared_quantity: '4.000',
    received_quantity: '2.000',
    short_quantity: '2.000',
    status: 'PARTIAL',
    shortage_status: 'PENDING_REPORT',
    location_path_snapshot: 'A 区 / A1',
    expected_pallet_count: 2,
    ...overrides,
  };
}

function manifestPayload(tickets) {
  return {
    manifest: { manifest_id: 'manifest-1', manifest_no: 'IN-1' },
    tickets,
  };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

test('receiving shows the four inbound summary figures', async () => {
  const { page, calls } = makePage(async () => summaryPayload());

  await page.loadSummary();

  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, SUMMARY_PATH);
  assert.deepEqual(page.data.summary, {
    as_of: '2026-12-11',
    pending_ticket_count: '2',
    pending_quantity: '3',
    partial_line_count: '1',
    overdue_ticket_count: '0',
    overdue: false,
  });
  assert.equal(page.data.summaryUnavailable, false);
});

test('receiving marks the overdue figure when tickets are late', async () => {
  const { page } = makePage(async () => summaryPayload({
    overdue_ticket_count: 2,
  }));

  await page.loadSummary();

  assert.equal(page.data.summary.overdue, true);
  assert.equal(page.data.summary.overdue_ticket_count, '2');
});

test('a failed summary degrades to its own retry while the list still renders', async () => {
  let summaryFails = true;
  const { page } = makePage(async (options) => {
    if (options.path === SUMMARY_PATH) {
      if (summaryFails) {
        const error = new Error('汇总接口挂了');
        error.statusCode = 500;
        throw error;
      }
      return summaryPayload();
    }
    return {
      manifests: [{
        manifest_id: 'manifest-1',
        manifest_no: 'IN-1',
        status: 'CONFIRMED',
        line_count: 1,
        created_at: '2026-12-11 09:00',
      }],
    };
  });

  await page.loadManifests();
  await page.loadSummary();

  assert.equal(page.data.manifests.length, 1);
  assert.equal(page.data.summaryUnavailable, true);
  assert.equal(page.data.summary, null);

  summaryFails = false;
  await page.loadSummary();

  assert.equal(page.data.summaryUnavailable, false);
  assert.equal(page.data.summary.pending_ticket_count, '2');
});

test('pulling down refreshes both the summary and the manifest list', async () => {
  const { page, calls } = makePage(async (options) => (
    options.path === SUMMARY_PATH
      ? summaryPayload()
      : { manifests: [] }
  ));

  await page.onPullDownRefresh();

  const paths = calls.map((item) => item.path);
  assert.ok(paths.includes(SUMMARY_PATH), JSON.stringify(paths));
  assert.ok(
    paths.includes('/shipyard/inbound/manifests?warehouse_id=1'),
    JSON.stringify(paths),
  );
});

test('receiving refresh reloads the summary after a plain receipt', async () => {
  const { page, calls, modals } = makePage(async (options) => {
    if (options.path === SUMMARY_PATH) return summaryPayload();
    if (options.path.endsWith('/receipts')) {
      return {
        ticket: { item_name: '船用支架', received_quantity: '2.000' },
        receipt: { location_path_snapshot: 'A 区 / A1' },
      };
    }
    return { manifests: [] };
  });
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
  const done = modals.find((item) => item.title === '收货已完成');
  assert.ok(done);
  done.success();
  await flush();

  assert.ok(
    calls.some((item) => item.path === SUMMARY_PATH),
    JSON.stringify(calls.map((item) => item.path)),
  );
});

test('receiving refresh reloads the summary after a split receipt', async () => {
  const { page, calls, modals } = makePage(async (options) => {
    if (options.path === SUMMARY_PATH) return summaryPayload();
    if (options.path.endsWith('/receipts')) {
      return {
        ticket: { item_name: '船用支架', received_quantity: '1.000' },
        receipt: { location_path_snapshot: 'A 区 / A1' },
        splits: [{ quantity: '1.000', location_path_snapshot: 'A 区 / A2' }],
      };
    }
    return { manifests: [] };
  });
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
    bin_id: 2,
    bin_path: 'A 区 / A2',
  }];
  page.data.quantity = '2';
  page.data.differenceReason = '少 2 件，余货明天补到';

  await page.confirmReceipt();
  const done = modals.find((item) => item.title === '收货已完成');
  assert.ok(done);
  done.success();
  await flush();

  assert.ok(
    calls.some((item) => item.path === SUMMARY_PATH),
    JSON.stringify(calls.map((item) => item.path)),
  );
});

test('ticket cards translate every shortage status', async () => {
  const statuses = [
    'PENDING_REPORT',
    'REPORTED',
    'IN_TRANSIT',
    'PARTIAL_REPLENISHMENT',
    'REPLENISHED',
  ];
  const { page } = makePage(async () => manifestPayload(
    statuses.map((status, index) => ticketPayload({
      ticket_id: `ticket-${index}`,
      shortage_status: status,
      ...(status === 'REPLENISHED'
        ? { received_quantity: '4.000', short_quantity: '0.000' }
        : {}),
    })),
  ));

  await page.openManifest('manifest-1');

  assert.deepEqual(
    page.data.selectedManifest.tickets.map((item) => item.shortage_label),
    ['待报工厂', '已报工厂', '补货在途', '部分补货', '已补全'],
  );
  assert.deepEqual(
    page.data.selectedManifest.tickets.map((item) => item.shortage_quantity_text),
    ['2', '2', '2', '2', ''],
  );
});

test('a ticket without a shortage exposes neither figures nor actions', async () => {
  const { page } = makePage(async () => manifestPayload([
    ticketPayload({ shortage_status: 'NONE', short_quantity: '0.000' }),
  ]));

  await page.openManifest('manifest-1');

  const ticket = page.data.selectedManifest.tickets[0];
  assert.equal(ticket.shortage_label, '');
  assert.equal(ticket.shortage_quantity_text, '');
  assert.equal(ticket.shortage_action, '');
  assert.equal(ticket.shortage_action_label, '');
});

test('only pending-report and reported tickets offer a shortage action', async () => {
  const { page } = makePage(async () => manifestPayload([
    ticketPayload({ ticket_id: 't1', shortage_status: 'PENDING_REPORT' }),
    ticketPayload({ ticket_id: 't2', shortage_status: 'REPORTED' }),
    ticketPayload({ ticket_id: 't3', shortage_status: 'IN_TRANSIT' }),
    ticketPayload({ ticket_id: 't4', shortage_status: 'PARTIAL_REPLENISHMENT' }),
    ticketPayload({ ticket_id: 't5', shortage_status: 'REPLENISHED' }),
  ]));

  await page.openManifest('manifest-1');

  assert.deepEqual(
    page.data.selectedManifest.tickets.map((item) => item.shortage_action),
    ['REPORTED', 'IN_TRANSIT', '', '', ''],
  );
  assert.deepEqual(
    page.data.selectedManifest.tickets.map((item) => item.shortage_action_label),
    ['报工厂', '补货在途', '', '', ''],
  );
});

test('an empty shortage note never reaches the API', async () => {
  const { page, calls } = makePage(async () => ({}));
  page.data.shortageTicket = ticketPayload();
  page.data.shortageStatus = 'REPORTED';
  page.data.shortageNote = '   ';

  await page.submitShortage();

  assert.equal(calls.length, 0);
  assert.equal(page.data.shortageError, '缺件备注必填，请写清缺件情况');
});

test('a shortage report sends only its status and trimmed note', async () => {
  const { page, calls } = makePage(async () => ({ ticket: ticketPayload() }));
  page.data.shortageTicket = ticketPayload();
  page.data.shortageStatus = 'IN_TRANSIT';
  page.data.shortageNote = '  已通知工厂补 1 件  ';

  await page.submitShortage();

  const put = calls.find((item) => item.method === 'PUT');
  assert.ok(put);
  assert.equal(put.path, '/shipyard/inbound/tickets/ticket-1/shortage');
  assert.deepEqual(put.data, { status: 'IN_TRANSIT', note: '已通知工厂补 1 件' });
});

test('a successful report closes the sheet, refreshes the surface and confirms', async () => {
  const { page, calls, toasts } = makePage(async (options) => {
    if (options.method === 'PUT') return { ticket: ticketPayload() };
    if (options.path === SUMMARY_PATH) return summaryPayload();
    return manifestPayload([ticketPayload({ shortage_status: 'REPORTED' })]);
  });
  page.data.selectedManifestId = 'manifest-1';
  page.data.shortageVisible = true;
  page.data.shortageTicket = ticketPayload();
  page.data.shortageStatus = 'REPORTED';
  page.data.shortageNote = '已通知工厂';

  await page.submitShortage();

  assert.equal(page.data.shortageVisible, false);
  assert.equal(page.data.shortageTicket, null);
  assert.deepEqual(
    calls.map((item) => item.path),
    [
      '/shipyard/inbound/tickets/ticket-1/shortage',
      '/shipyard/inbound/manifests/manifest-1',
      SUMMARY_PATH,
    ],
  );
  assert.ok(toasts.some((item) => item.title === '已更新缺件状态'));
});

test('a shortage report cannot be submitted twice while in flight', async () => {
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const { page, calls } = makePage(async (options) => {
    if (options.method === 'PUT') {
      await gate;
      return { ticket: ticketPayload() };
    }
    if (options.path === SUMMARY_PATH) return summaryPayload();
    return manifestPayload([ticketPayload({ shortage_status: 'REPORTED' })]);
  });
  page.data.shortageTicket = ticketPayload();
  page.data.shortageStatus = 'REPORTED';
  page.data.shortageNote = '已通知工厂';

  const first = page.submitShortage();
  const second = page.submitShortage();
  release();
  await Promise.all([first, second]);

  assert.equal(
    calls.filter((item) => item.method === 'PUT').length,
    1,
    JSON.stringify(calls.map((item) => item.path)),
  );
});

test('shortage failures use local wording instead of backend text', async () => {
  const cases = [
    [403, '没有报送缺件的权限，请联系主管'],
    [404, '票货不存在，请刷新后重试'],
    [409, '票货状态已变化，请刷新后重试'],
    [500, '报送失败，请稍后重试'],
  ];
  for (const [statusCode, expected] of cases) {
    const { page } = makePage(async (options) => {
      if (options.method === 'PUT') {
        const error = new Error('缺件报送状态必须是 REPORTED 或 IN_TRANSIT');
        error.statusCode = statusCode;
        throw error;
      }
      if (options.path === SUMMARY_PATH) return summaryPayload();
      return manifestPayload([ticketPayload()]);
    });
    page.data.shortageTicket = ticketPayload();
    page.data.shortageStatus = 'REPORTED';
    page.data.shortageNote = '已通知工厂';

    await page.submitShortage();

    assert.equal(page.data.shortageError, expected, String(statusCode));
    assert.equal(
      page.data.shortageError.includes('REPORTED'),
      false,
      String(statusCode),
    );
  }
});
