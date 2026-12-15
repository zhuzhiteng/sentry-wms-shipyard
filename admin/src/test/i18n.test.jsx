/**
 * i18n skeleton tests (batch 01-F).
 *
 * Covers the shell-level contract: Chinese is the default, the TopBar
 * switcher flips the shell to English, the choice is persisted for the
 * next load, and a key missing from zh-CN falls back to en (then to the
 * key itself).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';

// The shell fires background GETs (auth/me, warehouses, dashboard,
// system-info). None of them is the target here; stub them all as ok.
// /auth/me must look like a signed-in ADMIN so the sidebar renders its
// page-key-gated links; every other endpoint can still return {}.
vi.mock('../api.js', () => ({
  api: {
    get: vi.fn((url) => Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve(url === '/auth/me' ? { role: 'ADMIN' } : {}),
    })),
    post: vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({}) })),
    put: vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({}) })),
    delete: vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({}) })),
  },
}));

import { AuthProvider } from '../auth.jsx';
import { WarehouseProvider } from '../warehouse.jsx';
import Layout from '../components/Layout.jsx';
import i18n, {
  changeLocale,
  readStoredLocale,
  LOCALE_STORAGE_KEY,
} from '../i18n/index.js';

function renderShell() {
  return render(
    <MemoryRouter initialEntries={['/']}>
      <AuthProvider>
        <WarehouseProvider>
          <Routes>
            <Route path="/" element={<Layout />}>
              <Route index element={<div>home</div>} />
            </Route>
          </Routes>
        </WarehouseProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

beforeEach(async () => {
  localStorage.clear();
  await changeLocale('zh-CN');
});

describe('i18n shell', () => {
  it('defaults to Chinese and syncs <html lang>', async () => {
    renderShell();

    expect(await screen.findByText('仪表盘')).toBeInTheDocument();
    expect(screen.getByText('船厂正式出库')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('搜索商品、库位、订单…')).toBeInTheDocument();
    expect(i18n.language).toBe('zh-CN');
    expect(document.documentElement.lang).toBe('zh-CN');
  });

  it('switches the shell to English and persists the choice', async () => {
    const view = renderShell();

    await screen.findByText('仪表盘');

    fireEvent.click(screen.getByRole('button', { name: '语言' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'English' }));

    await waitFor(() => {
      expect(screen.getByText('Dashboard')).toBeInTheDocument();
    });
    expect(screen.getByText('Shipyard Outbound')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('Search items, bins, orders...')).toBeInTheDocument();
    expect(document.documentElement.lang).toBe('en');
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe('en');
    expect(readStoredLocale()).toBe('en');

    // "Reload": a fresh module instance re-initialises from localStorage.
    view.unmount();
    const { default: reloaded } = await import('../i18n/index.js?reload');
    expect(reloaded.language).toBe('en');
  });

  it('switches back to Chinese', async () => {
    renderShell();
    await screen.findByText('仪表盘');

    fireEvent.click(screen.getByRole('button', { name: '语言' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'English' }));
    await screen.findByText('Dashboard');

    fireEvent.click(screen.getByRole('button', { name: 'Language' }));
    fireEvent.click(screen.getByRole('menuitem', { name: '中文' }));

    await waitFor(() => {
      expect(screen.getByText('仪表盘')).toBeInTheDocument();
    });
    expect(screen.getByPlaceholderText('搜索商品、库位、订单…')).toBeInTheDocument();
    expect(i18n.language).toBe('zh-CN');
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe('zh-CN');
  });
});

describe('i18n fallback', () => {
  it('falls back to en for a key missing from zh-CN', () => {
    i18n.addResource('en', 'translation', 'test.onlyInEnglish', 'English only');

    expect(i18n.t('test.onlyInEnglish', { lng: 'zh-CN' })).toBe('English only');
    expect(i18n.t('test.onlyInEnglish', { lng: 'en' })).toBe('English only');
  });

  it('falls back to the key itself when it exists in no bundle', () => {
    expect(i18n.t('test.missingEverywhere', { lng: 'zh-CN' })).toBe(
      'test.missingEverywhere',
    );
  });
});
