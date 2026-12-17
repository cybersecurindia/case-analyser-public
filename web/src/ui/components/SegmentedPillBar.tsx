import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import './SegmentedPillBar.css';

/** solid = charcoal (with lime dot) · white · hatch · outline · lime · lavender · dot = fixed circle. */
export type PillStyle = 'solid' | 'white' | 'hatch' | 'outline' | 'lime' | 'lavender' | 'dot';

export interface PillSegment {
  id?: string;
  /** Label above the pill ("On track"). */
  label?: ReactNode;
  value: number;
  style?: PillStyle;
  /** Content inside the pill; defaults to the rounded percentage. */
  inside?: ReactNode;
  /** Lime status dot before the inside text (default: true for `solid`). */
  dot?: boolean;
  /** Accessible description (defaults to label + percentage). */
  description?: string;
  /** Minimum pill width for this segment (px); defaults to the bar's minPillWidth, widened to fit a text label. */
  minWidth?: number;
}

export interface SegmentedPillBarProps {
  segments: PillSegment[];
  /** Total the values are relative to (default: their sum). */
  total?: number;
  /** Pill height in px (default 44). */
  height?: number;
  /** text = label above; tick = label with a short vertical tick (ref1 Nutrition); none. */
  labelStyle?: 'text' | 'tick' | 'none';
  /** Minimum pill width so 0% segments stay visible (default 68). */
  minPillWidth?: number;
  onSegmentClick?: (segment: PillSegment, index: number) => void;
  /** Currently selected segment (for filter use). */
  selectedIndex?: number;
  'aria-label'?: string;
  className?: string;
}

const DEFAULT_STYLES: PillStyle[] = ['solid', 'white', 'hatch', 'outline'];

export function SegmentedPillBar({
  segments,
  total,
  height = 44,
  labelStyle = 'text',
  minPillWidth = 68,
  onSegmentClick,
  selectedIndex,
  className,
  ...aria
}: SegmentedPillBarProps) {
  const sum = total ?? segments.reduce((a, s) => a + Math.max(0, s.value), 0);
  return (
    <ul
      className={cx('ui-segbar', `ui-segbar--${labelStyle}`, className)}
      aria-label={aria['aria-label'] ?? 'Distribution'}
      style={{ ['--_h' as string]: `${height}px` }}
    >
      {segments.map((s, i) => {
        const pct = sum > 0 ? (Math.max(0, s.value) / sum) * 100 : 0;
        const style = s.style ?? DEFAULT_STYLES[i % DEFAULT_STYLES.length];
        const pctText = `${pct > 0 && pct < 1 ? '<1' : Math.round(pct)}%`;
        const showDot = s.dot ?? style === 'solid';
        const desc = s.description ?? `${typeof s.label === 'string' ? s.label : ''} ${pctText}`.trim();
        const isDot = style === 'dot';
        const pillInner = (
          <>
            {showDot && !isDot && <span className="ui-segbar__dot" aria-hidden="true" />}
            {!isDot && <span className="ui-segbar__inside">{s.inside ?? pctText}</span>}
          </>
        );
        const pillCls = cx('ui-segbar__pill', `ui-segbar__pill--${style}`, selectedIndex === i && 'is-selected');
        return (
          <li
            key={s.id ?? i}
            className={cx('ui-segbar__seg', isDot && 'ui-segbar__seg--dot')}
            style={
              isDot
                ? undefined
                : {
                    flexGrow: Math.max(pct, 0.001),
                    minWidth:
                      s.minWidth ??
                      Math.max(minPillWidth, labelStyle === 'text' && typeof s.label === 'string' ? s.label.length * 8 + 12 : 0),
                  }
            }
          >
            {labelStyle !== 'none' && (
              <span className="ui-segbar__label" aria-hidden="true">
                {s.label ?? '\u00a0'}
              </span>
            )}
            {onSegmentClick ? (
              <button
                type="button"
                className={pillCls}
                aria-label={desc}
                aria-pressed={selectedIndex != null ? selectedIndex === i : undefined}
                onClick={() => onSegmentClick(s, i)}
              >
                {pillInner}
              </button>
            ) : (
              <span className={pillCls}>
                <span className="ui-sr-only">{desc}</span>
                <span aria-hidden="true" style={{ display: 'contents' }}>{pillInner}</span>
              </span>
            )}
          </li>
        );
      })}
    </ul>
  );
}
