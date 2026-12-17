import { forwardRef } from 'react';
import type { InputHTMLAttributes, ReactNode } from 'react';
import { Check, Minus } from 'lucide-react';
import { cx } from '../lib/cx';
import './Checkbox.css';

export interface CheckboxProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'onChange' | 'size'> {
  checked?: boolean;
  onChange?: (checked: boolean) => void;
  label?: ReactNode;
  indeterminate?: boolean;
  /** square = ref2 task checkbox; circle = ref1 follow-up check. */
  shape?: 'square' | 'circle';
}

/** Native checkbox with a custom square (ref2) or round (ref1) box. */
export const Checkbox = forwardRef<HTMLInputElement, CheckboxProps>(function Checkbox(
  { checked, onChange, label, indeterminate, shape = 'square', className, disabled, ...rest },
  ref,
) {
  return (
    <label className={cx('ui-check', `ui-check--${shape}`, disabled && 'is-disabled', className)}>
      <input
        ref={(el) => {
          if (el) el.indeterminate = !!indeterminate;
          if (typeof ref === 'function') ref(el);
          else if (ref) ref.current = el;
        }}
        type="checkbox"
        className="ui-check__input"
        checked={checked}
        disabled={disabled}
        aria-checked={indeterminate ? 'mixed' : undefined}
        onChange={(e) => onChange?.(e.target.checked)}
        {...rest}
      />
      <span className={cx('ui-check__box', (checked || indeterminate) && 'is-on')} aria-hidden="true">
        {indeterminate ? <Minus strokeWidth={3} /> : checked ? <Check strokeWidth={3} /> : null}
      </span>
      {label != null && <span className="ui-check__label">{label}</span>}
    </label>
  );
});
