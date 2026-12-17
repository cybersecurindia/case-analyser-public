import { forwardRef } from 'react';
import type { ButtonHTMLAttributes, ReactNode } from 'react';
import {
  ArrowUpRight, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Ellipsis, EllipsisVertical, Filter, Pencil,
  Plus, Search, X,
} from 'lucide-react';
import { cx } from '../lib/cx';
import './IconButton.css';

export type IconGlyph =
  | 'arrow' | 'prev' | 'next' | 'up' | 'down' | 'more' | 'more-vertical' | 'close' | 'edit' | 'search' | 'filter' | 'add';

const GLYPHS: Record<IconGlyph, typeof ArrowUpRight> = {
  arrow: ArrowUpRight,
  prev: ChevronLeft,
  next: ChevronRight,
  up: ChevronUp,
  down: ChevronDown,
  more: Ellipsis,
  'more-vertical': EllipsisVertical,
  close: X,
  edit: Pencil,
  search: Search,
  filter: Filter,
  add: Plus,
};

export interface IconButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'children'> {
  /** Accessible name (also used as the native tooltip unless `title` is given). Required. */
  label: string;
  /** Preset icon: ↗ ‹ › ⋯ etc. */
  glyph?: IconGlyph;
  /** Custom icon element (overrides glyph). */
  icon?: ReactNode;
  /** soft = grey circle (ref1 ↗); outline = hairline circle (ref2 ‹ ›); ghost; solid = dark; accent = lime. */
  variant?: 'soft' | 'outline' | 'ghost' | 'solid' | 'accent' | 'card';
  size?: 'sm' | 'md' | 'lg';
  /** Toggle state; renders aria-pressed. */
  pressed?: boolean;
}

export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  { label, glyph = 'arrow', icon, variant = 'soft', size = 'md', pressed, className, title, type = 'button', ...rest },
  ref,
) {
  const G = GLYPHS[glyph];
  const px = size === 'sm' ? 16 : size === 'lg' ? 20 : 18;
  return (
    <button
      ref={ref}
      type={type}
      aria-label={label}
      title={title ?? label}
      aria-pressed={pressed}
      className={cx('ui-iconbtn', `ui-iconbtn--${variant}`, `ui-iconbtn--${size}`, pressed && 'is-pressed', className)}
      {...rest}
    >
      {icon ?? <G size={px} strokeWidth={1.75} aria-hidden="true" />}
    </button>
  );
});
