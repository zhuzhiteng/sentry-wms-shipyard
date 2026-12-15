import { test, expect } from '@playwright/test';
import { loginAs } from './fixtures.js';
import { createApi } from './api.js';

// B74 admin business chains. The fixtures are built through the public HTTP
// API, then the operation itself is performed through the real UI; every
// write is read back through the API. The dev database is restored by
// tools/e2e_ui/run.ps1 after the run — no test cleans up after itself.
test.describe.configure({ mode: 'serial' });

// One ticket must not be reused across the three chains, including the new
// ticket a split creates and the ticket a return puts back into stock.
const usedTicketIds = new Set();

async function pickInStock(api, label, predicate) {
  const data = await api.listTickets({ status: 'IN_STOCK' });
  const ticket = (data.items || []).find(
    (row) => !usedTicketIds.has(row.ticket_id) && predicate(row),
  );
  if (!ticket) throw new Error(`没有可用的 IN_STOCK 票：${label}`);
  usedTicketIds.add(ticket.ticket_id);
  return ticket;
}

test('装车闸门 → 退回入库 → 撤销装车', async ({ page }) => {
  const api = await createApi();
  try {
    const ticket = await pickInStock(
      api,
      '装车闸门链',
      (row) => row.pallet_count > 0,
    );
    const fixture = await api.createLoadedOrder(ticket.ticket_id);
    const loaded = await api.getOrder(fixture.orderId);
    expect(loaded.order.status).toBe('LOADED');

    await loginAs(page, 'manager');
    await page.getByRole('link', { name: '船厂正式出库' }).click();
    await expect(page).toHaveURL(/\/shipyard-outbound$/);

    const ordersSection = page
      .getByRole('heading', { name: '正式出库任务与装车' })
      .locator('xpath=ancestor::section[1]');
    const orderRow = ordersSection.locator('tbody tr').filter({
      hasText: fixture.orderNo,
    });
    await expect(orderRow).toBeVisible({ timeout: 20000 });
    await orderRow.getByRole('button', { name: '查看任务' }).click();

    const detailHeading = page.getByRole('heading', {
      name: `正式出库单 · ${fixture.orderNo}`,
      exact: true,
    });
    await expect(detailHeading).toBeVisible({ timeout: 15000 });
    const detailSection = detailHeading.locator('xpath=ancestor::section[1]');

    // 装车闸门（负向）：任务仍 OUTBOUND，但订单 LOADED 时撤销出库必须被挡。
    await detailSection
      .getByRole('button', { name: '撤销出库', exact: true })
      .click();
    const reverseModal = page.locator('.modal').filter({
      has: page.getByRole('heading', { name: '撤销出库', exact: true }),
    });
    await expect(reverseModal).toBeVisible();
    await reverseModal.getByLabel('撤销原因').fill('B74 装车闸门：撤销出库应被拒绝');
    await reverseModal.getByRole('button', { name: '确认撤销', exact: true }).click();
    await expect(
      reverseModal.getByText('该出库单已装车 → 请先撤销装车再撤销出库。'),
    ).toBeVisible();

    const afterGate = await api.getOrder(fixture.orderId);
    expect(afterGate.order.status).toBe('LOADED');
    expect(
      afterGate.tasks.find((row) => row.task_id === fixture.taskId)?.status,
    ).toBe('OUTBOUND');
    expect(await api.reversalsForTask(fixture.taskId)).toHaveLength(0);

    await reverseModal.getByRole('button', { name: '取消', exact: true }).click();
    await expect(reverseModal).toHaveCount(0);

    // 退回入库正链：先选该票、填原因，再由 API 复核订单仍 LOADED、票回库。
    await detailSection
      .getByRole('button', { name: '退回入库', exact: true })
      .click();
    const returnModal = page.locator('.modal').filter({
      has: page.getByRole('heading', { name: '退回入库', exact: true }),
    });
    await expect(returnModal).toBeVisible();
    await returnModal.getByLabel('退回票货').selectOption(fixture.ticketId);
    await returnModal
      .getByLabel('退回原因')
      .fill('B74 退回入库正链：整票退回');
    await returnModal.getByRole('button', { name: '确认退回', exact: true }).click();
    await expect(
      page.getByText('票货已退回入库。', { exact: true }),
    ).toBeVisible();
    await expect(returnModal).toHaveCount(0);

    await expect(
      detailSection.getByRole('heading', { name: '退回记录', exact: true }),
    ).toBeVisible();
    const returnsTable = detailSection
      .locator('h4', { hasText: '退回记录' })
      .locator('xpath=following-sibling::div[1]//table');
    const returnRow = returnsTable
      .locator('tbody tr')
      .filter({ hasText: fixture.ticketNo });
    await expect(returnRow).toBeVisible();
    await expect(returnRow).toContainText('B74 退回入库正链：整票退回');

    const afterReturn = await api.getOrder(fixture.orderId);
    expect(afterReturn.order.status).toBe('LOADED');
    const returnRecord = afterReturn.returns.find(
      (row) => row.ticket_id === fixture.ticketId,
    );
    expect(returnRecord?.ticket_no).toBe(fixture.ticketNo);
    expect((await api.getTicket(fixture.ticketId)).status).toBe('IN_STOCK');

    // 撤销装车正链：退回后订单仍是 LOADED，撤销装车回到已出库。
    await detailSection
      .getByRole('button', { name: '撤销装车', exact: true })
      .click();
    const unloadModal = page.locator('.modal').filter({
      has: page.getByRole('heading', { name: '撤销装车', exact: true }),
    });
    await expect(unloadModal).toBeVisible();
    await unloadModal.getByLabel('撤销原因').fill('B74 撤销装车正链');
    await unloadModal
      .getByRole('button', { name: '确认撤销装车', exact: true })
      .click();
    await expect(
      page.getByText('装车已撤销，单据回到已出库。', { exact: true }),
    ).toBeVisible();
    await expect(unloadModal).toHaveCount(0);
    await expect(
      detailSection
        .locator('.shipyard-section-heading')
        .getByText('已出库', { exact: true }),
    ).toBeVisible();

    expect((await api.getOrder(fixture.orderId)).order.status).toBe('OUTBOUND');
  } finally {
    await api.dispose();
  }
});

