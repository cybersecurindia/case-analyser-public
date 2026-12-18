// API client for bulk tagging (analyser/features/bulk_tagging.py): preview / apply over a search, exact undo,
// tag-from-list and tag groups.
import type { SearchRequest } from '../../api/types';
import { cpath, req } from '../exports/api';

export type BulkOp = 'add' | 'remove';
export type ListKind = 'auto' | 'md5' | 'sha1' | 'sha256' | 'id' | 'path';

export interface BulkTarget {
  item_ids?: number[];
  search?: SearchRequest & { fuzzy?: boolean; exclude_alts?: string[] };
  list?: { text: string; kind: ListKind };
  include_family?: boolean;
}

export interface ListSummary {
  entries: number; matched_entries: number; unmatched_entries: number; items: number;
  kinds: Record<string, number>;
  matched: { value: string; kind: string; items: number; item_ids: number[] }[];
  unmatched: { value: string; kind: string; reason: string | null }[];
  truncated: boolean;
}

export interface BulkPreview {
  tag: { id: number; name: string; color: string | null };
  group: { id: number; name: string; exclusive: boolean } | null;
  op: BulkOp; matched: number; family_added: number; targeted: number; already: number; would_change: number;
  excl_removals: { tag_id: number; name: string; items: number }[]; excl_items: number; noted: number;
  cap: number; over_cap: boolean; confirm_over: number; confirm_required: boolean; list?: ListSummary;
}

export interface BulkResult {
  batch_id: number | null; added: number; removed: number; excl_removed: number; excl_by_tag: Record<string, number>;
  noted: number; matched: number; targeted: number; family_added: number;
}

export interface TagBatch {
  id: number; at: string; actor: string | null; op: 'add' | 'remove' | 'undo'; tag_id: number | null; tag_name: string | null;
  source: { kind?: string; search?: { q?: string; filters?: Record<string, unknown> }; list?: { entries: number; unmatched_entries: number }; batch_id?: number; include_family?: boolean };
  matched: number; targeted: number; added: number; removed: number; excl_removed: number; noted: number;
  undo_of: number | null; undone_at: string | null; undone_by: string | null; undo_batch: number | null; undoable: boolean;
}

export interface UndoCheck { rows: number; conflicts: number; changed_added: number; changed_removed: number; changed_notes: number; deleted_tags: number[] }

export interface TagGroup { id: number; name: string; exclusive: boolean; tag_ids: number[]; conflicts: number; created_at: string | null; created_by: string | null }

/** Only the parts of a search request that select items (paging / sort / facets are irrelevant to tagging). */
export function selectingSearch(s: SearchRequest): BulkTarget['search'] {
  const x = s as SearchRequest & { fuzzy?: boolean; exclude_alts?: string[] };
  return { q: x.q, filters: x.filters, ...(x.include_dirs ? { include_dirs: true } : {}), ...(x.fuzzy ? { fuzzy: true } : {}), ...(x.exclude_alts?.length ? { exclude_alts: x.exclude_alts } : {}) };
}

export const bulkApi = {
  preview: (cid: string, b: BulkTarget & { tag_id: number; op: BulkOp; note?: string }) => req<BulkPreview>('POST', `${cpath(cid)}/tag-bulk/preview`, b),
  apply: (cid: string, b: BulkTarget & { tag_id: number; op: BulkOp; note?: string; confirm_count?: number }) => req<BulkResult>('POST', `${cpath(cid)}/tag-bulk/apply`, b),
  resolveList: (cid: string, b: { text: string; kind: ListKind }) => req<ListSummary>('POST', `${cpath(cid)}/tag-bulk/resolve-list`, b),
  unmatchedCsv: (cid: string, b: { text: string; kind: ListKind }) => req<string>('POST', `${cpath(cid)}/tag-bulk/resolve-list.csv`, b),
  batches: (cid: string, limit = 30) => req<{ total: number; batches: TagBatch[] }>('GET', `${cpath(cid)}/tag-batches`, undefined, { limit }),
  batch: (cid: string, id: number) => req<TagBatch & { check: UndoCheck; rows: Record<string, number> }>('GET', `${cpath(cid)}/tag-batches/${id}`),
  undo: (cid: string, id: number) => req<{ ok: boolean; batch: TagBatch }>('POST', `${cpath(cid)}/tag-batches/${id}/undo`, {}),
  groups: (cid: string) => req<TagGroup[]>('GET', `${cpath(cid)}/tag-groups`),
  createGroup: (cid: string, b: { name: string; exclusive: boolean; tag_ids?: number[] }) => req<TagGroup>('POST', `${cpath(cid)}/tag-groups`, b),
  updateGroup: (cid: string, id: number, b: { name?: string; exclusive?: boolean; tag_ids?: number[] }) => req<TagGroup>('PUT', `${cpath(cid)}/tag-groups/${id}`, b),
  deleteGroup: (cid: string, id: number) => req<{ ok: boolean }>('DELETE', `${cpath(cid)}/tag-groups/${id}`),
  setTagGroup: (cid: string, tagId: number, groupId: number | null) => req<unknown>('PUT', `${cpath(cid)}/tags/${tagId}/group`, { group_id: groupId }),
};
