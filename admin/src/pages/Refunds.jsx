import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import DataTable from '../components/DataTable.jsx';
import PageHeader from '../components/PageHeader.jsx';
import StatusTag from '../components/StatusTag.jsx';
import Modal from '../components/Modal.jsx';

// The money-back counterpart to the RMA page: lists the <orig>-REFUND
// credit-memo SOs (order_type=refund) the POS mints when a refund is issued.
// Read-only -- the refund already moved through the payment processor and a
// downstream ledger; this is the record. A partial refund leaves the original
// partly refundable, so the
// same original can spawn several -REFUND / -REFUND-2 memos over time.
const REFUND_STATUS_OPTIONS = ['All', 'SHIPPED', 'CANCELLED'];

export default function Refunds() {
  const { t } = useTranslation();
  const [refunds, setRefunds] = useState([]);
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('All');
  const [selected, setSelected] = useState(null);
  const [detail, setDetail] = useState(null);
  const [lines, setLines] = useState([]);

  useEffect(() => {
    loadRefunds();
  }, [statusFilter, search]);

  async function loadRefunds() {
    const qp = new URLSearchParams({ order_type: 'refund', per_page: '50' });
    if (statusFilter !== 'All') qp.set('status', statusFilter);
    if (search) qp.set('q', search);
    const res = await api.get(`/admin/sales-orders?${qp}`);
    if (res?.ok) {
      const data = await res.json();
      setRefunds(data.sales_orders || []);
    }
  }

  async function openRefund(refund) {
    setSelected(refund);
    const res = await api.get(`/admin/sales-orders/${refund.so_id}`);
    if (!res?.ok) return;
    const data = await res.json();
    setDetail(data.sales_order);
    setLines(data.lines || []);
  }

  function closeDetail() {
    setSelected(null);
    setDetail(null);
    setLines([]);
  }

  const columns = [
    { key: 'so_number', label: t('refunds.table.colRefund'), mono: true },
    { key: 'customer_name', label: t('refunds.table.colCustomer'), render: (r) => r.customer_name || '-' },
    { key: 'status', label: t('refunds.table.colStatus'), render: (r) => <StatusTag status={r.status} /> },
    {
      key: 'created_at', label: t('refunds.table.colRefunded'), mono: true,
      render: (r) => (r.created_at ? r.created_at.slice(0, 10) : '-'),
    },
  ];

  return (
    <div>
      <PageHeader title={t('refunds.title')} />
      <div className="filter-bar">
        <select
          className="form-select"
          style={{ width: 180 }}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          {REFUND_STATUS_OPTIONS.map((s) => (
            <option key={s} value={s}>{s === 'All' ? t('refunds.filter.allStatuses') : s}</option>
          ))}
        </select>
        <input
          className="form-input"
          style={{ width: 260 }}
          placeholder={t('refunds.filter.searchPlaceholder')}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <DataTable
        rowKey="so_id"
        columns={columns}
        data={refunds}
        onRowClick={openRefund}
        clickColumn="so_number"
        emptyMessage={t('refunds.table.empty')}
      />

      {selected && detail && (
        <Modal
          title={t('refunds.modal.title', { number: detail.so_number })}
          onClose={closeDetail}
          footer={<button className="btn" onClick={closeDetail}>{t('common.close')}</button>}
          size="wide"
        >
          <section className="section">
            <div className="section-title">{t('refunds.modal.summary')}</div>
            <div className="detail-grid detail-grid-2col" style={{ marginBottom: 0 }}>
              <span className="detail-label">{t('refunds.modal.status')}</span>
              <span><StatusTag status={detail.status} /></span>
              <span className="detail-label">{t('refunds.modal.customer')}</span>
              <span>{detail.customer_name || '-'}</span>
              {detail.parent_so_number && (
                <>
                  <span className="detail-label">{t('refunds.modal.originalOrder')}</span>
                  <span className="mono">{detail.parent_so_number}</span>
                </>
              )}
            </div>
          </section>

          <section className="section" style={{ marginBottom: 0 }}>
            <div className="section-title">{t('refunds.modal.linesTitle')}</div>
            {lines.length > 0 ? (
              <table className="lines-table">
                <thead>
                  <tr>
                    <th>SKU</th>
                    <th>{t('refunds.lines.colItem')}</th>
                    <th style={{ textAlign: 'right' }}>{t('refunds.lines.colQty')}</th>
                  </tr>
                </thead>
                <tbody>
                  {lines.map((l) => (
                    <tr key={l.so_line_id}>
                      <td className="mono">{l.sku}</td>
                      <td style={{ color: 'var(--text-secondary)' }}>{l.item_name}</td>
                      <td className="mono" style={{ textAlign: 'right' }}>{l.quantity_ordered}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p style={{ fontSize: 13, color: 'var(--text-secondary)' }}>{t('refunds.lines.empty')}</p>
            )}
          </section>
        </Modal>
      )}
    </div>
  );
}
