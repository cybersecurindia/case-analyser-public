// Client-side processing queue. Ingest jobs run one after another: the runner starts the next queued
// source only when every job it started has finished. The queue is persisted in localStorage per case
// folder so it survives a reload / app restart (passwords are dropped as soon as a source has started).
import { useEffect, useRef, useSyncExternalStore } from 'react';
import { papi, isActive, type ProcStatus, type ScanResult } from './api';

export interface QueueItem {
  key: string;
  path: string;
  label: string;
  custodian: string;
  notes: string;
  options: Record<string, unknown>;
  /** 'image' for disk images (POST /evidence {kind:'image'}); absent = folder */
  kind?: 'image' | 'mobile';
  profile?: string;
  scan?: Pick<ScanResult, 'files' | 'folders' | 'bytes' | 'partial'> & { containers?: number } | null;
  added_at: string;
}

export interface StartedItem {
  key: string;
  label: string;
  path: string;
  evidence_id: number;
  job_id: number;
  started_at: string;
  scan_bytes?: number | null;
  scan_files?: number | null;
  /** The engine accepted the source but queued it behind another running ingest (starts automatically). */
  queued?: boolean;
}

export interface QueueState {
  v: 1;
  casePath: string;
  caseId: string;
  paused: boolean;
  pending: QueueItem[];
  started: StartedItem[];
  error?: string | null;
  lock?: number | null;
}

const PREFIX = 'cp.queue:';
const keyOf = (casePath: string) => PREFIX + casePath;
const listeners = new Set<() => void>();
const cache = new Map<string, { raw: string | null; v: QueueState | null }>();

function read(casePath: string): QueueState | null {
  let raw: string | null = null;
  try { raw = localStorage.getItem(keyOf(casePath)); } catch { /* ignore */ }
  const hit = cache.get(casePath);
  if (hit && hit.raw === raw) return hit.v;
  let v: QueueState | null = null;
  try { v = raw ? (JSON.parse(raw) as QueueState) : null; } catch { v = null; }
  cache.set(casePath, { raw, v });
  return v;
}

export function getQueue(casePath: string): QueueState | null {
  return casePath ? read(casePath) : null;
}

export function emptyQueue(casePath: string, caseId: string): QueueState {
  return { v: 1, casePath, caseId, paused: false, pending: [], started: [], error: null, lock: null };
}

export function setQueue(casePath: string, caseId: string, fn: (s: QueueState) => QueueState) {
  const cur = read(casePath) ?? emptyQueue(casePath, caseId);
  const next = fn({ ...cur, caseId: caseId || cur.caseId });
  try {
    if (!next.pending.length && !next.started.length && !next.paused && !next.error) localStorage.removeItem(keyOf(casePath));
    else localStorage.setItem(keyOf(casePath), JSON.stringify(next));
  } catch { /* storage full / unavailable */ }
  listeners.forEach((l) => l());
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', (e) => { if (e.key?.startsWith(PREFIX)) listeners.forEach((l) => l()); });
}

export function useQueue(casePath: string | undefined): QueueState | null {
  return useSyncExternalStore(
    (cb) => { listeners.add(cb); return () => listeners.delete(cb); },
    () => (casePath ? read(casePath) : null),
  );
}

export function enqueue(casePath: string, caseId: string, items: QueueItem[]) {
  setQueue(casePath, caseId, (s) => ({ ...s, pending: [...s.pending, ...items], error: null }));
}

const LOCK_MS = 30_000;

/**
 * Starts the next queued source when nothing is processing. Safe against double starts (StrictMode,
 * several windows): a start only happens when every previously started job is visible in `status` and
 * finished, plus an in-memory guard and a short-lived lock stored with the queue.
 */
export function useQueueRunner(caseId: string, casePath: string | undefined, status: ProcStatus | undefined,
  onChange: () => void, onError: (msg: string) => void, onQueued?: (label: string) => void) {
  const q = useQueue(casePath);
  const busy = useRef(false);
  useEffect(() => {
    if (!status || !casePath || !q || busy.current) return;
    if (q.paused || !q.pending.length || status.active) return;
    const known = new Map(status.jobs.map((j) => [j.id, j]));
    if (q.started.some((s) => !known.has(s.job_id) || isActive(known.get(s.job_id)!))) return;
    if (q.lock && Date.now() - q.lock < LOCK_MS) return;
    const next = q.pending[0];
    busy.current = true;
    setQueue(casePath, caseId, (s) => ({ ...s, lock: Date.now() }));
    papi.addEvidence(caseId, { ...(next.kind ? { kind: next.kind } : {}), path: next.path, label: next.label || undefined, custodian: next.custodian || undefined, options: next.options })
      .then((r) => {
        setQueue(casePath, caseId, (s) => ({
          ...s, lock: null, error: null,
          pending: s.pending.filter((p) => p.key !== next.key),
          started: [...s.started, {
            key: next.key, label: next.label, path: next.path, evidence_id: r.evidence_id, job_id: r.job_id,
            started_at: new Date().toISOString(), scan_bytes: next.scan?.bytes ?? null, scan_files: next.scan?.files ?? null,
            queued: !!r.queued,
          }],
        }));
        if (r.queued) onQueued?.(next.label || next.path);
      })
      .catch((e: Error) => {
        const msg = `Could not start “${next.label || next.path}”: ${e.message}`;
        setQueue(casePath, caseId, (s) => ({ ...s, lock: null, paused: true, error: msg }));
        onError(msg);
      })
      .finally(() => { busy.current = false; onChange(); });
  }, [status, q, caseId, casePath, onChange, onError, onQueued]);
  return q;
}

export const newKey = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
