import { useId } from 'react';
import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import { useControllable } from '../lib/hooks';
import './Toggle.css';

export interface ToggleProps {
  checked?: boolean;
  defaultChecked?: boolean;
  onChange?: (checked: boolean) => void;
  /** Visible label (also the accessible name). */
  label?: ReactNode;
  /** Accessible name when there is no visible label. */
  'aria-label'?: string;
  description?: ReactNode;
  size?: 'sm' | 'md';
  disabled?: boolean;
  /** Put the switch before the label (default after, settings-row style). */
  switchFirst?: boolean;
  className?: string;
}

/** On/off switch (role="switch"); lime when on. */
export function Toggle({ checked, defaultChecked = false, onChange, label, description, size = 'md', disabled, switchFirst, className, ...aria }: ToggleProps) {
  const [on, setOn] = useControllable(checked, defaultChecked, onChange);
  const id = useId();
  const sw = (
    <button
      type="button"
      role="switch"
      id={id}
      aria-checked={on}
      aria-label={label == null ? aria['aria-label'] : undefined}
      aria-labelledby={label != null ? `${id}-l` : undefined}
      aria-describedby={description != null ? `${id}-d` : undefined}
      disabled={disabled}
      className={cx('ui-switch', `ui-switch--${size}`, on && 'is-on')}
      onClick={() => setOn(!on)}
    >
      <span className="ui-switch__thumb" aria-hidden="true" />
    </button>
  );
  if (label == null) return <span className={className}>{sw}</span>;
  return (
    <div className={cx('ui-toggle', switchFirst && 'ui-toggle--switch-first', disabled && 'is-disabled', className)}>
      {switchFirst && sw}
      <label className="ui-toggle__text" htmlFor={id}>
        <span id={`${id}-l`} className="ui-toggle__label">{label}</span>
        {description != null && <span id={`${id}-d`} className="ui-toggle__desc">{description}</span>}
      </label>
      {!switchFirst && sw}
    </div>
  );
}

export const Switch = Toggle;
