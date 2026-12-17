import { createContext, forwardRef, useContext, useRef } from 'react';
import type { HTMLAttributes, KeyboardEvent, MouseEvent, ReactNode } from 'react';
import { cx } from '../lib/cx';
import { rovingKeyDown } from '../lib/hooks';
import './ListRow.css';

const RowListCtx = createContext(false);

export interface RowListProps extends HTMLAttributes<HTMLDivElement> {
  'aria-label': string;
  /** Multi-select listbox (aria-multiselectable). */
  multiselectable?: boolean;
  children: ReactNode;
}

/** Listbox container for ListRows: ↑/↓/Home/End move focus between rows, Enter/Space activates. */
export function RowList({ className, children, multiselectable, onKeyDown, ...rest }: RowListProps) {
  const ref = useRef<HTMLDivElement>(null);
  return (
    <RowListCtx.Provider value={true}>
      <div
        ref={ref}
        role="listbox"
        aria-multiselectable={multiselectable || undefined}
        className={cx('ui-rowlist', className)}
        onKeyDown={(e) => {
          rovingKeyDown(e, ref.current, '.ui-row[role="option"]', 'vertical');
          onKeyDown?.(e);
        }}
        {...rest}
      >
        {children}
      </div>
    </RowListCtx.Provider>
  );
}

export interface ListRowWarning {
  /** Uppercase strip text ("ENCRYPTED · EXTENSION MISMATCH"). */
  text: ReactNode;
  /** Right side of the strip ("3 HITS", "8 MIN LATE"). */
  trailing?: ReactNode;
  tone?: 'warn' | 'alert';
}

export interface ListRowProps extends Omit<HTMLAttributes<HTMLDivElement>, 'title' | 'onClick'> {
  /** Bold primary id / name. */
  title: ReactNode;
  /** Status badge right after the title. */
  badge?: ReactNode;
  /** Small inline adornment after the badge (signal icon, lock…). */
  adornment?: ReactNode;
  /** Right-aligned metrics on the first line, separated by hairlines. */
  metrics?: ReactNode[];
  /** Muted second line. */
  secondary?: ReactNode;
  /** Third line (darker), e.g. the custodian. */
  tertiary?: ReactNode;
  /** Small uppercase status at the bottom right ("REVIEWED"). */
  status?: ReactNode;
  /** Leading visual (icon tile, avatar). */
  leading?: ReactNode;
  /** ⚠ footer strip. */
  warning?: ListRowWarning;
  selected?: boolean;
  /** Smaller paddings/type for dense lists. */
  dense?: boolean;
  onClick?: (e: MouseEvent<HTMLDivElement> | KeyboardEvent<HTMLDivElement>) => void;
}

function WarnIcon({ tone }: { tone: 'warn' | 'alert' }) {
  return (
    <svg className="ui-row__warn-icon" width="18" height="16" viewBox="0 0 18 16" aria-hidden="true">
      <path d="M7.27 1.5a2 2 0 0 1 3.46 0l6.5 11.25A2 2 0 0 1 15.5 15.75h-13A2 2 0 0 1 .77 12.75z" fill={tone === 'alert' ? 'var(--red)' : 'var(--orange)'} />
      <rect x="8.1" y="5" width="1.8" height="5.4" rx=".9" fill={tone === 'alert' ? '#fff' : 'var(--orange-ink)'} />
      <circle cx="9" cy="12.4" r="1.05" fill={tone === 'alert' ? '#fff' : 'var(--orange-ink)'} />
    </svg>
  );
}

/**
 * ref3 list row: **title** + BADGE + adornment … metrics | metrics, muted secondary line, tertiary line with an
 * uppercase status on the right, optional ⚠ footer strip. Selected rows lift into an elevated card.
 */
export const ListRow = forwardRef<HTMLDivElement, ListRowProps>(function ListRow(
  { title, badge, adornment, metrics, secondary, tertiary, status, leading, warning, selected, dense, onClick, className, onKeyDown, ...rest },
  ref,
) {
  const inList = useContext(RowListCtx);
  const interactive = inList || !!onClick;
  const role = inList ? 'option' : onClick ? 'button' : undefined;
  return (
    <div
      ref={ref}
      role={role}
      aria-selected={inList ? !!selected : undefined}
      aria-pressed={!inList && onClick && selected !== undefined ? selected : undefined}
      tabIndex={interactive ? (inList ? (selected ? 0 : -1) : 0) : undefined}
      className={cx('ui-row', interactive && 'is-interactive', selected && 'is-selected', dense && 'ui-row--dense', warning && 'has-warning', className)}
      onClick={onClick}
      onKeyDown={(e) => {
        if (onClick && (e.key === 'Enter' || e.key === ' ') && e.target === e.currentTarget) {
          e.preventDefault();
          onClick(e);
        }
        onKeyDown?.(e);
      }}
      {...rest}
    >
      <div className="ui-row__main">
        {leading != null && <div className="ui-row__leading">{leading}</div>}
        <div className="ui-row__body">
          <div className="ui-row__line1">
            <span className="ui-row__title">{title}</span>
            {badge}
            {adornment != null && <span className="ui-row__adorn">{adornment}</span>}
            {metrics && metrics.length > 0 && (
              <span className="ui-row__metrics ui-tnum">
                {metrics.map((m, i) => (
                  <span key={i} className="ui-row__metric">
                    {m}
                  </span>
                ))}
              </span>
            )}
          </div>
          {secondary != null && <div className="ui-row__secondary">{secondary}</div>}
          {(tertiary != null || status != null) && (
            <div className="ui-row__line3">
              <span className="ui-row__tertiary">{tertiary}</span>
              {status != null && <span className="ui-row__status">{status}</span>}
            </div>
          )}
        </div>
      </div>
      {warning && (
        <div className={cx('ui-row__warning', `is-${warning.tone ?? 'warn'}`)}>
          <WarnIcon tone={warning.tone ?? 'warn'} />
          <span className="ui-row__warning-text">{warning.text}</span>
          {warning.trailing != null && <span className="ui-row__warning-trail">{warning.trailing}</span>}
        </div>
      )}
    </div>
  );
});
