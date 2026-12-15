import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api.js', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    postForm: vi.fn(),
  },
}));

const warehouseState = vi.hoisted(() => ({ warehouseId: 1 }));

vi.mock('../warehouse.jsx', () => ({
  useWarehouse: () => ({ warehouseId: warehouseState.warehouseId }),
}));

const authState = vi.hoisted(() => ({ role: 'ADMIN' }));

vi.mock('../auth.jsx', () => ({
  useAuth: () => ({ user: { role: authState.role } }),
}));

import i18n from '../i18n/index.js';
import { api } from '../api.js';
import ShipyardInventory from '../pages/ShipyardInventory.jsx';

function okJson(data) {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve(data),
  });
}

function errorJson(error, status = 500) {
  return Promise.resolve({
    ok: false,
    status,
    json: () => Promise.resolve({ error }),
  });
}

const summaryPayload = {
  as_of: '2026-12-09',
  zones: [
    {
      zone_id: 11,
      zone_code: 'A',
      zone_name: 'A 区',
      ticket_count: 2,
      pallet_count: 3,
      on_hand_quantity: '12.500',
      pending_quantity: '4.000',
      shortage_ticket_count: 1,
      ship_nos: ['H9301', 'H9302'],
    },
    {
      zone_id: 12,
      zone_code: 'B',
      zone_name: 'B 区',
      ticket_count: 1,
      pallet_count: 1,
      on_hand_quantity: '2.000',
      pending_quantity: '0.000',
      shortage_ticket_count: 0,
      ship_nos: ['H9303'],
    },
  ],
  totals: {
    ticket_count: 3,
    pallet_count: 4,
    on_hand_quantity: '14.500',
    pending_quantity: '4.000',
    shortage_ticket_count: 1,
    ship_nos: ['H9301', 'H9302', 'H9303'],
  },
};

const ticketPayload = {
  ticket_id: 't-1',
  ticket_no: 'TK-001',
  ship_no: 'H9301',
  engineering_no: 'E-1',
  production_drawing_no: 'D-1',
  manufacturer_name: '江南造船',
  material_code: 'M-001',
  item_name: '船用支架',
  item_spec: 'S-100',
  batch_nos: ['B1'],
  declared_quantity: '10.000',
  received_quantity: '6.000',
  on_hand_quantity: '6.000',
  shortage_quantity: '4.000',
  expected_pallet_count: 2,
  pallet_count: 1,
  tag_suffixes: ['-01'],
  status: 'PARTIAL',
  shortage_status: 'SHORT',
  zone_id: 11,
  zone_code: 'A',
  zone_name: 'A 区',
  bin_id: 5,
  bin_code: 'A-01',
  location_path: 'A 区 / A-01',
  created_at: '2026-12-08T02:03:04',
};

const detailPayload = {
  ...ticketPayload,
  pallets: [
    {
      pallet_id: 'p-1',
      tag_suffix: 'P-01',
      batch_no: 'B1',
      factory_pallet_no: 'FP-1',
      installation_pallet_no: 'IP-1',
      status: 'IN_STOCK',
      received_at: '2026-12-08T03:04:05',
    },
    {
      pallet_id: 'p-2',
      tag_suffix: 'P-02',
      batch_no: 'B2',
      factory_pallet_no: 'FP-2',
      installation_pallet_no: 'IP-2',
      status: 'PARTIAL',
      received_at: null,
    },
  ],
};

function listPathCalls() {
  return api.get.mock.calls
    .map((call) => call[0])
    .filter((path) => String(path).startsWith('/shipyard/inventory/tickets?'));
}

function detailPathCalls() {
  return api.get.mock.calls
    .map((call) => call[0])
    .filter((path) => /^\/shipyard\/inventory\/tickets\/t-1\?/.test(String(path)));
}

function binsPathCalls() {
  return api.get.mock.calls
    .map((call) => call[0])
    .filter((path) => String(path).startsWith('/shipyard/inventory/bins?'));
}

function movesPathCalls() {
  return api.get.mock.calls
    .map((call) => call[0])
    .filter((path) => /^\/shipyard\/inventory\/tickets\/t-1\/moves\?/.test(String(path)));
}

const binsPayload = [
  {
    bin_id: 5,
    bin_code: 'A-01',
    zone_id: 11,
    zone_code: 'A',
    zone_name: 'A 区',
    is_active: true,
    location_path: 'A 区 / A-01',
  },
  {
    bin_id: 6,
    bin_code: 'A-02',
    zone_id: 11,
    zone_code: 'A',
    zone_name: 'A 区',
    is_active: true,
    location_path: 'A 区 / A-02',
  },
  {
    bin_id: 7,
    bin_code: 'B-01',
    zone_id: 12,
    zone_code: 'B',
    zone_name: 'B 区',
    is_active: true,
    location_path: 'B 区 / B-01',
  },
];

const movesPayload = [
  {
    move_id: 'm-1',
    from_location_path: 'A 区 / A-01',
    to_location_path: 'B 区 / B-02',
    reason: '盘点偏移',
    moved_by: 'admin',
    moved_at: '2026-12-09T10:20:30',
  },
];

function okPost(data) {
  return {
    ok: true,
    status: 200,
    json: () => Promise.resolve(data),
  };
}

function failedPost(error, status) {
  return {
    ok: false,
    status,
    json: () => Promise.resolve({ error }),
  };
}

function mockApi({
  total = 1,
  items = [ticketPayload],
  summary = summaryPayload,
  detail = detailPayload,
  failWith = null,
  bins = binsPayload,
  binsFailFirst = false,
  moves = [],
  detailStatus = null,
} = {}) {
  const effectiveDetail = detailStatus ? { ...detail, status: detailStatus } : detail;
  let binsCalls = 0;
  api.get.mockImplementation((path) => {
    if (failWith) return errorJson(failWith);
    if (path.startsWith('/shipyard/inventory/summary?')) return okJson(summary);
    if (path.startsWith('/shipyard/inventory/bins?')) {
      binsCalls += 1;
      if (binsFailFirst && binsCalls === 1) return errorJson('bins_boom', 500);
      return okJson({ bins });
    }
    if (/^\/shipyard\/inventory\/tickets\/[^/]+\/moves\?/.test(path)) {
      return okJson({ moves });
    }
    if (path.startsWith('/shipyard/inventory/tickets/')) return okJson(effectiveDetail);
    if (path.startsWith('/shipyard/inventory/tickets?')) {
      return okJson({ items, total, limit: 50, offset: 0 });
    }
    return okJson({});
  });
}

async function renderLoaded() {
  render(<ShipyardInventory />);
  const zones = await screen.findAllByText('A / A 区');
  expect(zones.length).toBeGreaterThan(0);
}

