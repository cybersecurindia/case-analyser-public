import { useSyncExternalStore } from 'react';

// ---- time-zone display setting (UTC default, browser local time, or the case time zone) ----
export type TzMode = 'utc' | 'local' | 'case';
let tzMode: TzMode = (() => {
  try { const v = localStorage.getItem('ca.tz'); return v === 'local' || v === 'case' ? v : 'utc'; } catch { return 'utc'; }
})();
/** IANA name (or 'UTC+05:30') of the open case's display zone - set by features/tz (GET /cases/{c}/timezone). */
let caseTz = 'UTC';
const tzListeners = new Set<() => void>();
const emit = () => tzListeners.forEach((l) => l());
const sub = (cb: () => void) => { tzListeners.add(cb); return () => { tzListeners.delete(cb); }; };
export function setTzMode(m: TzMode) {
  tzMode = m;
  try { localStorage.setItem('ca.tz', m); } catch { /* ignore */ }
  emit();
}
export function setCaseTz(name: string | null | undefined) {
  const n = name && validZone(name) ? name : 'UTC';
  if (n !== caseTz) { caseTz = n; emit(); }
}
export function useTzMode(): TzMode { return useSyncExternalStore(sub, () => tzMode); }
export function useCaseTz(): string { return useSyncExternalStore(sub, () => caseTz); }
/** Re-render on any display change (mode or case zone): call at the top of views that format dates. */
export function useTzDisplay(): string { return useSyncExternalStore(sub, () => `${tzMode}|${caseTz}`); }
export function tzModeLabel(m: TzMode = tzMode): string { return m === 'utc' ? 'UTC' : m === 'local' ? 'Local time' : `Case time zone (${caseTz})`; }

const pad = (n: number) => String(n).padStart(2, '0');

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return isNaN(d.getTime()) ? null : d;
}

