// API client + types for cross-case intelligence and watch lists (analyser/features/intel.py, watchlists.py).
// Routes live under /api/intel and /api/watchlists (the workstation store <data_dir>/intel.db), not under the case.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

type QV = string | number | boolean | null | undefined;

function qs(params?: Record<string, QV>): string {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : '';
}

async function req<T>(method: string, path: string, body?: unknown, q?: Record<string, QV>, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path + qs(q), { method, headers, signal, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

const enc = encodeURIComponent;

// ------------------------------------------------------------------------------------------------ types
export interface OtherCase {
  case_key: string; name: string; registered_at: string | null; openable: boolean; this_case?: boolean;
  // only when the case folder is reachable from this workstation
  case_id?: string | null; path?: string; case_created?: string | null; items?: number;
  first_seen?: string | null; last_seen?: string | null; custodians?: string[];
}
export interface CrossHit {
  type: string; label: string; entity_id: number | null; value: string; items: number;
  first_seen: string | null; last_seen: string | null; other_cases: OtherCase[];
}
export interface CrossCaseSummary { case_key: string; name: string; openable: boolean; identifiers: number; case_id?: string | null; path?: string }
export interface CrossHits { hits: CrossHit[]; cases: CrossCaseSummary[]; identifiers: number; note: string }
export interface ShareStatus {
  case_key: string; case_name: string; shared: boolean; explicit: boolean; default: boolean; read_only: boolean; portable: boolean;
  set_by: string | null; set_at: string | null; registered_at: string | null; indexed_at: string | null; identifiers: number;
  store: { index_ip: boolean; store_id: string; path: string };
}
export interface RegisteredCase {
  case_key: string; name: string; shared: boolean; registered_at: string | null; indexed_at: string | null; identifiers: number;
  openable: boolean; read_only: boolean; portable: boolean; share_set_by: string | null; share_set_at: string | null;
  path?: string; case_id?: string | null;
}
export interface SearchResult { type: string; label: string | null; value: string; match: 'exact' | 'partial' | 'last4'; cases: OtherCase[] }
export interface SearchResponse { q: string; results: SearchResult[]; cases_registered: number }
export interface Seen { entities: Record<string, number>; values: { type: string; value: string; cases: number }[] }
export interface IntelSettings { index_ip: boolean; store_id: string; path: string; cases_shared: number; identifiers: number; hashed_types: string[]; types: Record<string, string> }

export type Priority = 'high' | 'medium' | 'low';
export interface WatchList {
  uid: string; name: string; category: string | null; priority: Priority; source: string | null; reference: string | null;
  description: string | null; tag_name: string | null; folder_name: string | null; significance: string | null;
  active: boolean; expired: boolean; expires_at: string | null; created_at: string | null; created_by: string | null;
  updated_at: string | null; updated_by: string | null; entries: number; hits: number; cases: number;
}
export interface WatchListsResponse { lists: WatchList[]; kinds: Record<string, string>; priorities: Priority[]; categories: string[]; csv_columns: string[] }
export interface WatchEntry {
  id: number; list_uid: string; kind: string; kind_label: string; value: string; hashed: boolean; person: string | null; note: string | null;
  priority: Priority | null; expires_at: string | null; active: boolean; expired: boolean; created_at: string | null; created_by: string | null;
  cases_hit: number; last_hit: string | null;
}
export interface WatchHit {
  id: number; list_uid: string; list_name: string; priority: Priority | null; entry_id: number; entry_value: string | null; person: string | null;
  kind: string; kind_label: string; matched: string; case_key: string; case_name: string; items: number; item_ids: number[];
  first_at: string | null; last_at: string | null;
}
export interface MatchResult {
  run_id?: number; entries: number; trigger: string; partial: boolean; new_hits?: number;
  actions?: { list: string; items: number; error?: string; tag?: { tagged: number }; folder?: { created: number } }[];
  hits: { list_name: string; kind: string; matched: string; items: number; new: boolean }[];
}
export interface ImportResult { rows?: number; added: number; duplicates: number; invalid: { row: number; kind: string; error: string }[]; invalid_count: number }
export interface StoreAudit { id: number; at: string; actor: string | null; action: string; target: string | null; detail: Record<string, unknown> | null }

// ------------------------------------------------------------------------------------------------ calls
export const intelApi = {
  settings: () => req<IntelSettings>('GET', '/intel/settings'),
  putSettings: (body: { index_ip: boolean }) => req<IntelSettings>('PUT', '/intel/settings', body),
  cases: () => req<RegisteredCase[]>('GET', '/intel/cases'),
  status: (cid: string) => req<ShareStatus>('GET', `/intel/cases/${enc(cid)}/status`),
  share: (cid: string, share: boolean) => req<{ share: boolean; identifiers_removed: number; index?: { identifiers: number } }>('POST', `/intel/cases/${enc(cid)}/share`, { share }),
  reindex: (cid: string) => req<{ identifiers: number }>('POST', `/intel/cases/${enc(cid)}/reindex`),
  match: (cid: string) => req<CrossHits>('POST', `/intel/cases/${enc(cid)}/match`),
  hits: (cid: string, signal?: AbortSignal) => req<CrossHits>('GET', `/intel/cases/${enc(cid)}/hits`, undefined, undefined, signal),
  seen: (cid: string, signal?: AbortSignal) => req<Seen>('GET', `/intel/cases/${enc(cid)}/seen`, undefined, undefined, signal),
  search: (q: string, cid?: string) => req<SearchResponse>('GET', '/intel/search', undefined, { q, c: cid }),
  audit: (limit = 200) => req<StoreAudit[]>('GET', '/intel/audit', undefined, { limit }),
};

export const watchApi = {
  lists: () => req<WatchListsResponse>('GET', '/watchlists'),
  create: (body: Partial<WatchList>) => req<WatchList>('POST', '/watchlists', body),
  update: (uid: string, body: Partial<WatchList>) => req<WatchList>('PUT', `/watchlists/${enc(uid)}`, body),
  remove: (uid: string) => req<{ deleted: string }>('DELETE', `/watchlists/${enc(uid)}`),
  entries: (uid: string, q?: string, kind?: string) => req<WatchEntry[]>('GET', `/watchlists/${enc(uid)}/entries`, undefined, { q, kind }),
  addEntry: (uid: string, e: { kind: string; value: string; person?: string; note?: string; priority?: string | null; expires_at?: string | null }) =>
    req<ImportResult>('POST', `/watchlists/${enc(uid)}/entries`, e),
  updateEntry: (uid: string, id: number, body: Partial<WatchEntry>) => req<WatchEntry>('PUT', `/watchlists/${enc(uid)}/entries/${id}`, body),
  removeEntry: (uid: string, id: number) => req<{ deleted: number }>('DELETE', `/watchlists/${enc(uid)}/entries/${id}`),
  importCsv: (uid: string, csv: string) => req<ImportResult>('POST', `/watchlists/${enc(uid)}/import`, { csv }),
  exportUrl: (uid: string) => `${API_BASE}/watchlists/${enc(uid)}/export.csv`,
  hits: (q: { case?: string; list_uid?: string }) => req<WatchHit[]>('GET', '/watchlists/hits', undefined, q),
  match: (cid: string) => req<MatchResult>('POST', `/watchlists/match/${enc(cid)}`, {}),
  matchAll: () => req<{ cases: { case: string; hits?: number; new_hits?: number; skipped?: string; error?: string }[] }>('POST', '/watchlists/match-all'),
  audit: (limit = 200) => req<StoreAudit[]>('GET', '/watchlists/audit', undefined, { limit }),
};
