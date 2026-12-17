// Legacy UI helpers, now a thin compatibility layer over the v2 design system (web/src/ui). Screens that have not
// been migrated keep their imports and props; everything renders in the v2 look. New code: import from '../ui'.
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { X } from 'lucide-react';
import { toCss } from '../lib/zoom';
import { Badge, EmptyState, Skeleton as UiSkeleton, ToastProvider as UiToastProvider, useToast as useUiToast, type ToastOptions, type ToastTone } from '../ui';

// ---------------- toasts ----------------
// The legacy toast bus (`toast(kind, title, detail, actions)`, usable outside React) renders through the v2
// ToastProvider, so the app has one notification stack. Legacy class names (`toast <kind>`, `.btn` actions) stay
// on the elements for existing tests and selectors.
type ToastKind = 'info' | 'error' | 'success';
export interface ToastAction { label: string; onClick: () => void }
type ToastFn = (kind: ToastKind, title: string, detail?: string, actions?: ToastAction[]) => void;
const ToastCtx = createContext<ToastFn>(() => {});
export const useToast = () => useContext(ToastCtx);

let toastBus: ToastFn | null = null;
/** Usable outside React (e.g. query cache error handler). */
export const toast: ToastFn = (k, t, d, a) => toastBus?.(k, t, d, a);

const TONE: Record<ToastKind, ToastTone> = { info: 'info', error: 'alert', success: 'success' };

function ToastBridge({ children }: { children: ReactNode }) {
  const ui = useUiToast();
  const byTitle = useRef(new Map<string, string>());
  const push = useCallback<ToastFn>((kind, title, detail, actions) => {
    const prev = byTitle.current.get(title);
    if (prev) ui.dismiss(prev); // same message again: replace, don't stack
    const ref = { id: '' };
    const description = detail || actions?.length ? (
      <>
        {detail && <span className="toast-detail">{detail}</span>}
        {actions?.length ? (
          <span className="toast-actions">
            {actions.map((a) => (
              <button key={a.label} type="button" className="btn ui-toast__action" onClick={() => { ui.dismiss(ref.id); a.onClick(); }}>{a.label}</button>
            ))}
          </span>
        ) : null}
      </>
    ) : undefined;
    const opts = {
      title, description, tone: TONE[kind],
      duration: actions?.length ? 12000 : kind === 'error' ? 8000 : 4000,
      className: `toast ${kind}`,
    } as ToastOptions;
    ref.id = ui.show(opts);
    byTitle.current.set(title, ref.id);
  }, [ui]);
  useEffect(() => { toastBus = push; return () => { if (toastBus === push) toastBus = null; }; }, [push]);
  return <ToastCtx.Provider value={push}>{children}</ToastCtx.Provider>;
}

function HasUiToast({ children, fallback }: { children: ReactNode; fallback: ReactNode }) {
  let has = true;
  try { useUiToast(); } catch { has = false; }
  return <>{has ? children : fallback}</>;
}

/** Provides the legacy toast API. Uses an enclosing v2 ToastProvider when present, else mounts one. */
export function ToastProvider({ children }: { children: ReactNode }) {
  return (
    <HasUiToast fallback={<UiToastProvider><ToastBridge>{children}</ToastBridge></UiToastProvider>}>
      <ToastBridge>{children}</ToastBridge>
    </HasUiToast>
  );
}

// ---------------- modal ----------------
export function Modal({ title, onClose, children, footer, width }: { title: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; width?: number }) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const h = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  }, [onClose]);
  useEffect(() => {
    // focus the first field (or the dialog) so keyboard users land inside it; restore focus on close
    const prev = document.activeElement as HTMLElement | null;
    const t = requestAnimationFrame(() => {
      const p = panel.current;
      if (!p || p.contains(document.activeElement)) return;
      (p.querySelector<HTMLElement>('.modal-b input, .modal-b select, .modal-b textarea') ?? p).focus({ preventScroll: true });
    });
    return () => { cancelAnimationFrame(t); prev?.focus?.({ preventScroll: true }); };
  }, []);
  return (
    <div className="modal-bg" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div ref={panel} tabIndex={-1} className="modal" role="dialog" aria-modal="true" style={width ? { width: `min(${width}px, 94vw)` } : undefined}>
        <div className="modal-h"><div className="grow">{title}</div><button className="modal-x" onClick={onClose} aria-label="Close"><X size={16} /></button></div>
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
  return <EmptyState className="empty" icon={icon} title={title} description={children} actions={action} />;
}

export function Skeleton({ h = 14, w = '100%', style }: { h?: number; w?: number | string; style?: React.CSSProperties }) {
  return <UiSkeleton variant="rect" width={w} height={h} style={{ borderRadius: h <= 20 ? 999 : undefined, ...style }} />;
}
export function SkeletonRows({ n = 8, h = 18 }: { n?: number; h?: number }) {
  return (
    <div className="col" style={{ padding: 12 }} role="status" aria-busy="true">
      <span className="ui-sr-only">Loading…</span>
      {Array.from({ length: n }, (_, i) => <Skeleton key={i} h={h} w={`${70 + ((i * 37) % 30)}%`} />)}
    </div>
  );
}

export function Progress({ value, indeterminate }: { value: number; indeterminate?: boolean }) {
  return <div className={`progress ${indeterminate ? 'indet' : ''}`} role="progressbar" aria-valuenow={Math.round(value)} aria-valuemin={0} aria-valuemax={100}><div style={{ width: `${value}%` }} /></div>;
}

const STATUS_TONE: Record<string, 'success' | 'warn' | 'alert' | 'info' | 'neutral'> = {
  ok: 'success', done: 'success', encrypted: 'warn', corrupt: 'alert', error: 'alert', failed: 'alert', limit: 'warn', unsupported: 'neutral',
  running: 'info', queued: 'neutral', processing: 'info', cancelled: 'neutral',
};
export function StatusBadge({ status }: { status: string | null | undefined }) {
  const s = status || 'unknown';
  return <Badge className="status-badge" tone={STATUS_TONE[s] ?? 'neutral'} variant="soft" size="sm">{s}</Badge>;
}

export function TagChip({ name, color }: { name: string; color: string | null }) {
  return <span className="tagchip"><span className="dot" style={{ background: color || 'var(--ink-3)' }} />{name}</span>;
}

export function Pager({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return (
    <div className="pager small">
      <span className="ui-tnum">{total === 0 ? '0' : `${(page - 1) * pageSize + 1}–${Math.min(total, page * pageSize)}`} of {total.toLocaleString('en-US')}</span>
      <button className="btn sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>Prev</button>
      <span className="ui-tnum">Page {page} / {pages}</span>
      <button className="btn sm" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</button>
    </div>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  return (
    <div className="qerror" role="alert" style={{ margin: 12 }}>
      <b>Could not load.</b> {(error as Error)?.message || String(error)}
    </div>
  );
}
