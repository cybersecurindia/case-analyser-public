import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { CircleAlert, CircleCheck, Info, TriangleAlert, X } from 'lucide-react';
import { cx } from '../lib/cx';
import './Toast.css';

export type ToastTone = 'success' | 'warn' | 'alert' | 'info' | 'neutral';

export interface ToastOptions {
  title: ReactNode;
  description?: ReactNode;
  tone?: ToastTone;
  /** ms before auto-dismiss; 0 keeps it until closed (default 5000, alerts 8000). */
  duration?: number;
  action?: { label: string; onClick: () => void };
}

export interface ToastProps extends ToastOptions {
  onClose?: () => void;
  className?: string;
}

const ICONS: Record<ToastTone, typeof Info> = {
  success: CircleCheck,
  warn: TriangleAlert,
  alert: CircleAlert,
  info: Info,
  neutral: Info,
};

/** Presentational toast (dark floating card). Use ToastProvider + useToast() to queue them. */
export function Toast({ title, description, tone = 'neutral', action, onClose, className }: ToastProps) {
  const Icon = ICONS[tone];
  return (
    <div className={cx('ui-toast', `ui-toast--${tone}`, 'ui-surface-dark', className)} role={tone === 'alert' ? 'alert' : 'status'}>
      <span className="ui-toast__icon" aria-hidden="true">
        <Icon size={18} strokeWidth={2} />
      </span>
      <div className="ui-toast__text">
        <div className="ui-toast__title">{title}</div>
        {description != null && <div className="ui-toast__desc">{description}</div>}
      </div>
      {action && (
        <button type="button" className="ui-toast__action" onClick={action.onClick}>
          {action.label}
        </button>
      )}
      {onClose && (
        <button type="button" className="ui-toast__close" aria-label="Dismiss notification" onClick={onClose}>
          <X size={16} strokeWidth={2} aria-hidden="true" />
        </button>
      )}
    </div>
  );
}

interface ToastApi {
  show: (opts: ToastOptions) => string;
  dismiss: (id: string) => void;
}

const ToastCtx = createContext<ToastApi | null>(null);

function TimedToast({ t, onDone }: { t: ToastOptions & { id: string }; onDone: (id: string) => void }) {
  const [paused, setPaused] = useState(false);
  const left = useRef(t.duration ?? (t.tone === 'alert' ? 8000 : 5000));
  useEffect(() => {
    if (paused || left.current <= 0) return;
    const start = Date.now();
    const h = window.setTimeout(() => onDone(t.id), left.current);
    return () => {
      window.clearTimeout(h);
      left.current -= Date.now() - start;
    };
  }, [paused, t.id, onDone]);
  return (
    <div onPointerEnter={() => setPaused(true)} onPointerLeave={() => setPaused(false)} onFocus={() => setPaused(true)} onBlur={() => setPaused(false)}>
      <Toast {...t} onClose={() => onDone(t.id)} />
    </div>
  );
}

/** Queue + live region for toasts. Wrap the app once; call useToast().show({...}). */
export function ToastProvider({ children, placement = 'bottom-right' }: { children: ReactNode; placement?: 'bottom-right' | 'top-right' | 'bottom-center' }) {
  const [items, setItems] = useState<Array<ToastOptions & { id: string }>>([]);
  const seq = useRef(0);
  const dismiss = useCallback((id: string) => setItems((xs) => xs.filter((x) => x.id !== id)), []);
  const show = useCallback((opts: ToastOptions) => {
    const id = `t${++seq.current}`;
    setItems((xs) => [...xs.slice(-4), { ...opts, id }]);
    return id;
  }, []);
  const api = useMemo(() => ({ show, dismiss }), [show, dismiss]);
  return (
    <ToastCtx.Provider value={api}>
      {children}
      {typeof document !== 'undefined' &&
        createPortal(
          <div className={cx('ui-toasts', `ui-toasts--${placement}`)} role="region" aria-label="Notifications">
            {items.map((t) => (
              <TimedToast key={t.id} t={t} onDone={dismiss} />
            ))}
          </div>,
          document.body,
        )}
    </ToastCtx.Provider>
  );
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastCtx);
  if (!ctx) throw new Error('useToast() must be used inside <ToastProvider>');
  return ctx;
}
