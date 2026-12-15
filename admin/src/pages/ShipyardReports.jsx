import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import { useWarehouse } from '../warehouse.jsx';
import { friendlyError } from '../utils/friendlyError.js';
import DataTable from '../components/DataTable.jsx';
import PageHeader from '../components/PageHeader.jsx';

// 未到货明细是整页唯一分页的报表：首屏 50 行，之后每次 +50，封顶 200（与 29-F/33-F
// 的计数列表同口径）。D-22 只要求看清"当前未到货全貌"，所以不做页码，只要"加载更多"。
const UNDELIVERED_PAGE_SIZE = 50;
const UNDELIVERED_MAX_LIMIT = 200;

// 盘点口径固定近 30 天（D-22）。端点支持 days 覆盖，但页面不提供时间筛选。
const COUNT_WINDOW_DAYS = 30;

const CARD_GRID = {
  display: 'grid',
  gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
  gap: 12,
};

const CARD = {
  background: '#fff',
  border: '1px solid var(--border)',
  borderRadius: 8,
  padding: '12px 14px',
  minHeight: 74,
};

const CARD_LABEL = { fontSize: 12, color: 'var(--text-secondary)' };
const CARD_VALUE = { fontSize: 22, fontWeight: 600, marginTop: 6 };
const MUTED = { padding: 12, fontSize: 13, opacity: 0.6 };
const SECTION_HEAD = {
  display: 'flex',
  alignItems: 'baseline',
  justifyContent: 'space-between',
  gap: 12,
};

// Numbers arrive as three-decimal strings from the report endpoints; the page
// never re-formats them (same rule as the acceptance / count pages), it only
// turns an absent value into an em dash.
function displayValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  return String(value);
}

// 空数组也走 displayValue 的语义：没有值就显示破折号，不显示 "0"。
function NumberCard({ label, value }) {
  return (
    <div style={CARD}>
      <div style={CARD_LABEL}>{label}</div>
      <div style={CARD_VALUE}>{displayValue(value)}</div>
    </div>
  );
}

/**
 * One report block: its own loading / error / retry, so a failing endpoint never
 * blanks the other five. `children` is a render function so it is only called
 * with the payload after that block has loaded.
 */
function ReportBlock({
  title,
  headingLevel = 2,
  section,
  testId,
  loadingText,
  retryLabel,
  extra,
  children,
}) {
  const Wrapper = headingLevel === 3 ? 'div' : 'section';
  const Heading = headingLevel === 3 ? 'h3' : 'h2';
  return (
    <Wrapper
      className={headingLevel === 3 ? undefined : 'settings-section'}
      style={headingLevel === 3 ? { marginTop: 20 } : { marginTop: 24 }}
      data-testid={testId}
    >
      <div style={SECTION_HEAD}>
        <Heading style={headingLevel === 3 ? { fontSize: 15, margin: 0 } : undefined}>{title}</Heading>
        {extra && !section.loading && !section.error ? extra : null}
      </div>
      {section.error ? (
        <div role="alert" className="form-error">
          <div>{section.error}</div>
          <button type="button" className="btn btn-sm" onClick={section.retry}>
            {retryLabel}
          </button>
        </div>
      ) : section.loading ? (
        <div style={MUTED}>{loadingText}</div>
      ) : (
        children(section.data || {})
      )}
    </Wrapper>
  );
}

/**
 * A single read-only report fetch.
 *
 * The returned `key` carries the warehouse, the query and the retry counter; a
 * response whose key no longer matches the current render is never displayed.
 * Switching warehouses remounts the whole body (see ShipyardReports), which
 * additionally sets `cancelled` on every in-flight request, so a slow answer for
 * the previous warehouse cannot repaint the page afterwards.
 */
