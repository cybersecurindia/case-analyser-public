// Desktop bridge (pywebview `window.pywebview.api`, see docs/DESKTOP.md) with feature detection.
// In a plain browser (`analyser serve`) the bridge never appears and callers use their fallbacks.
import { useSyncExternalStore } from 'react';

export interface RecentCase { path: string; name: string; opened_at: string }
export interface AppInfo {
  app: 'processor' | 'examiner';
  version: string;
  data_dir: string;
  default_case_dir: string;
  initial_case?: string | null;
}

export interface DesktopApi {
  pick_folder(title?: string, initial?: string): Promise<string | null>;
  pick_case(): Promise<string | null>;
  save_file(default_name: string, filter?: string): Promise<string | null>;
  copy_file(src: string, dst: string): Promise<boolean>;
  reveal(path: string): Promise<void>;
  open_examiner(case_path: string): Promise<void>;
  open_processor(case_path?: string): Promise<void>;
  recent_cases(): Promise<RecentCase[]>;
  add_recent(path: string): Promise<void>;
  app_info(): Promise<AppInfo>;
  set_title(title: string): Promise<void>;
  // Optional extensions (used when the shell provides them):
  open_external?(src: string, name?: string): Promise<boolean>; // open a file / app URL (/api/...) with its default application
  open_window?(url: string, title?: string): Promise<void>;   // new native window on an app URL (item pop-out)
  close_window?(): Promise<void>;                             // close the calling window only (pop-outs)
  exit?(): Promise<void>;                                     // quit the application
}

declare global {
  interface Window {
    pywebview?: { api?: Partial<DesktopApi> };
    caseExaminer?: { openCase: (path: string) => void; openCaseId: (id: string) => void };
  }
}

export type BridgeStatus = 'pending' | 'desktop' | 'browser';
interface Snapshot { status: BridgeStatus; api: DesktopApi | null }

let snap: Snapshot = { status: 'pending', api: null };
const subs = new Set<() => void>();
const set = (s: Snapshot) => { snap = s; subs.forEach((f) => f()); };

function probe(): boolean {
  const a = typeof window !== 'undefined' ? window.pywebview?.api : undefined;
  if (a && typeof a.app_info === 'function' && typeof a.set_title === 'function') {
    if (snap.status !== 'desktop') {
      set({ status: 'desktop', api: a as DesktopApi });
      document.documentElement.dataset.desktop = '1';
    }
    return true;
  }
  return false;
}

function init() {
  if (typeof window === 'undefined') return;
  if (probe()) return;
  window.addEventListener('pywebviewready', () => probe());
  // pywebview injects its object early but fills the API asynchronously; poll briefly in case the
  // ready event fired before we subscribed.
  const t0 = Date.now();
  const timer = window.setInterval(() => {
    if (probe()) { window.clearInterval(timer); return; }
    const waited = Date.now() - t0;
    // No pywebview object at all after a short grace period → plain browser.
    // A pywebview object without API yet → wait up to 8 s before giving up.
    if ((!window.pywebview && waited > 600) || waited > 8000) {
      window.clearInterval(timer);
      if (snap.status === 'pending') set({ status: 'browser', api: null });
    }
  }, 50);
}
init();

/** Current bridge (null in a browser or while still detecting). */
export const bridge = (): DesktopApi | null => snap.api;
export const bridgeStatus = (): BridgeStatus => snap.status;

/** Resolves once detection finished: the API in desktop mode, null in a browser. */
export function whenBridge(): Promise<DesktopApi | null> {
  if (snap.status !== 'pending') return Promise.resolve(snap.api);
  return new Promise((res) => {
    const f = () => { if (snap.status !== 'pending') { subs.delete(f); res(snap.api); } };
    subs.add(f);
  });
}

export function useDesktop(): Snapshot {
  return useSyncExternalStore((f) => { subs.add(f); return () => subs.delete(f); }, () => snap, () => snap);
}

/** Join a folder and a file name using the folder's own separator (Windows paths come from the server). */
export function joinPath(dir: string, ...parts: string[]): string {
  const sep = dir.includes('\\') && !dir.includes('/') ? '\\' : dir.includes('\\') ? '\\' : '/';
  return [dir.replace(/[\\/]+$/, ''), ...parts].join(sep);
}

export function baseName(p: string): string {
  return p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p;
}

/** Absolute URL of an Examiner page (used for pop-out windows). */
export function examineUrl(params: Record<string, string | number>): string {
  const q = new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)]));
  return `${window.location.origin}/examine/?${q.toString()}`;
}
