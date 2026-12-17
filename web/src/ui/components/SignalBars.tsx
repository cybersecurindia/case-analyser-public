import { cx } from '../lib/cx';
import './SignalBars.css';

export interface SignalBarsProps {
  /** Filled bars, 0..max. */
  level: number;
  max?: number;
  /** Accessible text, e.g. "High relevance". Defaults to "level of max". */
  label?: string;
  tone?: 'ink' | 'lime' | 'orange' | 'red';
  className?: string;
}

/** ref3 signal indicator: rising bars, unfilled ones muted. Use for relevance / hit strength / confidence. */
export function SignalBars({ level, max = 4, label, tone = 'ink', className }: SignalBarsProps) {
  return (
    <span className={cx('ui-signal', `ui-signal--${tone}`, className)} role="img" aria-label={label ?? `${level} of ${max}`}>
      {Array.from({ length: max }, (_, i) => (
        <i key={i} className={i < level ? 'is-on' : undefined} style={{ height: `${30 + (70 * (i + 1)) / max}%` }} />
      ))}
    </span>
  );
}
