import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import { Tooltip } from './Tooltip';
import './IconRail.css';

export interface RailItem {
  id: string;
  icon: ReactNode;
  label: string;
  /** Red count dot (hidden when 0/undefined). */
  count?: number;
  disabled?: boolean;
}

export interface IconRailProps {
  items: RailItem[];
  value?: string;
  onChange?: (id: string) => void;
  /** Top slot (logo). */
  logo?: ReactNode;
  /** Items pinned to the bottom (settings…). */
  bottomItems?: RailItem[];
  /** Free bottom slot (avatar). */
  footer?: ReactNode;
  'aria-label'?: string;
  className?: string;
}

/** ref1 dark icon rail: active item in a white circle, red count dots, tooltips with labels. */
export function IconRail({ items, value, onChange, logo, bottomItems, footer, className, ...aria }: IconRailProps) {
  const btn = (it: RailItem) => {
    const active = it.id === value;
    const count = it.count && it.count > 0 ? (it.count > 99 ? '99+' : String(it.count)) : null;
    return (
      <li key={it.id}>
        <Tooltip content={it.label} placement="right">
          <button
            type="button"
            className={cx('ui-rail__btn', active && 'is-active')}
            aria-label={count ? `${it.label}, ${count} new` : it.label}
            aria-current={active ? 'page' : undefined}
            disabled={it.disabled}
            onClick={() => onChange?.(it.id)}
          >
            {it.icon}
            {count && <span className="ui-rail__count" aria-hidden="true">{count}</span>}
          </button>
        </Tooltip>
      </li>
    );
  };
  return (
    <nav className={cx('ui-rail', 'ui-surface-dark', className)} aria-label={aria['aria-label'] ?? 'Main'}>
      {logo != null && <div className="ui-rail__logo">{logo}</div>}
      <ul className="ui-rail__list">{items.map(btn)}</ul>
      {(bottomItems?.length || footer) && (
        <div className="ui-rail__bottom">
          {bottomItems && <ul className="ui-rail__list">{bottomItems.map(btn)}</ul>}
          {footer}
        </div>
      )}
    </nav>
  );
}
