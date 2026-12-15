import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';
import { AuthProvider } from '../auth.jsx';
import Login from '../pages/Login.jsx';

function Home() {
  const location = useLocation();
  return <div data-testid="home">{location.pathname}</div>;
}

const MANAGER = {
  user_id: 2,
  username: 'demo_shipyard_manager',
  full_name: 'Demo Shipyard Manager',
  role: 'SHIPYARD_MANAGER',
  warehouse_id: 1,
  warehouse_ids: [],
  allowed_functions: [],
  must_change_password: false,
};

function mockFetch() {
  return vi.fn().mockImplementation((input, options = {}) => {
    const url = typeof input === 'string' ? input : input.url;
    if (url.includes('/api/auth/me')) {
      return Promise.resolve({ status: 401, ok: false, json: async () => ({ error: 'Unauthorized' }) });
    }
    if (url.includes('/api/auth/login') && options.method === 'POST') {
      return Promise.resolve({ status: 200, ok: true, json: async () => ({ user: MANAGER }) });
    }
    return Promise.resolve({ status: 200, ok: true, json: async () => ({}) });
  });
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

describe('login page role handling', () => {
  it('lets a SHIPYARD_MANAGER login and does not show the admin-only error', async () => {
    vi.stubGlobal('fetch', mockFetch());

    render(
      <MemoryRouter initialEntries={['/login']}>
        <AuthProvider>
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route path="/" element={<Home />} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole('button', { name: '登录' })).toBeInTheDocument();
    });

    fireEvent.change(document.querySelector('input[type="text"]'), { target: { value: MANAGER.username } });
    fireEvent.change(document.querySelector('input[type="password"]'), { target: { value: 'secret' } });
    fireEvent.click(screen.getByRole('button', { name: '登录' }));

    await waitFor(() => {
      expect(screen.getByTestId('home')).toHaveTextContent('/');
    });
    expect(screen.queryByText('无权限访问，请联系管理员')).not.toBeInTheDocument();
  });
});
