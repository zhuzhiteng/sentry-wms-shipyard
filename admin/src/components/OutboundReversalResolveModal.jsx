import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

const NOTE_MAX_CODE_POINTS = 500;

// Map the resolve endpoints' status/code pair to local copy. The backend's
// raw message is deliberately never read or rendered.
function resolveErrorMessage(status, code, t) {
  if (status === 409) {
    return t(
      code === 'reversal_not_active'
        ? 'shipyardOutbound.reverse.resolve.errors.notActive'
        : 'shipyardOutbound.reverse.resolve.errors.generic',
    );
  }
  if (status === 404) {
    return t('shipyardOutbound.reverse.resolve.errors.notFound');
  }
  if (status === 403) {
    return t('shipyardOutbound.reverse.resolve.errors.forbidden');
  }
  return t('shipyardOutbound.reverse.resolve.errors.generic');
}

// The two resolutions share a dialog: `restock` puts the quantity back on the
// floor, `return` cancels the ticket without touching inventory.
export default function OutboundReversalResolveModal({
  reversal,
  action,
  onClose,
  onDone,
}) {
  const { t } = useTranslation();
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const resolve = action === 'restock' ? 'restock' : 'return';

  async function submit() {
    if (busy) return;
    const trimmed = note.trim();
    if ([...trimmed].length > NOTE_MAX_CODE_POINTS) {
      setError(t('shipyardOutbound.reverse.resolve.noteTooLong'));
      return;
    }
    setBusy(true);
    setError('');
    try {
      const response = await api.post(
        `/shipyard/outbound/reversals/${reversal.reversal_id}/${resolve}`,
        trimmed ? { note: trimmed } : {},
      );
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        setError(resolveErrorMessage(response.status, data.error, t));
        return;
      }
      onDone?.(reversal, resolve);
    } catch {
      setError(t('shipyardOutbound.reverse.resolve.errors.generic'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={t(`shipyardOutbound.reverse.${resolve}.title`)}
      onClose={busy ? undefined : onClose}
      footer={(
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {t('common.cancel')}
          </button>
          <button
            className="btn btn-primary"
            onClick={submit}
            disabled={busy}
          >
            {busy
              ? t(`shipyardOutbound.reverse.${resolve}.submitting`)
              : t(`shipyardOutbound.reverse.${resolve}.submit`)}
          </button>
        </>
      )}
    >
      <p className="settings-note">
        {t(`shipyardOutbound.reverse.${resolve}.note`)}
      </p>
      <div className="settings-note">
        <div>
          {t('shipyardOutbound.reverse.ticket')}
          {' '}
          {reversal.ticket_no || '—'}
        </div>
        <div>
          {t('shipyardOutbound.reverse.orderNo')}
          {' '}
          {reversal.outbound_order_no || '—'}
        </div>
      </div>
      <label>
        <span>{t('shipyardOutbound.reverse.resolve.noteLabel')}</span>
        <textarea
          className="input"
          value={note}
          onChange={(event) => {
            setNote(event.target.value);
            setError('');
          }}
          placeholder={t('shipyardOutbound.reverse.resolve.notePlaceholder')}
          aria-label={t('shipyardOutbound.reverse.resolve.noteLabel')}
        />
      </label>
      {error && <div className="shipyard-error-text">{error}</div>}
    </Modal>
  );
}
