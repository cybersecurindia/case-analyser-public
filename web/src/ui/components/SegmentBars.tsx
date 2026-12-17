import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import { Avatar } from './Avatar';
import './SegmentBars.css';

export interface SegmentBarItem {
  label: string;
  value: number;
  /** accent = cyan dashes, muted = grey dashes. */
  tone?: 'accent' | 'muted';
  /** Shown under the column (initials avatar when no src). */
  avatar?: { name: string; src?: string };
  /** Replace the avatar with custom content. */
  footer?: ReactNode;
}

export interface SegmentBarsProps {
  data: SegmentBarItem[];
  max?: number;
  /** Y-axis tick values (default: 0, max/3, 2max/3, max). */
  yTicks?: number[];
  /** Plot height in px (default 200). */
  height?: number;
  /** Dash height and gap (px). */
  dash?: number;
  gap?: number;
  accent?: 'cyan' | 'lime' | 'lavender';
  /** Wrap the plot in the inner panel (ref2). Default true. */
  framed?: boolean;
  formatValue?: (v: number) => string;
  onColumnClick?: (item: SegmentBarItem, index: number) => void;
  'aria-label'?: string;
  className?: string;
}

/** ref2 "Number of tasks": per-person stacks of horizontal dashes, avatar under each column. */
export function SegmentBars({
  data,
  max,
  yTicks,
  height = 200,
  dash = 6,
  gap = 4,
  accent = 'cyan',
  framed = true,
  formatValue = (v) => String(v),
  onColumnClick,
  className,
  ...aria
}: SegmentBarsProps) {
  const top = max ?? Math.max(1, ...data.map((d) => d.value));
  const capacity = Math.max(1, Math.floor((height + gap) / (dash + gap)));
  const ticks = yTicks ?? [0, Math.round(top / 3), Math.round((2 * top) / 3), Math.round(top)];
  return (
    <div className={cx('ui-segbars', `ui-segbars--${accent}`, framed && 'ui-segbars--framed', className)}>
      <div className="ui-segbars__plot" style={{ ['--_h' as string]: `${height}px` }}>
        <div className="ui-segbars__axis" aria-hidden="true">
          {ticks.map((t) => (
            <span key={t} style={{ bottom: `${(t / top) * 100}%` }}>
              {formatValue(t)}
            </span>
          ))}
        </div>
        <ul className="ui-segbars__cols" aria-label={aria['aria-label'] ?? 'Bar chart'}>
          {data.map((d, i) => {
            const n = Math.max(0, Math.min(capacity, Math.round((d.value / top) * capacity)));
            const text = `${d.label}: ${formatValue(d.value)}`;
            const stack = (
              <span className="ui-segbars__stack" style={{ gap }}>
                {Array.from({ length: n }, (_, k) => (
                  <span key={k} className="ui-segbars__dash" style={{ height: dash }} />
                ))}
              </span>
            );
            return (
              <li key={`${d.label}-${i}`} className={cx('ui-segbars__col', d.tone === 'muted' && 'is-muted')}>
                {onColumnClick ? (
                  <button type="button" className="ui-segbars__hit" aria-label={text} title={text} onClick={() => onColumnClick(d, i)}>
                    {stack}
                  </button>
                ) : (
                  <span className="ui-segbars__hit" title={text}>
                    <span className="ui-sr-only">{text}</span>
                    {stack}
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      </div>
      <div className="ui-segbars__foot" aria-hidden="true">
        <span className="ui-segbars__axis-spacer" />
        {data.map((d, i) => (
          <span key={i} className="ui-segbars__avatar">
            {d.footer ?? (d.avatar ? <Avatar name={d.avatar.name} src={d.avatar.src} size={38} /> : <span className="ui-segbars__lbl">{d.label}</span>)}
          </span>
        ))}
      </div>
    </div>
  );
}
