import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../api.js';
import Modal from './Modal.jsx';

const REASON_MAX_CODE_POINTS = 500;

// The operator's "same vessel only" choice survives a reload, so a warehouse
// that habitually keeps one vessel per bin does not have to re-tick it on every
// batch. Plain localStorage, read once on mount.
export const SAME_SHIP_STORAGE_KEY = 'shipyardInventory.move.sameShipOnly';

// Backend contract for POST /shipyard/inventory/tickets/<id>/move. The raw
// `error` text is never rendered: every known code resolves to localised copy
// and anything else falls back to the generic message. `ticket_not_found` is
// the code the API actually emits (404); `ticket_move_not_found` is accepted
// as well because that is the name used in the 37-F task book.
const ERROR_KEY_BY_CODE = {
  ticket_move_not_allowed: 'shipyardInventory.batchMove.errors.notAllowed',
  ticket_move_noop: 'shipyardInventory.batchMove.errors.noop',
  ticket_not_found: 'shipyardInventory.batchMove.errors.notFound',
  ticket_move_not_found: 'shipyardInventory.batchMove.errors.notFound',
  bin_not_found: 'shipyardInventory.batchMove.errors.binNotFound',
  bin_inactive: 'shipyardInventory.batchMove.errors.binInactive',
  role_forbidden: 'shipyardInventory.batchMove.errors.forbidden',
  'Permission denied': 'shipyardInventory.batchMove.errors.forbidden',
};

