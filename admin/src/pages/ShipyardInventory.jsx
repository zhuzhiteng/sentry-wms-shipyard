import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import DataTable from '../components/DataTable.jsx';
import Modal from '../components/Modal.jsx';
import PageHeader from '../components/PageHeader.jsx';
import QuarantineReleaseModal from '../components/QuarantineReleaseModal.jsx';
import ShipyardCountCreateModal from '../components/ShipyardCountCreateModal.jsx';
import ShipyardCountDetailModal from '../components/ShipyardCountDetailModal.jsx';
import TicketBatchMoveModal from '../components/TicketBatchMoveModal.jsx';
import TicketMoveModal from '../components/TicketMoveModal.jsx';
import TicketSplitModal from '../components/TicketSplitModal.jsx';
import { friendlyError } from '../utils/friendlyError.js';
import { useAuth } from '../auth.jsx';
import { useWarehouse } from '../warehouse.jsx';

const PAGE_SIZE = 50;
const SEARCH_DEBOUNCE_MS = 300;

// Roles allowed to reassign a ticket to another bin. Mirrors the backend
// guard on POST /shipyard/inventory/tickets/<id>/move.
const MOVE_ROLES = ['ADMIN', 'SHIPYARD_MANAGER'];
// Only stock that is physically on a bin can be moved.
const MOVEABLE_STATUSES = ['IN_STOCK', 'PARTIAL'];

// Shipyard count sessions (B29). The list is fetched with server-side paging:
// 50 rows at a time, growing by 50 up to the backend's limit of 200.
const COUNT_PAGE_SIZE = 50;
const COUNT_MAX_LIMIT = 200;

// Tag colours for the four count states. `CANCELLED` is grey, `APPROVED` green;
// the badge text comes from i18n, the codes themselves are never shown.
const COUNT_STATUS_TAG = {
  DRAFT: 'tag-info',
  SUBMITTED: 'tag-warning',
  APPROVED: 'tag-success',
  CANCELLED: 'tag-gray',
};

// Fixed enum mirrored from api/services/shipyard/inventory_query_service.py
// TICKET_STATUSES. The codes are sent verbatim and shown verbatim: the yard
// works off the codes, and the page must not invent its own labels for them.
const TICKET_STATUSES = [
  'EXPECTED',
  'PARTIAL',
  'IN_STOCK',
  'ALLOCATED',
  'OUTBOUND',
  'CANCELLED',
  'EXCEPTION',
  // B67 / D-38: stock split off by the quarantine endpoint and awaiting QC.
  'QUARANTINED',
];

// B67: the two quarantine exits live on the receipt/quality endpoints, whose
// backend role gate is RECEIPT_WRITE_ROLES (manager + receiver). That is wider
// than MOVE_ROLES, so it gets its own list instead of reusing `canWrite`.
const QUARANTINE_ROLES = ['ADMIN', 'SHIPYARD_MANAGER', 'RECEIVER'];

// Backend error codes from api/routes/shipyard/inventory.py and the shared
// auth middleware. Anything unmapped goes through friendlyError(), which never
// echoes the raw backend `error` text.
const ERROR_KEY_BY_CODE = {
  invalid_warehouse_id: 'shipyardInventory.errors.invalidWarehouse',
  invalid_limit: 'shipyardInventory.errors.invalidLimit',
  invalid_offset: 'shipyardInventory.errors.invalidOffset',
  invalid_status: 'shipyardInventory.errors.invalidStatus',
  invalid_zone_id: 'shipyardInventory.errors.invalidZone',
  invalid_bin_id: 'shipyardInventory.errors.invalidBin',
  ticket_not_found: 'shipyardInventory.errors.notFound',
  role_forbidden: 'shipyardInventory.errors.forbidden',
};

function formatDateTime(value) {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  const pad = (number) => String(number).padStart(2, '0');
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} `
    + `${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
}

function zonePath(zone) {
  if (!zone) return '—';
  return [zone.zone_code, zone.zone_name].filter(Boolean).join(' / ') || '—';
}

function joinList(values, separator = ', ') {
  if (!Array.isArray(values) || values.length === 0) return '—';
  return values.join(separator);
}

