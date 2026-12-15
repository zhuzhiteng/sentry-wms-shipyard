import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api.js', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    postForm: vi.fn(),
    put: vi.fn(),
  },
}));

vi.mock('../warehouse.jsx', () => ({
  useWarehouse: () => ({ warehouseId: 1 }),
}));

const authState = vi.hoisted(() => ({ role: 'SHIPYARD_MANAGER' }));

vi.mock('../auth.jsx', () => ({
  useAuth: () => ({ user: { role: authState.role } }),
}));

import i18n from '../i18n/index.js';
import { api } from '../api.js';
import ShipyardInbound from '../pages/ShipyardInbound.jsx';

function okJson(data) {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve(data),
  });
}

const blockedPayload = {
  manifest: {
    manifest_id: 'm-1',
    manifest_no: 'IN-20261209-001',
    status: 'PARSED',
    expected_arrival_date: '2026-12-20',
  },
  lines: [
    {
      line_id: 'line-1',
      source_row_no: '7',
      ship_no: 'H9301',
      engineering_no: 'E-9301',
      production_drawing_no: 'D-9',
      item_name: '船用支架',
      item_spec: 'S-100',
      declared_quantity: '6.000',
      unit: '件',
      zone_status: 'MISSING',
      suggested_bin: null,
      binding: { status: 'NOT_CONFIGURED' },
    },
  ],
  validation: {
    can_confirm: false,
    missing_zone_ship_nos: ['H9301', 'H9302'],
    binding_error_count: 1,
    blocking_errors: [
      {
        code: 'ZONE_CONFIGURATION_REQUIRED',
        ship_nos: ['H9301', 'H9302'],
      },
      {
        code: 'BINDING_CONFIGURATION_REQUIRED',
        lines: [
          {
            source_row_no: '7',
            ship_no: 'H9301',
            production_drawing_no: 'D-9',
            status: 'NOT_CONFIGURED',
          },
        ],
      },
    ],
    summary: {
      line_count: 1,
      ship_count: 2,
      total_quantity: '6.000',
    },
  },
};

const readyPayload = {
  ...blockedPayload,
  lines: [
    {
      ...blockedPayload.lines[0],
      zone_status: 'READY',
      suggested_bin: {
        bin_id: 'b-1',
        bin_code: 'A1',
        zone_code: 'A',
        zone_name: 'A 区',
        location_path: 'A 区 / A1',
      },
      binding: { status: 'MATCHED' },
    },
  ],
  validation: {
    can_confirm: true,
    missing_zone_ship_nos: [],
    binding_error_count: 0,
    blocking_errors: [],
    summary: {
      line_count: 1,
      ship_count: 1,
      total_quantity: '6.000',
    },
  },
};

const confirmedPayload = {
  ...readyPayload,
  manifest: { ...readyPayload.manifest, status: 'CONFIRMED' },
  validation: { ...readyPayload.validation, can_confirm: false },
};

const manifestSummary = {
  manifest_id: 'm-1',
  manifest_no: 'IN-20261209-001',
  status: 'CONFIRMED',
  expected_arrival_date: '2026-12-20',
  line_count: 1,
  total_quantity: '12.000',
  created_by: 'planner',
  created_at: '2026-12-09T02:03:04Z',
};

const ticketsPayload = {
  ...confirmedPayload,
  tickets: [
    {
      ticket_id: 't-1',
      ticket_no: 'T-20261209-001',
      declared_quantity: '12.000',
      received_quantity: '8.000',
      on_hand_quantity: '8.000',
      short_quantity: '4.000',
      assigned_bin_id: 'b-1',
      location_path_snapshot: 'B 区 / B9',
      stock_lot_number: 'LOT-1',
      status: 'PARTIAL',
      shortage_status: null,
      pallet_count: 2,
    },
    {
      ticket_id: 't-2',
      ticket_no: 'T-20261209-002',
      declared_quantity: '5.000',
      received_quantity: '5.000',
      on_hand_quantity: '5.000',
      short_quantity: '0.000',
      assigned_bin_id: 'b-2',
      location_path_snapshot: 'C 区 / C3',
      stock_lot_number: 'LOT-2',
      status: 'IN_STOCK',
      shortage_status: 'REPORTED',
      pallet_count: 3,
    },
  ],
};

