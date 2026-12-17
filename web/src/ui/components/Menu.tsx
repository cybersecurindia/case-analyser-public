import { useEffect, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent as ReactMouseEvent, ReactElement, ReactNode } from 'react';
import { Check } from 'lucide-react';
import { cx } from '../lib/cx';
import { rovingKeyDown } from '../lib/hooks';
import type { Placement } from '../lib/position';
import { IconButton } from './IconButton';
import type { IconButtonProps } from './IconButton';
import { Popover } from './Popover';
import type { PopoverAnchor } from './Popover';
import './Menu.css';

export interface MenuItem {
  id: string;
  label: ReactNode;
  icon?: ReactNode;
  /** Keyboard hint shown at the right ("Ctrl+C"). */
  shortcut?: string;
  description?: ReactNode;
  danger?: boolean;
  disabled?: boolean;
  /** Renders a checkable item (menuitemcheckbox). */
  checked?: boolean;
  onSelect?: () => void;
}
export type MenuEntry = MenuItem | { type: 'separator' } | { type: 'label'; label: ReactNode };

function isItem(e: MenuEntry): e is MenuItem {
  return !('type' in e);
}

export interface MenuProps {
  open: boolean;
  onClose: () => void;
  anchor: PopoverAnchor;
  items: MenuEntry[];
  /** Called with the item id after its own onSelect. */
  onAction?: (id: string) => void;
  placement?: Placement;
  'aria-label'?: string;
  className?: string;
}

/** Keyboard-accessible menu (role="menu"): arrows, Home/End, typeahead, Enter/Space, Escape. */
export function Menu({ open, onClose, anchor, items, onAction, placement = 'bottom-start', className, ...aria }: MenuProps) {
  const ref = useRef<HTMLDivElement>(null);
  const typeahead = useRef({ s: '', t: 0 });

  useEffect(() => {
    if (!open) return;
    const id = requestAnimationFrame(() => {
      ref.current?.querySelector<HTMLElement>('[role^="menuitem"]:not([aria-disabled="true"])')?.focus();
    });
    return () => cancelAnimationFrame(id);
  }, [open]);

  const close = (restore = true) => {
    onClose();
    if (restore && anchor && 'focus' in anchor) (anchor as HTMLElement).focus();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (rovingKeyDown(e, ref.current, '[role^="menuitem"]', 'vertical')) return;
    if (e.key === 'Tab') {
      close(false);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      close();
      return;
    }
    if (e.key.length === 1 && /\S/.test(e.key)) {
      const now = Date.now();
      const ta = typeahead.current;
      ta.s = now - ta.t > 600 ? e.key.toLowerCase() : ta.s + e.key.toLowerCase();
      ta.t = now;
      const els = Array.from(ref.current?.querySelectorAll<HTMLElement>('[role^="menuitem"]') ?? []);
      els.find((el) => (el.textContent ?? '').trim().toLowerCase().startsWith(ta.s))?.focus();
    }
  };

  const activate = (it: MenuItem) => {
    if (it.disabled) return;
    it.onSelect?.();
    onAction?.(it.id);
    close();
  };

  return (
    <Popover
      open={open}
      onClose={() => close()}
      anchor={anchor}
      placement={placement}
      floatingRef={ref}
      role="menu"
      aria-label={aria['aria-label']}
      className={cx('ui-menu', className)}
    >
      <div onKeyDown={onKeyDown} style={{ display: 'contents' }}>
        {items.map((e, i) => {
          if (!isItem(e)) {
            return e.type === 'separator' ? (
              <div key={`s${i}`} role="separator" className="ui-menu__sep" />
            ) : (
              <div key={`l${i}`} role="presentation" className="ui-menu__label">
                {e.label}
              </div>
            );
          }
          const checkable = e.checked !== undefined;
          return (
            <div
              key={e.id}
              role={checkable ? 'menuitemcheckbox' : 'menuitem'}
              aria-checked={checkable ? e.checked : undefined}
              aria-disabled={e.disabled || undefined}
              tabIndex={-1}
              className={cx('ui-menu__item', e.danger && 'is-danger', e.disabled && 'is-disabled')}
              onClick={() => activate(e)}
              onKeyDown={(ev) => {
                if (ev.key === 'Enter' || ev.key === ' ') {
                  ev.preventDefault();
                  activate(e);
                }
              }}
            >
              <span className="ui-menu__icon" aria-hidden="true">
                {checkable ? e.checked ? <Check size={16} strokeWidth={2.2} /> : null : e.icon}
              </span>
              <span className="ui-menu__text">
                <span className="ui-menu__title">{e.label}</span>
                {e.description != null && <span className="ui-menu__desc">{e.description}</span>}
              </span>
              {e.shortcut && <kbd className="ui-menu__kbd">{e.shortcut}</kbd>}
            </div>
          );
        })}
      </div>
    </Popover>
  );
}

export interface MenuButtonProps extends Omit<IconButtonProps, 'onClick'> {
  items: MenuEntry[];
  onAction?: (id: string) => void;
  placement?: Placement;
}

/** Circle "⋯" button that opens a Menu. */
export function MenuButton({ items, onAction, placement = 'bottom-end', glyph = 'more', label, ...rest }: MenuButtonProps) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  return (
    <>
      <IconButton
        ref={setAnchor}
        glyph={glyph}
        label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') {
            e.preventDefault();
            setOpen(true);
          }
        }}
        {...rest}
      />
      <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} items={items} onAction={onAction} placement={placement} aria-label={label} />
    </>
  );
}

export interface ContextMenuProps {
  /** Items, or a function building them from the triggering event target. */
  items: MenuEntry[] | ((target: EventTarget | null) => MenuEntry[]);
  onAction?: (id: string) => void;
  disabled?: boolean;
  children: ReactElement | ReactElement[];
  'aria-label'?: string;
}

/** Right-click (and Shift+F10 / ContextMenu key) menu for everything inside `children`. */
export function ContextMenu({ items, onAction, disabled, children, ...aria }: ContextMenuProps) {
  const [state, setState] = useState<{ anchor: PopoverAnchor; items: MenuEntry[] } | null>(null);
  const openAt = (anchor: PopoverAnchor, target: EventTarget | null) =>
    setState({ anchor, items: typeof items === 'function' ? items(target) : items });
  return (
    <div
      className="ui-ctxmenu"
      onContextMenu={(e: ReactMouseEvent) => {
        if (disabled) return;
        e.preventDefault();
        openAt({ x: e.clientX, y: e.clientY }, e.target);
      }}
      onKeyDown={(e) => {
        if (disabled) return;
        if ((e.shiftKey && e.key === 'F10') || e.key === 'ContextMenu') {
          e.preventDefault();
          const t = e.target as HTMLElement;
          const r = t.getBoundingClientRect();
          openAt({ x: r.left + 12, y: r.top + r.height }, t);
        }
      }}
    >
      {children}
      <Menu
        open={!!state}
        onClose={() => setState(null)}
        anchor={state?.anchor ?? null}
        items={state?.items ?? []}
        onAction={onAction}
        placement="bottom-start"
        aria-label={aria['aria-label'] ?? 'Context menu'}
      />
    </div>
  );
}
