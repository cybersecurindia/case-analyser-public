// API client + types for the review workflow (analyser/features/review.py, production.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import type { ItemSummary, SearchRequest } from '../../api/types';

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j && j.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
    } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

export type FieldKind = 'single' | 'multi' | 'flag' | 'text';
export interface CodingField { id: number; key: string; label: string; kind: FieldKind; choices: string[]; position: number; active: boolean }
export type CodingValue = string | string[] | boolean | null;
export type Coding = Record<string, CodingValue>;
export interface CodingHistory {
  id: number; field: string; old: CodingValue; new: CodingValue; at: string | null; actor: string | null;
  source: 'direct' | 'family' | 'duplicate'; source_item_id: number | null; batch_id: number | null;
}
export interface ItemCoding { item_id: number; values: Coding; history: CodingHistory[] }
export type ReviewItem = ItemSummary & { coding: Coding; reviewed?: boolean; reviewed_by?: string | null; has_redactions?: boolean };
export interface ItemContext {
  item_id: number; family: ReviewItem[]; thread: ReviewItem[]; duplicates: ReviewItem[];
  batches: { id: number; name: string; reviewed: boolean }[]; redactions: number;
}
export type BatchStatus = 'not_started' | 'in_progress' | 'completed';
export interface BatchSource {
  type: 'search' | 'saved_search' | 'tag' | 'folder' | 'batch' | 'items' | 'coding';
  search?: SearchRequest; saved_search_id?: number; tag_id?: number; folder_id?: number; batch_id?: number; item_ids?: number[];
  coding?: Record<string, (string | null)[] | boolean>;
}
export interface Batch {
  id: number; name: string; source: BatchSource; options: Record<string, unknown>; reviewer: string | null; status: BatchStatus;
  checked_out_by: string | null; checked_out_at: string | null; created_at: string | null; created_by: string | null;
  completed_at: string | null; total: number; reviewed: number; last_activity: string | null; items?: ReviewItem[];
}
export interface BatchCreate {
  name?: string; source: BatchSource; size: number; reviewer?: string;
  options: { keep_families?: boolean; exclude_duplicates?: boolean; order?: 'id' | 'date' | 'thread'; exclude_batched?: boolean };
}
export interface Dashboard {
  documents: number; coded: number; batched: number; reviewed: number; batches: Record<BatchStatus, number>;
  fields: (CodingField & { counts: { value: string; count: number }[] })[];
  reviewers: {
    reviewer: string; documents: number; decisions: number; sessions: number; hours: number; docs_per_hour: number | null;
    last_activity: string | null; batches: number; completed: number; assigned: number; reviewed: number;
  }[];
  by_day: { day: string; documents: number }[]; redacted_documents: number; productions: number;
}
export interface Box { page: number; x0: number; y0: number; x1: number; y1: number }
export type RedactionReason = 'Privileged' | 'Personal data' | 'Other';
export const REASONS: RedactionReason[] = ['Privileged', 'Personal data', 'Other'];
export interface Redaction extends Box { id: number; item_id: number; reason: RedactionReason; note: string | null; origin: string; term: string | null; created_by: string | null }
export interface RenditionInfo {
  item_id: number; kind: 'pdf' | 'image' | 'text'; derived: boolean; note: string | null; pages: { w: number; h: number }[];
  sha256: string; redactions: Redaction[];
}
export interface FindResult { term: string; matches: number; boxes: (Box & { text: string })[]; has_text_layer: boolean }
export interface ProductionSettings {
  prefix: string; start: number | null; padding: number; numbering: 'page' | 'document'; endorse_number: boolean;
  confidentiality: string; natives: 'none' | 'spreadsheets' | 'all'; privileged: 'placeholder' | 'exclude' | 'produce';
  apply_redactions: boolean; include_text: boolean; sort: 'id' | 'date';
}
export interface ProductionCounts { documents: number; withheld: number; natives: number; redacted: number; pages: number | null }
export interface ProductionResult {
  folder: string; path: string; documents: number; pages: number; withheld: number; redacted: number; natives: number; files: number;
  bytes: number; first: string; last: string; manifest_sha256: string; privilege_log_entries: number; load_file: string;
  generated_at: string; rerun: boolean;
}
export interface Production {
  id: number; name: string; status: 'draft' | 'locked'; source: BatchSource; settings: ProductionSettings; created_at: string | null;
  created_by: string | null; locked_at: string | null; locked_by: string | null; result: ProductionResult | null;
  first: string | null; last: string | null; folder: string; counts: ProductionCounts | null; next_start?: number; source_error?: string;
  documents?: { item_id: number; name: string; begdoc: string; enddoc: string; pages: number; withheld: boolean; native: boolean; redacted: boolean }[];
}
export interface ProducedFile { path: string; sha256: string; bytes: number }
export interface QueryResponse { total: number; page: number; page_size: number; items: ReviewItem[]; query_error?: string }

const c = (cid: string) => `/cases/${encodeURIComponent(cid)}/review`;

