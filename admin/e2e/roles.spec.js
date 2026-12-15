import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { test, expect } from '@playwright/test';
import { loginAs } from './fixtures.js';
import { createApi } from './api.js';

// B75: role matrix for the admin E2E. These tests are read-only: they assert
// navigation visibility, write-button gates and backend permission denials.
// The dev database is restored by tools/e2e_ui/run.ps1 after the run.
test.describe.configure({ mode: 'serial' });

const ADMIN_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATE_DIR = process.env.E2E_STATE_DIR
  || path.join(ADMIN_ROOT, '.run', 'e2e-ui');

const SIDEBAR_LINKS = {
  inventory: '船厂库存看板',
  reports: '船厂报表',
  outbound: '船厂正式出库',
  inboundImport: '船厂入库导入',
  acceptance: '到货验收单',
  inboundActivity: '入库动态',
  settings: '船厂后台设置',
  auditLog: '审计日志',
  masterData: '基础数据',
};

// B75 role facts from the task book: visible/absent links per seeded account.
const ROLE_CASES = [
  {
    role: 'admin',
    visible: [
      SIDEBAR_LINKS.inventory,
      SIDEBAR_LINKS.reports,
      SIDEBAR_LINKS.outbound,
      SIDEBAR_LINKS.inboundImport,
      SIDEBAR_LINKS.acceptance,
      SIDEBAR_LINKS.inboundActivity,
      SIDEBAR_LINKS.settings,
      SIDEBAR_LINKS.auditLog,
      SIDEBAR_LINKS.masterData,
    ],
    hidden: [],
  },
  {
    role: 'manager',
    visible: [
      SIDEBAR_LINKS.inventory,
      SIDEBAR_LINKS.reports,
      SIDEBAR_LINKS.outbound,
      SIDEBAR_LINKS.inboundImport,
      SIDEBAR_LINKS.acceptance,
      SIDEBAR_LINKS.inboundActivity,
      SIDEBAR_LINKS.settings,
      SIDEBAR_LINKS.auditLog,
    ],
    hidden: [SIDEBAR_LINKS.masterData],
  },
  {
    role: 'receiver',
    visible: [SIDEBAR_LINKS.inboundActivity],
    hidden: [
      SIDEBAR_LINKS.inventory,
      SIDEBAR_LINKS.reports,
      SIDEBAR_LINKS.outbound,
      SIDEBAR_LINKS.inboundImport,
      SIDEBAR_LINKS.acceptance,
      SIDEBAR_LINKS.settings,
      SIDEBAR_LINKS.auditLog,
      SIDEBAR_LINKS.masterData,
    ],
  },
  {
    role: 'outbound',
    visible: [SIDEBAR_LINKS.inventory, SIDEBAR_LINKS.outbound],
    hidden: [
      SIDEBAR_LINKS.reports,
      SIDEBAR_LINKS.inboundImport,
      SIDEBAR_LINKS.acceptance,
      SIDEBAR_LINKS.inboundActivity,
      SIDEBAR_LINKS.settings,
      SIDEBAR_LINKS.auditLog,
      SIDEBAR_LINKS.masterData,
    ],
  },
  {
    role: 'viewer',
    visible: [
      SIDEBAR_LINKS.inventory,
      SIDEBAR_LINKS.outbound,
      SIDEBAR_LINKS.inboundActivity,
      SIDEBAR_LINKS.auditLog,
    ],
    hidden: [
      SIDEBAR_LINKS.reports,
      SIDEBAR_LINKS.inboundImport,
      SIDEBAR_LINKS.acceptance,
      SIDEBAR_LINKS.settings,
      SIDEBAR_LINKS.masterData,
    ],
  },
];

function clearCachedSession(role) {
  const cacheFile = path.join(STATE_DIR, `${role}.json`);
  if (fs.existsSync(cacheFile)) fs.rmSync(cacheFile, { force: true });
}

// The task book asks these role cases to exercise the real login page, not a
// cached storageState. Removing the cache and cookies forces loginAs down the
// form-submit path for each role.
async function loginFresh(page, role) {
  await page.context().clearCookies();
  clearCachedSession(role);
  await loginAs(page, role);
}

async function findGateFixture() {
  const api = await createApi('manager');
  try {
    const tickets = await api.listTickets({ status: 'IN_STOCK' });
    const ticket = (tickets.items || []).find((row) => row.pallet_count > 0);
    if (!ticket) throw new Error('没有可用的 IN_STOCK 且有托票');

    const ordersResponse = await api.rawGet(
      '/shipyard/outbound/orders?warehouse_id=1&limit=200',
    );
    expect(ordersResponse.status).toBe(200);
    const order = (ordersResponse.body?.orders || []).find(
      (row) => row.status === 'LOADED',
    );
    if (!order) throw new Error('没有可用的 LOADED 出库单');
    return { ticket, order };
  } finally {
    await api.dispose();
  }
}

let gateFixture;
test.beforeAll(async () => {
  gateFixture = await findGateFixture();
});

async function openTicketDetail(page, ticketNo) {
  await page.getByRole('link', { name: SIDEBAR_LINKS.inventory, exact: true }).click();
  await expect(page).toHaveURL(/\/shipyard-inventory$/);
  await page.getByLabel('搜索票货').fill(ticketNo);
  const row = page
    .locator('section.shipyard-ticket-list tbody tr')
    .filter({ hasText: ticketNo })
    .first();
  await expect(row).toBeVisible({ timeout: 15000 });
  await row.click();

  const modal = page.locator('.modal').filter({
    has: page.getByRole('heading', { name: `票货 ${ticketNo}`, exact: true }),
  });
  await expect(modal).toBeVisible();
  return modal;
}

