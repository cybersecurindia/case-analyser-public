// API client + types for phone extractions (analyser/features/phone.py; Cellebrite UFDR reports).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

type QV = string | number | boolean | null | undefined;

function qs(params?: Record<string, QV>): string {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : '';
}

async function get<T>(path: string, q?: Record<string, QV>, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  let res: Response;
  try {
    res = await fetch(API_BASE + path + qs(q), { headers, signal });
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

const c = (id: string) => `/cases/${encodeURIComponent(id)}/phone`;

export type Data = Record<string, unknown>;
export interface DeviceInfo {
  make?: string; model?: string; os?: string; os_version?: string; imei?: string[]; imsi?: string[]; iccid?: string[];
  phone_numbers?: string[]; serial?: string; android_id?: string; device_name?: string; time_zone?: string; accounts?: string[];
  extraction_types?: string[]; extraction_start_raw?: string; tool?: string; tool_version?: string; tool_unit?: string;
  report_version?: string; project_name?: string; examiner?: string; case_information?: Record<string, string>;
  extraction_details?: Record<string, string>; device_info_raw?: Record<string, unknown>; extraction_time_basis?: string;
  [k: string]: unknown;
}
export interface Device {
  report_item_id: number; evidence_id: number; evidence_label: string | null; container_item_id: number | null;
  container_name: string | null; report_name: string | null; report_vpath: string | null; device_artifact_id: number;
  label: string; device: DeviceInfo; extraction_start: string | null; extraction_end: string | null;
  counts: Record<string, number>; deleted_records: number;
  files: { total: number; found: number; hash_match: number; hash_mismatch: number; hash_not_stored: number; missing: number };
  attachments: { linked: number; unlinked: number }; timeline: { day: string; count: number }[];
}
export interface Devices { items: Device[]; type_labels: Record<string, string>; derived_note: string }
export interface LinkedItem { item_id: number; name: string; basis: string }
export interface Rec {
  artifact_id: number; item_id: number; type: string; ts: string | null; title: string; data: Data; locator: string | null;
  deleted: boolean; linked_items?: LinkedItem[];
}
export interface Page<T> { total: number; page: number; page_size: number; items: T[] }
export interface PerContact { number: string | null; name: string | null; in: number; out: number; missed: number; other: number; total: number; duration_s: number; apps: string[] }
export interface Calls extends Page<Rec> { per_contact: PerContact[]; derived: boolean }
export interface Conv { key: string; chat: string; app: string | null; message_count: number; first_ts: string | null; last_ts: string | null; deleted: number; chat_type: string | null }
export interface FileRow {
  file_id: string | null; item_id: number | null; device_path: string | null; local_path: string | null; size: number | null;
  deleted: string | null; created: string | null; modified: string | null; accessed: string | null; recorded_md5: string | null;
  recorded_sha256: string | null; hash_check: 'match' | 'mismatch' | 'not_stored' | 'missing'; basis: string | null;
  computed_md5: string | null; computed_sha256: string | null; item_name: string | null;
}
export interface Files extends Page<FileRow> { facets: Record<string, number> }

export const phoneApi = {
  devices: (cid: string, signal?: AbortSignal) => get<Devices>(`${c(cid)}/devices`, undefined, signal),
  records: (cid: string, rid: number, p: { tab?: string; type?: string; q?: string; deleted?: boolean; page?: number; page_size?: number }, signal?: AbortSignal) =>
    get<Page<Rec>>(`${c(cid)}/${rid}/records`, p, signal),
  calls: (cid: string, rid: number, p: { page?: number; page_size?: number }, signal?: AbortSignal) => get<Calls>(`${c(cid)}/${rid}/calls`, p, signal),
  conversations: (cid: string, rid: number, signal?: AbortSignal) => get<{ items: Conv[] }>(`${c(cid)}/${rid}/conversations`, undefined, signal),
  files: (cid: string, rid: number, p: { check?: string; q?: string; page?: number; page_size?: number }, signal?: AbortSignal) =>
    get<Files>(`${c(cid)}/${rid}/files`, p, signal),
};