describe('ShipyardInventory', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    warehouseState.warehouseId = 1;
    await i18n.changeLanguage('zh-CN');
  });

  it('看板渲染各区域与合计，数量按后端字符串原样显示', async () => {
    mockApi();
    await renderLoaded();

    expect(screen.getByText('区域概览')).toBeInTheDocument();
    expect(screen.getAllByText('B / B 区').length).toBeGreaterThan(0);
    expect(screen.getByText('12.500')).toBeInTheDocument();
    expect(screen.getByText('2.000')).toBeInTheDocument();
    expect(screen.getByText('H9301, H9302')).toBeInTheDocument();
    expect(screen.getByText('合计')).toBeInTheDocument();
    expect(screen.getByText('14.500')).toBeInTheDocument();
    expect(screen.getByText('H9301, H9302, H9303')).toBeInTheDocument();
    expect(screen.getByText('数据截至 2026-12-09')).toBeInTheDocument();
  });

  it('列表请求带 warehouse_id、limit=50，第二页 offset=50', async () => {
    mockApi({ total: 60 });
    await renderLoaded();
    await screen.findByText('TK-001');

    await waitFor(() => expect(listPathCalls().length).toBe(1));
    const first = listPathCalls()[0];
    expect(first).toContain('warehouse_id=1');
    expect(first).toContain('limit=50');
    expect(first).toContain('offset=0');

    fireEvent.click(screen.getByRole('button', { name: '下一页' }));

    await waitFor(() => expect(listPathCalls().length).toBe(2));
    expect(listPathCalls()[1]).toContain('warehouse_id=1');
    expect(listPathCalls()[1]).toContain('offset=50');
  });

  it('翻到第二页后切换状态筛选，页码归 1 且请求同时带 status', async () => {
    mockApi({ total: 60 });
    await renderLoaded();
    await screen.findByText('TK-001');

    fireEvent.click(screen.getByRole('button', { name: '下一页' }));
    await waitFor(() => expect(listPathCalls().length).toBe(2));
    expect(listPathCalls()[1]).toContain('offset=50');

    fireEvent.change(screen.getByLabelText('状态'), {
      target: { value: 'IN_STOCK' },
    });
    await waitFor(() => expect(listPathCalls().length).toBe(3));
    expect(listPathCalls()[2]).toContain('status=IN_STOCK');
    expect(listPathCalls()[2]).toContain('offset=0');
  });

  it('关键词 300ms 防抖后只发一次请求，带 q 且页码归 1', async () => {
    vi.useFakeTimers();
    try {
      mockApi({ total: 60 });
      render(<ShipyardInventory />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(listPathCalls().length).toBe(1);

      fireEvent.click(screen.getByRole('button', { name: '下一页' }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(listPathCalls().length).toBe(2);
      expect(listPathCalls()[1]).toContain('offset=50');

      fireEvent.change(screen.getByLabelText('搜索票货'), {
        target: { value: 'H9301' },
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(299);
      });
      expect(listPathCalls().length).toBe(2);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(listPathCalls().length).toBe(3);
      expect(listPathCalls()[2]).toContain('q=H9301');
      expect(listPathCalls()[2]).toContain('offset=0');
    } finally {
      vi.useRealTimers();
    }
  });

  it('点击票货行加载详情并渲染托盘行', async () => {
    mockApi();
    await renderLoaded();

    fireEvent.click(await screen.findByText('TK-001'));

    expect(await screen.findByText('票货 TK-001')).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(
      '/shipyard/inventory/tickets/t-1?warehouse_id=1',
    );
    expect(await screen.findByText('P-01')).toBeInTheDocument();
    expect(screen.getByText('FP-1')).toBeInTheDocument();
    expect(screen.getByText('IP-2')).toBeInTheDocument();
    expect(screen.getByText('区域 / 库位')).toBeInTheDocument();
  });

  it('没有匹配数据时显示空态文案', async () => {
    mockApi({ items: [], total: 0 });
    render(<ShipyardInventory />);

    expect(
      await screen.findByText('没有符合筛选条件的票货 → 清空筛选条件后重试。'),
    ).toBeInTheDocument();
    expect(screen.getByText('第 1 / 1 页（共 0 条）')).toBeInTheDocument();
  });

  it('接口失败时显示可读中文错误，不回显后端原始 error', async () => {
    mockApi({ failWith: 'sqlalchemy_internal_boom' });
    render(<ShipyardInventory />);

    const messages = await screen.findAllByText('查询失败 → 稍后重试。');
    expect(messages.length).toBeGreaterThan(0);
    expect(screen.queryByText(/sqlalchemy_internal_boom/)).toBeNull();
    // The error alert replaces the table: no empty-state copy and no paginator.
    expect(screen.queryByText('没有符合筛选条件的票货 → 清空筛选条件后重试。')).toBeNull();
    expect(screen.queryByText('第 1 / 1 页（共 0 条）')).toBeNull();
  });

  it('未选择仓库时只提示选择仓库，不发起任何请求', async () => {
    mockApi();
    warehouseState.warehouseId = null;
    render(<ShipyardInventory />);

    expect(await screen.findByText('请先在顶部选择仓库')).toBeInTheDocument();
    expect(api.get).not.toHaveBeenCalled();
  });

  it('切换仓库时旧响应不覆盖新结果', async () => {
    let resolveSlow;
    const slow = new Promise((resolve) => {
      resolveSlow = resolve;
    });

    api.get.mockImplementation((path) => {
      if (path.startsWith('/shipyard/inventory/summary?')) return okJson(summaryPayload);
      if (path.startsWith('/shipyard/inventory/tickets?')) {
        if (path.includes('warehouse_id=1')) return slow;
        return okJson({
          items: [{ ...ticketPayload, ticket_id: 't-2', ticket_no: 'TK-002' }],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }
      return okJson({});
    });

    const view = render(<ShipyardInventory />);
    await waitFor(() => expect(listPathCalls().length).toBe(1));
    const firstPath = listPathCalls()[0];
    expect(firstPath).toContain('warehouse_id=1');

    warehouseState.warehouseId = 2;
    view.rerender(<ShipyardInventory />);
    expect(await screen.findByText('TK-002')).toBeInTheDocument();

    await act(async () => {
      resolveSlow({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ items: [ticketPayload], total: 1, limit: 50, offset: 0 }),
      });
      await Promise.resolve();
    });

    expect(screen.queryByText('TK-001')).toBeNull();
    expect(screen.getByText('TK-002')).toBeInTheDocument();
  });
});

async function renderAndOpenDetail(options = {}) {
  mockApi(options);
  render(<ShipyardInventory />);
  await screen.findAllByText('A / A 区');
  fireEvent.click(await screen.findByText('TK-001'));
  await screen.findByText('票货 TK-001');
}

async function renderAndOpenMove(options = {}) {
  await renderAndOpenDetail({ detailStatus: 'IN_STOCK', ...options });
  fireEvent.click(await screen.findByRole('button', { name: '改派区域' }));
  await screen.findByText('改派票货 TK-001');
  await screen.findByLabelText('目标库位');
}

describe('ShipyardInventory ticket move', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    warehouseState.warehouseId = 1;
    authState.role = 'ADMIN';
    await i18n.changeLanguage('zh-CN');
  });

  it('IN_STOCK 详情显示改派入口，EXPECTED 不显示', async () => {
    mockApi({ detailStatus: 'IN_STOCK' });
    const view = render(<ShipyardInventory />);
    await screen.findAllByText('A / A 区');
    fireEvent.click(await screen.findByText('TK-001'));

    expect(await screen.findByRole('button', { name: '改派区域' })).toBeInTheDocument();
    view.unmount();
    vi.clearAllMocks();

    mockApi({ detailStatus: 'EXPECTED' });
    render(<ShipyardInventory />);
    await screen.findAllByText('A / A 区');
    fireEvent.click(await screen.findByText('TK-001'));

    expect(await screen.findByText('票货 TK-001')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '改派区域' })).toBeNull();
  });

  it('VIEWER 不显示改派入口', async () => {
    authState.role = 'VIEWER';
    await renderAndOpenDetail({ detailStatus: 'IN_STOCK' });

    expect(screen.queryByRole('button', { name: '改派区域' })).toBeNull();
  });

  it('改派弹窗只拉一次 bins，排除当前库位并按区域分组', async () => {
    await renderAndOpenMove();

    await waitFor(() => expect(binsPathCalls().length).toBe(1));
    expect(binsPathCalls()[0]).toBe('/shipyard/inventory/bins?warehouse_id=1');
    expect(screen.getByRole('group', { name: 'A - A 区' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /A-01/ })).toBeNull();
    expect(screen.getByRole('option', { name: 'A 区 / A-02' })).toBeInTheDocument();
  });

  it('原因为空时前端拦截，不发 POST', async () => {
    await renderAndOpenMove();

    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    expect(await screen.findByText('请填写改派原因 → 补全后再提交。')).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it('填原因提交：POST 路径与 body 正确（数字 bin_id、去首尾空白）', async () => {
    await renderAndOpenMove();
    api.post.mockResolvedValueOnce(okPost({ ticket: {}, move: {} }));

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), {
      target: { value: '  盘点偏移  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post).toHaveBeenCalledWith(
      '/shipyard/inventory/tickets/t-1/move',
      { bin_id: 6, reason: '盘点偏移' },
    );
  });

  it('改派成功：关闭弹窗、显示成功提示并刷新详情、历史与列表', async () => {
    await renderAndOpenMove();
    api.post.mockResolvedValueOnce(okPost({ ticket: {}, move: {} }));
    expect(detailPathCalls().length).toBe(1);
    expect(movesPathCalls().length).toBe(1);
    expect(listPathCalls().length).toBe(1);

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), { target: { value: '盘点偏移' } });
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    expect(await screen.findByText('改派成功')).toBeInTheDocument();
    expect(screen.queryByText('改派票货 TK-001')).toBeNull();
    await waitFor(() => expect(detailPathCalls().length).toBe(2));
    await waitFor(() => expect(movesPathCalls().length).toBe(2));
    await waitFor(() => expect(listPathCalls().length).toBe(2));
  });

  it('409 ticket_move_not_allowed：显示中文、弹窗与输入保留、不回显原始 error', async () => {
    await renderAndOpenMove();
    api.post.mockResolvedValueOnce(failedPost('ticket_move_not_allowed', 409));

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), { target: { value: '盘点偏移' } });
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    expect(await screen.findByText('当前状态不允许改派 → 刷新后确认票货状态。')).toBeInTheDocument();
    expect(screen.getByText('改派票货 TK-001')).toBeInTheDocument();
    expect(screen.getByLabelText('改派原因')).toHaveValue('盘点偏移');
    expect(screen.queryByText(/ticket_move_not_allowed/)).toBeNull();
  });

  it('409 ticket_move_noop：显示目标库位与当前库位相同', async () => {
    await renderAndOpenMove();
    api.post.mockResolvedValueOnce(failedPost('ticket_move_noop', 409));

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), { target: { value: '盘点偏移' } });
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    expect(await screen.findByText('目标库位与当前库位相同 → 换一个库位。')).toBeInTheDocument();
  });

  it('历史区渲染 from→to、原因与操作人；无记录时显示空态', async () => {
    mockApi({ detailStatus: 'IN_STOCK', moves: movesPayload });
    const view = render(<ShipyardInventory />);
    await screen.findAllByText('A / A 区');
    fireEvent.click(await screen.findByText('TK-001'));

    expect(await screen.findByText('改派记录')).toBeInTheDocument();
    expect(await screen.findByText('A 区 / A-01 → B 区 / B-02')).toBeInTheDocument();
    expect(screen.getByText('盘点偏移')).toBeInTheDocument();
    expect(screen.getByText('admin')).toBeInTheDocument();

    view.unmount();
    vi.clearAllMocks();

    mockApi({ detailStatus: 'IN_STOCK', moves: [] });
    render(<ShipyardInventory />);
    await screen.findAllByText('A / A 区');
    fireEvent.click(await screen.findByText('TK-001'));

    expect(await screen.findByText('暂无改派记录 → 改派成功后这里会显示。')).toBeInTheDocument();
  });

  it('bins 加载失败：显示错误与重试，不显示空态；重试后再拉一次', async () => {
    await renderAndOpenDetail({ detailStatus: 'IN_STOCK', binsFailFirst: true });
    fireEvent.click(await screen.findByRole('button', { name: '改派区域' }));
    await screen.findByText('改派票货 TK-001');

    expect(
      await screen.findByText('库位加载失败 → 稍后重试。'),
    ).toBeInTheDocument();
    expect(screen.queryByText('当前仓库没有可改派的其他库位 → 先在基础数据中添加库位。')).toBeNull();
    expect(binsPathCalls().length).toBe(1);

    fireEvent.click(screen.getByRole('button', { name: '重试' }));

    await waitFor(() => expect(binsPathCalls().length).toBe(2));
    expect(await screen.findByLabelText('目标库位')).toBeInTheDocument();
    expect(screen.queryByText('库位加载失败 → 稍后重试。')).toBeNull();
  });

  it('停用的库位不出现在改派选项里', async () => {
    const inactiveBin = {
      bin_id: 8,
      bin_code: 'B-02',
      zone_id: 12,
      zone_code: 'B',
      zone_name: 'B 区',
      is_active: false,
      location_path: 'B 区 / B-02',
    };
    await renderAndOpenMove({ bins: [...binsPayload, inactiveBin] });

    expect(screen.queryByRole('option', { name: /B-02/ })).toBeNull();
    expect(screen.getByRole('option', { name: 'B 区 / B-01' })).toBeInTheDocument();
  });

  it('409 bin_inactive：显示目标库位已停用且弹窗仍在', async () => {
    await renderAndOpenMove();
    api.post.mockResolvedValueOnce(failedPost('bin_inactive', 409));

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), { target: { value: '盘点偏移' } });
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    expect(
      await screen.findByText('目标库位已停用 → 换一个库位。'),
    ).toBeInTheDocument();
    expect(screen.getByText('改派票货 TK-001')).toBeInTheDocument();
  });

  it('403 Permission denied：显示本地禁止文案且不回显原始 error', async () => {
    await renderAndOpenMove();
    api.post.mockResolvedValueOnce(failedPost('Permission denied', 403));

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), { target: { value: '盘点偏移' } });
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    expect(await screen.findByText('当前账号没有改派权限 → 联系管理员开通权限。')).toBeInTheDocument();
    expect(screen.queryByText(/Permission denied/)).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// B29 · shipyard counts