const refreshedTicketsPayload = {
  ...ticketsPayload,
  tickets: [
    { ...ticketsPayload.tickets[0], shortage_status: 'REPORTED' },
    ticketsPayload.tickets[1],
  ],
};

const photoTicket = {
  photo_id: 'photo-pallet-1',
  photo_kind: 'PALLET',
  tag_suffix: 'P-01',
  file_name: 'pallet-1.jpg',
  content_type: 'image/jpeg',
  file_size: 2048,
  uploaded_by: 'field-1',
  created_at: '2026-12-09T02:03:04',
};

const photosPayload = {
  ...ticketsPayload,
  tickets: [
    {
      ...ticketsPayload.tickets[0],
      photos: [
        photoTicket,
        {
          photo_id: 'photo-difference-1',
          photo_kind: 'DIFFERENCE',
          tag_suffix: '',
          file_name: 'difference-1.jpg',
          content_type: 'image/jpeg',
          file_size: 1024,
          uploaded_by: 'field-2',
          created_at: '2026-12-09T02:04:05',
        },
      ],
    },
    ticketsPayload.tickets[1],
  ],
};

function mockInbound(detail, refreshedDetail = detail) {
  let detailReads = 0;
  api.get.mockImplementation((path) => {
    if (path.startsWith('/shipyard/inbound/manifests?')) {
      return okJson({ manifests: [manifestSummary] });
    }
    if (path === '/shipyard/inbound/manifests/m-1') {
      detailReads += 1;
      return okJson(detailReads > 1 ? refreshedDetail : detail);
    }
    return okJson({});
  });
}

function detailCalls() {
  return api.get.mock.calls.filter(
    ([path]) => path === '/shipyard/inbound/manifests/m-1',
  ).length;
}

async function openDetail(detail = ticketsPayload, refreshedDetail = detail) {
  mockInbound(detail, refreshedDetail);
  render(<ShipyardInbound />);
  fireEvent.click(await screen.findByText('IN-20261209-001'));
  await screen.findByRole('heading', { name: '票货与缺件' });
}

// The manifest header and the ticket rows read from two separate copy spaces,
// so a test can set the manifest state and the ticket states independently.
function ticketDetail(tickets, manifestStatus = 'CONFIRMED') {
  return {
    ...ticketsPayload,
    manifest: { ...ticketsPayload.manifest, status: manifestStatus },
    tickets,
  };
}

function mockList(manifests = []) {
  api.get.mockImplementation((path) => {
    if (path.startsWith('/shipyard/inbound/manifests?')) {
      return okJson({ manifests });
    }
    return okJson({});
  });
}

async function parseManifest(payload) {
  api.postForm.mockResolvedValueOnce(okJson(payload));
  const input = document.querySelector('input[type="file"]');
  fireEvent.change(input, {
    target: { files: [new File(['xlsx'], '清单.xlsx')] },
  });
  const submit = screen.getByRole('button', { name: '识别入库清单' });
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  await screen.findByRole('heading', { name: /入库清单预览/ });
}

async function renderLoaded() {
  mockList([]);
  render(<ShipyardInbound />);
  await screen.findByText('还没有导入过入库清单 → 点上方「导入入库清单」上传 .xlsx。');
}

