// API client for exports bundle 2: Excel export (analyser/features/xlsx_export.py), MBOX + EML e-mail export
// (pst_export.py), term statistics (wordstats.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import type { SearchRequest } from '../../api/types';

export async function req<T>(method: string, path: string, body?: unknown, q?: Record<string, string | number | boolean | undefined | null>): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(q || {})) if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
  const qs = u.toString();
  let res: Response;
  try {
    res = await fetch(API_BASE + path + (qs ? `?${qs}` : ''), { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  const ct = res.headers.get('content-type') || '';
  return (ct.includes('json') ? await res.json() : await res.text()) as T;
}

export const cpath = (cid: string) => `/cases/${encodeURIComponent(cid)}`;

export type XlsxKind = 'search' | 'entities' | 'artifacts' | 'conversations' | 'timeline' | 'findings' | 'search_terms' | 'chronology' | 'pivot' | 'tags' | 'remote_access';
export interface XlsxRequest { kind: XlsxKind; params?: Record<string, unknown>; columns?: string[]; timezone?: string | null; title?: string }
export interface XlsxColumn { key: string; label: string; type: string; default: boolean }
export interface ExportResult { file: string; sha256: string; bytes: number; rows?: number; messages?: number; sheets?: { name: string; rows: number }[]; zone?: string; counts?: Record<string, number> }

export interface WordStatsRequest {
  search?: SearchRequest; item_ids?: number[]; entity_id?: number; tag_id?: number;
  ngram?: 1 | 2 | 3; top?: number; stopwords?: string[]; extra_stopwords?: string[]; min_length?: number; include_numbers?: boolean;
}
export interface WordStatsTerm { term: string; count: number; items: number }
export interface WordStatsResponse {
  terms: WordStatsTerm[]; tokens: number; distinct: number; items_analysed: number; items_selected: number; selection: string;
  truncated: { items: number; long_items: number; total_chars_limit: boolean }; basis: string; took_ms: number;
}

export const exportsApi = {
  xlsxColumns: (cid: string) => req<{ columns: XlsxColumn[] }>('GET', `${cpath(cid)}/xlsx/columns`),
  xlsx: (cid: string, b: XlsxRequest) => req<{ job_id: number }>('POST', `${cpath(cid)}/xlsx`, b),
  mail: (cid: string, b: { item_ids?: number[]; tag_id?: number; search?: SearchRequest; include_family?: boolean }) =>
    req<{ job_id: number; messages: number }>('POST', `${cpath(cid)}/mail-export`, b),
  wordstats: (cid: string, b: WordStatsRequest) => req<WordStatsResponse>('POST', `${cpath(cid)}/wordstats`, b),
  fileUrl: (cid: string, name: string) => `${API_BASE}${cpath(cid)}/exports/${encodeURIComponent(name)}`,
};