function readSameShipOnly() {
  if (typeof window === 'undefined' || !window.localStorage) return false;
  try {
    return window.localStorage.getItem(SAME_SHIP_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

function persistSameShipOnly(next) {
  if (typeof window === 'undefined' || !window.localStorage) return;
  try {
    window.localStorage.setItem(SAME_SHIP_STORAGE_KEY, next ? '1' : '0');
  } catch {
    // Private mode / storage disabled: the tick still works for this session.
  }
}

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
      // B45: STAGING zones are labelled "staging area"; the option text stays
      // `location_path` (25-F), only the group label changes.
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

function shipNosOf(tickets) {
  const seen = [];
  for (const ticket of tickets) {
    if (ticket?.ship_no && !seen.includes(ticket.ship_no)) seen.push(ticket.ship_no);
  }
  return seen;
}

// Batch ticket move (B37). The backend has no batch endpoint, so this modal
// keeps the selected tickets and calls the single-ticket endpoint once per
// ticket, strictly serially: two concurrent moves on the same warehouse can
// fight over the same row locks, and a serial loop also keeps the "done / total"
// progress honest. Every ticket succeeds or fails on its own; there is no
// all-or-nothing transaction on either side.
export default function TicketBatchMoveModal({ warehouseId, tickets, onClose, onDone }) {
  const { t } = useTranslation();
  // Snapshot the selection: the page clears its checkbox state once the batch
  // finishes, and the failure list must outlive that (task 6: partial failure
  // keeps the modal open with a copyable list).
  const [candidates] = useState(() => (Array.isArray(tickets) ? tickets : []));
  const [bins, setBins] = useState(null);
  const [binsError, setBinsError] = useState('');
  const [binsNonce, setBinsNonce] = useState(0);
  const [binId, setBinId] = useState('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [sameShipOnly, setSameShipOnly] = useState(readSameShipOnly);
  // B45. Batch has no per-ticket temporary state on screen, so the box is
  // one-way: ticked sends `temporary: true` to every selected ticket, unticked
  // omits the field entirely (never `false` — that would clear marks the
  // operator may not even see here).
  const [temporaryChecked, setTemporaryChecked] = useState(false);
  // Reopening the modal with the remembered "same vessel only" must start from
  // a consistent state: same trim as the checkbox handler applies, otherwise a
  // remembered tick would leave other vessels ticked but unclickable.
  const [selected, setSelected] = useState(() => {
    const anchor = candidates[0]?.ship_no || '';
    return candidates
      .filter((ticket) => !readSameShipOnly() || !anchor || ticket.ship_no === anchor)
      .map((ticket) => ticket.ticket_id);
  });
  const [trimNotice, setTrimNotice] = useState('');
  const [mixedOpen, setMixedOpen] = useState(false);
  const [progress, setProgress] = useState({ done: 0, total: 0 });
  const [result, setResult] = useState(null);
  const [copied, setCopied] = useState(false);

  // The first ticket the operator ticked sets the vessel for "same vessel
  // only"; it is the anchor the filter and the auto-trim both use.
  const anchorShipNo = candidates[0]?.ship_no || '';

  useEffect(() => {
    if (!warehouseId) return undefined;
    let cancelled = false;

    // Deferred one microtask: the effect body must not call setState
    // synchronously (react-hooks/set-state-in-effect).
    Promise.resolve().then(() => {
      if (cancelled) return;
      api.get(`/shipyard/inventory/bins?warehouse_id=${warehouseId}`)
        .then(async (response) => {
          if (cancelled) return;
          if (!response?.ok) {
            setBins([]);
            setBinsError(t('shipyardInventory.batchMove.binsLoad'));
            return;
          }
          const data = await response.json();
          if (cancelled) return;
          setBins(Array.isArray(data?.bins) ? data.bins : []);
        })
        .catch(() => {
          if (cancelled) return;
          setBins([]);
          setBinsError(t('shipyardInventory.batchMove.binsLoad'));
        });
    });

    return () => {
      cancelled = true;
    };
  }, [warehouseId, t, binsNonce]);

  const chosenTickets = candidates.filter((ticket) => selected.includes(ticket.ticket_id));
  // A move to the bin the ticket already sits in is a `ticket_move_noop`
  // server-side, so every selected ticket's current bin is excluded from the
  // target list (the union, not just the anchor's).
  const currentBinIds = new Set(
    chosenTickets
      .map((ticket) => (ticket?.bin_id === null || ticket?.bin_id === undefined ? '' : String(ticket.bin_id)))
      .filter(Boolean),
  );
  const options = (bins || []).filter(
    (bin) => !currentBinIds.has(String(bin.bin_id)) && bin.is_active !== false,
  );
  const groups = buildGroups(options, t);
  const noOptions = !binsError && bins !== null && options.length === 0;
  const chosenShipNos = shipNosOf(chosenTickets);

  // B45 soft prompt: warn when the target bin is reserved for other vessels and
  // at least one selected ticket belongs to a different one. Non-blocking; the
  // ticket ship numbers are listed so the operator sees who is affected.
  const selectedBin = (bins || []).find((bin) => String(bin.bin_id) === String(binId));
  const mappedShipNos = Array.isArray(selectedBin?.mapped_ship_nos)
    ? selectedBin.mapped_ship_nos
    : [];
  const mismatchedTickets = mappedShipNos.length > 0 && binId
    ? chosenTickets.filter((ticket) => !mappedShipNos.includes(ticket?.ship_no))
    : [];
  const binMismatch = mismatchedTickets.length > 0;

  function handleClose() {
    if (busy) return;
    onClose();
  }

  function handleRetryBins() {
    setBinsError('');
    setBins(null);
    setBinsNonce((value) => value + 1);
  }

  function toggleTicket(ticketId) {
    if (busy) return;
    setSelected((current) => (
      current.includes(ticketId)
        ? current.filter((id) => id !== ticketId)
        : [...current, ticketId]
    ));
    setMixedOpen(false);
  }

  function handleSameShipChange(event) {
    const next = event.target.checked;
    setSameShipOnly(next);
    persistSameShipOnly(next);
    setTrimNotice('');
    setMixedOpen(false);
    if (!next) return;
    const kept = candidates.filter(
      (ticket) => !anchorShipNo || ticket.ship_no === anchorShipNo,
    );
    const keptIds = kept.map((ticket) => ticket.ticket_id);
    const dropped = selected.filter((id) => !keptIds.includes(id));
    if (dropped.length > 0) {
      setSelected(keptIds.filter((id) => selected.includes(id)));
      setTrimNotice(t('shipyardInventory.batchMove.sameShipTrimmed', {
        shipNo: anchorShipNo || '—',
        count: dropped.length,
      }));
    }
  }

  async function runMove(list) {
    const trimmed = reason.trim();
    const bin = Number(binId);
    setBusy(true);
    setError('');
    setMixedOpen(false);
    setProgress({ done: 0, total: list.length });
    const failures = [];
    let okCount = 0;

    // Serial on purpose: `for ... of` with `await` inside. Never Promise.all
    // here, and no retry: a retried move could double-write the move history
    // if the first attempt actually landed, so a failure is final and shown to
    // the operator instead.
    for (const ticket of list) {
      let message = '';
      try {
        // Awaited inside the loop: see the serial-loop note above.
        const response = await api.post(
          `/shipyard/inventory/tickets/${ticket.ticket_id}/move`,
          temporaryChecked
            ? { bin_id: bin, reason: trimmed, temporary: true }
            : { bin_id: bin, reason: trimmed },
        );
        if (!response?.ok) {
          let data = null;
          try {
            data = await response.json();
          } catch {
            data = null;
          }
          const key = data?.error ? ERROR_KEY_BY_CODE[data.error] : null;
          message = key
            ? t(key)
            : response?.status === 403 || response?.status === 404
              ? t(response.status === 403
                ? 'shipyardInventory.batchMove.errors.forbidden'
                : 'shipyardInventory.batchMove.errors.notFound')
              : t('shipyardInventory.batchMove.errors.generic');
        }
      } catch {
        message = t('shipyardInventory.batchMove.errors.generic');
      }
      if (message) failures.push({ ticketNo: ticket.ticket_no, message });
      else okCount += 1;
      setProgress({ done: okCount + failures.length, total: list.length });
    }

    setResult({ okCount, failures });
    setBusy(false);
    onDone?.({ okCount, failCount: failures.length });
    if (failures.length === 0) onClose();
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy || result) return;

    const trimmed = reason.trim();
    if (!trimmed) {
      setError(t('shipyardInventory.batchMove.errors.reasonRequired'));
      return;
    }
    if (Array.from(trimmed).length > REASON_MAX_CODE_POINTS) {
      setError(t('shipyardInventory.batchMove.errors.reasonTooLong'));
      return;
    }
    if (!binId) {
      setError(t('shipyardInventory.batchMove.errors.targetRequired'));
      return;
    }
    const list = candidates.filter((ticket) => selected.includes(ticket.ticket_id));
    if (list.length === 0) {
      setError(t('shipyardInventory.batchMove.noSelection'));
      return;
    }
    const shipNos = shipNosOf(list);
    if (!sameShipOnly && shipNos.length > 1) {
      // Different vessels in one bin: the system has no mixing check (D-24),
      // so the operator gets one confirmation instead of a block.
      setError('');
      setMixedOpen(true);
      return;
    }
    await runMove(list);
  }

  async function handleCopyFailures() {
    if (!result) return;
    const text = result.failures
      .map((failure) => `${failure.ticketNo}: ${failure.message}`)
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  const footer = result ? (
    <button type="button" className="btn" onClick={handleClose}>
      {t('common.close')}
    </button>
  ) : (
    <>
      <button type="button" className="btn" onClick={handleClose} disabled={busy}>
        {t('common.cancel')}
      </button>
      <button
        type="submit"
        form="ticket-batch-move-form"
        className="btn btn-primary"
        disabled={busy || bins === null || noOptions || !!binsError}
      >
        {busy
          ? t('shipyardInventory.batchMove.submitting', {
            done: progress.done,
            total: progress.total,
          })
          : t('shipyardInventory.batchMove.submit')}
      </button>
    </>
  );

  return (
    <Modal
      title={t('shipyardInventory.batchMove.title', { count: candidates.length })}
      onClose={handleClose}
      size="lg"
      footer={footer}
    >
      {result && (
        <div>
          <div className="shipyard-notice shipyard-notice-success" role="status">
            {result.failures.length === 0
              ? t('shipyardInventory.batchMove.resultAllOk', { count: result.okCount })
              : t('shipyardInventory.batchMove.resultPartial', {
                ok: result.okCount,
                failed: result.failures.length,
              })}
          </div>
          {result.failures.length > 0 && (
            <>
              <h3>
                {t('shipyardInventory.batchMove.failuresTitle', { count: result.failures.length })}
              </h3>
              <textarea
                className="form-input mono"
                readOnly
                rows={Math.min(10, result.failures.length + 1)}
                aria-label={t('shipyardInventory.batchMove.failuresTitle', {
                  count: result.failures.length,
                })}
                value={result.failures
                  .map((failure) => `${failure.ticketNo}: ${failure.message}`)
                  .join('\n')}
              />
              <div style={{ marginTop: 8 }}>
                <button type="button" className="btn btn-sm" onClick={handleCopyFailures}>
                  {copied
                    ? t('shipyardInventory.batchMove.copied')
                    : t('shipyardInventory.batchMove.copyFailures')}
                </button>
              </div>
            </>
          )}
        </div>
      )}

      {!result && (
        <form id="ticket-batch-move-form" onSubmit={handleSubmit}>
          <p style={{ marginTop: 0 }}>{t('shipyardInventory.batchMove.note')}</p>

          <div className="form-group">
            <label htmlFor="batch-move-same-ship" style={{ display: 'flex', gap: 8 }}>
              <input
                id="batch-move-same-ship"
                type="checkbox"
                checked={sameShipOnly}
                onChange={handleSameShipChange}
                disabled={busy}
              />
              <span>{t('shipyardInventory.batchMove.sameShipOnly')}</span>
            </label>
          </div>

          {sameShipOnly && (
            <div style={{ fontSize: 12, opacity: 0.7, marginBottom: 8 }}>
              {t('shipyardInventory.batchMove.sameShipFiltered', {
                shipNo: anchorShipNo || '—',
              })}
            </div>
          )}

          {trimNotice && (
            <div className="shipyard-notice shipyard-notice-warning" role="status">
              {trimNotice}
            </div>
          )}

          <h3>{t('shipyardInventory.batchMove.candidatesTitle', { count: selected.length })}</h3>
          <div className="batch-move-candidates">
            {candidates.map((ticket) => {
              const blocked = sameShipOnly && !!anchorShipNo && ticket.ship_no !== anchorShipNo;
              return (
                <div
                  key={ticket.ticket_id}
                  data-testid={`batch-move-row-${ticket.ticket_no}`}
                  style={{ opacity: blocked ? 0.45 : 1, padding: '4px 0' }}
                >
                  <label style={{ display: 'flex', gap: 8, alignItems: 'baseline' }}>
                    <input
                      type="checkbox"
                      aria-label={t('shipyardInventory.batchMove.candidateRow', {
                        ticketNo: ticket.ticket_no,
                      })}
                      checked={selected.includes(ticket.ticket_id)}
                      disabled={busy || blocked}
                      onChange={() => toggleTicket(ticket.ticket_id)}
                    />
                    <span className="mono">{ticket.ticket_no}</span>
                    <span className="mono">{ticket.ship_no || '—'}</span>
                    <span>{ticket.location_path || '—'}</span>
                  </label>
                </div>
              );
            })}
          </div>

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
              {t('shipyardInventory.batchMove.emptyBins')}
            </div>
          )}

          {!binsError && bins !== null && !noOptions && (
            <>
              <div className="form-group">
                <label htmlFor="batch-move-bin">
                  {t('shipyardInventory.batchMove.targetLabel')}
                </label>
                <select
                  id="batch-move-bin"
                  className="form-input"
                  value={binId}
                  onChange={(event) => setBinId(event.target.value)}
                  disabled={busy}
                >
                  <option value="">{t('shipyardInventory.batchMove.targetPlaceholder')}</option>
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
                <label htmlFor="batch-move-reason">
                  {t('shipyardInventory.batchMove.reasonLabel')}
                </label>
                <textarea
                  id="batch-move-reason"
                  className="form-input"
                  rows={3}
                  value={reason}
                  placeholder={t('shipyardInventory.batchMove.reasonPlaceholder')}
                  onChange={(event) => setReason(event.target.value)}
                  disabled={busy}
                />
              </div>

              <div className="form-group">
                <label htmlFor="batch-move-temporary" style={{ display: 'flex', gap: 8 }}>
                  <input
                    id="batch-move-temporary"
                    type="checkbox"
                    checked={temporaryChecked}
                    onChange={(event) => setTemporaryChecked(event.target.checked)}
                    disabled={busy}
                  />
                  <span>{t('shipyardInventory.temporary.checkbox')}</span>
                </label>
                <div style={{ fontSize: 12, opacity: 0.7, marginTop: 4 }}>
                  {t('shipyardInventory.temporary.checkboxHint')}
                </div>
              </div>

              {binMismatch && (
                <div className="shipyard-notice shipyard-notice-warning" role="status">
                  <strong>{t('shipyardInventory.temporary.binMismatchTitle')}</strong>
                  <div style={{ marginTop: 8 }}>
                    {t('shipyardInventory.temporary.binMismatchBatch', {
                      shipNos: mappedShipNos.join(t('shipyardOutbound.listSeparator')),
                      count: mismatchedTickets.length,
                      ticketShips: shipNosOf(mismatchedTickets)
                        .join(t('shipyardOutbound.listSeparator')),
                    })}
                  </div>
                </div>
              )}
            </>
          )}

          {mixedOpen && (
            <div className="shipyard-notice shipyard-notice-warning" role="alertdialog">
              <strong>{t('shipyardInventory.batchMove.mixedShipsTitle')}</strong>
              <div style={{ marginTop: 8 }}>
                {t('shipyardInventory.batchMove.mixedShipsConfirm', {
                  count: chosenShipNos.length,
                  shipNos: chosenShipNos.join(t('shipyardOutbound.listSeparator')),
                })}
              </div>
              <div style={{ marginTop: 8, display: 'flex', gap: 8 }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setMixedOpen(false)}
                  disabled={busy}
                >
                  {t('shipyardInventory.batchMove.mixedShipsBack')}
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => runMove(chosenTickets)}
                  disabled={busy}
                >
                  {t('shipyardInventory.batchMove.mixedShipsOk')}
                </button>
              </div>
            </div>
          )}

          {error && (
            <div role="alert" className="form-error">
              {error}
            </div>
          )}
        </form>
      )}
    </Modal>
  );
}
