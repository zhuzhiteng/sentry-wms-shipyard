import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import en from '../i18n/en.json';
import zhCN from '../i18n/zh-CN.json';

const here = path.dirname(fileURLToPath(import.meta.url));
const srcRoot = path.resolve(here, '..');

const SECTIONS = ['shipyardAcceptance', 'shipyardInbound', 'shipyardOutbound', 'shipyardInventory'];
const SHIPYARD_PAGE_FILES = [
  'pages/ShipyardInbound.jsx',
  'pages/ShipyardOutbound.jsx',
  'pages/ShipyardAcceptance.jsx',
  'pages/ShipyardInventory.jsx',
  'pages/ShipyardSettings.jsx',
  'components/ShipyardCountCreateModal.jsx',
  'components/ShipyardCountDetailModal.jsx',
];
const BANNED_TERMS = ['库区', '仓位', '存放位置', '存放库位', '货位', '波次'];
const RETIRED_TERMS = ['到货清单', '盘点任务', '反冲', '回滚'];

function leaves(node, prefix = '') {
  const out = [];
  Object.entries(node).forEach(([key, value]) => {
    const next = prefix ? `${prefix}.${key}` : key;
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      out.push(...leaves(value, next));
    } else {
      out.push([next, value]);
    }
  });
  return out;
}

function shipyardLeaves(locale) {
  return SECTIONS.flatMap((section) => leaves(locale[section], section));
}

function navAndFallbackLeaves(locale) {
  const nav = Object.entries(locale.nav)
    .filter(([key]) => key.startsWith('shipyard-'))
    .map(([key, value]) => [`nav.${key}`, value]);
  const fallback = Object.entries(locale.fallback)
    .filter(([key]) => key.startsWith('shipyard'))
    .map(([key, value]) => [`fallback.${key}`, value]);
  return [...nav, ...fallback];
}

describe('船厂术语与错误提示', () => {
  it('船厂语言包不含禁用词，也不再使用旧叫法', () => {
    const offenders = [];
    [...shipyardLeaves(zhCN), ...navAndFallbackLeaves(zhCN)].forEach(([key, value]) => {
      BANNED_TERMS.forEach((term) => {
        if (String(value).includes(term)) offenders.push(`${key} -> ${term}: ${value}`);
      });
      RETIRED_TERMS.forEach((term) => {
        if (String(value).includes(term)) offenders.push(`${key} -> ${term}: ${value}`);
      });
    });
    expect(offenders).toEqual([]);
  });

  it('船厂页面源码不含禁用词', () => {
    const offenders = [];
    SHIPYARD_PAGE_FILES.forEach((relative) => {
      const text = fs.readFileSync(path.join(srcRoot, relative), 'utf8');
      BANNED_TERMS.forEach((term) => {
        if (text.includes(term)) offenders.push(`${relative}: ${term}`);
      });
    });
    expect(offenders).toEqual([]);
  });

  it('船厂错误提示统一为「发生了什么 → 下一步」', () => {
    const missing = shipyardLeaves(zhCN)
      .filter(([key]) => key.includes('.errors.'))
      .filter(([, value]) => !String(value).includes('→'))
      .map(([key]) => key);
    const missingEn = shipyardLeaves(en)
      .filter(([key]) => key.includes('.errors.'))
      .filter(([, value]) => !String(value).includes('→'))
      .map(([key]) => key);
    expect(missing).toEqual([]);
    expect(missingEn).toEqual([]);
  });

  it('船厂空态都写清下一步做什么', () => {
    const emptyStateKeys = [
      'shipyardAcceptance.list.empty',
      'shipyardAcceptance.result.emptyItems',
      'shipyardInbound.list.empty',
      'shipyardInbound.list.emptyLines',
      'shipyardInventory.board.empty',
      'shipyardInventory.list.empty',
      'shipyardInventory.detail.emptyPallets',
      'shipyardInventory.move.emptyBins',
      'shipyardInventory.move.emptyHistory',
      'shipyardInventory.count.listEmpty',
      'shipyardInventory.count.createEmptyLines',
      'shipyardInventory.count.emptyZones',
      'shipyardOutbound.reverse.list.empty',
    ];
    const lookup = new Map(shipyardLeaves(zhCN));
    emptyStateKeys.forEach((key) => {
      expect(lookup.get(key), key).toBeTruthy();
      expect(String(lookup.get(key)), key).toContain('→');
    });
  });

  it('船厂中英叶子集合一致且无空值', () => {
    const zhKeys = shipyardLeaves(zhCN).map(([key]) => key).sort();
    const enKeys = shipyardLeaves(en).map(([key]) => key).sort();
    expect(zhKeys).toEqual(enKeys);
    expect(shipyardLeaves(zhCN).filter(([, value]) => !String(value).trim())).toEqual([]);
    expect(shipyardLeaves(en).filter(([, value]) => !String(value).trim())).toEqual([]);
  });

  it('船厂页面关键文案快照', () => {
    const snapshot = {
      navInbound: zhCN.nav['shipyard-inbound'],
      inboundTitle: zhCN.shipyardInbound.title,
      inboundList: zhCN.shipyardInbound.list.title,
      inboundManifestNo: zhCN.shipyardInbound.columns.manifestNo,
      inboundZoneColumn: zhCN.shipyardInbound.tickets.columns.location,
      acceptanceStorageLocation: zhCN.shipyardAcceptance.itemColumns.storage_location,
      acceptanceDiff: zhCN.shipyardAcceptance.diff.title,
      outboundReverseLocation: zhCN.shipyardOutbound.reverse.location,
      outboundVoid: zhCN.shipyardOutbound.void.title,
      inventoryTickets: zhCN.shipyardInventory.board.ticketCount,
      inventoryDetailZone: zhCN.shipyardInventory.detail.fields.zone,
      countListEmpty: zhCN.shipyardInventory.count.listEmpty,
    };
    expect(snapshot).toEqual({
      navInbound: '船厂入库导入',
      inboundTitle: '入库清单导入',
      inboundList: '入库清单',
      inboundManifestNo: '入库清单号',
      inboundZoneColumn: '区域 / 库位',
      acceptanceStorageLocation: '库位',
      acceptanceDiff: '与入库清单差异',
      outboundReverseLocation: '区域 / 库位',
      outboundVoid: '作废正式出库清单',
      inventoryTickets: '票货数',
      inventoryDetailZone: '区域 / 库位',
      countListEmpty: '还没有盘点单 → 点「发起盘点」创建第一张。',
    });
    expect(en.shipyardInbound.title).toBe('Inbound Manifest Import');
    expect(en.shipyardInventory.detail.fields.zone).toBe('Zone / Bin');
  });
});
