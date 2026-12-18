import { useCallback, useMemo } from 'react';
import { useSearchParams } from 'react-router-dom';
import type { SearchFilters, SearchRequest, SortField } from '../api/types';

export interface AnalyseState {
  q: string;
  filters: SearchFilters;
  sort: { field: SortField; dir: 'asc' | 'desc' } | null;
  item: number | null;
  view: 'table' | 'grid';
}

function parseFilters(raw: string | null): SearchFilters {
  if (!raw) return {};
  try {
    const v = JSON.parse(raw);
    return v && typeof v === 'object' ? (v as SearchFilters) : {};
  } catch { return {}; }
}

/** Remove empty arrays / undefined so URLs stay short and chips stay accurate. */
export function cleanFilters(f: SearchFilters): SearchFilters {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(f)) {
    if (v === undefined || v === null || v === '') continue;
    if (Array.isArray(v) && v.length === 0) continue;
    if (k === 'hide_duplicates' && v === false) continue;
    if (k === 'key_evidence' && v === false) continue;
    out[k] = v;
  }
  return out as SearchFilters;
}

export function encodeAnalyse(s: Partial<AnalyseState>): string {
  const p = new URLSearchParams();
  if (s.q) p.set('q', s.q);
  const f = cleanFilters(s.filters || {});
  if (Object.keys(f).length) p.set('f', JSON.stringify(f));
  if (s.sort) p.set('sort', `${s.sort.field}:${s.sort.dir}`);
  if (s.item) p.set('item', String(s.item));
  if (s.view && s.view !== 'table') p.set('view', s.view);
  const str = p.toString();
  return str ? `?${str}` : '';
}

export function analyseHref(caseId: string, s: Partial<AnalyseState>): string {
  return `/cases/${encodeURIComponent(caseId)}/analyse${encodeAnalyse(s)}`;
}

export function useAnalyseState() {
  const [params, setParams] = useSearchParams();
  const state: AnalyseState = useMemo(() => {
    const sortRaw = params.get('sort');
    let sort: AnalyseState['sort'] = null;
    if (sortRaw) {
      const [field, dir] = sortRaw.split(':');
      sort = { field: field as SortField, dir: dir === 'asc' ? 'asc' : 'desc' };
    }
    const item = Number(params.get('item'));
    return {
      q: params.get('q') || '',
      filters: parseFilters(params.get('f')),
      sort,
      item: item > 0 ? item : null,
      view: params.get('view') === 'grid' ? 'grid' : 'table',
    };
  }, [params]);

  const update = useCallback(
    (patch: Partial<AnalyseState>, opts: { replace?: boolean } = {}) => {
      const next = { ...state, ...patch };
      // new query/filters → drop selection unless explicitly set
      if (('q' in patch || 'filters' in patch) && !('item' in patch)) next.item = null;
      setParams(new URLSearchParams(encodeAnalyse(next).slice(1)), { replace: opts.replace });
    },
    [state, setParams],
  );
  return [state, update] as const;
}

export function toSearchRequest(s: AnalyseState, page: number, pageSize: number, facets = true): SearchRequest {
  return {
    q: s.q || undefined,
    filters: cleanFilters(s.filters),
    include_dirs: s.filters.parent_id !== undefined ? true : undefined,
    sort: s.sort ?? (s.q ? { field: 'score', dir: 'desc' } : { field: 'doc_time', dir: 'desc' }),
    page,
    page_size: pageSize,
    facets,
  };
}

/** Toggle a value inside an array filter. */
export function toggleIn<T>(arr: T[] | undefined, v: T): T[] {
  const a = arr ? [...arr] : [];
  const i = a.indexOf(v);
  if (i >= 0) a.splice(i, 1); else a.push(v);
  return a;
}
