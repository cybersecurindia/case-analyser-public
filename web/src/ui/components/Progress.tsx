import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import type { Tone } from '../lib/tones';
import { toneFill } from '../lib/tones';
import './Progress.css';

/* ------------------------------------------------------------------ ProgressLine (ref1 "This week") */
export interface ProgressLineProps {
  label?: ReactNode;
  value: number;
  max?: number;
  /** Right-hand text; defaults to "value / max". Pass null to hide. */
  valueText?: ReactNode | null;
  tone?: Tone;
  /** Bar thickness in px (default 4). */
  thickness?: number;
  className?: string;
  'aria-label'?: string;
}

export function ProgressLine({ label, value, max = 100, valueText, tone = 'lime', thickness = 4, className, ...aria }: ProgressLineProps) {
  const pct = max > 0 ? Math.min(100, Math.max(0, (value / max) * 100)) : 0;
  const text = valueText === undefined ? `${value} / ${max}` : valueText;
  return (
    <div className={cx('ui-pline', className)}>
      {(label != null || text != null) && (
        <div className="ui-pline__head">
          <span className="ui-pline__label">{label}</span>
          {text != null && <span className="ui-pline__value ui-tnum">{text}</span>}
        </div>
      )}
      <div
        className="ui-pline__track"
        role="progressbar"
        aria-label={aria['aria-label'] ?? (typeof label === 'string' ? label : undefined)}
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={value}
        style={{ height: thickness }}
      >
        <div className="ui-pline__fill" style={{ width: `${pct}%`, background: toneFill(tone) }} />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ StripedProgress (ref2 82%) */
export interface StripedProgressProps {
  /** 0–100, or relative to `max`. Omit for indeterminate. */
  value?: number;
  max?: number;
  tone?: 'cyan' | 'lime' | 'lavender' | 'orange';
  /** Bar height in px (default 28). */
  height?: number;
  /** Show the big percentage at the right (default true). */
  showValue?: boolean;
  /** Override the text at the right. */
  valueText?: ReactNode;
  /** Moving stripes while work is in progress (disabled under reduced motion). */
  animated?: boolean;
  label?: string;
  className?: string;
}

export function StripedProgress({
  value,
  max = 100,
  tone = 'cyan',
  height = 28,
  showValue = true,
  valueText,
  animated,
  label = 'Progress',
  className,
}: StripedProgressProps) {
  const indeterminate = value == null;
  const pct = indeterminate ? 0 : Math.min(100, Math.max(0, (value / max) * 100));
  return (
    <div className={cx('ui-stripes', `ui-stripes--${tone}`, animated && 'is-animated', indeterminate && 'is-indeterminate', className)}>
      <div
        className="ui-stripes__track"
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={indeterminate ? undefined : Math.round(pct)}
        style={{ height }}
      >
        <div className="ui-stripes__fill" style={indeterminate ? undefined : { width: `${pct}%` }} />
      </div>
      {showValue && !indeterminate && <span className="ui-stripes__value ui-tnum">{valueText ?? `${Math.round(pct)}%`}</span>}
    </div>
  );
}

/* ------------------------------------------------------------------ RingProgress (ref1 calories) */
export interface RingProgressProps {
  value: number;
  max?: number;
  /** Outer diameter (px). */
  size?: number;
  thickness?: number;
  tone?: Tone;
  /** Dial ticks over the remaining arc (ref1). */
  ticks?: boolean;
  /** Centre content; defaults to the percentage. */
  children?: ReactNode;
  label?: string;
  className?: string;
}

export function RingProgress({ value, max = 100, size = 180, thickness = 14, tone = 'lime', ticks = true, children, label = 'Progress', className }: RingProgressProps) {
  const pct = max > 0 ? Math.min(1, Math.max(0, value / max)) : 0;
  const r = (size - thickness) / 2 - 2;
  const c = size / 2;
  const circ = 2 * Math.PI * r;
  const tickEls: ReactNode[] = [];
  if (ticks && pct < 1) {
    const startDeg = pct * 360 + 9; // leave a gap after the arc end
    const endDeg = 360 - 7;
    const step = 5.2;
    const n = Math.max(0, Math.floor((endDeg - startDeg) / step));
    for (let k = 0; k <= n; k++) {
      const deg = startDeg + k * step;
      const t = n > 0 ? k / n : 1; // 0 near arc end → 1 near the start (top)
      const len = 3 + Math.pow(t, 1.6) * 9;
      const a = ((deg - 90) * Math.PI) / 180;
      const r1 = r - len / 2;
      const r2 = r + len / 2;
      tickEls.push(
        <line
          key={k}
          x1={c + r1 * Math.cos(a)}
          y1={c + r1 * Math.sin(a)}
          x2={c + r2 * Math.cos(a)}
          y2={c + r2 * Math.sin(a)}
          stroke="var(--ink-3)"
          strokeOpacity={0.35 + t * 0.65}
          strokeWidth={1.4}
          strokeLinecap="round"
        />,
      );
    }
  }
  return (
    <div
      className={cx('ui-ring', className)}
      style={{ width: size, height: size }}
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={value}
    >
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
        {!ticks && <circle cx={c} cy={c} r={r} fill="none" stroke="var(--fill)" strokeWidth={thickness} />}
        {tickEls}
        {pct > 0 && (
          <circle
            className="ui-ring__arc"
            cx={c}
            cy={c}
            r={r}
            fill="none"
            stroke={toneFill(tone)}
            strokeWidth={thickness}
            strokeLinecap="round"
            strokeDasharray={`${circ * pct} ${circ}`}
            transform={`rotate(-90 ${c} ${c})`}
          />
        )}
      </svg>
      <div className="ui-ring__center">{children ?? <span className="ui-ring__pct ui-tnum">{Math.round(pct * 100)}%</span>}</div>
    </div>
  );
}

/* ------------------------------------------------------------------ HatchBarPair (ref2 active vs pause) */
export interface HatchBarSide {
  label: ReactNode;
  /** Secondary text under the label ("6h 17m"). */
  valueText?: ReactNode;
  amount: number;
}

export interface HatchBarPairProps {
  left: HatchBarSide;
  right: HatchBarSide;
  /** Left = hatched, right = solid. */
  leftTone?: 'lime' | 'cyan' | 'lavender';
  rightTone?: Tone;
  /** Bar height (px, default 64). */
  height?: number;
  className?: string;
}

export function HatchBarPair({ left, right, leftTone = 'lime', rightTone = 'orange', height = 64, className }: HatchBarPairProps) {
  const sum = Math.max(1e-9, left.amount + right.amount);
  const lp = (left.amount / sum) * 100;
  const rp = 100 - lp;
  const side = (s: HatchBarSide, pct: number, cls: string, color: string) => (
    <div className={cx('ui-hbar__side', cls)} style={{ flexGrow: Math.max(pct, 0.001), ['--_c' as string]: color }}>
      <div className="ui-hbar__text">
        <span className="ui-hbar__label">{s.label}</span>
        {s.valueText != null && <span className="ui-hbar__value ui-tnum">{s.valueText}</span>}
      </div>
      <div className="ui-hbar__bar" style={{ height }} />
    </div>
  );
  return (
    <div
      className={cx('ui-hbar', `ui-hbar--${leftTone}`, className)}
      role="img"
      aria-label={`${typeof left.label === 'string' ? left.label : 'Left'} ${Math.round(lp)}%, ${typeof right.label === 'string' ? right.label : 'Right'} ${Math.round(rp)}%`}
    >
      {side(left, lp, 'ui-hbar__side--left', leftTone === 'lime' ? 'var(--stripe-lime-b)' : toneFill(leftTone))}
      {side(right, rp, 'ui-hbar__side--right', toneFill(rightTone))}
    </div>
  );
}
