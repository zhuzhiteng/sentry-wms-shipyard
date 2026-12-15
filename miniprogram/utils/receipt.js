function toNumber(value) {
  const number = Number(value || 0);
  return Number.isFinite(number) ? number : 0;
}

function remainingQuantity(ticket) {
  return Math.max(
    toNumber(ticket?.declared_quantity) - toNumber(ticket?.received_quantity),
    0,
  );
}

function scanProgress(ticket, scans) {
  const expected = toNumber(ticket?.expected_pallet_count);
  const registered = toNumber(ticket?.pallet_count) + (scans?.length || 0);
  const remaining = expected ? Math.max(expected - registered, 0) : null;
  return {
    expected,
    registered,
    remaining,
    text: expected
      ? `${registered} / ${expected} 托`
      : `已登记 ${registered} 托`,
  };
}

function validateReceiptDraft({
  ticket,
  scans,
  quantity,
  differenceReason,
}) {
  if (!ticket) return { ok: false, error: '请先选择收货任务' };
  if (!scans?.length) return { ok: false, error: '请先拍摄并识别吊牌' };

  const remaining = remainingQuantity(ticket);
  const receivedNow = toNumber(quantity);
  if (receivedNow <= 0) {
    return { ok: false, error: '请填写本次实收数量' };
  }
  if (receivedNow > remaining) {
    return {
      ok: false,
      error: `本次实收数量不能超过剩余应收 ${remaining}`,
    };
  }
  if (receivedNow < remaining && !String(differenceReason || '').trim()) {
    return {
      ok: false,
      error: '本次实收少于应收数量，请填写差异原因',
    };
  }

  const progress = scanProgress(ticket, scans);
  if (progress.expected && progress.registered > progress.expected) {
    return {
      ok: false,
      error: `本次识别托盘超过预计数量，预计 ${progress.expected} 托`,
    };
  }

  const willBeComplete = (
    toNumber(ticket.received_quantity) + receivedNow
    >= toNumber(ticket.declared_quantity)
  );
  if (
    willBeComplete
    && progress.expected
    && progress.registered < progress.expected
  ) {
    return {
      ok: false,
      error: `整票数量已到齐，但托盘尚未齐套，还缺 ${progress.expected - progress.registered} 托`,
    };
  }

  return { ok: true, error: '', progress };
}

const MAX_SPLIT_GROUPS = 5;
const SPLIT_SOURCE_EMPTY_CODE = 'ticket_split_would_empty_source';
const SPLIT_VALIDATION_CODES = [
  'pallet_validation_failed',
  'shipyard_validation_error',
  'bin_inactive',
];

function scanBinTarget(scan) {
  const binId = Number(scan?.bin_id || 0);
  if (!binId) return null;
  return { bin_id: binId, location_path: scan.bin_path || '' };
}

/** Group the pallets the receiver moved to another bin, in scan order (D-25). */
function splitGroups(scans, reason) {
  const groups = [];
  const byBin = new Map();
  (scans || []).forEach((scan) => {
    const target = scanBinTarget(scan);
    if (!target) return;
    let group = byBin.get(target.bin_id);
    if (!group) {
      group = {
        bin_id: target.bin_id,
        location_path: target.location_path,
        tag_suffixes: [],
        reason,
      };
      byBin.set(target.bin_id, group);
      groups.push(group);
    }
    group.tag_suffixes.push(scan.suffix);
  });
  return groups;
}

function validateSplitGroups({ groups, differenceReason }) {
  if (!groups?.length) return { ok: true, error: '' };
  if (groups.length > MAX_SPLIT_GROUPS) {
    return {
      ok: false,
      error: `一次最多拆 ${MAX_SPLIT_GROUPS} 个库位，请分批收货`,
    };
  }
  if (!String(differenceReason || '').trim()) {
    return { ok: false, error: '拆到其它库位的托盘必须填写差异原因' };
  }
  return { ok: true, error: '' };
}

/** Local copy for the two split failure families; the backend text is never shown. */
function splitErrorMessage(error) {
  if (!error) return '';
  if (error.code === SPLIT_SOURCE_EMPTY_CODE) {
    return '原票不能全部拆走，请留至少 1 件/1 托';
  }
  if (SPLIT_VALIDATION_CODES.includes(error.code)) {
    return '拆票信息有误，请检查勾选的托盘与库位';
  }
  return '';
}

module.exports = {
  MAX_SPLIT_GROUPS,
  remainingQuantity,
  scanProgress,
  splitErrorMessage,
  splitGroups,
  validateReceiptDraft,
  validateSplitGroups,
};
