import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

const REASON_MAX_CODE_POINTS = 500;

// Backend contract for POST /shipyard/inventory/tickets/<id>/move. The raw
// `error` text is never rendered: every known code resolves to localised copy
// and anything else falls back to the generic message.
const ERROR_KEY_BY_CODE = {
  ticket_move_not_allowed: 'shipyardInventory.move.errors.notAllowed',
  ticket_move_noop: 'shipyardInventory.move.errors.noop',
  ticket_not_found: 'shipyardInventory.move.errors.notFound',
  bin_not_found: 'shipyardInventory.move.errors.binNotFound',
  bin_inactive: 'shipyardInventory.move.errors.binInactive',
  role_forbidden: 'shipyardInventory.move.errors.forbidden',
  'Permission denied': 'shipyardInventory.move.errors.forbidden',
};

function optionLabel(bin) {
  return bin.location_path || bin.bin_code;
}

function buildGroups(options, t) {
  const groups = [];
  const byZone = new Map();
  for (const bin of options) {
    const key = String(bin.zone_id);
    let group = byZone.get(key);
    if (!group) {
      // B45: a STAGING zone is labelled "staging area" instead of its free-form
      // name; the option text itself stays `location_path` (25-F).
      group = {
        key,
        label: bin.zone_type === 'STAGING'
          ? `${bin.zone_code} - ${t('shipyardInventory.temporary.stagingZone')}`
          : `${bin.zone_code} - ${bin.zone_name}`,
        options: [],
      };
      byZone.set(key, group);
      groups.push(group);
    }
    group.options.push(bin);
  }
  return groups;
}

