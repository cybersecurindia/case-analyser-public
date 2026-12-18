// Key evidence status + toggling. Status is cached per target in react-query (key ['case', cid, 'ke-status', kind, id]);
// lookups made in the same tick are batched into ONE GET /key-evidence/status request, so a page of results costs one
// request however many stars it shows. Toggling is optimistic: the cache flips at once and rolls back (with a toast)
// if the server refuses (read-only case, reader edition, network).
import { useCallback } from 'react';
import { useMutation, useQueries, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { SearchRequest } from '../../api/types';
import { qk } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { useToast } from '../../components/ui';
import { keApi, type KeKind, type KeTarget } from './api';

/** Query-key segments that list key evidence (module page, counts) — refreshed after every change. */
export const KE_LIST_KEYS = ['key-evidence'];
export const keStatusKey = (cid: string, kind: KeKind, id: number) => qk.sub(cid, 'ke-status', kind, id);

// ------------------------------------------------------------------ batcher
const MAX_IDS = 400; // per request (URL length)
interface Pending { items: Map<number, ((v: boolean) => void)[]>; artifacts: Map<number, ((v: boolean) => void)[]>; fail: ((e: unknown) => void)[] }
const pending = new Map<string, Pending>();

function flush(cid: string) {
  const p = pending.get(cid);
  pending.delete(cid);
  if (!p) return;
  const items = [...p.items.keys()];
  const arts = [...p.artifacts.keys()];
  const chunks: [number[], number[]][] = [];
  for (let i = 0; i < Math.max(items.length, arts.length); i += MAX_IDS) chunks.push([items.slice(i, i + MAX_IDS), arts.slice(i, i + MAX_IDS)]);
  for (const [ci, ca] of chunks) {
    keApi.status(cid, ci, ca).then((r) => {
      for (const id of ci) p.items.get(id)?.forEach((f) => f(!!r.items?.[String(id)]));
      for (const id of ca) p.artifacts.get(id)?.forEach((f) => f(!!r.artifacts?.[String(id)]));
    }).catch((e) => {
      // feature backend missing (404) → treat as "not starred" rather than erroring every row
      const st = (e as { status?: number }).status;
      if (st === 404) {
        for (const id of ci) p.items.get(id)?.forEach((f) => f(false));
        for (const id of ca) p.artifacts.get(id)?.forEach((f) => f(false));
      } else p.fail.forEach((f) => f(e));
    });
  }
}

/** Resolve one target's status through the shared batch for this tick. */
export function loadStatus(cid: string, kind: KeKind, id: number): Promise<boolean> {
  return new Promise((resolve, reject) => {
    let p = pending.get(cid);
    if (!p) {
      p = { items: new Map(), artifacts: new Map(), fail: [] };
      pending.set(cid, p);
      setTimeout(() => flush(cid), 16);
    }
    const m = kind === 'item' ? p.items : p.artifacts;
    m.set(id, [...(m.get(id) || []), resolve]);
    p.fail.push(reject);
  });
}

const statusQuery = (cid: string, kind: KeKind, id: number) => ({
  queryKey: keStatusKey(cid, kind, id),
  queryFn: () => loadStatus(cid, kind, id),
  staleTime: 60_000,
  enabled: !!cid && Number.isFinite(id) && id > 0,
});

/** Is this item / artifact key evidence? (batched with every other star rendered in the same tick) */
export function useKeyEvidence(cid: string, kind: KeKind, id: number) {
  return useQuery(statusQuery(cid, kind, id));
}

/** Status for a whole visible page in one request: { items: {id: bool}, artifacts: {id: bool} }. */
export function useKeyEvidenceStatus(cid: string, ids: { items?: number[]; artifacts?: number[] }) {
  const items = ids.items ?? [];
  const arts = ids.artifacts ?? [];
  return useQueries({
    queries: [...items.map((id) => statusQuery(cid, 'item', id)), ...arts.map((id) => statusQuery(cid, 'artifact', id))],
    combine: (rs) => {
      const out = { items: {} as Record<number, boolean>, artifacts: {} as Record<number, boolean>, isLoading: false };
      rs.forEach((r, i) => {
        if (r.isLoading) out.isLoading = true;
        if (i < items.length) out.items[items[i]] = !!r.data;
        else out.artifacts[arts[i - items.length]] = !!r.data;
      });
      return out;
    },
  });
}

// ------------------------------------------------------------------ changes
function refreshLists(qc: QueryClient, cid: string, allStatus = false) {
  void qc.invalidateQueries({
    predicate: (q) => {
      const k = q.queryKey;
      if (k[0] !== 'case' || k[1] !== cid) return false;
      if (KE_LIST_KEYS.includes(String(k[2]))) return true;
      if (allStatus && k[2] === 'ke-status') return true;
      // searches filtered to key evidence only
      return k[2] === 'search' && JSON.stringify(k).includes('"key_evidence":true');
    },
  });
}

export interface KeChange { targets: KeTarget[]; on: boolean }

/** Optimistic add/remove of explicit targets. */
export function useKeyEvidenceChange(cid: string) {
  const qc = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: async (ch: KeChange): Promise<unknown> => (ch.on ? keApi.add(cid, ch.targets) : keApi.remove(cid, ch.targets)),
    onMutate: async (ch: KeChange) => {
      const prev = ch.targets.map((t) => [t, qc.getQueryData<boolean>(keStatusKey(cid, t.kind, t.id))] as const);
      await Promise.all(ch.targets.map((t) => qc.cancelQueries({ queryKey: keStatusKey(cid, t.kind, t.id) })));
      ch.targets.forEach((t) => qc.setQueryData(keStatusKey(cid, t.kind, t.id), ch.on));
      return { prev };
    },
    onError: (e, ch, ctx) => {
      ctx?.prev.forEach(([t, v]) => qc.setQueryData(keStatusKey(cid, t.kind, t.id), v));
      toast('error', ch.on ? 'Could not mark as key evidence' : 'Could not remove key evidence mark', (e as Error).message);
    },
    onSettled: () => refreshLists(qc, cid),
  });
}

