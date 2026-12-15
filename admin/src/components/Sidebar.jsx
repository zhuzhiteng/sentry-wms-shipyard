import { NavLink, useLocation } from 'react-router-dom';
import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import { useAuth } from '../auth.jsx';
import { useWarehouse } from '../warehouse.jsx';

// Each NAV item carries a page_key matching api/constants.py
// ALL_PAGE_KEYS. Sidebar filters non-ADMIN users by the user's
// allowed_pages so a USER without the grant never sees the link (and
// the backend rejects direct URL hits via
// @require_admin_or_page_permission). Dashboard has pageKey
// 'dashboard' and is filtered like any other entry; ADMIN bypasses
// page-key filtering.
const NAV = [
  {
    labelKey: 'nav.group.floor',
    items: [
      { to: '/', labelKey: 'nav.dashboard', pageKey: 'dashboard' },
      { to: '/inventory', labelKey: 'nav.inventory', pageKey: 'inventory' },
      { to: '/shipyard-inventory', labelKey: 'nav.shipyard-inventory', pageKey: 'inventory' },
      // 报表只读，权限沿用 inventory 页面键（不新增键）；34 的后端端点按
      // SHIPYARD_MANAGER（ADMIN 放行）限制，所以入口也按角色收窄。
      {
        to: '/shipyard-reports',
        labelKey: 'nav.shipyard-reports',
        pageKey: 'inventory',
        roles: ['ADMIN', 'SHIPYARD_MANAGER'],
      },
      { to: '/cycle-counts', labelKey: 'nav.cycle-counts', pageKey: 'cycle-counts' },
      { to: '/count-approvals', labelKey: 'nav.count-approvals', pageKey: 'count-approvals' },
    ],
  },
  {
    labelKey: 'nav.group.inbound',
    items: [
      { to: '/purchase-orders', labelKey: 'nav.purchase-orders', pageKey: 'purchase-orders' },
      { to: '/receiving', labelKey: 'nav.receiving', pageKey: 'receiving' },
      {
        to: '/shipyard-acceptance',
        labelKey: 'nav.shipyard-acceptance',
        pageKey: 'inbound',
        roles: ['ADMIN', 'SHIPYARD_MANAGER'],
      },
      { to: '/putaway', labelKey: 'nav.putaway', pageKey: 'putaway' },
    ],
  },
  {
    labelKey: 'nav.group.outbound',
    items: [
      { to: '/sales-orders', labelKey: 'nav.sales-orders', pageKey: 'sales-orders' },
      { to: '/shipyard-outbound', labelKey: 'nav.shipyard-outbound', pageKey: 'shipyard-outbound' },
      // Inbound manifests are imported by shipyard managers only; other roles
      // keep the page reachable by URL only if the backend page grant allows it.
      {
        to: '/shipyard-inbound',
        labelKey: 'nav.shipyard-inbound',
        pageKey: 'inbound',
        roles: ['ADMIN', 'SHIPYARD_MANAGER'],
      },
      { to: '/pos-activity', labelKey: 'nav.pos-activity' },
      { to: '/fraud', labelKey: 'nav.fraud', pageKey: 'fraud' },
      // Partial-fulfill / backorders dashboard.
      { to: '/backorders', labelKey: 'nav.backorders', pageKey: 'backorders' },
      { to: '/picking-tickets', labelKey: 'nav.picking-tickets', pageKey: 'picking-tickets' },
      // Returns: RMA (the <orig>-RMA goods-in SOs) + Refunds (the <orig>-REFUND
      // credit memos) under one tabbed page. Reuses the sales-orders permission
      // -- the create-rma / receive-return / refund routes all gate on it.
      { to: '/returns', labelKey: 'nav.returns', pageKey: 'sales-orders' },
      // Picking/Packing/Shipping are mobile-only: the admin-side
      // mirrors were retired. Supervisors use Sales Orders + Picking
      // Tickets here, and the handheld scanners drive the floor work.
      { to: '/picking-batches', labelKey: 'nav.picking-batches', pageKey: 'picking-batches' },
    ],
  },
  {
    labelKey: 'nav.group.warehouse',
    items: [
      // Day-to-day operational entries lead; the warehouse-layout
      // pages (Warehouses / Bins / Zones / Preferred Bins) collapse
      // into a single Data link with a tab strip.
      { to: '/items', labelKey: 'nav.items', pageKey: 'items' },
      { to: '/shipyard-settings', labelKey: 'nav.shipyard-settings', pageKey: 'shipyard-settings' },
      { to: '/vendors', labelKey: 'nav.vendors', pageKey: 'vendors' },
      { to: '/adjustments', labelKey: 'nav.adjustments', pageKey: 'adjustments' },
      { to: '/inter-warehouse-transfers', labelKey: 'nav.inter-warehouse-transfers', pageKey: 'inter-warehouse-transfers' },
      { to: '/transfer-orders', labelKey: 'nav.transfer-orders', pageKey: 'transfer-orders' },
      { to: '/data', labelKey: 'nav.data', pageKeys: ['warehouses', 'bins', 'zones', 'preferred-bins'] },
    ],
  },
  {
    labelKey: 'nav.group.system',
    items: [
      { to: '/users', labelKey: 'nav.users', pageKey: 'users' },
      { to: '/api-tokens', labelKey: 'nav.api-tokens', pageKey: 'api-tokens' },
      { to: '/inbound', labelKey: 'nav.inbound', pageKey: 'inbound' },
      { to: '/consumer-groups', labelKey: 'nav.consumer-groups', pageKey: 'consumer-groups' },
      { to: '/webhooks', labelKey: 'nav.webhooks', pageKey: 'webhooks' },
      { to: '/channels', labelKey: 'nav.channels', pageKey: 'channels' },
      // v1.13.0 mig 064 notification_webhooks. Sibling to /webhooks
      // because both are outbound-delivery surfaces; this one carries
      // chat-channel destinations (Teams adaptive cards), the other
      // signed-envelope HTTP subscribers.
      { to: '/notifications', labelKey: 'nav.notifications', pageKey: 'notifications' },
      { to: '/audit-log', labelKey: 'nav.audit-log', pageKey: 'audit-log' },
      { to: '/imports', labelKey: 'nav.imports', pageKey: 'imports' },
      { to: '/integrations', labelKey: 'nav.integrations', pageKey: 'integrations' },
      { to: '/settings', labelKey: 'nav.settings', pageKey: 'settings' },
    ],
  },
];

