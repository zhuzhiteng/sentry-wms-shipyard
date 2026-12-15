import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import { useAuth } from '../auth.jsx';
import DataTable from '../components/DataTable.jsx';
import Modal from '../components/Modal.jsx';
import PageHeader from '../components/PageHeader.jsx';
import { useWarehouse } from '../warehouse.jsx';

const PAGE_SIZE = 50;
const UPLOAD_ROLES = ['ADMIN', 'SHIPYARD_MANAGER'];
const ACCEPTED_TYPES = ['image/jpeg', 'image/png', 'image/webp'];
const MAX_FILE_SIZE = 10 * 1024 * 1024;
// Revision note limit from the B18 PATCH contract, counted in code points.
const MAX_REVISION_NOTE = 500;

// B33 receipt exceptions (B30 contract). The list grows by 50 up to the
// backend's 200 cap; `total` decides whether "load more" is still offered.
const EXCEPTION_PAGE_SIZE = 50;
const EXCEPTION_MAX_LIMIT = 200;
// Close resolutions are a closed enum; this order is the radio order.
// B67 / D-37 adds QUARANTINED (the stock itself was split off on the inventory
// screen), ordered right after ACCEPTED.
const EXCEPTION_RESOLUTIONS = [
  'REPLENISHED',
  'ACCEPTED',
  'QUARANTINED',
  'RETURNED',
  'ADJUSTED',
];
// Close note limit from the B30 contract, counted in code points.
const MAX_EXCEPTION_NOTE = 500;

// Canonical keys from api/services/shipyard/acceptance_sheet_service.py.
// parsed.fields / parsed.items may omit keys, so every renderer falls back to
// an em dash instead of assuming the key is present.
const FIELD_KEYS = [
  'acceptance_no',
  'delivery_note_no',
  'supplier',
  'delivered_by',
  'engineering_no',
  'project_no',
  'buyer',
  'po_no',
  'urgent',
];

const ITEM_KEYS = [
  'material_code',
  'item_name',
  'item_spec',
  'unit',
  'supplied_quantity',
  'ordered_quantity',
  'qualified_quantity',
  'unqualified_quantity',
  'unqualified_reason',
  'storage_location',
];

// Quantity columns accept an empty cell, which the PATCH contract expects as
// JSON null rather than ''.
const QUANTITY_KEYS = new Set([
  'supplied_quantity',
  'ordered_quantity',
  'qualified_quantity',
  'unqualified_quantity',
]);

// Backend error codes from api/routes/shipyard/inbound.py. Only the code is
// mapped, never the backend `message`; unknown codes fall back to a generic
// local string.
const ERROR_KEY_BY_CODE = {
  duplicate_acceptance_sheet: 'shipyardAcceptance.errors.duplicate',
  unsupported_file_type: 'shipyardAcceptance.errors.unsupportedFileType',
  unsupported_media_type: 'shipyardAcceptance.errors.unsupportedFileType',
  file_too_large: 'shipyardAcceptance.errors.fileTooLarge',
  invalid_manifest_id: 'shipyardAcceptance.errors.invalidManifest',
  file_required: 'shipyardAcceptance.errors.fileRequired',
  invalid_warehouse_id: 'shipyardAcceptance.errors.invalidWarehouse',
  acceptance_sheet_not_found: 'shipyardAcceptance.errors.notFound',
  role_forbidden: 'shipyardAcceptance.errors.forbidden',
};

// B21 differences contract: `type` is one of three codes. Each one gets a
// localised label and an existing tag colour; an unknown code still renders
// its raw value in the neutral tag instead of hiding the row.
const DIFF_TYPE_META = {
  MISSING_IN_SHEET: {
    tag: 'tag-danger',
    labelKey: 'shipyardAcceptance.diff.types.missingInSheet',
  },
  EXTRA_IN_SHEET: {
    tag: 'tag-warning',
    labelKey: 'shipyardAcceptance.diff.types.extraInSheet',
  },
  QUANTITY_MISMATCH: {
    tag: 'tag-info',
    labelKey: 'shipyardAcceptance.diff.types.quantityMismatch',
  },
};

// B33: the exception state machine is only OPEN -> CLOSED (B30 contract).
const EXCEPTION_STATUS_META = {
  OPEN: { tag: 'tag-warning', labelKey: 'shipyardAcceptance.exception.status.open' },
  CLOSED: { tag: 'tag-gray', labelKey: 'shipyardAcceptance.exception.status.closed' },
};

// Exception errors get their own local copy so the shared acceptance mapping
// (upload/correction codes) stays untouched.
const EXCEPTION_ERROR_KEY_BY_CODE = {
  receipt_exception_not_found: 'shipyardAcceptance.exception.errors.notFound',
  receipt_exception_state_conflict: 'shipyardAcceptance.exception.errors.conflict',
  role_forbidden: 'shipyardAcceptance.exception.errors.forbidden',
};

// B67 / D-37: the quality verdict is a manual entry on an OPEN exception line.
// The backend accepts non-negative numbers with at most three decimals and, when
// the line has a planned quantity, `accepted + rejected <= planned`; both rules
// are also enforced here so a wrong number never leaves the browser.
const LINE_QUANTITY_PATTERN = /^\d+(\.\d{1,3})?$/;

const EXCEPTION_LINE_ERROR_KEY_BY_CODE = {
  receipt_exception_line_quantity_invalid:
    'shipyardAcceptance.exception.lineEdit.errors.overPlanned',
  receipt_exception_state_conflict: 'shipyardAcceptance.exception.lineEdit.errors.closed',
  receipt_exception_line_not_found: 'shipyardAcceptance.exception.lineEdit.errors.notFound',
  role_forbidden: 'shipyardAcceptance.exception.lineEdit.errors.forbidden',
};

function lineQuantityText(value) {
  return value === null || value === undefined ? '' : String(value);
}

// `short_delivery` is `planned - received`; a negative value means the manifest
// was over-delivered and must not be coloured or labelled as a shortfall.
function isNegativeQuantity(value) {
  if (value === null || value === undefined || value === '') return false;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed < 0;
}

function formatDateTime(value) {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  const pad = (number) => String(number).padStart(2, '0');
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} `
    + `${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
}

function displayValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  return value;
}

// The edit form works on strings; comparison and the PATCH body use these
// normalised shapes so "10" and 10 (or " x " and "x") are not treated as
// changes.
function normalizeFieldValue(key, value) {
  if (key === 'urgent') return value === true || value === 'true';
  return value === null || value === undefined ? '' : String(value).trim();
}

function normalizeItemValue(key, value) {
  if (QUANTITY_KEYS.has(key)) {
    if (value === null || value === undefined || String(value).trim() === '') return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }
  return value === null || value === undefined ? '' : String(value).trim();
}

function normalizeItem(item) {
  const out = {};
  ITEM_KEYS.forEach((key) => {
    out[key] = normalizeItemValue(key, item?.[key]);
  });
  return out;
}

function normalizeItems(items) {
  return (Array.isArray(items) ? items : []).map(normalizeItem);
}

// Browsers sometimes report an empty MIME type for a valid image (drag/drop,
// unusual file pickers). Only that case falls back to the extension; a real
// non-image MIME type is still rejected even if the name ends in .png.
function isAcceptedFile(next) {
  if (!next) return false;
  if (next.type) return ACCEPTED_TYPES.includes(next.type);
  return /\.(jpe?g|png|webp)$/i.test(next.name || '');
}

function OcrBadge({ status }) {
  const { t } = useTranslation();
  // Anything that is not an explicit OK (including a missing status) must not
  // be presented as a successful recognition.
  const ok = status === 'OK';
  return (
    <span className={`tag ${ok ? 'tag-success' : 'tag-danger'}`}>
      {ok ? t('shipyardAcceptance.ocr.ok') : t('shipyardAcceptance.ocr.failed')}
    </span>
  );
}

// Shared by the upload result panel and the read-only detail modal so the two
// views can never drift apart.
function ParsedFields({ fields }) {
  const { t } = useTranslation();
  return (
    <div className="detail-grid detail-grid-2col">
      {FIELD_KEYS.map((key) => {
        const raw = fields?.[key];
        let value = displayValue(raw);
        if (key === 'urgent' && value !== '—') {
          value = raw === true || raw === 'true'
            ? t('shipyardAcceptance.yes')
            : t('shipyardAcceptance.no');
        }
        return (
          <Fragment key={key}>
            <span className="detail-label">{t(`shipyardAcceptance.fields.${key}`)}</span>
            <span>{value}</span>
          </Fragment>
        );
      })}
    </div>
  );
}

function ParsedItems({ items }) {
  const { t } = useTranslation();
  const columns = ITEM_KEYS.map((key) => ({
    key,
    label: t(`shipyardAcceptance.itemColumns.${key}`),
    mono: ['material_code', 'item_spec', 'storage_location'].includes(key),
    render: (row) => displayValue(row?.[key]),
  }));
  return (
    <DataTable
      columns={columns}
      data={items || []}
      rowKey={(row) => ITEM_KEYS.map((key) => row?.[key] ?? '').join('|')}
      emptyMessage={t('shipyardAcceptance.result.emptyItems')}
      exportable={false}
    />
  );
}

