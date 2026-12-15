import { test, expect } from '@playwright/test';
import { loginAs } from './fixtures.js';

// B71 first read-only smoke chain: login → outbound page → LOADED order
// detail → open the return-to-stock dialog → cancel. Nothing is submitted, so
// the restored dev database must be identical to the pre-run backup.
test('打开一张已装车出库单的退回入库弹窗并取消，不提交', async ({ page }) => {
  const returnWrites = [];
  page.on('request', (request) => {
    if (
      request.method() === 'POST'
      && /\/shipyard\/outbound\/orders\/[^/]+\/returns/.test(request.url())
    ) {
      returnWrites.push(request.url());
    }
  });

  // B72: the login page accepts any valid account (page permissions decide
  // what each page can do), so the smoke logs in as the shipyard manager.
  await loginAs(page, 'manager');
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole('link', { name: '船厂正式出库' })).toBeVisible();
  await expect(page.getByText('无权限访问，请联系管理员')).toHaveCount(0);
  // B73: the manager has no "warehouses" page grant; the topbar picker must
  // still show the warehouse seeded from the login-only /warehouses/list API.
  await expect(page.locator('span.topbar-wh-picker')).toContainText('APT-LAB');

  await page.getByRole('link', { name: '船厂正式出库' }).click();
  await expect(page).toHaveURL(/\/shipyard-outbound$/);

  const ordersHeading = page.getByRole('heading', { name: '正式出库任务与装车' });
  await expect(ordersHeading).toBeVisible({ timeout: 20000 });
  const ordersSection = ordersHeading.locator('xpath=ancestor::section[1]');
  const ordersTable = ordersSection.locator('table').first();

  const loadedRows = ordersTable.locator('tbody tr').filter({ hasText: '已装车' });
  await expect(loadedRows.first()).toBeVisible({ timeout: 20000 });
  expect(await loadedRows.count()).toBeGreaterThan(0);

  await loadedRows.first().getByRole('button', { name: '查看任务' }).click();

  const returnButton = page.getByRole('button', { name: '退回入库', exact: true });
  await expect(returnButton).toBeVisible({ timeout: 15000 });
  await returnButton.click();

  const returnModal = page.locator('.modal').filter({
    has: page.getByRole('heading', { name: '退回入库', exact: true }),
  });
  await expect(returnModal).toBeVisible();
  await expect(returnModal.getByText('退回只把这一票货放回库存，出库单与装车记录保持不变。'))
    .toBeVisible();

  await returnModal.getByRole('button', { name: '取消', exact: true }).click();
  await expect(returnModal).toHaveCount(0);
  expect(returnWrites).toEqual([]);
});
