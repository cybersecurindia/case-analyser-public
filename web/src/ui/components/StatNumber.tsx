import type { HTMLAttributes, ReactNode } from 'react';
import { cx } from '../lib/cx';
import './StatNumber.css';

export interface StatDelta {
  value: ReactNode;
  /** Arrow direction; omit for none. */
  trend?: 'up' | 'down' | 'flat';
  /** Colour meaning (independent of direction: a falling backlog is positive). Default neutral. */
  tone?: 'positive' | 'negative' | 'neutral';
  /** Muted text after the delta, e.g. "since Oct 1". */
  caption?: ReactNode;
}

export interface StatNumberProps extends Omit<HTMLAttributes<HTMLDivElement>, 'children'> {
  value: ReactNode;
  unit?: ReactNode;
  /** Small muted label. */
  label?: ReactNode;
  /** Where the label sits relative to the number. */
  labelPosition?: 'right' | 'below' | 'above';
  delta?: StatDelta;
  /** hero 80 · xl 56 · l 40 · m 30 · s 22 (px). */
  size?: 'hero' | 'xl' | 'l' | 'm' | 's';
  weight?: 'light' | 'regular' | 'medium';
  /** Leading icon (e.g. an hourglass). */
  icon?: ReactNode;
  /** Tiny inline trend line drawn after the number. */
  sparkline?: number[];
}

function Sparkline({ data }: { data: number[] }) {
  if (data.length < 2) return null;
  const w = 64;
  const h = 24;
  const min = Math.min(...data);
  const max = Math.max(...data);
  const span = max - min || 1;
  const pts = data.map((v, i) => `${((i / (data.length - 1)) * (w - 4) + 2).toFixed(1)},${(h - 3 - ((v - min) / span) * (h - 6)).toFixed(1)}`);
  const last = pts[pts.length - 1].split(',');
  return (
    <svg className="ui-stat__spark" width={w} height={h} viewBox={`0 0 ${w} ${h}`} aria-hidden="true">
      <polyline points={pts.join(' ')} fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" strokeLinecap="round" />
      <circle cx={last[0]} cy={last[1]} r="2.6" fill="var(--lavender-strong)" />
    </svg>
  );
}

export function StatNumber({
  value,
  unit,
  label,
  labelPosition = 'below',
  delta,
  size = 'l',
  weight = 'light',
  icon,
  sparkline,
  className,
  ...rest
}: StatNumberProps) {
  const lbl = label != null ? <div className="ui-stat__label">{label}</div> : null;
  return (
    <div className={cx('ui-stat', `ui-stat--${size}`, `ui-stat--${weight}`, `ui-stat--label-${labelPosition}`, className)} {...rest}>
      {labelPosition === 'above' && lbl}
      <div className="ui-stat__row">
        {icon != null && <span className="ui-stat__icon" aria-hidden="true">{icon}</span>}
        <span className="ui-stat__value ui-tnum">
          {value}
          {unit != null && <span className="ui-stat__unit">{unit}</span>}
        </span>
        {delta && (
          <span className={cx('ui-stat__delta', `ui-stat__delta--${delta.tone ?? 'neutral'}`)}>
            {delta.trend === 'up' ? '↑ ' : delta.trend === 'down' ? '↓ ' : ''}
            {delta.value}
            {delta.caption != null && <span className="ui-stat__delta-caption">{delta.caption}</span>}
          </span>
        )}
        {sparkline && <Sparkline data={sparkline} />}
        {labelPosition === 'right' && lbl}
      </div>
      {labelPosition === 'below' && lbl}
    </div>
  );
}
