// API client + types for account data exports (analyser/features/socials.py).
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

const c = (id: string) => `/cases/${encodeURIComponent(id)}/socials`;

export type Data = Record<string, unknown>;
export type SoTab = 'messages' | 'contacts' | 'logins' | 'posts' | 'locations';
export interface Account {
  key: string; platform: string; evidence_id: number; evidence_label?: string | null; root: string; root_name: string;
  export_date: string | null; export_date_basis: string | null; items: number; records: number;
  by_type: Record<string, number>; counts: Record<SoTab, number>; first: string | null; last: string | null;
  identifiers: Record<string, string[]>; encrypted: { item_id: number; name?: string; detail?: string | null; note?: string | null }[];
}
export interface Accounts { items: Account[]; derived_note: string; tabs: Record<string, string[]> }
export interface Conv {
  key: string; item_id: number; chat: string; message_count: number; first_ts: string | null; last_ts: string | null;
  chat_type: string | null; with_attachments: number; participants: string[];
}
export interface LinkedItem { item_id: number; name: string; path: string; basis: string }
export interface Rec {
  artifact_id: number; item_id: number; item_name?: string; type: string; ts: string | null; title: string; data: Data;
  locator: string | null; linked_items?: LinkedItem[];
}
export interface Page<T> { total: number; page: number; page_size: number; items: T[]; facets: Record<string, number> }
export interface ProfileValue {
  kind: string; value: string; first_seen: string | null; last_seen: string | null; count: number;
  sources: { artifact_id: number; item_id: number; type: string; label: string }[];
}
export interface Profile { derived: boolean; basis: string; groups: { kind: string; label: string; values: ProfileValue[] }[]; total_values: number }

export const soApi = {
  accounts: (cid: string, signal?: AbortSignal) => get<Accounts>(`${c(cid)}/accounts`, undefined, signal),
  conversations: (cid: string, account: string, signal?: AbortSignal) => get<{ items: Conv[] }>(`${c(cid)}/conversations`, { account }, signal),
  records: (cid: string, p: { account: string; tab: string; type?: string; q?: string; page?: number; page_size?: number }, signal?: AbortSignal) =>
    get<Page<Rec>>(`${c(cid)}/records`, p, signal),
  profile: (cid: string, account: string, signal?: AbortSignal) => get<Profile>(`${c(cid)}/profile`, { account }, signal),
};
