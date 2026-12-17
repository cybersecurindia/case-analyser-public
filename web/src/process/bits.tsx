// Small presentational pieces and helpers shared by the Case Processor screens (built on web/src/ui).
import { forwardRef, useEffect, useId, useRef, useState } from 'react';
import type { InputHTMLAttributes, ReactNode, TextareaHTMLAttributes } from 'react';
import { Check } from 'lucide-react';
import { Badge, type StatusTone, type TaskNode, type TaskStatus } from '../ui';
import { isActive, type LiveJob, type StatusKey } from './api';

// ------------------------------------------------------------------ item status vocabulary
export const STATUS_ORDER: StatusKey[] = ['ok', 'encrypted', 'corrupt', 'limit', 'unsupported', 'error'];
export const STATUS_LABEL: Record<string, string> = {
  ok: 'OK', encrypted: 'Encrypted', corrupt: 'Damaged', limit: 'Limit reached', unsupported: 'Unsupported', error: 'Error',
};
export const STATUS_HELP: Record<string, string> = {
  ok: 'Processed normally',
  encrypted: 'Password protected — content could not be examined',
  corrupt: 'Damaged or truncated file',
  limit: 'Stopped by a safety limit (nesting depth, size or compression ratio)',
  unsupported: 'Format or external tool not available — recorded, not examined',
  error: 'Processing error',
};
export function statusTone(s: string): StatusTone {
  switch (s) {
    case 'ok': return 'success';
    case 'encrypted': case 'limit': return 'warn';
    case 'corrupt': case 'error': return 'alert';
    default: return 'neutral';
  }
}
export const problemCount = (by: Partial<Record<string, number>> | undefined) =>
  by ? Object.entries(by).reduce((a, [k, v]) => a + (k === 'ok' ? 0 : v || 0), 0) : 0;

export function ItemStatusBadge({ status, size = 'sm' }: { status: string; size?: 'sm' | 'md' }) {
  return <Badge tone={statusTone(status)} size={size} title={STATUS_HELP[status]}>{STATUS_LABEL[status] || status}</Badge>;
}

// ------------------------------------------------------------------ job / evidence state
export type RunState = 'waiting' | 'starting' | 'running' | 'done' | 'failed' | 'cancelled' | 'unknown';

/** A queued server job is "waiting" when another ingest of the case is running (the engine starts it next). */
export function jobState(j: LiveJob | undefined, others: LiveJob[] = []): RunState {
  if (!j) return 'unknown';
  if (j.status === 'queued') return others.some((o) => o.id !== j.id && o.status === 'running') ? 'waiting' : 'starting';
  if (j.status === 'running') return 'running';
  if (j.status === 'done') return 'done';
  if (j.status === 'cancelled') return 'cancelled';
  if (j.status === 'failed') return 'failed';
  return 'unknown';
}
const RUN_BADGE: Record<RunState, { tone: StatusTone; text: string; variant?: 'solid' | 'soft' | 'outline' }> = {
  waiting: { tone: 'neutral', text: 'Waiting', variant: 'soft' },
  starting: { tone: 'info', text: 'Starting', variant: 'soft' },
  running: { tone: 'info', text: 'Processing' },
  done: { tone: 'success', text: 'Done' },
  failed: { tone: 'alert', text: 'Failed' },
  cancelled: { tone: 'neutral', text: 'Cancelled', variant: 'outline' },
  unknown: { tone: 'neutral', text: 'Not started', variant: 'outline' },
};
export function RunBadge({ state, size = 'sm' }: { state: RunState; size?: 'sm' | 'md' }) {
  const b = RUN_BADGE[state];
  return <Badge tone={b.tone} variant={b.variant ?? 'solid'} size={size} dot={state === 'running'}>{b.text}</Badge>;
}
/** Status dot colour (sidebar, compact lists). */
export function runDot(state: RunState | string): string {
  switch (state) {
    case 'running': case 'starting': return 'var(--cyan)';
    case 'done': return 'var(--lime)';
    case 'failed': return 'var(--red)';
    case 'waiting': case 'queued': return 'var(--lavender)';
    default: return 'var(--ink-3)';
  }
}
export function Dot({ color, pulse, label }: { color: string; pulse?: boolean; label?: string }) {
  return <span className={`pp-dot ${pulse ? 'is-pulse' : ''}`} style={{ ['--_c' as string]: color }} role={label ? 'img' : undefined} aria-label={label} aria-hidden={label ? undefined : true} />;
}

