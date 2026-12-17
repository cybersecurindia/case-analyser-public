import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { CircleAlert, CircleCheck, Info, X } from 'lucide-react';
import { toCss } from '../lib/zoom';

// ---------------- toasts ----------------
type ToastKind = 'info' | 'error' | 'success';
export interface ToastAction { label: string; onClick: () => void }
interface ToastMsg { id: number; kind: ToastKind; title: string; detail?: string; actions?: ToastAction[] }
type ToastFn = (kind: ToastKind, title: string, detail?: string, actions?: ToastAction[]) => void;
const ToastCtx = createContext<ToastFn>(() => {});
export const useToast = () => useContext(ToastCtx);

let toastBus: ToastFn | null = null;
/** Usable outside React (e.g. query cache error handler). */
export const toast: ToastFn = (k, t, d, a) => toastBus?.(k, t, d, a);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [list, setList] = useState<ToastMsg[]>([]);
  const push = useCallback<ToastFn>((kind, title, detail, actions) => {
    const id = Date.now() + Math.random();
    setList((l) => [...l.filter((x) => x.title !== title).slice(-3), { id, kind, title, detail, actions }]);
    setTimeout(() => setList((l) => l.filter((x) => x.id !== id)), actions?.length ? 12000 : kind === 'error' ? 7000 : 4000);
  }, []);
  useEffect(() => { toastBus = push; return () => { toastBus = null; }; }, [push]);
  const dismiss = (id: number) => setList((l) => l.filter((x) => x.id !== id));
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {list.map((t) => (
          <div key={t.id} className={`toast ${t.kind}`}>
            {t.kind === 'error' ? <CircleAlert size={16} color="var(--bad)" /> : t.kind === 'success' ? <CircleCheck size={16} color="var(--good)" /> : <Info size={16} color="var(--info)" />}
            <div className="grow">
              <div style={{ fontWeight: 600 }}>{t.title}</div>
              {t.detail && <div className="muted small" style={{ wordBreak: 'break-word' }}>{t.detail}</div>}
              {t.actions?.length ? (
                <div className="row" style={{ marginTop: 8, gap: 6 }}>
                  {t.actions.map((a) => <button key={a.label} className="btn sm" onClick={() => { dismiss(t.id); a.onClick(); }}>{a.label}</button>)}
                </div>
              ) : null}
            </div>
            <button className="btn ghost sm icon" aria-label="Dismiss" onClick={() => dismiss(t.id)}><X size={14} /></button>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

// ---------------- modal ----------------
export function Modal({ title, onClose, children, footer, width }: { title: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; width?: number }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  }, [onClose]);
  return (
    <div className="modal-bg" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" style={width ? { width: `min(${width}px, 94vw)` } : undefined}>
        <div className="modal-h"><div className="grow">{title}</div><button className="btn ghost sm icon" onClick={onClose} aria-label="Close"><X size={16} /></button></div>
        <div className="modal-b">{children}</div>
        {footer && <div className="modal-f">{footer}</div>}
      </div>
    </div>
  );
}

// ---------------- popover (anchored, click-outside) ----------------
export function Popover({ anchor, open, onClose, children, align = 'left', offset = 6 }: {
  anchor: React.RefObject<HTMLElement>; open: boolean; onClose: () => void; children: ReactNode; align?: 'left' | 'right'; offset?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ top: number; left?: number; right?: number }>({ top: 0 });
  useEffect(() => {
    if (!open || !anchor.current) return;
    const r = anchor.current.getBoundingClientRect();
    setPos(align === 'left' ? { top: toCss(r.bottom) + offset, left: toCss(r.left) } : { top: toCss(r.bottom) + offset, right: toCss(window.innerWidth - r.right) });
    const h = (e: MouseEvent) => {
      if (ref.current?.contains(e.target as Node) || anchor.current?.contains(e.target as Node)) return;
      onClose();
    };
    const k = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    document.addEventListener('mousedown', h);
    window.addEventListener('keydown', k);
    return () => { document.removeEventListener('mousedown', h); window.removeEventListener('keydown', k); };
  }, [open, anchor, onClose, align, offset]);
  if (!open) return null;
  return <div ref={ref} className="popover" style={{ position: 'fixed', ...pos }}>{children}</div>;
}

// ---------------- misc ----------------
export function Empty({ icon, title, children, action }: { icon?: ReactNode; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      {icon && <div className="ic">{icon}</div>}
      <h3>{title}</h3>
      {children && <p>{children}</p>}
      {action && <div style={{ marginTop: 8 }}>{action}</div>}
    </div>
  );
}

export function Skeleton({ h = 14, w = '100%', style }: { h?: number; w?: number | string; style?: React.CSSProperties }) {
  return <div className="skeleton" style={{ height: h, width: w, ...style }} />;
}
export function SkeletonRows({ n = 8, h = 18 }: { n?: number; h?: number }) {
  return <div className="col" style={{ padding: 12 }}>{Array.from({ length: n }, (_, i) => <Skeleton key={i} h={h} w={`${70 + ((i * 37) % 30)}%`} />)}</div>;
}

export function Progress({ value, indeterminate }: { value: number; indeterminate?: boolean }) {
  return <div className={`progress ${indeterminate ? 'indet' : ''}`} role="progressbar" aria-valuenow={Math.round(value)} aria-valuemin={0} aria-valuemax={100}><div style={{ width: `${value}%` }} /></div>;
}

const STATUS_KIND: Record<string, string> = {
  ok: 'good', done: 'good', encrypted: 'warn', corrupt: 'bad', error: 'bad', failed: 'bad', limit: 'warn', unsupported: '',
  running: 'info', queued: '', processing: 'info', cancelled: '',
};
export function StatusBadge({ status }: { status: string | null | undefined }) {
  const s = status || 'unknown';
  return <span className={`badge ${STATUS_KIND[s] ?? ''}`}>{s === 'encrypted' ? '🔒 ' : ''}{s}</span>;
}

export function TagChip({ name, color }: { name: string; color: string | null }) {
  return <span className="tagchip"><span className="dot" style={{ background: color || 'var(--text-3)' }} />{name}</span>;
}

export function Pager({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return (
    <div className="pager small">
      <span>{total === 0 ? '0' : `${(page - 1) * pageSize + 1}–${Math.min(total, page * pageSize)}`} of {total.toLocaleString('en-US')}</span>
      <button className="btn sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>Prev</button>
      <span>Page {page} / {pages}</span>
      <button className="btn sm" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</button>
    </div>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  return (
    <div className="qerror" style={{ margin: 12 }}>
      <b>Could not load.</b> {(error as Error)?.message || String(error)}
    </div>
  );
}
