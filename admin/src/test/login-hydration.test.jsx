import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../warehouse.jsx', () => ({
  useWarehouse: () => ({ warehouseId: 1 }),
}));

import { AuthProvider, useAuth } from '../auth.jsx';
import Sidebar from '../components/Sidebar.jsx';

const MANAGER_PARTIAL = {
  user_id: 2,
  username: 'demo_shipyard_manager',
  full_name: 'Demo Shipyard Manager',
  role: 'SHIPYARD_MANAGER',
  warehouse_id: 1,
  warehouse_ids: [],
  allowed_functions: [],
  must_change_password: false,
};

const MANAGER_FULL = {
  ...MANAGER_PARTIAL,
  allowed_pages: [
    'dashboard',
    'inventory',
    'inbound',
    'shipyard-outbound',
    'shipyard-settings',
    'audit-log',
  ],
};

function Harness() {
  const { user, login } = useAuth();
  const [status, setStatus] = useState('idle');
  const [returnedPages, setReturnedPages] = useState('none');

  async function handleLogin() {
    try {
      const loggedInUser = await login('demo_shipyard_manager', 'ShipyardDemo2026!');
      setReturnedPages(
        loggedInUser?.allowed_pages
          ? JSON.stringify(loggedInUser.allowed_pages)
          : 'missing',
      );
      setStatus('ok');
    } catch {
      setStatus('error');
    }
  }

  return (
    <div>
      <button type="button" onClick={handleLogin}>真实登录</button>
      <div data-testid="login-status">{status}</div>
      <div data-testid="allowed-pages">
        {user?.allowed_pages ? JSON.stringify(user.allowed_pages) : 'missing'}
      </div>
      <div data-testid="user-role">{user?.role}</div>
      <div data-testid="returned-allowed-pages">{returnedPages}</div>
      <Sidebar />
    </div>
  );
}

function mockFetch({ meSucceeds = true } = {}) {
  let loggedIn = false;
  return vi.fn().mockImplementation((input, options = {}) => {
    const url = typeof input === 'string' ? input : input.url;
    if (url.includes('/api/auth/login') && options.method === 'POST') {
      loggedIn = true;
      return Promise.resolve({
        status: 200,
        ok: true,
        json: async () => ({ user: MANAGER_PARTIAL }),
      });
    }
    if (url.includes('/api/auth/me')) {
      if (!loggedIn) {
        return Promise.resolve({
          status: 401,
          ok: false,
          json: async () => ({ error: 'Unauthorized' }),
        });
      }
      if (!meSucceeds) {
        return Promise.resolve({
          status: 500,
          ok: false,
          json: async () => ({ error: 'temporary failure' }),
        });
      }
      return Promise.resolve({
        status: 200,
        ok: true,
        json: async () => MANAGER_FULL,
      });
    }
    return Promise.resolve({ status: 200, ok: true, json: async () => ({}) });
  });
}

function renderHarness() {
  return render(
    <MemoryRouter>
      <AuthProvider>
        <Harness />
      </AuthProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
});

describe('真实登录后补全用户权限', () => {
  it('登录响应缺少 allowed_pages 时调用 /auth/me 补全，并渲染主管侧栏入口', async () => {
    vi.stubGlobal('fetch', mockFetch());

    renderHarness();
    fireEvent.click(screen.getByRole('button', { name: '真实登录' }));

    await waitFor(() => {
      expect(screen.getByTestId('login-status')).toHaveTextContent('ok');
    });
    expect(screen.getByTestId('allowed-pages')).toHaveTextContent(
      JSON.stringify(MANAGER_FULL.allowed_pages),
    );
    expect(screen.getByTestId('returned-allowed-pages')).toHaveTextContent(
      JSON.stringify(MANAGER_FULL.allowed_pages),
    );
    expect(await screen.findByRole('link', { name: '船厂库存看板', exact: true })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '船厂正式出库', exact: true })).toBeInTheDocument();
  });

  it('/auth/me 非 ok 时登录成功并回退登录响应中的 user', async () => {
    vi.stubGlobal('fetch', mockFetch({ meSucceeds: false }));

    renderHarness();
    fireEvent.click(screen.getByRole('button', { name: '真实登录' }));

    await waitFor(() => {
      expect(screen.getByTestId('login-status')).toHaveTextContent('ok');
    });
    expect(screen.getByTestId('allowed-pages')).toHaveTextContent('missing');
    expect(screen.getByTestId('returned-allowed-pages')).toHaveTextContent('missing');
    expect(screen.getByTestId('user-role')).toHaveTextContent('SHIPYARD_MANAGER');
    expect(screen.getByTestId('login-status')).not.toHaveTextContent('error');
  });
});