// ---------------------------------------------------------------------------

const countSession = {
  count_id: 'c-1',
  warehouse_id: 1,
  zone_id: 11,
  zone_code: 'A',
  zone_name: 'A 区',
  status: 'DRAFT',
  note: '月度盘点',
  line_count: 2,
  variance_count: 0,
  created_by: 'shipyard_manager',
  created_at: '2026-12-10T14:40:00+08:00',
  submitted_by: null,
  submitted_at: null,
  resolved_by: null,
  resolved_at: null,
};

const countLines = [
  {
    line_id: 'line-1',
    ticket_id: 't-1',
    ticket_no: 'SY-001',
    bin_id: 5,
    location_path: 'A 区 / A-01',
    expected_quantity: '5.000',
    counted_quantity: null,
    variance_quantity: null,
    note: null,
  },
  {
    line_id: 'line-2',
    ticket_id: 't-2',
    ticket_no: 'SY-002',
    bin_id: 6,
    location_path: 'A 区 / A-02',
    expected_quantity: '2.000',
    counted_quantity: '2.000',
    variance_quantity: null,
    note: null,
  },
];

function countDetail(overrides = {}) {
  return { session: { ...countSession, ...overrides }, lines: countLines };
}

function countsPathCalls() {
  return api.get.mock.calls
    .map((call) => call[0])
    .filter((path) => String(path).startsWith('/shipyard/inventory/counts?'));
}

