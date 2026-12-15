import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api.js', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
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

import { api } from '../api.js';
import ShipyardReports from '../pages/ShipyardReports.jsx';
import Sidebar from '../components/Sidebar.jsx';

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

const receivingPayload = {
  as_of: '2026-12-10',
  pending_ticket_count: 4,
  received_ticket_count_today: 7,
  shortage_ticket_count: 2,
  partial_replenishment_ticket_count: 1,
  open_exception_count: 3,
};

const undeliveredRowOverdue = {
  manifest_no: 'M-100',
  delivery_note_no: 'DN-100',
  manufacturer_name: '江南造船',
  ship_no: 'H9301',
  engineering_no: 'E-1',
  material_code: 'MAT-1',
  item_name: '船用支架',
  unit: '件',
  declared_quantity: '10.000',
  received_quantity: '6.000',
  pending_quantity: '4.000',
  expected_arrival_date: '2026-12-05',
  overdue_days: 5,
};

const undeliveredRowOnTime = {
  ...undeliveredRowOverdue,
  manifest_no: 'M-101',
  delivery_note_no: 'DN-101',
  ship_no: 'H9302',
  material_code: 'MAT-2',
  expected_arrival_date: '2026-12-20',
  overdue_days: 0,
};

const undeliveredPayload = {
  items: [undeliveredRowOverdue, undeliveredRowOnTime],
  total: 120,
  totals: {
    pending_ticket_count: 12,
    pending_quantity: '34.500',
    overdue_ticket_count: 2,
  },
};

const outboundPayload = {
  pending_task_count: 5,
  in_progress_order_count: 2,
  partial_order_count: 4,
  outbound_order_count: 9,
  loaded_order_count: 1,
  shortage_line_count: 3,
};

const byShipPayload = {
  ships: [
    { ship_no: 'H9301', ticket_count: 3, pallet_count: 5, on_hand_quantity: '12.500' },
    { ship_no: 'H9302', ticket_count: 1, pallet_count: 1, on_hand_quantity: '2.000' },
  ],
  totals: { ticket_count: 4, pallet_count: 6, on_hand_quantity: '14.500' },
};

const agingPayload = {
  items: [
    {
      exception_id: 'e-1',
      manifest_no: 'M-1',
      manufacturer_names: ['江南造船', '沪东中华'],
      open_days: 4,
      created_at: '2026-12-06T09:00:00',
      material_line_count: 2,
      rejected_quantity: '3.000',
    },
    {
      exception_id: 'e-2',
      manifest_no: 'M-2',
      manufacturer_names: null,
      open_days: 9,
      created_at: '2026-12-01T09:00:00',
      material_line_count: 1,
      rejected_quantity: '1.500',
    },
    {
      exception_id: 'e-3',
      manifest_no: 'M-3',
      manufacturer_name: '大连船舶',
      open_days: 2,
      created_at: '2026-12-08T09:00:00',
      material_line_count: 4,
      rejected_quantity: '0.000',
    },
  ],
  total: 3,
};

const countAccuracyPayload = {
  session_count: 2,
  variance_line_count: 3,
  variance_quantity_total: '4.000',
  adjustment_ledger_count: 5,
};

const qualityPayload = {
  manufacturers: [
    {
      manufacturer_name: '江南造船',
      received_ticket_count: 10,
      shortage_ticket_count: 2,
      shortage_quantity: '3.000',
      label_mismatch_count: 1,
      on_time_ticket_count: 6,
      late_ticket_count: 2,
    },
    {
      manufacturer_name: '沪东中华',
      received_ticket_count: 4,
      shortage_ticket_count: 0,
      shortage_quantity: '0.000',
      label_mismatch_count: 0,
      on_time_ticket_count: 0,
      late_ticket_count: 0,
    },
  ],
};

