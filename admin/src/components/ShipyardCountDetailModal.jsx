import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

// Mirrors the backend validation on PUT /shipyard/inventory/counts/<id>/lines:
// a counted quantity is optional, but when present it must be >= 0 with at most
// three decimals.
const QUANTITY_PATTERN = /^\d+(\.\d{1,3})?$/;

const ERROR_KEY_BY_CODE = {
  count_lines_incomplete: 'shipyardInventory.count.errors.missingRows',
  count_not_editable: 'shipyardInventory.count.errors.notEditable',
  count_state_conflict: 'shipyardInventory.count.errors.stateConflict',
  count_would_go_negative: 'shipyardInventory.count.errors.wouldGoNegative',
  invalid_count_line: 'shipyardInventory.count.errors.invalidLine',
  zone_not_found: 'shipyardInventory.count.errors.zoneNotFound',
  shipyard_count_not_found: 'shipyardInventory.count.errors.notFound',
  role_forbidden: 'shipyardInventory.count.errors.forbidden',
};

function formatDateTime(value) {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  const pad = (number) => String(number).padStart(2, '0');
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} `
    + `${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`;
}

function zoneLabel(session) {
  return [session?.zone_code, session?.zone_name].filter(Boolean).join(' / ') || '—';
}

// The text typed into the input: the backend sends decimal strings ("5.000")
// and `null` for an uncounted line.
function countedInput(value) {
  if (value === null || value === undefined || value === '') return '';
  return String(value);
}

async function readJson(response) {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

// `count_state_conflict` covers two different situations on approve: the count
// moved on, or one of the tickets is no longer in stock (the backend then sends
// `ticket_no`). Same code, different copy.
function messageForError(t, status, data) {
  const code = data?.error;
  if (code === 'count_lines_incomplete') {
    const missing = Number.isFinite(data?.missing_lines)
      ? data.missing_lines
      : (Array.isArray(data?.line_ids) ? data.line_ids.length : 0);
    return t('shipyardInventory.count.errors.missingRows', { n: missing });
  }
  if (code === 'count_state_conflict' && data?.ticket_no) {
    return t('shipyardInventory.count.errors.ticketOutbound', { ticketNo: data.ticket_no });
  }
  const key = code ? ERROR_KEY_BY_CODE[code] : null;
  if (key) return t(key);
  if (status === 403) return t('shipyardInventory.count.errors.forbidden');
  if (status === 404) return t('shipyardInventory.count.errors.notFound');
  return t('shipyardInventory.count.errors.generic');
}

function missingLineIds(data) {
  return Array.isArray(data?.line_ids) ? data.line_ids : [];
}

export default function ShipyardCountDetailModal({
  countId,
  warehouseId,
  canWrite = false,
  onClose,
  onChanged,
}) {
  const { t } = useTranslation();
  const [state, setState] = useState({ loading: true, session: null, lines: [], error: '' });
  const [drafts, setDrafts] = useState({});
  const [missingIds, setMissingIds] = useState([]);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState(null);
  const [confirmAction, setConfirmAction] = useState(null);

  // Single place that adopts a `{session, lines}` payload: the draft inputs are
  // rebuilt from the server values, so a save can never leave a stale baseline.
  const applyDetail = useCallback((session, lines) => {
    const nextDrafts = {};
    for (const line of lines) nextDrafts[line.line_id] = countedInput(line.counted_quantity);
    setState({ loading: false, session, lines, error: '' });
    setDrafts(nextDrafts);
    setMissingIds([]);
  }, []);

  useEffect(() => {
    let cancelled = false;
    // Deferred one microtask: the effect body must not call setState
    // synchronously (react-hooks/set-state-in-effect).
    Promise.resolve().then(() => {
      if (cancelled) return;
      api.get(`/shipyard/inventory/counts/${countId}?warehouse_id=${warehouseId}`)
        .then(async (response) => {
          if (cancelled) return;
          if (!response?.ok) {
            const data = await readJson(response);
            if (cancelled) return;
            setState({
              loading: false,
              session: null,
              lines: [],
              error: messageForError(t, response?.status, data),
            });
            return;
          }
          const data = await readJson(response);
          if (cancelled) return;
          applyDetail(data?.session ?? null, Array.isArray(data?.lines) ? data.lines : []);
        })
        .catch(() => {
          if (cancelled) return;
          setState({
            loading: false,
            session: null,
            lines: [],
            error: t('shipyardInventory.count.errors.loadFailed'),
          });
        });
    });
    return () => {
      cancelled = true;
    };
  }, [countId, warehouseId, applyDetail, t]);

  const session = state.session;
  const isDraft = session?.status === 'DRAFT';
  const isSubmitted = session?.status === 'SUBMITTED';
  const canCancel = isDraft || isSubmitted;
  // Read-only roles (no inventory write permission) see the sheet but get no
  // editable inputs and no write buttons; the backend would reject them anyway.
  const canEdit = canWrite && isDraft;

  const dirtyLines = state.lines.filter(
    (line) => (drafts[line.line_id] ?? '') !== countedInput(line.counted_quantity),
  );

  function handleDraftChange(lineId, value) {
    setDrafts((current) => ({ ...current, [lineId]: value }));
  }

  async function handleSave() {
    if (busy) return;

    const payload = [];
    for (const line of dirtyLines) {
      const raw = (drafts[line.line_id] ?? '').trim();
      if (raw === '') {
        payload.push({ line_id: line.line_id, counted_quantity: null });
        continue;
      }
      if (!QUANTITY_PATTERN.test(raw)) {
        setError(t('shipyardInventory.count.errors.invalidQuantity'));
        return;
      }
      payload.push({ line_id: line.line_id, counted_quantity: Number(raw) });
    }
    if (payload.length === 0) return;

    setBusy('save');
    setError('');
    setMissingIds([]);
    try {
      const response = await api.put(
        `/shipyard/inventory/counts/${countId}/lines?warehouse_id=${warehouseId}`,
        { lines: payload },
      );
      const data = await readJson(response);
      if (!response?.ok) {
        setError(messageForError(t, response?.status, data));
        setMissingIds(missingLineIds(data));
        return;
      }
      applyDetail(data?.session ?? null, Array.isArray(data?.lines) ? data.lines : []);
      setNotice({ type: 'success', message: t('shipyardInventory.count.saved') });
    } catch {
      setError(t('shipyardInventory.count.errors.generic'));
    } finally {
      setBusy('');
    }
  }

  async function handleSubmitForReview() {
    if (busy) return;
    setBusy('submit');
    setError('');
    setNotice(null);
    setMissingIds([]);
    try {
      const response = await api.post(
        `/shipyard/inventory/counts/${countId}/submit?warehouse_id=${warehouseId}`,
      );
      const data = await readJson(response);
      if (!response?.ok) {
        setError(messageForError(t, response?.status, data));
        setMissingIds(missingLineIds(data));
        return;
      }
      applyDetail(data?.session ?? null, Array.isArray(data?.lines) ? data.lines : []);
      setNotice({ type: 'success', message: t('shipyardInventory.count.submitted') });
      onChanged?.();
    } catch {
      setError(t('shipyardInventory.count.errors.generic'));
    } finally {
      setBusy('');
    }
  }

  async function handleApprove() {
    if (busy) return;
    setBusy('approve');
    setError('');
    setNotice(null);
    try {
      const response = await api.post(
        `/shipyard/inventory/counts/${countId}/approve?warehouse_id=${warehouseId}`,
      );
      const data = await readJson(response);
      if (!response?.ok) {
        setConfirmAction(null);
        setError(messageForError(t, response?.status, data));
        return;
      }
      // The approve response carries `{session, applied, skipped}` with no
      // `lines`; merge the applied variances back so the sheet stays coherent.
      const applied = Array.isArray(data?.applied) ? data.applied : [];
      const byLine = new Map(applied.map((item) => [item.line_id, item]));
      const merged = state.lines.map((line) => {
        const hit = byLine.get(line.line_id);
        return { ...line, variance_quantity: hit ? hit.variance : '0.000' };
      });
      applyDetail(data?.session ?? null, merged);
      setConfirmAction(null);
      setNotice({
        type: 'success',
        message: t('shipyardInventory.count.approveResult', {
          applied: applied.length,
          skipped: Number.isFinite(data?.skipped) ? data.skipped : 0,
        }),
      });
      onChanged?.();
    } catch {
      setConfirmAction(null);
      setError(t('shipyardInventory.count.errors.generic'));
    } finally {
      setBusy('');
    }
  }

  async function handleCancel() {
    if (busy) return;
    setBusy('cancel');
    setError('');
    setNotice(null);
    try {
      const response = await api.post(
        `/shipyard/inventory/counts/${countId}/cancel?warehouse_id=${warehouseId}`,
      );
      const data = await readJson(response);
      if (!response?.ok) {
        setConfirmAction(null);
        setError(messageForError(t, response?.status, data));
        return;
      }
      applyDetail(data?.session ?? null, Array.isArray(data?.lines) ? data.lines : []);
      setConfirmAction(null);
      setNotice({ type: 'success', message: t('shipyardInventory.count.cancelled') });
      onChanged?.();
    } catch {
      setConfirmAction(null);
      setError(t('shipyardInventory.count.errors.generic'));
    } finally {
      setBusy('');
    }
  }

  function handleConfirm() {
    if (confirmAction === 'approve') {
      handleApprove();
      return;
    }
    if (confirmAction === 'cancel') {
      handleCancel();
    }
  }

  const footer = (
    <>
      <button type="button" className="btn" onClick={onClose} disabled={!!busy}>
        {t('common.close')}
      </button>
      {canEdit && dirtyLines.length > 0 && (
        <button type="button" className="btn" onClick={handleSave} disabled={!!busy}>
          {busy === 'save'
            ? t('shipyardInventory.count.saving')
            : t('shipyardInventory.count.save')}
        </button>
      )}
      {canEdit && (
        <button
          type="button"
          className="btn btn-primary"
          onClick={handleSubmitForReview}
          disabled={!!busy}
        >
          {busy === 'submit'
            ? t('shipyardInventory.count.submitting')
            : t('shipyardInventory.count.submit')}
        </button>
      )}
      {canWrite && isSubmitted && (
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => setConfirmAction('approve')}
          disabled={!!busy}
        >
          {busy === 'approve'
            ? t('shipyardInventory.count.approving')
            : t('shipyardInventory.count.approve')}
        </button>
      )}
      {canWrite && canCancel && (
        <button
          type="button"
          className="btn"
          onClick={() => setConfirmAction('cancel')}
          disabled={!!busy}
        >
          {busy === 'cancel'
            ? t('shipyardInventory.count.cancelling')
            : t('shipyardInventory.count.cancel')}
        </button>
      )}
    </>
  );

  const noticeNode = notice && (
    <div className={`shipyard-notice shipyard-notice-${notice.type}`} role="status">
      <span>{notice.message}</span>
      <button type="button" className="btn btn-sm" onClick={() => setNotice(null)}>
        {t('common.close')}
      </button>
    </div>
  );

  return (
    <Modal
      title={t('shipyardInventory.count.detailTitle', { zone: zoneLabel(session) })}
      onClose={busy ? undefined : onClose}
      size="lg"
      footer={state.loading || state.error ? undefined : footer}
    >
      {noticeNode}

      {state.loading && <div>{t('common.loading')}</div>}

      {!state.loading && state.error && (
        <div role="alert" className="form-error">
          {state.error}
        </div>
      )}

      {!state.loading && !state.error && session && (
        <>
          <div className="detail-grid detail-grid-2col">
            <span className="detail-label">{t('shipyardInventory.count.fields.zone')}</span>
            <span>{zoneLabel(session)}</span>
            <span className="detail-label">{t('shipyardInventory.count.fields.status')}</span>
            <span className="mono">{session.status ?? '—'}</span>
            <span className="detail-label">{t('shipyardInventory.count.fields.note')}</span>
            <span>{session.note || '—'}</span>
            <span className="detail-label">{t('shipyardInventory.count.fields.createdBy')}</span>
            <span>{session.created_by || '—'}</span>
            <span className="detail-label">{t('shipyardInventory.count.fields.createdAt')}</span>
            <span className="mono">{formatDateTime(session.created_at)}</span>
            <span className="detail-label">{t('shipyardInventory.count.fields.submittedAt')}</span>
            <span className="mono">{formatDateTime(session.submitted_at)}</span>
            <span className="detail-label">{t('shipyardInventory.count.fields.resolvedAt')}</span>
            <span className="mono">{formatDateTime(session.resolved_at)}</span>
            <span className="detail-label">{t('shipyardInventory.count.fields.lineCount')}</span>
            <span>{session.line_count ?? '—'}</span>
            <span className="detail-label">{t('shipyardInventory.count.fields.varianceCount')}</span>
            <span>{session.variance_count ?? '—'}</span>
          </div>

          {confirmAction && (
            <div className="settings-note" data-testid="count-confirm" style={{ marginTop: 16 }}>
              <p style={{ marginTop: 0 }}>
                {confirmAction === 'approve'
                  ? t('shipyardInventory.count.approveConfirm')
                  : t('shipyardInventory.count.cancelConfirm')}
              </p>
              <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setConfirmAction(null)}
                  disabled={!!busy}
                >
                  {t('shipyardInventory.count.confirmBack')}
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={handleConfirm}
                  disabled={!!busy}
                >
                  {t('shipyardInventory.count.confirmOk')}
                </button>
              </div>
            </div>
          )}

          {error && (
            <div role="alert" className="form-error" style={{ marginTop: 12 }}>
              {error}
            </div>
          )}

          {canEdit && (
            <p style={{ marginBottom: 4, fontSize: 12, opacity: 0.7 }}>
              {t('shipyardInventory.count.countedHint')}
            </p>
          )}

          <h3 style={{ marginTop: 16 }}>{t('shipyardInventory.count.linesTitle')}</h3>

          {state.lines.length === 0 && (
            <div className="empty-state">{t('shipyardInventory.count.createEmptyLines')}</div>
          )}

          {state.lines.length > 0 && (
            <div className="data-table-wrapper">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>{t('shipyardInventory.count.lineColumns.ticketNo')}</th>
                    <th>{t('shipyardInventory.count.lineColumns.location')}</th>
                    <th>{t('shipyardInventory.count.lineColumns.expected')}</th>
                    <th>{t('shipyardInventory.count.lineColumns.counted')}</th>
                    <th>{t('shipyardInventory.count.lineColumns.variance')}</th>
                    <th>{t('shipyardInventory.count.lineColumns.note')}</th>
                  </tr>
                </thead>
                <tbody>
                  {state.lines.map((line) => {
                    const missing = missingIds.includes(line.line_id);
                    return (
                      <tr
                        key={line.line_id}
                        data-testid={`count-line-${line.line_id}`}
                        data-missing={missing ? 'true' : undefined}
                        style={missing ? { background: 'rgba(255, 96, 96, 0.12)' } : undefined}
                      >
                        <td className="mono">{line.ticket_no ?? '—'}</td>
                        <td>{line.location_path || '—'}</td>
                        <td className="mono">{line.expected_quantity ?? '—'}</td>
                        <td>
                          {canEdit ? (
                            <input
                              className="form-input"
                              type="text"
                              inputMode="decimal"
                              aria-label={`${t('shipyardInventory.count.lineColumns.counted')} ${line.ticket_no ?? ''}`}
                              placeholder={t('shipyardInventory.count.countedPlaceholder')}
                              value={drafts[line.line_id] ?? ''}
                              disabled={!!busy}
                              onChange={(event) => handleDraftChange(line.line_id, event.target.value)}
                              onBlur={() => {
                                if ((drafts[line.line_id] ?? '') !== countedInput(line.counted_quantity)) {
                                  handleSave();
                                }
                              }}
                            />
                          ) : (
                            <span className="mono">{line.counted_quantity ?? '—'}</span>
                          )}
                        </td>
                        <td className="mono">{line.variance_quantity ?? '—'}</td>
                        <td>{line.note || '—'}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </Modal>
  );
}