/**
 * `toggleKeyEvidence(kind, id)` — flips the star of one target (reads the cached status; fetches it first if unknown).
 * For the keyboard-shortcut agent ('S' in review mode) and context menus.
 */
export function useToggleKeyEvidence(cid: string) {
  const qc = useQueryClient();
  const change = useKeyEvidenceChange(cid);
  return useCallback(async (kind: KeKind, id: number): Promise<boolean> => {
    const cur = qc.getQueryData<boolean>(keStatusKey(cid, kind, id)) ?? await qc.fetchQuery(statusQuery(cid, kind, id)).catch(() => false);
    const on = !cur;
    change.mutate({ targets: [{ kind, id }], on });
    return on;
  }, [qc, cid, change]);
}

/** Bulk star: explicit item ids or every result of a search. Toast with the count (and Undo for explicit ids). */
export function useKeyEvidenceBulk(cid: string) {
  const qc = useQueryClient();
  const toast = useToast();
  const change = useKeyEvidenceChange(cid);
  return useMutation({
    onMutate: (b: { itemIds?: number[]; search?: SearchRequest; include_family?: boolean }) => {
      // which explicit ids were already starred (known from the cache)? Undo only un-stars the rest, and is
      // offered only when every id's previous state is known.
      if (!b.itemIds || b.include_family) return { undoIds: null as number[] | null };
      const prev = b.itemIds.map((id) => [id, qc.getQueryData<boolean>(keStatusKey(cid, 'item', id))] as const);
      if (prev.some(([, v]) => v === undefined)) return { undoIds: null };
      return { undoIds: prev.filter(([, v]) => !v).map(([id]) => id) };
    },
    mutationFn: async (b: { itemIds?: number[]; search?: SearchRequest; include_family?: boolean }) =>
      b.search ? keApi.addSearch(cid, b.search, !!b.include_family)
        : keApi.add(cid, (b.itemIds || []).map((id) => ({ kind: 'item' as const, id })), { include_family: !!b.include_family }),
    onSuccess: (r, _b, ctx) => {
      const undo = ctx?.undoIds?.length ? ctx.undoIds : null;
      toast('success', `Marked ${fmtNum(r.added)} item${r.added === 1 ? '' : 's'} as key evidence`,
        `${r.already ? `${fmtNum(r.already)} already marked · ` : ''}recorded in the audit log`,
        undo && r.added ? [{ label: 'Undo', onClick: () => change.mutate({ targets: undo.map((id) => ({ kind: 'item' as const, id })), on: false }) }] : undefined);
      refreshLists(qc, cid, true);
    },
    onError: (e) => toast('error', 'Could not mark as key evidence', (e as Error).message),
  });
}