function defaultRoutes(url, overrides) {
  if (url.startsWith('/reports/receiving')) return okJson(overrides.receiving ?? receivingPayload);
  if (url.startsWith('/reports/undelivered')) {
    return okJson(overrides.undelivered ?? undeliveredPayload);
  }
  if (url.startsWith('/reports/outbound')) return okJson(overrides.outbound ?? outboundPayload);
  if (url.startsWith('/reports/by-ship')) return okJson(overrides.byShip ?? byShipPayload);
  if (url.startsWith('/reports/exception-aging')) return okJson(overrides.aging ?? agingPayload);
  if (url.startsWith('/reports/count-accuracy')) {
    return okJson(overrides.countAccuracy ?? countAccuracyPayload);
  }
  if (url.startsWith('/reports/quality')) return okJson(overrides.quality ?? qualityPayload);
  // Sidebar probes (only used by the navigation test).
  if (url.startsWith('/admin/settings/pos_activity_enabled')) {
    return okJson({ value: 'false' });
  }
  if (url.startsWith('/admin/dashboard')) return okJson({});
  return okJson({});
}

function mockApi(overrides = {}) {
  api.get.mockReset();
  api.get.mockImplementation((url) => defaultRoutes(url, overrides));
}

function reportCalls(prefix) {
  return api.get.mock.calls
    .map((call) => call[0])
    .filter((url) => typeof url === 'string' && url.startsWith(prefix));
}

async function renderLoaded() {
  render(
    <MemoryRouter>
      <ShipyardReports />
    </MemoryRouter>,
  );
  await screen.findByText('更新时间：2026-12-10');
}

function section(testId) {
  return screen.getByTestId(testId);
}

beforeEach(() => {
  warehouseState.warehouseId = 1;
  authState.role = 'ADMIN';
  mockApi();
});

