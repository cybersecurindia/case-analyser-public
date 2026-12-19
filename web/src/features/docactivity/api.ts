// API client for the Documents activity view (analyser/features/doc_activity.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

type QV = string | number | boolean | null | undefined;

export interface DocRow {
  artifact_id: number; item_id: number; type: string; source: string; app: string; kind?: string | null; path: string;
  title: string; ts: string | null; ts_basis?: string | null; local_times?: Record<string, string> | null;
  label?: string | null; unsaved: boolean; deleted?: boolean | null; user?: string | null; preview?: string | null;
  item_name: string; evidence_id: number; vpath: string;
}
export interface DocActivity {
  rows: DocRow[]; total: number; page: number; page_size: number; note: string;
  facets: { source: { value: string; count: number }[] };
}
export interface DocParams { q?: string; source?: string; app?: string; unsaved?: boolean; evidence_id?: number; sort?: string; page?: number; page_size?: number }

export async function docActivity(cid: string, p: DocParams, signal?: AbortSignal): Promise<DocActivity> {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(p as Record<string, QV>)) if (v !== undefined && v !== null && v !== '' && v !== false) u.set(k, String(v));
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/cases/${encodeURIComponent(cid)}/documents/activity${u.toString() ? `?${u}` : ''}`, { headers, signal });
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as DocActivity;
}
