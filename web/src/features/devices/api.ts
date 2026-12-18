// API client + types for the Devices & apps page (analyser/features/devices.py).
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

const c = (id: string) => `/cases/${encodeURIComponent(id)}/devices`;

export interface DeviceCounts { records: number; apps: number; recovered: number; installed: number; usage: number; finance: number }
export interface Device {
  key: string; evidence_id: number; evidence_label?: string | null; artifact_id: number | null; item_id: number | null;
  item_name: string | null; vpath: string | null; source: 'device.info' | 'phone.device' | 'derived' | string; derived: boolean;
  derived_note?: string; title: string; make?: string | null; model?: string | null; device_name?: string | null;
  os?: string | null; os_version?: string | null; build?: string | null; platform: string | null; serial?: string | null;
  imei: string[]; imsi: string[]; iccid: string[]; phone_numbers: string[]; extraction_type?: string | null;
  tool?: string | null; tool_version?: string | null; container?: string | null; extraction_start?: string | null;
  extraction_end?: string | null; examiner?: string | null; time_zone?: string | null; owner?: string | null;
  encrypted?: unknown; counts: DeviceCounts;
}
export interface Summary { devices: Device[]; totals: DeviceCounts; empty_hint: string; note: string }
export interface AppRow {
  key: string; evidence_id: number; locator_prefix: string; platform: string | null; app: string; app_id: string | null;
  records: number; recovered: number; by_type: Record<string, number>; recovered_by: Record<string, number>;
  first: string | null; last: string | null; items: number;
}
export interface Apps { total: number; page: number; page_size: number; platforms: Record<string, number>; records: number; recovered: number; items: AppRow[] }
export interface Installed {
  total: number; page: number; page_size: number;
  items: { evidence_id: number; app_id: string; name: string | null; version: string | null; first: string | null; last_used: string | null;
    removed: boolean; installer: string | null; platform: string | null; records: number; types: string[]; artifact_id: number; item_id: number }[];
}
export interface Usage {
  total: number; types: { type: string; count: number }[]; bucket: 'day' | 'month';
  series: { key: string; total: number; by_type: Record<string, number> }[];
  top_apps: { app: string; events: number; duration_s: number; first: string | null; last: string | null }[];
  first: string | null; last: string | null; hint?: string;
}
export interface Txn {
  artifact_id: number; item_id: number; item_name: string; ts: string | null; title: string; direction: 'debit' | 'credit' | 'unknown';
  direction_raw: unknown; amount: number | null; currency: string; counterparty: string | null; counterparty_name: string | null;
  account: string | null; upi_ref: string | null; bank: string | null; balance: unknown; channel: string | null; app: string | null;
  source_artifact_id: unknown; source_text: string | null; ts_raw?: unknown;
  source?: { artifact_id: number; item_id: number; type: string; title: string } | null;
}
export interface Finance {
  total: number; page: number; page_size: number; basis: string; items: Txn[];
  totals: { count: number; debit: number; credit: number; counterparties: number; first: string | null; last: string | null; currency: string };
  by_counterparty: { counterparty: string; name: string | null; count: number; debit: number; credit: number; first: string | null; last: string | null }[];
}
export interface FinanceQuery { evidence_id?: number; q?: string; direction?: string; counterparty?: string; page?: number; page_size?: number; sort?: string; dir?: string }

export const devApi = {
  summary: (cid: string, signal?: AbortSignal) => get<Summary>(`${c(cid)}/summary`, undefined, signal),
  apps: (cid: string, p: { evidence_id?: number; q?: string; page?: number; page_size?: number; sort?: string }, signal?: AbortSignal) =>
    get<Apps>(`${c(cid)}/apps`, p as Record<string, QV>, signal),
  installed: (cid: string, p: { evidence_id?: number; q?: string; page?: number; page_size?: number }, signal?: AbortSignal) =>
    get<Installed>(`${c(cid)}/installed`, p as Record<string, QV>, signal),
  usage: (cid: string, evidence_id?: number, signal?: AbortSignal) => get<Usage>(`${c(cid)}/usage`, { evidence_id }, signal),
  finance: (cid: string, p: FinanceQuery, signal?: AbortSignal) => get<Finance>(`${c(cid)}/finance`, p as Record<string, QV>, signal),
  financeCsvUrl: (cid: string, p: FinanceQuery) =>
    `${API_BASE}${c(cid)}/finance.csv${qs({ evidence_id: p.evidence_id, q: p.q, direction: p.direction, counterparty: p.counterparty })}`,
};