function mockCountsApi({
  counts = [{ ...countSession }],
  total = 1,
  countsFailFirst = false,
  detail = countDetail(),
} = {}) {
  let countsCalls = 0;
  api.get.mockImplementation((path) => {
    if (path.startsWith('/shipyard/inventory/summary?')) return okJson(summaryPayload);
    if (path.startsWith('/shipyard/inventory/counts?')) {
      countsCalls += 1;
      if (countsFailFirst && countsCalls === 1) return errorJson('counts_boom', 500);
      return okJson({ items: counts, total, limit: 50, offset: 0 });
    }
    if (/^\/shipyard\/inventory\/counts\/[^/]+\?/.test(path)) return okJson(detail);
    if (path.startsWith('/shipyard/inventory/tickets/')) return okJson(detailPayload);
    if (path.startsWith('/shipyard/inventory/tickets?')) {
      return okJson({ items: [ticketPayload], total: 1, limit: 50, offset: 0 });
    }
    return okJson({});
  });
}

async function renderCounts(options = {}) {
  mockCountsApi(options);
  const view = render(<ShipyardInventory />);
  await screen.findAllByText('A / A 区');
  return view;
}

async function openCountDetailRow() {
  fireEvent.click(await screen.findByText('shipyard_manager'));
  await screen.findByText('盘点单 A / A 区');
}

async function openCountCreate() {
  fireEvent.click(await screen.findByRole('button', { name: '发起盘点' }));
  await screen.findByLabelText('盘点区域');
}

describe('ShipyardInventory counts', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    warehouseState.warehouseId = 1;
    authState.role = 'ADMIN';
    await i18n.changeLanguage('zh-CN');
  });

  it('发起盘点入口按角色显隐', async () => {
    const view = await renderCounts();
    expect(await screen.findByRole('button', { name: '发起盘点' })).toBeInTheDocument();

    view.unmount();
    vi.clearAllMocks();
    authState.role = 'VIEWER';
    await renderCounts();
    expect(screen.queryByRole('button', { name: '发起盘点' })).toBeNull();
  });

  it('发起盘点：POST 路径与 body 正确，201 后进入详情', async () => {
    await renderCounts();
    await openCountCreate();

    fireEvent.change(screen.getByLabelText('盘点区域'), { target: { value: '11' } });
    fireEvent.change(screen.getByLabelText('备注'), { target: { value: '  月度盘点  ' } });
    api.post.mockResolvedValueOnce(okPost(countDetail()));
    fireEvent.click(screen.getByRole('button', { name: '创建盘点单' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post).toHaveBeenCalledWith('/shipyard/inventory/counts', {
      warehouse_id: 1,
      zone_id: 11,
      note: '月度盘点',
    });
    expect(await screen.findByText('盘点单 A / A 区')).toBeInTheDocument();
  });

  it('建单返回 lines 为空时提示该区域暂无可盘票货，不进入详情', async () => {
    await renderCounts();
    await openCountCreate();

    fireEvent.change(screen.getByLabelText('盘点区域'), { target: { value: '11' } });
    api.post.mockResolvedValueOnce(okPost({
      session: { ...countSession, line_count: 0 },
      lines: [],
    }));
    fireEvent.click(screen.getByRole('button', { name: '创建盘点单' }));

    expect(await screen.findByText('该区域暂无可盘票货 → 换一个区域再试。')).toBeInTheDocument();
    expect(screen.queryByText('盘点单 A / A 区')).toBeNull();
    // No note typed: the key is omitted instead of being sent as "".
    expect(api.post).toHaveBeenCalledWith('/shipyard/inventory/counts', {
      warehouse_id: 1,
      zone_id: 11,
    });
  });

  it('录入实盘：只提交改动行，清空的行发 null', async () => {
    await renderCounts();
    await openCountDetailRow();

    fireEvent.change(await screen.findByLabelText('实盘数量 SY-001'), {
      target: { value: '4.5' },
    });
    fireEvent.change(screen.getByLabelText('实盘数量 SY-002'), { target: { value: '' } });
    api.put.mockResolvedValueOnce(okPost(countDetail()));
    fireEvent.click(screen.getByRole('button', { name: '保存实盘' }));

    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
    expect(api.put).toHaveBeenCalledWith(
      '/shipyard/inventory/counts/c-1/lines?warehouse_id=1',
      {
        lines: [
          { line_id: 'line-1', counted_quantity: 4.5 },
          { line_id: 'line-2', counted_quantity: null },
        ],
      },
    );
    expect(await screen.findByText('实盘数已保存。')).toBeInTheDocument();
  });

  it('实盘数非法时前端拦截，不发 PUT', async () => {
    await renderCounts();
    await openCountDetailRow();

    fireEvent.change(await screen.findByLabelText('实盘数量 SY-001'), {
      target: { value: '1.2345' },
    });
    fireEvent.click(screen.getByRole('button', { name: '保存实盘' }));

    expect(
      await screen.findByText('实盘数必须是不小于 0 的数字，最多 3 位小数 → 修改后再保存。'),
    ).toBeInTheDocument();
    expect(api.put).not.toHaveBeenCalled();
  });

  it('提交复核：成功后就地刷新状态并重新拉列表', async () => {
    await renderCounts();
    await openCountDetailRow();
    expect(countsPathCalls().length).toBe(1);

    api.post.mockResolvedValueOnce(okPost({
      session: {
        ...countSession,
        status: 'SUBMITTED',
        submitted_by: 'shipyard_manager',
        submitted_at: '2026-12-10T15:00:00+08:00',
      },
      lines: countLines,
    }));
    fireEvent.click(screen.getByRole('button', { name: '提交复核' }));

    expect(await screen.findByText('已提交复核，明细已锁定。')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '确认调整' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '提交复核' })).toBeNull();
    expect(api.post).toHaveBeenCalledWith(
      '/shipyard/inventory/counts/c-1/submit?warehouse_id=1',
    );
    await waitFor(() => expect(countsPathCalls().length).toBe(2));
  });

  it('409 count_lines_incomplete：提示缺行数量并高亮对应行', async () => {
    await renderCounts();
    await openCountDetailRow();

    api.post.mockResolvedValueOnce({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'count_lines_incomplete',
        missing_lines: 1,
        line_ids: ['line-1'],
      }),
    });
    fireEvent.click(screen.getByRole('button', { name: '提交复核' }));

    expect(await screen.findByText('还有 1 行未录入实盘 → 补齐后再提交。')).toBeInTheDocument();
    expect(screen.getByTestId('count-line-line-1')).toHaveAttribute('data-missing', 'true');
    expect(screen.getByTestId('count-line-line-2')).not.toHaveAttribute('data-missing');
    expect(screen.queryByText(/count_lines_incomplete/)).toBeNull();
  });

  it('确认调整需二次确认，成功后展示 applied/skipped', async () => {
    await renderCounts({
      detail: countDetail({
        status: 'SUBMITTED',
        submitted_at: '2026-12-10T15:00:00+08:00',
      }),
    });
    await openCountDetailRow();

    fireEvent.click(await screen.findByRole('button', { name: '确认调整' }));
    expect(await screen.findByTestId('count-confirm')).toBeInTheDocument();
    expect(
      screen.getByText('确认后将按账面差异写入 ADJUSTMENT 流水并覆盖库存，操作不可撤销。'),
    ).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();

    api.post.mockResolvedValueOnce(okPost({
      session: {
        ...countSession,
        status: 'APPROVED',
        variance_count: 1,
        resolved_by: 'shipyard_manager',
        resolved_at: '2026-12-10T16:00:00+08:00',
      },
      applied: [
        { line_id: 'line-1', ticket_no: 'SY-001', variance: '-0.500', on_hand_quantity: '4.500' },
      ],
      skipped: 1,
    }));
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }));

    expect(await screen.findByText('已调整 1 行，跳过 1 行。')).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(
      '/shipyard/inventory/counts/c-1/approve?warehouse_id=1',
    );
    expect(screen.queryByRole('button', { name: '确认调整' })).toBeNull();
  });

  it('取消盘点：二次确认后调用 cancel 并提示', async () => {
    await renderCounts();
    await openCountDetailRow();

    fireEvent.click(await screen.findByRole('button', { name: '取消盘点' }));
    expect(
      await screen.findByText('取消后本次盘点作废，不会写入任何库存流水。'),
    ).toBeInTheDocument();

    api.post.mockResolvedValueOnce(okPost(countDetail({
      status: 'CANCELLED',
      resolved_at: '2026-12-10T16:00:00+08:00',
    })));
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }));

    expect(await screen.findByText('盘点单已取消。')).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(
      '/shipyard/inventory/counts/c-1/cancel?warehouse_id=1',
    );
    expect(screen.queryByRole('button', { name: '取消盘点' })).toBeNull();
  });

  it('只读角色只能看：无入口、无录入框、无写按钮', async () => {
    authState.role = 'VIEWER';
    await renderCounts();

    expect(screen.queryByRole('button', { name: '发起盘点' })).toBeNull();
    await openCountDetailRow();
    expect(screen.getByText('SY-001')).toBeInTheDocument();
    expect(screen.queryByLabelText('实盘数量 SY-001')).toBeNull();
    expect(screen.queryByRole('button', { name: '保存实盘' })).toBeNull();
    expect(screen.queryByRole('button', { name: '提交复核' })).toBeNull();
    expect(screen.queryByRole('button', { name: '取消盘点' })).toBeNull();
  });

  it('盘点列表渲染状态徽标，超过一页时给加载更多', async () => {
    await renderCounts({
      counts: [{
        ...countSession,
        status: 'APPROVED',
        variance_count: 1,
        resolved_at: '2026-12-10T16:00:00+08:00',
      }],
      total: 60,
    });

    expect(await screen.findByText('已确认')).toBeInTheDocument();
    expect(screen.getByText('差异行数')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '加载更多' }));

    await waitFor(() => expect(countsPathCalls().length).toBe(2));
    expect(countsPathCalls()[1]).toContain('limit=100');
  });

  it('盘点列表加载失败时显示错误与重试，重试后恢复', async () => {
    await renderCounts({ countsFailFirst: true });

    expect(await screen.findByText('查询失败 → 稍后重试。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));

    expect(await screen.findByText('草稿')).toBeInTheDocument();
    expect(countsPathCalls().length).toBe(2);
  });

  it('切换仓库：关闭盘点详情并按新仓库重拉列表', async () => {
    const view = await renderCounts();
    await openCountDetailRow();

    warehouseState.warehouseId = 2;
    view.rerender(<ShipyardInventory />);

    expect(screen.queryByText('盘点单 A / A 区')).toBeNull();
    await waitFor(() => {
      expect(countsPathCalls().some((path) => path.includes('warehouse_id=2'))).toBe(true);
    });
  });
});

