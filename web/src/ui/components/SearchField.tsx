import { forwardRef, useState } from 'react';
import type { InputHTMLAttributes, ReactNode } from 'react';
import { Search, X } from 'lucide-react';
import { cx } from '../lib/cx';
import './SearchField.css';

export interface SearchFieldProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'size' | 'onChange' | 'onSubmit' | 'value' | 'defaultValue'> {
  value?: string;
  defaultValue?: string;
  onChange?: (value: string) => void;
  /** Enter pressed. */
  onSubmit?: (value: string) => void;
  /** pill = white pill (ref1); soft = rounded box with hairline (ref3); filled = grey fill. */
  variant?: 'pill' | 'soft' | 'filled';
  size?: 'sm' | 'md' | 'lg';
  /** Keyboard hint at the right ("Ctrl K"). */
  shortcut?: string;
  /** Accessible name (default "Search"). */
  label?: string;
  /** Show a clear (×) button when there is text (default true). */
  clearable?: boolean;
  /** Extra content at the right (filter button…). */
  trailing?: ReactNode;
}

export const SearchField = forwardRef<HTMLInputElement, SearchFieldProps>(function SearchField(
  { value, defaultValue = '', onChange, onSubmit, variant = 'pill', size = 'md', shortcut, label = 'Search', clearable = true, trailing, className, placeholder = 'Search', onKeyDown, ...rest },
  ref,
) {
  const [inner, setInner] = useState(defaultValue);
  const v = value ?? inner;
  const set = (s: string) => {
    if (value === undefined) setInner(s);
    onChange?.(s);
  };
  return (
    <div className={cx('ui-search', `ui-search--${variant}`, `ui-search--${size}`, className)}>
      <Search className="ui-search__icon" aria-hidden="true" strokeWidth={1.9} />
      <input
        ref={ref}
        type="search"
        aria-label={label}
        placeholder={placeholder}
        value={v}
        onChange={(e) => set(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') onSubmit?.(v);
          if (e.key === 'Escape' && v) {
            e.preventDefault();
            set('');
          }
          onKeyDown?.(e);
        }}
        className="ui-search__input"
        {...rest}
      />
      {clearable && v && (
        <button type="button" className="ui-search__clear" aria-label="Clear search" onClick={() => set('')}>
          <X size={15} strokeWidth={2} aria-hidden="true" />
        </button>
      )}
      {shortcut && !v && <kbd className="ui-search__kbd">{shortcut}</kbd>}
      {trailing}
    </div>
  );
});
