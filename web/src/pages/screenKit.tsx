// Small layout helpers shared by the Examiner analysis screens (Keywords, Timeline, Communications, Tags,
// Evidence, Audit). Composes web/src/ui components; no colours of its own (tokens only, see screenKit.css).
import { forwardRef, type InputHTMLAttributes, type ReactNode, type TextareaHTMLAttributes } from 'react';
import { Copy } from 'lucide-react';
import { cx, IconButton } from '../ui';
import { fmtNum } from '../lib/format';
import './screenKit.css';

/** Scrolling page body on the canvas. `fill` = full-height screen (no page scroll, e.g. the graph). */
export function Page({ children, className, fill }: { children: ReactNode; className?: string; fill?: boolean }) {
  return <div className={cx('xs-page', 'ui-app', fill && 'xs-page--fill', className)}>{children}</div>;
}

/** Screen header: light display title, muted subtitle, optional inline badge and right-aligned actions. */
export function PageHead({ title, subtitle, badge, actions }: { title: ReactNode; subtitle?: ReactNode; badge?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="xs-head">
      <div className="xs-head__titles">
        <div className="xs-head__row">
          <h1 className="ui-display-l xs-head__title">{title}</h1>
          {badge}
        </div>
        {subtitle != null && <p className="xs-head__sub">{subtitle}</p>}
      </div>
      {actions != null && <div className="xs-head__actions">{actions}</div>}
    </header>
  );
}

/** Small uppercase section label. */
export function SectionLabel({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return <div className="xs-label"><span className="ui-micro">{children}</span>{right != null && <span className="xs-label__right">{right}</span>}</div>;
}

/** "1–100 of 779 · ‹ Page 1 / 8 ›" pager. */
export function Pager({ page, pageSize, total, onPage, className }: { page: number; pageSize: number; total: number; onPage: (p: number) => void; className?: string }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return (
    <nav className={cx('xs-pager', className)} aria-label="Pages">
      <span className="ui-tnum">{total === 0 ? '0' : `${fmtNum((page - 1) * pageSize + 1)}–${fmtNum(Math.min(total, page * pageSize))}`} of {fmtNum(total)}</span>
      <span className="xs-pager__nav">
        <IconButton glyph="prev" label="Previous page" size="sm" variant="outline" disabled={page <= 1} onClick={() => onPage(page - 1)} />
        <span className="ui-tnum">Page {fmtNum(page)} / {fmtNum(pages)}</span>
        <IconButton glyph="next" label="Next page" size="sm" variant="outline" disabled={page >= pages} onClick={() => onPage(page + 1)} />
      </span>
    </nav>
  );
}

/** Labelled form field. */
export function Field({ label, hint, children }: { label: ReactNode; hint?: ReactNode; children: ReactNode }) {
  return (
    <label className="xs-field">
      <span className="xs-field__label">{label}</span>
      {children}
      {hint != null && <span className="xs-field__hint">{hint}</span>}
    </label>
  );
}

export const TextInput = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function TextInput({ className, ...rest }, ref) {
  return <input ref={ref} className={cx('xs-input', className)} {...rest} />;
});

export const TextArea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function TextArea({ className, ...rest }, ref) {
  return <textarea ref={ref} className={cx('xs-input', 'xs-textarea', className)} {...rest} />;
});

/** Hash / identifier in mono with a copy button. */
export function HashText({ value, label = 'Copy', onCopy, short }: { value: string; label?: string; onCopy: (v: string) => void; short?: boolean }) {
  return (
    <span className="xs-hash">
      <span className="ui-mono xs-hash__text" title={value}>{short ? `${value.slice(0, 16)}…${value.slice(-12)}` : value}</span>
      <IconButton icon={<Copy size={14} strokeWidth={1.75} aria-hidden="true" />} label={label} size="sm" variant="ghost" onClick={(e) => { e.stopPropagation(); onCopy(value); }} />
    </span>
  );
}
