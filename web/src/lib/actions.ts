import type { SearchFilters } from '../api/types';
import { analyseHref } from './searchState';

/** Turn an insight action {view, params} from the backend into an in-app URL. */
export function actionHref(cid: string, action: { view: string; params: Record<string, unknown> }): string {
  const view = (action.view || 'analyse').toLowerCase();
  const p = action.params || {};
  const base = `/cases/${encodeURIComponent(cid)}`;
  if (['analyse', 'search', 'analyze', 'items'].includes(view)) {
    const { q, filters, sort, ...rest } = p as { q?: string; filters?: SearchFilters; sort?: unknown };
    // params may be {q, filters} or a flat filters object
    const f = (filters as SearchFilters) ?? (rest as SearchFilters);
    return analyseHref(cid, { q: typeof q === 'string' ? q : '', filters: f, sort: sort as never });
  }
  const map: Record<string, string> = { communications: 'communications', graph: 'communications', comms: 'communications', timeline: 'timeline', entities: 'entities', keywords: 'keywords', artifacts: 'artifacts', tags: 'tags', tree: 'tree' };
  const rename: Record<string, string> = view === 'timeline' ? { date_from: 'from', date_to: 'to' } : {};
  const qs = new URLSearchParams();
  for (const [k0, v] of Object.entries(p)) if (v !== undefined && v !== null) qs.set(rename[k0] ?? k0, Array.isArray(v) ? v.join(',') : typeof v === 'object' ? JSON.stringify(v) : String(v));
  const s = qs.toString();
  return `${base}/${map[view] ?? view}${s ? `?${s}` : ''}`;
}
