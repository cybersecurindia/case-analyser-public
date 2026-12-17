import { useRef, useState } from 'react';
import type { CSSProperties, ReactNode, RefObject } from 'react';
import { createPortal } from 'react-dom';
import { cx } from '../lib/cx';
import { useDismiss, useIsoLayoutEffect } from '../lib/hooks';
import { computePosition } from '../lib/position';
import type { Placement, Rect } from '../lib/position';
import './Popover.css';

export type PopoverAnchor = HTMLElement | null | { x: number; y: number };

export interface PopoverProps {
  open: boolean;
  onClose: () => void;
  /** Element to attach to, or a viewport point (context menus). */
  anchor: PopoverAnchor;
  placement?: Placement;
  offset?: number;
  /** Make the popover at least as wide as the anchor. */
  matchWidth?: boolean;
  /** Close on outside click / Escape (default true). */
  dismissible?: boolean;
  /** Extra elements that count as "inside" for outside-click detection. */
  insideRefs?: Array<RefObject<HTMLElement | null>>;
  role?: string;
  id?: string;
  className?: string;
  style?: CSSProperties;
  'aria-label'?: string;
  'aria-labelledby'?: string;
  children: ReactNode;
  floatingRef?: RefObject<HTMLDivElement>;
}

function anchorRect(anchor: PopoverAnchor): Rect | null {
  if (!anchor) return null;
  if ('getBoundingClientRect' in anchor) {
    const r = anchor.getBoundingClientRect();
    return { left: r.left, top: r.top, width: r.width, height: r.height };
  }
  return { left: anchor.x, top: anchor.y, width: 0, height: 0 };
}

/** Portal-rendered floating surface positioned next to an anchor; flips and clamps inside the viewport. */
export function Popover({
  open,
  onClose,
  anchor,
  placement = 'bottom-start',
  offset = 8,
  matchWidth,
  dismissible = true,
  insideRefs = [],
  role,
  id,
  className,
  style,
  children,
  floatingRef,
  ...aria
}: PopoverProps) {
  const innerRef = useRef<HTMLDivElement>(null);
  const ref = floatingRef ?? innerRef;
  const anchorRef = useRef<HTMLElement | null>(null);
  anchorRef.current = anchor && 'getBoundingClientRect' in anchor ? anchor : null;
  const [pos, setPos] = useState<{ left: number; top: number; minWidth?: number } | null>(null);

  useDismiss(open && dismissible, [ref, anchorRef, ...insideRefs], onClose);

  useIsoLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    const update = () => {
      const el = ref.current;
      const a = anchorRect(anchor);
      if (!el || !a) return;
      const size = { width: Math.max(el.offsetWidth, matchWidth ? a.width : 0), height: el.offsetHeight };
      const p = computePosition(a, size, placement, anchor && 'getBoundingClientRect' in anchor ? offset : 2);
      setPos({ left: p.left, top: p.top, minWidth: matchWidth ? a.width : undefined });
    };
    update();
    window.addEventListener('resize', update);
    window.addEventListener('scroll', update, true);
    return () => {
      window.removeEventListener('resize', update);
      window.removeEventListener('scroll', update, true);
    };
  }, [open, anchor, placement, offset, matchWidth]);

  if (!open || typeof document === 'undefined') return null;
  return createPortal(
    <div
      ref={ref}
      id={id}
      role={role}
      className={cx('ui-popover', className)}
      style={{
        ...style,
        left: pos?.left ?? -9999,
        top: pos?.top ?? -9999,
        minWidth: pos?.minWidth,
        visibility: pos ? 'visible' : 'hidden',
      }}
      {...aria}
    >
      {children}
    </div>,
    document.body,
  );
}
