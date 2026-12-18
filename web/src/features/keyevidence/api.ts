// API client for key evidence (star) marks — analyser/features/key_evidence.py. Shared by the star controls
// (StarButton / StarBulkButton / status hook) and the Key Evidence module page. Keep to the contract in
// docs (scratchpad key-evidence-contract.md): items (files / e-mails / documents) and artifacts (chat message, call,
// location, web visit…) can be starred; every change is audited server-side.
import type { SearchRequest } from '../../api/types';
import { cpath, req } from '../exports/api';

export type KeKind = 'item' | 'artifact';
export interface KeTarget { kind: KeKind; id: number }

export interface KeSnapshot {
  vpath?: string | null; name?: string | null; sha256?: string | null; md5?: string | null; size?: number | null;
  doc_time?: string | null; evidence_id?: number | null; custodian?: string | null;
  artifact_type?: string | null; artifact_title?: string | null; artifact_ts?: string | null; locator?: string | null;
  [k: string]: unknown;
}
export interface KeyEvidence {
  id: number; kind: KeKind; target_id: number; item_id: number | null; note: string | null; rank: number | null;
  by_user: string | null; at: string; snapshot: KeSnapshot | null;
  current?: { exists: boolean; sha256_matches: boolean | null; sha256?: string | null; note?: string };
  /** item category or record type; evidence / custodian / document-or-record time (denormalised from the snapshot) */
  type?: string | null; evidence_id?: number | null; custodian?: string | null; doc_time?: string | null;
}
/** Filters of the module page list (GET /key-evidence). */
export interface KeListQuery {
  kind?: KeKind; q?: string; type?: string; evidence_id?: number | string; custodian?: string; date_from?: string; date_to?: string;
  page?: number; page_size?: number; sort?: KeSort;
}
export interface KeFacets {
  kind: Partial<Record<KeKind, number>>; type: { value: string; kind: KeKind; count: number }[];
  evidence: { id: number; label: string | null; count: number }[]; custodian: { value: string; count: number }[];
}
export interface KeList { total: number; all?: number; page?: number; page_size?: number; items: KeyEvidence[]; facets?: KeFacets }
export interface KeStatus { items: Record<string, boolean>; artifacts: Record<string, boolean> }
export interface KeAddResult { added: number; already: number }
export type KeSort = 'rank' | 'at' | 'doc_time';
export type KeExportFormat = 'zip' | 'pdf' | 'docx' | 'xlsx' | 'html';
export interface KeExportResult { job_id?: number; file?: string; sha256?: string; bytes?: number; format?: KeExportFormat; entries?: number; url?: string }

const base = (cid: string) => `${cpath(cid)}/key-evidence`;

export const keApi = {
  add: (cid: string, targets: KeTarget[], opts: { note?: string; include_family?: boolean } = {}) =>
    req<KeAddResult>('POST', base(cid), { targets, ...opts }),
  remove: (cid: string, targets: KeTarget[]) => req<{ removed: number }>('POST', `${base(cid)}/remove`, { targets }),
  /** Star every result of a search (Analyse "Star all N results"). */
  addSearch: (cid: string, search: SearchRequest, include_family = false) =>
    req<KeAddResult>('POST', `${base(cid)}/search`, { search, include_family }),
  status: (cid: string, items: number[], artifacts: number[]) =>
    req<KeStatus>('GET', `${base(cid)}/status`, undefined, { items: items.join(',') || undefined, artifacts: artifacts.join(',') || undefined }),
  list: (cid: string, q: KeListQuery = {}) =>
    req<KeList>('GET', base(cid), undefined, q as Record<string, string | number | undefined>),
  get: (cid: string, id: number) => req<KeyEvidence>('GET', `${base(cid)}/${id}`),
  /** Remove by entry id (module page). */
  removeIds: (cid: string, ids: number[]) => req<{ removed: number }>('POST', `${base(cid)}/remove`, { ids }),
  /** New order: the given entry ids first, in that order (drag and drop). */
  reorder: (cid: string, ids: number[]) => req<{ count: number }>('POST', `${base(cid)}/reorder`, { ids }),
  update: (cid: string, id: number, b: { note?: string | null; rank?: number | null }) => req<KeyEvidence>('PUT', `${base(cid)}/${id}`, b),
  export: (cid: string, b: { format: KeExportFormat; ids?: number[]; include_natives?: boolean; timezone?: string | null; filters?: Omit<KeListQuery, 'page' | 'page_size' | 'sort'> }) =>
    req<KeExportResult>('POST', `${base(cid)}/export`, b),
};