const FIXED = /^UTC([+-])(\d{2}):(\d{2})$/;
function validZone(z: string): boolean {
  if (z === 'UTC' || FIXED.test(z)) return true;
  try { new Intl.DateTimeFormat('en-US', { timeZone: z }); return true; } catch { return false; }
}
const fmtCache = new Map<string, Intl.DateTimeFormat>();
/** Wall-clock fields of `d` in zone `z` (IANA or fixed 'UTC+05:30') plus the offset in minutes. */
function inZone(d: Date, z: string): { y: number; mo: number; da: number; h: number; mi: number; s: number; off: number } {
  const fx = z === 'UTC' ? ['+', '00', '00'] : FIXED.exec(z)?.slice(1);
  let off: number;
  if (fx) {
    off = (fx[0] === '-' ? -1 : 1) * (Number(fx[1]) * 60 + Number(fx[2]));
  } else {
    let f = fmtCache.get(z);
    if (!f) {
      f = new Intl.DateTimeFormat('en-US', { timeZone: z, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
      fmtCache.set(z, f);
    }
    const p: Record<string, number> = {};
    for (const x of f.formatToParts(d)) if (x.type !== 'literal') p[x.type] = Number(x.value);
    const wall = Date.UTC(p.year, p.month - 1, p.day, p.hour % 24, p.minute, p.second);
    off = Math.round((wall - Math.floor(d.getTime() / 1000) * 1000) / 60000);
  }
  const w = new Date(d.getTime() + off * 60000);
  return { y: w.getUTCFullYear(), mo: w.getUTCMonth() + 1, da: w.getUTCDate(), h: w.getUTCHours(), mi: w.getUTCMinutes(), s: w.getUTCSeconds(), off };
}
function offLabel(off: number): string {
  const sign = off >= 0 ? '+' : '-';
  return `${sign}${pad(Math.floor(Math.abs(off) / 60))}:${pad(Math.abs(off) % 60)}`;
}

/** 2025-03-04 10:22:31 UTC (or local / case zone with its offset) */
export function fmtDate(iso: string | null | undefined, opts: { seconds?: boolean; zone?: boolean } = {}): string {
  const d = parse(iso);
  if (!d) return '—';
  const { seconds = true, zone = true } = opts;
  if (tzMode === 'local') {
    const s = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}${seconds ? ':' + pad(d.getSeconds()) : ''}`;
    if (!zone) return s;
    return `${s} ${offLabel(-d.getTimezoneOffset())}`;
  }
  if (tzMode === 'case' && caseTz !== 'UTC') {
    const w = inZone(d, caseTz);
    const s = `${w.y}-${pad(w.mo)}-${pad(w.da)} ${pad(w.h)}:${pad(w.mi)}${seconds ? ':' + pad(w.s) : ''}`;
    return zone ? `${s} UTC${offLabel(w.off)}` : s;
  }
  const s = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}${seconds ? ':' + pad(d.getUTCSeconds()) : ''}`;
  return zone ? `${s} UTC` : s;
}
export function fmtDay(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return '—';
  if (tzMode === 'local') return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  if (tzMode === 'case' && caseTz !== 'UTC') { const w = inZone(d, caseTz); return `${w.y}-${pad(w.mo)}-${pad(w.da)}`; }
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
}
/** Zone of the current display: 'UTC', 'local' or the case zone name. */
export function tzLabel(): string { return tzMode === 'local' ? 'local' : tzMode === 'case' ? caseTz : 'UTC'; }

// ---- time basis of device-local source times (analyser/core/timezones.py) ----
export type TimeBasis = 'utc' | 'local_unknown' | 'local_assumed' | 'local_detected';
export interface TimeBasisInfo { time_basis?: string | null; time_zone?: string | null; ts_raw?: string | null; doc_time_raw?: string | null; time_note?: string | null }
/** Short label: 'local, zone unknown' / 'local · Asia/Kolkata (assumed)'; '' for UTC sources. */
export function timeBasisLabel(b?: TimeBasisInfo | null): string {
  const t = b?.time_basis;
  if (t === 'local_unknown') return 'local, zone unknown';
  if (t === 'local_assumed') return `local · ${b?.time_zone || '?'} (assumed)`;
  if (t === 'local_detected') return `local · ${b?.time_zone || '?'} (detected)`;
  return '';
}
/** Longer explanation for tooltips: raw value as recorded + basis. */
export function timeBasisTitle(b?: TimeBasisInfo | null): string {
  const t = b?.time_basis;
  if (!t) return '';
  const raw = b?.ts_raw ?? b?.doc_time_raw;
  const what = t === 'utc' ? 'Source states UTC / an offset'
    : t === 'local_unknown' ? 'Device local time; the time zone is unknown, so the clock reading is shown as if it were UTC. Set the evidence time zone to convert it.'
    : t === 'local_assumed' ? `Device local time converted to UTC with ${b?.time_zone} (time zone set by the examiner for this evidence)`
    : `Device local time converted to UTC with ${b?.time_zone} (detected in the evidence)`;
  return [what, raw ? `As recorded: ${raw}` : '', b?.time_note || ''].filter(Boolean).join('\n');
}

export function fmtBytes(n: number | null | undefined): string {
  if (n === null || n === undefined || isNaN(n)) return '—';
  if (n < 1024) return `${n} B`;
  const u = ['KB', 'MB', 'GB', 'TB', 'PB'];
  let v = n / 1024; let i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v < 10 ? v.toFixed(1) : Math.round(v)} ${u[i]}`;
}
export function fmtNum(n: number | null | undefined): string {
  if (n === null || n === undefined || isNaN(n)) return '—';
  return n.toLocaleString('en-US');
}
export function fmtCompact(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1e6) return `${(n / 1e3).toFixed(n < 1e4 ? 1 : 0)}k`;
  return `${(n / 1e6).toFixed(1)}M`;
}
export function fmtDuration(fromIso: string | null, toIso?: string | null): string {
  const a = parse(fromIso); if (!a) return '—';
  const b = parse(toIso ?? null) ?? new Date();
  const s = Math.max(0, Math.round((b.getTime() - a.getTime()) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}
export function pct(done: number, total: number): number {
  if (!total || total <= 0) return 0;
  return Math.max(0, Math.min(100, (done / total) * 100));
}
export function plural(n: number, word: string, pluralWord?: string) {
  return `${fmtNum(n)} ${n === 1 ? word : pluralWord ?? word + 's'}`;
}
/** Display path: strip "ev1:/" and show container boundaries. */
export function displayPath(vpath: string | null | undefined): string {
  if (!vpath) return '';
  return vpath.replace(/^ev\d+:\//, '/').replace(/!\//g, ' ▸ ');
}
export function parentPath(vpath: string): string {
  const p = displayPath(vpath);
  const idx = Math.max(p.lastIndexOf('/'), p.lastIndexOf(' ▸ '));
  return idx > 0 ? p.slice(0, idx) : '/';
}
