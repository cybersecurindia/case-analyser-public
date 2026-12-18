// Client-side decoding used ONLY for the live example next to the time-format picker (the preview rows and every
// accepted record are decoded by the engine). Kept in step with the engine's format names.
export const TS_FORMATS: { id: string; label: string }[] = [
  { id: 'unix_s', label: 'Unix seconds (1970)' },
  { id: 'unix_ms', label: 'Unix milliseconds (1970)' },
  { id: 'unix_us', label: 'Unix microseconds (1970)' },
  { id: 'unix_ns', label: 'Unix nanoseconds (1970)' },
  { id: 'cocoa_s', label: 'Apple Cocoa seconds (2001)' },
  { id: 'cocoa_ns', label: 'Apple Cocoa nanoseconds (2001)' },
  { id: 'filetime', label: 'Windows FILETIME (100 ns, 1601)' },
  { id: 'webkit_us', label: 'WebKit / Chrome microseconds (1601)' },
  { id: 'iso', label: 'ISO 8601 text' },
  { id: 'rfc2822', label: 'RFC 2822 text (e-mail style)' },
  { id: 'dmy', label: 'Text dd/mm/yyyy hh:mm:ss' },
  { id: 'ymd_slash', label: 'Text yyyy/mm/dd hh:mm:ss' },
];

const COCOA = 978307200;          // 2001-01-01T00:00:00Z
const EPOCH_1601 = 11644473600;   // seconds between 1601-01-01 and 1970-01-01

/** Decode a raw value with a format to an ISO-8601 UTC string, or null when it cannot be decoded / is out of range. */
export function decodeTs(raw: unknown, format: string): string | null {
  if (raw == null || raw === '') return null;
  let secs: number | null = null;
  if (format === 'dmy' || format === 'ymd_slash') {
    const m = format === 'dmy'
      ? String(raw).trim().match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$/)
      : String(raw).trim().match(/^(\d{4})\/(\d{1,2})\/(\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$/);
    if (!m) return null;
    const [y, mo, d] = format === 'dmy' ? [m[3], m[2], m[1]] : [m[1], m[2], m[3]];
    const t = Date.UTC(+y, +mo - 1, +d, +m[4], +m[5], +(m[6] || 0));
    return Number.isNaN(t) ? null : new Date(t).toISOString();
  }
  if (format === 'iso' || format === 'rfc2822') {
    let t = String(raw).trim();
    // ISO text without an offset is read as UTC (as the engine does), not as the browser's local time
    if (format === 'iso' && /^\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d(\.\d+)?)?$/.test(t)) t = `${t.replace(' ', 'T')}Z`;
    const d = new Date(t);
    return Number.isNaN(d.getTime()) ? null : d.toISOString();
  }
  const n = typeof raw === 'number' ? raw : Number(String(raw).trim());
  if (!Number.isFinite(n)) return null;
  switch (format) {
    case 'unix_s': secs = n; break;
    case 'unix_ms': secs = n / 1e3; break;
    case 'unix_us': secs = n / 1e6; break;
    case 'unix_ns': secs = n / 1e9; break;
    case 'cocoa_s': secs = n + COCOA; break;
    case 'cocoa_ns': secs = n / 1e9 + COCOA; break;
    case 'filetime': secs = n / 1e7 - EPOCH_1601; break;
    case 'webkit_us': secs = n / 1e6 - EPOCH_1601; break;
    default: return null;
  }
  // plausible range for device records: 1990 … 2100
  if (secs < 631152000 || secs > 4102444800) return null;
  return new Date(Math.round(secs * 1000)).toISOString();
}

export const fmtIsoUtc = (iso: string | null | undefined) => (iso ? `${iso.replace('T', ' ').replace(/\.\d+Z$|Z$/, '')} UTC` : '—');

export function display(v: unknown): string {
  if (v == null) return '';
  if (typeof v === 'string') return v;
  if (typeof v === 'number' || typeof v === 'boolean') return String(v);
  try { return JSON.stringify(v); } catch { return String(v); }
}
