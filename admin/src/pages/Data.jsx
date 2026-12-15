import { NavLink, Outlet, Navigate, useLocation } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../auth.jsx';

// Warehouse-layout pages (Warehouses / Bins / Zones / Preferred Bins)
// consolidated under a single /data parent with a tab strip. The
// sub-pages render as Outlet children so each one keeps its own
// PageHeader + state without any changes; the only new chrome is the
// tab strip below.
//
// Per-tab grants honor the existing page_keys so a USER with only
// 'bins' sees the bins tab and is redirected to it on /data. ADMIN
// sees every tab. Backend endpoints stay on their per-entity page
// permission so granular access keeps working.

const TABS = [
  { to: 'warehouses', labelKey: 'data.tabs.warehouses', pageKey: 'warehouses' },
  { to: 'bins', labelKey: 'data.tabs.bins', pageKey: 'bins' },
  { to: 'zones', labelKey: 'data.tabs.zones', pageKey: 'zones' },
  { to: 'preferred-bins', labelKey: 'data.tabs.preferredBins', pageKey: 'preferred-bins' },
];

export default function Data() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const location = useLocation();
  const allowedPages = user?.allowed_pages;
  const isAdmin = user?.role === 'ADMIN';

  const visibleTabs = TABS.filter((tab) =>
    isAdmin || (Array.isArray(allowedPages) && allowedPages.includes(tab.pageKey)),
  );

  // /data with no sub-route lands on the first tab the user can see.
  // A USER with no grants in this section gets a clear "no access"
  // message instead of an empty page.
  if (location.pathname === '/data' || location.pathname === '/data/') {
    if (visibleTabs.length === 0) {
      return (
        <div style={{ padding: 24, color: 'var(--text-secondary)' }}>
          {t('data.noAccess')}
        </div>
      );
    }
    return <Navigate to={visibleTabs[0].to} replace />;
  }

  return (
    <div>
      <div className="data-tabs">
        {visibleTabs.map((tab) => (
          <NavLink
            key={tab.to}
            to={tab.to}
            className={({ isActive }) =>
              `data-tab${isActive ? ' active' : ''}`
            }
          >
            {t(tab.labelKey)}
          </NavLink>
        ))}
      </div>
      <Outlet />
    </div>
  );
}