const batchTicketA = ticketPayload;
const batchTicketB = {
  ...ticketPayload,
  ticket_id: 't-2',
  ticket_no: 'TK-002',
  ship_no: 'H9302',
  bin_id: 6,
  bin_code: 'A-02',
  location_path: 'A 区 / A-02',
};
const batchTicketC = {
  ...ticketPayload,
  ticket_id: 't-3',
  ticket_no: 'TK-003',
  bin_id: 7,
  bin_code: 'B-01',
  location_path: 'B 区 / B-01',
};

async function renderBatchList(items) {
  mockApi({ items, total: items.length });
  render(<ShipyardInventory />);
  await screen.findByText('TK-001');
}

async function openBatchMove(items) {
  await renderBatchList(items);
  items.forEach((row) => {
    fireEvent.click(screen.getByLabelText(`选择票货 ${row.ticket_no}`));
  });
  fireEvent.click(screen.getByRole('button', { name: '批量换位置' }));
  await screen.findByText(`批量换位置（${items.length} 票）`);
}

describe('ShipyardInventory batch move', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    warehouseState.warehouseId = 1;
    authState.role = 'ADMIN';
    window.localStorage.clear();
    await i18n.changeLanguage('zh-CN');
  });

  it('票货列表有勾选列与全选当前页，勾选后按钮可用并显示已选票数', async () => {
    await renderBatchList([batchTicketA, batchTicketB]);
    const batchButton = screen.getByRole('button', { name: '批量换位置' });
    expect(batchButton).toBeDisabled();
    expect(screen.queryByText('已选 1 票')).toBeNull();

    fireEvent.click(screen.getByLabelText('选择票货 TK-001'));

    expect(screen.getByLabelText('选择票货 TK-001')).toBeChecked();
    expect(screen.getByText('已选 1 票')).toBeInTheDocument();
    expect(batchButton).not.toBeDisabled();
    // The checkbox lives inside the row that opens the detail; ticking it must
    // not also open the ticket.
    expect(detailPathCalls().length).toBe(0);

    fireEvent.click(screen.getByLabelText('全选当前页'));
    expect(screen.getByLabelText('选择票货 TK-002')).toBeChecked();
    expect(screen.getByText('已选 2 票')).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('全选当前页'));
    expect(screen.getByLabelText('选择票货 TK-001')).not.toBeChecked();
    expect(batchButton).toBeDisabled();
  });

  it('VIEWER 不显示勾选列与批量换位置按钮', async () => {
    authState.role = 'VIEWER';

    await renderBatchList([batchTicketA]);

    expect(screen.queryByRole('button', { name: '批量换位置' })).toBeNull();
    expect(screen.queryByLabelText('全选当前页')).toBeNull();
    expect(screen.queryByLabelText('选择票货 TK-001')).toBeNull();
  });

  it('勾选只允许同船号：其他船号置灰且不可选，并提示按船号过滤', async () => {
    await openBatchMove([batchTicketA, batchTicketB]);
    expect(screen.getByLabelText('候选票货 TK-002')).toBeChecked();

    fireEvent.click(screen.getByLabelText('只允许同船号'));

    expect(screen.getByLabelText('候选票货 TK-002')).toBeDisabled();
    expect(screen.getByLabelText('候选票货 TK-002')).not.toBeChecked();
    expect(
      screen.getByText('已按船号 H9301 过滤；取消勾选可选择其他船号'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('batch-move-row-TK-002')).toHaveStyle({ opacity: '0.45' });
    expect(screen.getByTestId('batch-move-row-TK-001')).toHaveStyle({ opacity: '1' });
  });

  it('已选多船号时勾选只允许同船号：保留第一票船号并提示取消数量', async () => {
    await openBatchMove([batchTicketA, batchTicketB]);

    fireEvent.click(screen.getByLabelText('只允许同船号'));

    expect(
      screen.getByText('只允许同船号：已保留船号 H9301，取消其余 1 票'),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('选择票货 TK-001')).toBeChecked();
    expect(screen.getByLabelText('候选票货 TK-002')).not.toBeChecked();
  });

  it('提交按选中票数逐票 POST：body 为 {bin_id, reason}，成功后刷新列表并清空已选', async () => {
    await openBatchMove([batchTicketA, batchTicketC]);
    api.post.mockResolvedValue(okPost({}));
    expect(listPathCalls().length).toBe(1);

    fireEvent.change(await screen.findByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(await screen.findByLabelText('换位置原因'), {
      target: { value: '  批量调整库位  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认批量换位置' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[0]).toEqual([
      '/shipyard/inventory/tickets/t-1/move',
      { bin_id: 6, reason: '批量调整库位' },
    ]);
    expect(api.post.mock.calls[1]).toEqual([
      '/shipyard/inventory/tickets/t-3/move',
      { bin_id: 6, reason: '批量调整库位' },
    ]);

    expect(await screen.findByText('批量换位置完成：成功 2 票。')).toBeInTheDocument();
    expect(screen.queryByText('批量换位置（2 票）')).toBeNull();
    await waitFor(() => expect(listPathCalls().length).toBe(2));
    expect(screen.queryByText('已选 2 票')).toBeNull();
    expect(screen.getByRole('button', { name: '批量换位置' })).toBeDisabled();
  });

  it('不勾限制且多船号：先弹混船确认，返回不提交、确认后才逐票提交', async () => {
    await openBatchMove([batchTicketA, batchTicketB]);
    api.post.mockResolvedValue(okPost({}));

    fireEvent.change(await screen.findByLabelText('目标库位'), { target: { value: '7' } });
    fireEvent.change(await screen.findByLabelText('换位置原因'), { target: { value: '合并库位' } });
    fireEvent.click(screen.getByRole('button', { name: '确认批量换位置' }));

    expect(
      await screen.findByText(
        '本次将把 2 个船号（H9301、H9302）的货搬到同一库位，确认继续？',
      ),
    ).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(screen.queryByText(/本次将把/)).toBeNull();
    expect(api.post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '确认批量换位置' }));
    fireEvent.click(await screen.findByRole('button', { name: '确认继续' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  });

  it('部分失败：弹窗保留失败清单，原因本地化且不回显后端原文', async () => {
    await openBatchMove([batchTicketA, batchTicketC]);
    api.post
      .mockResolvedValueOnce(okPost({}))
      .mockResolvedValueOnce(failedPost('ticket_move_not_allowed', 409));

    fireEvent.change(await screen.findByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(await screen.findByLabelText('换位置原因'), { target: { value: '批量调整' } });
    fireEvent.click(screen.getByRole('button', { name: '确认批量换位置' }));

    expect(
      (await screen.findAllByText('批量换位置完成：成功 1 票，失败 1 票。')).length,
    ).toBeGreaterThan(0);
    expect(screen.getByText('失败票货（1 票）')).toBeInTheDocument();
    expect(screen.getByLabelText('失败票货（1 票）')).toHaveValue(
      'TK-003: 当前状态不允许换位置 → 刷新后确认票货状态。',
    );
    expect(screen.queryByText(/ticket_move_not_allowed/)).toBeNull();
    expect(screen.getAllByRole('button', { name: '关闭' }).length).toBe(2);
    expect(screen.queryByRole('button', { name: '确认批量换位置' })).toBeNull();
  });

  it('翻页清空已选，避免把不在当前页的票带入批量', async () => {
    mockApi({ total: 60 });
    render(<ShipyardInventory />);
    await screen.findByText('TK-001');
    fireEvent.click(screen.getByLabelText('选择票货 TK-001'));
    expect(screen.getByText('已选 1 票')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '下一页' }));

    await waitFor(() => expect(listPathCalls().length).toBe(2));
    expect(screen.queryByText('已选 1 票')).toBeNull();
    expect(screen.getByRole('button', { name: '批量换位置' })).toBeDisabled();
  });

  it('只允许同船号记忆到 localStorage，下次打开沿用', async () => {
    await openBatchMove([batchTicketA, batchTicketB]);
    fireEvent.click(screen.getByLabelText('只允许同船号'));
    expect(window.localStorage.getItem('shipyardInventory.move.sameShipOnly')).toBe('1');

    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(screen.queryByText('批量换位置（2 票）')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '批量换位置' }));

    expect(await screen.findByLabelText('只允许同船号')).toBeChecked();
    expect(screen.getByLabelText('候选票货 TK-002')).toBeDisabled();
    expect(screen.getByLabelText('候选票货 TK-002')).not.toBeChecked();
  });

  it('目标库位排除每票当前位置，只留其他可用库位', async () => {
    await openBatchMove([batchTicketA, batchTicketB]);

    await waitFor(() => expect(binsPathCalls().length).toBe(1));
    expect(binsPathCalls()[0]).toBe('/shipyard/inventory/bins?warehouse_id=1');
    expect(screen.queryByRole('option', { name: /A-01/ })).toBeNull();
    expect(screen.queryByRole('option', { name: /A-02/ })).toBeNull();
    expect(screen.getByRole('option', { name: 'B 区 / B-01' })).toBeInTheDocument();
  });
});

