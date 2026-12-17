import { cx } from '../lib/cx';
import './PagerDots.css';

export interface PagerDotsProps {
  count: number;
  index: number;
  onChange?: (index: number) => void;
  /** Accessible name of the group (default "Pages"). */
  label?: string;
  className?: string;
}

/** ref2 pagination: small dots, the current one stretched into a pill. */
export function PagerDots({ count, index, onChange, label = 'Pages', className }: PagerDotsProps) {
  return (
    <div className={cx('ui-pager', className)} role="group" aria-label={label}>
      {Array.from({ length: count }, (_, i) =>
        onChange ? (
          <button
            key={i}
            type="button"
            className={cx('ui-pager__dot', i === index && 'is-active')}
            aria-label={`Page ${i + 1} of ${count}`}
            aria-current={i === index ? 'page' : undefined}
            onClick={() => onChange(i)}
          />
        ) : (
          <span key={i} className={cx('ui-pager__dot', i === index && 'is-active')} aria-hidden="true" />
        ),
      )}
      {!onChange && <span className="ui-sr-only">{`Page ${index + 1} of ${count}`}</span>}
    </div>
  );
}