export const PHASES = ['scan', 'process', 'finalise'] as const;
const PHASE_LABEL: Record<string, string> = { scan: 'Scan', process: 'Process', finalise: 'Finalise' };

/** Phase rows for a job: Scan ✓ 0:02 · Process … · Finalise … */
export function phaseNodes(j: LiveJob | undefined, opts: { queuedText?: string } = {}): TaskNode[] {
  const done = !!j && (j.status === 'done' || j.phase === 'done');
  const failed = !!j && (j.status === 'failed' || j.status === 'cancelled');
  const cur = !j ? -1 : done ? PHASES.length : PHASES.indexOf((j.phase || 'scan') as typeof PHASES[number]);
  return PHASES.map((p, i) => {
    let status: TaskStatus = 'pending';
    if (j && j.status !== 'queued') {
      if (i < cur) status = 'done';
      else if (i === cur) status = failed ? 'error' : done ? 'done' : 'active';
    }
    const secs = j?.phases?.[p];
    let meta: ReactNode;
    if (status === 'active' && j) {
      if (p === 'scan') meta = j.message || 'Counting files and folders';
      else if (p === 'process') meta = `${(j.done || 0).toLocaleString('en-US')} of ${(j.total || 0).toLocaleString('en-US')} items${j.items_per_sec ? ` · ${fmtRate(j.items_per_sec)}/s` : ''}`;
      else meta = j.message || 'Writing the index and manifest';
    } else if (status === 'error' && j) meta = j.message || j.status;
    else if (status === 'pending' && i === 0 && j?.status === 'queued') meta = opts.queuedText;
    return {
      id: p, title: PHASE_LABEL[p], status, meta,
      duration: status === 'active' ? '…' : secs != null && (status === 'done' || status === 'error') ? fmtClock(secs) : undefined,
    };
  });
}

