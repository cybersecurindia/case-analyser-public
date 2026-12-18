// API client + types for per-evidence time zones (analyser/features/timezones.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

async function call<T>(method: 'GET' | 'PUT', path: string, body?: unknown): Promise<T> {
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
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

export type TzSource = 'examiner' | 'registry' | 'detected';
export interface TzSetting { evidence_id: number; tz_name: string; source: TzSource; set_by?: string | null; set_at: number; basis: string; detail?: Record<string, unknown> | null }
export interface TzSuggestion { tz_name: string; source: TzSource; confidence: 'high' | 'medium' | 'low'; reason: string; detail?: Record<string, unknown> }
export interface TzCounts { artifacts: Record<string, number>; items: Record<string, number>; adjustable: number }
export interface TzJobResult { artifacts_changed: number; items_changed: number; comms_changed: number; dst_notes: number; tz_name: string | null; basis: string }
export interface EvidenceTz {
  evidence_id: number; label: string; setting: TzSetting | null; suggestions: TzSuggestion[]; counts: TzCounts;
  database: { source: string; version?: string | null }; windows_mapping: string;
  last_job: { id: number; status: string; message?: string | null; result?: TzJobResult | null } | null;
}
export interface EvidenceTzRow { evidence_id: number; label: string; setting: TzSetting | null; local_unknown: number; counts: TzCounts }
export interface ZoneList { zones: string[]; windows: Record<string, string | null>; database: { source: string; version?: string | null }; windows_mapping: string; bases: Record<string, string> }

const c = (id: string) => `/cases/${encodeURIComponent(id)}`;
export const tzApi = {
  zones: () => call<ZoneList>('GET', '/timezones/zones'),
  caseTz: (cid: string) => call<{ tz_name: string }>('GET', `${c(cid)}/timezone`),
  setCaseTz: (cid: string, tz_name: string) => call<{ tz_name: string }>('PUT', `${c(cid)}/timezone`, { tz_name }),
  list: (cid: string) => call<{ evidence: EvidenceTzRow[] }>('GET', `${c(cid)}/timezones`),
  evidence: (cid: string, ev: number) => call<EvidenceTz>('GET', `${c(cid)}/evidence/${ev}/timezone`),
  setEvidence: (cid: string, ev: number, tz_name: string | null, source: TzSource = 'examiner', detail?: Record<string, unknown>) =>
    call<{ job_id: number; setting: TzSetting | null; result?: TzJobResult }>('PUT', `${c(cid)}/evidence/${ev}/timezone?wait=1`, { tz_name, source, detail }),
};