// B45. The temporary flag is display-only on this page: the badge, the filter,
// the checkbox and the bin-reservation notice all mirror what 44 already
// returns. Nothing here decides a business rule on the client.
const temporaryTicket = {
  ...ticketPayload,
  temporary_since: '2026-12-11T10:06:40',
  temporary_reason: '等定置确认',
};

const stagingBin = {
  bin_id: 8,
  bin_code: 'S-01',
  zone_id: 13,
  zone_code: 'S',
  zone_name: 'S 区（临时）',
  zone_type: 'STAGING',
  is_active: true,
  location_path: 'S 区 / S-01',
  mapped_ship_nos: [],
};

const reservedBin = {
  bin_id: 9,
  bin_code: 'A-03',
  zone_id: 11,
  zone_code: 'A',
  zone_name: 'A 区',
  zone_type: 'STORAGE',
  is_active: true,
  location_path: 'A 区 / A-03',
  mapped_ship_nos: ['H9302'],
};

async function openBatchMoveWithBins(items, bins) {
  mockApi({ items, total: items.length, bins });
  render(<ShipyardInventory />);
  await screen.findByText('TK-001');
  items.forEach((row) => {
    fireEvent.click(screen.getByLabelText(`选择票货 ${row.ticket_no}`));
  });
  fireEvent.click(screen.getByRole('button', { name: '批量换位置' }));
  await screen.findByText(`批量换位置（${items.length} 票）`);
  await screen.findByLabelText('目标库位');
}