test('拆票：只拆 1 托，原票少 1 托、新票存在', async ({ page }) => {
  const api = await createApi();
  try {
    const ticket = await pickInStock(
      api,
      '拆票链',
      (row) => row.pallet_count >= 2,
    );
    const before = await api.getTicket(ticket.ticket_id);
    const selectedSuffix = before.pallets?.[0]?.tag_suffix;
    expect(selectedSuffix).toBeTruthy();
    const beforeList = await api.listTickets({ status: 'IN_STOCK' });
    const beforeIds = new Set((beforeList.items || []).map((row) => row.ticket_id));

    await loginAs(page, 'manager');
    await page.getByRole('link', { name: '船厂库存看板' }).click();
    await expect(page).toHaveURL(/\/shipyard-inventory$/);

    await page.getByLabel('搜索票货').fill(before.ticket_no);
    const row = page
      .locator('section.shipyard-ticket-list tbody tr')
      .filter({ hasText: before.ticket_no })
      .first();
    await expect(row).toBeVisible({ timeout: 15000 });
    await row.click();

    const detailModal = page.locator('.modal').filter({
      has: page.getByRole('heading', {
        name: `票货 ${before.ticket_no}`,
        exact: true,
      }),
    });
    await expect(detailModal).toBeVisible();
    await detailModal.getByRole('button', { name: '拆票', exact: true }).click();

    const splitModal = page.locator('.modal').filter({
      has: page.getByRole('heading', {
        name: `拆票 ${before.ticket_no}`,
        exact: true,
      }),
    });
    await expect(splitModal).toBeVisible();
    await splitModal.getByLabel(`选择托 ${selectedSuffix}`).check();
    await splitModal.getByLabel('拆票原因').fill('B74 拆票链：只拆 1 托');
    await splitModal.getByRole('button', { name: '确认拆票', exact: true }).click();
    await expect(detailModal.getByText(/已拆票：新票/)).toBeVisible();

    const sourceAfter = await api.getTicket(ticket.ticket_id);
    expect(sourceAfter.pallet_count).toBe(before.pallet_count - 1);
    expect(sourceAfter.tag_suffixes).not.toContain(selectedSuffix);

    const afterList = await api.listTickets({ status: 'IN_STOCK' });
    const created = (afterList.items || []).filter(
      (item) => !beforeIds.has(item.ticket_id),
    );
    expect(created).toHaveLength(1);
    const newTicket = created[0];
    expect(newTicket.status).toBe('IN_STOCK');
    expect(newTicket.material_code).toBe(before.material_code);
    expect(newTicket.pallet_count).toBe(1);
    expect(newTicket.tag_suffixes).toEqual([selectedSuffix]);
    usedTicketIds.add(newTicket.ticket_id);
  } finally {
    await api.dispose();
  }
});

test('隔离合格回库：隔离 1 件后从库存页合格回库', async ({ page }) => {
  const api = await createApi();
  try {
    const ticket = await pickInStock(
      api,
      '隔离链',
      (row) => Number(row.on_hand_quantity) > 1,
    );
    // The dev warehouse has no QUARANTINE zone; seed one through the admin
    // warehouse API (restored by run.ps1 with the rest of the test data).
    await api.ensureQuarantineBin();
    const seeded = await api.quarantineTicket(
      ticket.ticket_id,
      1,
      'B74 隔离种子：抽检 1 件不合格',
    );
    const quarantined = seeded.quarantine;
    expect(quarantined.status).toBe('QUARANTINED');

    await loginAs(page, 'manager');
    await page.getByRole('link', { name: '船厂库存看板' }).click();
    await expect(page).toHaveURL(/\/shipyard-inventory$/);

    await page
      .locator('.filter-bar')
      .getByLabel('状态', { exact: true })
      .selectOption('QUARANTINED');
    await page.getByLabel('搜索票货').fill(quarantined.ticket_no);
    const row = page
      .locator('section.shipyard-ticket-list tbody tr')
      .filter({ hasText: quarantined.ticket_no })
      .first();
    await expect(row).toBeVisible({ timeout: 15000 });
    await row.getByRole('button', { name: '合格回库', exact: true }).click();

    const modal = page.locator('.modal').filter({
      has: page.getByRole('heading', {
        name: `隔离处置 · 合格回库 ${quarantined.ticket_no}`,
        exact: true,
      }),
    });
    await expect(modal).toBeVisible();
    const binSelect = modal.getByLabel('目标库位');
    await expect
      .poll(async () => binSelect.locator('option').count(), { timeout: 10000 })
      .toBeGreaterThan(1);
    await binSelect.selectOption({ index: 1 });
    await modal.getByLabel('处置原因').fill('B74 隔离链：合格回库');
    await modal.getByRole('button', { name: '确认回库', exact: true }).click();
    await expect(page.getByText('已合格回库。', { exact: true })).toBeVisible();

    const after = await api.getTicket(quarantined.ticket_id);
    expect(after.status).toBe('IN_STOCK');
  } finally {
    await api.dispose();
  }
});