export const rapi = {
  fields: (cid: string) => request<CodingField[]>('GET', `${c(cid)}/fields`),
  createField: (cid: string, b: { label: string; kind: FieldKind; choices?: string[] }) => request<CodingField>('POST', `${c(cid)}/fields`, b),
  updateField: (cid: string, id: number, b: Partial<Pick<CodingField, 'label' | 'choices' | 'active' | 'position'>>) => request<CodingField>('PUT', `${c(cid)}/fields/${id}`, b),
  code: (cid: string, b: { item_ids: number[]; values: Coding; apply_family?: boolean; apply_duplicates?: boolean; batch_id?: number | null; mark_reviewed?: boolean }) =>
    request<{ coded: number; propagated: number; changes: number; reviewed: number }>('POST', `${c(cid)}/code`, b),
  coding: (cid: string, id: number) => request<ItemCoding>('GET', `${c(cid)}/items/${id}/coding`),
  context: (cid: string, id: number) => request<ItemContext>('GET', `${c(cid)}/items/${id}/context`),
  query: (cid: string, b: SearchRequest & { coding?: BatchSource['coding']; batch_id?: number }) => request<QueryResponse>('POST', `${c(cid)}/query`, b),
  batches: (cid: string) => request<Batch[]>('GET', `${c(cid)}/batches`),
  batch: (cid: string, id: number) => request<Batch>('GET', `${c(cid)}/batches/${id}`),
  createBatches: (cid: string, b: BatchCreate) => request<{ batches: Batch[]; documents: number; duplicates_excluded: number; already_batched_skipped: number }>('POST', `${c(cid)}/batches`, b),
  updateBatch: (cid: string, id: number, b: { name?: string; reviewer?: string | null; status?: BatchStatus }) => request<Batch>('PUT', `${c(cid)}/batches/${id}`, b),
  deleteBatch: (cid: string, id: number) => request<{ ok: boolean }>('DELETE', `${c(cid)}/batches/${id}`),
  checkout: (cid: string, id: number, reviewer: string, force = false) => request<Batch>('POST', `${c(cid)}/batches/${id}/checkout`, { reviewer, force }),
  checkin: (cid: string, id: number, completed = false, force = false) => request<Batch>('POST', `${c(cid)}/batches/${id}/checkin`, { completed, force }),
  setReviewed: (cid: string, id: number, item_ids: number[], reviewed: boolean) => request<Batch>('POST', `${c(cid)}/batches/${id}/reviewed`, { item_ids, reviewed }),
  dashboard: (cid: string) => request<Dashboard>('GET', `${c(cid)}/dashboard`),
  rendition: (cid: string, id: number) => request<RenditionInfo>('GET', `${c(cid)}/items/${id}/rendition`),
  pageUrl: (cid: string, id: number, page: number, width: number, redacted = false, v = 0) =>
    `${API_BASE}${c(cid)}/items/${id}/rendition/page/${page}?width=${width}${redacted ? `&redacted=1&v=${v}` : ''}`,
  pdfUrl: (cid: string, id: number, redacted = false) => `${API_BASE}${c(cid)}/items/${id}/rendition.pdf${redacted ? '?redacted=1' : ''}`,
  addRedactions: (cid: string, id: number, b: { boxes: Box[]; reason: RedactionReason; note?: string; origin?: 'manual' | 'search'; term?: string }) =>
    request<Redaction[]>('POST', `${c(cid)}/items/${id}/redactions`, b),
  findRedactions: (cid: string, id: number, b: { term: string; regex?: boolean; case_sensitive?: boolean; whole_word?: boolean }) =>
    request<FindResult>('POST', `${c(cid)}/items/${id}/redactions/find`, b),
  updateRedaction: (cid: string, rid: number, b: { reason?: RedactionReason; note?: string | null }) => request<Redaction[]>('PUT', `${c(cid)}/redactions/${rid}`, b),
  deleteRedaction: (cid: string, rid: number) => request<Redaction[]>('DELETE', `${c(cid)}/redactions/${rid}`),
  productions: (cid: string) => request<Production[]>('GET', `${c(cid)}/productions`),
  production: (cid: string, id: number) => request<Production>('GET', `${c(cid)}/productions/${id}`),
  createProduction: (cid: string, b: { name?: string; source?: BatchSource; settings?: Partial<ProductionSettings> }) => request<Production>('POST', `${c(cid)}/productions`, b),
  deleteProduction: (cid: string, id: number) => request<{ ok: boolean }>('DELETE', `${c(cid)}/productions/${id}`),
  runProduction: (cid: string, id: number) => request<{ job_id: number }>('POST', `${c(cid)}/productions/${id}/run`, {}),
  productionFiles: (cid: string, id: number) => request<{ files: ProducedFile[] }>('GET', `${c(cid)}/productions/${id}/files`),
  fileUrl: (cid: string, id: number, path: string) => `${API_BASE}${c(cid)}/productions/${id}/file?path=${encodeURIComponent(path)}`,
  nextNumber: (cid: string, prefix: string) => request<{ next: number }>('GET', `${c(cid)}/productions/next-number?prefix=${encodeURIComponent(prefix)}`),
  findingFolders: (cid: string) => request<{ id: number; name: string; parent_id: number | null; count: number }[]>('GET', `/cases/${encodeURIComponent(cid)}/findings/folders`),
};

export const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));
export const STATUS_LABEL: Record<BatchStatus, string> = { not_started: 'Not started', in_progress: 'In progress', completed: 'Completed' };
export function codingLabel(v: CodingValue | undefined): string {
  if (v == null || v === false) return '—';
  if (v === true) return 'Yes';
  return Array.isArray(v) ? v.join(', ') : v;
}
export const pct = (done: number, total: number) => (total > 0 ? Math.round((done / total) * 100) : 0);
