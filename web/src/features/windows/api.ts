// API client + types for the Windows artifacts feature (analyser/features/windows_artifacts.py).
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

const c = (id: string) => `/cases/${encodeURIComponent(id)}/windows`;

export type Data = Record<string, unknown>;
export interface WinArtifact {
  artifact_id: number; item_id: number; type: string; ts: string | null; title: string; data: Data; locator: string | null;
  item_name: string; evidence_id: number; vpath: string; user: string | null;
}
export interface Src { artifact_id: number; item_id: number; item_name?: string }
export interface Fact<T = unknown> extends Src { value: T }
export interface TimeZone {
  key_name?: string | null; standard_name?: string | null; bias_minutes: number; active_bias_minutes?: number | null;
  utc_offset: string; iana_guess?: string | null; daylight_start?: unknown; standard_start?: unknown;
}
export interface WinUser {
  username: string; rid?: number; sid?: string; full_name?: string; last_login?: string; login_count?: number; password_last_set?: string;
  account_created?: string; disabled?: boolean; profile_path?: string; last_load?: string; failed_login_count?: number;
  sources: (Src & { hive?: string })[];
}
export interface Profile {
  computer_name?: Fact<string>; os?: Fact<Record<string, string>>; install_date?: Fact<string>; registered_owner?: Fact<string>;
  timezone?: Fact<TimeZone>; last_shutdown?: Fact<string>; users: WinUser[];
  ip_addresses: (Src & { ip: string; interface?: string; lease_obtained?: string })[]; alternatives: Record<string, number>;
}
export interface SourceFile { item_id: number; name: string; vpath: string; kind?: string; hive_type?: string; artifacts: number }
export interface WinEvidence {
  evidence_id: number; label?: string; custodian?: string | null; profile: Profile; counts: Record<string, number>;
  families: Record<string, number>; sources: SourceFile[]; artifacts: number; first: string | null; last: string | null;
}
export interface Summary { evidences: WinEvidence[]; total_artifacts: number; type_labels: Record<string, string> }
export interface Facet<V = string> { value: V; count: number; label?: string }
export interface Paged<R> { rows: R[]; total: number; page: number; page_size: number }

export interface UsbDevice {
  evidence_id: number; serial: string; name: string; friendly_name?: string; vendor?: string; product?: string; revision?: string;
  vid?: string; pid?: string; bus?: string; first_connected?: string; last_connected?: string; last_removal?: string; first_install?: string;
  drive_letters: string[]; volume_guids: string[]; volume_names: string[];
  users: { user: string | null; last_mounted?: string; artifact_id: number; item_id: number }[];
  sources: (Src & { type: string; title: string; ts: string | null })[];
  events: (Src & { type: string; title: string; ts: string | null })[]; event_count: number; events_first?: string; events_last?: string;
}
export interface ExecArtifact extends Src { type: string; source: string; ts: string | null; title: string; user?: string | null; ts_basis?: string }
export interface Program {
  name: string; key: string; evidence_id: number; sources: { source: string; count: number }[]; paths: string[]; users: string[];
  sha1: string | null; run_count: number | null; first: string | null; last: string | null; artifacts: ExecArtifact[];
  artifact_count: number; srum_records: number;
}
export interface FileAccessRow extends Src {
  type: string; source: string; kind?: string; ts: string | null; path: string; user: string | null; detail: string; title: string;
  ts_basis?: string; evidence_id: number; local_times?: Record<string, string> | null; target_times?: Record<string, string> | null;
}
export interface EvtxRecord {
  record_id: number; event_id: number; ts: string | null; provider: string; level: number; level_name: string; channel: string;
  computer: string; strings: string[]; recovered: boolean;
}

export const winApi = {
  summary: (cid: string, ev?: number, signal?: AbortSignal) => get<Summary>(`${c(cid)}/summary`, { evidence_id: ev }, signal),
  artifacts: (cid: string, p: { family?: string; type?: string; q?: string; evidence_id?: number; sort?: string; page?: number; page_size?: number }, signal?: AbortSignal) =>
    get<Paged<WinArtifact> & { facets: { type: Facet[] } }>(`${c(cid)}/artifacts`, p, signal),
  usb: (cid: string, ev?: number, signal?: AbortSignal) =>
    get<{ devices: UsbDevice[]; derived: boolean; basis: string }>(`${c(cid)}/usb`, { evidence_id: ev }, signal),
  execution: (cid: string, p: { q?: string; source?: string; evidence_id?: number }, signal?: AbortSignal) =>
    get<{ programs: Program[]; total: number; derived: boolean; basis: string; facets: { source: Facet[] } }>(`${c(cid)}/execution`, p, signal),
  fileAccess: (cid: string, p: { q?: string; source?: string; evidence_id?: number; page?: number; page_size?: number }, signal?: AbortSignal) =>
    get<Paged<FileAccessRow> & { facets: { source: Facet[] } }>(`${c(cid)}/file-access`, p, signal),
  events: (cid: string, p: { category?: string; event_id?: number; q?: string; evidence_id?: number; page?: number; page_size?: number }, signal?: AbortSignal) =>
    get<Paged<WinArtifact> & { facets: { category: Facet[]; event_id: Facet<number>[]; channel: Facet[] } }>(`${c(cid)}/events`, p, signal),
  evtx: (cid: string, itemId: number, p: { event_id?: number; provider?: string; level?: string; q?: string; page?: number; page_size?: number }, signal?: AbortSignal) =>
    get<Paged<EvtxRecord> & { item_id: number; channel?: string; computer?: string; total_records: number; basis: string; facets: { event_id: Facet<number>[]; provider: Facet[]; level: Facet[] } }>(
      `${c(cid)}/evtx/${itemId}`, p, signal),
};
