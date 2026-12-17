// Small presentational pieces shared by the Case Processor screens.
import { useEffect, useState, type ReactNode } from 'react';
import { Check } from 'lucide-react';
import type { StatusKey } from './api';

export function Switch({ checked, onChange, disabled, label }: { checked: boolean; onChange: (v: boolean) => void; disabled?: boolean; label?: string }) {
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled}
      className={`pp-switch ${checked ? 'on' : ''}`} onClick={() => onChange(!checked)}>
      <span />
    </button>
  );
}

/** Option row: switch + title + description (+ optional nested controls). */
export function OptRow({ title, desc, checked, onChange, disabled, children, badge, fixed }: {
  title: ReactNode; desc?: ReactNode; checked?: boolean; onChange?: (v: boolean) => void; disabled?: boolean;
  children?: ReactNode; badge?: ReactNode; fixed?: boolean;
}) {
  return (
    <div className={`pp-opt ${disabled ? 'dis' : ''}`}>
      <div className="pp-opt-ctl">
        {fixed ? <span className="pp-fixed" title="Always on"><Check size={13} /></span>
          : <Switch checked={!!checked} onChange={(v) => onChange?.(v)} disabled={disabled} label={typeof title === 'string' ? title : undefined} />}
      </div>
      <div className="grow">
        <div className="pp-opt-t">{title}{badge}</div>
        {desc && <div className="pp-opt-d">{desc}</div>}
        {children && (checked || fixed) && <div className="pp-opt-sub">{children}</div>}
      </div>
    </div>
  );
}

export function Kpi({ label, value, sub, icon, tone }: { label: string; value: ReactNode; sub?: ReactNode; icon?: ReactNode; tone?: 'good' | 'warn' | 'bad' | 'info' }) {
  return (
    <div className={`pp-kpi ${tone || ''}`}>
      <div className="l">{icon}{label}</div>
      <div className="v">{value}</div>
      {sub !== undefined && <div className="s">{sub}</div>}
    </div>
  );
}

export const PHASES = ['scan', 'process', 'finalise'] as const;
const PHASE_LABEL: Record<string, string> = { scan: 'Scan', process: 'Process', finalise: 'Finalise', done: 'Done' };

/** scan → process → finalise track; `phase` = current phase ('done' marks all complete). */
export function PhaseTrack({ phase, status, compact }: { phase: string | null; status: string; compact?: boolean }) {
  const done = status === 'done' || phase === 'done';
  const cur = done ? PHASES.length : PHASES.indexOf((phase || 'scan') as typeof PHASES[number]);
  const failed = status === 'failed' || status === 'cancelled';
  return (
    <div className={`pp-phases ${compact ? 'compact' : ''}`}>
      {PHASES.map((p, i) => {
        const st = i < cur ? 'done' : i === cur ? (failed ? 'fail' : status === 'queued' ? 'todo' : 'cur') : 'todo';
        return (
          <div key={p} className={`pp-ph ${st}`}>
            <span className="dot">{st === 'done' ? <Check size={10} strokeWidth={3} /> : i + 1}</span>
            <span className="nm">{PHASE_LABEL[p]}</span>
            {i < PHASES.length - 1 && <span className="ln" />}
          </div>
        );
      })}
    </div>
  );
}

export const STATUS_ORDER: StatusKey[] = ['ok', 'encrypted', 'corrupt', 'limit', 'unsupported', 'error'];
export const STATUS_TONE: Record<string, string> = { ok: 'good', encrypted: 'warn', limit: 'warn', corrupt: 'bad', error: 'bad', unsupported: '' };
export const STATUS_HELP: Record<string, string> = {
  ok: 'Processed normally',
  encrypted: 'Password protected — content could not be examined',
  corrupt: 'Damaged or truncated file',
  limit: 'Stopped by a safety limit (nesting depth, size or compression ratio)',
  unsupported: 'Format or external tool not available — recorded, not examined',
  error: 'Processing error',
};

export function StatusCounts({ counts, onPick, active }: { counts: Partial<Record<string, number>>; onPick?: (s: string) => void; active?: string | null }) {
  return (
    <div className="pp-stcounts">
      {STATUS_ORDER.map((s) => (
        <button key={s} type="button" className={`pp-stc ${STATUS_TONE[s]} ${active === s ? 'on' : ''} ${(counts[s] || 0) === 0 ? 'zero' : ''}`}
          title={STATUS_HELP[s]} onClick={onPick ? () => onPick(s) : undefined} disabled={!onPick}>
          <b>{(counts[s] || 0).toLocaleString('en-US')}</b><span>{s}</span>
        </button>
      ))}
    </div>
  );
}

export function fmtSecs(s: number | null | undefined): string {
  if (s === null || s === undefined || !isFinite(s)) return '—';
  const t = Math.max(0, Math.round(s));
  if (t < 60) return `${t}s`;
  if (t < 3600) return `${Math.floor(t / 60)}m ${String(t % 60).padStart(2, '0')}s`;
  return `${Math.floor(t / 3600)}h ${String(Math.floor((t % 3600) / 60)).padStart(2, '0')}m`;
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

export function SectionCard({ title, icon, sub, right, children, className, bodyClass }: {
  title: ReactNode; icon?: ReactNode; sub?: ReactNode; right?: ReactNode; children: ReactNode; className?: string; bodyClass?: string;
}) {
  return (
    <section className={`card pp-sec ${className || ''}`}>
      <div className="pp-sec-h">{icon}<span className="t">{title}</span>{sub && <span className="sub">{sub}</span>}<div className="grow" />{right}</div>
      <div className={`pp-sec-b ${bodyClass || ''}`}>{children}</div>
    </section>
  );
}

export function useDebounced<T>(v: T, ms = 250): T {
  const [d, setD] = useState(v);
  useEffect(() => { const t = setTimeout(() => setD(v), ms); return () => clearTimeout(t); }, [v, ms]);
  return d;
}