function WarningsList({ warnings, ocrStatus }) {
  const { t } = useTranslation();
  if (!Array.isArray(warnings) || warnings.length === 0) {
    if (ocrStatus === 'FAILED') {
      return (
        <div className="shipyard-notice shipyard-notice-warning" role="status">
          <span>{t('shipyardAcceptance.detail.ocrFailedHint')}</span>
        </div>
      );
    }
    return <p className="settings-note">{t('shipyardAcceptance.result.noWarnings')}</p>;
  }
  return (
    <ul>
      {warnings.map((warning, index) => (
        // The backend warnings are free-text Chinese sentences, not codes.
        <li key={`${index}-${warning}`}>{warning}</li>
      ))}
    </ul>
  );
}

export default function ShipyardAcceptance() {
  const { t } = useTranslation();
  const { warehouseId } = useWarehouse();
  const auth = useAuth();
  const canUpload = UPLOAD_ROLES.includes(auth?.user?.role);
  // Correction shares the upload write roles (B18). Read-only roles never see
  // the edit entry point.
  const canWrite = UPLOAD_ROLES.includes(auth?.user?.role);

  const fileInputRef = useRef(null);
  // Sequence guards so a late list/detail response cannot land after the
  // warehouse or the selected row has already changed.
  const listRequestRef = useRef(0);
  // Bumped on every openDetail/closeDetail. A sheet id alone cannot tell a
  // reopened sheet apart from the session whose save is still in flight, so
  // save responses compare this counter instead.
  const editSessionRef = useRef(0);
  // Latest warehouse, readable after an upload await. The closure's
  // `warehouseId` is the value captured when the upload started.
  const warehouseIdRef = useRef(warehouseId);
  // Bumped on every openDetail/closeDetail (and warehouse switch), so a late
  // differences response from an earlier sheet cannot render in a later one.
  const diffRequestRef = useRef(0);
  // B33: bumped on every exception list load and warehouse switch; the detail
  // fetch and the close/backfill refreshes use the same generation guard.
  const exceptionListRef = useRef(0);
  const exceptionDetailRef = useRef(0);

  const [manifests, setManifests] = useState([]);
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [reloadToken, setReloadToken] = useState(0);

  const [file, setFile] = useState(null);
  const [manifestId, setManifestId] = useState('');
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState(null);
  const [uploadResult, setUploadResult] = useState(null);

  const [detailSheetId, setDetailSheetId] = useState(null);
  const [detailState, setDetailState] = useState(null);
  const [imageFailed, setImageFailed] = useState(false);

  // Edit mode is separate from the upload `busy` state so an upload can never
  // disable the correction form (and vice versa).
  const [editing, setEditing] = useState(false);
  const [editFields, setEditFields] = useState({});
  const [editItems, setEditItems] = useState([]);
  const [editNote, setEditNote] = useState('');
  const [editBusy, setEditBusy] = useState(false);
  const [editError, setEditError] = useState('');
  const [editNotice, setEditNotice] = useState(null);

  // B21: the differences panel is opt-in, so opening a sheet never issues the
  // second request by itself.
  const [diffOpen, setDiffOpen] = useState(false);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffData, setDiffData] = useState(null);
  const [diffError, setDiffError] = useState('');

  // B33 receipt exceptions. The list is stamped with a key so a late response
  // from a previous warehouse/status/limit is never rendered.
  const [exceptionStatus, setExceptionStatus] = useState('');
  const [exceptionLimit, setExceptionLimit] = useState(EXCEPTION_PAGE_SIZE);
  const [exceptionNonce, setExceptionNonce] = useState(0);
  const [exceptionData, setExceptionData] = useState(null);
  const [exceptionNotice, setExceptionNotice] = useState(null);
  const [exceptionDetailId, setExceptionDetailId] = useState(null);
  const [exceptionDetailNonce, setExceptionDetailNonce] = useState(0);
  const [exceptionDetailState, setExceptionDetailState] = useState(null);
  const [closeTarget, setCloseTarget] = useState(null);
  const [closeResolution, setCloseResolution] = useState('');
  const [closeNote, setCloseNote] = useState('');
  const [closeBusy, setCloseBusy] = useState(false);
  const [closeError, setCloseError] = useState('');
  const [backfillConfirmOpen, setBackfillConfirmOpen] = useState(false);
  const [backfillBusy, setBackfillBusy] = useState(false);

  // B67: manual quality verdict on one OPEN exception material line.
  const [lineEdit, setLineEdit] = useState(null);
  const [lineAccepted, setLineAccepted] = useState('');
  const [lineRejected, setLineRejected] = useState('');
  const [lineReason, setLineReason] = useState('');
  const [lineBusy, setLineBusy] = useState(false);
  const [lineError, setLineError] = useState('');

  // Switching warehouse clears synchronously during render, before the new
  // warehouse's rows can be shown or clicked.
  const [dataWarehouseId, setDataWarehouseId] = useState(warehouseId);
  if (dataWarehouseId !== warehouseId) {
    setDataWarehouseId(warehouseId);
    setManifests([]);
    setItems([]);
    setTotal(0);
    setPage(1);
    setListError('');
    setFile(null);
    setManifestId('');
    setBusy('');
    setNotice(null);
    setUploadResult(null);
    setDetailSheetId(null);
    setDetailState(null);
    setImageFailed(false);
    setEditing(false);
    setEditFields({});
    setEditItems([]);
    setEditNote('');
    setEditBusy(false);
    setEditError('');
    setEditNotice(null);
    setDiffOpen(false);
    setDiffLoading(false);
    setDiffData(null);
    setDiffError('');
    setExceptionStatus('');
    setExceptionLimit(EXCEPTION_PAGE_SIZE);
    setExceptionNonce(0);
    setExceptionData(null);
    setExceptionNotice(null);
    setExceptionDetailId(null);
    setExceptionDetailNonce(0);
    setExceptionDetailState(null);
    setCloseTarget(null);
    setCloseResolution('');
    setCloseNote('');
    setCloseBusy(false);
    setCloseError('');
    setBackfillConfirmOpen(false);
    setBackfillBusy(false);
  }

  const describeError = useCallback(async (response) => {
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    const key = data?.error ? ERROR_KEY_BY_CODE[data.error] : null;
    if (key) return t(key);
    if (response?.status === 404) return t('shipyardAcceptance.errors.notFound');
    if (response?.status === 403) return t('shipyardAcceptance.errors.forbidden');
    return t('shipyardAcceptance.errors.generic');
  }, [t]);

  useEffect(() => {
    warehouseIdRef.current = warehouseId;
    // A warehouse switch resets the modal during render, so the in-flight save
    // of the old warehouse must not land in the new session either.
    editSessionRef.current += 1;
    diffRequestRef.current += 1;
    // Same rule for the receipt exception list/detail (B33).
    exceptionListRef.current += 1;
    exceptionDetailRef.current += 1;
  }, [warehouseId]);

  // Manifest picker: one page of 200 is plenty for the optional link select.
  // A failure here only leaves the picker empty, it must not block the list.
  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;
    Promise.resolve().then(async () => {
      if (cancelled) return;
      try {
        const response = await api.get(
          `/shipyard/inbound/manifests?warehouse_id=${warehouseId}&limit=200`,
        );
        if (cancelled || !response?.ok) return;
        const data = await response.json();
        if (!cancelled) setManifests(data.manifests || []);
      } catch {
        if (!cancelled) setManifests([]);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [warehouseId]);

  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;
    const requestId = listRequestRef.current + 1;
    listRequestRef.current = requestId;

    Promise.resolve().then(async () => {
      if (cancelled || listRequestRef.current !== requestId) return;
      setListLoading(true);
      setListError('');
      try {
        const offset = (page - 1) * PAGE_SIZE;
        const response = await api.get(
          '/shipyard/inbound/acceptance-sheets'
          + `?warehouse_id=${warehouseId}&limit=${PAGE_SIZE}&offset=${offset}`,
        );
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
        setItems(data.sheets || []);
        setTotal(Number.isFinite(data.total) ? data.total : 0);
      } catch {
        if (cancelled || listRequestRef.current !== requestId) return;
        setItems([]);
        setTotal(0);
        setListError(t('shipyardAcceptance.errors.generic'));
      } finally {
        if (!cancelled && listRequestRef.current === requestId) setListLoading(false);
      }
    });

    return () => {
      cancelled = true;
    };
  }, [warehouseId, page, reloadToken, describeError, t]);

  // After a delete/upload changes `total`, the current page may no longer
  // exist. Pull it back to the last page instead of leaving an empty table.
  useEffect(() => {
    if (!warehouseId) return undefined;
    const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
    if (page <= pageCount) return undefined;
    let cancelled = false;
    Promise.resolve().then(() => {
      if (!cancelled) setPage(pageCount);
    });
    return () => {
      cancelled = true;
    };
  }, [warehouseId, total, page]);

  useEffect(() => {
    if (!warehouseId || !detailSheetId) return undefined;
    let cancelled = false;
    Promise.resolve().then(async () => {
      if (cancelled) return;
      try {
        const response = await api.get(
          `/shipyard/inbound/acceptance-sheets/${encodeURIComponent(detailSheetId)}`,
        );
        if (cancelled) return;
        if (!response?.ok) {
          const message = await describeError(response);
          if (cancelled) return;
          setDetailState({ loading: false, sheet: null, error: message });
          return;
        }
        const data = await response.json();
        if (!cancelled) {
          setDetailState({ loading: false, sheet: data.sheet || null, error: '' });
        }
      } catch {
        if (!cancelled) {
          setDetailState({
            loading: false,
            sheet: null,
            error: t('shipyardAcceptance.errors.generic'),
          });
        }
      }
    });
    return () => {
      cancelled = true;
    };
  }, [warehouseId, detailSheetId, describeError, t]);

  function handleFileChange(event) {
    const next = event.target.files?.[0] || null;
    if (!next) return;
    if (!isAcceptedFile(next)) {
      setFile(null);
      setNotice({
        type: 'error',
        message: t('shipyardAcceptance.errors.unsupportedFileType'),
      });
      event.target.value = '';
      return;
    }
    if (next.size > MAX_FILE_SIZE) {
      setFile(null);
      setNotice({ type: 'error', message: t('shipyardAcceptance.errors.fileTooLarge') });
      event.target.value = '';
      return;
    }
    setFile(next);
    setNotice(null);
  }

  async function uploadSheet() {
    if (busy || !warehouseId || !file) return;
    const startedFor = warehouseId;
    if (!isAcceptedFile(file)) {
      setNotice({
        type: 'error',
        message: t('shipyardAcceptance.errors.unsupportedFileType'),
      });
      return;
    }
    if (file.size > MAX_FILE_SIZE) {
      setNotice({ type: 'error', message: t('shipyardAcceptance.errors.fileTooLarge') });
      return;
    }

    setBusy('upload');
    setNotice(null);
    try {
      const form = new FormData();
      form.append('warehouse_id', String(startedFor));
      form.append('file', file);
      if (manifestId) form.append('manifest_id', manifestId);

      const response = await api.postForm(
        '/shipyard/inbound/acceptance-sheets',
        form,
      );
      // The warehouse may have changed while the upload was in flight; the
      // response belongs to the old warehouse and must not touch the new one.
      if (warehouseIdRef.current !== startedFor) return;
      if (!response?.ok) {
        const message = await describeError(response);
        if (warehouseIdRef.current !== startedFor) return;
        setNotice({ type: 'error', message });
        return;
      }
      const data = await response.json();
      if (warehouseIdRef.current !== startedFor) return;
      setUploadResult(data);
      setNotice({ type: 'success', message: t('shipyardAcceptance.upload.success') });
      setFile(null);
      setManifestId('');
      setPage(1);
      if (fileInputRef.current) fileInputRef.current.value = '';
      setReloadToken((value) => value + 1);
    } catch {
      if (warehouseIdRef.current !== startedFor) return;
      setNotice({ type: 'error', message: t('shipyardAcceptance.errors.generic') });
    } finally {
      if (warehouseIdRef.current === startedFor) setBusy('');
    }
  }

  function openDetail(sheetId) {
    if (!sheetId || !warehouseId) return;
    editSessionRef.current += 1;
    diffRequestRef.current += 1;
    setImageFailed(false);
    setDetailSheetId(sheetId);
    setDetailState({ loading: true, sheet: null, error: '' });
    setEditing(false);
    setEditFields({});
    setEditItems([]);
    setEditNote('');
    setEditBusy(false);
    setEditError('');
    setEditNotice(null);
    setDiffOpen(false);
    setDiffLoading(false);
    setDiffData(null);
    setDiffError('');
  }

  function closeDetail() {
    editSessionRef.current += 1;
    diffRequestRef.current += 1;
    setDetailSheetId(null);
    setDetailState(null);
    setImageFailed(false);
    setEditing(false);
    setEditFields({});
    setEditItems([]);
    setEditNote('');
    setEditBusy(false);
    setEditError('');
    setEditNotice(null);
    setDiffOpen(false);
    setDiffLoading(false);
    setDiffData(null);
    setDiffError('');
  }

  function startEdit() {
    if (!canWrite || !detailSheet) return;
    const parsed = detailSheet.parsed || {};
    const nextFields = {};
    FIELD_KEYS.forEach((key) => {
      const raw = parsed.fields?.[key];
      if (key === 'urgent') {
        nextFields[key] = normalizeFieldValue('urgent', raw);
      } else {
        nextFields[key] = raw === null || raw === undefined ? '' : String(raw);
      }
    });
    setEditFields(nextFields);
    setEditItems((Array.isArray(parsed.items) ? parsed.items : []).map((item) => {
      const row = {};
      ITEM_KEYS.forEach((key) => {
        row[key] = item?.[key] === null || item?.[key] === undefined
          ? ''
          : String(item[key]);
      });
      return row;
    }));
    setEditNote('');
    setEditError('');
    setEditNotice(null);
    setEditing(true);
  }

  function cancelEdit() {
    setEditing(false);
    setEditFields({});
    setEditItems([]);
    setEditNote('');
    setEditError('');
    setEditNotice(null);
  }

  function updateEditItem(index, key, value) {
    setEditItems((previous) => previous.map(
      (row, rowIndex) => (rowIndex === index ? { ...row, [key]: value } : row),
    ));
  }

  async function saveEdit() {
    if (!editing || editBusy || !detailSheet) return;
    const session = editSessionRef.current;
    const sheetId = detailSheet.sheet_id;
    const originalFields = detailSheet.parsed?.fields || {};
    const changedFields = {};
    FIELD_KEYS.forEach((key) => {
      const next = normalizeFieldValue(key, editFields[key]);
      if (next !== normalizeFieldValue(key, originalFields[key])) {
        changedFields[key] = next;
      }
    });

    const originalItems = normalizeItems(detailSheet.parsed?.items);
    const nextItems = normalizeItems(editItems);
    const itemsChanged = JSON.stringify(originalItems) !== JSON.stringify(nextItems);
    const note = editNote.trim();

    // Clear stale feedback before validating so a retry always reflects the
    // current attempt only (e.g. 422 then revert -> "nothing changed").
    setEditError('');
    setEditNotice(null);

    // Contract: 1-500 code points, optional.
    if (Array.from(note).length > MAX_REVISION_NOTE) {
      setEditError(t('shipyardAcceptance.edit.noteTooLong'));
      return;
    }
    if (Object.keys(changedFields).length === 0 && !itemsChanged) {
      setEditNotice({ type: 'warning', message: t('shipyardAcceptance.edit.noChanges') });
      return;
    }

    const body = {};
    if (Object.keys(changedFields).length > 0) body.fields = changedFields;
    // Any item cell change sends every row with all ten keys, per contract.
    if (itemsChanged) body.items = nextItems;
    if (note) body.revision_note = note;

    let saved = false;
    setEditBusy(true);
    try {
      const response = await api.patch(
        `/shipyard/inbound/acceptance-sheets/${encodeURIComponent(sheetId)}`,
        body,
      );
      // Record that the server may have applied the change even if this
      // response no longer belongs to the visible modal.
      if (response?.ok) saved = true;
      if (editSessionRef.current !== session) return;
      if (!response?.ok) {
        if (response?.status === 422) {
          setEditError(t('shipyardAcceptance.edit.invalid'));
        } else {
          // describeError maps only known codes/statuses; never the raw
          // backend `message`.
          const message = await describeError(response);
          if (editSessionRef.current !== session) return;
          setEditError(message);
        }
        return;
      }
      const data = await response.json();
      if (editSessionRef.current !== session) return;
      if (!data?.sheet) {
        // A 200 without the updated sheet would either show stale values or
        // drop the operator's input, so keep editing and report locally.
        setEditError(t('shipyardAcceptance.errors.generic'));
        return;
      }
      setDetailState({ loading: false, sheet: data.sheet, error: '' });
      setEditing(false);
      setEditFields({});
      setEditItems([]);
      setEditNote('');
      setEditError('');
      setEditNotice({ type: 'success', message: t('shipyardAcceptance.edit.success') });
      // The parsed items changed, so an open diff panel must be refreshed. A
      // new generation also supersedes any manual diff load still in flight.
      if (diffOpen) {
        diffRequestRef.current += 1;
        loadDifferences(sheetId);
      }
    } catch {
      if (editSessionRef.current !== session) return;
      setEditError(t('shipyardAcceptance.errors.generic'));
    } finally {
      if (editSessionRef.current === session) setEditBusy(false);
      // item_count may have changed even when the response arrived after the
      // modal was closed or reopened, so refresh the list either way.
      if (saved) setReloadToken((value) => value + 1);
    }
  }

  function manifestLabel(manifestIdValue) {
    if (!manifestIdValue) return '—';
    const manifest = manifests.find((entry) => entry.manifest_id === manifestIdValue);
    if (manifest?.manifest_no) return manifest.manifest_no;
    return <span className="mono">{manifestIdValue}</span>;
  }

  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const columns = [
    {
      key: 'delivery_note_no',
      label: t('shipyardAcceptance.columns.deliveryNoteNo'),
      mono: true,
    },
    { key: 'supplier', label: t('shipyardAcceptance.columns.supplier') },
    {
      key: 'ocr_status',
      label: t('shipyardAcceptance.columns.ocrStatus'),
      render: (row) => <OcrBadge status={row.ocr_status} />,
    },
    {
      key: 'manifest_id',
      label: t('shipyardAcceptance.columns.manifestNo'),
      render: (row) => manifestLabel(row.manifest_id),
    },
    { key: 'item_count', label: t('shipyardAcceptance.columns.itemCount') },
    { key: 'uploaded_by', label: t('shipyardAcceptance.columns.uploadedBy') },
    {
      key: 'created_at',
      label: t('shipyardAcceptance.columns.createdAt'),
      mono: true,
      render: (row) => formatDateTime(row.created_at),
    },
  ];

  const resultSheet = uploadResult?.sheet || null;
  const detailSheet = detailState?.sheet || null;
  const imageSrc = detailSheet?.sheet_id
    ? `/api/shipyard/inbound/acceptance-sheets/${encodeURIComponent(detailSheet.sheet_id)}/file`
    : '';

  // One loader for both the entry button and the post-save refresh. The
  // generation is bumped only when the modal switches sheets or closes (and
  // when a save forces a refresh, which supersedes a still-pending manual
  // load), so a response captured in an older generation is dropped.
  async function loadDifferences(sheetId) {
    const generation = diffRequestRef.current;
    setDiffLoading(true);
    setDiffError('');
    try {
      const response = await api.get(
        '/shipyard/inbound/acceptance-sheets/'
        + `${encodeURIComponent(sheetId)}/differences`,
      );
      if (diffRequestRef.current !== generation) return;
      if (!response?.ok) {
        const message = await describeError(response);
        if (diffRequestRef.current !== generation) return;
        setDiffLoading(false);
        setDiffError(message);
        return;
      }
      const data = await response.json();
      if (diffRequestRef.current !== generation) return;
      setDiffLoading(false);
      setDiffData(data || null);
    } catch {
      if (diffRequestRef.current !== generation) return;
      setDiffLoading(false);
      setDiffError(t('shipyardAcceptance.errors.generic'));
    }
  }

  function openDiff() {
    if (!detailSheet) return;
    setDiffOpen(true);
    setDiffData(null);
    loadDifferences(detailSheet.sheet_id);
  }

  // --- B33 receipt exceptions -------------------------------------------------

  const describeExceptionError = useCallback(async (response) => {
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    const key = data?.error ? EXCEPTION_ERROR_KEY_BY_CODE[data.error] : null;
    if (key) return t(key);
    if (response?.status === 403) return t('shipyardAcceptance.exception.errors.forbidden');
    if (response?.status === 404) return t('shipyardAcceptance.exception.errors.notFound');
    if (response?.status === 409) return t('shipyardAcceptance.exception.errors.conflict');
    return t('shipyardAcceptance.exception.errors.generic');
  }, [t]);

  // The list result carries the key it was fetched for; anything else is a
  // stale reply and renders as "loading" until the matching one lands.
  const exceptionKey = `${warehouseId}|${exceptionStatus}|${exceptionLimit}|${exceptionNonce}`;
  const exceptionResult = exceptionData?.key === exceptionKey ? exceptionData : null;
  const exceptionItems = Array.isArray(exceptionResult?.items) ? exceptionResult.items : [];
  const exceptionTotal = Number.isFinite(exceptionResult?.total) ? exceptionResult.total : 0;
  const exceptionError = exceptionResult?.error || '';
  const exceptionLoading = !exceptionResult;

  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;
    const requestId = exceptionListRef.current + 1;
    exceptionListRef.current = requestId;
    const key = `${warehouseId}|${exceptionStatus}|${exceptionLimit}|${exceptionNonce}`;

    const params = new URLSearchParams();
    params.set('warehouse_id', String(warehouseId));
    params.set('limit', String(exceptionLimit));
    params.set('offset', '0');
    if (exceptionStatus) params.set('status', exceptionStatus);

    Promise.resolve().then(() => {
      if (cancelled || exceptionListRef.current !== requestId) return;
      api.get(`/shipyard/inbound/receipt-exceptions?${params}`)
        .then(async (response) => {
          if (cancelled || exceptionListRef.current !== requestId) return;
          if (!response?.ok) {
            const message = await describeExceptionError(response);
            if (cancelled || exceptionListRef.current !== requestId) return;
            setExceptionData({ key, error: message });
            return;
          }
          const data = await response.json();
          if (cancelled || exceptionListRef.current !== requestId) return;
          setExceptionData({
            key,
            items: Array.isArray(data?.items) ? data.items : [],
            total: Number.isFinite(data?.total) ? data.total : 0,
          });
        })
        .catch(() => {
          if (cancelled || exceptionListRef.current !== requestId) return;
          setExceptionData({
            key,
            error: t('shipyardAcceptance.exception.errors.generic'),
          });
        });
    });

    return () => {
      cancelled = true;
    };
  }, [
    warehouseId,
    exceptionStatus,
    exceptionLimit,
    exceptionNonce,
    describeExceptionError,
    t,
  ]);

  // Detail is keyed on the selected exception; the cleanup fires on close, on
  // another row and on a warehouse switch, so a late reply never reopens it.
  useEffect(() => {
    if (!warehouseId || !exceptionDetailId) return undefined;
    let cancelled = false;
    const requestId = exceptionDetailRef.current + 1;
    exceptionDetailRef.current = requestId;

    Promise.resolve().then(() => {
      if (cancelled || exceptionDetailRef.current !== requestId) return;
      setExceptionDetailState({ loading: true, data: null, error: '' });
      api.get(
        `/shipyard/inbound/receipt-exceptions/${encodeURIComponent(exceptionDetailId)}`
        + `?warehouse_id=${warehouseId}`,
      )
        .then(async (response) => {
          if (cancelled || exceptionDetailRef.current !== requestId) return;
          if (!response?.ok) {
            const message = await describeExceptionError(response);
            if (cancelled || exceptionDetailRef.current !== requestId) return;
            setExceptionDetailState({ loading: false, data: null, error: message });
            return;
          }
          const data = await response.json();
          if (cancelled || exceptionDetailRef.current !== requestId) return;
          setExceptionDetailState({ loading: false, data: data || null, error: '' });
        })
        .catch(() => {
          if (cancelled || exceptionDetailRef.current !== requestId) return;
          setExceptionDetailState({
            loading: false,
            data: null,
            error: t('shipyardAcceptance.exception.errors.generic'),
          });
        });
    });

    return () => {
      cancelled = true;
    };
  }, [warehouseId, exceptionDetailId, exceptionDetailNonce, describeExceptionError, t]);

  function refreshExceptions() {
    setExceptionData(null);
    setExceptionNonce((value) => value + 1);
  }

  function loadMoreExceptions() {
    setExceptionLimit((value) => Math.min(value + EXCEPTION_PAGE_SIZE, EXCEPTION_MAX_LIMIT));
  }

  function handleExceptionStatusChange(event) {
    setExceptionStatus(event.target.value);
    // A status change restarts paging; leaving a grown limit would keep
    // requesting 200 rows for a filter the user just narrowed.
    setExceptionLimit(EXCEPTION_PAGE_SIZE);
    setExceptionData(null);
  }

  function openExceptionDetail(row) {
    if (!row?.exception_id) return;
    setExceptionDetailId(row.exception_id);
    setExceptionDetailNonce((value) => value + 1);
  }

  function closeExceptionDetail() {
    setExceptionDetailId(null);
    setExceptionDetailState(null);
  }

  function openCloseException(row) {
    setCloseTarget(row);
    setCloseResolution('');
    setCloseNote('');
    setCloseError('');
  }

  function dismissCloseException() {
    if (closeBusy) return;
    setCloseTarget(null);
    setCloseResolution('');
    setCloseNote('');
    setCloseError('');
  }

  async function submitCloseException() {
    if (!closeTarget || closeBusy || !warehouseId) return;
    const note = closeNote.trim();
    const warehouseAtStart = warehouseId;
    setCloseError('');

    if (!closeResolution) {
      setCloseError(t('shipyardAcceptance.exception.close.resolutionRequired'));
      return;
    }
    // Contract: <= 500 code points, optional.
    if (Array.from(note).length > MAX_EXCEPTION_NOTE) {
      setCloseError(t('shipyardAcceptance.exception.close.noteTooLong'));
      return;
    }

    const body = { resolution: closeResolution };
    if (note) body.note = note;

    setCloseBusy(true);
    try {
      const response = await api.post(
        '/shipyard/inbound/receipt-exceptions/'
        + `${encodeURIComponent(closeTarget.exception_id)}/close?warehouse_id=${warehouseId}`,
        body,
      );
      if (warehouseIdRef.current !== warehouseAtStart) return;
      if (response?.ok) {
        setCloseTarget(null);
        setCloseResolution('');
        setCloseNote('');
        setExceptionNotice({
          type: 'success',
          message: t('shipyardAcceptance.exception.close.success'),
        });
        refreshExceptions();
        if (exceptionDetailId) setExceptionDetailNonce((value) => value + 1);
        return;
      }
      if (response?.status === 409) {
        // Already closed by someone else: local copy, no backend `message`.
        setCloseTarget(null);
        setExceptionNotice({
          type: 'warning',
          message: t('shipyardAcceptance.exception.errors.conflict'),
        });
        refreshExceptions();
        if (exceptionDetailId) setExceptionDetailNonce((value) => value + 1);
        return;
      }
      setCloseError(await describeExceptionError(response));
    } catch {
      if (warehouseIdRef.current !== warehouseAtStart) return;
      setCloseError(t('shipyardAcceptance.exception.errors.generic'));
    } finally {
      setCloseBusy(false);
    }
  }

  function openLineEdit(line) {
    setLineEdit(line);
    setLineAccepted(lineQuantityText(line?.accepted_quantity));
    setLineRejected(lineQuantityText(line?.rejected_quantity));
    setLineReason(line?.rejected_reason || '');
    setLineError('');
  }

  function dismissLineEdit() {
    if (lineBusy) return;
    setLineEdit(null);
    setLineAccepted('');
    setLineRejected('');
    setLineReason('');
    setLineError('');
  }

  async function submitLineEdit() {
    if (!lineEdit || lineBusy || !warehouseId || !exceptionDetailId) return;
    const warehouseAtStart = warehouseId;
    const accepted = lineAccepted.trim();
    const rejected = lineRejected.trim();
    const reason = lineReason.trim();
    setLineError('');

    for (const value of [accepted, rejected]) {
      if (value && !LINE_QUANTITY_PATTERN.test(value)) {
        setLineError(t('shipyardAcceptance.exception.lineEdit.errors.invalidQuantity'));
        return;
      }
    }

    // `planned_quantity` is null on a material line whose material never matched
    // the manifest; the backend then skips the sum rule, so the page does too.
    const planned = lineEdit.planned_quantity;
    if (planned !== null && planned !== undefined && planned !== '') {
      const total = (accepted ? Number(accepted) : Number(lineEdit.accepted_quantity) || 0)
        + (rejected ? Number(rejected) : Number(lineEdit.rejected_quantity) || 0);
      if (total > Number(planned)) {
        setLineError(t('shipyardAcceptance.exception.lineEdit.errors.overPlanned', {
          planned: String(planned),
        }));
        return;
      }
    }

    // Only the fields the operator actually changed travel; the backend keeps
    // the stored value of anything omitted.
    const originalAccepted = lineQuantityText(lineEdit.accepted_quantity);
    const originalRejected = lineQuantityText(lineEdit.rejected_quantity);
    const originalReason = lineEdit.rejected_reason || '';
    const body = {};
    if (accepted && accepted !== originalAccepted) body.accepted_quantity = Number(accepted);
    if (rejected && rejected !== originalRejected) body.rejected_quantity = Number(rejected);
    if (reason !== originalReason) body.rejected_reason = reason;

    if (Object.keys(body).length === 0) {
      setLineError(t('shipyardAcceptance.exception.lineEdit.errors.noChange'));
      return;
    }

    setLineBusy(true);
    try {
      const response = await api.patch(
        '/shipyard/inbound/receipt-exceptions/'
        + `${encodeURIComponent(exceptionDetailId)}/lines/`
        + `${encodeURIComponent(lineEdit.line_id)}?warehouse_id=${warehouseId}`,
        body,
      );
      if (warehouseIdRef.current !== warehouseAtStart) return;
      if (response?.ok) {
        setLineEdit(null);
        setLineAccepted('');
        setLineRejected('');
        setLineReason('');
        setExceptionNotice({
          type: 'success',
          message: t('shipyardAcceptance.exception.lineEdit.success'),
        });
        refreshExceptions();
        setExceptionDetailNonce((value) => value + 1);
        return;
      }
      let data = null;
      try {
        data = await response.json();
      } catch {
        data = null;
      }
      const key = data?.error ? EXCEPTION_LINE_ERROR_KEY_BY_CODE[data.error] : null;
      if (key) {
        setLineError(t(key));
        return;
      }
      if (response?.status === 409) {
        setLineError(t('shipyardAcceptance.exception.lineEdit.errors.closed'));
        return;
      }
      setLineError(
        response?.status === 404
          ? t('shipyardAcceptance.exception.lineEdit.errors.notFound')
          : response?.status === 403
            ? t('shipyardAcceptance.exception.lineEdit.errors.forbidden')
            : t('shipyardAcceptance.exception.lineEdit.errors.generic'),
      );
    } catch {
      if (warehouseIdRef.current !== warehouseAtStart) return;
      setLineError(t('shipyardAcceptance.exception.lineEdit.errors.generic'));
    } finally {
      setLineBusy(false);
    }
  }

  async function runBackfill() {
    if (!warehouseId || backfillBusy) return;
    const warehouseAtStart = warehouseId;
    setBackfillBusy(true);
    setExceptionNotice(null);
    try {
      const response = await api.post('/shipyard/inbound/receipt-exceptions/backfill', {
        warehouse_id: warehouseId,
      });
      if (warehouseIdRef.current !== warehouseAtStart) return;
      if (!response?.ok) {
        setExceptionNotice({
          type: 'error',
          message: await describeExceptionError(response),
        });
        return;
      }
      const data = await response.json();
      if (warehouseIdRef.current !== warehouseAtStart) return;
      setExceptionNotice({
        type: 'success',
        message: t('shipyardAcceptance.exception.backfill.success', {
          created: Number.isFinite(data?.created) ? data.created : 0,
          scanned: Number.isFinite(data?.scanned) ? data.scanned : 0,
        }),
      });
      refreshExceptions();
    } catch {
      if (warehouseIdRef.current !== warehouseAtStart) return;
      setExceptionNotice({
        type: 'error',
        message: t('shipyardAcceptance.exception.errors.generic'),
      });
    } finally {
      setBackfillBusy(false);
      setBackfillConfirmOpen(false);
    }
  }

  const exceptionColumns = [
    {
      key: 'created_at',
      label: t('shipyardAcceptance.exception.columns.createdAt'),
      mono: true,
      render: (row) => formatDateTime(row.created_at),
    },
    {
      key: 'manifest_no',
      label: t('shipyardAcceptance.exception.columns.manifestNo'),
      mono: true,
      render: (row) => displayValue(row.manifest_no),
    },
    {
      key: 'status',
      label: t('shipyardAcceptance.exception.columns.status'),
      render: (row) => {
        const meta = EXCEPTION_STATUS_META[row.status];
        return (
          <span className={`tag ${meta ? meta.tag : 'tag-gray'}`}>
            {meta ? t(meta.labelKey) : displayValue(row.status)}
          </span>
        );
      },
    },
    {
      key: 'material_line_count',
      label: t('shipyardAcceptance.exception.columns.materialLines'),
    },
    {
      key: 'ticket_line_count',
      label: t('shipyardAcceptance.exception.columns.ticketLines'),
    },
    {
      key: 'variance_count',
      label: t('shipyardAcceptance.exception.columns.varianceLines'),
    },
    {
      key: 'resolution',
      label: t('shipyardAcceptance.exception.columns.resolution'),
      render: (row) => (EXCEPTION_RESOLUTIONS.includes(row.resolution)
        ? t(`shipyardAcceptance.exception.resolution.${row.resolution}`)
        : t('shipyardAcceptance.exception.resolution.none')),
    },
    {
      key: 'actions',
      label: t('shipyardAcceptance.exception.columns.actions'),
      render: (row) => (row.status === 'OPEN' && canWrite
        ? (
          <button
            type="button"
            className="btn btn-sm"
            onClick={(event) => {
              // The row itself opens the detail modal; closing must not.
              event.stopPropagation();
              openCloseException(row);
            }}
          >
            {t('shipyardAcceptance.exception.close.action')}
          </button>
        )
        : '—'),
    },
  ];

  const exceptionDetail = exceptionDetailState?.data?.exception || null;
  const exceptionMaterialLines = Array.isArray(exceptionDetailState?.data?.material_lines)
    ? exceptionDetailState.data.material_lines
    : [];
  const exceptionTicketLines = Array.isArray(exceptionDetailState?.data?.ticket_lines)
    ? exceptionDetailState.data.ticket_lines
    : [];
  const exceptionTotals = exceptionDetailState?.data?.totals || {};

  return (
    <div className="shipyard-page">
      <PageHeader title={t('shipyardAcceptance.title')}>
        {warehouseId && (
          <button
            className="btn"
            onClick={() => setReloadToken((value) => value + 1)}
            disabled={listLoading}
          >
            {t('shipyardAcceptance.refresh')}
          </button>
        )}
      </PageHeader>

      {!warehouseId && (
        <div className="shipyard-notice shipyard-notice-warning" role="status">
          <span>{t('shipyardAcceptance.warehouseRequired')}</span>
        </div>
      )}

      {notice && (
        <div className={`shipyard-notice shipyard-notice-${notice.type}`} role="status">
          <span>{notice.message}</span>
          <button className="btn btn-sm" onClick={() => setNotice(null)}>
            {t('common.close')}
          </button>
        </div>
      )}

      {canUpload && warehouseId && (
        <section className="settings-section">
          <div className="shipyard-section-heading">
            <div>
              <h3>{t('shipyardAcceptance.upload.title')}</h3>
              <p className="settings-note">{t('shipyardAcceptance.upload.note')}</p>
            </div>
          </div>

          <div className="shipyard-actions">
            <label>
              <span>{t('shipyardAcceptance.upload.file')}</span>
              <input
                ref={fileInputRef}
                className="input"
                type="file"
                accept="image/jpeg,image/png,image/webp"
                aria-label={t('shipyardAcceptance.upload.file')}
                onChange={handleFileChange}
              />
            </label>
            <label>
              <span>{t('shipyardAcceptance.upload.manifest')}</span>
              <select
                className="input"
                value={manifestId}
                aria-label={t('shipyardAcceptance.upload.manifest')}
                onChange={(event) => setManifestId(event.target.value)}
              >
                <option value="">{t('shipyardAcceptance.upload.autoMatch')}</option>
                {manifests.map((manifest) => (
                  <option key={manifest.manifest_id} value={manifest.manifest_id}>
                    {manifest.manifest_no || manifest.manifest_id}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <p className="settings-note">{t('shipyardAcceptance.upload.fileHint')}</p>
          {file && (
            <p className="settings-note">
              {t('shipyardAcceptance.upload.selected', { name: file.name })}
            </p>
          )}
          <button
            className="btn btn-primary"
            onClick={uploadSheet}
            disabled={!file || !!busy}
          >
            {busy === 'upload'
              ? t('shipyardAcceptance.upload.submitting')
              : t('shipyardAcceptance.upload.submit')}
          </button>
        </section>
      )}

      {uploadResult && resultSheet && (
        <section className="settings-section">
          <div className="shipyard-section-heading">
            <div>
              <h3>{t('shipyardAcceptance.result.title')}</h3>
            </div>
          </div>

          <div className="detail-grid detail-grid-2col">
            <span className="detail-label">{t('shipyardAcceptance.detail.ocrStatus')}</span>
            <span><OcrBadge status={resultSheet.ocr_status} /></span>
            <span className="detail-label">
              {t('shipyardAcceptance.detail.matchedManifest')}
            </span>
            <span className="mono">
              {uploadResult.matched_manifest
                ? (uploadResult.matched_manifest.manifest_no
                  || uploadResult.matched_manifest.manifest_id
                  || '—')
                : t('shipyardAcceptance.result.unmatched')}
            </span>
          </div>

          <h4>{t('shipyardAcceptance.result.fields')}</h4>
          <ParsedFields fields={resultSheet.parsed?.fields} />

          <h4>{t('shipyardAcceptance.result.items')}</h4>
          <ParsedItems items={resultSheet.parsed?.items} />

          <h4>{t('shipyardAcceptance.result.warnings')}</h4>
          <WarningsList
            warnings={uploadResult.warnings?.length
              ? uploadResult.warnings
              : resultSheet.parsed?.warnings}
            ocrStatus={resultSheet.ocr_status}
          />
        </section>
      )}

      {warehouseId && (
      <section className="settings-section">
        <div className="shipyard-section-heading">
          <div>
            <h3>{t('shipyardAcceptance.list.title')}</h3>
            <p className="settings-note">{t('shipyardAcceptance.list.note')}</p>
          </div>
        </div>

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
            rowKey="sheet_id"
            columns={columns}
            data={items}
            pagination={{ page, pages, total }}
            onPageChange={setPage}
            onRowClick={(row) => openDetail(row.sheet_id)}
            emptyMessage={t('shipyardAcceptance.list.empty')}
            exportable={false}
          />
        )}
      </section>
      )}

      {warehouseId && (
        <section className="settings-section" style={{ marginTop: 24 }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'baseline',
              justifyContent: 'space-between',
              gap: 12,
              flexWrap: 'wrap',
            }}
          >
            <div>
              <h2>{t('shipyardAcceptance.exception.title')}</h2>
              <p className="settings-note">{t('shipyardAcceptance.exception.note')}</p>
            </div>
            <div className="shipyard-actions">
              <label>
                <span>{t('shipyardAcceptance.exception.statusFilter')}</span>
                <select
                  className="input"
                  aria-label={t('shipyardAcceptance.exception.statusFilter')}
                  value={exceptionStatus}
                  onChange={handleExceptionStatusChange}
                >
                  <option value="">{t('shipyardAcceptance.exception.statusAll')}</option>
                  <option value="OPEN">{t('shipyardAcceptance.exception.status.open')}</option>
                  <option value="CLOSED">
                    {t('shipyardAcceptance.exception.status.closed')}
                  </option>
                </select>
              </label>
              {canWrite && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setBackfillConfirmOpen(true)}
                  disabled={backfillBusy}
                >
                  {t('shipyardAcceptance.exception.backfill.action')}
                </button>
              )}
            </div>
          </div>

          {exceptionNotice && (
            <div
              className={`shipyard-notice shipyard-notice-${exceptionNotice.type}`}
              role="status"
            >
              <span>{exceptionNotice.message}</span>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setExceptionNotice(null)}
              >
                {t('common.close')}
              </button>
            </div>
          )}

          {exceptionError && (
            <div role="alert" className="form-error">
              <div>{exceptionError}</div>
              <button type="button" className="btn btn-sm" onClick={refreshExceptions}>
                {t('common.retry')}
              </button>
            </div>
          )}

          {!exceptionError && exceptionLoading && (
            <div style={{ padding: 12, fontSize: 13, opacity: 0.6 }}>
              {t('common.loading')}
            </div>
          )}

          {!exceptionError && !exceptionLoading && (
            <>
              <DataTable
                rowKey="exception_id"
                columns={exceptionColumns}
                data={exceptionItems}
                onRowClick={openExceptionDetail}
                emptyMessage={t('shipyardAcceptance.exception.list.empty')}
                exportable={false}
              />
              {exceptionItems.length > 0
                && exceptionItems.length < exceptionTotal
                && exceptionLimit < EXCEPTION_MAX_LIMIT && (
                  <div style={{ marginTop: 8, display: 'flex', justifyContent: 'flex-end' }}>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={loadMoreExceptions}
                    >
                      {t('shipyardAcceptance.exception.list.loadMore')}
                    </button>
                  </div>
                )}
            </>
          )}
        </section>
      )}

      {exceptionDetailState && (
        <Modal
          title={t('shipyardAcceptance.exception.detail.title', {
            manifestNo: exceptionDetail?.manifest_no || '—',
          })}
          onClose={closeExceptionDetail}
          size="wide"
        >
          {exceptionDetailState.loading && <div>{t('common.loading')}</div>}
          {!exceptionDetailState.loading && exceptionDetailState.error && (
            <div role="alert" className="form-error">
              {exceptionDetailState.error}
            </div>
          )}
          {!exceptionDetailState.loading && !exceptionDetailState.error && (
            <>
              <div
                className="detail-grid detail-grid-2col"
                data-testid="receipt-exception-totals"
              >
                <span className="detail-label">
                  {t('shipyardAcceptance.exception.totals.planned')}
                </span>
                <span className="mono">{displayValue(exceptionTotals.planned)}</span>
                <span className="detail-label">
                  {t('shipyardAcceptance.exception.totals.accepted')}
                </span>
                <span className="mono">{displayValue(exceptionTotals.accepted)}</span>
                <span className="detail-label">
                  {t('shipyardAcceptance.exception.totals.rejected')}
                </span>
                <span className="mono">{displayValue(exceptionTotals.rejected)}</span>
                <span className="detail-label">
                  {t('shipyardAcceptance.exception.totals.received')}
                </span>
                <span className="mono">{displayValue(exceptionTotals.received)}</span>
                <span className="detail-label">
                  {t('shipyardAcceptance.exception.totals.shortDelivery')}
                </span>
                <span className="mono" data-testid="receipt-exception-short-delivery">
                  {isNegativeQuantity(exceptionTotals.short_delivery)
                    // Negative short delivery is over-delivery: label it as such
                    // and never as a shortfall (B30 contract).
                    ? t('shipyardAcceptance.exception.detail.overDelivery', {
                      quantity: String(exceptionTotals.short_delivery).replace(/^-/, ''),
                    })
                    : displayValue(exceptionTotals.short_delivery)}
                </span>
              </div>

              <div className="detail-grid detail-grid-2col">
                <span className="detail-label">
                  {t('shipyardAcceptance.exception.detail.note')}
                </span>
                <span>{displayValue(exceptionDetail?.note)}</span>
                <span className="detail-label">
                  {t('shipyardAcceptance.exception.detail.closedAt')}
                </span>
                <span className="mono">{formatDateTime(exceptionDetail?.closed_at)}</span>
                <span className="detail-label">
                  {t('shipyardAcceptance.exception.detail.closedBy')}
                </span>
                <span>{displayValue(exceptionDetail?.closed_by)}</span>
              </div>

              <h4>{t('shipyardAcceptance.exception.detail.materialLines')}</h4>
              {exceptionMaterialLines.length > 0 ? (
                <div className="data-table-wrapper" style={{ overflowX: 'auto' }}>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>{t('shipyardAcceptance.columns.deliveryNoteNo')}</th>
                        <th>{t('shipyardAcceptance.itemColumns.material_code')}</th>
                        <th>{t('shipyardAcceptance.itemColumns.item_spec')}</th>
                        <th>{t('shipyardAcceptance.exception.totals.planned')}</th>
                        <th>{t('shipyardAcceptance.exception.totals.accepted')}</th>
                        <th>{t('shipyardAcceptance.exception.totals.rejected')}</th>
                        <th>{t('shipyardAcceptance.itemColumns.unqualified_reason')}</th>
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {exceptionMaterialLines.map((line, index) => (
                        <tr key={line?.line_id ?? `material-${index}`}>
                          <td className="mono">{displayValue(line?.delivery_note_no)}</td>
                          <td className="mono">{displayValue(line?.material_code)}</td>
                          <td className="mono">{displayValue(line?.item_spec)}</td>
                          <td className="mono">{displayValue(line?.planned_quantity)}</td>
                          <td className="mono">{displayValue(line?.accepted_quantity)}</td>
                          <td className="mono">{displayValue(line?.rejected_quantity)}</td>
                          <td>{displayValue(line?.rejected_reason)}</td>
                          <td>
                            {exceptionDetail?.status === 'OPEN' && line?.line_id && (
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() => openLineEdit(line)}
                              >
                                {t('shipyardAcceptance.exception.lineEdit.action')}
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="settings-note">
                  {t('shipyardAcceptance.exception.detail.emptyMaterial')}
                </p>
              )}

              <h4>{t('shipyardAcceptance.exception.detail.ticketLines')}</h4>
              {exceptionTicketLines.length > 0 ? (
                <div className="data-table-wrapper" style={{ overflowX: 'auto' }}>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>{t('shipyardAcceptance.exception.columns.ticket')}</th>
                        <th>{t('shipyardAcceptance.exception.totals.received')}</th>
                        <th>{t('shipyardAcceptance.exception.columns.shortageStatus')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {exceptionTicketLines.map((line, index) => (
                        <tr key={line?.line_id ?? `ticket-${index}`}>
                          <td className="mono">{displayValue(line?.ticket_id)}</td>
                          <td className="mono">{displayValue(line?.received_quantity)}</td>
                          <td>{displayValue(line?.shortage_status)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="settings-note">
                  {t('shipyardAcceptance.exception.detail.emptyTicket')}
                </p>
              )}
            </>
          )}
        </Modal>
      )}

      {lineEdit && (
        <Modal
          title={t('shipyardAcceptance.exception.lineEdit.title', {
            deliveryNoteNo: lineEdit.delivery_note_no || '—',
          })}
          onClose={dismissLineEdit}
          footer={(
            <>
              <button
                type="button"
                className="btn"
                onClick={dismissLineEdit}
                disabled={lineBusy}
              >
                {t('common.cancel')}
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={submitLineEdit}
                disabled={lineBusy}
              >
                {lineBusy
                  ? t('shipyardAcceptance.exception.lineEdit.submitting')
                  : t('shipyardAcceptance.exception.lineEdit.submit')}
              </button>
            </>
          )}
        >
          <p className="settings-note">
            {t('shipyardAcceptance.exception.lineEdit.hint')}
          </p>
          {lineError && (
            <div role="alert" className="form-error">
              {lineError}
            </div>
          )}
          <div className="detail-grid detail-grid-2col">
            <span className="detail-label">
              {t('shipyardAcceptance.exception.totals.planned')}
            </span>
            <span className="mono">{displayValue(lineEdit.planned_quantity)}</span>
          </div>
          <label>
            <span>{t('shipyardAcceptance.exception.lineEdit.accepted')}</span>
            <input
              type="text"
              className="form-input"
              inputMode="decimal"
              aria-label={t('shipyardAcceptance.exception.lineEdit.accepted')}
              value={lineAccepted}
              onChange={(event) => setLineAccepted(event.target.value)}
            />
          </label>
          <label>
            <span>{t('shipyardAcceptance.exception.lineEdit.rejected')}</span>
            <input
              type="text"
              className="form-input"
              inputMode="decimal"
              aria-label={t('shipyardAcceptance.exception.lineEdit.rejected')}
              value={lineRejected}
              onChange={(event) => setLineRejected(event.target.value)}
            />
          </label>
          <label>
            <span>{t('shipyardAcceptance.exception.lineEdit.reason')}</span>
            <textarea
              className="form-input"
              aria-label={t('shipyardAcceptance.exception.lineEdit.reason')}
              placeholder={t('shipyardAcceptance.exception.lineEdit.reasonPlaceholder')}
              value={lineReason}
              onChange={(event) => setLineReason(event.target.value)}
            />
          </label>
        </Modal>
      )}

      {closeTarget && (
        <Modal
          title={t('shipyardAcceptance.exception.close.title', {
            manifestNo: closeTarget.manifest_no || '—',
          })}
          onClose={dismissCloseException}
          footer={(
            <>
              <button
                type="button"
                className="btn"
                onClick={dismissCloseException}
                disabled={closeBusy}
              >
                {t('common.cancel')}
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={submitCloseException}
                disabled={closeBusy}
              >
                {closeBusy ? t('common.loading') : t('shipyardAcceptance.exception.close.confirm')}
              </button>
            </>
          )}
        >
          <p className="settings-note">{t('shipyardAcceptance.exception.close.note')}</p>
          {closeError && (
            <div role="alert" className="form-error">
              {closeError}
            </div>
          )}
          <fieldset>
            <legend>{t('shipyardAcceptance.exception.close.resolution')}</legend>
            {EXCEPTION_RESOLUTIONS.map((code) => (
              <label key={code} style={{ display: 'block' }}>
                <input
                  type="radio"
                  name="receipt-exception-resolution"
                  value={code}
                  checked={closeResolution === code}
                  onChange={() => setCloseResolution(code)}
                  disabled={closeBusy}
                />
                <span>{t(`shipyardAcceptance.exception.resolution.${code}`)}</span>
              </label>
            ))}
          </fieldset>
          <label style={{ display: 'block' }}>
            <span>{t('shipyardAcceptance.exception.close.noteLabel')}</span>
            <textarea
              className="input"
              aria-label={t('shipyardAcceptance.exception.close.noteLabel')}
              value={closeNote}
              placeholder={t('shipyardAcceptance.exception.close.notePlaceholder')}
              onChange={(event) => setCloseNote(event.target.value)}
              disabled={closeBusy}
              rows={3}
              style={{ width: '100%' }}
            />
          </label>
        </Modal>
      )}

      {backfillConfirmOpen && (
        <Modal
          title={t('shipyardAcceptance.exception.backfill.action')}
          onClose={() => {
            if (!backfillBusy) setBackfillConfirmOpen(false);
          }}
          footer={(
            <>
              <button
                type="button"
                className="btn"
                onClick={() => setBackfillConfirmOpen(false)}
                disabled={backfillBusy}
              >
                {t('common.cancel')}
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={runBackfill}
                disabled={backfillBusy}
              >
                {backfillBusy
                  ? t('common.loading')
                  : t('shipyardAcceptance.exception.backfill.confirmYes')}
              </button>
            </>
          )}
        >
          <p className="settings-note">
            {t('shipyardAcceptance.exception.backfill.confirm')}
          </p>
        </Modal>
      )}

      {detailState && (
        <Modal
          title={t('shipyardAcceptance.detail.title', {
            deliveryNoteNo: detailSheet?.delivery_note_no || '—',
          })}
          onClose={closeDetail}
          size="wide"
          footer={
            !detailState.loading && !detailState.error && detailSheet
              ? (
                editing ? (
                  <>
                    <button className="btn" onClick={cancelEdit} disabled={editBusy}>
                      {t('shipyardAcceptance.edit.cancel')}
                    </button>
                    <button className="btn btn-primary" onClick={saveEdit} disabled={editBusy}>
                      {editBusy
                        ? t('shipyardAcceptance.edit.saving')
                        : t('shipyardAcceptance.edit.save')}
                    </button>
                  </>
                ) : (
                  <>
                    <button className="btn" onClick={openDiff} disabled={diffLoading}>
                      {diffLoading
                        ? t('shipyardAcceptance.diff.loading')
                        : t('shipyardAcceptance.diff.action')}
                    </button>
                    {canWrite && (
                      <button className="btn" onClick={startEdit}>
                        {t('shipyardAcceptance.edit.action')}
                      </button>
                    )}
                  </>
                )
              )
              : null
          }
        >
          {detailState.loading && <div>{t('common.loading')}</div>}
          {!detailState.loading && detailState.error && (
            <div role="alert" className="form-error">
              {detailState.error}
            </div>
          )}
          {!detailState.loading && !detailState.error && detailSheet && (
            <>
              {editNotice && (
                <div
                  className={`shipyard-notice shipyard-notice-${editNotice.type}`}
                  role="status"
                >
                  <span>{editNotice.message}</span>
                </div>
              )}
              {editError && (
                <div role="alert" className="form-error">
                  {editError}
                </div>
              )}

              <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
                <div style={{ flex: '1 1 320px', minWidth: 280 }}>
                  <h3>{t('shipyardAcceptance.detail.image')}</h3>
                  {imageFailed ? (
                    <div className="shipyard-notice shipyard-notice-warning" role="status">
                      <span>{t('shipyardAcceptance.detail.imageFailed')}</span>
                    </div>
                  ) : (
                    <img
                      src={imageSrc}
                      alt={t('shipyardAcceptance.detail.image')}
                      onError={() => setImageFailed(true)}
                      style={{ maxWidth: '100%', borderRadius: 8 }}
                    />
                  )}
                </div>
                <div style={{ flex: '1 1 360px', minWidth: 300 }}>
                  <h3>{t('shipyardAcceptance.detail.fields')}</h3>
                  <div className="detail-grid detail-grid-2col">
                    <span className="detail-label">
                      {t('shipyardAcceptance.detail.ocrStatus')}
                    </span>
                    <span><OcrBadge status={detailSheet.ocr_status} /></span>
                    <span className="detail-label">
                      {t('shipyardAcceptance.detail.matchedManifest')}
                    </span>
                    <span className="mono">
                      {manifestLabel(detailSheet.manifest_id)}
                    </span>
                  </div>
                  {editing ? (
                    <div className="detail-grid detail-grid-2col">
                      {FIELD_KEYS.map((key) => {
                        const label = t(`shipyardAcceptance.fields.${key}`);
                        return (
                          <Fragment key={key}>
                            <span className="detail-label">{label}</span>
                            {key === 'urgent' ? (
                              <label
                                style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}
                              >
                                <input
                                  type="checkbox"
                                  checked={!!editFields.urgent}
                                  aria-label={label}
                                  disabled={editBusy}
                                  onChange={(event) => setEditFields((previous) => ({
                                    ...previous,
                                    urgent: event.target.checked,
                                  }))}
                                />
                                <span>
                                  {editFields.urgent
                                    ? t('shipyardAcceptance.yes')
                                    : t('shipyardAcceptance.no')}
                                </span>
                              </label>
                            ) : (
                              <input
                                className="input"
                                type="text"
                                value={editFields[key] ?? ''}
                                aria-label={label}
                                disabled={editBusy}
                                onChange={(event) => setEditFields((previous) => ({
                                  ...previous,
                                  [key]: event.target.value,
                                }))}
                              />
                            )}
                          </Fragment>
                        );
                      })}
                    </div>
                  ) : (
                    <ParsedFields fields={detailSheet.parsed?.fields} />
                  )}
                </div>
              </div>

              <h3>{t('shipyardAcceptance.detail.items')}</h3>
              {editing ? (
                editItems.length === 0 ? (
                  <p className="settings-note">
                    {t('shipyardAcceptance.result.emptyItems')}
                  </p>
                ) : (
                  <div className="data-table-wrapper" style={{ overflowX: 'auto' }}>
                    <table className="data-table">
                      <thead>
                        <tr>
                          {ITEM_KEYS.map((key) => (
                            <th key={key}>{t(`shipyardAcceptance.itemColumns.${key}`)}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {editItems.map((row, index) => (
                          <tr key={index}>
                            {ITEM_KEYS.map((key) => {
                              const label = `${t(`shipyardAcceptance.itemColumns.${key}`)} `
                                + `${index + 1}`;
                              return (
                                <td key={key}>
                                  <input
                                    className="input"
                                    type={QUANTITY_KEYS.has(key) ? 'number' : 'text'}
                                    value={row[key] ?? ''}
                                    aria-label={label}
                                    disabled={editBusy}
                                    onChange={(event) => updateEditItem(
                                      index,
                                      key,
                                      event.target.value,
                                    )}
                                    style={{
                                      width: '100%',
                                      minWidth: QUANTITY_KEYS.has(key) ? 72 : 100,
                                    }}
                                  />
                                </td>
                              );
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )
              ) : (
                <ParsedItems items={detailSheet.parsed?.items} />
              )}

              {editing && (
                <div className="form-group" style={{ marginTop: 12 }}>
                  <label>
                    <span>{t('shipyardAcceptance.edit.revisionNote')}</span>
                    <textarea
                      className="input"
                      value={editNote}
                      aria-label={t('shipyardAcceptance.edit.revisionNote')}
                      disabled={editBusy}
                      onChange={(event) => setEditNote(event.target.value)}
                      placeholder={t('shipyardAcceptance.edit.revisionNotePlaceholder')}
                      rows={2}
                      style={{ width: '100%', resize: 'vertical' }}
                    />
                  </label>
                  <p className="settings-note">
                    {t('shipyardAcceptance.edit.noteCounter', {
                      count: Array.from(editNote).length,
                    })}
                  </p>
                </div>
              )}

              <h3>{t('shipyardAcceptance.detail.warnings')}</h3>
              <WarningsList
                warnings={detailSheet.parsed?.warnings}
                ocrStatus={detailSheet.ocr_status}
              />

              {diffOpen && (
                <section aria-label={t('shipyardAcceptance.diff.title')}>
                  <h3>{t('shipyardAcceptance.diff.title')}</h3>
                  {diffLoading && (
                    <p className="settings-note">{t('common.loading')}</p>
                  )}
                  {!diffLoading && diffError && (
                    <div role="alert" className="form-error">
                      {diffError}
                    </div>
                  )}
                  {!diffLoading && !diffError && diffData && (
                    <>
                      <div
                        className="detail-grid detail-grid-2col"
                        data-testid="acceptance-diff-totals"
                      >
                        <span className="detail-label">
                          {t('shipyardAcceptance.diff.totals.manifestQuantity')}
                        </span>
                        <span className="mono">
                          {displayValue(diffData.totals?.manifest_quantity)}
                        </span>
                        <span className="detail-label">
                          {t('shipyardAcceptance.diff.totals.sheetQuantity')}
                        </span>
                        <span className="mono">
                          {displayValue(diffData.totals?.sheet_quantity)}
                        </span>
                        <span className="detail-label">
                          {t('shipyardAcceptance.diff.totals.difference')}
                        </span>
                        <span className="mono">
                          {displayValue(diffData.totals?.difference)}
                        </span>
                        <span className="detail-label">
                          {t('shipyardAcceptance.diff.totals.mismatchCount')}
                        </span>
                        <span>{displayValue(diffData.totals?.mismatch_count)}</span>
                      </div>

                      {diffData.matched_manifest ? (
                        <div className="detail-grid detail-grid-2col">
                          <span className="detail-label">
                            {t('shipyardAcceptance.detail.matchedManifest')}
                          </span>
                          <span className="mono">
                            {displayValue(diffData.matched_manifest.manifest_no)}
                          </span>
                        </div>
                      ) : (
                        <p className="settings-note">
                          {t('shipyardAcceptance.diff.unmatched')}
                        </p>
                      )}

                      {Array.isArray(diffData.warnings) && diffData.warnings.length > 0 && (
                        <>
                          <h4>{t('shipyardAcceptance.diff.warnings')}</h4>
                          <ul>
                            {diffData.warnings.map((warning, index) => (
                              // Backend warnings are free-text sentences, shown verbatim.
                              <li key={`${index}-${warning}`}>{warning}</li>
                            ))}
                          </ul>
                        </>
                      )}

                      {Array.isArray(diffData.comparisons) && diffData.comparisons.length > 0
                        ? (
                          <div
                            className="data-table-wrapper"
                            style={{ overflowX: 'auto', marginTop: 12 }}
                          >
                            <table className="data-table">
                              <thead>
                                <tr>
                                  <th>{t('shipyardAcceptance.diff.columns.type')}</th>
                                  <th>{t('shipyardAcceptance.itemColumns.material_code')}</th>
                                  <th>{t('shipyardAcceptance.itemColumns.item_name')}</th>
                                  <th>{t('shipyardAcceptance.itemColumns.item_spec')}</th>
                                  <th>
                                    {t('shipyardAcceptance.diff.columns.manifestQuantity')}
                                  </th>
                                  <th>
                                    {t('shipyardAcceptance.diff.columns.sheetQuantity')}
                                  </th>
                                  <th>{t('shipyardAcceptance.diff.columns.difference')}</th>
                                </tr>
                              </thead>
                              <tbody>
                                {diffData.comparisons.map((row, index) => {
                                  const meta = DIFF_TYPE_META[row?.type];
                                  // Quantities are contract strings with three
                                  // decimals; render them verbatim so no local
                                  // number formatting can change them.
                                  return (
                                    <tr key={row?.key
                                      ?? `${row?.material_code ?? ''}|${index}`}
                                    >
                                      <td>
                                        <span className={`tag ${meta ? meta.tag : 'tag-gray'}`}>
                                          {meta ? t(meta.labelKey) : displayValue(row?.type)}
                                        </span>
                                      </td>
                                      <td className="mono">
                                        {displayValue(row?.material_code)}
                                      </td>
                                      <td>{displayValue(row?.item_name)}</td>
                                      <td className="mono">{displayValue(row?.item_spec)}</td>
                                      <td className="mono">
                                        {displayValue(row?.manifest_quantity)}
                                      </td>
                                      <td className="mono">
                                        {displayValue(row?.sheet_quantity)}
                                      </td>
                                      <td className="mono">{displayValue(row?.difference)}</td>
                                    </tr>
                                  );
                                })}
                              </tbody>
                            </table>
                          </div>
                        )
                        : (
                          <p className="settings-note">
                            {t('shipyardAcceptance.diff.empty')}
                          </p>
                        )}
                    </>
                  )}
                </section>
              )}
            </>
          )}
        </Modal>
      )}
    </div>
  );
}
