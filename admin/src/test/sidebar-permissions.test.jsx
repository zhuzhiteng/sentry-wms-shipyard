import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api.js', () => ({
  api: { get: vi.fn() },
}));

const warehouseState = vi.hoisted(() => ({ warehouseId: 1 }));

vi.mock('../warehouse.jsx', () => ({
  useWarehouse: () => ({ warehouseId: warehouseState.warehouseId }),
}));

const authState = vi.hoisted(() => ({ user: { role: 'ADMIN' } }));

vi.mock('../auth.jsx', () => ({
  useAuth: () => ({ user: authState.user }),
}));

import { api } from '../api.js';
import Sidebar from '../components/Sidebar.jsx';

const TARGET_LINKS = [
  '船厂库存看板',
  '船厂报表',
  '船厂正式出库',
  '船厂入库导入',
  '到货验收单',
  '入库动态',
  '船厂后台设置',
  '审计日志',
  '基础数据',
];

function renderSidebar(user) {
  authState.user = user;
  return render(
    <MemoryRouter>
      <Sidebar />
    </MemoryRouter>,
  );
}

async function waitForSidebar() {
  await screen.findByRole('navigation');
}

function expectVisible(names) {
  for (const name of names) {
    expect(screen.getByRole('link', { name, exact: true })).toBeInTheDocument();
  }
}

function expectHidden(names) {
  for (const name of names) {
    expect(screen.queryByRole('link', { name, exact: true })).toBeNull();
  }
}

beforeEach(() => {
  authState.user = { role: 'ADMIN' };
  warehouseState.warehouseId = 1;
  api.get.mockReset();
  api.get.mockImplementation(() =>
    Promise.resolve({
      ok: false,
      status: 403,
      json: () => Promise.resolve({}),
    }),
  );
});

describe('侧栏页面权限过滤', () => {
  it('ADMIN 未提供 allowed_pages 时仍可见全部目标链接', async () => {
    renderSidebar({ role: 'ADMIN' });
    await waitForSidebar();

    expectVisible(['仪表盘', ...TARGET_LINKS]);
  });

  it('manager 六键：8 项可见、无基础数据', async () => {
    renderSidebar({
      role: 'SHIPYARD_MANAGER',
      allowed_pages: [
        'dashboard',
        'inventory',
        'inbound',
        'shipyard-outbound',
        'shipyard-settings',
        'audit-log',
      ],
    });
    await waitForSidebar();

    expectVisible(['仪表盘', ...TARGET_LINKS.filter((name) => name !== '基础数据')]);
    expectHidden(['基础数据']);
  });

  it('receiver 两键：只可见入库动态', async () => {
    renderSidebar({
      role: 'RECEIVER',
      allowed_pages: ['dashboard', 'inbound'],
    });
    await waitForSidebar();

    expectVisible(['仪表盘', '入库动态']);
    expectHidden(TARGET_LINKS.filter((name) => name !== '入库动态'));
  });

  it('outbound 三键：只可见库存看板与正式出库', async () => {
    renderSidebar({
      role: 'OUTBOUND',
      allowed_pages: ['dashboard', 'inventory', 'shipyard-outbound'],
    });
    await waitForSidebar();

    expectVisible(['仪表盘', '船厂库存看板', '船厂正式出库']);
    expectHidden(
      TARGET_LINKS.filter(
        (name) => name !== '船厂库存看板' && name !== '船厂正式出库',
      ),
    );
  });

  it('viewer 五键：可见看板/出库/入库动态/审计，其余目标链接不可见', async () => {
    renderSidebar({
      role: 'VIEWER',
      allowed_pages: [
        'dashboard',
        'inventory',
        'inbound',
        'shipyard-outbound',
        'audit-log',
      ],
    });
    await waitForSidebar();

    expectVisible(['仪表盘', '船厂库存看板', '船厂正式出库', '入库动态', '审计日志']);
    expectHidden([
      '船厂报表',
      '船厂入库导入',
      '到货验收单',
      '船厂后台设置',
      '基础数据',
    ]);
  });

  it('pageKeys 按任一可见：只有 bins 时基础数据可见且无仪表盘', async () => {
    renderSidebar({ role: 'USER', allowed_pages: ['bins'] });
    await waitForSidebar();

    expectVisible(['基础数据']);
    expectHidden(['仪表盘', '船厂库存看板', '船厂正式出库', '入库动态']);
  });

  it('roles 限制仍生效：USER 有页面键也看不到仅主管入口', async () => {
    renderSidebar({
      role: 'USER',
      allowed_pages: [
        'dashboard',
        'inventory',
        'inbound',
        'shipyard-outbound',
        'shipyard-settings',
        'audit-log',
        'warehouses',
        'bins',
        'zones',
        'preferred-bins',
      ],
    });
    await waitForSidebar();

    expectVisible(['仪表盘', '船厂库存看板', '船厂正式出库', '入库动态', '基础数据']);
    expectHidden(['船厂报表', '船厂入库导入', '到货验收单']);
  });
});
