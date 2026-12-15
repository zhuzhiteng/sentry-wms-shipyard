import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

const NOTE_MAX_CODE_POINTS = 500;

// Backend contract for POST /shipyard/inventory/counts. The raw `error` text is
// never rendered: every known code resolves to localised copy, anything else
// falls back to the generic message.
const ERROR_KEY_BY_CODE = {
  zone_not_found: 'shipyardInventory.count.errors.zoneNotFound',
  role_forbidden: 'shipyardInventory.count.errors.forbidden',
};

function zoneLabel(zone) {
  return [zone?.zone_code, zone?.zone_name].filter(Boolean).join(' / ') || '—';
}

export default function ShipyardCountCreateModal({
  warehouseId,
  zones,
  onClose,
  onCreated,
  onEmpty,
}) {
  const { t } = useTranslation();
  const [zoneId, setZoneId] = useState('');
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const zoneOptions = Array.isArray(zones) ? zones : [];
  const noZones = zoneOptions.length === 0;

  function handleClose() {
    if (busy) return;
    onClose();
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy) return;

    if (!zoneId) {
      setError(t('shipyardInventory.count.errors.zoneRequired'));
      return;
    }
    const trimmed = note.trim();
    if (Array.from(trimmed).length > NOTE_MAX_CODE_POINTS) {
      setError(t('shipyardInventory.count.errors.noteTooLong'));
      return;
    }

    const body = { warehouse_id: Number(warehouseId), zone_id: Number(zoneId) };
    if (trimmed) body.note = trimmed;

    setBusy(true);
    setError('');
    try {
      const response = await api.post('/shipyard/inventory/counts', body);
      let data = null;
      try {
        data = await response.json();
      } catch {
        data = null;
      }
      if (!response?.ok) {
        const key = data?.error ? ERROR_KEY_BY_CODE[data.error] : null;
        setError(key
          ? t(key)
          : response?.status === 403
            ? t('shipyardInventory.count.errors.forbidden')
            : t('shipyardInventory.count.errors.generic'));
        return;
      }
      // An empty snapshot still returns 201 with `lines: []`. There is nothing
      // to count, so the caller shows the "nothing to count" notice instead of
      // opening an empty detail sheet.
      const lines = Array.isArray(data?.lines) ? data.lines : [];
      if (lines.length === 0) {
        onEmpty();
        return;
      }
      onCreated(data.session);
    } catch {
      setError(t('shipyardInventory.count.errors.generic'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={t('shipyardInventory.count.createTitle')}
      onClose={handleClose}
      footer={(
        <>
          <button type="button" className="btn" onClick={handleClose} disabled={busy}>
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            form="shipyard-count-create-form"
            className="btn btn-primary"
            disabled={busy || noZones}
          >
            {busy
              ? t('shipyardInventory.count.createSubmitting')
              : t('shipyardInventory.count.createSubmit')}
          </button>
        </>
      )}
    >
      <form id="shipyard-count-create-form" onSubmit={handleSubmit}>
        <p style={{ marginTop: 0 }}>{t('shipyardInventory.count.createNote')}</p>

        {noZones && (
          <div style={{ fontSize: 13, opacity: 0.6 }}>
            {t('shipyardInventory.count.emptyZones')}
          </div>
        )}

        {!noZones && (
          <>
            <div className="form-group">
              <label htmlFor="shipyard-count-zone">
                {t('shipyardInventory.count.zoneLabel')}
              </label>
              <select
                id="shipyard-count-zone"
                className="form-input"
                value={zoneId}
                onChange={(event) => setZoneId(event.target.value)}
                disabled={busy}
              >
                <option value="">{t('shipyardInventory.count.zonePlaceholder')}</option>
                {zoneOptions.map((zone) => (
                  <option key={zone.zone_id} value={zone.zone_id}>
                    {zoneLabel(zone)}
                  </option>
                ))}
              </select>
            </div>

            <div className="form-group">
              <label htmlFor="shipyard-count-note">
                {t('shipyardInventory.count.noteLabel')}
              </label>
              <textarea
                id="shipyard-count-note"
                className="form-input"
                rows={3}
                value={note}
                placeholder={t('shipyardInventory.count.notePlaceholder')}
                onChange={(event) => setNote(event.target.value)}
                disabled={busy}
              />
            </div>
          </>
        )}

        {error && (
          <div role="alert" className="form-error">
            {error}
          </div>
        )}
      </form>
    </Modal>
  );
}