// ------------------------------------------------------------------ formatting
export function fmtSecs(s: number | null | undefined): string {
  if (s === null || s === undefined || !isFinite(s)) return '—';
  const t = Math.max(0, Math.round(s));
  if (t < 60) return `${t}s`;
  if (t < 3600) return `${Math.floor(t / 60)}m ${String(t % 60).padStart(2, '0')}s`;
  return `${Math.floor(t / 3600)}h ${String(Math.floor((t % 3600) / 60)).padStart(2, '0')}m`;
}
/** m:ss / h:mm:ss (phase durations). */
export function fmtClock(s: number | null | undefined): string {
  if (s === null || s === undefined || !isFinite(s)) return '—';
  const t = Math.max(0, Math.round(s));
  const h = Math.floor(t / 3600); const m = Math.floor((t % 3600) / 60); const sec = t % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}` : `${m}:${String(sec).padStart(2, '0')}`;
}
export function fmtRate(r: number | null | undefined): string {
  if (r === null || r === undefined || !isFinite(r)) return '—';
  if (r >= 100) return Math.round(r).toLocaleString('en-US');
  return r.toFixed(r >= 10 ? 0 : 1);
}
export function clock(t: number | null | undefined, fallback?: string | null): string {
  if (!t) return fallback || '';
  const d = new Date(t * 1000);
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':');
}
/** Number + unit split for StatNumber (fmtBytes → "9.5", "MB"). */
export function splitUnit(s: string): [string, string | undefined] {
  const m = s.match(/^([\d.,]+)\s*(\S+)?$/);
  return m ? [m[1], m[2]] : [s, undefined];
}

// ------------------------------------------------------------------ category colours (v2 series tokens)
const GROUP_OF: Record<string, number> = {
  Email: 1, Chat: 1, Contacts: 1, Calendar: 1,
  'Word Processing': 2, Spreadsheet: 2, Presentation: 2, PDF: 2, Text: 2, 'Web Page': 2,
  Picture: 3, Video: 3, Audio: 3,
  'Web History': 4, Database: 4, 'Data File': 4, Log: 4,
  Archive: 7, 'Mail Store': 7, Folder: 7,
};
export const catColor = (cat: string) => `var(--series-${GROUP_OF[cat] ?? 8})`;

// ------------------------------------------------------------------ form controls (token-styled)
export function Field({ label, hint, required, children, className, htmlFor }: {
  label: ReactNode; hint?: ReactNode; required?: boolean; children: ReactNode; className?: string; htmlFor?: string;
}) {
  return (
    <div className={`pp-field ${className || ''}`}>
      <label className="pp-field__label" htmlFor={htmlFor}>{label}{required && <span className="pp-req" aria-hidden="true"> *</span>}</label>
      {children}
      {hint != null && <div className="pp-field__hint">{hint}</div>}
    </div>
  );
}

export const TextInput = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement> & { mono?: boolean; big?: boolean }>(
  function TextInput({ mono, big, className, ...rest }, ref) {
    return <input ref={ref} className={`pp-input ${mono ? 'is-mono' : ''} ${big ? 'is-big' : ''} ${className || ''}`} {...rest} />;
  },
);

export function TextArea({ mono, className, ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement> & { mono?: boolean }) {
  return <textarea className={`pp-input pp-textarea ${mono ? 'is-mono' : ''} ${className || ''}`} {...rest} />;
}

export function NumField({ label, value, onChange, min, max, step = 1, suffix, width = 130 }: {
  label: string; value: number; onChange: (n: number) => void; min?: number; max?: number; step?: number; suffix?: string; width?: number;
}) {
  const id = useId();
  return (
    <div className="pp-field" style={{ width }}>
      <label className="pp-field__label" htmlFor={id}>{label}</label>
      <span className="pp-num">
        <input id={id} className="pp-input ui-tnum" type="number" value={value} min={min} max={max} step={step}
          onChange={(e) => { const n = Number(e.target.value); if (!Number.isNaN(n)) onChange(n); }} />
        {suffix && <span className="pp-num__suffix">{suffix}</span>}
      </span>
    </div>
  );
}

/** Settings row for something that is always on (hashing, mail formats…): lime check + text. */
export function FixedRow({ title, desc, badge, muted }: { title: ReactNode; desc?: ReactNode; badge?: ReactNode; muted?: boolean }) {
  return (
    <div className={`pp-fixed ${muted ? 'is-muted' : ''}`}>
      <div className="pp-fixed__text">
        <div className="pp-fixed__title">{title}{badge}</div>
        {desc && <div className="pp-fixed__desc">{desc}</div>}
      </div>
      <span className="pp-fixed__mark" title="Always on" aria-label="Always on" role="img"><Check size={13} strokeWidth={3} /></span>
    </div>
  );
}

/** Rounded icon tile (ref1/ref2). */
export function IconTile({ children, tone = 'neutral', size = 36 }: { children: ReactNode; tone?: 'neutral' | 'lime' | 'lavender' | 'cyan' | 'orange' | 'red' | 'dark'; size?: number }) {
  return <span className={`pp-tile pp-tile--${tone}`} style={{ width: size, height: size }} aria-hidden="true">{children}</span>;
}

/** Inline warning / info line. */
export function Note({ tone = 'warn', icon, children }: { tone?: 'warn' | 'alert' | 'info' | 'ok'; icon?: ReactNode; children: ReactNode }) {
  return <div className={`pp-note pp-note--${tone}`} role={tone === 'alert' ? 'alert' : undefined}>{icon}<span>{children}</span></div>;
}

/** Key/value grid. */
export function KV({ rows }: { rows: [ReactNode, ReactNode][] }) {
  return (
    <dl className="pp-kv">
      {rows.map(([k, v], i) => <div key={i} className="pp-kv__row"><dt>{k}</dt><dd>{v}</dd></div>)}
    </dl>
  );
}

// ------------------------------------------------------------------ hooks
export function useDebounced<T>(v: T, ms = 250): T {
  const [d, setD] = useState(v);
  useEffect(() => { const t = setTimeout(() => setD(v), ms); return () => clearTimeout(t); }, [v, ms]);
  return d;
}

/** Global keydown handler; return true to preventDefault. */
export function useKey(fn: (e: KeyboardEvent) => boolean) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (ref.current(e)) e.preventDefault(); };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  }, []);
}

export const activeJob = (jobs: LiveJob[]) => jobs.find((j) => j.status === 'running') || jobs.find((j) => isActive(j));
