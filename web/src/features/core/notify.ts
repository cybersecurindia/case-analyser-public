// Toasts that work with either toast system: the v2 design-system ToastProvider (web/src/ui) when the shell mounts
// it, otherwise the legacy provider in web/src/components/ui.tsx.
import { useCallback } from 'react';
import { useToast } from '../../ui';
import { toast as legacyToast } from '../../components/ui';

export interface Notice {
  title: string;
  description?: string;
  tone?: 'success' | 'alert' | 'info' | 'warn';
  action?: { label: string; onClick: () => void };
}

type V2 = ReturnType<typeof useToast>;

function useOptionalV2(): V2 | null {
  // useToast() calls useContext unconditionally and throws only when no provider is mounted, so the
  // hook order stays stable either way.
  try { return useToast(); } catch { return null; }
}

export function useNotify() {
  const v2 = useOptionalV2();
  return useCallback((n: Notice) => {
    if (v2) {
      v2.show({ title: n.title, description: n.description, tone: n.tone ?? 'neutral', action: n.action, duration: n.action ? 9000 : undefined });
      return;
    }
    const kind = n.tone === 'alert' ? 'error' : n.tone === 'success' ? 'success' : 'info';
    legacyToast(kind, n.title, n.description, n.action ? [n.action] : undefined);
  }, [v2]);
}

export const errMsg = (e: unknown) => (e as Error)?.message || String(e);