describe('ShipyardInbound', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    authState.role = 'SHIPYARD_MANAGER';
    await i18n.changeLanguage('zh-CN');
  });

  it('预览区渲染阻断项，缺区域船号与绑定错误行可见', async () => {
    await renderLoaded();

    await parseManifest(blockedPayload);

    expect(screen.getByText('船号缺少区域配置')).toBeInTheDocument();
    expect(
      screen.getByText('以下船号未配置主区域：H9301、H9302'),
    ).toBeInTheDocument();
    expect(screen.getByText('船号绑定不完整')).toBeInTheDocument();
    expect(
      screen.getByText('1 行存在船号/工程号/制作图绑定问题：'),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/第 7 行（船号 H9301，制作图 D-9）/),
    ).toBeInTheDocument();
    expect(screen.getAllByText('未配置').length).toBeGreaterThan(0);
  });

  it('can_confirm 为 false 时确认导入按钮禁用', async () => {
    await renderLoaded();
    await parseManifest(blockedPayload);

    expect(
      screen.getByRole('button', { name: '确认导入' }),
    ).toBeDisabled();
  });

  it('点击确认导入调用 confirm 端点并提示成功', async () => {
    await renderLoaded();
    api.post.mockImplementation(() => okJson(confirmedPayload));
    await parseManifest(readyPayload);

    const confirm = screen.getByRole('button', { name: '确认导入' });
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/shipyard/inbound/manifests/m-1/confirm',
        {},
      );
    });
    expect(
      await screen.findByText('入库清单 IN-20261209-001 已确认导入。'),
    ).toBeInTheDocument();
  });

  it('作废必须填原因，填写后才调用 void 端点', async () => {
    await renderLoaded();
    api.post.mockImplementation(() => okJson({
      ...blockedPayload,
      manifest: { ...blockedPayload.manifest, status: 'VOID' },
    }));
    await parseManifest(blockedPayload);

    fireEvent.click(screen.getByRole('button', { name: '作废' }));
    fireEvent.click(screen.getByRole('button', { name: '确认作废' }));

    expect(api.post).not.toHaveBeenCalled();
    expect(screen.getByText('请填写作废原因 → 补全后再提交。')).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText('请填写作废原因'), {
      target: { value: '船厂取消发货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认作废' }));

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/shipyard/inbound/manifests/m-1/void',
        { reason: '船厂取消发货' },
      );
    });
  });

  it('清单列表渲染预计到货日期', async () => {
    mockList([
      {
        manifest_id: 'm-9',
        manifest_no: 'IN-20261209-009',
        status: 'CONFIRMED',
        expected_arrival_date: '2026-12-20',
        line_count: 3,
        total_quantity: '12.000',
        created_by: 'planner',
        created_at: '2026-12-09T02:03:04Z',
      },
    ]);

    render(<ShipyardInbound />);

    expect(await screen.findByText('2026-12-20')).toBeInTheDocument();
    expect(screen.getByText('IN-20261209-009')).toBeInTheDocument();
    expect(screen.getByText('已确认')).toBeInTheDocument();
  });

  it('识别时按接口契约提交 multipart 字段，成功后清空可选输入', async () => {
    await renderLoaded();
    api.postForm.mockResolvedValueOnce(okJson(readyPayload));

    fireEvent.change(screen.getByLabelText('入库清单号（可选）'), {
      target: { value: 'IN-20261209-777' },
    });
    fireEvent.change(screen.getByLabelText('厂家（可选）'), {
      target: { value: '江南造船' },
    });
    fireEvent.change(screen.getByLabelText('预计到货日期（可选）'), {
      target: { value: '2026-12-24' },
    });
    const input = document.querySelector('input[type="file"]');
    fireEvent.change(input, {
      target: { files: [new File(['xlsx'], '清单.xlsx')] },
    });
    const submit = screen.getByRole('button', { name: '识别入库清单' });
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);

    await waitFor(() => expect(api.postForm).toHaveBeenCalledTimes(1));
    const [path, form] = api.postForm.mock.calls[0];
    expect(path).toBe('/shipyard/inbound/manifests/preview');
    expect(form).toBeInstanceOf(FormData);
    expect(form.get('warehouse_id')).toBe('1');
    expect(form.get('manifest_no')).toBe('IN-20261209-777');
    expect(form.get('manufacturer_name')).toBe('江南造船');
    expect(form.get('expected_arrival_date')).toBe('2026-12-24');
    expect(form.get('file')).toBeInstanceOf(File);
    expect(form.get('file').name).toBe('清单.xlsx');

    await screen.findByRole('heading', { name: /入库清单预览/ });
    expect(screen.getByLabelText('入库清单号（可选）')).toHaveValue('');
    expect(screen.getByLabelText('厂家（可选）')).toHaveValue('');
    expect(screen.getByLabelText('预计到货日期（可选）')).toHaveValue('');
  });

  it('无写权限时上传区不渲染，只读提示可见', async () => {
    authState.role = 'RECEIVER';
    mockList([]);
    render(<ShipyardInbound />);

    expect(
      await screen.findByText('当前账号只能查看入库清单，不能导入或作废 → 如需操作，请联系管理员开通权限。'),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '识别入库清单' })).toBeNull();
    expect(screen.queryByLabelText('入库清单号（可选）')).toBeNull();
  });

  it('详情渲染票货与缺件列和中文表头', async () => {
    await openDetail();

    expect(screen.getByText('票号')).toBeInTheDocument();
    expect(screen.getByText('计划')).toBeInTheDocument();
    expect(screen.getByText('已收')).toBeInTheDocument();
    expect(screen.getByText('缺件')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '在库' })).toBeInTheDocument();
    expect(screen.getByText('托盘数')).toBeInTheDocument();
    expect(screen.getByText('区域 / 库位')).toBeInTheDocument();
    expect(screen.getByText('票货状态')).toBeInTheDocument();
    expect(screen.getByText('缺件状态')).toBeInTheDocument();
    expect(screen.getByText('操作')).toBeInTheDocument();
    expect(screen.getByText('T-20261209-001')).toBeInTheDocument();
    expect(screen.getByText('4.000')).toBeInTheDocument();
    expect(screen.getByText('B 区 / B9')).toBeInTheDocument();
    expect(screen.getByText('REPORTED')).toBeInTheDocument();
  });

  // --- Ticket status labels (B57) -------------------------------------------
  // `ticketsPayload` carries one PARTIAL ticket and one IN_STOCK ticket, so the
  // detail view already exercises two of the seven ticket states.

  it('票货在库状态显示中文，且页面不出现 IN_STOCK', async () => {
    await openDetail();

    const row = screen.getByText('T-20261209-002').closest('tr');
    expect(within(row).getByText('在库')).toBeInTheDocument();
    expect(screen.queryByText('IN_STOCK')).toBeNull();
  });

  it('票货待到货/已分配/已出库/已取消/待处置各自显示中文', async () => {
    const base = ticketsPayload.tickets[0];
    await openDetail(ticketDetail([
      { ...base, ticket_id: 't-expected', ticket_no: 'T-EXPECTED', status: 'EXPECTED' },
      { ...base, ticket_id: 't-allocated', ticket_no: 'T-ALLOCATED', status: 'ALLOCATED' },
      { ...base, ticket_id: 't-outbound', ticket_no: 'T-OUTBOUND', status: 'OUTBOUND' },
      { ...base, ticket_id: 't-cancelled', ticket_no: 'T-CANCELLED', status: 'CANCELLED' },
      { ...base, ticket_id: 't-exception', ticket_no: 'T-EXCEPTION', status: 'EXCEPTION' },
    ]));

    expect(screen.getByText('待到货')).toBeInTheDocument();
    expect(screen.getByText('已分配')).toBeInTheDocument();
    expect(screen.getByText('已出库')).toBeInTheDocument();
    expect(screen.getByText('已取消')).toBeInTheDocument();
    expect(screen.getByText('待处置')).toBeInTheDocument();
    expect(screen.queryByText('EXPECTED')).toBeNull();
    expect(screen.queryByText('ALLOCATED')).toBeNull();
    expect(screen.queryByText('OUTBOUND')).toBeNull();
    expect(screen.queryByText('CANCELLED')).toBeNull();
    expect(screen.queryByText('EXCEPTION')).toBeNull();
  });

  it('PARTIAL 在票货列显示部分到货，入库单抬头仍显示部分收货', async () => {
    await openDetail(ticketDetail([ticketsPayload.tickets[0]], 'PARTIAL'));

    expect(screen.getByText('部分到货')).toBeInTheDocument();
    expect(screen.getByText('部分收货')).toBeInTheDocument();
  });

  it('未知票货状态仍回退显示原始码', async () => {
    await openDetail(ticketDetail([
      { ...ticketsPayload.tickets[0], status: 'PENDING_REVIEW' },
    ]));

    expect(screen.getByText('PENDING_REVIEW')).toBeInTheDocument();
  });

  it('有缺件的票货显示报送按钮并打开弹窗', async () => {
    await openDetail();

    const buttons = screen.getAllByRole('button', { name: '报送缺件' });
    expect(buttons).toHaveLength(1);
    fireEvent.click(buttons[0]);

    expect(
      screen.getByRole('heading', { name: '报送缺件' }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('已报工厂')).toBeChecked();
    expect(screen.getByLabelText('工厂补货在途')).not.toBeChecked();
  });

  it('缺件备注为空时不发请求并提示', async () => {
    await openDetail();
    fireEvent.click(screen.getByRole('button', { name: '报送缺件' }));
    fireEvent.click(screen.getByRole('button', { name: '提交报送' }));

    expect(api.put).not.toHaveBeenCalled();
    expect(screen.getByText('请填写缺件备注。')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: '报送缺件' }),
    ).toBeInTheDocument();
  });

  it('备注超过 500 字时不发请求并提示', async () => {
    await openDetail();
    fireEvent.click(screen.getByRole('button', { name: '报送缺件' }));
    fireEvent.change(screen.getByLabelText('备注'), {
      target: { value: '缺'.repeat(501) },
    });
    fireEvent.click(screen.getByRole('button', { name: '提交报送' }));

    expect(api.put).not.toHaveBeenCalled();
    expect(screen.getByText('备注不能超过 500 个字符。')).toBeInTheDocument();
  });

  it('提交缺件带正确的地址、状态与备注', async () => {
    await openDetail();
    api.put.mockResolvedValueOnce(okJson({}));

    fireEvent.click(screen.getByRole('button', { name: '报送缺件' }));
    fireEvent.change(screen.getByLabelText('备注'), {
      target: { value: '支架缺 2 件' },
    });
    fireEvent.click(screen.getByLabelText('工厂补货在途'));
    fireEvent.click(screen.getByRole('button', { name: '提交报送' }));

    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith(
        '/shipyard/inbound/tickets/t-1/shortage',
        { status: 'IN_TRANSIT', note: '支架缺 2 件' },
      );
    });
  });

  it('报送成功后关闭弹窗、刷新详情并提示成功', async () => {
    await openDetail(ticketsPayload, refreshedTicketsPayload);
    api.put.mockResolvedValueOnce(okJson({}));
    expect(detailCalls()).toBe(1);

    const ticketRow = () => screen.getByText('T-20261209-001').closest('tr');
    expect(within(ticketRow()).getByText('—')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '报送缺件' }));
    fireEvent.change(screen.getByLabelText('备注'), {
      target: { value: '等待工厂补货' },
    });
    fireEvent.click(screen.getByRole('button', { name: '提交报送' }));

    await waitFor(() => expect(detailCalls()).toBe(2));
    expect(screen.queryByRole('heading', { name: '报送缺件' })).toBeNull();
    expect(
      await screen.findByText('票号 T-20261209-001 的缺件已报送。'),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(within(ticketRow()).getByText('REPORTED')).toBeInTheDocument();
    });
    expect(within(ticketRow()).queryByText('—')).toBeNull();
  });

  it('已全部到货时在弹窗内显示可读中文，不透传后端原文', async () => {
    await openDetail();
    api.put.mockResolvedValueOnce({
      ok: false,
      status: 409,
      json: () => Promise.resolve({
        error: 'shortage_state_conflict',
        message: 'ticket already fully received',
      }),
    });

    fireEvent.click(screen.getByRole('button', { name: '报送缺件' }));
    fireEvent.change(screen.getByLabelText('备注'), {
      target: { value: '缺件' },
    });
    fireEvent.click(screen.getByRole('button', { name: '提交报送' }));

    expect(
      await screen.findByText('票货已全部到货，不需要登记缺件。'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: '报送缺件' }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/already fully received/)).toBeNull();
  });

  it('只读角色不显示报送缺件按钮', async () => {
    authState.role = 'RECEIVER';
    await openDetail();

    expect(screen.getByText('T-20261209-001')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '报送缺件' })).toBeNull();
  });

  it('缺件为 0 的票货不显示报送缺件按钮', async () => {
    await openDetail({
      ...ticketsPayload,
      tickets: [ticketsPayload.tickets[1]],
    });

    expect(screen.getByText('T-20261209-002')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '报送缺件' })).toBeNull();
  });

  it('详情没有票货时不渲染票货与缺件区', async () => {
    mockInbound({ ...ticketsPayload, tickets: [] });
    render(<ShipyardInbound />);
    fireEvent.click(await screen.findByText('IN-20261209-001'));
    await screen.findByRole('heading', { name: '入库清单预览' });

    expect(screen.queryByRole('heading', { name: '票货与缺件' })).toBeNull();
  });

  it('有照片的票货显示数量，点击后按 photo_id 渲染图片', async () => {
    await openDetail(photosPayload);

    const ticketRow = screen.getByText('T-20261209-001').closest('tr');
    expect(within(ticketRow).getByText('2 张')).toBeInTheDocument();

    fireEvent.click(
      within(ticketRow).getByRole('button', { name: '查看照片' }),
    );

    expect(
      screen.getByRole('heading', { name: '票货照片' }),
    ).toBeInTheDocument();
    const photos = screen.getAllByRole('img');
    expect(photos).toHaveLength(2);
    expect(photos[0]).toHaveAttribute(
      'src',
      '/api/shipyard/photos/photo-pallet-1',
    );
    expect(photos[1]).toHaveAttribute(
      'src',
      '/api/shipyard/photos/photo-difference-1',
    );
  });

  it('照片弹窗展示类型、标签后缀、上传人与上传时间', async () => {
    await openDetail(photosPayload);
    fireEvent.click(screen.getByRole('button', { name: '查看照片' }));

    const dialog = screen
      .getByRole('heading', { name: '票货照片' })
      .closest('.modal');
    expect(within(dialog).getByText('托盘')).toBeInTheDocument();
    expect(within(dialog).getByText('差异')).toBeInTheDocument();
    expect(within(dialog).getByText('P-01')).toBeInTheDocument();
    expect(within(dialog).getByText('field-1')).toBeInTheDocument();
    expect(within(dialog).getByText('2026-12-09 02:03')).toBeInTheDocument();
    expect(within(dialog).getAllByText('—').length).toBeGreaterThan(0);
  });

  it('无照片的票货显示无照片且不提供查看按钮', async () => {
    await openDetail();

    const ticketRow = screen.getByText('T-20261209-001').closest('tr');
    expect(within(ticketRow).getByText('无照片')).toBeInTheDocument();
    expect(
      within(ticketRow).queryByRole('button', { name: '查看照片' }),
    ).toBeNull();
    expect(
      screen.queryByRole('heading', { name: '票货照片' }),
    ).toBeNull();
  });

  it('图片加载失败后替换为占位文案且不影响其他照片', async () => {
    await openDetail(photosPayload);
    fireEvent.click(screen.getByRole('button', { name: '查看照片' }));

    const photos = screen.getAllByRole('img');
    expect(photos).toHaveLength(2);
    fireEvent.error(photos[0]);

    expect(await screen.findByText('图片无法加载')).toBeInTheDocument();
    expect(screen.getAllByRole('img')).toHaveLength(1);
    expect(screen.getByRole('heading', { name: '票货照片' })).toBeInTheDocument();
  });

  it('关闭后重新打开照片弹窗，失败占位被清空且图片重新加载', async () => {
    await openDetail(photosPayload);
    fireEvent.click(screen.getByRole('button', { name: '查看照片' }));
    fireEvent.error(screen.getAllByRole('img')[0]);
    expect(await screen.findByText('图片无法加载')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(
      screen.queryByRole('heading', { name: '票货照片' }),
    ).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '查看照片' }));
    expect(screen.getAllByRole('img')).toHaveLength(2);
    expect(screen.queryByText('图片无法加载')).toBeNull();
  });
});
