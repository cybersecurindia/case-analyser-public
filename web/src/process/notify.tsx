// Notifications for the Case Processor on top of the v2 ToastProvider (web/src/ui).
// `notify()` also works outside React (query-cache error handlers); `useNotify()` inside components.
import { useCallback, useEffect } from 'react';
import { useToast, type ToastTone } from '../ui';

export type NotifyKind = 'success' | 'error' | 'info' | 'warn';
export type NotifyFn = (kind: NotifyKind, title: string, detail?: string) => void;

const TONE: Record<NotifyKind, ToastTone> = { success: 'success', error: 'alert', info: 'info', warn: 'warn' };

let bus: NotifyFn | null = null;

/** Usable outside React (e.g. the query cache error handler). No-op until <NotifyBridge/> has mounted. */
export const notify: NotifyFn = (k, t, d) => bus?.(k, t, d);

export function useNotify(): NotifyFn {
  const { show } = useToast();
  return useCallback<NotifyFn>((kind, title, detail) => {
    show({ title, description: detail, tone: TONE[kind] });
  }, [show]);
}

/** Mount once inside <ToastProvider>: connects `notify()` to the toast queue. */
export function NotifyBridge() {
  const n = useNotify();
  useEffect(() => { bus = n; return () => { if (bus === n) bus = null; }; }, [n]);
  return null;
}
