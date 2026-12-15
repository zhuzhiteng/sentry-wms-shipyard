import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import ManualOutboundManifestModal from '../components/ManualOutboundManifestModal.jsx';
import Modal from '../components/Modal.jsx';
import OutboundReversalResolveModal from '../components/OutboundReversalResolveModal.jsx';
import OutboundReverseModal from '../components/OutboundReverseModal.jsx';
import PageHeader from '../components/PageHeader.jsx';
import { useAuth } from '../auth.jsx';
import { useWarehouse } from '../warehouse.jsx';

const OUTBOUND_WRITE_ROLES = ['ADMIN', 'SHIPYARD_MANAGER'];

// A reversal ticket is only listed by the backend, which owns the state
// machine; these maps only pick the local label and badge colour.
const REVERSAL_STATUS_KEY = {
  ACTIVE: 'shipyardOutbound.reverse.list.statuses.ACTIVE',
  RESTOCKED: 'shipyardOutbound.reverse.list.statuses.RESTOCKED',
  RETURNED: 'shipyardOutbound.reverse.list.statuses.RETURNED',
};

const REVERSAL_STATUS_TAG = {
  ACTIVE: 'tag-warning',
  RESTOCKED: 'tag-success',
  RETURNED: 'tag-gray',
};

// 7 days is the operator reminder threshold (D-07); the backend reports the
// elapsed whole days, the UI only highlights them.
const REVERSAL_OVERDUE_DAYS = 7;

const FORMAL_STATUS = {
  PARSED: 'shipyardOutbound.status.PARSED',
  CONFIRMED: 'shipyardOutbound.status.CONFIRMED',
  VOID: 'shipyardOutbound.status.VOID',
  PENDING: 'shipyardOutbound.status.PENDING',
  IN_PROGRESS: 'shipyardOutbound.status.IN_PROGRESS',
  PARTIAL: 'shipyardOutbound.status.PARTIAL',
  OUTBOUND: 'shipyardOutbound.status.OUTBOUND',
  LOADED: 'shipyardOutbound.status.LOADED',
  SHORTAGE: 'shipyardOutbound.status.SHORTAGE',
  READY: 'shipyardOutbound.status.READY',
  ALLOCATED: 'shipyardOutbound.status.ALLOCATED',
  EXCEPTION: 'shipyardOutbound.status.EXCEPTION',
  REVERSED: 'shipyardOutbound.status.REVERSED',
  RETURNED: 'shipyardOutbound.status.RETURNED',
};

// D-36: business times are shown in Beijing time (fixed UTC+8), not in the
// machine's zone. Same approach as the mini program's `formatBeijing`: shift
// the instant and read the UTC parts, because `toLocaleString` with a
// `timeZone` option is not reliable on every runtime.
const BEIJING_OFFSET_MS = 8 * 60 * 60 * 1000;

function formatTime(value) {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  const shifted = new Date(parsed.getTime() + BEIJING_OFFSET_MS);
  const pad = (number) => String(number).padStart(2, '0');
  const date = `${shifted.getUTCFullYear()}-${pad(shifted.getUTCMonth() + 1)}-${pad(shifted.getUTCDate())}`;
  return `${date} ${pad(shifted.getUTCHours())}:${pad(shifted.getUTCMinutes())}`;
}

function palletPhotos(task) {
  return (task.pallets || []).filter((pallet) => pallet.photo_id);
}

// D-36: a handover may be recorded more than once, so the detail shows the
// newest receipt in the header and keeps every record in the table below.
// The backend already orders them newest-first; sorting again keeps the UI
// right for any caller and costs nothing for the handful of rows involved.
function handoverRecords(detail) {
  return [...(detail?.handovers || [])].sort(
    (left, right) => (
      (Date.parse(right.received_at) || 0) - (Date.parse(left.received_at) || 0)
    ),
  );
}

async function requireJson(response, fallback) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.message || data.error || fallback);
  }
  return data;
}

// Map the void endpoint's status codes to local copy. The backend's raw
// message is deliberately never read or rendered.
function voidErrorMessage(status, t) {
  if (status === 409) return t('shipyardOutbound.void.errors.stateConflict');
  if (status === 404) return t('shipyardOutbound.void.errors.notFound');
  if (status === 403) return t('shipyardOutbound.void.errors.forbidden');
  return t('shipyardOutbound.void.errors.generic');
}

// Map the unload endpoint's status/code pair to local copy. The backend merges
// its details into the body, so a 409 also carries the current order status:
// after a successful undo the order is back to OUTBOUND, which is how "already
// undone" is told apart from "not loaded at all".
function unloadErrorMessage(status, body, t) {
  if (status === 409) {
    if (body?.error === 'outbound_order_not_loaded' && body.status === 'OUTBOUND') {
      return t('shipyardOutbound.unload.errors.alreadyUnloaded');
    }
    return t('shipyardOutbound.unload.errors.notLoaded');
  }
  if (status === 404) return t('shipyardOutbound.unload.errors.notFound');
  if (status === 403) return t('shipyardOutbound.unload.errors.forbidden');
  return t('shipyardOutbound.unload.errors.generic');
}

