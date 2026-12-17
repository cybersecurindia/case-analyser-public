import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import './MiniBars.css';

export interface MiniBar {
  label: string;
  value: number;
  /** normal = charcoal bar; highlight = lavender bar + value chip; ghost = hatched placeholder (no data yet). */
  state?: 'normal' | 'highlight' | 'ghost';
  /** Chip text over a highlighted bar (defaults to formatValue(value)). */
  valueLabel?: ReactNode;
  /** Long label for assistive tech / tooltip (e.g. "Friday"). */
  title?: string;
}

export interface MiniBarsProps {
  data: MiniBar[];
  /** Bar area height (px, default 120). */
  height?: number;
  max?: number;
  /** Draw a dashed reference line at this value (e.g. the average). */
  reference?: number;
  /** Bar width (px, default 8). */
  barWidth?: number;
  formatValue?: (v: number) => string;
  onBarClick?: (bar: MiniBar, index: number) => void;
  /** Show the dot row under the bars (ref1). Default true. */
  dots?: boolean;
  'aria-label'?: string;
  className?: string;
}

export function MiniBars({
  data,
  height = 120,
  max,
  reference,
  barWidth = 8,
  formatValue = (v) => String(v),
  onBarClick,
  dots = true,
  className,
  ...aria
}: MiniBarsProps) {
  const top = max ?? Math.max(1, ...data.map((d) => d.value), reference ?? 0);
  const refPct = reference != null ? Math.min(100, (reference / top) * 100) : null;
  const headroom = data.some((d) => d.state === 'highlight') ? 34 : 0;
  return (
    <div className={cx('ui-minibars', className)} style={{ ['--_bw' as string]: `${barWidth}px` }}>
      <ul className="ui-minibars__plot" style={{ height: height + headroom, paddingTop: headroom }} aria-label={aria['aria-label'] ?? 'Bar chart'}>
        {refPct != null && <li className="ui-minibars__ref" style={{ bottom: `${refPct}%` }} aria-hidden="true" />}
        {data.map((d, i) => {
          const ghost = d.state === 'ghost';
          const pct = ghost ? 62 : Math.max(3, Math.min(100, (d.value / top) * 100));
          const text = `${d.title ?? d.label}: ${ghost ? 'no data' : formatValue(d.value)}`;
          const bar = (
            <span
              className={cx('ui-minibars__bar', d.state && `is-${d.state}`)}
              style={{ height: `${pct}%` }}
            >
              {d.state === 'highlight' && (
                <span className="ui-minibars__chip ui-tnum">{d.valueLabel ?? formatValue(d.value)}</span>
              )}
            </span>
          );
          return (
            <li key={`${d.label}-${i}`} className="ui-minibars__col">
              {onBarClick ? (
                <button type="button" className="ui-minibars__hit" aria-label={text} title={text} onClick={() => onBarClick(d, i)}>
                  {bar}
                </button>
              ) : (
                <span className="ui-minibars__hit" title={text}>
                  <span className="ui-sr-only">{text}</span>
                  {bar}
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {dots && (
        <div className="ui-minibars__dots" aria-hidden="true">
          {data.map((d, i) => (
            <span key={i} className={cx('ui-minibars__dot', d.state && `is-${d.state}`)} />
          ))}
        </div>
      )}
      <div className="ui-minibars__labels" aria-hidden="true">
        {data.map((d, i) => (
          <span key={i}>{d.label}</span>
        ))}
      </div>
    </div>
  );
}
