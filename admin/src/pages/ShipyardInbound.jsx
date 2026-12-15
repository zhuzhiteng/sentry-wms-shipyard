import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import DataTable from '../components/DataTable.jsx';
import Modal from '../components/Modal.jsx';
import PageHeader from '../components/PageHeader.jsx';
import { friendlyError } from '../utils/friendlyError.js';
import { useAuth } from '../auth.jsx';
import { useWarehouse } from '../warehouse.jsx';

const MANIFEST_EDIT_ROLES = ['ADMIN', 'SHIPYARD_MANAGER'];

// Backend error codes from api/routes/shipyard/inbound.py,
// api/routes/shipyard/__init__.py and api/services/shipyard/errors.py.
// Anything unmapped falls through to friendlyError(), which never echoes the
// raw backend `error` text.
const ERROR_KEY_BY_CODE = {
  invalid_expected_arrival_date: 'shipyardInbound.errors.invalidExpectedArrivalDate',
  file_too_large: 'shipyardInbound.errors.fileTooLarge',
  unsupported_file_type: 'shipyardInbound.errors.unsupportedFileType',
  unsupported_media_type: 'shipyardInbound.errors.unsupportedFileType',
  duplicate_manifest_file: 'shipyardInbound.errors.duplicateManifestFile',
  empty_file: 'shipyardInbound.errors.emptyFile',
  manifest_parse_failed: 'shipyardInbound.errors.manifestParseFailed',
  manifest_state_conflict: 'shipyardInbound.errors.manifestStateConflict',
  role_forbidden: 'shipyardInbound.errors.forbidden',
  shortage_state_conflict: 'shortage.errors.stateConflict',
  ticket_not_found: 'shortage.errors.notFound',
  shipyard_validation_error: 'shortage.errors.validation',
};

function formatDateTime(value) {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  const pad = (number) => String(number).padStart(2, '0');
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} `
    + `${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
}

function lineIsAbnormal(line) {
  return line.zone_status === 'MISSING' || line.binding?.status !== 'MATCHED';
}

// The list and the detail header share one copy space for manifest states; the
// ticket column needs its own, because a ticket's PARTIAL means "partially
// arrived", not "partially received". Unknown codes still fall back to the raw
// value in both spaces.
function StatusTag({ value, scope = 'status' }) {
  const { t } = useTranslation();
  if (!value) return <span>—</span>;
  return (
    <span className={`shipyard-status shipyard-status-${String(value).toLowerCase()}`}>
      {t(`shipyardInbound.${scope}.${value}`, { defaultValue: value })}
    </span>
  );
}

