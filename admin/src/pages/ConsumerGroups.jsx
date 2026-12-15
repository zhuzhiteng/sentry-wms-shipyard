import { useState, useEffect } from 'react';
import { api } from '../api.js';
import DataTable from '../components/DataTable.jsx';
import PageHeader from '../components/PageHeader.jsx';
import Modal from '../components/Modal.jsx';
import { useTranslation, Trans } from 'react-i18next';

function formatDate(iso) {
  if (!iso) return '—';
  return new Date(iso).toLocaleString();
}

export default function ConsumerGroups() {
  const { t } = useTranslation();
  const [groups, setGroups] = useState([]);
  const [connectors, setConnectors] = useState([]);
  const [loading, setLoading] = useState(true);
  const [pageError, setPageError] = useState('');

  const [showCreateGroup, setShowCreateGroup] = useState(false);
  const [groupForm, setGroupForm] = useState({
    consumer_group_id: '',
    connector_id: '',
    subscription: '{}',
  });
  const [groupError, setGroupError] = useState('');

  const [showCreateConnector, setShowCreateConnector] = useState(false);
  const [connectorForm, setConnectorForm] = useState({
    connector_id: '',
    display_name: '',
  });
  const [connectorError, setConnectorError] = useState('');

  const [editGroup, setEditGroup] = useState(null);
  const [editSubscription, setEditSubscription] = useState('{}');
  const [editError, setEditError] = useState('');

  const [confirmDelete, setConfirmDelete] = useState(null);

  const [showConnectors, setShowConnectors] = useState(false);
  const [editConnector, setEditConnector] = useState(null);
  const [editConnectorName, setEditConnectorName] = useState('');
  const [editConnectorError, setEditConnectorError] = useState('');
  const [confirmDeleteConnector, setConfirmDeleteConnector] = useState(null);
  const [deleteConnectorError, setDeleteConnectorError] = useState(null);

  useEffect(() => { loadAll(); }, []);

  async function loadAll() {
    setLoading(true);
    const [cgRes, coRes] = await Promise.all([
      api.get('/admin/consumer-groups'),
      api.get('/admin/connector-registry'),
    ]);
    if (cgRes?.ok) {
      setGroups((await cgRes.json()).consumer_groups || []);
    } else {
      setPageError(t('consumerGroups.loadGroupsFailed'));
    }
    if (coRes?.ok) {
      setConnectors((await coRes.json()).connectors || []);
    } else {
      setPageError(t('consumerGroups.loadConnectorsFailed'));
    }
    setLoading(false);
  }

  function openCreateGroup() {
    setGroupForm({
      consumer_group_id: '',
      connector_id: connectors[0]?.connector_id || '',
      subscription: '{}',
    });
    setGroupError('');
    setShowCreateGroup(true);
  }

  function openCreateConnector() {
    setConnectorForm({ connector_id: '', display_name: '' });
    setConnectorError('');
    setShowCreateConnector(true);
  }

  function openEditConnector(c) {
    setEditConnector(c);
    setEditConnectorName(c.display_name);
    setEditConnectorError('');
  }

  async function submitEditConnector() {
    if (!editConnector) return;
    setEditConnectorError('');
    if (!editConnectorName.trim()) {
      setEditConnectorError(t('consumerGroups.connectors.nameRequired'));
      return;
    }
    if (editConnectorName.trim() === editConnector.display_name) {
      setEditConnector(null);
      return;
    }
    const res = await api.patch(
      `/admin/connector-registry/${encodeURIComponent(editConnector.connector_id)}`,
      { display_name: editConnectorName.trim() },
    );
    const body = await res?.json();
    if (res?.ok) {
      setEditConnector(null);
      loadAll();
    } else {
      setEditConnectorError(body?.error || t('consumerGroups.connectors.updateFailed'));
    }
  }

  async function deleteConnector(c) {
    setDeleteConnectorError(null);
    const res = await api.delete(
      `/admin/connector-registry/${encodeURIComponent(c.connector_id)}`,
    );
    const body = await res?.json();
    if (res?.ok) {
      setConfirmDeleteConnector(null);
      loadAll();
      return;
    }
    if (res?.status === 409 && body?.error === 'connector_in_use') {
      setDeleteConnectorError({
        consumer_groups: body.consumer_groups,
        webhook_subscriptions: body.webhook_subscriptions,
        detail: body.detail,
      });
      return;
    }
    setConfirmDeleteConnector(null);
    setPageError(body?.error || t('consumerGroups.connectors.deleteFailed'));
  }

  function openEditGroup(g) {
    setEditGroup(g);
    setEditSubscription(JSON.stringify(g.subscription || {}, null, 2));
    setEditError('');
  }

  async function submitCreateConnector() {
    setConnectorError('');
    if (!connectorForm.connector_id.trim() || !connectorForm.display_name.trim()) {
      setConnectorError(t('consumerGroups.connectors.fieldsRequired')); return;
    }
    const res = await api.post('/admin/connector-registry', {
      connector_id: connectorForm.connector_id.trim(),
      display_name: connectorForm.display_name.trim(),
    });
    const body = await res?.json();
    if (res?.ok) {
      setShowCreateConnector(false);
      loadAll();
    } else {
      setConnectorError(body?.error || t('consumerGroups.connectors.createFailed'));
    }
  }

  async function submitCreateGroup() {
    setGroupError('');
    if (!groupForm.consumer_group_id.trim()) { setGroupError(t('consumerGroups.groups.groupIdRequired')); return; }
    if (!groupForm.connector_id) { setGroupError(t('consumerGroups.groups.connectorRequired')); return; }
    let parsed;
    try {
      parsed = JSON.parse(groupForm.subscription || '{}');
    } catch {
      setGroupError(t('consumerGroups.groups.subscriptionInvalidJson')); return;
    }
    if (typeof parsed !== 'object' || Array.isArray(parsed) || parsed === null) {
      setGroupError(t('consumerGroups.groups.subscriptionNotObject')); return;
    }
    const res = await api.post('/admin/consumer-groups', {
      consumer_group_id: groupForm.consumer_group_id.trim(),
      connector_id: groupForm.connector_id,
      subscription: parsed,
    });
    const body = await res?.json();
    if (res?.ok) {
      setShowCreateGroup(false);
      loadAll();
    } else {
      setGroupError(body?.error || t('consumerGroups.groups.createFailed'));
    }
  }

  async function submitEdit() {
    setEditError('');
    let parsed;
    try {
      parsed = JSON.parse(editSubscription || '{}');
    } catch {
      setEditError(t('consumerGroups.groups.subscriptionInvalidJson')); return;
    }
    if (typeof parsed !== 'object' || Array.isArray(parsed) || parsed === null) {
      setEditError(t('consumerGroups.groups.subscriptionNotObject')); return;
    }
    const res = await api.patch(`/admin/consumer-groups/${editGroup.consumer_group_id}`, {
      subscription: parsed,
    });
    const body = await res?.json();
    if (res?.ok) {
      setEditGroup(null);
      loadAll();
    } else {
      setEditError(body?.error || t('consumerGroups.groups.saveFailed'));
    }
  }

  async function deleteGroup(g) {
    const res = await api.delete(`/admin/consumer-groups/${g.consumer_group_id}`);
    if (res?.ok) {
      setConfirmDelete(null);
      loadAll();
    } else {
      const body = await res?.json();
      setConfirmDelete(null);
      setPageError(body?.error || t('consumerGroups.groups.deleteFailed'));
    }
  }

  const columns = [
    { key: 'consumer_group_id', label: t('consumerGroups.list.groupId'), mono: true },
    { key: 'connector_id', label: t('consumerGroups.list.connector'), mono: true },
    { key: 'last_cursor', label: t('consumerGroups.list.cursor') },
    {
      key: 'subscription',
      label: t('consumerGroups.list.subscription'),
      render: (r) => {
        const s = r.subscription || {};
        const keys = Object.keys(s);
        if (keys.length === 0) return <span style={{ color: 'var(--text-secondary)' }}>—</span>;
        return (
          <span className="mono" style={{ fontSize: 12 }}>
            {keys.map((k) => `${k}: ${Array.isArray(s[k]) ? `[${s[k].join(',')}]` : JSON.stringify(s[k])}`).join('; ')}
          </span>
        );
      },
    },
    { key: 'last_heartbeat', label: t('consumerGroups.list.heartbeat'), render: (r) => formatDate(r.last_heartbeat) },
    {
      key: 'actions',
      label: '',
      render: (r) => (
        <div style={{ display: 'flex', gap: 4 }}>
          <button className="btn btn-sm" onClick={(e) => { e.stopPropagation(); openEditGroup(r); }}
                  aria-label={t('common.edit')} title={t('consumerGroups.groups.editTooltip')}>&#9998;</button>
          <button className="btn btn-sm btn-danger" onClick={(e) => { e.stopPropagation(); setConfirmDelete(r); }}
                  aria-label={t('common.delete')} title={t('common.delete')}>&#128465;</button>
        </div>
      ),
    },
  ];

  return (
    <div>
      <PageHeader title={t('consumerGroups.title')}>
        <div style={{ display: 'flex', gap: 8 }}>
          <button className="btn" onClick={() => setShowConnectors(true)}>{t('consumerGroups.connectors.view')}</button>
          <button className="btn" onClick={openCreateConnector}>{t('consumerGroups.connectors.new')}</button>
          <button className="btn btn-primary" onClick={openCreateGroup} disabled={connectors.length === 0}>
            {t('consumerGroups.groups.new')}
          </button>
        </div>
      </PageHeader>

      {pageError && <div className="form-error" style={{ marginBottom: 12 }}>{pageError}</div>}
      {connectors.length === 0 && !loading && (
        <div style={{ fontSize: 13, color: 'var(--text-secondary)', marginBottom: 12 }}>
          {t('consumerGroups.connectorFirst')}
        </div>
      )}

      <DataTable
        rowKey="consumer_group_id"
        columns={columns}
        data={groups}
        emptyMessage={loading ? t('common.loading') : t('consumerGroups.empty')}
      />

      {showCreateGroup && (
        <Modal
          title={t('consumerGroups.groups.createTitle')}
          onClose={() => setShowCreateGroup(false)}
          footer={
            <>
              <button className="btn" onClick={() => setShowCreateGroup(false)}>{t('common.cancel')}</button>
              <button className="btn btn-primary" onClick={submitCreateGroup}>{t('consumerGroups.groups.create')}</button>
            </>
          }
        >
          {groupError && <div className="form-error" style={{ marginBottom: 12 }}>{groupError}</div>}
          <div className="form-group">
            <label>{t('consumerGroups.groups.groupId')}</label>
            <input
              className="form-input"
              value={groupForm.consumer_group_id}
              onChange={(e) => setGroupForm({ ...groupForm, consumer_group_id: e.target.value })}
              placeholder={t('consumerGroups.groups.groupIdPlaceholder')}
            />
          </div>
          <div className="form-group">
            <label>{t('consumerGroups.groups.connector')}</label>
            <select
              className="form-input"
              value={groupForm.connector_id}
              onChange={(e) => setGroupForm({ ...groupForm, connector_id: e.target.value })}
            >
              {connectors.map((c) => (
                <option key={c.connector_id} value={c.connector_id}>
                  {c.display_name} ({c.connector_id})
                </option>
              ))}
            </select>
          </div>
          <div className="form-group">
            <label>{t('consumerGroups.groups.subscription')}</label>
            <textarea
              className="form-input"
              rows={6}
              value={groupForm.subscription}
              onChange={(e) => setGroupForm({ ...groupForm, subscription: e.target.value })}
              style={{ fontFamily: 'JetBrains Mono, monospace', fontSize: 12 }}
            />
            <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 4 }}>
              <Trans
                i18nKey="consumerGroups.groups.subscriptionHint"
                components={{ 1: <code />, 2: <code /> }}
              />
            </div>
          </div>
        </Modal>
      )}

      {showCreateConnector && (
        <Modal
          title={t('consumerGroups.connectors.createTitle')}
          onClose={() => setShowCreateConnector(false)}
          footer={
            <>
              <button className="btn" onClick={() => setShowCreateConnector(false)}>{t('common.cancel')}</button>
              <button className="btn btn-primary" onClick={submitCreateConnector}>{t('consumerGroups.connectors.create')}</button>
            </>
          }
        >
          {connectorError && <div className="form-error" style={{ marginBottom: 12 }}>{connectorError}</div>}
          <div className="form-group">
            <label>{t('consumerGroups.connectors.connectorId')}</label>
            <input
              className="form-input"
              value={connectorForm.connector_id}
              onChange={(e) => setConnectorForm({ ...connectorForm, connector_id: e.target.value })}
              placeholder={t('consumerGroups.connectors.connectorIdPlaceholder')}
            />
          </div>
          <div className="form-group">
            <label>{t('consumerGroups.connectors.displayName')}</label>
            <input
              className="form-input"
              value={connectorForm.display_name}
              onChange={(e) => setConnectorForm({ ...connectorForm, display_name: e.target.value })}
              placeholder={t('consumerGroups.connectors.displayNamePlaceholder')}
            />
          </div>
        </Modal>
      )}

      {editGroup && (
        <Modal
          title={t('consumerGroups.groups.editTitle', { id: editGroup.consumer_group_id })}
          onClose={() => setEditGroup(null)}
          footer={
            <>
              <button className="btn" onClick={() => setEditGroup(null)}>{t('common.cancel')}</button>
              <button className="btn btn-primary" onClick={submitEdit}>{t('common.save')}</button>
            </>
          }
        >
          {editError && <div className="form-error" style={{ marginBottom: 12 }}>{editError}</div>}
          <div className="form-group">
            <label>{t('consumerGroups.groups.subscription')}</label>
            <textarea
              className="form-input"
              rows={8}
              value={editSubscription}
              onChange={(e) => setEditSubscription(e.target.value)}
              style={{ fontFamily: 'JetBrains Mono, monospace', fontSize: 12 }}
            />
          </div>
        </Modal>
      )}

      {confirmDelete && (
        <Modal
          title={t('consumerGroups.groups.deleteTitle')}
          onClose={() => setConfirmDelete(null)}
          footer={
            <>
              <button className="btn" onClick={() => setConfirmDelete(null)}>{t('common.cancel')}</button>
              <button className="btn btn-primary" style={{ background: 'var(--copper)' }}
                      onClick={() => deleteGroup(confirmDelete)}>{t('common.delete')}</button>
            </>
          }
        >
          <p style={{ fontSize: 13, fontWeight: 600, color: 'var(--danger)' }}>
            {t('consumerGroups.groups.deleteConfirm', { id: confirmDelete.consumer_group_id })}
          </p>
        </Modal>
      )}

      {showConnectors && (
        <Modal
          title={t('consumerGroups.connectors.registeredTitle')}
          onClose={() => setShowConnectors(false)}
          footer={<button className="btn" onClick={() => setShowConnectors(false)}>{t('common.close')}</button>}
        >
          {connectors.length === 0 ? (
            <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
              {t('consumerGroups.connectors.empty')}
            </div>
          ) : (
            <DataTable
              rowKey="connector_id"
              columns={[
                { key: 'connector_id', label: t('consumerGroups.connectors.connectorId'), render: (r) => <span className="mono">{r.connector_id}</span> },
                { key: 'display_name', label: t('consumerGroups.connectors.displayName') },
                { key: 'created_at', label: t('consumerGroups.list.created'), render: (r) => formatDate(r.created_at) },
                {
                  key: 'actions',
                  label: '',
                  render: (r) => (
                    <div style={{ display: 'flex', gap: 4 }}>
                      <button
                        className="btn btn-sm"
                        onClick={(e) => { e.stopPropagation(); openEditConnector(r); }}
                        aria-label={t('common.edit')}
                        title={t('common.edit')}
                      >
                        &#9998;
                      </button>
                      <button
                        className="btn btn-sm btn-danger"
                        onClick={(e) => { e.stopPropagation(); setDeleteConnectorError(null); setConfirmDeleteConnector(r); }}
                        aria-label={t('common.delete')}
                        title={t('common.delete')}
                      >
                        &#128465;
                      </button>
                    </div>
                  ),
                },
              ]}
              data={connectors}
            />
          )}
        </Modal>
      )}

      {editConnector && (
        <Modal
          title={t('consumerGroups.connectors.editTitle', { id: editConnector.connector_id })}
          onClose={() => setEditConnector(null)}
          footer={
            <>
              <button className="btn" onClick={() => setEditConnector(null)}>{t('common.cancel')}</button>
              <button className="btn btn-primary" onClick={submitEditConnector}>{t('common.save')}</button>
            </>
          }
        >
          {editConnectorError && <div className="form-error" style={{ marginBottom: 12 }}>{editConnectorError}</div>}
          <div className="form-group">
            <label>{t('consumerGroups.connectors.connectorId')}</label>
            <input className="form-input mono" value={editConnector.connector_id} readOnly disabled />
            <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 4 }}>
              {t('consumerGroups.connectors.editIdHint')}
            </div>
          </div>
          <div className="form-group">
            <label>{t('consumerGroups.connectors.displayName')}</label>
            <input
              className="form-input"
              value={editConnectorName}
              onChange={(e) => setEditConnectorName(e.target.value)}
            />
          </div>
        </Modal>
      )}

      {confirmDeleteConnector && (
        <Modal
          title={t('consumerGroups.connectors.deleteTitle')}
          onClose={() => setConfirmDeleteConnector(null)}
          footer={
            <>
              <button className="btn" onClick={() => setConfirmDeleteConnector(null)}>{t('common.cancel')}</button>
              <button
                className="btn btn-primary"
                style={{ background: 'var(--danger)' }}
                onClick={() => deleteConnector(confirmDeleteConnector)}
              >
                {t('common.delete')}
              </button>
            </>
          }
        >
          <p style={{ fontSize: 13, fontWeight: 600, color: 'var(--danger)' }}>
            {t('consumerGroups.connectors.deleteConfirm', { id: confirmDeleteConnector.connector_id })}
          </p>
          <p style={{ fontSize: 13 }}>
            {t('consumerGroups.connectors.deleteBlocked')}
          </p>
          {deleteConnectorError && (
            <div className="form-error" style={{ marginTop: 12 }}>
              <div style={{ fontWeight: 600 }}>
                {t('consumerGroups.connectors.inUse', {
                  groups: t('consumerGroups.connectors.groupCount', { count: deleteConnectorError.consumer_groups }),
                  subs: t('consumerGroups.connectors.subscriptionCount', { count: deleteConnectorError.webhook_subscriptions }),
                })}
              </div>
              <div style={{ fontSize: 12, marginTop: 4 }}>{deleteConnectorError.detail}</div>
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}
