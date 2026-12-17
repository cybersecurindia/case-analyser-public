import type { HTMLAttributes, ReactNode } from 'react';
import { cx } from '../lib/cx';
import type { StatusTone } from '../lib/tones';
import './Badge.css';

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: StatusTone;
  /** solid = filled accent (ref3 "DRIVING"); soft = tinted; outline = hairline. */
  variant?: 'solid' | 'soft' | 'outline';
  size?: 'sm' | 'md';
  /** tag = 6px corners (ref3), pill = fully rounded. */
  shape?: 'tag' | 'pill';
  icon?: ReactNode;
  /** Leading status dot. */
  dot?: boolean;
  /** Uppercase + tracking (default true). */
  caps?: boolean;
}

export function Badge({
  tone = 'neutral',
  variant = 'solid',
  size = 'md',
  shape = 'tag',
  icon,
  dot,
  caps = true,
  className,
  children,
  ...rest
}: BadgeProps) {
  return (
    <span
      className={cx('ui-badge', `ui-badge--${tone}`, `ui-badge--${variant}`, `ui-badge--${size}`, `ui-badge--${shape}`, caps && 'ui-badge--caps', className)}
      {...rest}
    >
      {dot && <span className="ui-badge__dot" aria-hidden="true" />}
      {icon}
      {children}
    </span>
  );
}