export default function ShipyardInbound() {
  const { t } = useTranslation();
  const { warehouseId } = useWarehouse();
  const auth = useAuth();
  const canWrite = MANIFEST_EDIT_ROLES.includes(auth?.user?.role);

  const fileRef = useRef(null);
  // Guards the detail load against out-of-order responses when an operator
  // clicks several manifest rows in a row.
  const openRequestRef = useRef(0);
  // Tracks the warehouse the current selection belongs to, so the list effect
  // only clears the preview when the warehouse actually changed (not when the
  // effect re-runs because a translation dependency changed).
  const lastWarehouseRef = useRef(warehouseId);
  const [manifests, setManifests] = useState([]);
  const [selected, setSelected] = useState(null);
  const [file, setFile] = useState(null);
  const [manifestNo, setManifestNo] = useState('');
  const [manufacturerName, setManufacturerName] = useState('');
  const [expectedArrivalDate, setExpectedArrivalDate] = useState('');
  const [dragging, setDragging] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState(null);
  const [voidOpen, setVoidOpen] = useState(false);
  const [voidReason, setVoidReason] = useState('');
  const [voidError, setVoidError] = useState('');
  const [shortageTicket, setShortageTicket] = useState(null);
  const [shortageStatus, setShortageStatus] = useState('REPORTED');
  const [shortageNote, setShortageNote] = useState('');
  const [shortageError, setShortageError] = useState('');
  const [photoTicket, setPhotoTicket] = useState(null);
  // Photo ids whose <img> failed to load. Reset every time the modal opens or
  // the selected manifest changes so one ticket's failures never leak into
  // the next ticket's gallery.
  const [failedPhotoIds, setFailedPhotoIds] = useState({});

  const describeError = useCallback(async (response) => {
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    const key = data?.error ? ERROR_KEY_BY_CODE[data.error] : null;
    if (key) return t(key);
    if (response?.status === 403) return t('shipyardInbound.errors.forbidden');
    return friendlyError(data, t('shipyardInbound.errors.generic'));
  }, [t]);

  const loadList = useCallback(async (isCancelled = () => false) => {
    if (!warehouseId) {
      if (!isCancelled()) {
        setManifests([]);
        setLoading(false);
      }
      return;
    }
    setLoading(true);
    try {
      const response = await api.get(
        `/shipyard/inbound/manifests?warehouse_id=${warehouseId}&limit=200`,
      );
      if (isCancelled()) return;
      if (!response.ok) {
        setNotice({ type: 'error', message: await describeError(response) });
        return;
      }
      const data = await response.json();
      if (!isCancelled()) setManifests(data.manifests || []);
    } catch {
      if (!isCancelled()) {
        setNotice({ type: 'error', message: t('shipyardInbound.errors.generic') });
      }
    } finally {
      if (!isCancelled()) setLoading(false);
    }
  }, [warehouseId, describeError, t]);

  useEffect(() => {
    let cancelled = false;
    // Deferred one microtask so the effect body itself never calls setState
    // synchronously (react-hooks/set-state-in-effect).
    Promise.resolve().then(() => {
      if (cancelled) return;
      if (lastWarehouseRef.current !== warehouseId) {
        lastWarehouseRef.current = warehouseId;
        // The previous warehouse's detail and notices must not stay on screen.
        setSelected(null);
        setNotice(null);
        setPhotoTicket(null);
        setFailedPhotoIds({});
      }
      loadList(() => cancelled);
    });
    return () => {
      cancelled = true;
    };
  }, [loadList, warehouseId]);

  function acceptFile(next) {
    if (!next) return;
    if (!next.name.toLowerCase().endsWith('.xlsx')) {
      setNotice({
        type: 'error',
        message: t('shipyardInbound.errors.unsupportedFileType'),
      });
      return;
    }
    setFile(next);
    setNotice(null);
  }

  async function previewManifest() {
    if (busy || !warehouseId || !file) return;
    setBusy('preview');
    setNotice(null);
    try {
      const form = new FormData();
      form.append('warehouse_id', String(warehouseId));
      form.append('file', file);
      if (manifestNo.trim()) form.append('manifest_no', manifestNo.trim());
      if (manufacturerName.trim()) {
        form.append('manufacturer_name', manufacturerName.trim());
      }
      if (expectedArrivalDate) {
        form.append('expected_arrival_date', expectedArrivalDate);
      }
      const response = await api.postForm(
        '/shipyard/inbound/manifests/preview',
        form,
      );
      if (!response.ok) {
        setNotice({ type: 'error', message: await describeError(response) });
        return;
      }
      const data = await response.json();
      setSelected(data);
      setPhotoTicket(null);
      setFailedPhotoIds({});
      setFile(null);
      setManifestNo('');
      setManufacturerName('');
      setExpectedArrivalDate('');
      if (fileRef.current) fileRef.current.value = '';
      const summary = data.validation?.summary || {};
      const hasBlocking = !!data.validation?.blocking_errors?.length;
      setNotice({
        type: hasBlocking ? 'warning' : 'success',
        message: t('shipyardInbound.upload.success', {
          lines: summary.line_count ?? 0,
          ships: summary.ship_count ?? 0,
          quantity: summary.total_quantity ?? '0',
        }),
      });
      await loadList();
    } catch {
      setNotice({ type: 'error', message: t('shipyardInbound.errors.generic') });
    } finally {
      setBusy('');
    }
  }

  async function openManifest(manifestId) {
    if (busy) return;
    const requestId = openRequestRef.current + 1;
    openRequestRef.current = requestId;
    setBusy(`open-${manifestId}`);
    setNotice(null);
    try {
      const response = await api.get(
        `/shipyard/inbound/manifests/${manifestId}`,
      );
      if (requestId !== openRequestRef.current) return;
      if (!response.ok) {
        setNotice({ type: 'error', message: await describeError(response) });
        return;
      }
      const data = await response.json();
      if (requestId !== openRequestRef.current) return;
      setSelected(data);
      setPhotoTicket(null);
      setFailedPhotoIds({});
    } catch {
      if (requestId === openRequestRef.current) {
        setNotice({ type: 'error', message: t('shipyardInbound.errors.generic') });
      }
    } finally {
      if (requestId === openRequestRef.current) setBusy('');
    }
  }

  async function confirmManifest() {
    if (busy || !selected?.validation?.can_confirm) return;
    setBusy('confirm');
    setNotice(null);
    try {
      const response = await api.post(
        `/shipyard/inbound/manifests/${selected.manifest.manifest_id}/confirm`,
        {},
      );
      if (!response.ok) {
        setNotice({ type: 'error', message: await describeError(response) });
        return;
      }
      const data = await response.json();
      setSelected(data);
      setNotice({
        type: 'success',
        message: t('shipyardInbound.preview.confirmSuccess', {
          manifestNo: data.manifest?.manifest_no || '',
        }),
      });
      await loadList();
    } catch {
      setNotice({ type: 'error', message: t('shipyardInbound.errors.generic') });
    } finally {
      setBusy('');
    }
  }

  function openVoid() {
    setVoidReason('');
    setVoidError('');
    setVoidOpen(true);
  }

  async function submitVoid() {
    if (busy || !selected) return;
    const reason = voidReason.trim();
    if (!reason) {
      setVoidError(t('shipyardInbound.void.reasonRequired'));
      return;
    }
    setBusy('void');
    setVoidError('');
    try {
      const response = await api.post(
        `/shipyard/inbound/manifests/${selected.manifest.manifest_id}/void`,
        { reason },
      );
      if (!response.ok) {
        // The modal is still covering the page, so the failure has to render
        // inside the modal instead of the page-level notice.
        setVoidError(await describeError(response));
        return;
      }
      const data = await response.json();
      setSelected(data);
      setVoidOpen(false);
      setNotice({
        type: 'success',
        message: t('shipyardInbound.void.success', {
          manifestNo: data.manifest?.manifest_no || '',
        }),
      });
      await loadList();
    } catch {
      setVoidError(t('shipyardInbound.errors.generic'));
    } finally {
      setBusy('');
    }
  }

  function openShortage(ticket) {
    setShortageTicket(ticket);
    setShortageStatus('REPORTED');
    setShortageNote('');
    setShortageError('');
  }

  function openPhotos(ticket) {
    setPhotoTicket(ticket);
    setFailedPhotoIds({});
  }

  function closePhotos() {
    setPhotoTicket(null);
    setFailedPhotoIds({});
  }

  function markPhotoFailed(photoId) {
    setFailedPhotoIds((current) => (
      current[photoId] ? current : { ...current, [photoId]: true }
    ));
  }

  async function refreshSelected() {
    const manifestId = selected?.manifest?.manifest_id;
    if (!manifestId) return;
    const requestId = openRequestRef.current + 1;
    openRequestRef.current = requestId;
    try {
      const response = await api.get(
        `/shipyard/inbound/manifests/${manifestId}`,
      );
      if (requestId !== openRequestRef.current) return;
      if (!response.ok) {
        setNotice({
          type: 'error',
          message: t('shortage.errors.refreshFailed'),
        });
        return;
      }
      const data = await response.json();
      if (requestId !== openRequestRef.current) return;
      setSelected(data);
    } catch {
      if (requestId === openRequestRef.current) {
        setNotice({
          type: 'error',
          message: t('shortage.errors.refreshFailed'),
        });
      }
    }
  }

  async function submitShortage() {
    if (busy || !shortageTicket) return;
    const note = shortageNote.trim();
    if (!note) {
      setShortageError(t('shortage.noteRequired'));
      return;
    }
    if ([...note].length > 500) {
      setShortageError(t('shortage.noteTooLong'));
      return;
    }
    setBusy('shortage');
    setShortageError('');
    try {
      const response = await api.put(
        `/shipyard/inbound/tickets/${shortageTicket.ticket_id}/shortage`,
        { status: shortageStatus, note },
      );
      if (!response.ok) {
        // The modal still covers the page, so failures render inside it.
        setShortageError(response.status === 403
          ? t('shortage.errors.forbidden')
          : await describeError(response));
        return;
      }
      const ticketNo = shortageTicket.ticket_no;
      setShortageTicket(null);
      setNotice({
        type: 'success',
        message: t('shortage.success', { ticketNo }),
      });
      await refreshSelected();
    } catch {
      setShortageError(t('shipyardInbound.errors.generic'));
    } finally {
      setBusy('');
    }
  }

  const listColumns = [
    {
      key: 'status',
      label: t('shipyardInbound.columns.status'),
      render: (row) => <StatusTag value={row.status} />,
    },
    { key: 'manifest_no', label: t('shipyardInbound.columns.manifestNo') },
    {
      key: 'expected_arrival_date',
      label: t('shipyardInbound.columns.expectedArrival'),
      render: (row) => row.expected_arrival_date || '—',
    },
    { key: 'line_count', label: t('shipyardInbound.columns.lineCount') },
    { key: 'total_quantity', label: t('shipyardInbound.columns.totalQuantity') },
    { key: 'created_by', label: t('shipyardInbound.columns.createdBy') },
    {
      key: 'created_at',
      label: t('shipyardInbound.columns.createdAt'),
      render: (row) => formatDateTime(row.created_at),
    },
  ];

  const lineColumns = [
    {
      key: 'source_row_no',
      label: t('shipyardInbound.columns.sourceRow'),
      render: (line) => (
        <span className={lineIsAbnormal(line) ? 'shipyard-error-text' : ''}>
          {line.source_row_no}
        </span>
      ),
    },
    { key: 'ship_no', label: t('shipyardInbound.columns.shipNo') },
    {
      key: 'engineering_no',
      label: t('shipyardInbound.columns.engineeringNo'),
      render: (line) => line.engineering_no || '—',
    },
    {
      key: 'production_drawing_no',
      label: t('shipyardInbound.columns.drawingNo'),
      render: (line) => line.production_drawing_no || '—',
    },
    { key: 'item_name', label: t('shipyardInbound.columns.itemName') },
    {
      key: 'item_spec',
      label: t('shipyardInbound.columns.spec'),
      render: (line) => line.item_spec || '—',
    },
    {
      key: 'declared_quantity',
      label: t('shipyardInbound.columns.quantity'),
      render: (line) => `${line.declared_quantity ?? ''} ${line.unit || ''}`.trim(),
    },
    {
      key: 'zone',
      label: t('shipyardInbound.columns.zone'),
      render: (line) => (
        line.suggested_bin?.location_path
          ? <span>{line.suggested_bin.location_path}</span>
          : (
            <span className="shipyard-error-text">
              {t('shipyardInbound.columns.zoneMissing')}
            </span>
          )
      ),
    },
  ];

  const ticketColumns = [
    { key: 'ticket_no', label: t('shipyardInbound.tickets.columns.ticketNo') },
    {
      key: 'declared_quantity',
      label: t('shipyardInbound.tickets.columns.declared'),
      render: (ticket) => ticket.declared_quantity ?? '—',
    },
    {
      key: 'received_quantity',
      label: t('shipyardInbound.tickets.columns.received'),
      render: (ticket) => ticket.received_quantity ?? '—',
    },
    {
      key: 'short_quantity',
      label: t('shipyardInbound.tickets.columns.short'),
      render: (ticket) => ticket.short_quantity ?? '—',
    },
    {
      key: 'on_hand_quantity',
      label: t('shipyardInbound.tickets.columns.onHand'),
      render: (ticket) => ticket.on_hand_quantity ?? '—',
    },
    {
      key: 'pallet_count',
      label: t('shipyardInbound.tickets.columns.pallets'),
      render: (ticket) => ticket.pallet_count ?? '—',
    },
    {
      key: 'location_path_snapshot',
      label: t('shipyardInbound.tickets.columns.location'),
      render: (ticket) => ticket.location_path_snapshot || '—',
    },
    {
      key: 'status',
      label: t('shipyardInbound.tickets.columns.status'),
      render: (ticket) => <StatusTag value={ticket.status} scope="ticketStatus" />,
    },
    {
      key: 'shortage_status',
      label: t('shipyardInbound.tickets.columns.shortageStatus'),
      render: (ticket) => ticket.shortage_status || '—',
    },
    {
      key: 'photos',
      label: t('shipyardInbound.photos.column'),
      render: (ticket) => {
        // B13 delivers tickets[].photos[]; until then the field is absent, so
        // treat undefined exactly like an empty gallery.
        const photos = ticket.photos || [];
        if (!photos.length) return <span>{t('shipyardInbound.photos.none')}</span>;
        return (
          <span className="shipyard-photo-cell">
            <span className="shipyard-photo-count">
              {t('shipyardInbound.photos.count', { photos: photos.length })}
            </span>
            <button
              className="btn btn-sm"
              onClick={() => openPhotos(ticket)}
              disabled={!!busy}
            >
              {t('shipyardInbound.photos.view')}
            </button>
          </span>
        );
      },
    },
    {
      key: 'actions',
      label: t('shipyardInbound.tickets.columns.actions'),
      render: (ticket) => (
        canWrite && Number(ticket.short_quantity) > 0 ? (
          <button
            className="btn btn-sm"
            onClick={() => openShortage(ticket)}
            disabled={!!busy}
          >
            {t('shipyardInbound.tickets.report')}
          </button>
        ) : '—'
      ),
    },
  ];

  const validation = selected?.validation;
  const shortageBusy = busy === 'shortage';
  const blockingErrors = validation?.blocking_errors || [];
  const status = selected?.manifest?.status;

  return (
    <div className="shipyard-page">
      <PageHeader title={t('shipyardInbound.title')}>
        <button
          className="btn"
          onClick={() => loadList()}
          disabled={!warehouseId || loading || !!busy}
        >
          {loading ? t('common.loading') : t('shipyardInbound.refresh')}
        </button>
      </PageHeader>

      {!warehouseId && (
        <div className="shipyard-notice shipyard-notice-warning" role="status">
          <span>{t('shipyardInbound.warehouseRequired')}</span>
        </div>
      )}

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

      {canWrite ? (
        <section className="settings-section">
          <div className="shipyard-section-heading">
            <div>
              <h3>{t('shipyardInbound.upload.title')}</h3>
              <p className="settings-note">{t('shipyardInbound.upload.note')}</p>
            </div>
          </div>

          <div className="shipyard-actions">
            <label>
              <span>{t('shipyardInbound.upload.manifestNo')}</span>
              <input
                className="input"
                value={manifestNo}
                onChange={(event) => setManifestNo(event.target.value)}
                placeholder={t('shipyardInbound.upload.manifestNoPlaceholder')}
                aria-label={t('shipyardInbound.upload.manifestNo')}
              />
            </label>
            <label>
              <span>{t('shipyardInbound.upload.manufacturer')}</span>
              <input
                className="input"
                value={manufacturerName}
                onChange={(event) => setManufacturerName(event.target.value)}
                placeholder={t('shipyardInbound.upload.manufacturerPlaceholder')}
                aria-label={t('shipyardInbound.upload.manufacturer')}
              />
            </label>
            <label>
              <span>{t('shipyardInbound.upload.expectedArrivalDate')}</span>
              <input
                className="input"
                type="date"
                value={expectedArrivalDate}
                onChange={(event) => setExpectedArrivalDate(event.target.value)}
                aria-label={t('shipyardInbound.upload.expectedArrivalDate')}
              />
            </label>
          </div>

          <div
            className={`shipyard-dropzone${dragging ? ' is-dragging' : ''}`}
            onDragEnter={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragOver={(event) => event.preventDefault()}
            onDragLeave={(event) => {
              event.preventDefault();
              setDragging(false);
            }}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              acceptFile(event.dataTransfer.files?.[0]);
            }}
          >
            <input
              ref={fileRef}
              id="shipyard-inbound-file"
              type="file"
              accept=".xlsx"
              onChange={(event) => acceptFile(event.target.files?.[0])}
            />
            <label htmlFor="shipyard-inbound-file">
              <strong>
                {file ? file.name : t('shipyardInbound.upload.dropHint')}
              </strong>
              <span>{t('shipyardInbound.upload.dropNote')}</span>
            </label>
            <button
              className="btn btn-primary"
              onClick={previewManifest}
              disabled={!warehouseId || !file || !!busy}
            >
              {busy === 'preview'
                ? t('shipyardInbound.upload.submitting')
                : t('shipyardInbound.upload.submit')}
            </button>
          </div>
        </section>
      ) : (
        <div className="shipyard-notice shipyard-notice-warning" role="status">
          <span>{t('shipyardInbound.readOnly')}</span>
        </div>
      )}

      <section className="settings-section">
        <div className="shipyard-section-heading">
          <div>
            <h3>{t('shipyardInbound.list.title')}</h3>
            <p className="settings-note">{t('shipyardInbound.list.note')}</p>
          </div>
        </div>
        <DataTable
          columns={listColumns}
          data={manifests}
          rowKey="manifest_id"
          emptyMessage={t('shipyardInbound.list.empty')}
          onRowClick={(row) => openManifest(row.manifest_id)}
        />
      </section>

      {selected && (
        <section className="settings-section">
          <div className="shipyard-section-heading">
            <div>
              <h3>{t('shipyardInbound.preview.title')}</h3>
              <p className="settings-note">
                {t('shipyardInbound.columns.manifestNo')}
                {' '}
                {selected.manifest?.manifest_no}
                {' · '}
                {t('shipyardInbound.columns.status')}
                {' '}
                <StatusTag value={status} />
                {' · '}
                {t('shipyardInbound.columns.expectedArrival')}
                {' '}
                {selected.manifest?.expected_arrival_date || '—'}
                {' · '}
                {t('shipyardInbound.columns.lineCount')}
                {' '}
                {validation?.summary?.line_count ?? 0}
                {' · '}
                {t('shipyardInbound.columns.shipCount')}
                {' '}
                {validation?.summary?.ship_count ?? 0}
                {' · '}
                {t('shipyardInbound.columns.totalQuantity')}
                {' '}
                {validation?.summary?.total_quantity ?? '0'}
              </p>
            </div>
            <div className="shipyard-actions">
              {canWrite && status === 'PARSED' && (
                <button
                  className="btn btn-primary"
                  onClick={confirmManifest}
                  disabled={!validation?.can_confirm || !!busy}
                >
                  {busy === 'confirm'
                    ? t('shipyardInbound.preview.confirming')
                    : t('shipyardInbound.preview.confirm')}
                </button>
              )}
              {canWrite && status === 'PARSED' && (
                <button
                  className="btn"
                  onClick={openVoid}
                  disabled={!!busy}
                >
                  {t('shipyardInbound.preview.void')}
                </button>
              )}
              <a
                className="btn"
                href={`/api/shipyard/inbound/manifests/${selected.manifest?.manifest_id}/file`}
              >
                {t('shipyardInbound.preview.download')}
              </a>
            </div>
          </div>

          {!!blockingErrors.length && (
            <div className="shipyard-warning-list">
              {blockingErrors.map((error) => (
                <div key={error.code}>
                  <strong>
                    {t(`shipyardInbound.blocking.${error.code}`, {
                      defaultValue: t('shipyardInbound.blocking.unknown'),
                    })}
                  </strong>
                  {error.code === 'ZONE_CONFIGURATION_REQUIRED' && (
                    <div>
                      {t('shipyardInbound.preview.zoneMissing', {
                        shipNos: (error.ship_nos
                          || validation?.missing_zone_ship_nos
                          || []).join('、'),
                      })}
                    </div>
                  )}
                  {error.code === 'BINDING_CONFIGURATION_REQUIRED' && (
                    <div>
                      <div>
                        {t('shipyardInbound.preview.bindingMissing', {
                          rows: validation?.binding_error_count
                            ?? (error.lines || []).length,
                        })}
                      </div>
                      <ul>
                        {(error.lines || []).map((line) => (
                          <li key={`${line.source_row_no}-${line.production_drawing_no}`}>
                            {t('shipyardInbound.preview.bindingLine', {
                              row: line.source_row_no,
                              shipNo: line.ship_no,
                              drawingNo: line.production_drawing_no || '—',
                            })}
                            {' · '}
                            <code>
                              {t(`shipyardInbound.bindingStatus.${line.status}`, {
                                defaultValue: line.status,
                              })}
                            </code>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              ))}
              <a className="btn btn-sm" href="/shipyard-settings">
                {t('shipyardInbound.preview.openSettings')}
              </a>
            </div>
          )}

          <DataTable
            columns={lineColumns}
            data={selected.lines || []}
            rowKey="line_id"
            emptyMessage={t('shipyardInbound.list.emptyLines')}
          />

          {!!selected.tickets?.length && (
            <div className="shipyard-tickets">
              <div className="shipyard-section-heading">
                <div>
                  <h3>{t('shipyardInbound.tickets.title')}</h3>
                  <p className="settings-note">{t('shipyardInbound.tickets.note')}</p>
                </div>
              </div>
              <DataTable
                columns={ticketColumns}
                data={selected.tickets}
                rowKey="ticket_id"
              />
            </div>
          )}
        </section>
      )}

      {voidOpen && (
        <Modal
          title={t('shipyardInbound.void.title')}
          onClose={() => setVoidOpen(false)}
          footer={(
            <>
              <button className="btn" onClick={() => setVoidOpen(false)}>
                {t('common.cancel')}
              </button>
              <button
                className="btn btn-primary"
                onClick={submitVoid}
                disabled={!!busy}
              >
                {busy === 'void'
                  ? t('shipyardInbound.void.submitting')
                  : t('shipyardInbound.void.submit')}
              </button>
            </>
          )}
        >
          <p className="settings-note">{t('shipyardInbound.void.note')}</p>
          <label>
            <span>{t('shipyardInbound.void.reason')}</span>
            <input
              className="input"
              value={voidReason}
              onChange={(event) => {
                setVoidReason(event.target.value);
                setVoidError('');
              }}
              placeholder={t('shipyardInbound.void.reasonPlaceholder')}
              aria-label={t('shipyardInbound.void.reason')}
            />
          </label>
          {voidError && <div className="shipyard-error-text">{voidError}</div>}
        </Modal>
      )}

      {photoTicket && (
        <Modal
          title={t('shipyardInbound.photos.title')}
          onClose={closePhotos}
          footer={(
            <button className="btn" onClick={closePhotos}>
              {t('common.close')}
            </button>
          )}
        >
          <p className="settings-note">
            {t('shipyardInbound.photos.note', {
              ticketNo: photoTicket.ticket_no || '',
            })}
          </p>
          <div className="shipyard-photo-grid">
            {(photoTicket.photos || []).map((photo) => (
              <figure className="shipyard-photo" key={photo.photo_id}>
                {failedPhotoIds[photo.photo_id] ? (
                  <div className="shipyard-photo-fallback">
                    {t('shipyardInbound.photos.loadFailed')}
                  </div>
                ) : (
                  <img
                    src={`/api/shipyard/photos/${encodeURIComponent(photo.photo_id)}`}
                    alt={
                      photo.file_name
                      || t(`shipyardInbound.photos.kinds.${photo.photo_kind}`, {
                        defaultValue: photo.photo_kind,
                      })
                    }
                    loading="lazy"
                    onError={() => markPhotoFailed(photo.photo_id)}
                  />
                )}
                <figcaption className="shipyard-photo-meta">
                  <strong>
                    {t(`shipyardInbound.photos.kinds.${photo.photo_kind}`, {
                      defaultValue: photo.photo_kind,
                    })}
                  </strong>
                  <div>
                    <span>{t('shipyardInbound.photos.tagSuffix')}</span>
                    {' '}
                    {photo.tag_suffix || '—'}
                  </div>
                  <div>
                    <span>{t('shipyardInbound.photos.uploadedBy')}</span>
                    {' '}
                    {photo.uploaded_by || '—'}
                  </div>
                  <div>
                    <span>{t('shipyardInbound.photos.uploadedAt')}</span>
                    {' '}
                    {formatDateTime(photo.created_at)}
                  </div>
                </figcaption>
              </figure>
            ))}
          </div>
        </Modal>
      )}

      {shortageTicket && (
        <Modal
          title={t('shortage.title')}
          onClose={shortageBusy ? undefined : () => setShortageTicket(null)}
          footer={(
            <>
              <button
                className="btn"
                onClick={shortageBusy ? undefined : () => setShortageTicket(null)}
                disabled={shortageBusy}
              >
                {t('common.cancel')}
              </button>
              <button
                className="btn btn-primary"
                onClick={submitShortage}
                disabled={!!busy}
              >
                {busy === 'shortage'
                  ? t('shortage.submitting')
                  : t('shortage.submit')}
              </button>
            </>
          )}
        >
          <p className="settings-note">{t('shortage.note')}</p>
          <div role="radiogroup" aria-label={t('shortage.status')}>
            <label>
              <input
                type="radio"
                name="shortage-status"
                value="REPORTED"
                checked={shortageStatus === 'REPORTED'}
                onChange={() => setShortageStatus('REPORTED')}
              />
              {t('shortage.statusReported')}
            </label>
            <label>
              <input
                type="radio"
                name="shortage-status"
                value="IN_TRANSIT"
                checked={shortageStatus === 'IN_TRANSIT'}
                onChange={() => setShortageStatus('IN_TRANSIT')}
              />
              {t('shortage.statusInTransit')}
            </label>
          </div>
          <label>
            <span>{t('shortage.noteLabel')}</span>
            <input
              className="input"
              value={shortageNote}
              maxLength={500}
              onChange={(event) => {
                setShortageNote(event.target.value);
                setShortageError('');
              }}
              placeholder={t('shortage.notePlaceholder')}
              aria-label={t('shortage.noteLabel')}
            />
          </label>
          {shortageError && <div className="shipyard-error-text">{shortageError}</div>}
        </Modal>
      )}
    </div>
  );
}