export default function Sidebar() {
  const { t } = useTranslation();
  const location = useLocation();
  const { warehouseId } = useWarehouse();
  // Optional per-item roles: an entry without `roles` is shown to everyone,
  // one with `roles` only to the listed roles. Read defensively because the
  // sidebar can render before the auth provider resolves a user.
  const user = useAuth()?.user;
  const [counts, setCounts] = useState({});
  // The POS Activity tab is opt-in via the pos_activity_enabled setting
  // so non-POS deployments never see it. Default false: the entry is
  // hidden until an operator turns it on in Settings > POS. Silent on
  // permission denial so a USER without the settings grant just gets
  // the default (hidden) rather than a Permissions Error popup.
  const [posActivityEnabled, setPosActivityEnabled] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api.get(
      '/admin/settings/pos_activity_enabled',
      { silentPermissionDenied: true },
    ).then(async (res) => {
      if (!res?.ok || cancelled) return;
      const data = await res.json();
      setPosActivityEnabled(data?.value === 'true');
    }).catch(() => {});
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!warehouseId) return;
    // Same silent treatment for the dashboard counts (sidebar badges).
    // /admin/dashboard is intentionally any-auth so this typically
    // succeeds, but a future tightening should not blow up the UI
    // with a modal on every page load.
    api.get(
      `/admin/dashboard?warehouse_id=${warehouseId}`,
      { silentPermissionDenied: true },
    ).then(async (res) => {
      if (!res || !res.ok) return;
      const data = await res.json();
      setCounts({
        '/receiving': data.open_pos || 0,
        '/putaway': data.pending_putaway || 0,
        '/count-approvals': data.pending_adjustments || 0,
        // /picking, /packing, /shipping badges were removed alongside
        // their retired nav entries; the throughput counts still live
        // on the Dashboard page itself.
        // v1.8.0 (#296): pending TO approvals scoped to the active
        // warehouse (source OR destination match). Falls back to 0
        // when the dashboard endpoint is the older shape.
        '/transfer-orders': data.pending_to_approvals || 0,
      });
    });
  }, [location.pathname, warehouseId]);

  const isAdmin = user?.role === 'ADMIN';
  const allowedPages = Array.isArray(user?.allowed_pages)
    ? user.allowed_pages
    : [];
  const canSeePage = (item) => {
    if (isAdmin) return true;
    if (item.pageKey) return allowedPages.includes(item.pageKey);
    if (Array.isArray(item.pageKeys)) {
      return item.pageKeys.some((pageKey) => allowedPages.includes(pageKey));
    }
    return true;
  };

  const navGroups = NAV.map((group) => ({
    ...group,
    items: group.items.filter((item) => {
      if (item.to === '/pos-activity' && !posActivityEnabled) return false;
      if (item.roles && !item.roles.includes(user?.role)) return false;
      return canSeePage(item);
    }),
  })).filter((group) => group.items.length > 0);

  // Per-section collapse, persisted so a hidden section stays hidden across
  // reloads. The header carries a caret; clicking it toggles its items.
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem('sidebar.collapsed') || '{}');
    } catch {
      return {};
    }
  });
  function toggleGroup(groupKey) {
    setCollapsed((c) => {
      const next = { ...c, [groupKey]: !c[groupKey] };
      try {
        localStorage.setItem('sidebar.collapsed', JSON.stringify(next));
      } catch {
        /* ignore quota / private-mode write failures */
      }
      return next;
    });
  }

  return (
    <nav className="sidebar">
      {navGroups.map((group) => {
        const groupKey = group.labelKey;
        const isCollapsed = !!collapsed[groupKey];
        return (
          <div key={groupKey} className="sidebar-card">
            <div
              className="sidebar-group-label"
              role="button"
              tabIndex={0}
              aria-expanded={!isCollapsed}
              onClick={() => toggleGroup(groupKey)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  toggleGroup(groupKey);
                }
              }}
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                cursor: 'pointer',
                userSelect: 'none',
              }}
            >
              <span>{t(groupKey)}</span>
              <span style={{ fontSize: 10, opacity: 0.7 }} aria-hidden>
                {isCollapsed ? '▸' : '▾'}
              </span>
            </div>
            {!isCollapsed && group.items.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.to === '/'}
                className={({ isActive }) =>
                  `sidebar-link${isActive ? ' active' : ''}`
                }
              >
                <span>{t(item.labelKey)}</span>
                {counts[item.to] > 0 && (
                  <span className="sidebar-badge">{counts[item.to]}</span>
                )}
              </NavLink>
            ))}
          </div>
        );
      })}
    </nav>
  );
}
