import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api.js', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    postForm: vi.fn(),
  },
}));

// The page is warehouse-scoped, so the hook has to be able to change value
// mid-test (the reversal UI must reset when the operator switches warehouse).
const mockWarehouse = vi.hoisted(() => ({ warehouseId: 1, listeners: new Set() }));

vi.mock('../warehouse.jsx', async () => {
  const React = await import('react');
  return {
    useWarehouse: () => {
      const [, bump] = React.useState(0);
      React.useEffect(() => {
        const listener = () => bump((value) => value + 1);
        mockWarehouse.listeners.add(listener);
        return () => mockWarehouse.listeners.delete(listener);
      }, []);
      return { warehouseId: mockWarehouse.warehouseId };
    },
  };
});

function switchWarehouse(warehouseId) {
  act(() => {
    mockWarehouse.warehouseId = warehouseId;
    mockWarehouse.listeners.forEach((listener) => listener());
  });
}

const mockRole = vi.hoisted(() => ({ role: 'ADMIN' }));

vi.mock('../auth.jsx', () => ({
  useAuth: () => ({ user: { role: mockRole.role } }),
}));

import { api } from '../api.js';
import ShipyardOutbound from '../pages/ShipyardOutbound.jsx';

function okJson(data) {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve(data),
  });
}

const formalManifests = { manifests: [] };
const formalOrders = { orders: [] };

const parsedManifest = {
  manifest_id: 'formal-parsed',
  manifest_no: 'OB-PARSED-001',
  factory_shipment_no: 'CX-PARSED',
  source_file_name: 'parsed.xlsx',
  line_count: 1,
  total_quantity: '4.000',
  status: 'PARSED',
  outbound_order_id: null,
  outbound_order_status: null,
};

const confirmedManifest = {
  ...parsedManifest,
  manifest_id: 'formal-confirmed',
  manifest_no: 'OB-CONFIRMED-002',
  factory_shipment_no: 'CX-CONFIRMED',
  source_file_name: 'confirmed.xlsx',
  status: 'CONFIRMED',
  outbound_order_id: 'order-confirmed',
  outbound_order_status: 'PENDING',
};

function mockFormalManifests(manifests) {
  vi.mocked(api.get).mockImplementation((path) => {
    if (path.startsWith('/shipyard/outbound/formal-manifests?')) {
      return okJson({ manifests });
    }
    if (path.includes('/outbound/orders')) return okJson(formalOrders);
    return okJson({});
  });
}

function formalListCalls() {
  return api.get.mock.calls.filter(
    ([path]) => path.startsWith('/shipyard/outbound/formal-manifests?'),
  ).length;
}

const formalDetail = {
  manifest: {
    manifest_id: 'formal-1',
    manifest_no: 'OB-20261027-001',
    factory_shipment_no: 'CX-20261027-001',
    source_file_name: '正式出库清单.xlsx',
    status: 'PARSED',
    metadata: { sheet_name: '出库清单' },
  },
  lines: [
    {
      line_id: 'formal-line-1',
      source_row_no: '1',
      ship_no: 'H9301',
      engineering_no: 'H9301',
      production_drawing_no: 'D-001',
      material_code: 'MAT-001',
      item_name: '船用支架',
      item_spec: 'S-100',
      demand_quantity: '4.000',
      allocated_quantity: '4.000',
      shortage_quantity: '0.000',
      unit: '件',
      match_status: 'READY',
      expected_tag_suffixes: ['1-1', '1-2'],
      tasks: [
        {
          ticket_id: 'ticket-1',
          ticket_no: 'T-001',
          available_quantity: '4.000',
          location_path_snapshot: 'A 区 / A1',
          tag_suffixes: ['1-1', '1-2'],
        },
      ],
    },
  ],
  order: null,
  validation: {
    blocking_errors: [],
    summary: {
      line_count: 1,
      task_count: 1,
      shortage_line_count: 0,
      total_shortage_quantity: '0.000',
    },
  },
};

async function openManualDialog() {
  await screen.findByText('导入正式出库清单');
  fireEvent.click(screen.getByRole('button', { name: '手工出库单' }));
  const heading = screen.getByRole('heading', { name: '新建手工出库单' });
  return heading.closest('.modal');
}

function fillManualHeader(dialog, { shipmentNo } = {}) {
  if (shipmentNo !== undefined) {
    fireEvent.change(within(dialog).getByLabelText('船厂出货单号'), {
      target: { value: shipmentNo },
    });
  }
}

function fillManualLine(dialog, row, values) {
  for (const [label, value] of Object.entries(values)) {
    fireEvent.change(within(dialog).getByLabelText(`${label} ${row}`), {
      target: { value },
    });
  }
}

const requiredManualLine = {
  船号: 'H9301',
  制作图号: 'D-001',
  物料编码: 'MAT-001',
  品名: '船用支架',
  需求数量: '4',
};

function manualDetailFixture({
  manifestId = 'manual-1',
  manifestNo = 'OB-MANUAL-1',
  materialCode = 'MAT-MANUAL',
} = {}) {
  return {
    manifest: {
      manifest_id: manifestId,
      manifest_no: manifestNo,
      factory_shipment_no: 'CX-MANUAL',
      source_file_name: 'manual',
      status: 'PARSED',
    },
    lines: [{
      line_id: `${manifestId}-line-1`,
      source_row_no: '1',
      ship_no: 'H9301',
      engineering_no: 'E-01',
      production_drawing_no: 'D-001',
      material_code: materialCode,
      item_name: '手工物料',
      item_spec: 'S-9',
      demand_quantity: '4.000',
      allocated_quantity: '0.000',
      shortage_quantity: '4.000',
      unit: '件',
      match_status: 'SHORTAGE',
      expected_tag_suffixes: [],
      tasks: [],
    }],
    validation: {
      blocking_errors: [],
      summary: {
        line_count: 1,
        task_count: 0,
        shortage_line_count: 1,
        total_shortage_quantity: '4.000',
      },
    },
  };
}

function mockManualWorkspace(detail) {
  vi.mocked(api.get).mockImplementation((path) => {
    if (path === `/shipyard/outbound/formal-manifests/${detail.manifest.manifest_id}`) {
      return okJson(detail);
    }
    if (path.startsWith('/shipyard/outbound/formal-manifests?')) {
      return okJson({ manifests: [detail.manifest] });
    }
    if (path.includes('/outbound/orders')) return okJson({ orders: [] });
    return okJson({});
  });
}

function mockPhotoOrder(tasks) {
  const order = {
    outbound_order_id: 'order-photo',
    outbound_order_no: 'OUT-PHOTO',
    factory_shipment_no: 'CX-PHOTO',
    line_count: tasks.length,
    task_count: tasks.length,
    pending_task_count: tasks.length,
    total_required_quantity: '4.000',
    total_fulfilled_quantity: '0.000',
    status: 'PENDING',
  };
  const detail = {
    order: {
      outbound_order_id: 'order-photo',
      outbound_order_no: 'OUT-PHOTO',
      factory_shipment_no: 'CX-PHOTO',
      status: 'PENDING',
    },
    summary: {
      pending_task_count: tasks.length,
      outbound_task_count: 0,
    },
    tasks,
  };
  vi.mocked(api.get).mockImplementation((path) => {
    if (path.includes('/outbound/orders/order-photo')) return okJson(detail);
    if (path.includes('formal-manifests')) return okJson(formalManifests);
    if (path.includes('/outbound/orders')) return okJson({ orders: [order] });
    return okJson({});
  });
}

function photoTask(pallets) {
  return {
    task_id: 'task-photo',
    source_row_no: '1',
    material_code: 'MAT-PHOTO',
    item_name: '带照片托盘',
    item_spec: 'S-2',
    ticket_no: 'TICKET-PHOTO',
    location_path_snapshot: 'B 区 / B1',
    planned_quantity: '2.000',
    expected_tag_suffixes: ['2-1', '2-2'],
    status: 'PENDING',
    confirmation: null,
    pallets,
  };
}

const twoPhotoPallets = [
  {
    pallet_id: 'pallet-a',
    tag_suffix: '2-1',
    batch_no: 'BATCH-A',
    factory_pallet_no: 'FP-A',
    installation_pallet_no: 'IP-A',
    status: 'PENDING',
    photo_id: 'photo-a',
    photo_created_at: '2026-10-27T08:00:00+08:00',
  },
  {
    pallet_id: 'pallet-b',
    tag_suffix: '2-2',
    batch_no: 'BATCH-B',
    factory_pallet_no: 'FP-B',
    installation_pallet_no: 'IP-B',
    status: 'PENDING',
    photo_id: 'photo/b',
    photo_created_at: null,
  },
];

// --- Change orders (B47) ---------------------------------------------------
// A parent manifest's detail lines carry every manual-entry column, so the
// change dialog can be seeded from them without another endpoint.
function changeLine(overrides = {}) {
  return {
    source_row_no: '1',
    ship_no: 'H9301',
    engineering_no: 'E-01',
    production_drawing_no: 'D-001',
    manufacturer_name: '江南船厂',
    material_code: 'MAT-001',
    item_name: '船用支架',
    item_spec: 'S-100',
    demand_quantity: '4.000',
    unit: '件',
    demand_date: '2026-10-27',
    expected_pallet_count: 2,
    allocated_quantity: '4.000',
    shortage_quantity: '0.000',
    match_status: 'READY',
    expected_tag_suffixes: [],
    tasks: [],
    ...overrides,
  };
}

function changeDetail({
  manifestId = 'change-parent',
  manifestNo = 'OB-PARENT-001',
  status = 'PARSED',
  parent = null,
  children = [],
  lines = [changeLine()],
} = {}) {
  return {
    manifest: {
      manifest_id: manifestId,
      manifest_no: manifestNo,
      factory_shipment_no: `CX-${manifestNo}`,
      source_file_name: `${manifestNo}.xlsx`,
      status,
    },
    lines: lines.map((line, index) => ({
      line_id: `${manifestId}-line-${index + 1}`,
      ...line,
    })),
    order: null,
    change: { parent, children },
    validation: {
      blocking_errors: [],
      summary: {
        line_count: lines.length,
        task_count: 0,
        shortage_line_count: 0,
        total_shortage_quantity: '0.000',
      },
    },
  };
}

function mockManifestWorkspace(details, { listItems = [] } = {}) {
  vi.mocked(api.get).mockImplementation((path) => {
    const detailMatch = path.match(
      /^\/shipyard\/outbound\/formal-manifests\/([^/?]+)$/,
    );
    if (detailMatch) return okJson(details[detailMatch[1]] || {});
    if (path.startsWith('/shipyard/outbound/formal-manifests?')) {
      return okJson({ manifests: listItems });
    }
    if (path.includes('/outbound/reversals?')) return okJson({ items: [], total: 0 });
    if (path.includes('/outbound/orders')) return okJson({ orders: [] });
    return okJson({});
  });
}

async function openManifestDetail(parentDetail) {
  mockManifestWorkspace(
    { [parentDetail.manifest.manifest_id]: parentDetail },
    { listItems: [parentDetail.manifest] },
  );
  render(<ShipyardOutbound />);
  await screen.findByText('导入正式出库清单');
  fireEvent.click(await screen.findByRole('button', { name: '查看' }));
  await screen.findByRole('heading', {
    name: `正式出库清单预览 · ${parentDetail.manifest.manifest_no}`,
  });
}

