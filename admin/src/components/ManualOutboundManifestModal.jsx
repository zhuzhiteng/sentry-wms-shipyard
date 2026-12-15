import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

// Columns of the manual manifest line, in render order. `type`/`inputMode`
// let quantities stay text inputs so trailing zeroes are never mangled by a
// browser number input; the value is sent to the backend as a string.
const COLUMNS = [
  { name: 'ship_no', label: 'shipNo', required: true },
  { name: 'engineering_no', label: 'engineeringNo' },
  { name: 'production_drawing_no', label: 'productionDrawingNo', required: true },
  { name: 'manufacturer_name', label: 'manufacturerName' },
  { name: 'material_code', label: 'materialCode', required: true },
  { name: 'item_name', label: 'itemName', required: true },
  { name: 'item_spec', label: 'itemSpec' },
  { name: 'demand_quantity', label: 'demandQuantity', inputMode: 'decimal' },
  { name: 'unit', label: 'unit' },
  { name: 'demand_date', label: 'demandDate', type: 'date' },
  { name: 'expected_pallet_count', label: 'expectedPalletCount', type: 'number', min: 1 },
];

let nextLineKey = 1;

function emptyLine() {
  const line = { key: nextLineKey };
  nextLineKey += 1;
  for (const column of COLUMNS) line[column.name] = '';
  return line;
}

// A change order starts from the parent manifest's lines copied column by
// column. Numbers arrive JSON-typed (or as decimal strings), so everything is
// stringified: the inputs are text and the payload builder trims strings only.
function lineFromSource(sourceLine) {
  const line = { key: nextLineKey };
  nextLineKey += 1;
  for (const column of COLUMNS) {
    const value = sourceLine[column.name];
    line[column.name] = value === null || value === undefined ? '' : String(value);
  }
  return line;
}

// Map the create endpoint's status codes to local copy. The backend's raw
// message is deliberately never read or rendered.
function manualErrorText(status, t) {
  if (status === 403) return t('shipyardOutbound.manual.errors.forbidden');
  if (status === 409) return t('shipyardOutbound.manual.errors.conflict');
  if (status === 422) return t('shipyardOutbound.manual.errors.invalid');
  return t('shipyardOutbound.manual.errors.generic');
}

// A derived manifest adds two failure modes on top of the manual ones: the
// parent may have been voided meanwhile (409 state conflict) or deleted
// (404). Only the error code decides between the two 409s, never the text.
function changeErrorText(status, code, t) {
  if (status === 409 && code === 'outbound_manifest_state_conflict') {
    return t('shipyardOutbound.change.errors.stateConflict');
  }
  if (status === 404) return t('shipyardOutbound.change.errors.notFound');
  return manualErrorText(status, t);
}

async function responseErrorCode(response) {
  try {
    const body = await response.json();
    return typeof body?.error === 'string' ? body.error : '';
  } catch {
    return '';
  }
}

