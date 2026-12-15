// The mini program always shows Beijing time, no matter what time zone the
// device (or the test process) reports. We deliberately do NOT use
// toLocaleString with `timeZone: 'Asia/Shanghai'`: iOS WeChat ships an
// incomplete Intl implementation and silently ignores that option on some
// models, which would leave the display on the device time zone.
const BEIJING_OFFSET_MS = 8 * 60 * 60 * 1000;

function pad(value) {
  return String(value).padStart(2, '0');
}

// `value` is any Date-parsable ISO-8601 string. The backend serialises its
// TIMESTAMPTZ columns with an explicit offset (or `Z`), so the moment is
// unambiguous and only the display zone is fixed here.
function formatBeijing(value) {
  if (!value) return '';
  const time = new Date(value).getTime();
  if (Number.isNaN(time)) return value;
  const shifted = new Date(time + BEIJING_OFFSET_MS);
  return `${pad(shifted.getUTCMonth() + 1)}-${pad(shifted.getUTCDate())} `
    + `${pad(shifted.getUTCHours())}:${pad(shifted.getUTCMinutes())}`;
}

module.exports = { formatBeijing };
