import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

const REASON_MAX_CODE_POINTS = 500;

// Backend contract for POST /shipyard/inbound/tickets/<id>/quarantine/release
// (B66 / D-38). The raw backend `error` text is never rendered.
const ERROR_KEY_BY_CODE = {
  quarantine_release_bin_invalid: 'shipyardInventory.quarantine.errors.binInvalid',
  quarantine_release_bin_not_found: 'shipyardInventory.quarantine.errors.binNotFound',
  quarantine_state_conflict: 'shipyardInventory.quarantine.errors.stateConflict',
  ticket_not_found: 'shipyardInventory.quarantine.errors.notFound',
  role_forbidden: 'shipyardInventory.quarantine.errors.forbidden',
};

/**
 * One of the two quarantine exits (D-38): `PASS` returns the stock to a normal
 * bin, `REJECT` sends it back to the factory. `REJECT` needs no bin; `PASS`
 * refuses to send without one.
 */
export default function QuarantineReleaseModal({
  warehouseId,
  ticket,
  decision,
  onClose,
  onReleased,
}) {
  const { t } = useTranslation();
  const isPass = decision === 'PASS';
  const [reason, setReason] = useState('');
  const [bins, setBins] = useState(isPass ? null : []);
  const [binsError, setBinsError] = useState('');
  const [binId, setBinId] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!isPass || !warehouseId) return undefined;
    let cancelled = false;

    // Deferred one microtask so the effect body never calls setState
    // synchronously (react-hooks/set-state-in-effect).
    Promise.resolve().then(() => {
      if (cancelled) return;
      api.get(`/shipyard/inventory/bins?warehouse_id=${warehouseId}`)
        .then(async (response) => {
          if (cancelled) return;
          if (!response?.ok) {
            setBins([]);
            setBinsError(t('shipyardInventory.quarantine.errors.binsLoad'));
            return;
          }
          const data = await response.json();
          if (cancelled) return;
          // D-38: `PASS` must land in a normal area; a quarantine bin is not a
          // legal destination (the backend answers `quarantine_release_bin_invalid`).
          const rows = Array.isArray(data?.bins) ? data.bins : [];
          setBins(rows.filter(
            (bin) => bin.is_active !== false && bin.zone_type !== 'QUARANTINE',
          ));
        })
        .catch(() => {
          if (cancelled) return;
          setBins([]);
          setBinsError(t('shipyardInventory.quarantine.errors.binsLoad'));
        });
    });

    return () => {
      cancelled = true;
    };
  }, [isPass, warehouseId, t]);

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy) return;

    const trimmed = reason.trim();
    if (!trimmed) {
      setError(t('shipyardInventory.quarantine.errors.reasonRequired'));
      return;
    }
    if (Array.from(trimmed).length > REASON_MAX_CODE_POINTS) {
      setError(t('shipyardInventory.quarantine.errors.reasonTooLong'));
      return;
    }
    if (isPass && !binId) {
      setError(t('shipyardInventory.quarantine.errors.binRequired'));
      return;
    }

    setBusy(true);
    setError('');
    const body = { decision, reason: trimmed };
    if (isPass) body.bin_id = Number(binId);
    try {
      const response = await api.post(
        `/shipyard/inbound/tickets/${encodeURIComponent(ticket.ticket_id)}/quarantine/release`,
        body,
      );
      if (!response?.ok) {
        let data = null;
        try {
          data = await response.json();
        } catch {
          data = null;
        }
        const key = data?.error ? ERROR_KEY_BY_CODE[data.error] : null;
        setError(key
          ? t(key)
          : response?.status === 403
            ? t('shipyardInventory.quarantine.errors.forbidden')
            : response?.status === 409
              ? t('shipyardInventory.quarantine.errors.stateConflict')
              : t('shipyardInventory.quarantine.errors.generic'));
        return;
      }
      await response.json();
      onReleased(decision);
    } catch {
      setError(t('shipyardInventory.quarantine.errors.generic'));
    } finally {
      setBusy(false);
    }
  }

  const noOptions = isPass && !binsError && bins !== null && bins.length === 0;

  return (
    <Modal
      title={isPass
        ? t('shipyardInventory.quarantine.passTitle', { ticketNo: ticket.ticket_no })
        : t('shipyardInventory.quarantine.rejectTitle', { ticketNo: ticket.ticket_no })}
      onClose={busy ? undefined : onClose}
      footer={(
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            form="quarantine-release-form"
            className="btn btn-primary"
            disabled={busy || (isPass && (bins === null || noOptions || !!binsError))}
          >
            {busy
              ? t('shipyardInventory.quarantine.submitting')
              : isPass
                ? t('shipyardInventory.quarantine.submitPass')
                : t('shipyardInventory.quarantine.submitReject')}
          </button>
        </>
      )}
    >
      <form id="quarantine-release-form" onSubmit={handleSubmit}>
        <p style={{ marginTop: 0 }}>{t('shipyardInventory.quarantine.note')}</p>

        {ticket.quarantine_reason && (
          <p className="settings-note">
            {t('shipyardInventory.quarantine.reasonIn')}
            {' '}
            {ticket.quarantine_reason}
          </p>
        )}

        {error && (
          <div role="alert" className="form-error">
            {error}
          </div>
        )}

        {isPass && bins === null && !binsError && <div>{t('common.loading')}</div>}

        {isPass && binsError && (
          <div role="alert" className="form-error">
            {binsError}
          </div>
        )}

        {isPass && noOptions && (
          <p className="settings-note">{t('shipyardInventory.quarantine.noBins')}</p>
        )}

        {isPass && bins !== null && bins.length > 0 && (
          <label>
            <span>{t('shipyardInventory.quarantine.bin')}</span>
            <select
              className="form-input"
              aria-label={t('shipyardInventory.quarantine.bin')}
              value={binId}
              onChange={(event) => setBinId(event.target.value)}
            >
              <option value="">{t('shipyardInventory.quarantine.binPlaceholder')}</option>
              {bins.map((bin) => (
                <option key={bin.bin_id} value={bin.bin_id}>
                  {bin.location_path || bin.bin_code}
                </option>
              ))}
            </select>
          </label>
        )}

        <label>
          <span>{t('shipyardInventory.quarantine.reason')}</span>
          <textarea
            className="form-input"
            aria-label={t('shipyardInventory.quarantine.reason')}
            placeholder={t('shipyardInventory.quarantine.reasonPlaceholder')}
            value={reason}
            onChange={(event) => setReason(event.target.value)}
          />
        </label>
      </form>
    </Modal>
  );
}