export default function ManualOutboundManifestModal({
  warehouseId,
  source,
  onCreated,
  onClose,
}) {
  const { t } = useTranslation();
  // `source` is the parent manifest detail when the dialog was opened from a
  // manifest with 「生成变更单」. It is only read to seed the form; the payload
  // never sends anything else from it.
  const changeParent = source?.manifest?.manifest_id ? source.manifest : null;
  const isChange = Boolean(changeParent);
  const [factoryShipmentNo, setFactoryShipmentNo] = useState(
    () => changeParent?.factory_shipment_no || '',
  );
  // The parent's manifest number is deliberately not copied: the new manifest
  // gets its own number (blank = backend generates one), unlike every other
  // header field which follows the parent by default.
  const [manifestNo, setManifestNo] = useState('');
  const [lines, setLines] = useState(() => {
    const sourceLines = Array.isArray(source?.lines) ? source.lines : [];
    return sourceLines.length ? sourceLines.map(lineFromSource) : [emptyLine()];
  });
  const [changeReason, setChangeReason] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  // Identifies the input to mark invalid: { kind: 'header' }, { kind: 'reason' }
  // or { kind: 'line', lineKey, name }. Kept out of the request body.
  const [invalid, setInvalid] = useState(null);
  const shipmentNoRef = useRef(null);
  const reasonRef = useRef(null);
  const fieldRefs = useRef({});

  function requestClose() {
    if (busy) return;
    onClose?.();
  }

  function clearError() {
    setError('');
    setInvalid(null);
  }

  function updateLine(index, name, value) {
    setLines((current) => current.map((line, i) => (
      i === index ? { ...line, [name]: value } : line
    )));
  }

  function addLine() {
    clearError();
    setLines((current) => [...current, emptyLine()]);
  }

  function removeLine(index) {
    clearError();
    setLines((current) => current.filter((_, i) => i !== index));
  }

  function focusLineField(index, name) {
    const line = lines[index];
    if (!line) return;
    fieldRefs.current[`${line.key}:${name}`]?.focus?.();
  }

  function findLineFieldError() {
    for (let index = 0; index < lines.length; index += 1) {
      for (const column of COLUMNS) {
        if (column.required && !lines[index][column.name].trim()) {
          return { index, column };
        }
      }
    }
    return null;
  }

  // Decimal(18,3) semantics: plain digits with at most three decimal places.
  // Rejects exponents/hex and over-precise values before they reach the
  // backend, where they would only surface as an opaque 422.
  const QUANTITY_PATTERN = /^\d+(\.\d{1,3})?$/;

  function findQuantityError() {
    for (let index = 0; index < lines.length; index += 1) {
      const raw = lines[index].demand_quantity.trim();
      if (!QUANTITY_PATTERN.test(raw) || parseFloat(raw) <= 0) return index;
    }
    return -1;
  }

  function findPalletCountError() {
    for (let index = 0; index < lines.length; index += 1) {
      const raw = lines[index].expected_pallet_count.trim();
      if (!raw) continue;
      const value = Number(raw);
      if (!Number.isInteger(value) || value <= 0) return index;
    }
    return -1;
  }

  function validate() {
    if (lines.length === 0) {
      setInvalid(null);
      setError(t('shipyardOutbound.manual.errors.noLines'));
      return false;
    }
    if (!factoryShipmentNo.trim()) {
      setInvalid({ kind: 'header' });
      setError(t('shipyardOutbound.manual.errors.shipmentNoRequired'));
      shipmentNoRef.current?.focus?.();
      return false;
    }
    if (isChange) {
      const reason = changeReason.trim();
      if (!reason || [...reason].length > 500) {
        setInvalid({ kind: 'reason' });
        setError(t(
          reason
            ? 'shipyardOutbound.change.reasonTooLong'
            : 'shipyardOutbound.change.reasonRequired',
        ));
        reasonRef.current?.focus?.();
        return false;
      }
    }
    const missing = findLineFieldError();
    if (missing) {
      setInvalid({
        kind: 'line',
        lineKey: lines[missing.index].key,
        name: missing.column.name,
      });
      setError(t('shipyardOutbound.manual.errors.lineRequired', {
        row: missing.index + 1,
        field: t(`shipyardOutbound.manual.fields.${missing.column.label}`),
      }));
      focusLineField(missing.index, missing.column.name);
      return false;
    }
    const badQuantity = findQuantityError();
    if (badQuantity >= 0) {
      setInvalid({
        kind: 'line',
        lineKey: lines[badQuantity].key,
        name: 'demand_quantity',
      });
      setError(t('shipyardOutbound.manual.errors.quantityPositive', {
        row: badQuantity + 1,
      }));
      focusLineField(badQuantity, 'demand_quantity');
      return false;
    }
    const badPalletCount = findPalletCountError();
    if (badPalletCount >= 0) {
      setInvalid({
        kind: 'line',
        lineKey: lines[badPalletCount].key,
        name: 'expected_pallet_count',
      });
      setError(t('shipyardOutbound.manual.errors.palletCount', {
        row: badPalletCount + 1,
      }));
      focusLineField(badPalletCount, 'expected_pallet_count');
      return false;
    }
    return true;
  }

  function linePayload(line) {
    const payload = {};
    for (const column of COLUMNS) {
      const raw = line[column.name].trim();
      if (!raw) continue;
      payload[column.name] = column.name === 'expected_pallet_count'
        ? Number(raw)
        : raw;
    }
    return payload;
  }

  async function submit() {
    if (busy) return;
    setError('');
    if (!validate()) return;
    const body = {
      warehouse_id: Number(warehouseId),
      factory_shipment_no: factoryShipmentNo.trim(),
    };
    if (manifestNo.trim()) body.manifest_no = manifestNo.trim();
    body.lines = lines.map(linePayload);
    if (isChange) {
      // D-29: the pair is always sent together; the backend answers 400 if only
      // one of them arrives, so the dialog never builds a half-filled pair.
      body.parent_manifest_id = changeParent.manifest_id;
      body.change_reason = changeReason.trim();
    }
    setBusy(true);
    try {
      const response = await api.post('/shipyard/outbound/manual-manifests', body);
      if (!response.ok) {
        if (isChange) {
          setError(changeErrorText(
            response.status,
            await responseErrorCode(response),
            t,
          ));
        } else {
          setError(manualErrorText(response.status, t));
        }
        setBusy(false);
        return;
      }
      const payload = await response.json().catch(() => ({}));
      await onCreated?.(payload, isChange ? { changeReason: changeReason.trim() } : null);
    } catch {
      setError(t('shipyardOutbound.manual.errors.generic'));
      setBusy(false);
    }
  }

  function isLineInvalid(lineKey, name) {
    return (
      invalid?.kind === 'line'
      && invalid.lineKey === lineKey
      && invalid.name === name
    );
  }

  return (
    <Modal
      title={t(
        isChange ? 'shipyardOutbound.change.title' : 'shipyardOutbound.manual.title',
      )}
      onClose={requestClose}
      size="wide"
      footer={(
        <>
          <button className="btn" onClick={requestClose} disabled={busy}>
            {t('common.cancel')}
          </button>
          <button className="btn btn-primary" onClick={submit} disabled={busy}>
            {busy
              ? t(
                isChange
                  ? 'shipyardOutbound.change.submitting'
                  : 'shipyardOutbound.manual.submitting',
              )
              : t(
                isChange
                  ? 'shipyardOutbound.change.submit'
                  : 'shipyardOutbound.manual.submit',
              )}
          </button>
        </>
      )}
    >
      <p className="settings-note">
        {t(
          isChange ? 'shipyardOutbound.change.note' : 'shipyardOutbound.manual.note',
        )}
      </p>
      {error && <div className="form-error">{error}</div>}
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          gap: 16,
          marginBottom: 16,
        }}
      >
        <label
          style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 13 }}
        >
          <span>{t('shipyardOutbound.manual.fields.factoryShipmentNo')}</span>
          <input
            className="input"
            type="text"
            ref={shipmentNoRef}
            value={factoryShipmentNo}
            aria-invalid={invalid?.kind === 'header'}
            onChange={(event) => {
              setFactoryShipmentNo(event.target.value);
              clearError();
            }}
          />
        </label>
        <label
          style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 13 }}
        >
          <span>{t('shipyardOutbound.manual.fields.manifestNo')}</span>
          <input
            className="input"
            type="text"
            value={manifestNo}
            placeholder={t('shipyardOutbound.manual.fields.manifestNoPlaceholder')}
            onChange={(event) => {
              setManifestNo(event.target.value);
              clearError();
            }}
          />
        </label>
      </div>
      {isChange && (
        <label
          style={{
            display: 'flex', flexDirection: 'column', gap: 4, fontSize: 13, marginBottom: 16,
          }}
        >
          <span>{t('shipyardOutbound.change.reason')}</span>
          <textarea
            className="input"
            ref={reasonRef}
            value={changeReason}
            aria-label={t('shipyardOutbound.change.reason')}
            aria-invalid={invalid?.kind === 'reason'}
            placeholder={t('shipyardOutbound.change.reasonPlaceholder')}
            onChange={(event) => {
              setChangeReason(event.target.value);
              clearError();
            }}
          />
        </label>
      )}
      <div className="table-wrap" style={{ overflowX: 'auto' }}>
        <table className="lines-table">
          <thead>
            <tr>
              {COLUMNS.map((column) => (
                <th key={column.name}>
                  {t(`shipyardOutbound.manual.fields.${column.label}`)}
                </th>
              ))}
              <th style={{ width: 72 }} />
            </tr>
          </thead>
          <tbody>
            {lines.map((line, index) => (
              <tr key={line.key}>
                {COLUMNS.map((column) => (
                  <td key={column.name}>
                    <input
                      className="input"
                      type={column.type || 'text'}
                      inputMode={column.inputMode}
                      min={column.min}
                      style={{ minWidth: 84, width: '100%' }}
                      value={line[column.name]}
                      aria-label={`${t(`shipyardOutbound.manual.fields.${column.label}`)} ${index + 1}`}
                      aria-invalid={isLineInvalid(line.key, column.name)}
                      ref={(element) => {
                        fieldRefs.current[`${line.key}:${column.name}`] = element;
                      }}
                      onChange={(event) => {
                        updateLine(index, column.name, event.target.value);
                        clearError();
                      }}
                    />
                  </td>
                ))}
                <td>
                  <button
                    type="button"
                    className="btn btn-sm btn-danger"
                    onClick={() => removeLine(index)}
                    disabled={busy}
                  >
                    {t('shipyardOutbound.manual.removeLine', { row: index + 1 })}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div style={{ marginTop: 12 }}>
        <button type="button" className="btn btn-sm" onClick={addLine} disabled={busy}>
          {t('shipyardOutbound.manual.addLine')}
        </button>
      </div>
    </Modal>
  );
}