export default function TicketMoveModal({ warehouseId, ticket, onClose, onMoved }) {
  const { t } = useTranslation();
  const [bins, setBins] = useState(null);
  const [binsError, setBinsError] = useState('');
  const [binId, setBinId] = useState('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [binsNonce, setBinsNonce] = useState(0);
  // B45: `temporary` is three-state on the wire — sent as `true` when the box is
  // ticked, `false` when an existing flag is cleared, and omitted entirely when
  // the operator did not touch it (otherwise a plain move would silently clear
  // somebody else's temporary flag).
  const initiallyTemporary = Boolean(ticket?.temporary_since);
  const [temporaryChecked, setTemporaryChecked] = useState(initiallyTemporary);

  useEffect(() => {
    if (!warehouseId) return undefined;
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
            setBinsError(t('shipyardInventory.move.errors.binsLoad'));
            return;
          }
          const data = await response.json();
          if (cancelled) return;
          setBins(Array.isArray(data?.bins) ? data.bins : []);
        })
        .catch(() => {
          if (cancelled) return;
          setBins([]);
          setBinsError(t('shipyardInventory.move.errors.binsLoad'));
        });
    });

    return () => {
      cancelled = true;
    };
  }, [warehouseId, t, binsNonce]);

  const currentBinId = ticket?.bin_id === null || ticket?.bin_id === undefined
    ? ''
    : String(ticket.bin_id);
  const options = (bins || []).filter(
    (bin) => String(bin.bin_id) !== currentBinId && bin.is_active !== false,
  );
  const groups = buildGroups(options, t);
  const noOptions = !binsError && bins !== null && options.length === 0;

  // B45 soft prompt: a bin reserved for other vessels is only a warning, never
  // a block — the server owns the rule. Empty `mapped_ship_nos` means "no
  // reservation" and never prompts.
  const selectedBin = (bins || []).find((bin) => String(bin.bin_id) === String(binId));
  const mappedShipNos = Array.isArray(selectedBin?.mapped_ship_nos)
    ? selectedBin.mapped_ship_nos
    : [];
  const binMismatch = !!binId && mappedShipNos.length > 0 && !mappedShipNos.includes(ticket?.ship_no);

  function handleClose() {
    if (busy) return;
    onClose();
  }

  function handleRetryBins() {
    setBinsError('');
    setBins(null);
    setBinsNonce((value) => value + 1);
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy) return;

    const trimmed = reason.trim();
    if (!trimmed) {
      setError(t('shipyardInventory.move.errors.reasonRequired'));
      return;
    }
    if (Array.from(trimmed).length > REASON_MAX_CODE_POINTS) {
      setError(t('shipyardInventory.move.errors.reasonTooLong'));
      return;
    }
    if (!binId) {
      setError(t('shipyardInventory.move.errors.targetRequired'));
      return;
    }

    setBusy(true);
    setError('');
    const body = { bin_id: Number(binId), reason: trimmed };
    if (temporaryChecked !== initiallyTemporary) body.temporary = temporaryChecked;
    try {
      const response = await api.post(
        `/shipyard/inventory/tickets/${ticket.ticket_id}/move`,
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
            ? t('shipyardInventory.move.errors.forbidden')
            : t('shipyardInventory.move.errors.generic'));
        return;
      }
      const data = await response.json();
      onMoved(data);
    } catch {
      setError(t('shipyardInventory.move.errors.generic'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={t('shipyardInventory.move.title', { ticketNo: ticket.ticket_no })}
      onClose={handleClose}
      footer={(
        <>
          <button type="button" className="btn" onClick={handleClose} disabled={busy}>
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            form="ticket-move-form"
            className="btn btn-primary"
            disabled={busy || bins === null || noOptions || !!binsError}
          >
            {busy
              ? t('shipyardInventory.move.submitting')
              : t('shipyardInventory.move.submit')}
          </button>
        </>
      )}
    >
      <form id="ticket-move-form" onSubmit={handleSubmit}>
        <p style={{ marginTop: 0 }}>{t('shipyardInventory.move.note')}</p>

        {bins === null && !binsError && <div>{t('common.loading')}</div>}

        {binsError && (
          <div role="alert" className="form-error">
            <div>{binsError}</div>
            <button
              type="button"
              className="btn btn-sm"
              onClick={handleRetryBins}
              disabled={busy}
            >
              {t('common.retry')}
            </button>
          </div>
        )}

        {noOptions && (
          <div style={{ fontSize: 13, opacity: 0.6 }}>
            {t('shipyardInventory.move.emptyBins')}
          </div>
        )}

        {!binsError && bins !== null && !noOptions && (
          <>
            <div className="form-group">
              <label htmlFor="ticket-move-bin">
                {t('shipyardInventory.move.targetLabel')}
              </label>
              <select
                id="ticket-move-bin"
                className="form-input"
                value={binId}
                onChange={(event) => setBinId(event.target.value)}
                disabled={busy}
              >
                <option value="">{t('shipyardInventory.move.targetPlaceholder')}</option>
                {groups.map((group) => (
                  <optgroup key={group.key} label={group.label}>
                    {group.options.map((bin) => (
                      <option key={bin.bin_id} value={bin.bin_id}>
                        {optionLabel(bin)}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
            </div>

            <div className="form-group">
              <label htmlFor="ticket-move-reason">
                {t('shipyardInventory.move.reasonLabel')}
              </label>
              <textarea
                id="ticket-move-reason"
                className="form-input"
                rows={3}
                value={reason}
                placeholder={t('shipyardInventory.move.reasonPlaceholder')}
                onChange={(event) => setReason(event.target.value)}
                disabled={busy}
              />
            </div>

            <div className="form-group">
              <label htmlFor="ticket-move-temporary" style={{ display: 'flex', gap: 8 }}>
                <input
                  id="ticket-move-temporary"
                  type="checkbox"
                  checked={temporaryChecked}
                  onChange={(event) => setTemporaryChecked(event.target.checked)}
                  disabled={busy}
                />
                <span>{t('shipyardInventory.temporary.checkbox')}</span>
              </label>
              <div style={{ fontSize: 12, opacity: 0.7, marginTop: 4 }}>
                {initiallyTemporary
                  ? t('shipyardInventory.temporary.markedHint')
                  : t('shipyardInventory.temporary.checkboxHint')}
              </div>
            </div>

            {binMismatch && (
              <div className="shipyard-notice shipyard-notice-warning" role="status">
                <strong>{t('shipyardInventory.temporary.binMismatchTitle')}</strong>
                <div style={{ marginTop: 8 }}>
                  {t('shipyardInventory.temporary.binMismatch', {
                    shipNos: mappedShipNos.join(t('shipyardOutbound.listSeparator')),
                  })}
                </div>
              </div>
            )}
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