// The admin panel has no shared idempotency helper, so the return dialog owns
// one: a retried request must carry the same key or it could create a second
// return row. `crypto.randomUUID` is preferred; the timestamp fallback keeps
// older runtimes (and jsdom test setups without randomUUID) working.
function newReturnIdempotencyKey() {
  const cryptoApi = typeof globalThis !== 'undefined' ? globalThis.crypto : null;
  if (cryptoApi && typeof cryptoApi.randomUUID === 'function') {
    return cryptoApi.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

// Map the return endpoint's status/code pair to local copy. The raw backend
// message is never read. The three 409s are distinct situations: the order is
// no longer LOADED, this ticket was already returned, or the ticket itself is
// not OUTBOUND any more.
function returnErrorMessage(status, body, t) {
  if (status === 409) {
    if (body?.error === 'outbound_order_state_conflict') {
      return t('shipyardOutbound.return.errors.notLoaded');
    }
    if (body?.error === 'outbound_return_exists') {
      return t('shipyardOutbound.return.errors.alreadyReturned');
    }
    if (body?.error === 'outbound_state_conflict') {
      return t('shipyardOutbound.return.errors.ticketState');
    }
    return t('shipyardOutbound.return.errors.generic');
  }
  if (status === 404) {
    if (body?.error === 'ticket_not_found') {
      return t('shipyardOutbound.return.errors.ticketNotFound');
    }
    return t('shipyardOutbound.return.errors.orderNotFound');
  }
  if (status === 403) return t('shipyardOutbound.return.errors.forbidden');
  if (status === 400) return t('shipyardOutbound.return.errors.invalid');
  return t('shipyardOutbound.return.errors.generic');
}

async function loadFormalWorkspace(warehouseId, t) {
  const responses = await Promise.all([
    api.get(`/shipyard/outbound/formal-manifests?warehouse_id=${warehouseId}`),
    api.get(`/shipyard/outbound/orders?warehouse_id=${warehouseId}`),
  ]);
  const [manifestData, orderData] = await Promise.all([
    requireJson(responses[0], t('shipyardOutbound.errors.loadManifests')),
    requireJson(responses[1], t('shipyardOutbound.errors.loadOrders')),
  ]);
  return {
    formalManifests: manifestData.manifests || [],
    formalOrders: orderData.orders || [],
  };
}

function Status({ value }) {
  const { t } = useTranslation();
  const labelKey = FORMAL_STATUS[value];
  return (
    <span className={`shipyard-status shipyard-status-${String(value).toLowerCase()}`}>
      {labelKey ? t(labelKey) : value || '—'}
    </span>
  );
}

export default function ShipyardOutbound() {
  const { t } = useTranslation();
  const { warehouseId } = useWarehouse();
  const auth = useAuth();
  const canWrite = OUTBOUND_WRITE_ROLES.includes(auth?.user?.role);
  const formalFileRef = useRef(null);
  const formalPreviewRef = useRef(null);
  const formalOrderRef = useRef(null);
  const [formalManifests, setFormalManifests] = useState([]);
  const [formalOrders, setFormalOrders] = useState([]);
  const [selectedFormal, setSelectedFormal] = useState(null);
  const [selectedFormalOrder, setSelectedFormalOrder] = useState(null);
  const [selectedFormalFile, setSelectedFormalFile] = useState(null);
  const [formalDragging, setFormalDragging] = useState(false);
  const [factoryShipmentNo, setFactoryShipmentNo] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState(null);
  const [voidManifest, setVoidManifest] = useState(null);
  const [voidReason, setVoidReason] = useState('');
  const [voidError, setVoidError] = useState('');
  // Dedicated to the void request: the shared `busy` is cleared by every
  // other request's finally block, which would otherwise re-enable the
  // buttons (and swallow a second click) while a void is still in flight.
  const [voidBusy, setVoidBusy] = useState(false);
  // Undo-loading dialog. It carries the warehouse and the exact order detail it
  // was opened on, so switching warehouse, opening another order or dropping
  // the detail closes it by derivation (the page always replaces the detail
  // object on refresh). `openUnload` starts a clean draft, so a dialog closed
  // that way can never show the previous attempt's reason or error again.
  const [unloadTarget, setUnloadTarget] = useState(null);
  const [unloadReason, setUnloadReason] = useState('');
  const [unloadError, setUnloadError] = useState('');
  const [unloadBusy, setUnloadBusy] = useState(false);
  // Return-to-stock dialog (D-27). Same derivation rules as the unload dialog
  // (warehouse + the exact order detail it was opened on), plus the
  // idempotency key: generated once when the dialog opens, reused by every
  // retry of that attempt, replaced only after a success.
  const [returnTarget, setReturnTarget] = useState(null);
  const [returnTicketId, setReturnTicketId] = useState('');
  const [returnReason, setReturnReason] = useState('');
  const [returnError, setReturnError] = useState('');
  const [returnBusy, setReturnBusy] = useState(false);
  const [returnKey, setReturnKey] = useState('');
  const [photoTask, setPhotoTask] = useState(null);
  const [handoverPhoto, setHandoverPhoto] = useState(null);
  const [failedPhotoIds, setFailedPhotoIds] = useState({});
  const [manualOpen, setManualOpen] = useState(false);
  // Parent manifest detail when the manual dialog is opened as 「生成变更单」;
  // null means a plain manual manifest. Also the only local memory of a child's
  // change reason (the detail contract carries it on the parent's child list,
  // not on the child's own parent pointer).
  const [manualSource, setManualSource] = useState(null);
  const [changeReasons, setChangeReasons] = useState({});
  // Both dialogs carry the warehouse they were opened in: switching warehouse
  // invalidates them by derivation instead of an effect that clears state.
  const [reverseTarget, setReverseTarget] = useState(null);
  const [resolveTarget, setResolveTarget] = useState(null);
  // One entry per request key. A result is only rendered while its key still
  // matches the warehouse/limit/refresh counter that produced it, so stale
  // responses (and the previous warehouse's rows) can never show through.
  const [reversalsData, setReversalsData] = useState(null);
  const [reversalsLimit, setReversalsLimit] = useState(50);
  const [reversalsNonce, setReversalsNonce] = useState(0);
  const reversalsKey = `${warehouseId}|${reversalsLimit}|${reversalsNonce}`;
  const reversalsResult = reversalsData?.key === reversalsKey
    ? reversalsData
    : null;
  const reversals = reversalsResult && !reversalsResult.error
    ? reversalsResult
    : null;
  const reversalsError = reversalsResult?.error || '';
  const reversalsLoading = !reversalsResult;

  const selectedFormalOrderId =
    selectedFormalOrder?.order?.outbound_order_id;
  const selectedFormalManifestId =
    selectedFormal?.manifest?.manifest_id;
  const unloadOpen = Boolean(
    unloadTarget
    && unloadTarget.warehouseId === warehouseId
    && unloadTarget.order === selectedFormalOrder,
  );
  // Switching warehouse forgets the dialog and its draft right away, so
  // switching back cannot bring a half-filled reason back on screen (the
  // refresh that replaces the order detail would only close it later).
  if (unloadTarget && unloadTarget.warehouseId !== warehouseId) {
    setUnloadTarget(null);
    setUnloadReason('');
    setUnloadError('');
  }

  const returnOpen = Boolean(
    returnTarget
    && returnTarget.warehouseId === warehouseId
    && returnTarget.order === selectedFormalOrder,
  );
  if (returnTarget && returnTarget.warehouseId !== warehouseId) {
    setReturnTarget(null);
    setReturnTicketId('');
    setReturnReason('');
    setReturnError('');
  }

  // A ticket is returnable only while it is OUTBOUND and this order has not
  // already returned it. Dedupe by ticket: a ticket normally has one task, but
  // the contract does not forbid more than one row for the same ticket.
  const returnableTickets = (() => {
    const seen = new Set();
    return (selectedFormalOrder?.tasks || []).filter((task) => {
      if (task.status !== 'OUTBOUND' || task.returned === true) return false;
      if (!task.ticket_id || seen.has(task.ticket_id)) return false;
      seen.add(task.ticket_id);
      return true;
    });
  })();

  // The newest receipt wins the header line; the table below keeps them all.
  const formalHandovers = handoverRecords(selectedFormalOrder);
  const latestHandover = formalHandovers[0] || null;
  // Signatures belong to the loaded state (they are recorded on site once the
  // truck is loaded), so the section only shows for LOADED orders.
  const showHandovers = selectedFormalOrder?.order?.status === 'LOADED';

  const refreshFormalWorkspace = useCallback(async () => {
    if (!warehouseId) {
      setLoading(false);
      return false;
    }
    setLoading(true);
    try {
      const data = await loadFormalWorkspace(warehouseId, t);
      setFormalManifests(data.formalManifests);
      setFormalOrders(data.formalOrders);
      if (selectedFormalOrderId) {
        const response = await api.get(
          `/shipyard/outbound/orders/${selectedFormalOrderId}`,
        );
        setSelectedFormalOrder(
          await requireJson(response, t('shipyardOutbound.errors.loadTasks')),
        );
      }
      if (selectedFormalManifestId) {
        const response = await api.get(
          `/shipyard/outbound/formal-manifests/${selectedFormalManifestId}`,
        );
        setSelectedFormal(
          await requireJson(response, t('shipyardOutbound.errors.loadManifests')),
        );
      }
      return true;
    } catch (error) {
      setNotice({ type: 'error', message: error.message });
      return false;
    } finally {
      setLoading(false);
    }
  }, [warehouseId, selectedFormalManifestId, selectedFormalOrderId, t]);

  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;
    loadFormalWorkspace(warehouseId, t)
      .then((data) => {
        if (cancelled) return;
        setFormalManifests(data.formalManifests);
        setFormalOrders(data.formalOrders);
      })
      .catch((error) => {
        if (!cancelled) setNotice({ type: 'error', message: error.message });
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [warehouseId, t]);

  // A reversal row always points at an outbound order, so a warehouse without
  // orders cannot have reversals: skip the request instead of asking for an
  // empty page on every mount.
  const hasOutboundOrders = formalOrders.length > 0;

  useEffect(() => {
    if (!warehouseId || !hasOutboundOrders) return undefined;
    let cancelled = false;
    const key = `${warehouseId}|${reversalsLimit}|${reversalsNonce}`;
    api
      .get(
        `/shipyard/outbound/reversals?warehouse_id=${warehouseId}`
          + `&limit=${reversalsLimit}&offset=0`,
      )
      .then(async (response) => {
        if (!response.ok) throw new Error('reversals unavailable');
        const data = await response.json().catch(() => ({}));
        return {
          items: Array.isArray(data.items) ? data.items : [],
          total: Number.isFinite(data.total) ? data.total : 0,
        };
      })
      .then((data) => {
        if (!cancelled) setReversalsData({ key, ...data });
      })
      .catch(() => {
        if (cancelled) return;
        setReversalsData({
          key,
          error: t('shipyardOutbound.reverse.list.loadFailed'),
        });
      });
    return () => {
      cancelled = true;
    };
  }, [warehouseId, hasOutboundOrders, reversalsLimit, reversalsNonce, t]);

  useEffect(() => {
    if (!selectedFormalManifestId) return;
    formalPreviewRef.current?.scrollIntoView?.({
      behavior: 'smooth',
      block: 'start',
    });
  }, [selectedFormalManifestId]);

  useEffect(() => {
    if (!selectedFormalOrderId) return;
    formalOrderRef.current?.scrollIntoView?.({
      behavior: 'smooth',
      block: 'start',
    });
  }, [selectedFormalOrderId]);

  function acceptFormalFile(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.xlsx')) {
      setNotice({
        type: 'error',
        message: t('shipyardOutbound.errors.fileType'),
      });
      return;
    }
    setSelectedFormalFile(file);
    setNotice(null);
  }

  async function uploadFormalManifest() {
    if (!warehouseId || !selectedFormalFile) return;
    setBusy('formal-upload');
    setNotice(null);
    try {
      const form = new FormData();
      form.append('warehouse_id', String(warehouseId));
      form.append('file', selectedFormalFile);
      if (factoryShipmentNo.trim()) {
        form.append('factory_shipment_no', factoryShipmentNo.trim());
      }
      const response = await api.postForm(
        '/shipyard/outbound/formal-manifests/preview',
        form,
      );
      const data = await requireJson(
        response,
        t('shipyardOutbound.errors.previewFailed'),
      );
      setSelectedFormal(data);
      setSelectedFormalOrder(null);
      setSelectedFormalFile(null);
      setFactoryShipmentNo('');
      if (formalFileRef.current) formalFileRef.current.value = '';
      const summary = data.validation?.summary || {};
      setNotice({
        type: summary.shortage_line_count ? 'warning' : 'success',
        message: summary.shortage_line_count
          ? t('shipyardOutbound.formal.uploadSuccessShortage', {
            lines: summary.line_count || 0,
            tasks: summary.task_count || 0,
            shortage: summary.shortage_line_count,
          })
          : t('shipyardOutbound.formal.uploadSuccess', {
            lines: summary.line_count || 0,
            tasks: summary.task_count || 0,
          }),
      });
      await refreshFormalWorkspace();
    } catch (error) {
      setNotice({ type: 'error', message: error.message });
    } finally {
      setBusy('');
    }
  }

  async function openFormalManifest(manifestId) {
    setBusy(`formal-${manifestId}`);
    setSelectedFormalOrder(null);
    try {
      const response = await api.get(
        `/shipyard/outbound/formal-manifests/${manifestId}`,
      );
      setSelectedFormal(
        await requireJson(response, t('shipyardOutbound.errors.loadManifests')),
      );
    } catch (error) {
      setNotice({ type: 'error', message: error.message });
    } finally {
      setBusy('');
    }
  }

  async function confirmFormalManifest() {
    if (!selectedFormal) return;
    if (selectedFormal.validation?.blocking_errors?.length) {
      setNotice({
        type: 'error',
        message: t('shipyardOutbound.errors.blocking'),
      });
      return;
    }
    const manifestId = selectedFormal.manifest.manifest_id;
    setBusy('formal-confirm');
    try {
      const response = await api.post(
        `/shipyard/outbound/formal-manifests/${manifestId}/confirm`,
        {},
      );
      const order = await requireJson(
        response,
        t('shipyardOutbound.errors.confirmFailed'),
      );
      setSelectedFormalOrder(order);
      setNotice({
        type: order.summary?.shortage_line_count ? 'warning' : 'success',
        message: t('shipyardOutbound.formal.confirmSuccess', {
          orderNo: order.order?.outbound_order_no || '',
          tasks: order.summary?.task_count || 0,
        }),
      });
      await refreshFormalWorkspace();
    } catch (error) {
      setNotice({ type: 'error', message: error.message });
    } finally {
      setBusy('');
    }
  }

  async function openFormalOrder(orderId) {
    setBusy(`formal-order-${orderId}`);
    setSelectedFormal(null);
    // Switching the open order drops any reversal dialog aimed at the previous
    // one; a stale task/reversal id would otherwise post against the wrong row.
    setReverseTarget(null);
    setResolveTarget(null);
    try {
      const response = await api.get(`/shipyard/outbound/orders/${orderId}`);
      setSelectedFormalOrder(
        await requireJson(response, t('shipyardOutbound.errors.loadTasks')),
      );
    } catch (error) {
      setNotice({ type: 'error', message: error.message });
    } finally {
      setBusy('');
    }
  }

  function openTaskPhotos(task) {
    setPhotoTask(task);
    setFailedPhotoIds({});
  }

  function closeTaskPhotos() {
    setPhotoTask(null);
    setFailedPhotoIds({});
  }

  function openHandoverPhoto(record) {
    setHandoverPhoto(record);
  }

  function closeHandoverPhoto() {
    setHandoverPhoto(null);
  }

  function markPhotoFailed(photoId) {
    setFailedPhotoIds((current) => (
      current[photoId] ? current : { ...current, [photoId]: true }
    ));
  }

  function openVoid(manifest) {
    setVoidManifest(manifest);
    setVoidReason('');
    setVoidError('');
  }

  function closeVoid() {
    if (voidBusy) return;
    setVoidManifest(null);
    setVoidReason('');
    setVoidError('');
  }

  function openManualManifest() {
    setManualSource(null);
    setManualOpen(true);
  }

  // Only PARSED/CONFIRMED manifests can be derived from (the backend answers
  // 409 for VOID); the button is hidden for VOID and for read-only roles.
  function openChangeManifest() {
    if (!selectedFormal) return;
    setManualSource(selectedFormal);
    setManualOpen(true);
  }

  function openReverse(task) {
    setReverseTarget({ task, warehouseId });
  }

  function openResolve(reversal, action) {
    setResolveTarget({ reversal, action, warehouseId });
  }

  // Both reversal actions land here: the backend already changed the state, so
  // the page only refreshes the order detail and the reversal list, then says
  // what happened. A failed refresh keeps its own error visible instead of
  // claiming success (same rule as the manual manifest flow).
  async function handleReversed(task) {
    setReverseTarget(null);
    setReversalsNonce((current) => current + 1);
    const refreshed = await refreshFormalWorkspace();
    if (!refreshed) return;
    setNotice({
      type: 'success',
      message: t('shipyardOutbound.reverse.success', {
        ticketNo: task.ticket_no || '',
      }),
    });
  }

  async function handleResolved() {
    const action = resolveTarget?.action;
    setResolveTarget(null);
    setReversalsNonce((current) => current + 1);
    const refreshed = await refreshFormalWorkspace();
    if (!refreshed) return;
    setNotice({
      type: 'success',
      message: t(
        action === 'restock'
          ? 'shipyardOutbound.reverse.restock.success'
          : 'shipyardOutbound.reverse.return.success',
      ),
    });
  }

  function retryReversals() {
    setReversalsNonce((current) => current + 1);
  }

  function loadMoreReversals() {
    // The endpoint caps limit at 200; clamp so a long list cannot 400.
    setReversalsLimit((current) => Math.min(current + 50, 200));
  }

  // The 201 payload has the manifest-detail shape, but the existing "confirm"
  // button requires the full detail (with task match data), so reload that
  // endpoint after the list refresh. `refreshFormalWorkspace` reports its own
  // error notice and returns false; keep that failure visible instead of
  // overwriting it with the success notice.
  async function handleManualCreated(payload, changeInfo) {
    const parentNo = manualSource?.manifest?.manifest_no || '';
    const isChange = Boolean(changeInfo) && Boolean(parentNo);
    const manifestId = payload?.manifest?.manifest_id;
    setManualOpen(false);
    setManualSource(null);
    // The child detail only links back to the parent by number, so the reason
    // typed in the dialog is kept locally to render 「基于 … · 原因：…」 right
    // after creation (a reload falls back to the number-only line).
    if (isChange && manifestId && changeInfo?.changeReason) {
      setChangeReasons((current) => ({
        ...current,
        [manifestId]: changeInfo.changeReason,
      }));
    }
    const refreshed = await refreshFormalWorkspace();
    if (!manifestId) {
      setNotice({
        type: 'error',
        message: t('shipyardOutbound.manual.errors.partial'),
      });
      return;
    }
    let detail;
    try {
      const response = await api.get(
        `/shipyard/outbound/formal-manifests/${manifestId}`,
      );
      detail = await requireJson(
        response,
        t('shipyardOutbound.manual.errors.detailLoad'),
      );
      if (!detail?.manifest?.manifest_id || !detail?.validation?.summary) {
        throw new Error('invalid manual manifest detail');
      }
    } catch {
      setNotice({
        type: 'error',
        message: t('shipyardOutbound.manual.errors.detailLoad'),
      });
      return;
    }
    setSelectedFormal(detail);
    if (!refreshed) {
      setNotice({
        type: 'error',
        message: t('shipyardOutbound.manual.errors.partial'),
      });
      return;
    }
    setNotice({
      type: 'success',
      message: isChange
        ? t('shipyardOutbound.change.created', {
          manifestNo: payload?.manifest?.manifest_no || '',
          parentNo,
        })
        : t('shipyardOutbound.manual.success', {
          manifestNo: payload?.manifest?.manifest_no || '',
        }),
    });
  }

  async function submitVoid() {
    if (voidBusy || busy || !voidManifest) return;
    const reason = voidReason.trim();
    if (!reason) {
      setVoidError(t('shipyardOutbound.void.reasonRequired'));
      return;
    }
    if ([...reason].length > 500) {
      setVoidError(t('shipyardOutbound.void.reasonTooLong'));
      return;
    }
    const manifestId = voidManifest.manifest_id;
    const manifestNo = voidManifest.manifest_no || '';
    setVoidBusy(true);
    setVoidError('');
    try {
      const response = await api.post(
        `/shipyard/outbound/formal-manifests/${manifestId}/void`,
        { reason },
      );
      if (!response.ok) {
        // The modal still covers the page, so the failure renders inside it.
        setVoidError(voidErrorMessage(response.status, t));
        return;
      }
      setVoidManifest(null);
      setVoidReason('');
      await refreshFormalWorkspace();
      setNotice({
        type: 'success',
        message: t('shipyardOutbound.void.success', { manifestNo }),
      });
    } catch {
      setVoidError(t('shipyardOutbound.void.errors.generic'));
    } finally {
      setVoidBusy(false);
    }
  }

  function openUnload() {
    if (!selectedFormalOrder || !selectedFormalOrderId) return;
    setUnloadTarget({
      order: selectedFormalOrder,
      orderId: selectedFormalOrderId,
      warehouseId,
    });
    setUnloadReason('');
    setUnloadError('');
  }

  function closeUnload() {
    if (unloadBusy) return;
    setUnloadTarget(null);
    setUnloadReason('');
    setUnloadError('');
  }

  // The backend already voided the loading confirmation, so the page only
  // refreshes the order detail and the order list, then says what happened. A
  // failed refresh keeps its own error visible instead of claiming success.
  async function submitUnload() {
    if (unloadBusy || !unloadOpen) return;
    const reason = unloadReason.trim();
    if (!reason) {
      setUnloadError(t('shipyardOutbound.unload.reasonRequired'));
      return;
    }
    if ([...reason].length > 500) {
      setUnloadError(t('shipyardOutbound.unload.reasonTooLong'));
      return;
    }
    const orderId = unloadTarget.orderId;
    setUnloadBusy(true);
    setUnloadError('');
    try {
      const response = await api.post(
        `/shipyard/outbound/orders/${orderId}/unload`,
        { reason },
      );
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        setUnloadError(unloadErrorMessage(response.status, body, t));
        return;
      }
      setUnloadTarget(null);
      setUnloadReason('');
      const refreshed = await refreshFormalWorkspace();
      if (!refreshed) return;
      setNotice({
        type: 'success',
        message: t('shipyardOutbound.unload.success'),
      });
    } catch {
      setUnloadError(t('shipyardOutbound.unload.errors.generic'));
    } finally {
      setUnloadBusy(false);
    }
  }

  function openReturn() {
    if (!selectedFormalOrder || !selectedFormalOrderId) return;
    setReturnTarget({
      order: selectedFormalOrder,
      orderId: selectedFormalOrderId,
      warehouseId,
    });
    setReturnTicketId('');
    setReturnReason('');
    setReturnError('');
    // One key per opened dialog: retrying the same attempt must reuse it.
    setReturnKey(newReturnIdempotencyKey());
  }

  function closeReturn() {
    if (returnBusy) return;
    setReturnTarget(null);
    setReturnTicketId('');
    setReturnReason('');
    setReturnError('');
  }

  // The backend derives the quantity from the ticket's own OUTBOUND ledger row,
  // so only the ticket, the reason and the idempotency key are sent. A failed
  // attempt keeps the key: pressing submit again is the same attempt.
  async function submitReturn() {
    if (returnBusy || !returnOpen) return;
    if (!returnTicketId) {
      setReturnError(t('shipyardOutbound.return.ticketRequired'));
      return;
    }
    const reason = returnReason.trim();
    if (!reason) {
      setReturnError(t('shipyardOutbound.return.reasonRequired'));
      return;
    }
    if ([...reason].length > 500) {
      setReturnError(t('shipyardOutbound.return.reasonTooLong'));
      return;
    }
    const orderId = returnTarget.orderId;
    setReturnBusy(true);
    setReturnError('');
    try {
      const response = await api.post(
        `/shipyard/outbound/orders/${orderId}/returns`,
        {
          ticket_id: returnTicketId,
          reason,
          idempotency_key: returnKey || newReturnIdempotencyKey(),
        },
      );
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        setReturnError(returnErrorMessage(response.status, body, t));
        return;
      }
      setReturnTarget(null);
      setReturnTicketId('');
      setReturnReason('');
      setReturnKey(newReturnIdempotencyKey());
      const refreshed = await refreshFormalWorkspace();
      if (!refreshed) return;
      setNotice({
        type: 'success',
        message: t('shipyardOutbound.return.success'),
      });
    } catch {
      setReturnError(t('shipyardOutbound.return.errors.generic'));
    } finally {
      setReturnBusy(false);
    }
  }

  if (!warehouseId) {
    return (
      <div>
        <PageHeader title={t('shipyardOutbound.page.title')} />
        <div className="settings-section">{t('shipyardOutbound.page.warehouseRequired')}</div>
      </div>
    );
  }

  return (
    <div className="shipyard-page">
      <PageHeader title={t('shipyardOutbound.page.title')}>
        <button
          className="btn"
          onClick={refreshFormalWorkspace}
          disabled={loading || !!busy}
        >
          {loading
            ? t('shipyardOutbound.page.loading')
            : t('shipyardOutbound.page.refresh')}
        </button>
      </PageHeader>

      {notice && (
        <div
          className={`shipyard-notice shipyard-notice-${notice.type}`}
          role="status"
        >
          <span>{notice.message}</span>
          <button className="btn btn-sm" onClick={() => setNotice(null)}>
            {t('common.close')}
          </button>
        </div>
      )}

      <section className="settings-section">
        <div className="shipyard-section-heading">
          <div>
            <h3>{t('shipyardOutbound.formal.sectionTitle')}</h3>
            <p className="settings-note">
              {t('shipyardOutbound.formal.note')}
            </p>
          </div>
          {canWrite && (
            <button className="btn" onClick={openManualManifest}>
              {t('shipyardOutbound.manual.action')}
            </button>
          )}
        </div>
        <div className="shipyard-actions shipyard-formal-meta">
          <label>
            <span>{t('shipyardOutbound.formal.factoryShipmentNoLabel')}</span>
            <input
              className="input"
              value={factoryShipmentNo}
              onChange={(event) => setFactoryShipmentNo(event.target.value)}
              placeholder={t('shipyardOutbound.formal.factoryShipmentNoPlaceholder')}
            />
          </label>
        </div>
        <div
          className={`shipyard-dropzone${formalDragging ? ' is-dragging' : ''}`}
          onDragEnter={(event) => {
            event.preventDefault();
            setFormalDragging(true);
          }}
          onDragOver={(event) => event.preventDefault()}
          onDragLeave={(event) => {
            event.preventDefault();
            setFormalDragging(false);
          }}
          onDrop={(event) => {
            event.preventDefault();
            setFormalDragging(false);
            acceptFormalFile(event.dataTransfer.files?.[0]);
          }}
        >
          <input
            ref={formalFileRef}
            id="shipyard-formal-outbound-file"
            type="file"
            accept=".xlsx"
            onChange={(event) => acceptFormalFile(event.target.files?.[0])}
          />
          <label htmlFor="shipyard-formal-outbound-file">
            <strong>
              {selectedFormalFile
                ? selectedFormalFile.name
                : t('shipyardOutbound.formal.dropHint')}
            </strong>
            <span>{t('shipyardOutbound.formal.templateHint')}</span>
          </label>
          <button
            className="btn btn-primary"
            onClick={uploadFormalManifest}
            disabled={!selectedFormalFile || busy === 'formal-upload'}
          >
            {busy === 'formal-upload'
              ? t('shipyardOutbound.formal.uploading')
              : t('shipyardOutbound.formal.upload')}
          </button>
        </div>

        <div className="table-wrap shipyard-table-wrap">
          <table>
            <thead>
              <tr>
                <th>{t('shipyardOutbound.formal.columns.importNo')}</th>
                <th>{t('shipyardOutbound.formal.columns.factoryShipmentNo')}</th>
                <th>{t('shipyardOutbound.formal.columns.sourceFile')}</th>
                <th>{t('shipyardOutbound.formal.columns.lineCountQuantity')}</th>
                <th>{t('shipyardOutbound.formal.columns.status')}</th>
                <th>{t('shipyardOutbound.formal.columns.outboundOrder')}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {formalManifests.map((item) => (
                <tr key={item.manifest_id}>
                  <td>
                    {item.manifest_no}
                    {item.parent_manifest_no && (
                      <div className="settings-note">
                        {t('shipyardOutbound.change.listParent', {
                          parentNo: item.parent_manifest_no,
                        })}
                      </div>
                    )}
                    {Number(item.child_count) > 0 && (
                      <div className="settings-note">
                        {t('shipyardOutbound.change.listChildCount', {
                          count: item.child_count,
                        })}
                      </div>
                    )}
                  </td>
                  <td>{item.factory_shipment_no}</td>
                  <td>{item.source_file_name}</td>
                  <td>{item.line_count} / {item.total_quantity}</td>
                  <td>
                    <Status value={item.outbound_order_status || item.status} />
                  </td>
                  <td>{item.outbound_order_no || '—'}</td>
                  <td className="shipyard-actions">
                    <button
                      className="btn btn-sm"
                      onClick={() => openFormalManifest(item.manifest_id)}
                      disabled={busy === `formal-${item.manifest_id}`}
                    >
                      {t('shipyardOutbound.formal.view')}
                    </button>
                    {item.status === 'PARSED' && canWrite && (
                      <button
                        className="btn btn-sm"
                        onClick={() => openVoid(item)}
                        disabled={!!busy}
                      >
                        {t('shipyardOutbound.void.action')}
                      </button>
                    )}
                    {item.outbound_order_id && (
                      <button
                        className="btn btn-sm"
                        onClick={() => openFormalOrder(item.outbound_order_id)}
                      >
                        {t('shipyardOutbound.formal.tasks')}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {!formalManifests.length && (
                <tr>
                  <td colSpan="7" className="empty-state">
                    {t('shipyardOutbound.formal.empty')}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {selectedFormal && (
        <section className="settings-section" ref={formalPreviewRef}>
          <div className="shipyard-section-heading">
            <div>
              <h3>
                {t('shipyardOutbound.preview.title', {
                  manifestNo: selectedFormal.manifest.manifest_no,
                })}
              </h3>
              <p className="settings-note">
                {t('shipyardOutbound.preview.factoryShipmentNo', {
                  shipmentNo: selectedFormal.manifest.factory_shipment_no,
                })}
                {' · '}
                {t('shipyardOutbound.preview.taskCount', {
                  tasks: selectedFormal.validation.summary.task_count,
                })}
                {' · '}
                {t('shipyardOutbound.preview.shortage', {
                  shortage: selectedFormal.validation.summary.total_shortage_quantity,
                })}
              </p>
              {selectedFormal.change?.parent && (
                <p className="settings-note">
                  <span>
                    {changeReasons[selectedFormal.manifest.manifest_id]
                      ? t('shipyardOutbound.change.parentNote', {
                        parentNo: selectedFormal.change.parent.manifest_no,
                        reason: changeReasons[selectedFormal.manifest.manifest_id],
                      })
                      : t('shipyardOutbound.change.parentOnly', {
                        parentNo: selectedFormal.change.parent.manifest_no,
                      })}
                  </span>
                  {' '}
                  <button
                    className="btn btn-sm"
                    onClick={() => openFormalManifest(
                      selectedFormal.change.parent.manifest_id,
                    )}
                  >
                    {t('shipyardOutbound.change.viewParent')}
                  </button>
                </p>
              )}
            </div>
            <div className="shipyard-actions">
              {canWrite
                && ['PARSED', 'CONFIRMED'].includes(selectedFormal.manifest.status) && (
                  <button
                    className="btn"
                    onClick={openChangeManifest}
                    disabled={!!busy}
                  >
                    {t('shipyardOutbound.change.action')}
                  </button>
              )}
              {selectedFormal.manifest.status === 'PARSED' && (
                <button
                  className="btn btn-primary"
                  onClick={confirmFormalManifest}
                  disabled={
                    busy === 'formal-confirm'
                    || !!selectedFormal.validation.blocking_errors?.length
                  }
                >
                  {busy === 'formal-confirm'
                    ? t('shipyardOutbound.preview.confirming')
                    : t('shipyardOutbound.preview.confirm')}
                </button>
              )}
              <a
                className="btn"
                href={`/api/shipyard/outbound/formal-manifests/${selectedFormal.manifest.manifest_id}/file`}
              >
                {t('shipyardOutbound.preview.download')}
              </a>
            </div>
          </div>

          {!!selectedFormal.validation.blocking_errors?.length && (
            <div className="shipyard-warning-list">
              {selectedFormal.validation.blocking_errors.map((error) => (
                <div key={error.code}>
                  <strong>{error.code}</strong> {error.message}
                </div>
              ))}
              <a className="btn btn-sm" href="/shipyard-settings">
                {t('shipyardOutbound.preview.fixBindings')}
              </a>
            </div>
          )}

          <div className="table-wrap shipyard-table-wrap">
            <table>
              <thead>
                <tr>
                  <th>{t('shipyardOutbound.preview.columns.lineNo')}</th>
                  <th>{t('shipyardOutbound.preview.columns.material')}</th>
                  <th>{t('shipyardOutbound.preview.columns.ship')}</th>
                  <th>{t('shipyardOutbound.preview.columns.demand')}</th>
                  <th>{t('shipyardOutbound.preview.columns.allocated')}</th>
                  <th>{t('shipyardOutbound.preview.columns.shortage')}</th>
                  <th>{t('shipyardOutbound.preview.columns.matchedTickets')}</th>
                  <th>{t('shipyardOutbound.preview.columns.area')}</th>
                  <th>{t('shipyardOutbound.preview.columns.status')}</th>
                </tr>
              </thead>
              <tbody>
                {selectedFormal.lines.map((line) => (
                  <tr key={line.line_id}>
                    <td>{line.source_row_no}</td>
                    <td>
                      <strong>{line.material_code}</strong>
                      <div>{line.item_name}</div>
                      <div className="settings-note">
                        {line.item_spec || '—'}
                      </div>
                    </td>
                    <td>
                      {line.ship_no}
                      <div className="settings-note">
                        {line.production_drawing_no}
                      </div>
                    </td>
                    <td>{line.demand_quantity} {line.unit}</td>
                    <td>{line.allocated_quantity}</td>
                    <td
                      className={
                        Number(line.shortage_quantity) > 0
                          ? 'shipyard-error-text'
                          : ''
                      }
                    >
                      {line.shortage_quantity}
                    </td>
                    <td>
                      {line.tasks.length
                        ? line.tasks.map((task) => (
                          <div key={task.ticket_id}>
                            {task.ticket_no} · {task.available_quantity}
                          </div>
                        ))
                        : '—'}
                    </td>
                    <td>
                      {line.tasks.length
                        ? line.tasks.map((task) => (
                          <div key={task.ticket_id}>
                            {task.location_path_snapshot}
                            <div className="settings-note">
                              {task.tag_suffixes.join(t('shipyardOutbound.listSeparator'))}
                            </div>
                          </div>
                        ))
                        : '—'}
                    </td>
                    <td><Status value={line.match_status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!!selectedFormal.change?.children?.length && (
            <div style={{ marginTop: 16 }}>
              <h4>{t('shipyardOutbound.change.childrenTitle')}</h4>
              <div className="table-wrap shipyard-table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>{t('shipyardOutbound.formal.columns.importNo')}</th>
                      <th>{t('shipyardOutbound.change.childrenTime')}</th>
                      <th>{t('shipyardOutbound.change.childrenReason')}</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {selectedFormal.change.children.map((child) => (
                      <tr key={child.manifest_id}>
                        <td>{child.manifest_no}</td>
                        <td>{formatTime(child.created_at)}</td>
                        <td>{child.change_reason}</td>
                        <td>
                          <button
                            className="btn btn-sm"
                            onClick={() => openFormalManifest(child.manifest_id)}
                            disabled={!!busy}
                          >
                            {t('shipyardOutbound.change.openChild')}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      )}

      <section className="settings-section">
        <div className="shipyard-section-heading">
          <div>
            <h3>{t('shipyardOutbound.orders.sectionTitle')}</h3>
            <p className="settings-note">
              {t('shipyardOutbound.orders.note')}
            </p>
          </div>
        </div>
        <div className="table-wrap shipyard-table-wrap">
          <table>
            <thead>
              <tr>
                <th>{t('shipyardOutbound.orders.columns.orderNo')}</th>
                <th>{t('shipyardOutbound.orders.columns.factoryShipmentNo')}</th>
                <th>{t('shipyardOutbound.orders.columns.lineCount')}</th>
                <th>{t('shipyardOutbound.orders.columns.ticketTasks')}</th>
                <th>{t('shipyardOutbound.orders.columns.pending')}</th>
                <th>{t('shipyardOutbound.orders.columns.requiredFulfilled')}</th>
                <th>{t('shipyardOutbound.orders.columns.status')}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {formalOrders.map((item) => (
                <tr key={item.outbound_order_id}>
                  <td>{item.outbound_order_no}</td>
                  <td>{item.factory_shipment_no}</td>
                  <td>{item.line_count}</td>
                  <td>{item.task_count}</td>
                  <td>{item.pending_task_count}</td>
                  <td>
                    {item.total_required_quantity}
                    {' / '}
                    {item.total_fulfilled_quantity}
                  </td>
                  <td><Status value={item.status} /></td>
                  <td>
                    <button
                      className="btn btn-sm"
                      onClick={() => openFormalOrder(item.outbound_order_id)}
                      disabled={
                        busy === `formal-order-${item.outbound_order_id}`
                      }
                    >
                      {t('shipyardOutbound.orders.view')}
                    </button>
                  </td>
                </tr>
              ))}
              {!formalOrders.length && (
                <tr>
                  <td colSpan="8" className="empty-state">
                    {t('shipyardOutbound.orders.empty')}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {hasOutboundOrders && (
        <section className="settings-section">
          <div className="shipyard-section-heading">
            <div>
              <h3>{t('shipyardOutbound.reverse.list.title')}</h3>
              <p className="settings-note">
                {t('shipyardOutbound.reverse.list.note')}
              </p>
            </div>
          </div>
          {reversalsError ? (
            <div className="shipyard-error-text">
              <span>{reversalsError}</span>
              <button className="btn btn-sm" onClick={retryReversals}>
                {t('shipyardOutbound.reverse.list.retry')}
              </button>
            </div>
          ) : (
            <div className="table-wrap shipyard-table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>
                      {t('shipyardOutbound.reverse.list.columns.createdAt')}
                    </th>
                    <th>{t('shipyardOutbound.reverse.list.columns.status')}</th>
                    <th>{t('shipyardOutbound.reverse.list.columns.ticketNo')}</th>
                    <th>{t('shipyardOutbound.reverse.list.columns.orderNo')}</th>
                    <th>{t('shipyardOutbound.reverse.list.columns.reason')}</th>
                    <th>
                      {t('shipyardOutbound.reverse.list.columns.reversedBy')}
                    </th>
                    <th>
                      {t('shipyardOutbound.reverse.list.columns.pendingDays')}
                    </th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {(reversals?.items || []).map((item) => {
                    const overdue = item.status === 'ACTIVE'
                      && Number(item.pending_days) > REVERSAL_OVERDUE_DAYS;
                    const days = item.pending_days;
                    return (
                      <tr key={item.reversal_id}>
                        <td>{formatTime(item.created_at)}</td>
                        <td>
                          <span
                            className={`tag ${
                              REVERSAL_STATUS_TAG[item.status] || 'tag-gray'
                            }`}
                          >
                            {REVERSAL_STATUS_KEY[item.status]
                              ? t(REVERSAL_STATUS_KEY[item.status])
                              : item.status}
                          </span>
                        </td>
                        <td>{item.ticket_no || '—'}</td>
                        <td>{item.outbound_order_no || '—'}</td>
                        <td>{item.reason}</td>
                        <td>{item.reversed_by || '—'}</td>
                        <td>
                          {days === null || days === undefined
                            ? '—'
                            : (
                              <span className={overdue ? 'tag tag-danger' : undefined}>
                                {t('shipyardOutbound.reverse.list.days', { days })}
                              </span>
                            )}
                        </td>
                        <td>
                          {canWrite && item.status === 'ACTIVE' && (
                            <>
                              <button
                                className="btn btn-sm"
                                onClick={() => openResolve(item, 'restock')}
                              >
                                {t('shipyardOutbound.reverse.restock.action')}
                              </button>
                              {' '}
                              <button
                                className="btn btn-sm"
                                onClick={() => openResolve(item, 'return')}
                              >
                                {t('shipyardOutbound.reverse.return.action')}
                              </button>
                            </>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                  {!(reversals?.items || []).length && (
                    <tr>
                      <td colSpan="8" className="empty-state">
                        {reversalsLoading
                          ? t('shipyardOutbound.reverse.list.loading')
                          : t('shipyardOutbound.reverse.list.empty')}
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          )}
          {reversals && reversals.items.length < reversals.total && (
            <button
              className="btn btn-sm"
              onClick={loadMoreReversals}
              disabled={reversalsLoading || reversalsLimit >= 200}
            >
              {t('shipyardOutbound.reverse.list.loadMore', {
                shown: reversals.items.length,
                total: reversals.total,
              })}
            </button>
          )}
        </section>
      )}

      {selectedFormalOrder && (
        <section className="settings-section" ref={formalOrderRef}>
          <div className="shipyard-section-heading">
            <div>
              <h3>
                {t('shipyardOutbound.detail.title', {
                  orderNo: selectedFormalOrder.order.outbound_order_no,
                })}
              </h3>
              <p className="settings-note">
                {selectedFormalOrder.order.factory_shipment_no}
                {' · '}
                {t('shipyardOutbound.detail.pendingTickets', {
                  count: selectedFormalOrder.summary.pending_task_count,
                })}
                {' · '}
                {t('shipyardOutbound.detail.outboundTickets', {
                  count: selectedFormalOrder.summary.outbound_task_count,
                })}
                {' · '}
                <Status value={selectedFormalOrder.order.status} />
                {showHandovers && (
                  <>
                    {' · '}
                    {latestHandover
                      ? t('shipyardOutbound.handover.summary', {
                        receivedBy: latestHandover.received_by,
                        receivedAt: formatTime(latestHandover.received_at),
                      })
                      : t('shipyardOutbound.handover.none')}
                  </>
                )}
              </p>
            </div>
            {canWrite && selectedFormalOrder.order.status === 'LOADED' && (
              <div className="shipyard-actions">
                <button className="btn btn-sm" onClick={openUnload}>
                  {t('shipyardOutbound.unload.action')}
                </button>
                <button className="btn btn-sm" onClick={openReturn}>
                  {t('shipyardOutbound.return.action')}
                </button>
              </div>
            )}
          </div>
          <div className="table-wrap shipyard-table-wrap">
            <table>
              <thead>
                <tr>
                  <th>{t('shipyardOutbound.detail.columns.lineNo')}</th>
                  <th>{t('shipyardOutbound.detail.columns.material')}</th>
                  <th>{t('shipyardOutbound.detail.columns.ticketArea')}</th>
                  <th>{t('shipyardOutbound.detail.columns.ticketQuantity')}</th>
                  <th>{t('shipyardOutbound.detail.columns.tagSuffix')}</th>
                  <th>{t('shipyardOutbound.photos.column')}</th>
                  <th>{t('shipyardOutbound.detail.columns.outboundByTime')}</th>
                  <th>{t('shipyardOutbound.detail.columns.status')}</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {selectedFormalOrder.tasks.map((task) => (
                  <tr key={task.task_id}>
                    <td>{task.source_row_no}</td>
                    <td>
                      <strong>{task.material_code}</strong>
                      <div>{task.item_name}</div>
                      <div className="settings-note">
                        {task.item_spec || '—'}
                      </div>
                    </td>
                    <td>
                      {task.ticket_no}
                      <div className="settings-note">
                        {task.location_path_snapshot}
                      </div>
                    </td>
                    <td>{task.planned_quantity}</td>
                    <td>
                      {task.expected_tag_suffixes.join(
                        t('shipyardOutbound.listSeparator'),
                      )}
                    </td>
                    <td>
                      {palletPhotos(task).length ? (
                        <button
                          className="btn btn-sm"
                          onClick={() => openTaskPhotos(task)}
                        >
                          {t('shipyardOutbound.photos.view', {
                            photos: palletPhotos(task).length,
                          })}
                        </button>
                      ) : (
                        <span>{t('shipyardOutbound.photos.none')}</span>
                      )}
                    </td>
                    <td>
                      {task.confirmation
                        ? `${task.confirmation.outbound_by} · ${formatTime(task.confirmation.outbound_at)}`
                        : '—'}
                    </td>
                    <td>
                      <Status value={task.status} />
                      {task.returned && task.status !== 'RETURNED' && (
                        <div className="settings-note">
                          {t('shipyardOutbound.return.returned')}
                        </div>
                      )}
                    </td>
                    <td>
                      {canWrite && task.status === 'OUTBOUND' && (
                        <button
                          className="btn btn-sm"
                          onClick={() => openReverse(task)}
                        >
                          {t('shipyardOutbound.reverse.action')}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
                {!selectedFormalOrder.tasks.length && (
                  <tr>
                    <td colSpan="9" className="empty-state">
                      {t('shipyardOutbound.detail.empty')}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          {!!selectedFormalOrder.returns?.length && (
            <div style={{ marginTop: 16 }}>
              <h4>{t('shipyardOutbound.return.recordsTitle')}</h4>
              <div className="table-wrap shipyard-table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>{t('shipyardOutbound.return.columns.ticketNo')}</th>
                      <th>{t('shipyardOutbound.return.columns.quantity')}</th>
                      <th>{t('shipyardOutbound.return.columns.reason')}</th>
                      <th>{t('shipyardOutbound.return.columns.returnedBy')}</th>
                      <th>{t('shipyardOutbound.return.columns.createdAt')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selectedFormalOrder.returns.map((record) => (
                      <tr key={record.return_id}>
                        <td>{record.ticket_no}</td>
                        <td>{record.quantity}</td>
                        <td>{record.reason}</td>
                        <td>{record.returned_by}</td>
                        <td>{formatTime(record.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          {showHandovers && (
            <div style={{ marginTop: 16 }}>
              <h4>{t('shipyardOutbound.handover.recordsTitle')}</h4>
              <p className="settings-note">
                {t('shipyardOutbound.handover.readOnlyNote')}
              </p>
              {!!formalHandovers.length && (
                <div className="table-wrap shipyard-table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>{t('shipyardOutbound.handover.columns.receivedBy')}</th>
                        <th>{t('shipyardOutbound.handover.columns.receivedAt')}</th>
                        <th>{t('shipyardOutbound.handover.columns.note')}</th>
                        <th>{t('shipyardOutbound.handover.columns.photo')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {formalHandovers.map((record) => (
                        <tr key={record.handover_id}>
                          <td>{record.received_by}</td>
                          <td>{formatTime(record.received_at)}</td>
                          <td>{record.note || '—'}</td>
                          <td>
                            {record.photo ? (
                              <button
                                className="btn btn-sm"
                                onClick={() => openHandoverPhoto(record)}
                              >
                                {t('shipyardOutbound.handover.photoView')}
                              </button>
                            ) : '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {photoTask && (
        <Modal
          title={t('shipyardOutbound.photos.title')}
          onClose={closeTaskPhotos}
          footer={(
            <button className="btn" onClick={closeTaskPhotos}>
              {t('common.close')}
            </button>
          )}
        >
          <p className="settings-note">
            {t('shipyardOutbound.photos.note', {
              ticketNo: photoTask.ticket_no || '',
            })}
          </p>
          <div className="shipyard-photo-grid">
            {palletPhotos(photoTask).map((pallet) => (
              <figure
                className="shipyard-photo"
                key={pallet.pallet_id || pallet.photo_id}
              >
                {failedPhotoIds[pallet.photo_id] ? (
                  <div className="shipyard-photo-fallback">
                    {t('shipyardOutbound.photos.loadFailed')}
                  </div>
                ) : (
                  <img
                    src={`/api/shipyard/outbound/photos/${encodeURIComponent(pallet.photo_id)}`}
                    alt={`${t('shipyardOutbound.photos.title')} ${pallet.tag_suffix || '—'}`}
                    loading="lazy"
                    onError={() => markPhotoFailed(pallet.photo_id)}
                  />
                )}
                <figcaption className="shipyard-photo-meta">
                  <strong>{pallet.tag_suffix || '—'}</strong>
                  <div>
                    <span>{t('shipyardOutbound.photos.batchNo')}</span>
                    {' '}
                    {pallet.batch_no || '—'}
                  </div>
                  <div>
                    <span>{t('shipyardOutbound.photos.photoAt')}</span>
                    {' '}
                    {formatTime(pallet.photo_created_at)}
                  </div>
                </figcaption>
              </figure>
            ))}
          </div>
        </Modal>
      )}

      {handoverPhoto && (
        <Modal
          title={t('shipyardOutbound.handover.photoTitle')}
          onClose={closeHandoverPhoto}
          footer={(
            <button className="btn" onClick={closeHandoverPhoto}>
              {t('common.close')}
            </button>
          )}
        >
          <p className="settings-note">
            {t('shipyardOutbound.handover.photoNote', {
              receivedBy: handoverPhoto.received_by || '—',
            })}
          </p>
          <div className="shipyard-photo-grid">
            <figure className="shipyard-photo">
              {failedPhotoIds[handoverPhoto.photo.photo_id] ? (
                <div className="shipyard-photo-fallback">
                  {t('shipyardOutbound.photos.loadFailed')}
                </div>
              ) : (
                <img
                  src={`/api/shipyard/outbound/photos/${encodeURIComponent(handoverPhoto.photo.photo_id)}`}
                  alt={t('shipyardOutbound.handover.photoTitle')}
                  onError={() => markPhotoFailed(handoverPhoto.photo.photo_id)}
                />
              )}
              <figcaption className="shipyard-photo-meta">
                <div>
                  <span>{t('shipyardOutbound.handover.photoAt')}</span>
                  {' '}
                  {formatTime(handoverPhoto.photo.created_at)}
                </div>
              </figcaption>
            </figure>
          </div>
        </Modal>
      )}

      {voidManifest && (
        <Modal
          title={t('shipyardOutbound.void.title')}
          onClose={voidBusy ? undefined : closeVoid}
          footer={(
            <>
              <button
                className="btn"
                onClick={closeVoid}
                disabled={voidBusy}
              >
                {t('common.cancel')}
              </button>
              <button
                className="btn btn-primary"
                onClick={submitVoid}
                disabled={voidBusy}
              >
                {voidBusy
                  ? t('shipyardOutbound.void.submitting')
                  : t('shipyardOutbound.void.submit')}
              </button>
            </>
          )}
        >
          <p className="settings-note">{t('shipyardOutbound.void.note')}</p>
          <label>
            <span>{t('shipyardOutbound.void.reason')}</span>
            <textarea
              className="input"
              value={voidReason}
              onChange={(event) => {
                setVoidReason(event.target.value);
                setVoidError('');
              }}
              placeholder={t('shipyardOutbound.void.reasonPlaceholder')}
              aria-label={t('shipyardOutbound.void.reason')}
            />
          </label>
          {voidError && <div className="shipyard-error-text">{voidError}</div>}
        </Modal>
      )}

      {unloadOpen && (
        <Modal
          title={t('shipyardOutbound.unload.title')}
          onClose={unloadBusy ? undefined : closeUnload}
          footer={(
            <>
              <button
                className="btn"
                onClick={closeUnload}
                disabled={unloadBusy}
              >
                {t('common.cancel')}
              </button>
              <button
                className="btn btn-primary"
                onClick={submitUnload}
                disabled={unloadBusy}
              >
                {unloadBusy
                  ? t('shipyardOutbound.unload.submitting')
                  : t('shipyardOutbound.unload.submit')}
              </button>
            </>
          )}
        >
          <p className="settings-note">{t('shipyardOutbound.unload.note')}</p>
          <div className="settings-note">
            <div>
              {t('shipyardOutbound.unload.orderNo')}
              {' '}
              {selectedFormalOrder?.order?.outbound_order_no || '—'}
            </div>
            <div>
              {t('shipyardOutbound.unload.loadedBy')}
              {' '}
              {selectedFormalOrder?.order?.loading?.loaded_by || '—'}
            </div>
            <div>
              {t('shipyardOutbound.unload.loadedAt')}
              {' '}
              {formatTime(selectedFormalOrder?.order?.loading?.loaded_at)}
            </div>
            {selectedFormalOrder?.order?.loading?.notes && (
              <div>
                {t('shipyardOutbound.unload.notes')}
                {' '}
                {selectedFormalOrder.order.loading.notes}
              </div>
            )}
          </div>
          <label>
            <span>{t('shipyardOutbound.unload.reason')}</span>
            <textarea
              className="input"
              value={unloadReason}
              onChange={(event) => {
                setUnloadReason(event.target.value);
                setUnloadError('');
              }}
              placeholder={t('shipyardOutbound.unload.reasonPlaceholder')}
              aria-label={t('shipyardOutbound.unload.reason')}
            />
          </label>
          {unloadError && <div className="shipyard-error-text">{unloadError}</div>}
        </Modal>
      )}

      {returnOpen && (
        <Modal
          title={t('shipyardOutbound.return.title')}
          onClose={returnBusy ? undefined : closeReturn}
          footer={(
            <>
              <button
                className="btn"
                onClick={closeReturn}
                disabled={returnBusy}
              >
                {t('common.cancel')}
              </button>
              <button
                className="btn btn-primary"
                onClick={submitReturn}
                disabled={returnBusy || !returnableTickets.length}
              >
                {returnBusy
                  ? t('shipyardOutbound.return.submitting')
                  : t('shipyardOutbound.return.submit')}
              </button>
            </>
          )}
        >
          <p className="settings-note">{t('shipyardOutbound.return.note')}</p>
          <div className="settings-note">
            <div>
              {t('shipyardOutbound.unload.orderNo')}
              {' '}
              {selectedFormalOrder?.order?.outbound_order_no || '—'}
            </div>
          </div>
          <label>
            <span>{t('shipyardOutbound.return.ticket')}</span>
            <select
              className="form-input"
              value={returnTicketId}
              onChange={(event) => {
                setReturnTicketId(event.target.value);
                setReturnError('');
              }}
              aria-label={t('shipyardOutbound.return.ticket')}
            >
              <option value="">{t('shipyardOutbound.return.ticketPlaceholder')}</option>
              {returnableTickets.map((task) => (
                <option key={task.ticket_id} value={task.ticket_id}>
                  {task.ticket_no}
                </option>
              ))}
            </select>
          </label>
          {!returnableTickets.length && (
            <div className="shipyard-error-text">
              {t('shipyardOutbound.return.noTickets')}
            </div>
          )}
          <label>
            <span>{t('shipyardOutbound.return.reason')}</span>
            <textarea
              className="input"
              value={returnReason}
              onChange={(event) => {
                setReturnReason(event.target.value);
                setReturnError('');
              }}
              placeholder={t('shipyardOutbound.return.reasonPlaceholder')}
              aria-label={t('shipyardOutbound.return.reason')}
            />
          </label>
          {returnError && <div className="shipyard-error-text">{returnError}</div>}
        </Modal>
      )}

      {reverseTarget && reverseTarget.warehouseId === warehouseId && (
        <OutboundReverseModal
          task={reverseTarget.task}
          outboundOrderNo={selectedFormalOrder?.order?.outbound_order_no}
          onClose={() => setReverseTarget(null)}
          onDone={handleReversed}
        />
      )}

      {resolveTarget && resolveTarget.warehouseId === warehouseId && (
        <OutboundReversalResolveModal
          reversal={resolveTarget.reversal}
          action={resolveTarget.action}
          onClose={() => setResolveTarget(null)}
          onDone={handleResolved}
        />
      )}

      {manualOpen && (
        <ManualOutboundManifestModal
          warehouseId={warehouseId}
          source={manualSource}
          onCreated={handleManualCreated}
          onClose={() => {
            setManualOpen(false);
            setManualSource(null);
          }}
        />
      )}
    </div>
  );
}