function useReportSection({ path, warehouseId, query = '', fallback }) {
  const [state, setState] = useState({ key: '', data: null, error: '' });
  const [nonce, setNonce] = useState(0);
  const key = `${warehouseId}|${query}|${nonce}`;

  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;
    // Recomputed from the deps inside the effect so the closure matches the
    // render key without a stale capture (and without an extra dependency).
    const requestKey = `${warehouseId}|${query}|${nonce}`;
    const url = `${path}?warehouse_id=${warehouseId}${query ? `&${query}` : ''}`;
    // Deferred one microtask: the fetch (and its setState) must not run inside
    // the effect body itself, same shape as the count / exception lists.
    Promise.resolve().then(() => {
      if (cancelled) return;
      api.get(url)
        .then(async (response) => {
          if (cancelled) return;
          if (!response?.ok) {
            let body = null;
            try {
              body = await response.json();
            } catch {
              body = null;
            }
            if (cancelled) return;
            setState({ key: requestKey, data: null, error: friendlyError(body, fallback) });
            return;
          }
          let data = null;
          try {
            data = await response.json();
          } catch {
            data = null;
          }
          if (cancelled) return;
          setState({ key: requestKey, data, error: '' });
        })
        .catch(() => {
          if (cancelled) return;
          setState({ key: requestKey, data: null, error: fallback });
        });
    });
    return () => {
      cancelled = true;
    };
  }, [path, warehouseId, query, nonce, fallback]);

  return {
    data: state.key === key && !state.error ? state.data : null,
    error: state.key === key ? state.error : '',
    loading: state.key !== key,
    retry: () => setNonce((value) => value + 1),
  };
}

// 未到货行的数组名在 34 契约里只写了"分页"，没有点名；按 items 读，并兼容
// rows / lines 两种同义命名，避免后端定名后前端整页空白。
function rowsOf(payload) {
  if (!payload) return [];
  if (Array.isArray(payload.items)) return payload.items;
  if (Array.isArray(payload.rows)) return payload.rows;
  if (Array.isArray(payload.lines)) return payload.lines;
  return [];
}

function totalOf(payload, rows) {
  const total = Number(payload?.total);
  return Number.isFinite(total) ? total : rows.length;
}

// 厂家只在该差异单跨多个厂家时返回数组，未归属时返回 null（34 契约）。
function manufacturerLabel(value, t) {
  if (Array.isArray(value)) return t('shipyardReports.aging.multiManufacturer');
  if (value === null || value === undefined || value === '') {
    return t('shipyardReports.aging.noManufacturer');
  }
  return value;
}

// 及时率 = 准时 / (准时 + 迟到)；分母为 0 时没有可算的比率，显示破折号而不是 0%。
function onTimeRate(row) {
  const onTime = Number(row?.on_time_ticket_count) || 0;
  const late = Number(row?.late_ticket_count) || 0;
  const denominator = onTime + late;
  if (denominator <= 0) return '—';
  return `${((onTime / denominator) * 100).toFixed(1)}%`;
}

