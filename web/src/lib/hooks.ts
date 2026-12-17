import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import type { Job } from '../api/types';

export function useCaseId(): string {
  const { caseId } = useParams();
  return caseId || '';
}

export const qk = {
  case: (c: string) => ['case', c] as const,
  sub: (c: string, ...rest: unknown[]) => ['case', c, ...rest] as const,
};

const ACTIVE = (j: Job) => j.status === 'running' || j.status === 'queued';

/** Polls jobs while any is running; when a job finishes, refreshes all case data. */
export function useJobs() {
  const cid = useCaseId();
  const qc = useQueryClient();
  const prevActive = useRef<Set<number>>(new Set());
  const q = useQuery({
    queryKey: qk.sub(cid, 'jobs'),
    queryFn: () => api.jobs(cid),
    refetchInterval: (query) => ((query.state.data || []).some(ACTIVE) ? 1000 : 8000),
    staleTime: 0,
  });
  useEffect(() => {
    const jobs = q.data || [];
    const now = new Set(jobs.filter(ACTIVE).map((j) => j.id));
    let finished = false;
    prevActive.current.forEach((id) => { if (!now.has(id)) finished = true; });
    prevActive.current = now;
    if (finished) qc.invalidateQueries({ predicate: (qq) => qq.queryKey[0] === 'case' && qq.queryKey[1] === cid && qq.queryKey[2] !== 'jobs' });
  }, [q.data, qc, cid]);
  return q;
}

export function useTrackJob(jobId: number | null) {
  const cid = useCaseId();
  return useQuery({
    queryKey: qk.sub(cid, 'job', jobId),
    queryFn: () => api.job(cid, jobId!),
    enabled: jobId != null,
    refetchInterval: (query) => (query.state.data && !ACTIVE(query.state.data) ? false : 800),
    staleTime: 0,
  });
}

export function useDebounced<T>(v: T, ms = 250): T {
  const [d, setD] = useState(v);
  useEffect(() => { const t = setTimeout(() => setD(v), ms); return () => clearTimeout(t); }, [v, ms]);
  return d;
}

export function useLocalStorage<T>(key: string, init: T) {
  const [v, setV] = useState<T>(() => {
    try { const s = localStorage.getItem(key); return s ? (JSON.parse(s) as T) : init; } catch { return init; }
  });
  useEffect(() => { try { localStorage.setItem(key, JSON.stringify(v)); } catch { /* ignore */ } }, [key, v]);
  return [v, setV] as const;
}

export function useTheme() {
  const [theme, setTheme] = useLocalStorage<'dark' | 'light'>('ca.theme.v', (document.documentElement.dataset.theme as 'dark' | 'light') || 'dark');
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem('ca.theme', theme); } catch { /* ignore */ }
  }, [theme]);
  return [theme, setTheme] as const;
}

// ---- examiner name (recorded in the audit log via X-Examiner) ----
const exSubs = new Set<() => void>();
const readExaminer = () => { try { return localStorage.getItem('ca.examiner') || ''; } catch { return ''; } };
export function setExaminerName(v: string) {
  try { localStorage.setItem('ca.examiner', v); } catch { /* ignore */ }
  exSubs.forEach((f) => f());
}
export function useExaminerName(): string {
  return useSyncExternalStore((f) => { exSubs.add(f); return () => exSubs.delete(f); }, readExaminer, readExaminer);
}

/** Case summary + evidence (shared query key with the layout). */
export function useCaseDetail(cid?: string) {
  const id = useCaseId();
  const c = cid ?? id;
  return useQuery({ queryKey: qk.sub(c, 'detail'), queryFn: () => api.getCase(c), enabled: !!c });
}