describe('船厂报表页', () => {
  it('renders the six sections and the receiving cards', async () => {
    await renderLoaded();

    expect(screen.getByRole('heading', { name: '今日收货' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '未到货' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '今日出库' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '按船号库存' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '异常老化' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '盘点与质量' })).toBeInTheDocument();

    const receiving = within(section('report-section-receiving'));
    expect(receiving.getByText('待收货票数')).toBeInTheDocument();
    expect(receiving.getByText('4')).toBeInTheDocument();
    expect(receiving.getByText('今日已收票数')).toBeInTheDocument();
    expect(receiving.getByText('7')).toBeInTheDocument();
    expect(receiving.getByText('未关闭差异单')).toBeInTheDocument();
    expect(receiving.getByText('3')).toBeInTheDocument();

    // 更新时间取自 receiving.as_of，整页只有这一处。
    expect(screen.getByText('更新时间：2026-12-10')).toBeInTheDocument();
    expect(reportCalls('/reports/receiving')).toEqual(['/reports/receiving?warehouse_id=1']);
  });

  it('renders the undelivered columns, totals and the CSV export switch', async () => {
    await renderLoaded();

    const undelivered = within(section('report-section-undelivered'));
    expect(undelivered.getByText('清单号')).toBeInTheDocument();
    expect(undelivered.getByText('送货单号')).toBeInTheDocument();
    expect(undelivered.getByText('预计到货日')).toBeInTheDocument();
    expect(undelivered.getByText('逾期天数')).toBeInTheDocument();
    expect(undelivered.getByText('DN-100')).toBeInTheDocument();
    expect(
      undelivered.getByText('未到 12 票 · 未到数量 34.500 · 超时未到 2 票'),
    ).toBeInTheDocument();
    expect(undelivered.getByText('第 1 / 1 页（共 120 条）')).toBeInTheDocument();
    expect(undelivered.getByRole('button', { name: '导出 CSV' })).toBeInTheDocument();
    expect(reportCalls('/reports/undelivered')).toEqual([
      '/reports/undelivered?warehouse_id=1&limit=50&offset=0',
    ]);
  });

  it('flags only overdue rows with the danger tag', async () => {
    await renderLoaded();

    const undelivered = within(section('report-section-undelivered'));
    expect(undelivered.getByText('5 天').className).toContain('tag-danger');
    expect(undelivered.getByText('0 天').className).not.toContain('tag-danger');
  });

  it('loads more undelivered rows 50 at a time', async () => {
    await renderLoaded();

    const undelivered = within(section('report-section-undelivered'));
    fireEvent.click(undelivered.getByRole('button', { name: '加载更多（已显示 2 行）' }));

    await waitFor(() => {
      expect(reportCalls('/reports/undelivered')).toEqual([
        '/reports/undelivered?warehouse_id=1&limit=50&offset=0',
        '/reports/undelivered?warehouse_id=1&limit=100&offset=0',
      ]);
    });
  });

  it('renders the six outbound cards', async () => {
    await renderLoaded();

    const outbound = within(section('report-section-outbound'));
    expect(outbound.getByText('待出库任务')).toBeInTheDocument();
    expect(outbound.getByText('5')).toBeInTheDocument();
    expect(outbound.getByText('已装车单')).toBeInTheDocument();
    expect(outbound.getByText('1')).toBeInTheDocument();
    expect(outbound.getByText('缺货行')).toBeInTheDocument();
    expect(reportCalls('/reports/outbound')).toEqual(['/reports/outbound?warehouse_id=1']);
  });

  it('shows inventory by ship without any amount column', async () => {
    await renderLoaded();

    const byShip = within(section('report-section-by-ship'));
    expect(byShip.getByText('H9302')).toBeInTheDocument();
    expect(byShip.getByText('在库件数')).toBeInTheDocument();
    expect(byShip.getByText('12.500')).toBeInTheDocument();
    expect(byShip.getByText('合计：票 4 · 托盘 6 · 在库 14.500')).toBeInTheDocument();

    // D-22：报表不做金额，页面上不能出现「金额 / 单价」字样。
    const text = section('report-section-by-ship').textContent || '';
    expect(text).not.toContain('金额');
    expect(text).not.toContain('单价');
  });

  it('labels multi-manufacturer and unassigned exceptions and sorts by days open', async () => {
    await renderLoaded();

    const aging = within(section('report-section-aging'));
    expect(aging.getByText('多厂家')).toBeInTheDocument();
    expect(aging.getByText('未归属')).toBeInTheDocument();

    const rows = aging
      .getAllByRole('row')
      .slice(1)
      .map((row) => row.textContent || '');
    expect(rows[0]).toContain('M-2');
    expect(rows[0]).toContain('9');
    expect(rows[1]).toContain('M-1');
    expect(rows[2]).toContain('M-3');
  });

  it('computes the on-time rate and shows a dash when the denominator is zero', async () => {
    await renderLoaded();

    const quality = within(section('report-quality'));
    expect(quality.getByText('75.0%')).toBeInTheDocument();

    const rows = quality.getAllByRole('row');
    const unassigned = rows.find((row) => (row.textContent || '').includes('沪东中华'));
    const cells = within(unassigned).getAllByRole('cell');
    expect(cells[cells.length - 1].textContent).toBe('—');
  });

  it('renders the count accuracy block and the quality table', async () => {
    await renderLoaded();

    const count = within(section('report-count-accuracy'));
    expect(count.getByText('盘点单数')).toBeInTheDocument();
    expect(count.getByText('2')).toBeInTheDocument();
    expect(count.getByText('差异数量合计')).toBeInTheDocument();
    expect(count.getByText('4.000')).toBeInTheDocument();
    expect(count.getByText('调整流水条数')).toBeInTheDocument();

    expect(reportCalls('/reports/count-accuracy')).toEqual([
      '/reports/count-accuracy?warehouse_id=1&days=30',
    ]);
    expect(reportCalls('/reports/quality')).toEqual(['/reports/quality?warehouse_id=1']);
  });

  it('keeps a failing section local and retries just that section', async () => {
    let failing = true;
    api.get.mockImplementation((url) => {
      if (url.startsWith('/reports/receiving') && failing) return errorJson('internal_error');
      return defaultRoutes(url, {});
    });

    render(
      <MemoryRouter>
        <ShipyardReports />
      </MemoryRouter>,
    );

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('报表加载失败');
    // 其它区块不受影响。
    expect(within(section('report-section-outbound')).getByText('待出库任务')).toBeInTheDocument();

    failing = false;
    fireEvent.click(within(alert).getByRole('button', { name: '重试' }));

    await screen.findByText('更新时间：2026-12-10');
    expect(reportCalls('/reports/receiving')).toEqual([
      '/reports/receiving?warehouse_id=1',
      '/reports/receiving?warehouse_id=1',
    ]);
  });

  it('refetches on warehouse switch and drops the late response for the old warehouse', async () => {
    let resolveFirst;
    const firstResponse = new Promise((resolve) => {
      resolveFirst = () => resolve(okJson({ ...receivingPayload, as_of: '2026-01-01' }));
    });
    api.get.mockImplementation((url) => {
      if (url === '/reports/receiving?warehouse_id=1') return firstResponse;
      return defaultRoutes(url, {});
    });

    const { rerender } = render(
      <MemoryRouter>
        <ShipyardReports />
      </MemoryRouter>,
    );

    // Wait until the first (still pending) request is actually on the wire, so
    // this test really covers "late response for the old warehouse".
    await waitFor(() => {
      expect(reportCalls('/reports/receiving')).toEqual(['/reports/receiving?warehouse_id=1']);
    });

    warehouseState.warehouseId = 2;
    rerender(
      <MemoryRouter>
        <ShipyardReports />
      </MemoryRouter>,
    );

    await screen.findByText('更新时间：2026-12-10');
    expect(reportCalls('/reports/receiving')).toEqual([
      '/reports/receiving?warehouse_id=1',
      '/reports/receiving?warehouse_id=2',
    ]);

    await act(async () => {
      resolveFirst();
      await Promise.resolve();
    });

    expect(screen.getByText('更新时间：2026-12-10')).toBeInTheDocument();
    expect(screen.queryByText('更新时间：2026-01-01')).toBeNull();
  });

  it('keeps loading while a full page comes back and the response has no total', async () => {
    const rows = Array.from({ length: 50 }, (_, index) => ({
      ...undeliveredRowOnTime,
      delivery_note_no: `DN-${500 + index}`,
    }));
    mockApi({ undelivered: { items: rows, totals: {} } });

    await renderLoaded();

    const undelivered = within(section('report-section-undelivered'));
    fireEvent.click(undelivered.getByRole('button', { name: '加载更多（已显示 50 行）' }));

    await waitFor(() => {
      expect(reportCalls('/reports/undelivered')).toEqual([
        '/reports/undelivered?warehouse_id=1&limit=50&offset=0',
        '/reports/undelivered?warehouse_id=1&limit=100&offset=0',
      ]);
    });
  });

  it('shows the empty states when the report has no rows', async () => {
    mockApi({
      undelivered: { items: [], total: 0, totals: {} },
      aging: { items: [], total: 0 },
      quality: { manufacturers: [] },
      byShip: { ships: [], totals: null },
    });

    await renderLoaded();

    expect(within(section('report-section-undelivered')).getByText('暂无未到货清单')).toBeInTheDocument();
    expect(within(section('report-section-aging')).getByText('暂无未关闭差异单')).toBeInTheDocument();
    expect(within(section('report-quality')).getByText('暂无厂家质量数据')).toBeInTheDocument();
    expect(within(section('report-section-by-ship')).getByText('暂无在库票货')).toBeInTheDocument();
  });

  it('shows the navigation entry to managers only', async () => {
    const { rerender } = render(
      <MemoryRouter>
        <Sidebar />
      </MemoryRouter>,
    );

    const link = await screen.findByRole('link', { name: '船厂报表' });
    expect(link).toHaveAttribute('href', '/shipyard-reports');

    authState.role = 'USER';
    rerender(
      <MemoryRouter>
        <Sidebar />
      </MemoryRouter>,
    );

    expect(screen.queryByRole('link', { name: '船厂报表' })).toBeNull();
  });
});
