import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api.js', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
}));

vi.mock('../warehouse.jsx', () => ({
  useWarehouse: () => ({ warehouseId: 1 }),
}));

import i18n from '../i18n/index.js';
import { api } from '../api.js';
import Zones from '../pages/Zones.jsx';

function okJson(data) {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve(data),
  });
}

async function renderLoaded() {
  render(<Zones />);
  // The empty-state row means the zones request already settled, so the modal
  // below opens on a quiet component.
  await screen.findByText('未找到库区');
}

async function openCreateModal() {
  await renderLoaded();
  fireEvent.click(screen.getByRole('button', { name: '新建库区' }));
  return screen.getByRole('combobox');
}

describe('Zones zone types', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage('zh-CN');
    api.get.mockImplementation((path) => {
      if (path.startsWith('/admin/zones')) return okJson({ zones: [] });
      return okJson({});
    });
  });

  // B67 / D-38: without QUARANTINE in this list a warehouse cannot be given a
  // quarantine zone, and the quarantine endpoint answers `quarantine_zone_missing`.
  it('区域类型下拉可选 QUARANTINE', async () => {
    const select = await openCreateModal();

    expect(within(select).getByRole('option', { name: 'QUARANTINE' })).toBeInTheDocument();
    expect(
      Array.from(select.options).map((option) => option.value),
    ).toEqual([
      '',
      'RECEIVING',
      'STORAGE',
      'PICKING',
      'STAGING',
      'SHIPPING',
      'QUARANTINE',
    ]);
  });

  it('选中 QUARANTINE 后保存请求带上 zone_type', async () => {
    const select = await openCreateModal();
    const dialog = select.closest('.modal');
    const [codeInput, nameInput] = within(dialog).getAllByRole('textbox');
    fireEvent.change(codeInput, { target: { value: 'Q1' } });
    fireEvent.change(nameInput, { target: { value: '隔离区' } });
    fireEvent.change(select, { target: { value: 'QUARANTINE' } });
    api.post.mockResolvedValue(okJson({ zone: { zone_id: 1 } }));

    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][0]).toBe('/admin/zones');
    expect(api.post.mock.calls[0][1]).toMatchObject({
      warehouse_id: 1,
      zone_code: 'Q1',
      zone_name: '隔离区',
      zone_type: 'QUARANTINE',
    });

    // The success path closes the modal and reloads the list; let both settle.
    await waitFor(() => expect(screen.queryByRole('combobox')).toBeNull());
    await act(async () => {
      await Promise.resolve();
    });
  });
});
