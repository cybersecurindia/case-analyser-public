import type { HTMLAttributes, ReactNode } from 'react';
import { X } from 'lucide-react';
import { cx } from '../lib/cx';
import type { Tone } from '../lib/tones';
import { toneFill } from '../lib/tones';
import './Chip.css';

export interface ChipProps extends Omit<HTMLAttributes<HTMLElement>, 'onClick'> {
  /** lavender = value chip (ref1 "1h 12m"); cyan = time chip (ref2); dark = legend chip; outline; neutral; lime; orange. */
  tone?: 'lavender' | 'cyan' | 'lime' | 'orange' | 'neutral' | 'dark' | 'outline';
  size?: 'sm' | 'md';
  icon?: ReactNode;
  /** Coloured leading dot (legend chips). */
  dot?: Tone;
  /** Makes the chip a toggle button (filter chip). */
  onClick?: () => void;
  /** With onClick: toggle state (aria-pressed). */
  selected?: boolean;
  /** Shows a remove (×) button. */
  onRemove?: () => void;
  removeLabel?: string;
  disabled?: boolean;
}

export function Chip({
  tone = 'lavender',
  size = 'md',
  icon,
  dot,
  onClick,
  selected,
  onRemove,
  removeLabel,
  disabled,
  className,
  children,
  ...rest
}: ChipProps) {
  const cls = cx('ui-chip', `ui-chip--${tone}`, `ui-chip--${size}`, onClick && 'ui-chip--clickable', selected && 'is-selected', onRemove && 'ui-chip--removable', className);
  const content = (
    <>
      {dot && <span className="ui-chip__dot" style={{ background: toneFill(dot) }} aria-hidden="true" />}
      {icon && <span className="ui-chip__icon" aria-hidden="true">{icon}</span>}
      <span className="ui-chip__label">{children}</span>
    </>
  );
  if (onClick && !onRemove) {
    return (
      <button type="button" className={cls} onClick={onClick} aria-pressed={selected} disabled={disabled} {...(rest as HTMLAttributes<HTMLButtonElement>)}>
        {content}
      </button>
    );
  }
  return (
    <span className={cls} {...rest}>
      {onClick ? (
        <button type="button" className="ui-chip__main" onClick={onClick} aria-pressed={selected} disabled={disabled}>
          {content}
        </button>
      ) : (
        content
      )}
      {onRemove && (
        <button
          type="button"
          className="ui-chip__remove"
          onClick={onRemove}
          disabled={disabled}
          aria-label={removeLabel ?? `Remove ${typeof children === 'string' ? children : 'filter'}`}
        >
          <X size={12} strokeWidth={2.2} aria-hidden="true" />
        </button>
      )}
    </span>
  );
}
