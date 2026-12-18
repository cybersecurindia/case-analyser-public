// API client + types for the Google Takeout feature (analyser/features/takeout.py).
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

const c = (id: string) => `/cases/${encodeURIComponent(id)}/takeout`;

export interface TkArtifact<D = Record<string, unknown>> {
  artifact_id: number;
  item_id: number;
  item_name?: string;
  evidence_id?: number;
  type: string;
  ts: string | null;
  title: string;
  data: D & { product?: string };
  locator: string | null;
}

export interface TkProduct { product: string; artifacts: number; items: number; by_type: Record<string, number>; first: string | null; last: string | null }
export interface TkEvidence {
  evidence_id: number; label?: string; custodian?: string | null;
  roots: { item_id: number | null; vpath: string; name: string; basis: string; index_item_id?: number }[];
  accounts: string[];
  products: TkProduct[];
  folders: { item_id: number; name: string; files: number; bytes: number; root: string }[];
  artifacts: number; first: string | null; last: string | null;
}
export interface TkSummary { evidences: TkEvidence[]; total_artifacts: number }

export interface ProfileSource { artifact_id: number; item_id: number; item_name?: string; type: string; evidence_id?: number; product?: string; label?: string | null }
export interface ProfileValue {
  kind: string; value: string; subtypes: string[]; first_seen: string | null; last_seen: string | null; count: number;
  sources: ProfileSource[]; source_count: number; products: string[];
}
export interface TkProfile { derived: boolean; basis: string; accounts: string[]; groups: { kind: string; label: string; values: ProfileValue[] }[]; total_values: number }

export interface JourneyData {
  from?: string; to?: string; from_code?: string; to_code?: string; travel_date?: string; travel_date_text?: string;
  booked_at?: string; session_start?: string; session_end?: string; refs?: Record<string, string[]>; travellers?: string;
  mode?: string; mode_basis?: string; fields?: string[]; basis?: string;
}
export type Journey = TkArtifact<JourneyData> & { sources: { artifact_id: number; ts: string | null; field: string; value: string; subtype?: string }[] };

export interface AutofillData {
  field: string; value: string; class: string; class_label: string; subtype?: string; basis: string;
  first_used?: string; last_used?: string; use_count?: number; usages?: string[];
}
export interface Facet { value: string; count: number }

export interface PlaceRow extends TkArtifact<Record<string, unknown>> {
  place?: { name: string; admin?: string | null; country?: string | null; distance_km: number } | null;
  end_place?: { name: string; admin?: string | null; country?: string | null; distance_km: number } | null;
  maps_url?: string;
}

export const tkApi = {
  summary: (cid: string, ev?: number, s?: AbortSignal) => get<TkSummary>(`${c(cid)}/summary`, { evidence_id: ev }, s),
  profile: (cid: string, ev?: number, s?: AbortSignal) => get<TkProfile>(`${c(cid)}/profile`, { evidence_id: ev }, s),
  journeys: (cid: string, ev?: number, s?: AbortSignal) =>
    get<{ derived: boolean; basis: string; total: number; items: Journey[] }>(`${c(cid)}/journeys`, { evidence_id: ev }, s),
  autofill: (cid: string, p: { evidence_id?: number; cls?: string; q?: string; page?: number; page_size?: number }, s?: AbortSignal) =>
    get<{ total: number; classes: Record<string, number>; page: number; page_size: number; items: TkArtifact<AutofillData>[] }>(`${c(cid)}/autofill`, p, s),
  activity: (cid: string, p: { evidence_id?: number; product?: string; action?: string; q?: string; date_from?: string; date_to?: string; page?: number; page_size?: number }, s?: AbortSignal) =>
    get<{ total: number; products: Facet[]; actions: Facet[]; page: number; page_size: number; items: TkArtifact[] }>(`${c(cid)}/activity`, p, s),
  places: (cid: string, p: { evidence_id?: number; kind?: string; page?: number; page_size?: number }, s?: AbortSignal) =>
    get<{ total: number; counts: Record<string, number>; points: { count: number; first: string | null; last: string | null }; place_basis: string; items: PlaceRow[] }>(`${c(cid)}/places`, p, s),
  accounts: (cid: string, ev?: number, s?: AbortSignal) =>
    get<{ logins: TkArtifact[]; devices: TkArtifact[]; info: TkArtifact[]; extensions: TkArtifact[] }>(`${c(cid)}/accounts`, { evidence_id: ev }, s),
};
