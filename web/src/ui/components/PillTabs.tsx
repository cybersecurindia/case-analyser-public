import { useRef } from 'react';
import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import { rovingKeyDown, useControllable } from '../lib/hooks';
import './PillTabs.css';

export interface PillTab {
  id: string;
  label: ReactNode;
  icon?: ReactNode;
  count?: ReactNode;
  disabled?: boolean;
}

export interface PillTabsProps {
  items: PillTab[];
  value?: string;
  defaultValue?: string;
  onChange?: (id: string) => void;
  /** segmented = grey track, white selected pill; dark = charcoal selected pill; outline = separate outlined pills. */
  variant?: 'segmented' | 'dark' | 'outline';
  size?: 'sm' | 'md';
  /** Stretch tabs to fill the width. */
  fill?: boolean;
  /** Return the id of the tabpanel each tab controls (sets aria-controls). */
  panelId?: (tabId: string) => string;
  /** Prefix for tab element ids (tab id = `${idPrefix}-${tab.id}`), so panels can use aria-labelledby. */
  idPrefix?: string;
  'aria-label': string;
  className?: string;
}

/** Pill-shaped tablist with roving focus and automatic activation (←/→, Home/End). */
export function PillTabs({ items, value, defaultValue, onChange, variant = 'segmented', size = 'md', fill, panelId, idPrefix, className, ...aria }: PillTabsProps) {
  const ref = useRef<HTMLDivElement>(null);
  const [current, setCurrent] = useControllable(value, defaultValue ?? items[0]?.id ?? '', onChange);
  return (
    <div
      ref={ref}
      role="tablist"
      aria-label={aria['aria-label']}
      className={cx('ui-tabs', `ui-tabs--${variant}`, `ui-tabs--${size}`, fill && 'ui-tabs--fill', className)}
      onKeyDown={(e) => {
        if (rovingKeyDown(e, ref.current, '[role="tab"]', 'horizontal')) {
          const id = (document.activeElement as HTMLElement | null)?.dataset.tab;
          if (id) setCurrent(id);
        }
      }}
    >
      {items.map((t) => {
        const sel = t.id === current;
        return (
          <button
            key={t.id}
            type="button"
            role="tab"
            id={idPrefix ? `${idPrefix}-${t.id}` : undefined}
            data-tab={t.id}
            aria-selected={sel}
            aria-controls={panelId?.(t.id)}
            tabIndex={sel ? 0 : -1}
            disabled={t.disabled}
            className={cx('ui-tabs__tab', sel && 'is-selected')}
            onClick={() => setCurrent(t.id)}
          >
            {t.icon && <span className="ui-tabs__icon" aria-hidden="true">{t.icon}</span>}
            <span>{t.label}</span>
            {t.count != null && <span className="ui-tabs__count ui-tnum">{t.count}</span>}
          </button>
        );
      })}
    </div>
  );
}
