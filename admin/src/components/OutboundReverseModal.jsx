import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

// The backend counts characters, so the limit is measured in code points
// rather than UTF-16 units (an emoji is two units but one character).
const REASON_MAX_CODE_POINTS = 500;

// Map the reverse endpoint's status/code pair to local copy. The backend's
// raw message is deliberately never read or rendered.
function reverseErrorMessage(status, code, t) {
  if (status === 409) {
    if (code === 'outbound_reversal_exists') {
      return t('shipyardOutbound.reverse.errors.exists');
    }
    if (code === 'outbound_task_not_outbound') {
      return t('shipyardOutbound.reverse.errors.notOutbound');
    }
    // The reversal is blocked until the loading itself is undone: the order is
    // LOADED, so the ledger cannot be rolled back yet.
    if (code === 'outbound_order_loaded') {
      return t('shipyardOutbound.reverse.errors.loaded');
    }
    return t('shipyardOutbound.reverse.errors.generic');
  }
  if (status === 404) return t('shipyardOutbound.reverse.errors.notFound');
  if (status === 403) return t('shipyardOutbound.reverse.errors.forbidden');
  return t('shipyardOutbound.reverse.errors.generic');
}

export default function OutboundReverseModal({
  task,
  outboundOrderNo,
  onClose,
  onDone,
}) {
  const { t } = useTranslation();
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit() {
    if (busy) return;
    const trimmed = reason.trim();
    if (!trimmed) {
      setError(t('shipyardOutbound.reverse.reasonRequired'));
      return;
    }
    if ([...trimmed].length > REASON_MAX_CODE_POINTS) {
      setError(t('shipyardOutbound.reverse.reasonTooLong'));
      return;
    }
    setBusy(true);
    setError('');
    try {
      const response = await api.post(
        `/shipyard/outbound/tasks/${task.task_id}/reverse`,
        { reason: trimmed },
      );
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        setError(reverseErrorMessage(response.status, data.error, t));
        return;
      }
      onDone?.(task);
    } catch {
      setError(t('shipyardOutbound.reverse.errors.generic'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={t('shipyardOutbound.reverse.title')}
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
              ? t('shipyardOutbound.reverse.submitting')
              : t('shipyardOutbound.reverse.submit')}
          </button>
        </>
      )}
    >
      <p className="settings-note">{t('shipyardOutbound.reverse.note')}</p>
      <div className="settings-note">
        <div>
          {t('shipyardOutbound.reverse.ticket')}
          {' '}
          {task.ticket_no || '—'}
        </div>
        <div>
          {t('shipyardOutbound.reverse.orderNo')}
          {' '}
          {outboundOrderNo || '—'}
        </div>
        <div>
          {t('shipyardOutbound.reverse.location')}
          {' '}
          {task.location_path_snapshot || '—'}
        </div>
      </div>
      <label>
        <span>{t('shipyardOutbound.reverse.reason')}</span>
        <textarea
          className="input"
          value={reason}
          onChange={(event) => {
            setReason(event.target.value);
            setError('');
          }}
          placeholder={t('shipyardOutbound.reverse.reasonPlaceholder')}
          aria-label={t('shipyardOutbound.reverse.reason')}
        />
      </label>
      {error && <div className="shipyard-error-text">{error}</div>}
    </Modal>
  );
}
