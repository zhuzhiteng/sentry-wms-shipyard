import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { AuthProvider } from '../auth.jsx';
import { WarehouseProvider, useWarehouse } from '../warehouse.jsx';

function Probe() {
  const { warehouses, warehouseId, warehouse } = useWarehouse();
  return (
    <div>
      <span data-testid="wh-id">{warehouseId ?? 'none'}</span>
      <span data-testid="wh-key">
        {warehouse ? `${warehouse.warehouse_code}|${warehouse.warehouse_name}` : ''}
      </span>
      <span data-testid="wh-list">{JSON.stringify(warehouses)}</span>
    </div>
  );
}

const LIST_BODY = {
  warehouses: [
    { id: 1, name: 'Apartment Test Lab', code: 'APT-LAB' },
    { id: 2, name: 'Virtual Warehouse', code: 'VIRTUAL' },
  ],
};

function mockFetch({ user, admin = { status: 403 }, list = LIST_BODY }) {
  return vi.fn().mockImplementation((input) => {
    const url = typeof input === 'string' ? input : input.url;
    if (url.includes('/api/auth/me')) {
      return Promise.resolve({ status: 200, ok: true, json: async () => user });
    }
    if (url.includes('/api/admin/warehouses')) {
      return Promise.resolve({
        status: admin.status,
        ok: admin.status >= 200 && admin.status < 300,
        json: async () => ({ warehouses: admin.warehouses || [], error: 'Forbidden' }),
      });
    }
    if (url.includes('/api/warehouses/list')) {
      return Promise.resolve({ status: 200, ok: true, json: async () => list });
    }
    return Promise.resolve({ status: 200, ok: true, json: async () => ({}) });
  });
}

function mount(fetchSpy) {
  vi.stubGlobal('fetch', fetchSpy);
  render(
    <AuthProvider>
      <WarehouseProvider>
        <Probe />
      </WarehouseProvider>
    </AuthProvider>,
  );
}

function urlsOf(fetchSpy) {
  return fetchSpy.mock.calls.map(([u]) => (typeof u === 'string' ? u : u.url));
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('WarehouseProvider permission fallback', () => {
  it('falls back to /warehouses/list when /admin/warehouses is 403 and keeps the user warehouse', async () => {
    const fetchSpy = mockFetch({
      user: { user_id: 3, username: 'manager', role: 'SHIPYARD_MANAGER', warehouse_id: 1 },
    });
    mount(fetchSpy);

    await waitFor(() => {
      expect(screen.getByTestId('wh-id')).toHaveTextContent('1');
    });

    expect(JSON.parse(screen.getByTestId('wh-list').textContent)).toEqual([
      { warehouse_id: 1, warehouse_name: 'Apartment Test Lab', warehouse_code: 'APT-LAB' },
    ]);
    expect(screen.getByTestId('wh-key')).toHaveTextContent('APT-LAB|Apartment Test Lab');
    expect(sessionStorage.getItem('sentry_warehouse_id')).toBe('1');
    expect(urlsOf(fetchSpy).some((u) => u.includes('/api/warehouses/list'))).toBe(true);
  });

  it('does not call /warehouses/list when /admin/warehouses succeeds', async () => {
    const fetchSpy = mockFetch({
      user: { user_id: 1, username: 'admin', role: 'ADMIN' },
      admin: {
        status: 200,
        warehouses: [{ warehouse_id: 1, warehouse_code: 'WH1', warehouse_name: 'Main' }],
      },
    });
    mount(fetchSpy);

    await waitFor(() => {
      expect(screen.getByTestId('wh-id')).toHaveTextContent('1');
    });
    expect(screen.getByTestId('wh-key')).toHaveTextContent('WH1|Main');
    expect(urlsOf(fetchSpy).some((u) => u.includes('/api/warehouses/list'))).toBe(false);
  });

  it('keeps the full fallback list when user.warehouse_id is missing', async () => {
    const fetchSpy = mockFetch({
      user: { user_id: 3, username: 'manager', role: 'SHIPYARD_MANAGER' },
    });
    mount(fetchSpy);

    await waitFor(() => {
      expect(screen.getByTestId('wh-id')).toHaveTextContent('1');
    });

    expect(JSON.parse(screen.getByTestId('wh-list').textContent)).toEqual([
      { warehouse_id: 1, warehouse_name: 'Apartment Test Lab', warehouse_code: 'APT-LAB' },
      { warehouse_id: 2, warehouse_name: 'Virtual Warehouse', warehouse_code: 'VIRTUAL' },
    ]);
    expect(sessionStorage.getItem('sentry_warehouse_id')).toBe('1');
  });

  it('falls back to /warehouses/list when /admin/warehouses returns an empty list', async () => {
    const fetchSpy = mockFetch({
      user: { user_id: 1, username: 'admin', role: 'ADMIN' },
      admin: { status: 200, warehouses: [] },
    });
    mount(fetchSpy);

    await waitFor(() => {
      expect(screen.getByTestId('wh-id')).toHaveTextContent('1');
    });

    expect(JSON.parse(screen.getByTestId('wh-list').textContent)).toHaveLength(2);
    expect(urlsOf(fetchSpy).some((u) => u.includes('/api/warehouses/list'))).toBe(true);
  });
});
