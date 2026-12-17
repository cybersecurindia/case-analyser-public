// "Reviewed" marks for Overview insights, persisted per case in localStorage (examiner workstation state, not
// case data). An insight is keyed by level + title; when the underlying figures change the title changes too,
// so the insight is shown as unreviewed again — new data deserves a fresh look.
import { useCallback, useSyncExternalStore } from 'react';
import type { Insight } from '../api/types';

const KEY = (cid: string) => `ca.insights.reviewed.${cid}`;
const subs = new Set<() => void>();
const cache = new Map<string, string[]>();

function read(cid: string): string[] {
  if (cache.has(cid)) return cache.get(cid)!;
  let v: string[] = [];
  try { const s = localStorage.getItem(KEY(cid)); const j = s ? JSON.parse(s) : []; if (Array.isArray(j)) v = j.filter((x) => typeof x === 'string'); } catch { /* ignore */ }
  cache.set(cid, v);
  return v;
}

export const insightKey = (i: Pick<Insight, 'level' | 'title'>) => `${i.level}|${i.title}`;

export function setReviewed(cid: string, key: string, done: boolean) {
  const cur = read(cid);
  const next = done ? (cur.includes(key) ? cur : [...cur, key]) : cur.filter((k) => k !== key);
  cache.set(cid, next);
  try { localStorage.setItem(KEY(cid), JSON.stringify(next)); } catch { /* ignore */ }
  subs.forEach((f) => f());
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', (e) => {
    if (!e.key?.startsWith('ca.insights.reviewed.')) return;
    cache.delete(e.key.slice('ca.insights.reviewed.'.length));
    subs.forEach((f) => f());
  });
}

/** Reviewed insight keys for a case + a setter. */
export function useReviewed(cid: string) {
  const keys = useSyncExternalStore((f) => { subs.add(f); return () => subs.delete(f); }, () => read(cid), () => read(cid));
  const set = useCallback((key: string, done: boolean) => setReviewed(cid, key, done), [cid]);
  return [keys, set] as const;
}

/** Number of insights not yet marked as reviewed (rail count dot). */
export function unreviewedCount(insights: Pick<Insight, 'level' | 'title'>[] | undefined, reviewed: string[]): number {
  if (!insights) return 0;
  const r = new Set(reviewed);
  return insights.filter((i) => !r.has(insightKey(i))).length;
}