async function openChangeDialog(parentDetail) {
  await openManifestDetail(parentDetail);
  fireEvent.click(screen.getByRole('button', { name: '生成变更单' }));
  const heading = screen.getByRole('heading', { name: '生成变更单' });
  return heading.closest('.modal');
}

describe('ShipyardOutbound', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockRole.role = 'ADMIN';
    mockWarehouse.warehouseId = 1;
    vi.mocked(api.get).mockImplementation((path) => {
      if (path.endsWith('/formal-manifests/formal-1')) {
        return okJson(formalDetail);
      }
      if (path.includes('formal-manifests')) return okJson(formalManifests);
      if (path.includes('/outbound/reversals?')) return okJson({ items: [], total: 0 });
      if (path.includes('/outbound/orders')) return okJson(formalOrders);
      return okJson({});
    });
  });

  it('loads only the formal outbound queues', async () => {
    render(<ShipyardOutbound />);

    expect(await screen.findByText('还没有正式出库清单 → 在上方导入船厂发货 .xlsx。')).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(
      '/shipyard/outbound/formal-manifests?warehouse_id=1',
    );
    expect(api.get).toHaveBeenCalledWith(
      '/shipyard/outbound/orders?warehouse_id=1',
    );
    expect(api.get).toHaveBeenCalledTimes(2);
  });

  it('uploads a formal outbound workbook and shows material identity', async () => {
    vi.mocked(api.postForm).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve(formalDetail),
    });
    const { container } = render(<ShipyardOutbound />);
    await screen.findByText('导入正式出库清单');

    fireEvent.change(container.querySelector('#shipyard-formal-outbound-file'), {
      target: {
        files: [
          new File(['xlsx'], 'formal.xlsx', {
            type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
          }),
        ],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: '识别并匹配库存' }));

    await waitFor(() => {
      expect(api.postForm).toHaveBeenCalledWith(
        '/shipyard/outbound/formal-manifests/preview',
        expect.any(FormData),
      );
    });
    expect(await screen.findByText('MAT-001')).toBeInTheDocument();
    expect(screen.getByText('A 区 / A1')).toBeInTheDocument();
  });

  it('keeps the generated order visible after confirmation', async () => {
    vi.mocked(api.postForm).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve(formalDetail),
    });
    vi.mocked(api.post).mockResolvedValue({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        order: {
          outbound_order_id: 'formal-order-1',
          outbound_order_no: 'OUT-FORMAL-1',
          factory_shipment_no: 'CX-20261027-001',
          status: 'PENDING',
        },
        summary: {
          task_count: 1,
          pending_task_count: 1,
          outbound_task_count: 0,
          shortage_line_count: 0,
        },
        tasks: [],
      }),
    });
    const { container } = render(<ShipyardOutbound />);
    await screen.findByText('导入正式出库清单');
    fireEvent.change(container.querySelector('#shipyard-formal-outbound-file'), {
      target: {
        files: [
          new File(['xlsx'], 'formal.xlsx', {
            type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
          }),
        ],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: '识别并匹配库存' }));
    fireEvent.click(await screen.findByRole('button', {
      name: '确认并生成正式出库单',
    }));

    expect(await screen.findByText('正式出库单 · OUT-FORMAL-1'))
      .toBeInTheDocument();
  });

  it('does not confirm a preview with blocking errors', async () => {
    vi.mocked(api.postForm).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve({
        ...formalDetail,
        validation: {
          ...formalDetail.validation,
          blocking_errors: [{
            code: 'BINDING_CONFIGURATION_REQUIRED',
            message: '项目绑定配置缺失',
          }],
        },
      }),
    });
    const { container } = render(<ShipyardOutbound />);
    await screen.findByText('导入正式出库清单');

    fireEvent.change(container.querySelector('#shipyard-formal-outbound-file'), {
      target: {
        files: [
          new File(['xlsx'], 'blocked.xlsx', {
            type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
          }),
        ],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: '识别并匹配库存' }));

    expect(await screen.findByText('BINDING_CONFIGURATION_REQUIRED'))
      .toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: '确认并生成正式出库单' }),
    ).toBeDisabled();
    expect(screen.getByRole('link', { name: '去处理船号与区域绑定' }))
      .toHaveAttribute('href', '/shipyard-settings');
  });

  it('refreshes an open outbound order after field work changes state', async () => {
    let fieldWorkComplete = false;
    const pendingOrder = {
      outbound_order_id: 'order-live',
      outbound_order_no: 'OUT-LIVE',
      factory_shipment_no: 'CX-LIVE',
      line_count: 1,
      task_count: 1,
      pending_task_count: 1,
      total_required_quantity: '4.000',
      total_fulfilled_quantity: '0.000',
      status: 'PENDING',
    };
    const orderDetail = () => ({
      order: {
        outbound_order_id: 'order-live',
        outbound_order_no: 'OUT-LIVE',
        factory_shipment_no: 'CX-LIVE',
        status: fieldWorkComplete ? 'LOADED' : 'PENDING',
      },
      summary: {
        pending_task_count: fieldWorkComplete ? 0 : 1,
        outbound_task_count: fieldWorkComplete ? 1 : 0,
      },
      tasks: [{
        task_id: 'task-live',
        source_row_no: '1',
        material_code: 'MAT-LIVE',
        item_name: '现场物料',
        item_spec: 'S-1',
        ticket_no: 'TICKET-LIVE',
        location_path_snapshot: 'A 区 / A1',
        planned_quantity: '4.000',
        expected_tag_suffixes: ['1-1'],
        status: fieldWorkComplete ? 'OUTBOUND' : 'PENDING',
        confirmation: fieldWorkComplete
          ? {
            outbound_by: 'field-operator',
            outbound_at: '2026-10-27T12:00:00+08:00',
          }
          : null,
      }],
    });
    vi.mocked(api.get).mockImplementation((path) => {
      if (path.includes('/outbound/orders/order-live')) {
        return okJson(orderDetail());
      }
      if (path.includes('formal-manifests')) return okJson(formalManifests);
      if (path.includes('/outbound/orders')) {
        return okJson({ orders: [pendingOrder] });
      }
      return okJson({});
    });

    render(<ShipyardOutbound />);
    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    expect(await screen.findByText('正式出库单 · OUT-LIVE')).toBeInTheDocument();

    fieldWorkComplete = true;
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));

    expect(await screen.findByText(/field-operator/)).toBeInTheDocument();
  });

  it('PARSED 清单对写权限角色显示作废，非 PARSED 与只读角色不显示', async () => {
    mockFormalManifests([parsedManifest, confirmedManifest]);
    const { unmount } = render(<ShipyardOutbound />);

    expect(await screen.findByText('OB-PARSED-001')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: '作废' })).toHaveLength(1);
    unmount();

    mockRole.role = 'RECEIVER';
    vi.clearAllMocks();
    mockFormalManifests([parsedManifest]);
    render(<ShipyardOutbound />);

    expect(await screen.findByText('OB-PARSED-001')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '作废' })).toBeNull();
  });

  it('作废原因为空时不发请求并在弹窗内提示', async () => {
    mockFormalManifests([parsedManifest]);
    render(<ShipyardOutbound />);

    fireEvent.click(await screen.findByRole('button', { name: '作废' }));
    fireEvent.click(screen.getByRole('button', { name: '确认作废' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(screen.getByText('请填写作废原因 → 补全后再提交。')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: '作废正式出库清单' }),
    ).toBeInTheDocument();
  });

  it('提交作废带原因，成功后关闭弹窗、刷新清单并提示', async () => {
    mockFormalManifests([parsedManifest]);
    vi.mocked(api.post).mockResolvedValue(okJson({}));
    render(<ShipyardOutbound />);
    await screen.findByText('OB-PARSED-001');
    expect(formalListCalls()).toBe(1);

    fireEvent.click(screen.getByRole('button', { name: '作废' }));
    fireEvent.change(screen.getByLabelText('作废原因'), {
      target: { value: '  船厂取消发货  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认作废' }));

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/shipyard/outbound/formal-manifests/formal-parsed/void',
        { reason: '船厂取消发货' },
      );
    });
    await waitFor(() => expect(formalListCalls()).toBe(2));
    expect(
      screen.queryByRole('heading', { name: '作废正式出库清单' }),
    ).toBeNull();
    expect(
      await screen.findByText('出库清单 OB-PARSED-001 已作废。'),
    ).toBeInTheDocument();
  });

  it('作废冲突显示可读中文，不透传后端原文', async () => {
    mockFormalManifests([parsedManifest]);
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_manifest_state_conflict',
        message: 'manifest is not in PARSED state',
      }),
    });
    render(<ShipyardOutbound />);

    fireEvent.click(await screen.findByRole('button', { name: '作废' }));
    fireEvent.change(screen.getByLabelText('作废原因'), {
      target: { value: '船厂取消发货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认作废' }));

    expect(
      await screen.findByText('只有尚未生成出库单的出库清单可以作废 → 刷新后重试。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/manifest is not in PARSED state/)).toBeNull();
    expect(
      screen.getByRole('heading', { name: '作废正式出库清单' }),
    ).toBeInTheDocument();
  });

  it('有照片托盘的任务显示照片数量按钮，弹窗按托盘渲染图片', async () => {
    mockPhotoOrder([photoTask(twoPhotoPallets)]);
    render(<ShipyardOutbound />);

    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    await screen.findByText('正式出库单 · OUT-PHOTO');

    fireEvent.click(screen.getByRole('button', { name: '照片 2' }));

    expect(
      await screen.findByRole('heading', { name: '票货照片' }),
    ).toBeInTheDocument();
    const images = screen.getAllByRole('img');
    expect(images).toHaveLength(2);
    expect(images[0]).toHaveAttribute(
      'src',
      '/api/shipyard/outbound/photos/photo-a',
    );
    expect(images[1]).toHaveAttribute(
      'src',
      '/api/shipyard/outbound/photos/photo%2Fb',
    );
    expect(screen.getByText(/BATCH-A/)).toBeInTheDocument();
  });

  it('无照片任务显示无照片且不显示照片入口', async () => {
    mockPhotoOrder([
      photoTask([
        { ...twoPhotoPallets[0], photo_id: null, photo_created_at: null },
        { ...twoPhotoPallets[1], photo_id: null, photo_created_at: null },
      ]),
    ]);
    render(<ShipyardOutbound />);

    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    await screen.findByText('正式出库单 · OUT-PHOTO');

    expect(screen.getByText('无照片')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /照片/ })).toBeNull();
    expect(screen.queryByRole('heading', { name: '票货照片' })).toBeNull();
  });

  it('单张图片加载失败时显示占位且不影响其它照片', async () => {
    mockPhotoOrder([photoTask(twoPhotoPallets)]);
    render(<ShipyardOutbound />);

    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    await screen.findByText('正式出库单 · OUT-PHOTO');
    fireEvent.click(screen.getByRole('button', { name: '照片 2' }));
    await screen.findByRole('heading', { name: '票货照片' });

    fireEvent.error(screen.getAllByRole('img')[0]);

    expect(await screen.findByText('图片无法加载')).toBeInTheDocument();
    const remaining = screen.getAllByRole('img');
    expect(remaining).toHaveLength(1);
    expect(remaining[0]).toHaveAttribute(
      'src',
      '/api/shipyard/outbound/photos/photo%2Fb',
    );
  });

  it('关闭照片弹窗后重新打开会重置失败占位', async () => {
    mockPhotoOrder([photoTask(twoPhotoPallets)]);
    render(<ShipyardOutbound />);

    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    await screen.findByText('正式出库单 · OUT-PHOTO');
    fireEvent.click(screen.getByRole('button', { name: '照片 2' }));
    await screen.findByRole('heading', { name: '票货照片' });
    fireEvent.error(screen.getAllByRole('img')[0]);
    expect(await screen.findByText('图片无法加载')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(screen.queryByRole('heading', { name: '票货照片' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '照片 2' }));
    expect(
      await screen.findByRole('heading', { name: '票货照片' }),
    ).toBeInTheDocument();
    expect(screen.queryByText('图片无法加载')).toBeNull();
    expect(screen.getAllByRole('img')).toHaveLength(2);
  });

  it('混合托盘中只有带照片的托盘计入照片数量', async () => {
    mockPhotoOrder([
      photoTask([
        twoPhotoPallets[0],
        { ...twoPhotoPallets[1], photo_id: null, photo_created_at: null },
      ]),
    ]);
    render(<ShipyardOutbound />);

    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    await screen.findByText('正式出库单 · OUT-PHOTO');

    fireEvent.click(screen.getByRole('button', { name: '照片 1' }));
    await screen.findByRole('heading', { name: '票货照片' });

    const images = screen.getAllByRole('img');
    expect(images).toHaveLength(1);
    expect(images[0]).toHaveAttribute(
      'src',
      '/api/shipyard/outbound/photos/photo-a',
    );
  });

  it('切换到另一个任务的照片弹窗会清空失败占位', async () => {
    const secondTask = {
      ...photoTask([
        {
          ...twoPhotoPallets[0],
          pallet_id: 'pallet-c',
          tag_suffix: '3-1',
          photo_id: 'photo-c',
        },
      ]),
      task_id: 'task-photo-b',
      source_row_no: '2',
      material_code: 'MAT-PHOTO-B',
      ticket_no: 'TICKET-PHOTO-B',
    };
    mockPhotoOrder([photoTask(twoPhotoPallets), secondTask]);
    render(<ShipyardOutbound />);

    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    await screen.findByText('正式出库单 · OUT-PHOTO');

    fireEvent.click(screen.getByRole('button', { name: '照片 2' }));
    await screen.findByRole('heading', { name: '票货照片' });
    fireEvent.error(screen.getAllByRole('img')[0]);
    expect(await screen.findByText('图片无法加载')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(screen.queryByRole('heading', { name: '票货照片' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '照片 1' }));
    await screen.findByRole('heading', { name: '票货照片' });
    expect(screen.queryByText('图片无法加载')).toBeNull();
    const images = screen.getAllByRole('img');
    expect(images).toHaveLength(1);
    expect(images[0]).toHaveAttribute(
      'src',
      '/api/shipyard/outbound/photos/photo-c',
    );
  });

  it('手工出库单弹窗可添加和删除明细行并关闭', async () => {
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    expect(
      within(dialog).getAllByRole('button', { name: /删除第/ }),
    ).toHaveLength(1);

    fireEvent.click(within(dialog).getByRole('button', { name: '添加一行' }));
    expect(
      within(dialog).getAllByRole('button', { name: /删除第/ }),
    ).toHaveLength(2);

    fireEvent.click(within(dialog).getByRole('button', { name: '删除第 2 行' }));
    expect(
      within(dialog).getAllByRole('button', { name: /删除第/ }),
    ).toHaveLength(1);

    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(screen.queryByRole('heading', { name: '新建手工出库单' })).toBeNull();
  });

  it('删除全部明细行后提交提示至少一行且不发请求', async () => {
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fireEvent.click(within(dialog).getByRole('button', { name: '删除第 1 行' }));
    expect(
      within(dialog).queryByRole('button', { name: /删除第/ }),
    ).toBeNull();

    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(
      within(dialog).getByText('请至少添加一行明细 → 点「添加一行」。'),
    ).toBeInTheDocument();
  });

  it('提交手工出库单时按契约发送 body', async () => {
    const detail = manualDetailFixture({
      manifestId: 'manual-contract',
      manifestNo: 'OB-CONTRACT-1',
    });
    mockManualWorkspace(detail);
    vi.mocked(api.post).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve(detail),
    });
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fillManualLine(dialog, 1, {
      ...requiredManualLine,
      工程号: 'E-01',
      厂家: '江南船厂',
      规格: 'S-100',
      单位: '件',
      需求日期: '2026-10-27',
      预计托盘数: '2',
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    const [path, body] = api.post.mock.calls[0];
    expect(path).toBe('/shipyard/outbound/manual-manifests');
    expect(body.warehouse_id).toBe(1);
    expect(body.factory_shipment_no).toBe('CX-20261027-001');
    expect(body.manifest_no).toBeUndefined();
    expect(Object.keys(body.lines[0]).sort()).toEqual([
      'demand_date',
      'demand_quantity',
      'engineering_no',
      'expected_pallet_count',
      'item_name',
      'item_spec',
      'manufacturer_name',
      'material_code',
      'production_drawing_no',
      'ship_no',
      'unit',
    ].sort());
    expect(typeof body.lines[0].demand_quantity).toBe('string');
    expect(body.lines[0].demand_quantity).toBe('4');
    expect(body.lines[0].expected_pallet_count).toBe(2);
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: '新建手工出库单' })).toBeNull();
    });
  });

  it('缺船号时不发请求并在弹窗内定位提示', async () => {
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fillManualLine(dialog, 1, {
      制作图号: 'D-001',
      物料编码: 'MAT-001',
      品名: '船用支架',
      需求数量: '4',
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(
      within(dialog).getByText('第 1 行：船号不能为空 → 补全后再提交。'),
    ).toBeInTheDocument();
    expect(within(dialog).getByLabelText('船号 1'))
      .toHaveAttribute('aria-invalid', 'true');
    expect(within(dialog).getByLabelText('船号 1')).toHaveFocus();
  });

  it('需求数量为 0 时不发请求并提示', async () => {
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fillManualLine(dialog, 1, { ...requiredManualLine, 需求数量: '0' });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(
      within(dialog).getByText('第 1 行：需求数量必须是大于 0 的数字 → 修改后再提交。'),
    ).toBeInTheDocument();
    expect(within(dialog).getByLabelText('需求数量 1'))
      .toHaveAttribute('aria-invalid', 'true');
  });

  it('手工出库单创建成功后关闭弹窗、刷新清单并加载新详情', async () => {
    const created = {
      manifest: {
        manifest_id: 'manual-1',
        manifest_no: 'OB-MANUAL-1',
        factory_shipment_no: 'CX-MANUAL',
        source_file_name: 'manual',
        status: 'PARSED',
      },
      lines: [],
      validation: {
        blocking_errors: [],
        summary: {
          line_count: 1,
          task_count: 0,
          shortage_line_count: 1,
          total_shortage_quantity: '4.000',
        },
      },
    };
    const manualDetail = {
      manifest: created.manifest,
      lines: [{
        line_id: 'manual-line-1',
        source_row_no: '1',
        ship_no: 'H9301',
        engineering_no: 'E-01',
        production_drawing_no: 'D-001',
        material_code: 'MAT-MANUAL',
        item_name: '手工物料',
        item_spec: 'S-9',
        demand_quantity: '4.000',
        allocated_quantity: '0.000',
        shortage_quantity: '4.000',
        unit: '件',
        match_status: 'SHORTAGE',
        expected_tag_suffixes: [],
        tasks: [],
      }],
      validation: {
        blocking_errors: [],
        summary: {
          line_count: 1,
          task_count: 0,
          shortage_line_count: 1,
          total_shortage_quantity: '4.000',
        },
      },
    };
    vi.mocked(api.post).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve(created),
    });
    vi.mocked(api.get).mockImplementation((path) => {
      if (path === '/shipyard/outbound/formal-manifests/manual-1') {
        return okJson(manualDetail);
      }
      if (path.startsWith('/shipyard/outbound/formal-manifests?')) {
        return okJson({ manifests: [created.manifest] });
      }
      if (path.includes('/outbound/orders')) return okJson({ orders: [] });
      return okJson({});
    });
    render(<ShipyardOutbound />);
    await screen.findByText('导入正式出库清单');
    expect(formalListCalls()).toBe(1);

    const dialog = await openManualDialog();
    fillManualHeader(dialog, { shipmentNo: 'CX-MANUAL' });
    fillManualLine(dialog, 1, requiredManualLine);
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith(
        '/shipyard/outbound/formal-manifests/manual-1',
      );
    });
    await waitFor(() => expect(formalListCalls()).toBe(2));
    expect(await screen.findByText('MAT-MANUAL')).toBeInTheDocument();
    expect(
      screen.getByText('手工出库单 OB-MANUAL-1 已创建。'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '新建手工出库单' })).toBeNull();
  });

  it('手工出库单冲突显示本地中文，不透传后端原文', async () => {
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({ message: 'server exploded' }),
    });
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fillManualLine(dialog, 1, requiredManualLine);
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    expect(
      await within(dialog).findByText('单号已存在 → 换一个单号。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/server exploded/)).toBeNull();
    expect(
      screen.getByRole('heading', { name: '新建手工出库单' }),
    ).toBeInTheDocument();
  });

  it('手工出库单校验失败显示本地中文，不透传后端原文', async () => {
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 422,
      json: () => Promise.resolve({ message: 'server exploded' }),
    });
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fillManualLine(dialog, 1, requiredManualLine);
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    expect(
      await within(dialog).findByText('校验失败 → 检查必填项与数量后重试。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/server exploded/)).toBeNull();
  });

  it('无写权限角色不显示手工出库单入口', async () => {
    mockRole.role = 'VIEWER';
    render(<ShipyardOutbound />);

    expect(await screen.findByText('导入正式出库清单')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '手工出库单' })).toBeNull();
  });

  it('manifest_no 有值时发送，未填的可选字段不出现在 body', async () => {
    const detail = manualDetailFixture({
      manifestId: 'manual-optional',
      manifestNo: 'OB-OPTIONAL-1',
    });
    mockManualWorkspace(detail);
    vi.mocked(api.post).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve(detail),
    });
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-OPTIONAL' });
    fireEvent.change(within(dialog).getByLabelText('出库清单号'), {
      target: { value: 'MAN-OPTIONAL' },
    });
    fillManualLine(dialog, 1, requiredManualLine);
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    const [, body] = api.post.mock.calls[0];
    expect(body.manifest_no).toBe('MAN-OPTIONAL');
    expect(body.lines[0]).not.toHaveProperty('expected_pallet_count');
    expect(body.lines[0]).not.toHaveProperty('engineering_no');
    expect(body.lines[0]).not.toHaveProperty('demand_date');
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: '新建手工出库单' })).toBeNull();
    });
  });

  it('无创建权限显示本地中文，不透传后端原文', async () => {
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 403,
      json: () => Promise.resolve({ message: 'server exploded' }),
    });
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fillManualLine(dialog, 1, requiredManualLine);
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    expect(
      await within(dialog).findByText('当前账号没有创建手工出库单的权限 → 联系管理员开通权限。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/server exploded/)).toBeNull();
  });

  it('提交中禁用提交按钮且双击只发一次请求', async () => {
    vi.mocked(api.post).mockReturnValue(new Promise(() => {}));
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fillManualLine(dialog, 1, requiredManualLine);
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    const submitting = await within(dialog)
      .findByRole('button', { name: '提交中…' });
    expect(submitting).toBeDisabled();
    fireEvent.click(submitting);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it('数量格式或预计托盘数不合法时不发请求', async () => {
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-20261027-001' });
    fillManualLine(dialog, 1, { ...requiredManualLine, 需求数量: '1e3' });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));
    expect(api.post).not.toHaveBeenCalled();
    expect(
      within(dialog).getByText('第 1 行：需求数量必须是大于 0 的数字 → 修改后再提交。'),
    ).toBeInTheDocument();

    fillManualLine(dialog, 1, { 需求数量: '4.0000' });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));
    expect(api.post).not.toHaveBeenCalled();

    fillManualLine(dialog, 1, { 需求数量: '4', 预计托盘数: '0' });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));
    expect(api.post).not.toHaveBeenCalled();
    expect(
      within(dialog).getByText('第 1 行：预计托盘数必须是大于 0 的整数 → 修改后再提交。'),
    ).toBeInTheDocument();
    expect(within(dialog).getByLabelText('预计托盘数 1'))
      .toHaveAttribute('aria-invalid', 'true');
  });

  it('创建成功但详情加载失败时提示错误且不显示成功', async () => {
    const detail = manualDetailFixture({
      manifestId: 'manual-detail-fail',
      manifestNo: 'OB-DETAIL-FAIL',
    });
    vi.mocked(api.post).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve(detail),
    });
    vi.mocked(api.get).mockImplementation((path) => {
      if (path === '/shipyard/outbound/formal-manifests/manual-detail-fail') {
        return okJson({});
      }
      if (path.startsWith('/shipyard/outbound/formal-manifests?')) {
        return okJson({ manifests: [detail.manifest] });
      }
      if (path.includes('/outbound/orders')) return okJson({ orders: [] });
      return okJson({});
    });
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-DETAIL-FAIL' });
    fillManualLine(dialog, 1, requiredManualLine);
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    expect(
      await screen.findByText('无法读取正式出库清单 → 点「刷新」重试。'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('手工出库单 OB-DETAIL-FAIL 已创建。'),
    ).toBeNull();
  });

  it('创建成功但缺少清单 ID 时提示部分成功且不显示成功', async () => {
    vi.mocked(api.post).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve({
        manifest: { manifest_no: 'OB-PARTIAL-1' },
        lines: [],
        validation: { blocking_errors: [], summary: { line_count: 0 } },
      }),
    });
    render(<ShipyardOutbound />);
    const dialog = await openManualDialog();

    fillManualHeader(dialog, { shipmentNo: 'CX-PARTIAL' });
    fillManualLine(dialog, 1, requiredManualLine);
    fireEvent.click(within(dialog).getByRole('button', { name: '提交' }));

    expect(
      await screen.findByText('出库清单已创建，但未能加载最新清单 → 点「刷新」查看。'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('手工出库单 OB-PARTIAL-1 已创建。'),
    ).toBeNull();
  });

  const reversalOrderRow = {
    outbound_order_id: 'order-rev',
    outbound_order_no: 'OUT-REV',
    factory_shipment_no: 'CX-REV',
    line_count: 1,
    task_count: 1,
    pending_task_count: 0,
    total_required_quantity: '4.000',
    total_fulfilled_quantity: '4.000',
    status: 'PENDING',
  };

  function reversalOrderDetail(status) {
    return {
      order: {
        outbound_order_id: 'order-rev',
        outbound_order_no: 'OUT-REV',
        factory_shipment_no: 'CX-REV',
        status: 'PENDING',
      },
      summary: { pending_task_count: 0, outbound_task_count: 1 },
      tasks: [{
        task_id: 'task-rev',
        source_row_no: '1',
        material_code: 'MAT-REV',
        item_name: '撤销物料',
        item_spec: 'S-REV',
        ticket_no: 'T-REV',
        location_path_snapshot: 'B 区 / B7',
        planned_quantity: '4.000',
        expected_tag_suffixes: ['1-1'],
        status,
        confirmation: status === 'OUTBOUND'
          ? { outbound_by: 'op', outbound_at: '2026-12-10T09:00:00+08:00' }
          : null,
      }],
    };
  }

  const activeReversal = {
    reversal_id: 'rev-1',
    status: 'ACTIVE',
    warehouse_id: 1,
    ticket_id: 'ticket-rev',
    ticket_no: 'T-REV',
    task_id: 'task-rev',
    task_no: 'TASK-REV',
    outbound_order_id: 'order-rev',
    outbound_order_no: 'OUT-REV',
    reason: '客户要求撤回',
    reversed_by: 'admin',
    created_at: '2026-12-10T09:30:00+08:00',
    resolved_by: null,
    resolved_at: null,
    note: null,
    pending_days: 2,
    planned_quantity: '4.000',
  };

  function mockReverseWorkspace({ status = 'OUTBOUND', items = [], total = null } = {}) {
    vi.mocked(api.get).mockImplementation((path) => {
      if (path.includes('/outbound/reversals?')) {
        return okJson({ items, total: total ?? items.length });
      }
      if (path.includes('/outbound/orders/order-rev')) {
        return okJson(reversalOrderDetail(status));
      }
      if (path.includes('formal-manifests')) return okJson(formalManifests);
      if (path.includes('/outbound/orders')) {
        return okJson({ orders: [reversalOrderRow] });
      }
      return okJson({});
    });
  }

  function reversalListCalls() {
    return api.get.mock.calls.filter(
      ([path]) => path.includes('/outbound/reversals?'),
    ).length;
  }

  function orderDetailCalls() {
    return api.get.mock.calls.filter(
      ([path]) => path.includes('/outbound/orders/order-rev'),
    ).length;
  }

  async function openReverseOrder() {
    const view = render(<ShipyardOutbound />);
    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    expect(await screen.findByText('正式出库单 · OUT-REV')).toBeInTheDocument();
    return view;
  }

  const loadedOrderRow = {
    outbound_order_id: 'order-load',
    outbound_order_no: 'OUT-LOAD',
    factory_shipment_no: 'CX-LOAD',
    status: 'LOADED',
    line_count: 1,
    task_count: 1,
    pending_task_count: 0,
    total_required_quantity: '4.000',
    total_fulfilled_quantity: '4.000',
  };

  // One outbound task row of the loaded order. The return dialog reads
  // `ticket_id`/`returned` from these rows, so they carry the same fields the
  // backend sends (B53).
  function returnTask(overrides = {}) {
    return {
      task_id: 'task-load',
      source_row_no: '1',
      material_code: 'MAT-LOAD',
      item_name: '撤装车物料',
      item_spec: 'S-LOAD',
      ticket_id: 'ticket-load',
      ticket_no: 'T-LOAD',
      location_path_snapshot: 'C 区 / C3',
      planned_quantity: '4.000',
      expected_tag_suffixes: ['1-1'],
      status: 'OUTBOUND',
      returned: false,
      confirmation: null,
      ...overrides,
    };
  }

  function loadedOrderDetail(status = 'LOADED') {
    return {
      order: {
        outbound_order_id: 'order-load',
        outbound_order_no: 'OUT-LOAD',
        factory_shipment_no: 'CX-LOAD',
        status,
        loading: status === 'LOADED'
          ? {
            loading_confirmation_id: 'load-1',
            notes: '晚上装车',
            client_device_id: 'dev-1',
            loaded_by: '张班长',
            loaded_at: '2026-12-11T10:20:00+08:00',
          }
          : null,
      },
      summary: { pending_task_count: 0, outbound_task_count: 1 },
      returns: [],
      tasks: [returnTask()],
    };
  }

  // Same workspace as `mockLoadedWorkspace`, but the caller owns the detail
  // object so a test can swap in the post-return payload before the refresh.
  function mockReturnWorkspace(detail) {
    vi.mocked(api.get).mockImplementation((path) => {
      if (path.includes('/outbound/orders/order-load')) return okJson(detail);
      if (path.includes('/outbound/reversals?')) return okJson({ items: [], total: 0 });
      if (path.includes('formal-manifests')) return okJson(formalManifests);
      if (path.includes('/outbound/orders')) {
        return okJson({ orders: [{ ...loadedOrderRow, status: detail.order.status }] });
      }
      return okJson({});
    });
  }

  function returnDetail({ tasks = [returnTask()], returns = [] } = {}) {
    return { ...loadedOrderDetail(), tasks, returns };
  }

  function returnDialog() {
    return screen.getByRole('heading', { name: '退回入库' }).closest('.modal');
  }

  function mockLoadedWorkspace({ status = 'LOADED' } = {}) {
    vi.mocked(api.get).mockImplementation((path) => {
      if (path.includes('/outbound/orders/order-load')) {
        return okJson(loadedOrderDetail(status));
      }
      if (path.includes('/outbound/reversals?')) return okJson({ items: [], total: 0 });
      if (path.includes('formal-manifests')) return okJson(formalManifests);
      if (path.includes('/outbound/orders')) {
        return okJson({ orders: [{ ...loadedOrderRow, status }] });
      }
      return okJson({});
    });
  }

  function mockTwoLoadedOrders() {
    vi.mocked(api.get).mockImplementation((path) => {
      if (path.includes('/outbound/orders/order-load')) {
        return okJson(loadedOrderDetail('LOADED'));
      }
      if (path.includes('/outbound/orders/order-other')) {
        return okJson({
          order: {
            outbound_order_id: 'order-other',
            outbound_order_no: 'OUT-OTHER',
            factory_shipment_no: 'CX-OTHER',
            status: 'PENDING',
            loading: null,
          },
          summary: { pending_task_count: 1, outbound_task_count: 0 },
          tasks: [],
        });
      }
      if (path.includes('/outbound/reversals?')) return okJson({ items: [], total: 0 });
      if (path.includes('formal-manifests')) return okJson(formalManifests);
      if (path.includes('/outbound/orders')) {
        return okJson({
          orders: [
            loadedOrderRow,
            {
              ...loadedOrderRow,
              outbound_order_id: 'order-other',
              outbound_order_no: 'OUT-OTHER',
              status: 'PENDING',
            },
          ],
        });
      }
      return okJson({});
    });
  }

  function loadedOrderDetailCalls() {
    return api.get.mock.calls.filter(
      ([path]) => path.includes('/outbound/orders/order-load'),
    ).length;
  }

  function orderListCalls() {
    return api.get.mock.calls.filter(
      ([path]) => path.startsWith('/shipyard/outbound/orders?'),
    ).length;
  }

  async function openLoadedOrder() {
    const view = render(<ShipyardOutbound />);
    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }));
    expect(await screen.findByText('正式出库单 · OUT-LOAD')).toBeInTheDocument();
    return view;
  }

  function unloadDialog() {
    return screen.getByRole('heading', { name: '撤销装车' }).closest('.modal');
  }

  it('撤销入口只在已出库任务与写权限角色下出现', async () => {
    mockReverseWorkspace();
    const first = await openReverseOrder();
    expect(screen.getByRole('button', { name: '撤销出库' })).toBeInTheDocument();
    first.unmount();

    vi.clearAllMocks();
    mockReverseWorkspace({ status: 'PENDING' });
    await openReverseOrder();
    expect(screen.queryByRole('button', { name: '撤销出库' })).toBeNull();
  });

  it('只读角色看得到撤销单列表但没有撤销与处置按钮', async () => {
    mockRole.role = 'RECEIVER';
    mockReverseWorkspace({ items: [activeReversal] });
    await openReverseOrder();

    expect(await screen.findByText('客户要求撤回')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '撤销出库' })).toBeNull();
    expect(screen.queryByRole('button', { name: '重新入库' })).toBeNull();
    expect(screen.queryByRole('button', { name: '退回客户' })).toBeNull();
  });

  it('撤销原因为空时不发请求并在弹窗内提示', async () => {
    mockReverseWorkspace();
    await openReverseOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(screen.getByText('请填写撤销原因。')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: '撤销出库' }),
    ).toBeInTheDocument();
  });

  it('提交撤销去首尾空白、成功后关弹窗、刷新详情与列表并提示', async () => {
    mockReverseWorkspace();
    vi.mocked(api.post).mockResolvedValue(okJson({}));
    await openReverseOrder();
    await waitFor(() => expect(reversalListCalls()).toBe(1));
    expect(orderDetailCalls()).toBe(1);

    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    expect(screen.getByText('B 区 / B7')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '  客户取消发货  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/shipyard/outbound/tasks/task-rev/reverse',
        { reason: '客户取消发货' },
      );
    });
    expect(
      await screen.findByText('票货 T-REV 的出库任务已撤销，请在出库撤销单中处置。'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '撤销出库' })).toBeNull();
    await waitFor(() => expect(reversalListCalls()).toBe(2));
    expect(orderDetailCalls()).toBe(2);
  });

  it('撤销时任务已撤销显示本地中文，不透传后端原文', async () => {
    mockReverseWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_reversal_exists',
        message: 'task already reversed',
      }),
    });
    await openReverseOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '客户取消发货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));

    expect(
      await screen.findByText('该出库任务已经撤销过 → 刷新后在下方撤销单中处置。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/task already reversed/)).toBeNull();
    expect(screen.queryByText(/outbound_reversal_exists/)).toBeNull();
    expect(
      screen.getByRole('heading', { name: '撤销出库' }),
    ).toBeInTheDocument();
  });

  it('撤销非已出库任务显示对应中文', async () => {
    mockReverseWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_task_not_outbound',
        message: 'task is not outbound',
      }),
    });
    await openReverseOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '客户取消发货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));

    expect(
      await screen.findByText('只有已出库的任务可以撤销 → 刷新后确认任务状态。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/task is not outbound/)).toBeNull();
  });

  it('撤销已装车单据显示先撤装车的本地中文，不透传后端原文', async () => {
    mockReverseWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_order_loaded',
        message: 'order already loaded - undo loading first',
        outbound_order_id: 'order-rev',
        outbound_order_no: 'OUT-20261211-000001-AAAAAA',
        status: 'LOADED',
      }),
    });
    await openReverseOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '客户取消发货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));

    expect(
      await screen.findByText('该出库单已装车 → 请先撤销装车再撤销出库。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/undo loading first/)).toBeNull();
    expect(screen.queryByText(/outbound_order_loaded/)).toBeNull();
    expect(
      screen.getByRole('heading', { name: '撤销出库' }),
    ).toBeInTheDocument();
  });

  it('撤销遇到未知错误码仍落到通用文案', async () => {
    mockReverseWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_something_new',
        message: 'unknown conflict',
      }),
    });
    await openReverseOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '客户取消发货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));

    expect(
      await screen.findByText('撤销失败 → 稍后重试。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/unknown conflict/)).toBeNull();
    expect(screen.queryByText(/outbound_something_new/)).toBeNull();
  });

  it('撤销无权限与任务不存在各自显示本地中文', async () => {
    mockReverseWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 403,
      json: () => Promise.resolve({
        error: 'role_forbidden',
        required_roles: ['SHIPYARD_MANAGER'],
      }),
    });
    const first = await openReverseOrder();
    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '客户取消发货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));
    expect(
      await screen.findByText('当前账号没有撤销出库的权限 → 联系管理员开通权限。'),
    ).toBeInTheDocument();
    first.unmount();

    vi.clearAllMocks();
    mockReverseWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 404,
      json: () => Promise.resolve({
        error: 'outbound_task_not_found',
        message: 'outbound task not found',
      }),
    });
    await openReverseOrder();
    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '客户取消发货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));
    expect(
      await screen.findByText('出库任务不存在 → 刷新后重试。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/outbound task not found/)).toBeNull();
  });

  it('撤销单列表渲染状态徽标与待处理天数', async () => {
    mockReverseWorkspace({
      items: [
        activeReversal,
        {
          ...activeReversal,
          reversal_id: 'rev-2',
          status: 'RESTOCKED',
          resolved_by: 'admin',
          resolved_at: '2026-12-11T10:00:00+08:00',
          note: '重新上架',
          pending_days: null,
          ticket_no: 'T-REV2',
          reason: '已重新上架',
        },
        {
          ...activeReversal,
          reversal_id: 'rev-3',
          status: 'RETURNED',
          pending_days: null,
          ticket_no: 'T-REV3',
          reason: '客户自提退回',
        },
      ],
    });
    await openReverseOrder();

    expect(await screen.findByText('客户要求撤回')).toBeInTheDocument();
    expect(screen.getByText('待处置')).toBeInTheDocument();
    expect(screen.getByText('已重新入库')).toBeInTheDocument();
    expect(screen.getByText('已退回客户')).toBeInTheDocument();
    expect(screen.getByText('2 天')).toBeInTheDocument();
    expect(screen.getByText('已重新上架')).toBeInTheDocument();
  });

  it('创建满 7 天未处置的撤销单标红，未满的不标', async () => {
    mockReverseWorkspace({
      items: [
        { ...activeReversal, reversal_id: 'rev-old', pending_days: 9 },
        { ...activeReversal, reversal_id: 'rev-new', pending_days: 3 },
      ],
    });
    await openReverseOrder();

    const overdue = await screen.findByText('9 天');
    expect(overdue.className).toContain('tag-danger');
    expect(screen.getByText('3 天').className).not.toContain('tag-danger');
  });

  it('重新入库按契约发送备注并在成功后刷新列表', async () => {
    mockReverseWorkspace({ items: [activeReversal] });
    vi.mocked(api.post).mockResolvedValue(okJson({}));
    await openReverseOrder();
    await waitFor(() => expect(reversalListCalls()).toBe(1));

    fireEvent.click(screen.getByRole('button', { name: '重新入库' }));
    expect(
      screen.getByRole('heading', { name: '确认重新入库' }),
    ).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('处置备注（选填）'), {
      target: { value: ' 重新上架 ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认重新入库' }));

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/shipyard/outbound/reversals/rev-1/restock',
        { note: '重新上架' },
      );
    });
    expect(await screen.findByText('撤销单已重新入库。')).toBeInTheDocument();
    await waitFor(() => expect(reversalListCalls()).toBe(2));
  });

  it('退回客户不带备注时只发送空对象并刷新列表', async () => {
    mockReverseWorkspace({ items: [activeReversal] });
    vi.mocked(api.post).mockResolvedValue(okJson({}));
    await openReverseOrder();
    await waitFor(() => expect(reversalListCalls()).toBe(1));

    fireEvent.click(screen.getByRole('button', { name: '退回客户' }));
    fireEvent.click(screen.getByRole('button', { name: '确认退回客户' }));

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/shipyard/outbound/reversals/rev-1/return',
        {},
      );
    });
    expect(await screen.findByText('撤销单已退回客户。')).toBeInTheDocument();
    await waitFor(() => expect(reversalListCalls()).toBe(2));
  });

  it('已处置的撤销单再处置显示本地中文', async () => {
    mockReverseWorkspace({ items: [activeReversal] });
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'reversal_not_active',
        message: 'reversal already resolved',
      }),
    });
    await openReverseOrder();

    fireEvent.click(await screen.findByRole('button', { name: '重新入库' }));
    fireEvent.click(screen.getByRole('button', { name: '确认重新入库' }));

    expect(
      await screen.findByText('该撤销单已经处置 → 刷新后查看状态。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/reversal already resolved/)).toBeNull();
  });

  it('撤销单列表读取失败可重试', async () => {
    mockReverseWorkspace({ items: [activeReversal] });
    const fallback = api.get.getMockImplementation();
    let attempts = 0;
    vi.mocked(api.get).mockImplementation((path) => {
      if (path.includes('/outbound/reversals?')) {
        attempts += 1;
        if (attempts === 1) {
          return Promise.resolve({
            ok: false,
            status: 500,
            json: () => Promise.resolve({}),
          });
        }
      }
      return fallback(path);
    });
    await openReverseOrder();

    expect(
      await screen.findByText('无法读取出库撤销单 → 点「重试」。'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));

    expect(await screen.findByText('客户要求撤回')).toBeInTheDocument();
    expect(reversalListCalls()).toBe(2);
  });

  it('切换仓库会关闭撤销弹窗并按新仓库重新读取列表', async () => {
    mockReverseWorkspace();
    await openReverseOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销出库' }));
    expect(
      screen.getByRole('heading', { name: '撤销出库' }),
    ).toBeInTheDocument();

    switchWarehouse(2);

    expect(screen.queryByRole('heading', { name: '撤销出库' })).toBeNull();
    await waitFor(() => {
      expect(api.get).toHaveBeenCalledWith(
        '/shipyard/outbound/reversals?warehouse_id=2&limit=50&offset=0',
      );
    });
  });

  it('撤销装车入口只在已装车单据与写权限角色下出现', async () => {
    mockLoadedWorkspace();
    const loaded = await openLoadedOrder();
    expect(screen.getByRole('button', { name: '撤销装车' })).toBeInTheDocument();
    loaded.unmount();

    vi.clearAllMocks();
    mockLoadedWorkspace({ status: 'OUTBOUND' });
    const outbound = await openLoadedOrder();
    expect(screen.queryByRole('button', { name: '撤销装车' })).toBeNull();
    outbound.unmount();

    vi.clearAllMocks();
    mockRole.role = 'RECEIVER';
    mockLoadedWorkspace();
    await openLoadedOrder();
    expect(screen.queryByRole('button', { name: '撤销装车' })).toBeNull();
  });

  it('撤销装车弹窗显示装车人、时间、备注与静态提示', async () => {
    mockLoadedWorkspace();
    await openLoadedOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    const dialog = unloadDialog();

    expect(within(dialog).getByText(/OUT-LOAD/)).toBeInTheDocument();
    expect(within(dialog).getByText(/张班长/)).toBeInTheDocument();
    expect(within(dialog).getByText(/2026/)).toBeInTheDocument();
    expect(within(dialog).getByText(/晚上装车/)).toBeInTheDocument();
    expect(
      within(dialog).getByText('撤回只改变单据状态，货物是否需要搬回请现场自行判断。'),
    ).toBeInTheDocument();
    expect(within(dialog).queryByRole('checkbox')).toBeNull();
  });

  it('撤销装车原因为空时不发请求并在弹窗内提示', async () => {
    mockLoadedWorkspace();
    await openLoadedOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '   ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销装车' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(
      screen.getByText('请填写撤销原因 → 补全后再提交。'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: '撤销装车' }),
    ).toBeInTheDocument();
  });

  it('提交撤销装车只发 reason，成功后关弹窗、刷新详情与列表并提示', async () => {
    mockLoadedWorkspace();
    vi.mocked(api.post).mockResolvedValue(okJson({ order: {}, unload: {} }));
    await openLoadedOrder();
    await waitFor(() => expect(loadedOrderDetailCalls()).toBe(1));

    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '  车走错了，需要卸货  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销装车' }));

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/shipyard/outbound/orders/order-load/unload',
        { reason: '车走错了，需要卸货' },
      );
    });
    const [path, body] = api.post.mock.calls.at(-1);
    expect(path).toBe('/shipyard/outbound/orders/order-load/unload');
    expect(Object.keys(body)).toEqual(['reason']);
    expect(
      await screen.findByText('装车已撤销，单据回到已出库。'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '撤销装车' })).toBeNull();
    await waitFor(() => expect(loadedOrderDetailCalls()).toBe(2));
    expect(orderListCalls()).toBe(2);
  });

  it('撤销装车两类 409 各自本地化，不透传后端原文', async () => {
    mockLoadedWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_order_not_loaded',
        message: 'order is not loaded',
        status: 'PENDING',
      }),
    });
    const pending = await openLoadedOrder();
    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '车走错了' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销装车' }));
    expect(
      await screen.findByText('该单据当前不是已装车 → 刷新后查看单据状态。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/order is not loaded/)).toBeNull();
    pending.unmount();

    vi.clearAllMocks();
    mockLoadedWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_order_not_loaded',
        message: 'order is not loaded',
        status: 'OUTBOUND',
      }),
    });
    await openLoadedOrder();
    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '车走错了' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销装车' }));
    expect(
      await screen.findByText('该次装车已被撤销 → 刷新后查看单据状态。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/order is not loaded/)).toBeNull();
  });

  it('撤销装车无权限与单据不存在各自显示本地中文', async () => {
    mockLoadedWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 403,
      json: () => Promise.resolve({
        error: 'role_forbidden',
        required_roles: ['SHIPYARD_MANAGER'],
      }),
    });
    const forbidden = await openLoadedOrder();
    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '车走错了' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销装车' }));
    expect(
      await screen.findByText('当前账号没有撤销装车的权限 → 联系管理员开通权限。'),
    ).toBeInTheDocument();
    forbidden.unmount();

    vi.clearAllMocks();
    mockLoadedWorkspace();
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 404,
      json: () => Promise.resolve({
        error: 'outbound_order_not_found',
        message: 'outbound order not found',
      }),
    });
    await openLoadedOrder();
    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '车走错了' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销装车' }));
    expect(
      await screen.findByText('出库单不存在 → 刷新后重试。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/outbound order not found/)).toBeNull();
  });

  it('切换仓库会关闭撤销装车弹窗并清空已填原因', async () => {
    mockLoadedWorkspace();
    await openLoadedOrder();

    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '车走错了' },
    });

    switchWarehouse(2);
    await waitFor(() => expect(orderListCalls()).toBe(2));
    expect(screen.queryByRole('heading', { name: '撤销装车' })).toBeNull();

    switchWarehouse(1);
    await waitFor(() => expect(orderListCalls()).toBe(3));
    expect(screen.queryByRole('heading', { name: '撤销装车' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    expect(screen.getByLabelText('撤销原因').value).toBe('');
  });

  it('换开另一张单据会关闭撤销装车弹窗且不复用旧原因', async () => {
    mockTwoLoadedOrders();
    render(<ShipyardOutbound />);
    fireEvent.click((await screen.findAllByRole('button', { name: '查看任务' }))[0]);
    expect(await screen.findByText('正式出库单 · OUT-LOAD')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), {
      target: { value: '车走错了' },
    });

    fireEvent.click(screen.getAllByRole('button', { name: '查看任务' })[1]);
    expect(await screen.findByText('正式出库单 · OUT-OTHER')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '撤销装车' })).toBeNull();

    fireEvent.click(screen.getAllByRole('button', { name: '查看任务' })[0]);
    expect(await screen.findByText('正式出库单 · OUT-LOAD')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '撤销装车' }));
    expect(screen.getByLabelText('撤销原因').value).toBe('');
    expect(
      screen.queryByText('请填写撤销原因 → 补全后再提交。'),
    ).toBeNull();
  });

  // --- Return to stock (B55) ------------------------------------------------

  it('退回入库入口只在已装车单据与主管角色下出现', async () => {
    mockLoadedWorkspace();
    const loaded = await openLoadedOrder();
    expect(screen.getByRole('button', { name: '退回入库' })).toBeInTheDocument();
    expect(screen.queryByText('退回记录')).toBeNull();
    loaded.unmount();

    vi.clearAllMocks();
    mockLoadedWorkspace({ status: 'OUTBOUND' });
    const outbound = await openLoadedOrder();
    expect(screen.queryByRole('button', { name: '退回入库' })).toBeNull();
    outbound.unmount();

    vi.clearAllMocks();
    mockRole.role = 'RECEIVER';
    mockLoadedWorkspace();
    await openLoadedOrder();
    expect(screen.queryByRole('button', { name: '退回入库' })).toBeNull();
  });

  it('退回弹窗只列出本单未退回的已出库票货', async () => {
    mockReturnWorkspace(returnDetail({
      tasks: [
        returnTask(),
        returnTask({
          task_id: 'task-2',
          ticket_id: 'ticket-2',
          ticket_no: 'T-2',
          returned: true,
        }),
        returnTask({
          task_id: 'task-3',
          ticket_id: 'ticket-3',
          ticket_no: 'T-3',
          status: 'RETURNED',
        }),
      ],
    }));
    await openLoadedOrder();

    fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
    const dialog = returnDialog();

    const options = within(dialog).getAllByRole('option').map((option) => option.textContent);
    expect(options).toEqual(['选择要退回的票货', 'T-LOAD']);
    expect(within(dialog).queryByText('T-2')).toBeNull();
    expect(within(dialog).queryByText('T-3')).toBeNull();
    expect(within(dialog).getByText(/OUT-LOAD/)).toBeInTheDocument();
  });

  it('没有可退回票货时弹窗提示并禁用提交', async () => {
    mockReturnWorkspace(returnDetail({
      tasks: [returnTask({ returned: true, status: 'RETURNED' })],
    }));
    await openLoadedOrder();

    fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
    const dialog = returnDialog();

    expect(
      within(dialog).getByText('该单没有可退回的票货 → 刷新后查看单据状态。'),
    ).toBeInTheDocument();
    const submit = within(dialog).getByRole('button', { name: '确认退回' });
    expect(submit).toBeDisabled();
    fireEvent.click(submit);
    expect(api.post).not.toHaveBeenCalled();
  });

  it('退回原因为空时不发请求并在弹窗内提示', async () => {
    mockReturnWorkspace(returnDetail());
    await openLoadedOrder();

    fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
    fireEvent.change(screen.getByLabelText('退回票货'), {
      target: { value: 'ticket-load' },
    });
    fireEvent.change(screen.getByLabelText('退回原因'), {
      target: { value: '   ' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认退回' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(
      screen.getByText('请填写退回原因 → 补全后再提交。'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: '退回入库' }),
    ).toBeInTheDocument();
  });

  it('未选票货或原因超长时本地拦截，不发请求', async () => {
    mockReturnWorkspace(returnDetail());
    await openLoadedOrder();

    fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
    fireEvent.change(screen.getByLabelText('退回原因'), {
      target: { value: '装错船' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认退回' }));
    expect(api.post).not.toHaveBeenCalled();
    expect(
      screen.getByText('请选择要退回的票货 → 选择后再提交。'),
    ).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('退回票货'), {
      target: { value: 'ticket-load' },
    });
    fireEvent.change(screen.getByLabelText('退回原因'), {
      target: { value: 'x'.repeat(501) },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认退回' }));
    expect(api.post).not.toHaveBeenCalled();
    expect(
      screen.getByText('退回原因不能超过 500 个字符 → 删减后重试。'),
    ).toBeInTheDocument();
  });

  const returnedRecord = {
    return_id: 'return-1',
    ticket_id: 'ticket-load',
    ticket_no: 'T-LOAD',
    quantity: '4.000',
    reason: '装错船，退回仓库',
    returned_by: '张班长',
    created_at: '2026-12-12T09:30:00+08:00',
  };

  it('提交退回只发三个键，成功后关弹窗、刷新详情与列表并提示', async () => {
    const returned = returnDetail({
      tasks: [returnTask({ status: 'RETURNED', returned: true })],
      returns: [returnedRecord],
    });
    mockReturnWorkspace(returnDetail());
    vi.mocked(api.post).mockResolvedValue(okJson({ return: {}, ticket: {} }));
    await openLoadedOrder();
    await waitFor(() => expect(loadedOrderDetailCalls()).toBe(1));

    fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
    fireEvent.change(screen.getByLabelText('退回票货'), {
      target: { value: 'ticket-load' },
    });
    fireEvent.change(screen.getByLabelText('退回原因'), {
      target: { value: '  装错船，退回仓库  ' },
    });
    // The refresh after a successful return reads the returned payload.
    mockReturnWorkspace(returned);
    fireEvent.click(screen.getByRole('button', { name: '确认退回' }));

    await waitFor(() => expect(api.post).toHaveBeenCalled());
    const [path, body] = api.post.mock.calls.at(-1);
    expect(path).toBe('/shipyard/outbound/orders/order-load/returns');
    expect(Object.keys(body)).toEqual([
      'ticket_id',
      'reason',
      'idempotency_key',
    ]);
    expect(body.ticket_id).toBe('ticket-load');
    expect(body.reason).toBe('装错船，退回仓库');
    expect(body.idempotency_key.length).toBeGreaterThanOrEqual(8);

    expect(await screen.findByText('票货已退回入库。')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '退回入库' })).toBeNull();
    await waitFor(() => expect(loadedOrderDetailCalls()).toBe(2));
    expect(orderListCalls()).toBe(2);
    expect(await screen.findByText('退回记录')).toBeInTheDocument();
    expect(await screen.findByText('已退回')).toBeInTheDocument();
  });

  it('退回失败重试复用同一幂等键，成功后再开弹窗换新键', async () => {
    mockReturnWorkspace(returnDetail());
    vi.mocked(api.post).mockResolvedValueOnce({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_return_exists',
        message: 'ticket already returned',
      }),
    });
    await openLoadedOrder();

    fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
    fireEvent.change(screen.getByLabelText('退回票货'), {
      target: { value: 'ticket-load' },
    });
    fireEvent.change(screen.getByLabelText('退回原因'), {
      target: { value: '装错船' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认退回' }));

    expect(
      await screen.findByText('该票货已经退回入库 → 刷新后查看单据状态。'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/ticket already returned/)).toBeNull();
    const firstKey = api.post.mock.calls.at(-1)[1].idempotency_key;

    vi.mocked(api.post).mockResolvedValue(okJson({ return: {}, ticket: {} }));
    fireEvent.click(screen.getByRole('button', { name: '确认退回' }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls.at(-1)[1].idempotency_key).toBe(firstKey);

    await waitFor(() => expect(screen.queryByRole('heading', { name: '退回入库' })).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
    fireEvent.change(screen.getByLabelText('退回票货'), {
      target: { value: 'ticket-load' },
    });
    fireEvent.change(screen.getByLabelText('退回原因'), {
      target: { value: '装错船' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认退回' }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
    expect(api.post.mock.calls.at(-1)[1].idempotency_key).not.toBe(firstKey);
  });

  it('退回三类 409 各自本地化，不透传后端原文', async () => {
    const cases = [
      [
        'outbound_order_state_conflict',
        '该单据当前不是已装车 → 刷新后查看单据状态。',
      ],
      [
        'outbound_return_exists',
        '该票货已经退回入库 → 刷新后查看单据状态。',
      ],
      [
        'outbound_state_conflict',
        '该票货当前状态不允许退回 → 刷新后查看票货状态。',
      ],
    ];
    for (const [code, expected] of cases) {
      vi.clearAllMocks();
      mockReturnWorkspace(returnDetail());
      vi.mocked(api.post).mockResolvedValue({
        ok: false,
        status: 409,
        json: () => Promise.resolve({
          error: code,
          message: `backend says ${code}`,
        }),
      });
      const view = await openLoadedOrder();
      fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
      fireEvent.change(screen.getByLabelText('退回票货'), {
        target: { value: 'ticket-load' },
      });
      fireEvent.change(screen.getByLabelText('退回原因'), {
        target: { value: '装错船' },
      });
      fireEvent.click(screen.getByRole('button', { name: '确认退回' }));

      expect(await screen.findByText(expected)).toBeInTheDocument();
      expect(screen.queryByText(new RegExp(`backend says ${code}`))).toBeNull();
      expect(screen.queryByText(new RegExp(code))).toBeNull();
      view.unmount();
    }
  });

  it('退回 404/403/400 各自本地化，且不渲染后端原文', async () => {
    const cases = [
      [404, 'ticket_not_found', '该票货不属于这张出库单 → 刷新后重新选择。'],
      [404, 'outbound_order_not_found', '出库单不存在 → 刷新后重试。'],
      [403, 'role_forbidden', '当前账号没有退回入库的权限 → 联系管理员开通权限。'],
      [400, 'validation_error', '提交内容不符合要求 → 检查票货与原因后重试。'],
    ];
    for (const [status, code, expected] of cases) {
      vi.clearAllMocks();
      mockReturnWorkspace(returnDetail());
      vi.mocked(api.post).mockResolvedValue({
        ok: false,
        status,
        json: () => Promise.resolve({
          error: code,
          message: `backend says ${code}`,
        }),
      });
      const view = await openLoadedOrder();
      fireEvent.click(screen.getByRole('button', { name: '退回入库' }));
      fireEvent.change(screen.getByLabelText('退回票货'), {
        target: { value: 'ticket-load' },
      });
      fireEvent.change(screen.getByLabelText('退回原因'), {
        target: { value: '装错船' },
      });
      fireEvent.click(screen.getByRole('button', { name: '确认退回' }));

      expect(await screen.findByText(expected)).toBeInTheDocument();
      expect(screen.queryByText(new RegExp(`backend says ${code}`))).toBeNull();
      view.unmount();
    }
  });

  it('已退回的票货显示已退回标记与退回记录表', async () => {
    mockReturnWorkspace(returnDetail({
      tasks: [returnTask({ status: 'RETURNED', returned: true })],
      returns: [returnedRecord],
    }));
    await openLoadedOrder();

    expect(await screen.findByText('已退回')).toBeInTheDocument();
    expect(screen.getByText('退回记录')).toBeInTheDocument();
    expect(screen.getByText('退回数量')).toBeInTheDocument();
    expect(screen.getByText('张班长')).toBeInTheDocument();
    expect(screen.getByText('装错船，退回仓库')).toBeInTheDocument();
    expect(screen.getAllByText('4.000').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/2026/)).toBeInTheDocument();
  });

  // --- Handover display (B65) ----------------------------------------------

  // B63 sends the handovers on the order detail, newest first. The fixtures
  // below deliberately hand them over out of order so the page's own sort is
  // what the assertion exercises.
  function handoverRecord(overrides = {}) {
    return {
      handover_id: 'handover-1',
      received_by: '王师傅',
      received_at: '2026-12-14T15:20:00+08:00',
      note: '现场清点无误',
      photo: null,
      created_by: 'OUTBOUND',
      created_at: '2026-12-14T15:21:00+08:00',
      ...overrides,
    };
  }

  function handoverPhotoSummary(photoId = 'photo-h1') {
    return {
      photo_id: photoId,
      photo_kind: 'HANDOVER',
      tag_suffix: null,
      file_name: 'receipt.jpg',
      content_type: 'image/jpeg',
      file_size: 2048,
      file_sha256: 'sha256',
      created_at: '2026-12-14T15:20:30+08:00',
    };
  }

  function handoverDetail(handovers) {
    return { ...loadedOrderDetail(), handovers };
  }

  function handoverSection() {
    return screen.getByRole('columnheader', { name: '签收人' }).closest('table');
  }

  it('未登记签收时不渲染签收表，抬头显示未登记签收', async () => {
    mockReturnWorkspace(handoverDetail([]));
    await openLoadedOrder();

    expect(await screen.findByText(/未登记签收/)).toBeInTheDocument();
    expect(screen.getByText('签收记录')).toBeInTheDocument();
    expect(screen.getByText('签收由现场在小程序登记，管理端只读。')).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: '签收人' })).toBeNull();
  });

  it('有签收记录时抬头显示签收人与时间，表格列出签收人、备注与时间', async () => {
    mockReturnWorkspace(handoverDetail([handoverRecord()]));
    await openLoadedOrder();

    expect(await screen.findByText(/已签收：王师傅/)).toBeInTheDocument();
    const table = handoverSection();
    const row = within(table).getAllByRole('row')[1];
    expect(within(row).getByText('王师傅')).toBeInTheDocument();
    expect(within(row).getByText('现场清点无误')).toBeInTheDocument();
    expect(within(row).getByText(/2026/)).toBeInTheDocument();
  });

  it('签收时间按北京时间（固定 UTC+8）显示，不随本机时区变化', async () => {
    mockReturnWorkspace(handoverDetail([
      handoverRecord({ received_at: '2026-12-14T07:20:00Z' }),
    ]));
    await openLoadedOrder();

    const row = within(handoverSection()).getAllByRole('row')[1];
    expect(within(row).getAllByRole('cell')[1].textContent).toBe('2026-12-14 15:20');
  });

  it('多条签收记录按签收时间倒序，最新一条进抬头', async () => {
    mockReturnWorkspace(handoverDetail([
      handoverRecord({
        handover_id: 'handover-mid',
        received_by: '李工',
        received_at: '2026-12-14T15:00:00+08:00',
      }),
      handoverRecord({
        handover_id: 'handover-new',
        received_by: '王师傅',
        received_at: '2026-12-14T16:10:00+08:00',
      }),
      handoverRecord({
        handover_id: 'handover-old',
        received_by: '赵师傅',
        received_at: '2026-12-14T14:20:00+08:00',
      }),
    ]));
    await openLoadedOrder();

    expect(await screen.findByText(/已签收：王师傅/)).toBeInTheDocument();
    const rows = within(handoverSection()).getAllByRole('row').slice(1);
    expect(rows.map((row) => within(row).getAllByRole('cell')[0].textContent))
      .toEqual(['王师傅', '李工', '赵师傅']);
  });

  it('有回单照片才出现查看按钮，点击后用既有照片路径打开', async () => {
    mockReturnWorkspace(handoverDetail([
      handoverRecord({
        handover_id: 'handover-new',
        received_by: '王师傅',
        received_at: '2026-12-14T16:10:00+08:00',
        photo: handoverPhotoSummary('photo/handover-1'),
      }),
      handoverRecord({
        handover_id: 'handover-old',
        received_by: '赵师傅',
        received_at: '2026-12-14T14:20:00+08:00',
      }),
    ]));
    await openLoadedOrder();

    const table = handoverSection();
    const rows = within(table).getAllByRole('row').slice(1);
    // Only the row that carries a photo gets a button; a photo-less receipt
    // stays an em dash rather than an empty cell.
    expect(within(table).getAllByRole('button', { name: '查看' })).toHaveLength(1);
    expect(within(rows[1]).getAllByRole('cell')[3].textContent).toBe('—');
    const view = within(rows[0]).getByRole('button', { name: '查看' });
    fireEvent.click(view);

    const dialog = screen.getByRole('heading', { name: '回单照片' }).closest('.modal');
    expect(within(dialog).getByText(/王师傅/)).toBeInTheDocument();
    expect(within(dialog).getByRole('img').getAttribute('src')).toBe(
      `/api/shipyard/outbound/photos/${encodeURIComponent('photo/handover-1')}`,
    );
  });

  it('未装车的单据不显示签收区', async () => {
    mockReturnWorkspace({
      ...loadedOrderDetail('OUTBOUND'),
      handovers: [handoverRecord()],
    });
    await openLoadedOrder();

    expect(screen.queryByText('签收记录')).toBeNull();
    expect(screen.queryByText(/已签收：/)).toBeNull();
  });

  // --- Task status labels (B56) --------------------------------------------

  it('已退回任务显示本地中文「已退回」，不透出后端原始码', async () => {
    mockReturnWorkspace(returnDetail({
      tasks: [returnTask({ status: 'RETURNED', returned: true })],
      returns: [returnedRecord],
    }));
    await openLoadedOrder();

    expect(await screen.findByText('已退回')).toBeInTheDocument();
    expect(screen.queryByText('RETURNED')).toBeNull();
  });

  it('已撤销与待处置任务各自显示本地中文', async () => {
    mockReturnWorkspace(returnDetail({
      tasks: [
        returnTask({ status: 'REVERSED' }),
        returnTask({
          task_id: 'task-2',
          ticket_no: 'T-2',
          source_row_no: '2',
          status: 'EXCEPTION',
        }),
      ],
    }));
    await openLoadedOrder();

    expect(await screen.findByText('已撤销')).toBeInTheDocument();
    expect(screen.getByText('待处置')).toBeInTheDocument();
    expect(screen.queryByText('REVERSED')).toBeNull();
    expect(screen.queryByText('EXCEPTION')).toBeNull();
  });

  it('未知任务状态仍回退显示原始码', async () => {
    mockReturnWorkspace(returnDetail({
      tasks: [returnTask({ status: 'PENDING_REVIEW' })],
    }));
    await openLoadedOrder();

    expect(await screen.findByText('PENDING_REVIEW')).toBeInTheDocument();
  });

  // --- Change orders (B47) -------------------------------------------------

  it('变更单入口按状态与写权限显隐', async () => {
    const parsed = changeDetail();
    await openManifestDetail(parsed);
    expect(screen.getByRole('button', { name: '生成变更单' })).toBeInTheDocument();
  });

  it('作废清单不显示变更单入口', async () => {
    const voided = changeDetail({ status: 'VOID' });
    await openManifestDetail(voided);
    expect(screen.queryByRole('button', { name: '生成变更单' })).toBeNull();
  });

  it('只读角色不显示变更单入口', async () => {
    mockRole.role = 'VIEWER';
    const parsed = changeDetail();
    await openManifestDetail(parsed);
    expect(screen.queryByRole('button', { name: '生成变更单' })).toBeNull();
  });

  it('变更单弹窗按原清单预填表头与明细', async () => {
    const parent = changeDetail({
      lines: [
        changeLine(),
        changeLine({
          source_row_no: '2',
          material_code: 'MAT-002',
          demand_quantity: '6.000',
          expected_pallet_count: 3,
        }),
      ],
    });
    const dialog = await openChangeDialog(parent);

    expect(within(dialog).getByLabelText('船厂出货单号').value)
      .toBe('CX-OB-PARENT-001');
    // The new manifest gets its own number, so the parent's is never copied.
    expect(within(dialog).getByLabelText('出库清单号').value).toBe('');
    expect(within(dialog).getByLabelText('船号 1').value).toBe('H9301');
    expect(within(dialog).getByLabelText('厂家 1').value).toBe('江南船厂');
    expect(within(dialog).getByLabelText('规格 1').value).toBe('S-100');
    expect(within(dialog).getByLabelText('需求日期 1').value).toBe('2026-10-27');
    expect(within(dialog).getByLabelText('需求数量 2').value).toBe('6.000');
    expect(within(dialog).getByLabelText('预计托盘数 2').value).toBe('3');
    expect(
      within(dialog).getAllByRole('button', { name: /删除第/ }),
    ).toHaveLength(2);
    expect(within(dialog).getByLabelText('变更原因').value).toBe('');
  });

  it('提交变更单按契约发送父单、原因与改动后的明细', async () => {
    const parent = changeDetail({
      lines: [
        changeLine(),
        changeLine({ source_row_no: '2', material_code: 'MAT-002' }),
      ],
    });
    const child = changeDetail({
      manifestId: 'change-child',
      manifestNo: 'OB-CHILD-001',
      parent: { manifest_id: 'change-parent', manifest_no: 'OB-PARENT-001' },
    });
    const dialog = await openChangeDialog(parent);
    vi.mocked(api.get).mockImplementation((path) => {
      const detailMatch = path.match(
        /^\/shipyard\/outbound\/formal-manifests\/([^/?]+)$/,
      );
      if (detailMatch) {
        return okJson({
          'change-parent': parent,
          'change-child': child,
        }[detailMatch[1]] || {});
      }
      if (path.startsWith('/shipyard/outbound/formal-manifests?')) {
        return okJson({ manifests: [parent.manifest] });
      }
      if (path.includes('/outbound/reversals?')) {
        return okJson({ items: [], total: 0 });
      }
      if (path.includes('/outbound/orders')) return okJson({ orders: [] });
      return okJson({});
    });
    vi.mocked(api.post).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve(child),
    });

    fireEvent.change(within(dialog).getByLabelText('需求数量 1'), {
      target: { value: '5' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '删除第 2 行' }));
    fireEvent.click(within(dialog).getByRole('button', { name: '添加一行' }));
    fillManualLine(dialog, 2, {
      船号: 'H9302',
      制作图号: 'D-002',
      物料编码: 'MAT-NEW',
      品名: '补录物料',
      需求数量: '1',
    });
    fireEvent.change(within(dialog).getByLabelText('变更原因'), {
      target: { value: '少报一件，补一行' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交变更单' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    const [path, body] = api.post.mock.calls[0];
    expect(path).toBe('/shipyard/outbound/manual-manifests');
    expect(body.parent_manifest_id).toBe('change-parent');
    expect(body.change_reason).toBe('少报一件，补一行');
    expect(body.factory_shipment_no).toBe('CX-OB-PARENT-001');
    expect(body.lines).toHaveLength(2);
    expect(body.lines[0]).toEqual({
      ship_no: 'H9301',
      engineering_no: 'E-01',
      production_drawing_no: 'D-001',
      manufacturer_name: '江南船厂',
      material_code: 'MAT-001',
      item_name: '船用支架',
      item_spec: 'S-100',
      demand_quantity: '5',
      unit: '件',
      demand_date: '2026-10-27',
      expected_pallet_count: 2,
    });
    expect(body.lines[1].material_code).toBe('MAT-NEW');
    expect(body.lines[1].demand_quantity).toBe('1');
  });

  it('变更原因为空时不发请求并在弹窗内提示', async () => {
    const dialog = await openChangeDialog(changeDetail());

    fireEvent.click(within(dialog).getByRole('button', { name: '提交变更单' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(
      within(dialog).getByText('请填写变更原因 → 补全后再提交。'),
    ).toBeInTheDocument();
    expect(within(dialog).getByLabelText('变更原因'))
      .toHaveAttribute('aria-invalid', 'true');
    expect(within(dialog).getByLabelText('变更原因')).toHaveFocus();
  });

  it('变更单创建成功后关闭弹窗、刷新清单、打开子单并提示', async () => {
    const parent = changeDetail();
    const child = changeDetail({
      manifestId: 'change-child',
      manifestNo: 'OB-CHILD-001',
      parent: { manifest_id: 'change-parent', manifest_no: 'OB-PARENT-001' },
    });
    const dialog = await openChangeDialog(parent);
    vi.mocked(api.get).mockImplementation((path) => {
      const detailMatch = path.match(
        /^\/shipyard\/outbound\/formal-manifests\/([^/?]+)$/,
      );
      if (detailMatch) {
        return okJson({
          'change-parent': parent,
          'change-child': child,
        }[detailMatch[1]] || {});
      }
      if (path.startsWith('/shipyard/outbound/formal-manifests?')) {
        return okJson({ manifests: [parent.manifest, child.manifest] });
      }
      if (path.includes('/outbound/reversals?')) {
        return okJson({ items: [], total: 0 });
      }
      if (path.includes('/outbound/orders')) return okJson({ orders: [] });
      return okJson({});
    });
    const listCallsBefore = formalListCalls();
    vi.mocked(api.post).mockResolvedValue({
      ok: true,
      status: 201,
      json: () => Promise.resolve(child),
    });

    fireEvent.change(within(dialog).getByLabelText('变更原因'), {
      target: { value: '改需求数量' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交变更单' }));

    expect(await screen.findByText('已生成变更单 OB-CHILD-001（基于 OB-PARENT-001）。'))
      .toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '生成变更单' })).toBeNull();
    expect(formalListCalls()).toBe(listCallsBefore + 1);
    expect(
      screen.getByRole('heading', { name: '正式出库清单预览 · OB-CHILD-001' }),
    ).toBeInTheDocument();
    // The dialog remembers the reason it just sent, so the fresh child detail
    // can show it even though change.parent only carries the parent number.
    expect(screen.getByText('基于 OB-PARENT-001 生成 · 原因：改需求数量'))
      .toBeInTheDocument();
  });

  it('父单详情列出变更记录并可进入子单', async () => {
    const parent = changeDetail({
      children: [
        {
          manifest_id: 'change-child',
          manifest_no: 'OB-CHILD-001',
          created_at: '2026-12-11T10:00:00+08:00',
          change_reason: '改需求数量',
        },
      ],
    });
    const child = changeDetail({
      manifestId: 'change-child',
      manifestNo: 'OB-CHILD-001',
      parent: { manifest_id: 'change-parent', manifest_no: 'OB-PARENT-001' },
    });
    mockManifestWorkspace(
      { 'change-parent': parent, 'change-child': child },
      { listItems: [parent.manifest] },
    );
    render(<ShipyardOutbound />);
    await screen.findByText('导入正式出库清单');
    fireEvent.click(screen.getByRole('button', { name: '查看' }));
    await screen.findByRole('heading', {
      name: '正式出库清单预览 · OB-PARENT-001',
    });

    const heading = screen.getByRole('heading', { name: '变更记录' });
    const block = heading.parentElement;
    expect(within(block).getByText('OB-CHILD-001')).toBeInTheDocument();
    expect(within(block).getByText('改需求数量')).toBeInTheDocument();

    fireEvent.click(within(block).getByRole('button', { name: '查看' }));
    expect(
      await screen.findByRole('heading', {
        name: '正式出库清单预览 · OB-CHILD-001',
      }),
    ).toBeInTheDocument();
  });

  it('子单详情显示来源并可回到父单', async () => {
    const parent = changeDetail();
    const child = changeDetail({
      manifestId: 'change-child',
      manifestNo: 'OB-CHILD-001',
      parent: { manifest_id: 'change-parent', manifest_no: 'OB-PARENT-001' },
    });
    mockManifestWorkspace(
      {
        'change-parent': parent,
        'change-child': child,
      },
      { listItems: [child.manifest] },
    );
    render(<ShipyardOutbound />);
    await screen.findByText('导入正式出库清单');
    fireEvent.click(screen.getByRole('button', { name: '查看' }));
    expect(await screen.findByText('基于 OB-PARENT-001 生成')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '查看原单' }));
    expect(
      await screen.findByRole('heading', {
        name: '正式出库清单预览 · OB-PARENT-001',
      }),
    ).toBeInTheDocument();
  });

  it('变更单冲突（清单已作废）显示本地中文，不透传后端原文', async () => {
    const dialog = await openChangeDialog(changeDetail());
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'outbound_manifest_state_conflict',
        message: 'server exploded',
      }),
    });

    fireEvent.change(within(dialog).getByLabelText('变更原因'), {
      target: { value: '改需求数量' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交变更单' }));

    expect(
      await within(dialog).findByText(
        '该清单已作废，不能再生成变更单 → 刷新后改从其他清单生成。',
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/server exploded/)).toBeNull();
    expect(screen.getByRole('heading', { name: '生成变更单' })).toBeInTheDocument();
  });

  it('变更单单号冲突沿用既有文案，原清单不存在显示本地中文', async () => {
    const dialog = await openChangeDialog(changeDetail());
    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 409,
      json: () => Promise.resolve({ error: 'outbound_manifest_no_conflict' }),
    });
    fireEvent.change(within(dialog).getByLabelText('变更原因'), {
      target: { value: '改需求数量' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交变更单' }));
    expect(
      await within(dialog).findByText('单号已存在 → 换一个单号。'),
    ).toBeInTheDocument();

    vi.mocked(api.post).mockResolvedValue({
      ok: false,
      status: 404,
      json: () => Promise.resolve({ error: 'outbound_manifest_not_found' }),
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '提交变更单' }));
    expect(
      await within(dialog).findByText('原清单不存在 → 刷新后重试。'),
    ).toBeInTheDocument();
  });

  it('清单列表显示变更自与已变更次数小字', async () => {
    const child = changeDetail({
      manifestId: 'change-child',
      manifestNo: 'OB-CHILD-001',
      parent: { manifest_id: 'change-parent', manifest_no: 'OB-PARENT-001' },
    });
    const parent = changeDetail({ children: [] });
    mockManifestWorkspace(
      { 'change-parent': parent, 'change-child': child },
      {
        listItems: [
          { ...parent.manifest, child_count: 2 },
          { ...child.manifest, parent_manifest_no: 'OB-PARENT-001' },
        ],
      },
    );
    render(<ShipyardOutbound />);

    expect(await screen.findByText('变更自 OB-PARENT-001')).toBeInTheDocument();
    expect(screen.getByText('已变更 2 次')).toBeInTheDocument();
  });
});
