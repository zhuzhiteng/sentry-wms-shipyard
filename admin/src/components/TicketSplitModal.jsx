import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

const REASON_MAX_CODE_POINTS = 500;

// Backend contract for POST /shipyard/inbound/tickets/<id>/split (B68 / D-44).
// The raw backend `error` text is never rendered.
const ERROR_KEY_BY_CODE = {
  ticket_split_selection_invalid: 'shipyardInventory.split.errors.selectionInvalid',
  ticket_state_conflict: 'shipyardInventory.split.errors.stateConflict',
  ticket_not_found: 'shipyardInventory.split.errors.notFound',
  role_forbidden: 'shipyardInventory.split.errors.forbidden',
};

/**
 * Manual ticket split (D-44): tick the pallets that move to a new ticket. The
 * source ticket keeps the unticked pallets, so selecting every pallet is a
 * local no-go ("cannot empty the ticket"), as is an empty selection.
 */
export default function TicketSplitModal({ ticket, onClose, onSplit }) {
  const { t } = useTranslation();
  const pallets = Array.isArray(ticket?.pallets) ? ticket.pallets : [];
  const [selected, setSelected] = useState([]);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  function toggle(tagSuffix) {
    setSelected((current) => (
      current.includes(tagSuffix)
        ? current.filter((value) => value !== tagSuffix)
        : [...current, tagSuffix]
    ));
  }

  function handleClose() {
    if (busy) return;
    onClose();
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy) return;

    if (selected.length === 0) {
      setError(t('shipyardInventory.split.errors.selectionRequired'));
      return;
    }
    if (pallets.length > 0 && selected.length === pallets.length) {
      setError(t('shipyardInventory.split.errors.selectionAll'));
      return;
    }
    const trimmed = reason.trim();
    if (!trimmed) {
      setError(t('shipyardInventory.split.errors.reasonRequired'));
      return;
    }
    if (Array.from(trimmed).length > REASON_MAX_CODE_POINTS) {
      setError(t('shipyardInventory.split.errors.reasonTooLong'));
      return;
    }

    // Keep the pallet order of the ticket so the payload is deterministic.
    const tagSuffixes = pallets
      .map((pallet) => pallet.tag_suffix)
      .filter((tagSuffix) => selected.includes(tagSuffix));

    setBusy(true);
    setError('');
    try {
      const response = await api.post(
        `/shipyard/inbound/tickets/${encodeURIComponent(ticket.ticket_id)}/split`,
        { tag_suffixes: tagSuffixes, reason: trimmed },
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
            ? t('shipyardInventory.split.errors.forbidden')
            : response?.status === 409
              ? t('shipyardInventory.split.errors.stateConflict')
              : response?.status === 404
                ? t('shipyardInventory.split.errors.notFound')
                : t('shipyardInventory.split.errors.generic'));
        return;
      }
      const data = await response.json();
      onSplit(data);
    } catch {
      setError(t('shipyardInventory.split.errors.generic'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={t('shipyardInventory.split.title', { ticketNo: ticket.ticket_no })}
      onClose={handleClose}
      footer={(
        <>
          <button type="button" className="btn" onClick={handleClose} disabled={busy}>
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            form="ticket-split-form"
            className="btn btn-primary"
            disabled={busy}
          >
            {busy
              ? t('shipyardInventory.split.submitting')
              : t('shipyardInventory.split.submit')}
          </button>
        </>
      )}
    >
      <form id="ticket-split-form" onSubmit={handleSubmit}>
        <p style={{ marginTop: 0 }}>{t('shipyardInventory.split.note')}</p>

        {error && (
          <div role="alert" className="form-error">
            {error}
          </div>
        )}

        <h3 style={{ marginTop: 16 }}>{t('shipyardInventory.split.palletsTitle')}</h3>
        {pallets.length === 0 && (
          <p className="settings-note">{t('shipyardInventory.split.emptyPallets')}</p>
        )}
        {pallets.length > 0 && (
          <div>
            {pallets.map((pallet) => (
              <label
                key={pallet.tag_suffix}
                style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '4px 0' }}
              >
                <input
                  type="checkbox"
                  aria-label={t('shipyardInventory.split.selectPallet', {
                    tagSuffix: pallet.tag_suffix,
                  })}
                  checked={selected.includes(pallet.tag_suffix)}
                  onChange={() => toggle(pallet.tag_suffix)}
                  disabled={busy}
                />
                <span className="mono">{pallet.tag_suffix}</span>
                <span className="mono">{pallet.status || '—'}</span>
              </label>
            ))}
          </div>
        )}

        <label style={{ display: 'block', marginTop: 12 }}>
          <span>{t('shipyardInventory.split.reason')}</span>
          <textarea
            className="form-input"
            aria-label={t('shipyardInventory.split.reason')}
            placeholder={t('shipyardInventory.split.reasonPlaceholder')}
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            disabled={busy}
          />
        </label>
      </form>
    </Modal>
  );
}
