import { createContext, useContext, useState, useEffect } from 'react';
import { api } from './api.js';
import { useAuth } from './auth.jsx';

const WarehouseContext = createContext(null);

export function WarehouseProvider({ children }) {
  const { user } = useAuth();
  const [warehouses, setWarehouses] = useState([]);
  const [warehouseId, setWarehouseIdState] = useState(() => {
    const saved = sessionStorage.getItem('sentry_warehouse_id');
    return saved ? Number(saved) : null;
  });

  useEffect(() => {
    if (!user) return undefined;
    let cancelled = false;

    async function loadWarehouses() {
      let list = [];
      try {
        // P6.1: topbar warehouse picker needs this list but a USER without
        // the "warehouses" page grant should not see the global modal.
        const res = await api.get('/admin/warehouses', { silentPermissionDenied: true });
        if (res?.ok) {
          const data = await res.json();
          list = data.warehouses || [];
        }
      } catch {
        // Fall through to the login-only endpoint below.
      }

      // Roles other than ADMIN (e.g. SHIPYARD_MANAGER) do not get the
      // "warehouses" page key, so /admin/warehouses is 403. Fall back to
      // /warehouses/list (login only) and map its fields to the shape the
      // rest of the admin expects.
      if (list.length === 0) {
        try {
          const res = await api.get('/warehouses/list');
          if (res?.ok) {
            const data = await res.json();
            list = (data.warehouses || []).map((w) => ({
              warehouse_id: w.id,
              warehouse_name: w.name,
              warehouse_code: w.code,
            }));
            if (user.warehouse_id != null) {
              list = list.filter((w) => w.warehouse_id === user.warehouse_id);
            }
          }
        } catch {
          // Leave the list empty; nothing else to select from.
        }
      }

      if (cancelled) return;
      setWarehouses(list);
      // Auto-select first warehouse if none selected or saved one no longer exists
      if (list.length > 0) {
        const saved = sessionStorage.getItem('sentry_warehouse_id');
        const savedId = saved ? Number(saved) : null;
        const exists = list.some((w) => (w.warehouse_id || w.id) === savedId);
        if (!exists) {
          const firstId = list[0].warehouse_id || list[0].id;
          setWarehouseIdState(firstId);
          sessionStorage.setItem('sentry_warehouse_id', String(firstId));
        }
      }
    }

    loadWarehouses();
    return () => { cancelled = true; };
  }, [user]);

  function setWarehouseId(id) {
    setWarehouseIdState(id);
    sessionStorage.setItem('sentry_warehouse_id', String(id));
  }

  const warehouse = warehouses.find((w) => (w.warehouse_id || w.id) === warehouseId) || null;

  return (
    <WarehouseContext.Provider value={{ warehouses, warehouseId, warehouse, setWarehouseId }}>
      {children}
    </WarehouseContext.Provider>
  );
}

export function useWarehouse() {
  return useContext(WarehouseContext);
}