function ReportsBody({ warehouseId }) {
  const { t } = useTranslation();
  const fallback = t('shipyardReports.errors.generic');
  const [undeliveredLimit, setUndeliveredLimit] = useState(UNDELIVERED_PAGE_SIZE);

  const receiving = useReportSection({ path: '/reports/receiving', warehouseId, fallback });
  const undelivered = useReportSection({
    path: '/reports/undelivered',
    warehouseId,
    query: `limit=${undeliveredLimit}&offset=0`,
    fallback,
  });
  const outbound = useReportSection({ path: '/reports/outbound', warehouseId, fallback });
  const byShip = useReportSection({ path: '/reports/by-ship', warehouseId, fallback });
  const aging = useReportSection({ path: '/reports/exception-aging', warehouseId, fallback });
  const countAccuracy = useReportSection({
    path: '/reports/count-accuracy',
    warehouseId,
    query: `days=${COUNT_WINDOW_DAYS}`,
    fallback,
  });
  const quality = useReportSection({ path: '/reports/quality', warehouseId, fallback });

  const loadingText = t('common.loading');
  const retryLabel = t('common.retry');

  const undeliveredRows = rowsOf(undelivered.data);
  const undeliveredTotal = totalOf(undelivered.data, undeliveredRows);
  const undeliveredTotals = undelivered.data?.totals || {};
  // 34 的未到货响应只给 items + totals，没有 total（其余字段见 B35 报告「契约对拍」）。
  // 因此"还有没有下一页"分两种判据：有 total 就比数量，没有就按"整页返回即可能有更多"
  // 推断，直到 limit 打到封顶 200。
  const undeliveredHasTotal = Number.isFinite(Number(undelivered.data?.total));
  const canLoadMore =
    undeliveredLimit < UNDELIVERED_MAX_LIMIT
    && (undeliveredHasTotal
      ? undeliveredRows.length < undeliveredTotal
      : undeliveredRows.length >= undeliveredLimit);

  const undeliveredColumns = [
    { key: 'manifest_no', label: t('shipyardReports.undelivered.columns.manifestNo'), mono: true },
    {
      key: 'delivery_note_no',
      label: t('shipyardReports.undelivered.columns.deliveryNoteNo'),
      mono: true,
    },
    { key: 'manufacturer_name', label: t('shipyardReports.undelivered.columns.manufacturer') },
    { key: 'ship_no', label: t('shipyardReports.undelivered.columns.shipNo'), mono: true },
    { key: 'engineering_no', label: t('shipyardReports.undelivered.columns.engineeringNo'), mono: true },
    { key: 'material_code', label: t('shipyardReports.undelivered.columns.materialCode'), mono: true },
    { key: 'item_name', label: t('shipyardReports.undelivered.columns.itemName') },
    { key: 'unit', label: t('shipyardReports.undelivered.columns.unit') },
    {
      key: 'declared_quantity',
      label: t('shipyardReports.undelivered.columns.declaredQuantity'),
      mono: true,
      render: (row) => displayValue(row.declared_quantity),
    },
    {
      key: 'received_quantity',
      label: t('shipyardReports.undelivered.columns.receivedQuantity'),
      mono: true,
      render: (row) => displayValue(row.received_quantity),
    },
    {
      key: 'pending_quantity',
      label: t('shipyardReports.undelivered.columns.pendingQuantity'),
      mono: true,
      render: (row) => displayValue(row.pending_quantity),
    },
    {
      key: 'expected_arrival_date',
      label: t('shipyardReports.undelivered.columns.expectedArrivalDate'),
      render: (row) => displayValue(row.expected_arrival_date),
    },
    {
      key: 'overdue_days',
      label: t('shipyardReports.undelivered.columns.overdueDays'),
      // 逾期才标红；当天到期（0 天）不算逾期，与 26/27-F 的出库逾期同一判据。
      render: (row) => {
        const days = Number(row.overdue_days);
        if (!Number.isFinite(days)) return '—';
        if (days <= 0) return <span>{t('shipyardReports.undelivered.overdueDays', { days })}</span>;
        return (
          <span className="tag tag-danger">
            {t('shipyardReports.undelivered.overdueDays', { days })}
          </span>
        );
      },
    },
  ];

  const byShipColumns = [
    { key: 'ship_no', label: t('shipyardReports.byShip.columns.shipNo'), mono: true },
    { key: 'ticket_count', label: t('shipyardReports.byShip.columns.tickets') },
    { key: 'pallet_count', label: t('shipyardReports.byShip.columns.pallets') },
    {
      key: 'on_hand_quantity',
      label: t('shipyardReports.byShip.columns.onHand'),
      mono: true,
      render: (row) => displayValue(row.on_hand_quantity),
    },
  ];

  // 契约已按 open_days 倒序返回；前端再排一次，避免"最老的异常不显眼"。
  const agingRows = [...rowsOf(aging.data)].sort(
    (left, right) => (Number(right?.open_days) || 0) - (Number(left?.open_days) || 0),
  );

  const agingColumns = [
    { key: 'manifest_no', label: t('shipyardReports.aging.columns.manifestNo'), mono: true },
    {
      key: 'manufacturer_name',
      label: t('shipyardReports.aging.columns.manufacturer'),
      render: (row) => manufacturerLabel(row.manufacturer_names ?? row.manufacturer_name, t),
    },
    {
      key: 'open_days',
      label: t('shipyardReports.aging.columns.openDays'),
      render: (row) => displayValue(row.open_days),
    },
    {
      key: 'material_line_count',
      label: t('shipyardReports.aging.columns.materialLines'),
      render: (row) => displayValue(row.material_line_count),
    },
    {
      key: 'rejected_quantity',
      label: t('shipyardReports.aging.columns.rejectedQuantity'),
      mono: true,
      render: (row) => displayValue(row.rejected_quantity),
    },
    {
      key: 'created_at',
      label: t('shipyardReports.aging.columns.createdAt'),
      render: (row) => displayValue(row.created_at),
    },
  ];

  const qualityColumns = [
    {
      key: 'manufacturer_name',
      label: t('shipyardReports.quality.columns.manufacturer'),
    },
    {
      key: 'received_ticket_count',
      label: t('shipyardReports.quality.columns.tickets'),
      render: (row) => displayValue(row.received_ticket_count),
    },
    {
      key: 'shortage_ticket_count',
      label: t('shipyardReports.quality.columns.shortageTickets'),
      render: (row) => displayValue(row.shortage_ticket_count),
    },
    {
      key: 'shortage_quantity',
      label: t('shipyardReports.quality.columns.shortageQuantity'),
      mono: true,
      render: (row) => displayValue(row.shortage_quantity),
    },
    {
      key: 'label_mismatch_count',
      label: t('shipyardReports.quality.columns.mismatches'),
      render: (row) => displayValue(row.label_mismatch_count),
    },
    {
      key: 'on_time_ticket_count',
      label: t('shipyardReports.quality.columns.onTime'),
      render: (row) => displayValue(row.on_time_ticket_count),
    },
    {
      key: 'late_ticket_count',
      label: t('shipyardReports.quality.columns.late'),
      render: (row) => displayValue(row.late_ticket_count),
    },
    {
      key: 'on_time_rate',
      label: t('shipyardReports.quality.columns.onTimeRate'),
      render: (row) => onTimeRate(row),
    },
  ];

  // 质量表的数组名在 34 契约里是 manufacturers；items/rows 只作兼容兜底。
  const qualityRows = Array.isArray(quality.data?.manufacturers)
    ? quality.data.manufacturers
    : rowsOf(quality.data);

  const byShipShips = Array.isArray(byShip.data?.ships) ? byShip.data.ships : [];
  const byShipTotals = byShip.data?.totals || null;

  return (
    <>
      <ReportBlock
        title={t('shipyardReports.sections.receiving')}
        section={receiving}
        testId="report-section-receiving"
        loadingText={loadingText}
        retryLabel={retryLabel}
        extra={
          <span style={{ fontSize: 12, opacity: 0.6 }}>
            {t('shipyardReports.updatedAt', { asOf: displayValue(receiving.data?.as_of) })}
          </span>
        }
      >
        {(data) => (
          <div style={CARD_GRID}>
            <NumberCard
              label={t('shipyardReports.receiving.pendingTickets')}
              value={data.pending_ticket_count}
            />
            <NumberCard
              label={t('shipyardReports.receiving.receivedToday')}
              value={data.received_ticket_count_today}
            />
            <NumberCard
              label={t('shipyardReports.receiving.shortageTickets')}
              value={data.shortage_ticket_count}
            />
            <NumberCard
              label={t('shipyardReports.receiving.partialReplenishmentTickets')}
              value={data.partial_replenishment_ticket_count}
            />
            <NumberCard
              label={t('shipyardReports.receiving.openExceptions')}
              value={data.open_exception_count}
            />
          </div>
        )}
      </ReportBlock>

      <ReportBlock
        title={t('shipyardReports.sections.undelivered')}
        section={undelivered}
        testId="report-section-undelivered"
        loadingText={loadingText}
        retryLabel={retryLabel}
        extra={
          <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
            {t('shipyardReports.undelivered.summary', {
              tickets: displayValue(undeliveredTotals.pending_ticket_count),
              quantity: displayValue(undeliveredTotals.pending_quantity),
              overdue: displayValue(undeliveredTotals.overdue_ticket_count),
            })}
          </span>
        }
      >
        {() => (
          <>
            <DataTable
              rowKey="delivery_note_no"
              columns={undeliveredColumns}
              data={undeliveredRows}
              pagination={{ page: 1, pages: 1, total: undeliveredTotal }}
              onPageChange={() => {}}
              emptyMessage={t('shipyardReports.undelivered.empty')}
            />
            {undeliveredRows.length > 0 && canLoadMore && (
              <div style={{ marginTop: 8, display: 'flex', justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={undeliveredLimit >= UNDELIVERED_MAX_LIMIT}
                  onClick={() =>
                    setUndeliveredLimit((value) =>
                      Math.min(value + UNDELIVERED_PAGE_SIZE, UNDELIVERED_MAX_LIMIT),
                    )
                  }
                >
                  {t('shipyardReports.undelivered.loadMore', {
                    loaded: undeliveredRows.length,
                  })}
                </button>
              </div>
            )}
          </>
        )}
      </ReportBlock>

      <ReportBlock
        title={t('shipyardReports.sections.outbound')}
        section={outbound}
        testId="report-section-outbound"
        loadingText={loadingText}
        retryLabel={retryLabel}
      >
        {(data) => (
          <div style={CARD_GRID}>
            <NumberCard
              label={t('shipyardReports.outbound.pendingTasks')}
              value={data.pending_task_count}
            />
            <NumberCard
              label={t('shipyardReports.outbound.inProgressOrders')}
              value={data.in_progress_order_count}
            />
            <NumberCard
              label={t('shipyardReports.outbound.partialOrders')}
              value={data.partial_order_count}
            />
            <NumberCard
              label={t('shipyardReports.outbound.outboundOrders')}
              value={data.outbound_order_count}
            />
            <NumberCard
              label={t('shipyardReports.outbound.loadedOrders')}
              value={data.loaded_order_count}
            />
            <NumberCard
              label={t('shipyardReports.outbound.shortageLines')}
              value={data.shortage_line_count}
            />
          </div>
        )}
      </ReportBlock>

      <ReportBlock
        title={t('shipyardReports.sections.byShip')}
        section={byShip}
        testId="report-section-by-ship"
        loadingText={loadingText}
        retryLabel={retryLabel}
      >
        {() => (
          <>
            <DataTable
              rowKey="ship_no"
              columns={byShipColumns}
              data={byShipShips}
              emptyMessage={t('shipyardReports.byShip.empty')}
              exportable={false}
            />
            {byShipTotals && (
              <div style={{ marginTop: 8, fontSize: 12, color: 'var(--text-secondary)' }}>
                {t('shipyardReports.byShip.totals', {
                  tickets: displayValue(byShipTotals.ticket_count),
                  pallets: displayValue(byShipTotals.pallet_count),
                  onHand: displayValue(byShipTotals.on_hand_quantity),
                })}
              </div>
            )}
          </>
        )}
      </ReportBlock>

      <ReportBlock
        title={t('shipyardReports.sections.aging')}
        section={aging}
        testId="report-section-aging"
        loadingText={loadingText}
        retryLabel={retryLabel}
      >
        {() => (
          <DataTable
            rowKey="exception_id"
            columns={agingColumns}
            data={agingRows}
            emptyMessage={t('shipyardReports.aging.empty')}
            exportable={false}
          />
        )}
      </ReportBlock>

      <ReportBlock
        title={t('shipyardReports.sections.countQuality')}
        section={{ loading: false, error: '', data: {} }}
        testId="report-section-count-quality"
      >
        {() => (
          <>
            <ReportBlock
              title={t('shipyardReports.count.title')}
              headingLevel={3}
              section={countAccuracy}
              testId="report-count-accuracy"
              loadingText={loadingText}
              retryLabel={retryLabel}
            >
              {(data) => (
                <div style={CARD_GRID}>
                  <NumberCard
                    label={t('shipyardReports.count.sessions')}
                    value={data.session_count}
                  />
                  <NumberCard
                    label={t('shipyardReports.count.varianceLines')}
                    value={data.variance_line_count}
                  />
                  <NumberCard
                    label={t('shipyardReports.count.varianceQuantity')}
                    value={data.variance_quantity_total}
                  />
                  <NumberCard
                    label={t('shipyardReports.count.adjustments')}
                    value={data.adjustment_ledger_count}
                  />
                </div>
              )}
            </ReportBlock>

            <ReportBlock
              title={t('shipyardReports.quality.title')}
              headingLevel={3}
              section={quality}
              testId="report-quality"
              loadingText={loadingText}
              retryLabel={retryLabel}
            >
              {() => (
                <DataTable
                  rowKey="manufacturer_name"
                  columns={qualityColumns}
                  data={qualityRows}
                  emptyMessage={t('shipyardReports.quality.empty')}
                  exportable={false}
                />
              )}
            </ReportBlock>
          </>
        )}
      </ReportBlock>
    </>
  );
}

export default function ShipyardReports() {
  const { t } = useTranslation();
  const { warehouseId } = useWarehouse();

  return (
    <div>
      <PageHeader title={t('shipyardReports.title')} />

      {!warehouseId && (
        <div style={{ padding: 24, fontSize: 13, opacity: 0.6 }}>
          {t('shipyardReports.warehouseRequired')}
        </div>
      )}

      {/* key=warehouseId 是整页的会话键：切仓库时整棵子树重新挂载，所有区块回到加载态，
          旧仓库的在途请求在 effect cleanup 里被取消，迟到响应不会渲染。 */}
      {warehouseId && <ReportsBody key={warehouseId} warehouseId={warehouseId} />}
    </div>
  );
}
