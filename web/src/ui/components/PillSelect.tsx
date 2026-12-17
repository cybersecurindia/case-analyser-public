import { useEffect, useId, useRef, useState } from 'react';
import type { KeyboardEvent, ReactNode } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import { cx } from '../lib/cx';
import { Popover } from './Popover';
import './PillSelect.css';

export interface PillSelectOption<T extends string = string> {
  value: T;
  label: ReactNode;
  disabled?: boolean;
}

export interface PillSelectProps<T extends string = string> {
  options: PillSelectOption<T>[];
  value: T;
  onChange: (value: T) => void;
  /** Accessible name ("Period"). */
  label: string;
  /** outline = hairline pill (ref2 light); dark = grey pill on dark cards (ref2 "Weekly ▾"); soft = grey fill. */
  variant?: 'outline' | 'dark' | 'soft';
  size?: 'sm' | 'md';
  disabled?: boolean;
  className?: string;
}

/** "Weekly ▾" — a pill button opening a listbox (↑/↓, Home/End, Enter, Escape, typeahead). */
export function PillSelect<T extends string = string>({ options, value, onChange, label, variant = 'outline', size = 'md', disabled, className }: PillSelectProps<T>) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const btn = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const listId = useId();
  const current = options.find((o) => o.value === value);

  useEffect(() => {
    if (!open) return;
    setActive(Math.max(0, options.findIndex((o) => o.value === value)));
    const raf = requestAnimationFrame(() => list.current?.focus());
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const choose = (i: number) => {
    const o = options[i];
    if (!o || o.disabled) return;
    onChange(o.value);
    setOpen(false);
    btn.current?.focus();
  };

  const onListKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const n = options.length;
    const step = (d: number) => {
      let i = active;
      for (let k = 0; k < n; k++) {
        i = (i + d + n) % n;
        if (!options[i].disabled) break;
      }
      return i;
    };
    if (e.key === 'ArrowDown') setActive(step(1));
    else if (e.key === 'ArrowUp') setActive(step(-1));
    else if (e.key === 'Home') setActive(0);
    else if (e.key === 'End') setActive(n - 1);
    else if (e.key === 'Enter' || e.key === ' ') choose(active);
    else if (e.key === 'Escape' || e.key === 'Tab') {
      setOpen(false);
      if (e.key === 'Escape') btn.current?.focus();
      return;
    } else if (e.key.length === 1) {
      const i = options.findIndex((o) => String(typeof o.label === 'string' ? o.label : o.value).toLowerCase().startsWith(e.key.toLowerCase()));
      if (i >= 0) setActive(i);
      return;
    } else return;
    e.preventDefault();
  };

  return (
    <>
      <button
        ref={btn}
        type="button"
        className={cx('ui-pillselect', `ui-pillselect--${variant}`, `ui-pillselect--${size}`, open && 'is-open', className)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={`${label}: ${typeof current?.label === 'string' ? current.label : value}`}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            setOpen(true);
          }
        }}
      >
        <span>{current?.label ?? value}</span>
        <ChevronDown size={16} strokeWidth={2} aria-hidden="true" className="ui-pillselect__chev" />
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchor={btn.current} placement="bottom-end" matchWidth className="ui-pillselect__pop">
        <div
          ref={list}
          id={listId}
          role="listbox"
          tabIndex={-1}
          aria-label={label}
          aria-activedescendant={`${listId}-${active}`}
          onKeyDown={onListKey}
          className="ui-pillselect__list"
        >
          {options.map((o, i) => (
            <div
              key={o.value}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={o.value === value}
              aria-disabled={o.disabled || undefined}
              className={cx('ui-pillselect__opt', i === active && 'is-active', o.disabled && 'is-disabled')}
              onPointerEnter={() => setActive(i)}
              onClick={() => choose(i)}
            >
              <span>{o.label}</span>
              {o.value === value && <Check size={15} strokeWidth={2.2} aria-hidden="true" />}
            </div>
          ))}
        </div>
      </Popover>
    </>
  );
}