export default function ShipyardInventory() {
  const { t } = useTranslation();
  const { warehouseId } = useWarehouse();
  const auth = useAuth();
  const canWrite = MOVE_ROLES.includes(auth?.user?.role);
  const canQuarantine = QUARANTINE_ROLES.includes(auth?.user?.role);

  // Request sequence guards. Filters, paging and the warehouse picker can all
  // change while a request is in flight; an older response must never land on
  // top of a newer one. Every fetch captures the sequence it belongs to and
  // drops itself if a newer one started meanwhile.
  const summaryRequestRef = useRef(0);
  const listRequestRef = useRef(0);
  const countsRequestRef = useRef(0);

  const [summary, setSummary] = useState(null);
  const [summaryLoading, setSummaryLoading] = useState(false);
  const [summaryError, setSummaryError] = useState('');

  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState('');

  const [qInput, setQInput] = useState('');
  const [q, setQ] = useState('');
  const [shipNo, setShipNo] = useState('');
  const [status, setStatus] = useState('');
  const [zoneId, setZoneId] = useState('');
  // B45. Server-side filter (`temporary=true`); the request must omit the
  // parameter entirely when off, because an empty value means "no filter" only
  // by accident — 44 defines absent = unfiltered.
  const [temporaryOnly, setTemporaryOnly] = useState(false);

  // null = closed; { loading, data, error } = open. The modal is read-only:
  // there is no footer and no write action anywhere on this page.
  const [detailState, setDetailState] = useState(null);
  const [detailTicketId, setDetailTicketId] = useState(null);

  // Ticket reassignment ("move"): the modal, its fetch, and the history list
  // shown in the detail modal. The nonces force the detail / move-history /
  // list requests to run again after a successful move without changing the
  // open ticket or the active filters.
  const [moveOpen, setMoveOpen] = useState(false);
  // B69: manual split dialog, opened from the ticket detail modal.
  const [splitOpen, setSplitOpen] = useState(false);
  // B67: one of the two quarantine exits, opened from a QUARANTINED row.
  const [quarantineTarget, setQuarantineTarget] = useState(null);

  // Batch move (B37). `selectedTicketIds` is kept in tick order on purpose:
  // the first ticked ticket is the vessel anchor for "same vessel only".
  // `batchTickets` is the snapshot handed to the modal, so clearing the
  // selection after the batch does not unmount the failure list.
  const [selectedTicketIds, setSelectedTicketIds] = useState([]);
  const [batchMoveOpen, setBatchMoveOpen] = useState(false);
  const [batchTickets, setBatchTickets] = useState([]);
  const [movesState, setMovesState] = useState(null);
  const [detailNonce, setDetailNonce] = useState(0);
  const [listNonce, setListNonce] = useState(0);
  const [notice, setNotice] = useState(null);

  // Shipyard counts: the list, the "start a count" modal and the detail sheet.
  // The list is keyed on `warehouseId|limit|nonce`; a response whose key no
  // longer matches the current one is never rendered, so a late reply cannot
  // resurrect the previous warehouse's rows.
  const [countsLimit, setCountsLimit] = useState(COUNT_PAGE_SIZE);
  const [countsNonce, setCountsNonce] = useState(0);
  const [countsData, setCountsData] = useState(null);
  const [countCreateOpen, setCountCreateOpen] = useState(false);
  const [countDetail, setCountDetail] = useState(null);
  const [countNotice, setCountNotice] = useState(null);

  // Switching warehouse clears synchronously during render (React's documented
  // "adjust state when props change" pattern). The previous warehouse's rows
  // are gone before this render commits, so they can never be shown or clicked
  // against the new warehouse; the fetch effects then run on the cleared state.
  const [dataWarehouseId, setDataWarehouseId] = useState(warehouseId);
  if (dataWarehouseId !== warehouseId) {
    setDataWarehouseId(warehouseId);
    setSummary(null);
    setSummaryError('');
    setItems([]);
    setTotal(0);
    setListError('');
    setPage(1);
    setQInput('');
    setQ('');
    setShipNo('');
    setStatus('');
    setZoneId('');
    setDetailState(null);
    setDetailTicketId(null);
    setMoveOpen(false);
    setMovesState(null);
    setSelectedTicketIds([]);
    setBatchMoveOpen(false);
    setBatchTickets([]);
    setNotice(null);
    setDetailNonce(0);
    setListNonce(0);
    setCountsLimit(COUNT_PAGE_SIZE);
    setCountsNonce(0);
    setCountsData(null);
    setCountCreateOpen(false);
    setCountDetail(null);
    setCountNotice(null);
  }

  const countsKey = `${warehouseId}|${countsLimit}|${countsNonce}`;
  const countsResult = countsData?.key === countsKey ? countsData : null;
  const counts = Array.isArray(countsResult?.items) ? countsResult.items : [];
  const countsTotal = Number.isFinite(countsResult?.total) ? countsResult.total : 0;
  const countsError = countsResult?.error || '';
  const countsLoading = !countsResult;

  const describeError = useCallback(async (response) => {
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    const key = data?.error ? ERROR_KEY_BY_CODE[data.error] : null;
    if (key) return t(key);
    // No early 403 branch: friendlyError owns the mapping, so the warehouse
    // level denial ("Access denied for this warehouse") resolves to
    // errors.warehouse_denied instead of the generic page-permission copy.
    const fallback = response?.status === 403
      ? t('shipyardInventory.errors.forbidden')
      : t('shipyardInventory.errors.generic');
    return friendlyError(data, fallback);
  }, [t]);

  // 300ms debounce for the keyword box. The committed `q` drives the request,
  // so typing does not fire one request per keystroke. The timer is cleared on
  // unmount and whenever the input changes again.
  useEffect(() => {
    const next = qInput.trim();
    if (next === q) return undefined;
    const timer = setTimeout(() => {
      setQ(next);
      setPage(1);
      setSelectedTicketIds([]);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [qInput, q]);

  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;
    const requestId = summaryRequestRef.current + 1;
    summaryRequestRef.current = requestId;

    // Deferred one microtask: the effect body must not call setState
    // synchronously (react-hooks/set-state-in-effect).
    Promise.resolve().then(() => {
      if (cancelled || summaryRequestRef.current !== requestId) return;
      setSummaryLoading(true);
      setSummaryError('');

      api.get(`/shipyard/inventory/summary?warehouse_id=${warehouseId}`)
        .then(async (response) => {
          if (cancelled || summaryRequestRef.current !== requestId) return;
          if (!response?.ok) {
            const message = await describeError(response);
            if (cancelled || summaryRequestRef.current !== requestId) return;
            setSummary(null);
            setSummaryError(message);
            return;
          }
          const data = await response.json();
          if (cancelled || summaryRequestRef.current !== requestId) return;
          setSummary(data);
        })
        .catch(() => {
          if (cancelled || summaryRequestRef.current !== requestId) return;
          setSummary(null);
          setSummaryError(t('shipyardInventory.errors.generic'));
        })
        .finally(() => {
          if (cancelled || summaryRequestRef.current !== requestId) return;
          setSummaryLoading(false);
        });
    });

    return () => {
      cancelled = true;
    };
  }, [warehouseId, describeError, t]);

  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;
    const requestId = listRequestRef.current + 1;
    listRequestRef.current = requestId;

    const params = new URLSearchParams();
    params.set('warehouse_id', String(warehouseId));
    params.set('limit', String(PAGE_SIZE));
    params.set('offset', String((page - 1) * PAGE_SIZE));
    if (q) params.set('q', q);
    if (shipNo.trim()) params.set('ship_no', shipNo.trim());
    if (status) params.set('status', status);
    if (zoneId) params.set('zone_id', String(zoneId));
    if (temporaryOnly) params.set('temporary', 'true');

    // Deferred one microtask for the same reason as the summary fetch.
    Promise.resolve().then(() => {
      if (cancelled || listRequestRef.current !== requestId) return;
      setListLoading(true);
      setListError('');

      api.get(`/shipyard/inventory/tickets?${params}`)
        .then(async (response) => {
          if (cancelled || listRequestRef.current !== requestId) return;
          if (!response?.ok) {
            const message = await describeError(response);
            if (cancelled || listRequestRef.current !== requestId) return;
            setItems([]);
            setTotal(0);
            setListError(message);
            return;
          }
          const data = await response.json();
          if (cancelled || listRequestRef.current !== requestId) return;
          setItems(data.items || []);
          setTotal(Number.isFinite(data.total) ? data.total : 0);
        })
        .catch(() => {
          if (cancelled || listRequestRef.current !== requestId) return;
          setItems([]);
          setTotal(0);
          setListError(t('shipyardInventory.errors.generic'));
        })
        .finally(() => {
          if (cancelled || listRequestRef.current !== requestId) return;
          setListLoading(false);
        });
    });

    return () => {
      cancelled = true;
    };
  }, [warehouseId, page, q, shipNo, status, zoneId, temporaryOnly, describeError, t, listNonce]);

  // Count sessions (B29). Same deferral and cancellation rules as the ticket
  // list; the key check on arrival is what makes a late reply harmless.
  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;
    const requestId = countsRequestRef.current + 1;
    countsRequestRef.current = requestId;
    const key = `${warehouseId}|${countsLimit}|${countsNonce}`;

    const params = new URLSearchParams();
    params.set('warehouse_id', String(warehouseId));
    params.set('limit', String(countsLimit));
    params.set('offset', '0');

    Promise.resolve().then(() => {
      if (cancelled || countsRequestRef.current !== requestId) return;
      api.get(`/shipyard/inventory/counts?${params}`)
        .then(async (response) => {
          if (cancelled || countsRequestRef.current !== requestId) return;
          if (!response?.ok) {
            const message = await describeError(response);
            if (cancelled || countsRequestRef.current !== requestId) return;
            setCountsData({ key, error: message });
            return;
          }
          const data = await response.json();
          if (cancelled || countsRequestRef.current !== requestId) return;
          setCountsData({
            key,
            items: Array.isArray(data?.items) ? data.items : [],
            total: Number.isFinite(data?.total) ? data.total : 0,
          });
        })
        .catch(() => {
          if (cancelled || countsRequestRef.current !== requestId) return;
          setCountsData({ key, error: t('shipyardInventory.count.listLoadFailed') });
        });
    });

    return () => {
      cancelled = true;
    };
  }, [warehouseId, countsLimit, countsNonce, describeError, t]);

  // Detail fetching is an effect keyed on the open ticket. Its cleanup fires on
  // unmount, on warehouse switch and when another row is opened, so a late
  // response can never touch state or reopen the modal.
  useEffect(() => {
    if (!warehouseId || !detailTicketId) return undefined;
    let cancelled = false;
    Promise.resolve().then(() => {
      if (cancelled) return;
      api.get(`/shipyard/inventory/tickets/${detailTicketId}?warehouse_id=${warehouseId}`)
        .then(async (response) => {
          if (cancelled) return;
          if (!response?.ok) {
            const message = await describeError(response);
            if (cancelled) return;
            setDetailState({ loading: false, data: null, error: message });
            return;
          }
          const data = await response.json();
          if (cancelled) return;
          setDetailState({ loading: false, data, error: '' });
        })
        .catch(() => {
          if (cancelled) return;
          setDetailState({
            loading: false,
            data: null,
            error: t('shipyardInventory.errors.generic'),
          });
        });
    });
    return () => {
      cancelled = true;
    };
  }, [warehouseId, detailTicketId, describeError, t, detailNonce]);

  // Move history for the open ticket. Mirrors the detail fetch: deferred one
  // microtask, cancelled on unmount / ticket change / warehouse switch, and
  // re-run by detailNonce after a successful move.
  useEffect(() => {
    if (!warehouseId || !detailTicketId) return undefined;
    let cancelled = false;
    Promise.resolve().then(() => {
      if (cancelled) return;
      setMovesState({ loading: true, moves: [], error: '' });
      api.get(
        `/shipyard/inventory/tickets/${detailTicketId}/moves?warehouse_id=${warehouseId}`,
      )
        .then(async (response) => {
          if (cancelled) return;
          if (!response?.ok) {
            const message = await describeError(response);
            if (cancelled) return;
            setMovesState({ loading: false, moves: [], error: message });
            return;
          }
          const data = await response.json();
          if (cancelled) return;
          setMovesState({
            loading: false,
            moves: Array.isArray(data.moves) ? data.moves : [],
            error: '',
          });
        })
        .catch(() => {
          if (cancelled) return;
          setMovesState({
            loading: false,
            moves: [],
            error: t('shipyardInventory.errors.generic'),
          });
        });
    });
    return () => {
      cancelled = true;
    };
  }, [warehouseId, detailTicketId, detailNonce, describeError, t]);

  function openDetail(row) {
    const ticketId = row?.ticket_id;
    if (!ticketId || !warehouseId) return;
    setDetailTicketId(ticketId);
    setDetailState({ loading: true, data: null, error: '' });
    setMovesState(null);
    setMoveOpen(false);
    setSplitOpen(false);
  }

  function closeDetail() {
    setDetailTicketId(null);
    setDetailState(null);
    setMoveOpen(false);
    setSplitOpen(false);
    setMovesState(null);
  }

  function handleMoved() {
    setMoveOpen(false);
    setNotice({ type: 'success', message: t('shipyardInventory.move.success') });
    // The detail modal stays open behind the move modal, so reload the ticket,
    // its move history and the list (zone / location columns changed).
    setDetailNonce((value) => value + 1);
    setListNonce((value) => value + 1);
  }

  function handleSplit(data) {
    setSplitOpen(false);
    const newTicketNo = data?.split?.new_ticket_no || data?.new_ticket?.ticket_no || '—';
    setNotice({
      type: 'success',
      message: t('shipyardInventory.split.success', { ticketNo: newTicketNo }),
    });
    // The split changes both tickets: reload the open detail (pallets and
    // status) and the list (a new ticket row was created).
    setDetailNonce((value) => value + 1);
    setListNonce((value) => value + 1);
  }

  function openQuarantine(ticket, decision) {
    if (!ticket?.ticket_id) return;
    setQuarantineTarget({ ticket, decision });
  }

  function closeQuarantine() {
    setQuarantineTarget(null);
  }

  function handleQuarantineReleased(decision) {
    setQuarantineTarget(null);
    setNotice({
      type: 'success',
      message: decision === 'REJECT'
        ? t('shipyardInventory.quarantine.success.reject')
        : t('shipyardInventory.quarantine.success.pass'),
    });
    setListNonce((value) => value + 1);
    // The ticket can be open in the detail modal behind the release dialog;
    // reload it so the status (and the move button) match the release.
    if (detailTicketId) setDetailNonce((value) => value + 1);
  }

  function openCountCreate() {
    setCountNotice(null);
    setCountCreateOpen(true);
  }

  function handleCountCreated(session) {
    setCountCreateOpen(false);
    setCountNotice(null);
    setCountsNonce((value) => value + 1);
    if (session?.count_id) {
      setCountDetail({ countId: session.count_id, warehouseId });
    }
  }

  function handleCountEmpty() {
    setCountCreateOpen(false);
    setCountsNonce((value) => value + 1);
    setCountNotice({ type: 'warning', message: t('shipyardInventory.count.createEmptyLines') });
  }

  // Submit / approve / cancel change the row (status, variance count, resolved
  // time), so the list is re-fetched through the nonce.
  function handleCountChanged() {
    setCountsNonce((value) => value + 1);
  }

  function openCountDetail(row) {
    if (!row?.count_id || !warehouseId) return;
    setCountDetail({ countId: row.count_id, warehouseId });
  }

  function retryCounts() {
    setCountsData(null);
    setCountsNonce((value) => value + 1);
  }

  function loadMoreCounts() {
    setCountsLimit((value) => Math.min(value + COUNT_PAGE_SIZE, COUNT_MAX_LIMIT));
  }

  function handleSearchChange(event) {
    setQInput(event.target.value);
  }

  function handlePageChange(next) {
    setPage(next);
    setSelectedTicketIds([]);
  }

  function toggleTicketSelection(ticketId) {
    setSelectedTicketIds((current) => (
      current.includes(ticketId)
        ? current.filter((id) => id !== ticketId)
        : [...current, ticketId]
    ));
  }

  // "Select all" covers the current page only: the selection never spans
  // pages (it is cleared on paging), so a server-side `select all` would
  // promise more than the list can show.
  function handleSelectAll(event) {
    setSelectedTicketIds(event.target.checked ? items.map((row) => row.ticket_id) : []);
  }

  function openBatchMove() {
    if (selectedTickets.length === 0) return;
    setBatchTickets(selectedTickets);
    setBatchMoveOpen(true);
  }

  function handleBatchDone({ okCount, failCount }) {
    // Refresh the list (locations changed) and the open detail, then drop the
    // ticks; a partial failure keeps the modal open with its failure list.
    setSelectedTicketIds([]);
    setListNonce((value) => value + 1);
    if (detailTicketId) setDetailNonce((value) => value + 1);
    setNotice({
      type: failCount > 0 ? 'warning' : 'success',
      message: failCount > 0
        ? t('shipyardInventory.batchMove.resultPartial', { ok: okCount, failed: failCount })
        : t('shipyardInventory.batchMove.resultAllOk', { count: okCount }),
    });
    if (failCount === 0) setBatchMoveOpen(false);
  }

  function handleShipNoChange(event) {
    setShipNo(event.target.value);
    setPage(1);
    setSelectedTicketIds([]);
  }

  function handleStatusChange(event) {
    setStatus(event.target.value);
    setPage(1);
    setSelectedTicketIds([]);
  }

  function handleZoneChange(event) {
    setZoneId(event.target.value);
    setPage(1);
    setSelectedTicketIds([]);
  }

  function handleTemporaryOnlyChange(event) {
    setTemporaryOnly(event.target.checked);
    setPage(1);
    setSelectedTicketIds([]);
  }

  const zones = summary?.zones || [];
  const totals = summary?.totals || null;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const selectedSet = new Set(selectedTicketIds);
  const selectedTickets = selectedTicketIds
    .map((id) => items.find((row) => row.ticket_id === id))
    .filter(Boolean);
  const allPageSelected = canWrite
    && items.length > 0
    && items.every((row) => selectedSet.has(row.ticket_id));

  // Rendered inside the existing DataTable: the header cell carries the
  // "select all on this page" box, every row cell a per-ticket box. The row
  // click opens the detail, so the box stops the click from bubbling.
  const selectColumn = canWrite ? {
    key: 'select',
    label: (
      <input
        type="checkbox"
        aria-label={t('shipyardInventory.batchMove.selectAll')}
        checked={allPageSelected}
        onChange={handleSelectAll}
      />
    ),
    render: (row) => (
      <input
        type="checkbox"
        aria-label={t('shipyardInventory.batchMove.selectRow', { ticketNo: row.ticket_no })}
        checked={selectedSet.has(row.ticket_id)}
        onChange={() => toggleTicketSelection(row.ticket_id)}
        onClick={(event) => event.stopPropagation()}
      />
    ),
  } : null;

  const boardColumns = [
    t('shipyardInventory.board.zone'),
    t('shipyardInventory.board.ticketCount'),
    t('shipyardInventory.board.palletCount'),
    t('shipyardInventory.board.onHand'),
    t('shipyardInventory.board.pending'),
    t('shipyardInventory.board.shortageTickets'),
    t('shipyardInventory.board.shipNos'),
  ];

  const columns = [
    ...(selectColumn ? [selectColumn] : []),
    { key: 'ticket_no', label: t('shipyardInventory.columns.ticketNo'), mono: true },
    { key: 'ship_no', label: t('shipyardInventory.columns.shipNo'), mono: true },
    {
      key: 'production_drawing_no',
      label: t('shipyardInventory.columns.drawingNo'),
      mono: true,
    },
    { key: 'material_code', label: t('shipyardInventory.columns.materialCode'), mono: true },
    {
      key: 'item_name',
      label: t('shipyardInventory.columns.item'),
      render: (row) => (row.item_spec ? `${row.item_name} / ${row.item_spec}` : row.item_name),
    },
    {
      key: 'declared_quantity',
      label: t('shipyardInventory.columns.planned'),
    },
    {
      key: 'on_hand_quantity',
      label: t('shipyardInventory.columns.onHand'),
    },
    {
      key: 'shortage_quantity',
      label: t('shipyardInventory.columns.shortage'),
    },
    { key: 'pallet_count', label: t('shipyardInventory.columns.palletCount') },
    {
      key: 'location_path',
      label: t('shipyardInventory.columns.zone'),
      // B45: a STAGING bin is shown with a prefix, and a ticket flagged as
      // temporary carries a warning badge whose tooltip is the stored reason.
      // The badge is pure display: the server remains the only judge.
      render: (row) => {
        const path = row.location_path || zonePath(row);
        return (
          <>
            {row.zone_type === 'STAGING'
              ? `${t('shipyardInventory.temporary.stagingPrefix')} · ${path}`
              : path}
            {row.temporary_since && (
              <span
                className="tag tag-warning"
                title={row.temporary_reason || ''}
                style={{ marginLeft: 8 }}
              >
                {t('shipyardInventory.temporary.badge')}
              </span>
            )}
          </>
        );
      },
    },
    { key: 'status', label: t('shipyardInventory.columns.status'), mono: true },
    {
      key: 'created_at',
      label: t('shipyardInventory.columns.createdAt'),
      mono: true,
      render: (row) => formatDateTime(row.created_at),
    },
    // B67 / D-38: the two quality-control exits, only on quarantined rows.
    ...(canQuarantine ? [{
      key: 'quarantine_actions',
      label: t('shipyardInventory.quarantine.column'),
      render: (row) => (row.status === 'QUARANTINED' ? (
        <div style={{ display: 'flex', gap: 4 }}>
          <button
            type="button"
            className="btn btn-sm"
            onClick={(event) => {
              event.stopPropagation();
              openQuarantine(row, 'PASS');
            }}
          >
            {t('shipyardInventory.quarantine.pass')}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={(event) => {
              event.stopPropagation();
              openQuarantine(row, 'REJECT');
            }}
          >
            {t('shipyardInventory.quarantine.reject')}
          </button>
        </div>
      ) : null),
    }] : []),
  ];

  const palletColumns = [
    { key: 'tag_suffix', label: t('shipyardInventory.detail.palletColumns.tagSuffix'), mono: true },
    { key: 'batch_no', label: t('shipyardInventory.detail.palletColumns.batchNo'), mono: true },
    {
      key: 'factory_pallet_no',
      label: t('shipyardInventory.detail.palletColumns.factoryPalletNo'),
      mono: true,
    },
    {
      key: 'installation_pallet_no',
      label: t('shipyardInventory.detail.palletColumns.installationPalletNo'),
      mono: true,
    },
    { key: 'status', label: t('shipyardInventory.detail.palletColumns.status'), mono: true },
    {
      key: 'received_at',
      label: t('shipyardInventory.detail.palletColumns.receivedAt'),
      mono: true,
      render: (row) => formatDateTime(row.received_at),
    },
  ];

  const moveColumns = [
    {
      key: 'moved_at',
      label: t('shipyardInventory.move.historyColumns.time'),
      mono: true,
      render: (row) => formatDateTime(row.moved_at),
    },
    {
      key: 'from_location_path',
      label: t('shipyardInventory.move.historyColumns.fromTo'),
      render: (row) => (
        `${row.from_location_path || '—'} → ${row.to_location_path || '—'}`
      ),
    },
    { key: 'reason', label: t('shipyardInventory.move.historyColumns.reason') },
    {
      key: 'moved_by',
      label: t('shipyardInventory.move.historyColumns.movedBy'),
      render: (row) => row.moved_by || '—',
    },
  ];

  const countColumns = [
    {
      key: 'created_at',
      label: t('shipyardInventory.count.columns.createdAt'),
      mono: true,
      render: (row) => formatDateTime(row.created_at),
    },
    {
      key: 'zone_code',
      label: t('shipyardInventory.count.columns.zone'),
      render: (row) => zonePath(row),
    },
    {
      key: 'status',
      label: t('shipyardInventory.count.columns.status'),
      render: (row) => (
        <span className={`tag ${COUNT_STATUS_TAG[row.status] || 'tag-gray'}`}>
          {t(`shipyardInventory.count.status.${row.status}`, { defaultValue: row.status })}
        </span>
      ),
    },
    { key: 'line_count', label: t('shipyardInventory.count.columns.lineCount') },
    { key: 'variance_count', label: t('shipyardInventory.count.columns.varianceCount') },
    {
      key: 'created_by',
      label: t('shipyardInventory.count.columns.createdBy'),
      render: (row) => row.created_by || '—',
    },
    {
      key: 'resolved_at',
      label: t('shipyardInventory.count.columns.resolvedAt'),
      mono: true,
      render: (row) => formatDateTime(row.resolved_at),
    },
  ];

  const noticeNode = notice && (
    <div
      className={`shipyard-notice shipyard-notice-${notice.type}`}
      role="status"
    >
      <span>{notice.message}</span>
      <button type="button" className="btn btn-sm" onClick={() => setNotice(null)}>
        {t('common.close')}
      </button>
    </div>
  );

  const countNoticeNode = countNotice && (
    <div
      className={`shipyard-notice shipyard-notice-${countNotice.type}`}
      role="status"
    >
      <span>{countNotice.message}</span>
      <button type="button" className="btn btn-sm" onClick={() => setCountNotice(null)}>
        {t('common.close')}
      </button>
    </div>
  );

  return (
    <div>
      <PageHeader title={t('shipyardInventory.title')} />

      {!detailState && noticeNode}

      {!warehouseId && (
        <div style={{ padding: 24, color: 'rgba(255,255,255,0.5)', fontSize: 13 }}>
          {t('shipyardInventory.warehouseRequired')}
        </div>
      )}

      {warehouseId && (
        <>
          <section className="shipyard-zone-board" style={{ marginBottom: 24 }}>
            <div
              style={{
                display: 'flex',
                alignItems: 'baseline',
                justifyContent: 'space-between',
                gap: 12,
              }}
            >
              <h2>{t('shipyardInventory.board.title')}</h2>
              {summary?.as_of && (
                <span style={{ fontSize: 12, opacity: 0.6 }}>
                  {t('shipyardInventory.board.asOf', { date: summary.as_of })}
                </span>
              )}
            </div>
            {summaryLoading && (
              <div style={{ fontSize: 12, opacity: 0.6 }}>{t('common.loading')}</div>
            )}
            {summaryError && (
              <div role="alert" className="form-error">
                {summaryError}
              </div>
            )}
            {!summaryLoading && !summaryError && zones.length === 0 && (
              <div style={{ padding: 12, fontSize: 13, opacity: 0.6 }}>
                {t('shipyardInventory.board.empty')}
              </div>
            )}
            {zones.length > 0 && (
              <div className="data-table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      {boardColumns.map((label) => (
                        <th key={label}>{label}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {zones.map((zone) => (
                      <tr key={zone.zone_id}>
                        <td>{zonePath(zone)}</td>
                        <td>{zone.ticket_count}</td>
                        <td>{zone.pallet_count}</td>
                        <td>{zone.on_hand_quantity}</td>
                        <td>{zone.pending_quantity}</td>
                        <td>{zone.shortage_ticket_count}</td>
                        <td>{joinList(zone.ship_nos)}</td>
                      </tr>
                    ))}
                  </tbody>
                  {totals && (
                    <tfoot>
                      <tr>
                        <th scope="row">{t('shipyardInventory.board.totals')}</th>
                        <td>{totals.ticket_count}</td>
                        <td>{totals.pallet_count}</td>
                        <td>{totals.on_hand_quantity}</td>
                        <td>{totals.pending_quantity}</td>
                        <td>{totals.shortage_ticket_count}</td>
                        <td>{joinList(totals.ship_nos)}</td>
                      </tr>
                    </tfoot>
                  )}
                </table>
              </div>
            )}
          </section>

          <section className="shipyard-ticket-list">
            <h2>{t('shipyardInventory.list.title')}</h2>
            <div
              className="filter-bar"
              style={{
                display: 'flex',
                gap: 12,
                flexWrap: 'wrap',
                alignItems: 'center',
                marginBottom: 12,
              }}
            >
              <input
                className="form-input"
                type="search"
                aria-label={t('shipyardInventory.filters.search')}
                placeholder={t('shipyardInventory.filters.searchPlaceholder')}
                value={qInput}
                onChange={handleSearchChange}
                style={{ minWidth: 320, flex: 1 }}
              />
              <input
                className="form-input"
                type="text"
                aria-label={t('shipyardInventory.filters.shipNo')}
                placeholder={t('shipyardInventory.filters.shipNoPlaceholder')}
                value={shipNo}
                onChange={handleShipNoChange}
                style={{ minWidth: 160 }}
              />
              <select
                className="form-input"
                aria-label={t('shipyardInventory.filters.status')}
                value={status}
                onChange={handleStatusChange}
                style={{ minWidth: 160 }}
              >
                <option value="">{t('shipyardInventory.filters.allStatuses')}</option>
                {TICKET_STATUSES.map((code) => (
                  <option key={code} value={code}>
                    {t(`shipyardInventory.statusOptions.${code}`)}
                  </option>
                ))}
              </select>
              <select
                className="form-input"
                aria-label={t('shipyardInventory.filters.zone')}
                value={zoneId}
                onChange={handleZoneChange}
                style={{ minWidth: 200 }}
              >
                <option value="">{t('shipyardInventory.filters.allZones')}</option>
                {zones.map((zone) => (
                  <option key={zone.zone_id} value={zone.zone_id}>
                    {zonePath(zone)}
                  </option>
                ))}
              </select>
              <label
                style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 13 }}
              >
                <input
                  type="checkbox"
                  aria-label={t('shipyardInventory.temporary.filterLabel')}
                  checked={temporaryOnly}
                  onChange={handleTemporaryOnlyChange}
                />
                <span>{t('shipyardInventory.temporary.filterLabel')}</span>
              </label>
            </div>

            {canWrite && (
              <div style={{ display: 'flex', gap: 12, alignItems: 'center', marginBottom: 12 }}>
                <button
                  type="button"
                  className="btn"
                  onClick={openBatchMove}
                  disabled={selectedTicketIds.length === 0}
                >
                  {t('shipyardInventory.batchMove.action')}
                </button>
                {selectedTicketIds.length > 0 && (
                  <>
                    <span style={{ fontSize: 12, opacity: 0.7 }}>
                      {t('shipyardInventory.batchMove.selectedCount', {
                        count: selectedTicketIds.length,
                      })}
                    </span>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setSelectedTicketIds([])}
                    >
                      {t('shipyardInventory.batchMove.clearSelection')}
                    </button>
                  </>
                )}
              </div>
            )}

            {listError && (
              <div role="alert" className="form-error">
                {listError}
              </div>
            )}

            {!listError && listLoading && (
              <div style={{ padding: 12, fontSize: 13, opacity: 0.6 }}>
                {t('common.loading')}
              </div>
            )}

            {!listError && !listLoading && (
              <DataTable
                rowKey="ticket_id"
                columns={columns}
                data={items}
                pagination={{ page, pages, total }}
                onPageChange={handlePageChange}
                onRowClick={openDetail}
                emptyMessage={t('shipyardInventory.list.empty')}
                exportable={false}
              />
            )}
          </section>

          <section className="settings-section" style={{ marginTop: 24 }}>
            <div
              style={{
                display: 'flex',
                alignItems: 'baseline',
                justifyContent: 'space-between',
                gap: 12,
              }}
            >
              <h2>{t('shipyardInventory.count.title')}</h2>
              {canWrite && (
                <button type="button" className="btn btn-sm" onClick={openCountCreate}>
                  {t('shipyardInventory.count.create')}
                </button>
              )}
            </div>

            {countNoticeNode}

            {countsError && (
              <div role="alert" className="form-error">
                <div>{countsError}</div>
                <button type="button" className="btn btn-sm" onClick={retryCounts}>
                  {t('common.retry')}
                </button>
              </div>
            )}

            {!countsError && countsLoading && (
              <div style={{ padding: 12, fontSize: 13, opacity: 0.6 }}>
                {t('common.loading')}
              </div>
            )}

            {!countsError && !countsLoading && (
              <>
                <DataTable
                  rowKey="count_id"
                  columns={countColumns}
                  data={counts}
                  onRowClick={openCountDetail}
                  emptyMessage={t('shipyardInventory.count.listEmpty')}
                  exportable={false}
                />
                {counts.length > 0 && counts.length < countsTotal && (
                  <div style={{ marginTop: 8, display: 'flex', justifyContent: 'flex-end' }}>
                    <button type="button" className="btn btn-sm" onClick={loadMoreCounts}>
                      {t('shipyardInventory.count.loadMore')}
                    </button>
                  </div>
                )}
              </>
            )}
          </section>
        </>
      )}

      {detailState && (
        <Modal
          title={t('shipyardInventory.detail.title', {
            ticketNo: detailState.data?.ticket_no || '—',
          })}
          onClose={closeDetail}
          size="lg"
        >
          {noticeNode}
          {detailState.loading && <div>{t('common.loading')}</div>}
          {!detailState.loading && detailState.error && (
            <div role="alert" className="form-error">
              {detailState.error}
            </div>
          )}
          {!detailState.loading && !detailState.error && detailState.data && (
            <>
              {canWrite && MOVEABLE_STATUSES.includes(detailState.data.status) && (
                <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginBottom: 12 }}>
                  <button type="button" className="btn" onClick={() => setSplitOpen(true)}>
                    {t('shipyardInventory.split.action')}
                  </button>
                  <button type="button" className="btn" onClick={() => setMoveOpen(true)}>
                    {t('shipyardInventory.move.action')}
                  </button>
                </div>
              )}

              <div className="detail-grid detail-grid-2col">
                <span className="detail-label">{t('shipyardInventory.detail.fields.ticketNo')}</span>
                <span className="mono">{detailState.data.ticket_no ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.shipNo')}</span>
                <span className="mono">{detailState.data.ship_no ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.engineeringNo')}</span>
                <span className="mono">{detailState.data.engineering_no ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.drawingNo')}</span>
                <span className="mono">{detailState.data.production_drawing_no ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.manufacturer')}</span>
                <span>{detailState.data.manufacturer_name ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.materialCode')}</span>
                <span className="mono">{detailState.data.material_code ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.itemName')}</span>
                <span>{detailState.data.item_name ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.itemSpec')}</span>
                <span>{detailState.data.item_spec ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.batchNos')}</span>
                <span>{joinList(detailState.data.batch_nos)}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.status')}</span>
                <span className="mono">{detailState.data.status ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.zone')}</span>
                <span>{detailState.data.location_path || zonePath(detailState.data)}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.bin')}</span>
                <span className="mono">{detailState.data.bin_code ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.declaredQuantity')}</span>
                <span>{detailState.data.declared_quantity ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.receivedQuantity')}</span>
                <span>{detailState.data.received_quantity ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.onHandQuantity')}</span>
                <span>{detailState.data.on_hand_quantity ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.shortageQuantity')}</span>
                <span>{detailState.data.shortage_quantity ?? '—'}</span>
                <span className="detail-label">{t('shipyardInventory.detail.fields.createdAt')}</span>
                <span className="mono">{formatDateTime(detailState.data.created_at)}</span>
              </div>

              <h3 style={{ marginTop: 20 }}>{t('shipyardInventory.detail.palletTitle')}</h3>
              <DataTable
                rowKey="pallet_id"
                columns={palletColumns}
                data={detailState.data.pallets || []}
                emptyMessage={t('shipyardInventory.detail.emptyPallets')}
              />

              <h3 style={{ marginTop: 20 }}>{t('shipyardInventory.move.historyTitle')}</h3>
              {(!movesState || movesState.loading) && <div>{t('common.loading')}</div>}
              {movesState?.error && (
                <div role="alert" className="form-error">
                  {movesState.error}
                </div>
              )}
              {movesState && !movesState.loading && !movesState.error && (
                <DataTable
                  rowKey="move_id"
                  columns={moveColumns}
                  data={movesState.moves}
                  emptyMessage={t('shipyardInventory.move.emptyHistory')}
                />
              )}
            </>
          )}
        </Modal>
      )}

      {moveOpen && detailState?.data && (
        <TicketMoveModal
          warehouseId={warehouseId}
          ticket={detailState.data}
          onClose={() => setMoveOpen(false)}
          onMoved={handleMoved}
        />
      )}

      {splitOpen && detailState?.data && (
        <TicketSplitModal
          ticket={detailState.data}
          onClose={() => setSplitOpen(false)}
          onSplit={handleSplit}
        />
      )}

      {quarantineTarget && (
        <QuarantineReleaseModal
          warehouseId={warehouseId}
          ticket={quarantineTarget.ticket}
          decision={quarantineTarget.decision}
          onClose={closeQuarantine}
          onReleased={handleQuarantineReleased}
        />
      )}

      {batchMoveOpen && batchTickets.length > 0 && (
        <TicketBatchMoveModal
          warehouseId={warehouseId}
          tickets={batchTickets}
          onClose={() => setBatchMoveOpen(false)}
          onDone={handleBatchDone}
        />
      )}

      {countCreateOpen && (
        <ShipyardCountCreateModal
          warehouseId={warehouseId}
          zones={zones}
          onClose={() => setCountCreateOpen(false)}
          onCreated={handleCountCreated}
          onEmpty={handleCountEmpty}
        />
      )}

      {countDetail && countDetail.warehouseId === warehouseId && (
        <ShipyardCountDetailModal
          countId={countDetail.countId}
          warehouseId={warehouseId}
          canWrite={canWrite}
          onClose={() => setCountDetail(null)}
          onChanged={handleCountChanged}
        />
      )}
    </div>
  );
}