async function closeModal(modal) {
  await modal.locator('.modal-close').click();
  await expect(modal).toHaveCount(0);
}

async function openOrderDetail(page, orderNo) {
  await page.getByRole('link', { name: SIDEBAR_LINKS.outbound, exact: true }).click();
  await expect(page).toHaveURL(/\/shipyard-outbound$/);

  const ordersSection = page
    .getByRole('heading', { name: '正式出库任务与装车' })
    .locator('xpath=ancestor::section[1]');
  const orderRow = ordersSection.locator('tbody tr').filter({ hasText: orderNo });
  await expect(orderRow).toBeVisible({ timeout: 20000 });
  await orderRow.getByRole('button', { name: '查看任务' }).click();

  const detailHeading = page.getByRole('heading', {
    name: `正式出库单 · ${orderNo}`,
    exact: true,
  });
  await expect(detailHeading).toBeVisible({ timeout: 15000 });
  return detailHeading.locator('xpath=ancestor::section[1]');
}

for (const roleCase of ROLE_CASES) {
  test(`角色 ${roleCase.role}：真实登录、仓库选择器与侧栏门禁`, async ({ page }) => {
    await loginFresh(page, roleCase.role);
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByText('无权限访问，请联系管理员')).toHaveCount(0);
    await expect(page.locator('span.topbar-wh-picker')).toContainText('APT-LAB');

    for (const name of roleCase.visible) {
      await expect(page.getByRole('link', { name, exact: true })).toBeVisible();
    }
    for (const name of roleCase.hidden) {
      await expect(page.getByRole('link', { name, exact: true })).toHaveCount(0);
    }
  });
}

for (const role of ['outbound', 'viewer']) {
  test(`写入口门禁：${role.toUpperCase()} 无拆票/撤销装车/退回入库`, async ({ page }) => {
    const { ticket, order } = gateFixture;
    await loginFresh(page, role);

    const ticketModal = await openTicketDetail(page, ticket.ticket_no);
    await expect(
      ticketModal.getByRole('button', { name: '拆票', exact: true }),
    ).toHaveCount(0);
    await closeModal(ticketModal);

    const detail = await openOrderDetail(page, order.outbound_order_no);
    await expect(
      detail.getByRole('button', { name: '撤销装车', exact: true }),
    ).toHaveCount(0);
    await expect(
      detail.getByRole('button', { name: '退回入库', exact: true }),
    ).toHaveCount(0);
  });
}

test('写入口门禁：ADMIN 同一票据与装车单可见三个写按钮', async ({ page }) => {
  const { ticket, order } = gateFixture;
  await loginFresh(page, 'admin');

  const ticketModal = await openTicketDetail(page, ticket.ticket_no);
  await expect(
    ticketModal.getByRole('button', { name: '拆票', exact: true }),
  ).toBeVisible();
  await closeModal(ticketModal);

  const detail = await openOrderDetail(page, order.outbound_order_no);
  await expect(
    detail.getByRole('button', { name: '撤销装车', exact: true }),
  ).toBeVisible();
  await expect(
    detail.getByRole('button', { name: '退回入库', exact: true }),
  ).toBeVisible();
});

function ticketSnapshots(items) {
  return (items || [])
    .map((row) => ({
      ticket_id: row.ticket_id,
      ticket_no: row.ticket_no,
      status: row.status,
      pallet_count: row.pallet_count,
      tag_suffixes: row.tag_suffixes,
      on_hand_quantity: row.on_hand_quantity,
    }))
    .sort((left, right) => left.ticket_id.localeCompare(right.ticket_id));
}

test('越权 API：RECEIVER 读取库存票返回 403 且数据不变', async () => {
  const manager = await createApi('manager');
  const receiver = await createApi('receiver');
  try {
    const before = await manager.listTickets({});
    const response = await receiver.rawGet(
      '/shipyard/inventory/tickets?warehouse_id=1',
    );
    expect(response.status).toBe(403);

    const after = await manager.listTickets({});
    expect(ticketSnapshots(after.items)).toEqual(ticketSnapshots(before.items));
  } finally {
    await receiver.dispose();
    await manager.dispose();
  }
});

test('越权 API：VIEWER 拆票返回 403 且原票未变、无新票', async () => {
  const manager = await createApi('manager');
  const viewer = await createApi('viewer');
  try {
    const beforeList = await manager.listTickets({ status: 'IN_STOCK' });
    const candidate = (beforeList.items || []).find(
      (row) => row.pallet_count > 0,
    );
    if (!candidate) throw new Error('没有可用的 IN_STOCK 且有托票');

    const before = await manager.getTicket(candidate.ticket_id);
    const suffix = before.pallets?.[0]?.tag_suffix
      || before.tag_suffixes?.[0];
    expect(suffix).toBeTruthy();

    const response = await viewer.rawPost(
      `/shipyard/inbound/tickets/${candidate.ticket_id}/split`,
      {
        tag_suffixes: [suffix],
        reason: 'B75 越权拆票应被拒绝',
      },
    );
    expect(response.status).toBe(403);

    const after = await manager.getTicket(candidate.ticket_id);
    expect(after.status).toBe(before.status);
    expect(after.pallet_count).toBe(before.pallet_count);
    expect(after.tag_suffixes).toEqual(before.tag_suffixes);
    expect(after.on_hand_quantity).toBe(before.on_hand_quantity);

    const afterList = await manager.listTickets({ status: 'IN_STOCK' });
    expect(ticketSnapshots(afterList.items)).toEqual(
      ticketSnapshots(beforeList.items),
    );
  } finally {
    await viewer.dispose();
    await manager.dispose();
  }
});
