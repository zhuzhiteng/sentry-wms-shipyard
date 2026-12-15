import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import { useAuth } from '../auth.jsx';
import DataTable from '../components/DataTable.jsx';
import PageHeader from '../components/PageHeader.jsx';
import Modal from '../components/Modal.jsx';

const FALLBACK_ROLES = ['ADMIN', 'USER'];

const ALL_FUNCTIONS = [
  { key: 'pick', labelKey: 'users.functions.pick' },
  { key: 'pack', labelKey: 'users.functions.pack' },
  { key: 'ship', labelKey: 'users.functions.ship' },
  { key: 'receive', labelKey: 'users.functions.receive' },
  { key: 'putaway', labelKey: 'users.functions.putaway' },
  { key: 'count', labelKey: 'users.functions.count' },
  { key: 'transfer', labelKey: 'users.functions.transfer' },
  { key: 'shipyard_receive', labelKey: 'users.functions.shipyardReceive' },
  { key: 'shipyard_outbound', labelKey: 'users.functions.shipyardOutbound' },
  // Retail POS: the register gates login on this grant (ADMIN exempt). Grant it
  // to retail / customer-service accounts that should be able to sell.
  { key: 'sell', labelKey: 'users.functions.sellPos' },
];

// Web-admin page grants (mig 061). Mirrors the sidebar
// groups so the create / edit modal feels familiar; keys match
// api/constants.py ALL_PAGE_KEYS exactly. ADMIN users bypass the
// permission table server-side, so checking these for an ADMIN is
// purely cosmetic - the PUT endpoint no-ops for ADMIN targets.
const PAGE_GROUPS = [
  {
    labelKey: 'users.groups.floor',
    pages: [
      { key: 'inventory', labelKey: 'users.pages.inventory' },
      { key: 'cycle-counts', labelKey: 'users.pages.cycle-counts' },
      { key: 'count-approvals', labelKey: 'users.pages.count-approvals' },
    ],
  },
  {
    labelKey: 'users.groups.inbound',
    pages: [
      { key: 'purchase-orders', labelKey: 'users.pages.purchase-orders' },
      { key: 'receiving', labelKey: 'users.pages.receiving' },
      { key: 'putaway', labelKey: 'users.pages.putaway' },
    ],
  },
  {
    labelKey: 'users.groups.outbound',
    pages: [
      { key: 'sales-orders', labelKey: 'users.pages.sales-orders' },
      { key: 'shipyard-outbound', labelKey: 'users.pages.shipyard-outbound' },
      { key: 'fraud', labelKey: 'users.pages.fraud' },
      // picking/packing/shipping retired in favour of the mobile flow;
      // their page_keys are gone from ALL_PAGE_KEYS so a stale grant
      // cannot persist past the next permissions save.
    ],
  },
  {
    labelKey: 'users.groups.warehouse',
    pages: [
      { key: 'items', labelKey: 'users.pages.items' },
      { key: 'vendors', labelKey: 'users.pages.vendors' },
      { key: 'adjustments', labelKey: 'users.pages.adjustments' },
      { key: 'inter-warehouse-transfers', labelKey: 'users.pages.inter-warehouse-transfers' },
      { key: 'transfer-orders', labelKey: 'users.pages.transfer-orders' },
      { key: 'warehouses', labelKey: 'users.pages.warehouses' },
      { key: 'bins', labelKey: 'users.pages.bins' },
      { key: 'zones', labelKey: 'users.pages.zones' },
      { key: 'preferred-bins', labelKey: 'users.pages.preferred-bins' },
    ],
  },
  {
    labelKey: 'users.groups.system',
    pages: [
      { key: 'users', labelKey: 'users.pages.users' },
      { key: 'api-tokens', labelKey: 'users.pages.api-tokens' },
      { key: 'inbound', labelKey: 'users.pages.inbound' },
      { key: 'consumer-groups', labelKey: 'users.pages.consumer-groups' },
      { key: 'webhooks', labelKey: 'users.pages.webhooks' },
      { key: 'audit-log', labelKey: 'users.pages.audit-log' },
      { key: 'imports', labelKey: 'users.pages.imports' },
      { key: 'integrations', labelKey: 'users.pages.integrations' },
      { key: 'settings', labelKey: 'users.pages.settings' },
      { key: 'shipyard-settings', labelKey: 'users.pages.shipyard-settings' },
    ],
  },
  // Override grants (mig 062): feature-flag grants. Not pages in the
  // sidebar; granting one lifts the OPEN-only edit gate on the
  // matching admin surface (PO header/line edits past CLOSED+ARCHIVED;
  // SO header/line edits past OPEN). Same storage as page grants so
  // the multi-select reuses the existing pagePermissions array.
  {
    labelKey: 'users.groups.overrides',
    isOverride: true,
    pages: [
      {
        key: 'so-full-edit',
        labelKey: 'users.pages.so-full-edit',
      },
    ],
  },
];