describe('ShipyardInventory temporary storage', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    warehouseState.warehouseId = 1;
    authState.role = 'ADMIN';
    window.localStorage.clear();
    await i18n.changeLanguage('zh-CN');
  });

  it('只给有 temporary_since 的行加「临时」徽标，title 是临时原因', async () => {
    mockApi({
      items: [
        temporaryTicket,
        { ...ticketPayload, ticket_id: 't-2', ticket_no: 'TK-002' },
      ],
      total: 2,
    });
    render(<ShipyardInventory />);
    await screen.findByText('TK-002');

    const badges = screen.getAllByText('临时');
    expect(badges.length).toBe(1);
    expect(badges[0]).toHaveAttribute('title', '等定置确认');
  });

  it('STAGING 区域的票货在库位列显示「暂存区」前缀', async () => {
    mockApi({ items: [{ ...ticketPayload, zone_type: 'STAGING' }], total: 1 });
    render(<ShipyardInventory />);
    await screen.findByText('TK-001');

    expect(screen.getByText('暂存区 · A 区 / A-01')).toBeInTheDocument();
  });

  it('「只看临时存放」勾选时列表请求带 temporary=true，取消后不带该参数', async () => {
    mockApi();
    render(<ShipyardInventory />);
    await screen.findByText('TK-001');
    expect(listPathCalls().length).toBe(1);
    expect(listPathCalls()[0]).not.toContain('temporary');

    fireEvent.click(screen.getByLabelText('只看临时存放'));

    await waitFor(() => expect(listPathCalls().length).toBe(2));
    expect(listPathCalls()[1]).toContain('temporary=true');

    fireEvent.click(screen.getByLabelText('只看临时存放'));

    await waitFor(() => expect(listPathCalls().length).toBe(3));
    expect(listPathCalls()[2]).not.toContain('temporary');
  });

  it('单票勾选「临时存放」提交 temporary: true', async () => {
    await renderAndOpenMove({ detailStatus: 'IN_STOCK' });
    api.post.mockResolvedValueOnce(okPost({ ticket: {}, move: {} }));

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), { target: { value: '盘点偏移' } });
    fireEvent.click(screen.getByLabelText('临时存放'));
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post).toHaveBeenCalledWith(
      '/shipyard/inventory/tickets/t-1/move',
      { bin_id: 6, reason: '盘点偏移', temporary: true },
    );
  });

  it('已有临时标记：默认勾选并提示，取消勾选提交 temporary: false', async () => {
    await renderAndOpenMove({
      detailStatus: 'IN_STOCK',
      detail: {
        ...detailPayload,
        temporary_since: '2026-12-11T10:06:40',
        temporary_reason: '等定置确认',
      },
    });
    api.post.mockResolvedValueOnce(okPost({ ticket: {}, move: {} }));

    const checkbox = screen.getByLabelText('临时存放');
    expect(checkbox).toBeChecked();
    expect(
      screen.getByText('当前为临时存放，取消勾选将清除标记'),
    ).toBeInTheDocument();

    fireEvent.click(checkbox);
    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), { target: { value: '定置确认完成' } });
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post).toHaveBeenCalledWith(
      '/shipyard/inventory/tickets/t-1/move',
      { bin_id: 6, reason: '定置确认完成', temporary: false },
    );
  });

  it('没动过临时勾选：body 里不出现 temporary 字段', async () => {
    await renderAndOpenMove({ detailStatus: 'IN_STOCK' });
    api.post.mockResolvedValueOnce(okPost({ ticket: {}, move: {} }));

    expect(screen.getByLabelText('临时存放')).not.toBeChecked();
    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('改派原因'), { target: { value: '盘点偏移' } });
    fireEvent.click(screen.getByRole('button', { name: '确认改派' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][1]).toEqual({ bin_id: 6, reason: '盘点偏移' });
    expect(api.post.mock.calls[0][1]).not.toHaveProperty('temporary');
  });

  it('目标库位定置给别的船：出现软提示且不阻断提交', async () => {
    await renderAndOpenMove({
      detailStatus: 'IN_STOCK',
      bins: [...binsPayload, reservedBin],
    });

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '9' } });

    expect(
      await screen.findByText('该库位定置给 H9302 号船，确定继续？'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '确认改派' })).not.toBeDisabled();
  });

  it('目标库位定置含本船或没有定置：都不提示', async () => {
    await renderAndOpenMove({
      detailStatus: 'IN_STOCK',
      bins: [
        ...binsPayload,
        { ...reservedBin, mapped_ship_nos: ['H9301'] },
        { ...reservedBin, bin_id: 10, bin_code: 'A-04', location_path: 'A 区 / A-04', mapped_ship_nos: [] },
      ],
    });

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '9' } });
    expect(screen.queryByText(/定置给/)).toBeNull();

    fireEvent.change(screen.getByLabelText('目标库位'), { target: { value: '10' } });
    expect(screen.queryByText(/定置给/)).toBeNull();
  });

  it('STAGING 区域的分组标签是「暂存区」', async () => {
    await renderAndOpenMove({
      detailStatus: 'IN_STOCK',
      bins: [...binsPayload, stagingBin],
    });

    expect(await screen.findByRole('group', { name: 'S - 暂存区' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'S 区 / S-01' })).toBeInTheDocument();
  });

  it('批量勾选「临时存放」：每票 POST 都带 temporary: true', async () => {
    await openBatchMoveWithBins([batchTicketA, batchTicketC], binsPayload);
    api.post.mockResolvedValue(okPost({}));

    fireEvent.click(screen.getByLabelText('临时存放'));
    fireEvent.change(await screen.findByLabelText('目标库位'), { target: { value: '6' } });
    fireEvent.change(screen.getByLabelText('换位置原因'), { target: { value: '临时集中' } });
    fireEvent.click(screen.getByRole('button', { name: '确认批量换位置' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[0]).toEqual([
      '/shipyard/inventory/tickets/t-1/move',
      { bin_id: 6, reason: '临时集中', temporary: true },
    ]);
    expect(api.post.mock.calls[1]).toEqual([
      '/shipyard/inventory/tickets/t-3/move',
      { bin_id: 6, reason: '临时集中', temporary: true },
    ]);
  });

  it('批量时只要有一票船号与库位定置不符就提示，并列出涉及船号', async () => {
    await openBatchMoveWithBins(
      [batchTicketA, batchTicketB],
      [...binsPayload, reservedBin],
    );

    fireEvent.change(await screen.findByLabelText('目标库位'), { target: { value: '9' } });

    expect(
      await screen.findByText(
        '该库位定置给 H9302 号船，本次有 1 票（H9301）不属于该船，确定继续？',
      ),
    ).toBeInTheDocument();
  });

  // --- B67 quarantine exits (D-38) ------------------------------------------

  const quarantinedTicket = {
    ...ticketPayload,
    ticket_id: 't-q',
    ticket_no: 'TK-Q',
    status: 'QUARANTINED',
    quarantine_reason: '外观划伤',
    quarantined_at: '2026-12-10T08:00:00',
  };

  async function openQuarantineDialog(decision) {
    mockApi({ items: [quarantinedTicket, ticketPayload], total: 2 });
    await renderLoaded();
    const row = screen.getByText('TK-Q').closest('tr');
    fireEvent.click(within(row).getByRole('button', {
      name: decision === 'PASS' ? '合格回库' : '退厂',
    }));
    const title = decision === 'PASS'
      ? '隔离处置 · 合格回库 TK-Q'
      : '隔离处置 · 退厂 TK-Q';
    const heading = await screen.findByRole('heading', { name: title });
    return heading.closest('.modal');
  }

  it('只有隔离待检的行显示「合格回库」「退厂」，其它行没有', async () => {
    mockApi({ items: [quarantinedTicket, ticketPayload], total: 2 });
    await renderLoaded();

    const quarantinedRow = screen.getByText('TK-Q').closest('tr');
    expect(within(quarantinedRow).getByRole('button', { name: '合格回库' }))
      .toBeInTheDocument();
    expect(within(quarantinedRow).getByRole('button', { name: '退厂' })).toBeInTheDocument();

    const normalRow = screen.getByText('TK-001').closest('tr');
    expect(within(normalRow).queryByRole('button', { name: '合格回库' })).toBeNull();
    expect(within(normalRow).queryByRole('button', { name: '退厂' })).toBeNull();
  });

  it('合格回库未选库位不发请求，选了以后 body 带 decision/reason/bin_id 并刷新列表', async () => {
    const dialog = await openQuarantineDialog('PASS');
    const listCallsBefore = listPathCalls().length;
    api.post.mockResolvedValue(okPost({ ticket: { ticket_id: 't-q', status: 'IN_STOCK' } }));

    fireEvent.change(within(dialog).getByLabelText('处置原因'), {
      target: { value: '质检通过' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认回库' }));

    expect(await within(dialog).findByText('请选择目标库位 → 选一个再提交。'))
      .toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();

    fireEvent.change(await within(dialog).findByLabelText('目标库位'), {
      target: { value: '6' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认回库' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0]).toEqual([
      '/shipyard/inbound/tickets/t-q/quarantine/release',
      { decision: 'PASS', reason: '质检通过', bin_id: 6 },
    ]);
    expect(await screen.findByText('已合格回库。')).toBeInTheDocument();
    await waitFor(() => expect(listPathCalls().length).toBeGreaterThan(listCallsBefore));
  });

  it('退厂不请求库位，body 只有 decision 与 reason', async () => {
    const dialog = await openQuarantineDialog('REJECT');
    api.post.mockResolvedValue(okPost({ ticket: { ticket_id: 't-q', status: 'CANCELLED' } }));

    expect(binsPathCalls()).toHaveLength(0);
    expect(within(dialog).queryByLabelText('目标库位')).toBeNull();
    fireEvent.change(within(dialog).getByLabelText('处置原因'), {
      target: { value: '供应商拉回' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认退厂' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0]).toEqual([
      '/shipyard/inbound/tickets/t-q/quarantine/release',
      { decision: 'REJECT', reason: '供应商拉回' },
    ]);
    expect(await screen.findByText('已退厂。')).toBeInTheDocument();
  });

  it('409 状态不符与 400 库位非法各用本地文案，不回显后端原文', async () => {
    const dialog = await openQuarantineDialog('PASS');
    fireEvent.change(within(dialog).getByLabelText('处置原因'), {
      target: { value: '质检通过' },
    });
    fireEvent.change(await within(dialog).findByLabelText('目标库位'), {
      target: { value: '6' },
    });

    api.post.mockResolvedValueOnce(failedPost('quarantine_state_conflict', 409));
    fireEvent.click(within(dialog).getByRole('button', { name: '确认回库' }));
    expect(await within(dialog).findByText('票货当前状态不能处置 → 刷新后查看状态。'))
      .toBeInTheDocument();

    api.post.mockResolvedValueOnce(failedPost('quarantine_release_bin_invalid', 400));
    fireEvent.click(within(dialog).getByRole('button', { name: '确认回库' }));
    expect(await within(dialog).findByText('目标库位不是普通区库位 → 重选库位。'))
      .toBeInTheDocument();
    expect(within(dialog).queryByText('quarantine_release_bin_invalid')).toBeNull();
  });

  it('只读角色看不到隔离处置列', async () => {
    authState.role = 'VIEWER';
    mockApi({ items: [quarantinedTicket], total: 1 });
    await renderLoaded();

    expect(screen.queryByRole('button', { name: '合格回库' })).toBeNull();
    expect(screen.queryByText('隔离处置')).toBeNull();
  });
});

describe('ShipyardInventory ticket split', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    warehouseState.warehouseId = 1;
    authState.role = 'ADMIN';
    window.localStorage.clear();
    await i18n.changeLanguage('zh-CN');
  });

  async function openSplitDialog(options = {}) {
    await renderAndOpenDetail({ detailStatus: 'IN_STOCK', ...options });
    fireEvent.click(await screen.findByRole('button', { name: '拆票' }));
    const heading = await screen.findByRole('heading', { name: '拆票 TK-001' });
    return heading.closest('.modal');
  }

  it('非可拆状态不显示拆票入口', async () => {
    mockApi({ detailStatus: 'EXPECTED' });
    render(<ShipyardInventory />);
    await screen.findAllByText('A / A 区');
    fireEvent.click(await screen.findByText('TK-001'));

    expect(await screen.findByText('票货 TK-001')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '拆票' })).toBeNull();
  });

  it('只读角色不显示拆票入口', async () => {
    authState.role = 'VIEWER';
    await renderAndOpenDetail({ detailStatus: 'IN_STOCK' });

    expect(screen.queryByRole('button', { name: '拆票' })).toBeNull();
  });

  it('全选被本地拦住，不发请求', async () => {
    const dialog = await openSplitDialog();

    fireEvent.click(within(dialog).getByLabelText('选择托 P-01'));
    fireEvent.click(within(dialog).getByLabelText('选择托 P-02'));
    fireEvent.click(within(dialog).getByRole('button', { name: '确认拆票' }));

    expect(await within(dialog).findByText('不能把整票拆空 → 至少留一托。'))
      .toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it('原因为空时前端拦截，不发请求', async () => {
    const dialog = await openSplitDialog();

    fireEvent.click(within(dialog).getByLabelText('选择托 P-01'));
    fireEvent.click(within(dialog).getByRole('button', { name: '确认拆票' }));

    expect(await within(dialog).findByText('请填写拆票原因 → 补全后再提交。'))
      .toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it('提交路径与 body 正确，body 只有 tag_suffixes 与 reason 两个键', async () => {
    const dialog = await openSplitDialog();
    api.post.mockResolvedValueOnce(okPost({
      split: { new_ticket_no: 'TK-001-2' },
      source_ticket: {},
      new_ticket: {},
    }));

    fireEvent.click(within(dialog).getByLabelText('选择托 P-01'));
    fireEvent.change(within(dialog).getByLabelText('拆票原因'), {
      target: { value: '  拆分急件  ' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认拆票' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    const [path, body] = api.post.mock.calls[0];
    expect(path).toBe('/shipyard/inbound/tickets/t-1/split');
    expect(body).toEqual({ tag_suffixes: ['P-01'], reason: '拆分急件' });
    expect(Object.keys(body)).toEqual(['tag_suffixes', 'reason']);
  });

  it('成功后关闭弹窗、提示新票号并刷新列表与详情', async () => {
    const dialog = await openSplitDialog();
    api.post.mockResolvedValueOnce(okPost({
      split: { new_ticket_no: 'TK-001-2' },
      source_ticket: {},
      new_ticket: {},
    }));
    expect(detailPathCalls().length).toBe(1);
    expect(listPathCalls().length).toBe(1);

    fireEvent.click(within(dialog).getByLabelText('选择托 P-01'));
    fireEvent.change(within(dialog).getByLabelText('拆票原因'), {
      target: { value: '拆分急件' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '确认拆票' }));

    expect(await screen.findByText('已拆票：新票 TK-001-2')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '拆票 TK-001' })).toBeNull();
    await waitFor(() => expect(detailPathCalls().length).toBe(2));
    await waitFor(() => expect(listPathCalls().length).toBe(2));
  });

  it('400 选择无效与 409 状态冲突各用本地文案，不回显后端原文', async () => {
    const dialog = await openSplitDialog();
    fireEvent.click(within(dialog).getByLabelText('选择托 P-01'));
    fireEvent.change(within(dialog).getByLabelText('拆票原因'), {
      target: { value: '拆分急件' },
    });

    api.post.mockResolvedValueOnce(failedPost('ticket_split_selection_invalid', 400));
    fireEvent.click(within(dialog).getByRole('button', { name: '确认拆票' }));
    expect(await within(dialog).findByText(
      '拆票选择无效 → 至少留一托、不要重复，且只能选本票的托。',
    )).toBeInTheDocument();
    expect(within(dialog).queryByText('ticket_split_selection_invalid')).toBeNull();

    api.post.mockResolvedValueOnce(failedPost('ticket_state_conflict', 409));
    fireEvent.click(within(dialog).getByRole('button', { name: '确认拆票' }));
    expect(await within(dialog).findByText(
      '票货当前状态不允许拆票 → 刷新后查看状态。',
    )).toBeInTheDocument();
    expect(within(dialog).queryByText('ticket_state_conflict')).toBeNull();
  });
});
