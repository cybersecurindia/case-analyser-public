// Small form primitives (the design system has no text field yet): labelled input / textarea styled with tokens.
import { forwardRef, useId, type InputHTMLAttributes, type ReactNode, type TextareaHTMLAttributes } from 'react';
import { cx } from '../../ui';

export function Field({ label, hint, children, className, htmlFor }: { label: ReactNode; hint?: ReactNode; children: ReactNode; className?: string; htmlFor?: string }) {
  return (
    <div className={cx('fx-field', className)}>
      <label className="fx-field__label ui-micro" htmlFor={htmlFor}>{label}</label>
      {children}
      {hint != null && <div className="fx-field__hint ui-small">{hint}</div>}
    </div>
  );
}

export const TextInput = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement> & { label?: ReactNode; hint?: ReactNode }>(
  function TextInput({ label, hint, className, id, ...rest }, ref) {
    const auto = useId();
    const input = <input ref={ref} id={id ?? auto} className={cx('fx-input', className)} {...rest} />;
    return label != null ? <Field label={label} hint={hint} htmlFor={id ?? auto}>{input}</Field> : input;
  },
);

export const TextArea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement> & { label?: ReactNode; hint?: ReactNode }>(
  function TextArea({ label, hint, className, id, ...rest }, ref) {
    const auto = useId();
    const ta = <textarea ref={ref} id={id ?? auto} className={cx('fx-input fx-textarea', className)} {...rest} />;
    return label != null ? <Field label={label} hint={hint} htmlFor={id ?? auto}>{ta}</Field> : ta;
  },
);
