import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import process from 'node:process';
import { describe, expect, test } from 'vitest';

const settingsSource = readFileSync(
  resolve(process.cwd(), 'src/pages/ShipyardSettings.jsx'),
  'utf8',
);
const zhCopy = JSON.parse(
  readFileSync(resolve(process.cwd(), 'src/i18n/zh-CN.json'), 'utf8'),
);

describe('ShipyardSettings', () => {
  test('makes global project binding scope explicit', () => {
    // The copy lives in the locale pack (B36), so the page must reference the
    // keys instead of hard-coding Chinese.
    expect(settingsSource).toContain('shipyardSettings.bindings.title');
    expect(settingsSource).toContain('shipyardSettings.bindings.note');

    const { title, note } = zhCopy.shipyardSettings.bindings;
    expect(title).toBe('全局船号 / 工程号 / 制作图绑定');
    expect(note).toContain('所有仓库共享这组船号主数据');
    expect(note).toContain('仓库隔离适用于入库与出库清单、票货、托盘、照片和区域定置');
  });
});
