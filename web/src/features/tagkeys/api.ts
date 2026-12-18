// API client for keyboard review shortcuts (favourite tags), tag statistics and review progress
// (analyser/features/tag_stats.py). Tagging itself goes through the audited /tag-items and /untag-items routes.
import { req, cpath } from '../exports/api';
import type { SearchRequest } from '../../api/types';

export interface ShortcutSlot { slot: number; tag_id: number | null; name: string | null; color: string | null }
export interface Shortcuts { user: string | null; slots: ShortcutSlot[] }
export interface TagStat {
  id: number; name: string; color: string | null; items: number; family_items: number;
  last_changed: string | null; last_changed_at: number | null; last_changed_by: string | null; last_action: string | null;
}
export interface TagStats { tags: TagStat[]; tagged_items: number; tag_count: number }
export interface TagBreakdown {
  tags: { id: number; name: string; color: string | null }[];
  by_custodian: { tag_id: number; custodian: string; items: number }[];
  by_evidence: { tag_id: number; evidence_id: number; evidence: string; items: number }[];
}
export interface ProgressRow { custodian: string; total: number; reviewed: number; remaining: number; pct: number }
export interface ReviewProgress {
  tags: { id: number; name: string; color: string | null }[];
  population: { kind: 'documents' | 'saved_search' | 'search'; name?: string; id?: number };
  rule: string; total: number; reviewed: number; remaining: number; pct: number; by_custodian: ProgressRow[];
}

const ids = (v: number[]) => (v.length ? v.join(',') : undefined);

export const tagKeysApi = {
  shortcuts: (cid: string) => req<Shortcuts>('GET', `${cpath(cid)}/tag-shortcuts`),
  setShortcuts: (cid: string, slots: (number | null)[]) => req<Shortcuts>('PUT', `${cpath(cid)}/tag-shortcuts`, { slots }),
  stats: (cid: string) => req<TagStats>('GET', `${cpath(cid)}/tag-stats`),
  breakdown: (cid: string, tagIds: number[]) => req<TagBreakdown>('GET', `${cpath(cid)}/tag-stats/breakdown`, undefined, { tag_ids: ids(tagIds) }),
  progress: (cid: string, tagIds: number[], savedSearchId?: number | null, search?: SearchRequest | null) =>
    req<ReviewProgress>('GET', `${cpath(cid)}/tag-stats/progress`, undefined, {
      tag_ids: ids(tagIds), saved_search_id: savedSearchId ?? undefined, search: search ? JSON.stringify(search) : undefined,
    }),
};