const ALL_PAGE_KEYS = PAGE_GROUPS.flatMap((g) => g.pages.map((p) => p.key));

export default function Users() {
  const { t } = useTranslation();
  const { user: currentUser } = useAuth();
  const [users, setUsers] = useState([]);
  const [warehouses, setWarehouses] = useState([]);
  const [showModal, setShowModal] = useState(false);
  const [editId, setEditId] = useState(null);
  const [form, setForm] = useState({});
  const [error, setError] = useState('');
  // mig 061: per-page web-admin grants. Edited inline alongside
  // the rest of the user form and saved via a follow-up PUT once the
  // user record itself lands.
  const [pagePermissions, setPagePermissions] = useState([]);
  const [roles, setRoles] = useState(FALLBACK_ROLES);
  const [roleTemplates, setRoleTemplates] = useState({});

  useEffect(() => {
    loadUsers();
    loadWarehouses();
    loadRoleTemplates();
  }, []);

  async function loadUsers() {
    const res = await api.get('/admin/users');
    if (res?.ok) {
      const data = await res.json();
      setUsers(data.users || []);
    }
  }

  async function loadWarehouses() {
    const res = await api.get('/admin/warehouses', { silentPermissionDenied: true });
    if (res?.ok) {
      const data = await res.json();
      setWarehouses(data.warehouses || []);
    }
  }

  async function loadRoleTemplates() {
    const res = await api.get('/admin/users/role-templates', {
      silentPermissionDenied: true,
    });
    if (!res?.ok) return;
    const data = await res.json();
    if (Array.isArray(data.roles) && data.roles.length) {
      setRoles(data.roles);
    }
    setRoleTemplates(data.templates || {});
  }

  function applyRoleTemplate(role) {
    const template = roleTemplates[role];
    setForm((current) => ({
      ...current,
      role,
      ...(template
        ? { allowed_functions: template.functions || [] }
        : {}),
    }));
    if (template && role !== 'ADMIN') {
      setPagePermissions(template.page_keys || []);
    } else if (role === 'ADMIN') {
      setPagePermissions([]);
    }
  }

  function openCreate() {
    setEditId(null);
    setForm({ role: 'USER', warehouse_ids: [], allowed_functions: [], is_active: true });
    setPagePermissions([]);
    setError('');
    setShowModal(true);
  }

  async function openEdit(user) {
    setEditId(user.user_id);
    setForm({
      ...user,
      password: '',
      warehouse_ids: user.warehouse_ids || [],
      allowed_functions: user.allowed_functions || [],
    });
    setError('');
    setShowModal(true);
    // Fetch the user's existing per-page grants so the modal can
    // populate the checkboxes. ADMINs return is_full_access=true
    // with the entire catalog, which we surface as "all checked".
    const res = await api.get(`/admin/users/${user.user_id}/permissions`);
    if (res?.ok) {
      const data = await res.json();
      setPagePermissions(data.page_keys || []);
    } else {
      setPagePermissions([]);
    }
  }

  function togglePagePermission(pageKey) {
    setPagePermissions((prev) => (
      prev.includes(pageKey)
        ? prev.filter((k) => k !== pageKey)
        : [...prev, pageKey]
    ));
  }

  function selectAllPagesInGroup(group) {
    setPagePermissions((prev) => {
      const next = new Set(prev);
      group.pages.forEach((p) => next.add(p.key));
      return Array.from(next);
    });
  }

  function clearPagesInGroup(group) {
    const groupKeys = new Set(group.pages.map((p) => p.key));
    setPagePermissions((prev) => prev.filter((k) => !groupKeys.has(k)));
  }

  function selectAllPages() {
    setPagePermissions([...ALL_PAGE_KEYS]);
  }

  function clearAllPages() {
    setPagePermissions([]);
  }

  async function save() {
    setError('');
    // UpdateUserRequest does not accept `username` (the user_id is in the
    // URL path, and V-017 extras=forbid rejects unknown fields). Only
    // include it on the create path where CreateUserRequest expects it.
    const body = {
      full_name: form.full_name,
      role: form.role,
      warehouse_ids: form.warehouse_ids || [],
      allowed_functions: form.allowed_functions || [],
    };
    if (!editId) {
      body.username = form.username;
      body.password = form.password;
    } else if (form.password) {
      body.password = form.password;
    }
    const res = editId
      ? await api.put(`/admin/users/${editId}`, body)
      : await api.post('/admin/users', body);
    if (!res?.ok) {
      const data = await res?.json();
      setError(data?.error || t('users.saveFailed'));
      return;
    }
    // Persist per-page grants in a follow-up PUT. The endpoint is a
    // no-op for ADMIN targets (server bypasses the table), so calling
    // it unconditionally is safe. Resolve the user_id from the
    // create response when we just minted a new row.
    const userPayload = await res.json().catch(() => null);
    const savedUserId = editId || userPayload?.user_id;
    if (savedUserId) {
      const permRes = await api.put(
        `/admin/users/${savedUserId}/permissions`,
        { page_keys: pagePermissions },
      );
      if (!permRes?.ok) {
        const permData = await permRes?.json();
        setError(
          permData?.error || t('users.permissionsSaveFailed'),
        );
        return;
      }
    }
    setShowModal(false);
    loadUsers();
  }

  const [showDeleteConfirm, setShowDeleteConfirm] = useState(null);

  async function deleteUser(id) {
    if (id === currentUser?.user_id) { setError(t('users.cannotDeleteSelf')); return; }
    setShowDeleteConfirm(id);
  }

  async function confirmDeleteUser() {
    const id = showDeleteConfirm;
    setShowDeleteConfirm(null);
    const res = await api.delete(`/admin/users/${id}`);
    if (res?.ok) {
      loadUsers();
    } else {
      const data = await res?.json();
      setError(data?.error || t('users.deleteFailed'));
    }
  }

  function toggleWarehouse(whId) {
    const ids = form.warehouse_ids || [];
    if (ids.includes(whId)) {
      setForm({ ...form, warehouse_ids: ids.filter((id) => id !== whId) });
    } else {
      setForm({ ...form, warehouse_ids: [...ids, whId] });
    }
  }

  function toggleFunction(fn) {
    const fns = form.allowed_functions || [];
    if (fns.includes(fn)) {
      setForm({ ...form, allowed_functions: fns.filter((f) => f !== fn) });
    } else {
      setForm({ ...form, allowed_functions: [...fns, fn] });
    }
  }

  function selectAllWarehouses() {
    setForm({
      ...form,
      warehouse_ids: warehouses.map((wh) => wh.warehouse_id),
    });
  }

  function clearWarehouses() {
    setForm({ ...form, warehouse_ids: [] });
  }

  function selectAllFunctions() {
    setForm({
      ...form,
      allowed_functions: ALL_FUNCTIONS.map((fn) => fn.key),
    });
  }

  function clearFunctions() {
    setForm({ ...form, allowed_functions: [] });
  }

  function warehouseCodes(warehouseIds) {
    if (!warehouseIds || warehouseIds.length === 0) return '-';
    return warehouseIds
      .map((id) => {
        const wh = warehouses.find((w) => w.warehouse_id === id);
        return wh ? wh.warehouse_code : id;
      })
      .join(', ');
  }

  const columns = [
    { key: 'username', label: t('users.username'), mono: true },
    { key: 'full_name', label: t('users.fullName') },
    { key: 'role', label: t('users.role') },
    { key: 'warehouse_ids', label: t('users.warehouses'), render: (r) => warehouseCodes(r.warehouse_ids) },
    { key: 'actions', label: '', render: (r) => (
      <div style={{ display: 'flex', gap: 4 }}>
        <button className="btn btn-sm" onClick={(e) => { e.stopPropagation(); openEdit(r); }} aria-label={t('common.edit')} title={t('common.edit')}>&#9998;</button>
        {r.user_id !== currentUser?.user_id && (
          <button className="btn btn-sm btn-danger" onClick={(e) => { e.stopPropagation(); deleteUser(r.user_id); }} aria-label={t('common.delete')} title={t('common.delete')}>&#128465;</button>
        )}
      </div>
    )},
  ];

  return (
    <div>
      <PageHeader title={t('users.title')}>
        <button className="btn btn-primary" onClick={openCreate}>{t('users.newUser')}</button>
      </PageHeader>
      <DataTable rowKey="user_id" columns={columns} data={users} emptyMessage={t('users.noUsers')} />

      {showModal && (
        <Modal title={editId ? t('users.editUser') : t('users.newUser')} onClose={() => setShowModal(false)}
          size="wide"
          footer={
            <>
              <button className="btn" onClick={() => setShowModal(false)}>{t('common.cancel')}</button>
              <button className="btn btn-primary" onClick={save}>{t('common.save')}</button>
            </>
          }
        >
          {error && <div className="form-error" style={{ marginBottom: 12 }}>{error}</div>}
          <div className="form-row">
            <div className="form-group">
              <label>{t('users.username')}</label>
              <input className="form-input" value={form.username || ''} onChange={(e) => setForm({ ...form, username: e.target.value })} />
            </div>
            <div className="form-group">
              <label>{t('users.fullName')}</label>
              <input className="form-input" value={form.full_name || ''} onChange={(e) => setForm({ ...form, full_name: e.target.value })} />
            </div>
          </div>
          <div className="form-group">
            <label>{editId ? t('users.newPassword') : t('users.password')}</label>
            <input className="form-input" type="password" value={form.password || ''} onChange={(e) => setForm({ ...form, password: e.target.value })} />
          </div>
          <div className="form-group">
            <label>{t('users.role')}</label>
            <select className="form-select" value={form.role || ''} onChange={(e) => applyRoleTemplate(e.target.value)}>
              {roles.map((r) => <option key={r} value={r}>{r.replaceAll('_', ' ')}</option>)}
            </select>
          </div>
          <div className="form-group">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <label>{t('users.warehouses')}</label>
              {warehouses.length > 0 && (
                <span style={{ fontSize: 12 }}>
                  <button
                    type="button"
                    onClick={selectAllWarehouses}
                    style={{ background: 'none', border: 'none', color: 'var(--accent)', cursor: 'pointer', padding: 0, fontSize: 12 }}
                  >
                    {t('common.selectAll')}
                  </button>
                  <span style={{ color: 'var(--text-tertiary)', margin: '0 6px' }}>/</span>
                  <button
                    type="button"
                    onClick={clearWarehouses}
                    style={{ background: 'none', border: 'none', color: 'var(--accent)', cursor: 'pointer', padding: 0, fontSize: 12 }}
                  >
                    {t('common.clear')}
                  </button>
                </span>
              )}
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 0' }}>
              {warehouses.map((wh) => (
                <label key={wh.warehouse_id} style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={(form.warehouse_ids || []).includes(wh.warehouse_id)}
                    onChange={() => toggleWarehouse(wh.warehouse_id)}
                  />
                  <span className="mono">{wh.warehouse_code}</span>
                  <span style={{ color: 'var(--text-secondary)' }}>{wh.warehouse_name}</span>
                </label>
              ))}
              {warehouses.length === 0 && <span style={{ color: 'var(--text-secondary)' }}>{t('users.noWarehouses')}</span>}
            </div>
          </div>
          <div className="form-group">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <label>{t('users.fieldModuleAccess')}</label>
              <span style={{ fontSize: 12 }}>
                <button
                  type="button"
                  onClick={selectAllFunctions}
                  style={{ background: 'none', border: 'none', color: 'var(--accent)', cursor: 'pointer', padding: 0, fontSize: 12 }}
                >
                  {t('common.selectAll')}
                </button>
                <span style={{ color: 'var(--text-tertiary)', margin: '0 6px' }}>/</span>
                <button
                  type="button"
                  onClick={clearFunctions}
                  style={{ background: 'none', border: 'none', color: 'var(--accent)', cursor: 'pointer', padding: 0, fontSize: 12 }}
                >
                  {t('common.clear')}
                </button>
              </span>
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, padding: '8px 0' }}>
              {ALL_FUNCTIONS.map((fn) => (
                <label key={fn.key} style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', minWidth: 100 }}>
                  <input
                    type="checkbox"
                    checked={(form.allowed_functions || []).includes(fn.key)}
                    onChange={() => toggleFunction(fn.key)}
                  />
                  {t(fn.labelKey)}
                </label>
              ))}
            </div>
          </div>

          <div className="form-group">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <label>{t('users.webAdminPageAccess')}</label>
              <span style={{ fontSize: 12 }}>
                <button
                  type="button"
                  onClick={selectAllPages}
                  style={{ background: 'none', border: 'none', color: 'var(--accent)', cursor: 'pointer', padding: 0, fontSize: 12 }}
                >
                  {t('common.selectAll')}
                </button>
                <span style={{ color: 'var(--text-tertiary)', margin: '0 6px' }}>/</span>
                <button
                  type="button"
                  onClick={clearAllPages}
                  style={{ background: 'none', border: 'none', color: 'var(--accent)', cursor: 'pointer', padding: 0, fontSize: 12 }}
                >
                  {t('common.clear')}
                </button>
              </span>
            </div>
            {form.role === 'ADMIN' ? (
              <p style={{ fontSize: 12, color: 'var(--text-secondary)', padding: '8px 0' }}>
                {t('users.adminBypass')}
              </p>
            ) : (
              <div style={{
                display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
                gap: 12, padding: '8px 0',
              }}>
                {PAGE_GROUPS.map((group) => {
                  const groupKeys = new Set(group.pages.map((p) => p.key));
                  const grantedCount = pagePermissions.filter((k) => groupKeys.has(k)).length;
                  // The Overrides card carries an accent border so it
                  // reads as a grant of authority, not a page-access
                  // toggle. Granting an override is a different mental
                  // model from picking which pages a USER can open.
                  const cardStyle = group.isOverride
                    ? { padding: 10, borderLeft: '3px solid var(--copper)' }
                    : { padding: 10 };
                  return (
                    <div key={group.labelKey} className="card" style={cardStyle}>
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
                        <strong style={{ fontSize: 12, textTransform: 'uppercase', letterSpacing: 0.5, color: group.isOverride ? 'var(--copper)' : undefined }}>
                          {t(group.labelKey)}
                        </strong>
                        <span style={{ fontSize: 11 }}>
                          <button
                            type="button"
                            onClick={() => selectAllPagesInGroup(group)}
                            style={{ background: 'none', border: 'none', color: 'var(--accent)', cursor: 'pointer', padding: 0, fontSize: 11 }}
                          >
                            {t('common.all')}
                          </button>
                          <span style={{ color: 'var(--text-tertiary)', margin: '0 4px' }}>/</span>
                          <button
                            type="button"
                            onClick={() => clearPagesInGroup(group)}
                            style={{ background: 'none', border: 'none', color: 'var(--accent)', cursor: 'pointer', padding: 0, fontSize: 11 }}
                          >
                            {t('common.none')}
                          </button>
                        </span>
                      </div>
                      {group.pages.map((p) => (
                        <label key={p.key} style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '2px 0', cursor: 'pointer', fontSize: 13 }}>
                          <input
                            type="checkbox"
                            checked={pagePermissions.includes(p.key)}
                            onChange={() => togglePagePermission(p.key)}
                          />
                          {t(p.labelKey)}
                        </label>
                      ))}
                      {grantedCount > 0 && grantedCount < group.pages.length && (
                        <div style={{ fontSize: 10, color: 'var(--text-tertiary)', marginTop: 4 }}>
                          {grantedCount} / {group.pages.length}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </Modal>
      )}

      {showDeleteConfirm && (
        <Modal title={t('users.deleteUser')} onClose={() => setShowDeleteConfirm(null)}
          footer={
            <>
              <button className="btn" onClick={() => setShowDeleteConfirm(null)}>{t('common.cancel')}</button>
              <button className="btn btn-danger" onClick={confirmDeleteUser}>{t('common.delete')}</button>
            </>
          }
        >
          <p style={{ fontSize: 14, marginBottom: 8 }}>{t('users.deleteConfirm')}</p>
          <p style={{ fontSize: 13, color: 'var(--text-secondary)' }}>{t('users.deleteConfirmDetail')}</p>
        </Modal>
      )}
    </div>
  );
}
