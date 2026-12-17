import { useSyncExternalStore } from 'react';

// ---- time-zone display setting (UTC default, optional local) ----
type TzMode = 'utc' | 'local';
let tzMode: TzMode = (() => { try { return (localStorage.getItem('ca.tz') as TzMode) || 'utc'; } catch { return 'utc'; } })();
const tzListeners = new Set<() => void>();
export function setTzMode(m: TzMode) {
  tzMode = m;
  try { localStorage.setItem('ca.tz', m); } catch { /* ignore */ }
  tzListeners.forEach((l) => l());
}
export function useTzMode(): TzMode {
  return useSyncExternalStore((cb) => { tzListeners.add(cb); return () => tzListeners.delete(cb); }, () => tzMode);
}

const pad = (n: number) => String(n).padStart(2, '0');

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return isNaN(d.getTime()) ? null : d;
}

/** 2025-03-04 10:22:31 UTC (or local with offset) */
export function fmtDate(iso: string | null | undefined, opts: { seconds?: boolean; zone?: boolean } = {}): string {
  const d = parse(iso);
  if (!d) return '—';
  const { seconds = true, zone = true } = opts;
  if (tzMode === 'local') {
    const s = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}${seconds ? ':' + pad(d.getSeconds()) : ''}`;
    if (!zone) return s;
    const off = -d.getTimezoneOffset();
    const sign = off >= 0 ? '+' : '-';
    return `${s} ${sign}${pad(Math.floor(Math.abs(off) / 60))}:${pad(Math.abs(off) % 60)}`;
  }
  const s = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}${seconds ? ':' + pad(d.getUTCSeconds()) : ''}`;
  return zone ? `${s} UTC` : s;
}
export function fmtDay(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return '—';
  return tzMode === 'local'
    ? `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    : `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
}
export function tzLabel(): string { return tzMode === 'local' ? 'local' : 'UTC'; }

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
