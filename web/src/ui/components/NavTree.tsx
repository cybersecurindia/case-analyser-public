import { useMemo, useRef } from 'react';
import type { KeyboardEvent, ReactNode } from 'react';
import { ChevronDown } from 'lucide-react';
import { cx } from '../lib/cx';
import { useControllable } from '../lib/hooks';
import './NavTree.css';

export interface NavItem {
  id: string;
  label: ReactNode;
  icon?: ReactNode;
  /** Right-aligned count / badge. */
  count?: ReactNode;
  children?: NavItem[];
  disabled?: boolean;
}

export interface NavSection {
  id?: string;
  /** Small uppercase label ("VEHICLES & STAFF"). */
  label?: ReactNode;
  items: NavItem[];
}

export interface NavTreeProps {
  sections: NavSection[];
  /** Selected item id. */
  value?: string;
  onSelect?: (id: string, item: NavItem) => void;
  expanded?: string[];
  defaultExpanded?: string[];
  onExpandedChange?: (ids: string[]) => void;
  /** Render a collapse chevron on parents (default true). */
  collapsible?: boolean;
  'aria-label': string;
  className?: string;
}

interface Flat { item: NavItem; level: number; parent?: string }

/** ref3 sidebar tree: icons, section labels, counts, rounded connector lines; full tree keyboard model. */
export function NavTree({ sections, value, onSelect, expanded, defaultExpanded, onExpandedChange, collapsible = true, className, ...aria }: NavTreeProps) {
  const allParents = useMemo(() => {
    const out: string[] = [];
    const walk = (xs: NavItem[]) => xs.forEach((x) => x.children?.length && (out.push(x.id), walk(x.children)));
    sections.forEach((s) => walk(s.items));
    return out;
  }, [sections]);
  const [open, setOpen] = useControllable<string[]>(expanded, defaultExpanded ?? allParents, onExpandedChange);
  const openSet = new Set(open);
  const root = useRef<HTMLDivElement>(null);

  const visible: Flat[] = [];
  const walk = (xs: NavItem[], level: number, parent?: string) =>
    xs.forEach((x) => {
      visible.push({ item: x, level, parent });
      if (x.children?.length && openSet.has(x.id)) walk(x.children, level + 1, x.id);
    });
  sections.forEach((s) => walk(s.items, 1));
  const focusId = visible.some((v) => v.item.id === value) ? value : visible[0]?.item.id;

  const focus = (id?: string) => {
    if (!id) return;
    root.current?.querySelector<HTMLElement>(`[data-nav-id="${CSS.escape(id)}"]`)?.focus();
  };
  const toggle = (id: string, to?: boolean) => {
    const isOpen = openSet.has(id);
    const next = to ?? !isOpen;
    if (next === isOpen) return;
    setOpen(next ? [...open, id] : open.filter((x) => x !== id));
  };

  const onKey = (e: KeyboardEvent<HTMLLIElement>, f: Flat) => {
    const i = visible.findIndex((v) => v.item.id === f.item.id);
    const has = !!f.item.children?.length;
    switch (e.key) {
      case 'ArrowDown': focus(visible[i + 1]?.item.id); break;
      case 'ArrowUp': focus(visible[i - 1]?.item.id); break;
      case 'Home': focus(visible[0]?.item.id); break;
      case 'End': focus(visible[visible.length - 1]?.item.id); break;
      case 'ArrowRight':
        if (has && !openSet.has(f.item.id)) toggle(f.item.id, true);
        else if (has) focus(f.item.children?.[0]?.id);
        break;
      case 'ArrowLeft':
        if (has && openSet.has(f.item.id)) toggle(f.item.id, false);
        else focus(f.parent);
        break;
      case 'Enter':
      case ' ':
        if (!f.item.disabled) onSelect?.(f.item.id, f.item);
        break;
      default:
        return;
    }
    e.preventDefault();
    e.stopPropagation();
  };

  const renderItems = (xs: NavItem[], level: number, parent?: string): ReactNode =>
    xs.map((x) => {
      const has = !!x.children?.length;
      const isOpen = has && openSet.has(x.id);
      const sel = x.id === value;
      const f: Flat = { item: x, level, parent };
      return (
        <li
          key={x.id}
          role="treeitem"
          data-nav-id={x.id}
          aria-level={level}
          aria-selected={sel}
          aria-expanded={has ? isOpen : undefined}
          aria-disabled={x.disabled || undefined}
          tabIndex={x.id === focusId ? 0 : -1}
          className={cx('ui-navtree__li', level > 1 && 'is-child')}
          onKeyDown={(e) => onKey(e, f)}
        >
          <div
            className={cx('ui-navtree__row', sel && 'is-selected', x.disabled && 'is-disabled')}
            onClick={() => {
              if (x.disabled) return;
              if (has && collapsible && (sel || !onSelect)) toggle(x.id);
              onSelect?.(x.id, x);
            }}
          >
            {x.icon != null && <span className="ui-navtree__icon" aria-hidden="true">{x.icon}</span>}
            <span className="ui-navtree__label">{x.label}</span>
            {x.count != null && <span className="ui-navtree__count ui-tnum">{x.count}</span>}
            {has && collapsible && (
              <span
                className={cx('ui-navtree__chev', isOpen && 'is-open')}
                aria-hidden="true"
                onClick={(e) => {
                  e.stopPropagation();
                  toggle(x.id);
                }}
              >
                <ChevronDown size={15} strokeWidth={2} />
              </span>
            )}
          </div>
          {has && isOpen && (
            <ul role="group" className={cx('ui-navtree__group', x.icon == null && 'no-icon')}>
              {renderItems(x.children!, level + 1, x.id)}
            </ul>
          )}
        </li>
      );
    });

  return (
    <div ref={root} role="tree" aria-label={aria['aria-label']} className={cx('ui-navtree', className)}>
      {sections.map((s, si) => (
        <div key={s.id ?? si} className="ui-navtree__section" role="none">
          {s.label != null && (
            <div className="ui-navtree__seclabel" role="none">
              {s.label}
            </div>
          )}
          <ul role="none" className="ui-navtree__list">
            {renderItems(s.items, 1)}
          </ul>
        </div>
      ))}
    </div>
  );
}
