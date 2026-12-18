// Client for the native viewer endpoint (analyser/features/viewer.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import type { LinesPayload, PdfFind, RenderPayload, SqliteRows } from './types';

type Q = Record<string, string | number | undefined>;
const base = (cid: string, id: number) => `${API_BASE}/cases/${encodeURIComponent(cid)}/items/${id}/render`;

export function renderUrl(cid: string, id: number, q: Q = {}): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== '') u.set(k, String(v));
  const s = u.toString();
  return base(cid, id) + (s ? `?${s}` : '');
}

async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  let res: Response;
  try { res = await fetch(url, { headers, signal }); } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

export const viewerApi = {
  render: (cid: string, id: number, q: Q = {}, signal?: AbortSignal) => getJson<RenderPayload>(renderUrl(cid, id, q), signal),
  find: (cid: string, id: number, q: string) => getJson<PdfFind>(renderUrl(cid, id, { part: 'find', q })),
  table: (cid: string, id: number, table: string, offset: number, limit: number) =>
    getJson<SqliteRows>(renderUrl(cid, id, { part: 'table', table, offset, limit })),
  source: (cid: string, id: number, offset: number, limit: number) => getJson<LinesPayload>(renderUrl(cid, id, { part: 'source', offset, limit })),
  pageUrl: (cid: string, id: number, page: number, dpi: number) => renderUrl(cid, id, { part: 'page', page, dpi }),
  imageUrl: (cid: string, id: number, frame: number) => renderUrl(cid, id, { part: 'image', page: frame }),
};
