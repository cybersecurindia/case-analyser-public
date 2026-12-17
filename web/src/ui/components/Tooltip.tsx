import { cloneElement, isValidElement, useEffect, useId, useRef, useState } from 'react';
import type { ReactElement, ReactNode } from 'react';
import { cx } from '../lib/cx';
import type { Placement } from '../lib/position';
import { Popover } from './Popover';
import './Tooltip.css';

export interface TooltipProps {
  content: ReactNode;
  /** A single focusable element (button, link…). It receives aria-describedby. */
  children: ReactElement;
  placement?: Placement;
  /** Show delay in ms (default 350). */
  delay?: number;
  disabled?: boolean;
  className?: string;
}

/** Hover/focus tooltip (role="tooltip"), rendered in a portal. Escape hides it. */
export function Tooltip({ content, children, placement = 'top', delay = 350, disabled, className }: TooltipProps) {
  const id = useId();
  const wrap = useRef<HTMLSpanElement>(null);
  const timer = useRef<number>();
  const [open, setOpen] = useState(false);
  const show = () => {
    if (disabled) return;
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setOpen(true), delay);
  };
  const hide = () => {
    window.clearTimeout(timer.current);
    setOpen(false);
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const child = isValidElement(children)
    ? cloneElement(children as ReactElement<{ 'aria-describedby'?: string }>, { 'aria-describedby': open ? id : undefined })
    : children;
  return (
    <span
      ref={wrap}
      className="ui-tooltip-anchor"
      onPointerEnter={show}
      onPointerLeave={hide}
      onFocus={show}
      onBlur={hide}
      onKeyDown={(e) => e.key === 'Escape' && hide()}
    >
      {child}
      <Popover
        open={open}
        onClose={hide}
        anchor={wrap.current?.firstElementChild as HTMLElement | null}
        placement={placement}
        offset={8}
        role="tooltip"
        id={id}
        className={cx('ui-tooltip', className)}
      >
        {content}
      </Popover>
    </span>
  );
}
