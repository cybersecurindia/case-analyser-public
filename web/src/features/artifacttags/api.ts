// Artifact-level tags (analyser/features/artifact_tags.py): tag single records — chat messages, calls, locations,
// web visits — with the case's ordinary tags. Same base path / examiner header / errors as src/api/client.ts.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export interface RecordTag { id: number; name: string; color: string | null; note?: string | null }
export interface ArtifactTagSummary {
  total_tagged: number;
  tags: { id: number; name: string; color: string | null; items: number; artifacts: number; by_type: Record<string, number>; exclusive_group?: string }[];
}
/** Bulk selection by query (instead of / in addition to ids). */
export interface ArtifactQuery {
  type?: string | string[]; category?: string; item_id?: number; conversation?: string;
  date_from?: string; date_to?: string; q?: string; locator?: string; tag?: string;
}
export interface TagResult { batch_id: number; matched: number; tagged?: number; untagged?: number; excl_removed?: number }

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
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}
const c = (id: string) => `/cases/${encodeURIComponent(id)}/artifact-tags`;
const qs = (q: Record<string, unknown>) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(q)) {
    if (v === undefined || v === null || v === '') continue;
    u.set(k, Array.isArray(v) ? v.join(',') : String(v));
  }
  const s = u.toString();
  return s ? `?${s}` : '';
};

export const atApi = {
  summary: (cid: string) => request<ArtifactTagSummary>('GET', c(cid)),
  of: (cid: string, ids: number[]) => request<{ tags: Record<string, RecordTag[]> }>('GET', `${c(cid)}/of?ids=${ids.join(',')}`),
  count: (cid: string, q: ArtifactQuery) => request<{ matched: number; capped: boolean }>('GET', `${c(cid)}/count${qs(q as Record<string, unknown>)}`),
  tag: (cid: string, b: { tag_id: number; artifact_ids?: number[]; query?: ArtifactQuery; note?: string }) => request<TagResult>('POST', `${c(cid)}/tag`, b),
  untag: (cid: string, b: { tag_id: number; artifact_ids?: number[]; query?: ArtifactQuery }) => request<TagResult>('POST', `${c(cid)}/untag`, b),
  undo: (cid: string, batch: number) => request<{ batch_id: number; removed: number; restored: number }>('POST', `${c(cid)}/batches/${batch}/undo`),
};

/** Star records as key evidence (POST /key-evidence, features/key_evidence.py). A clear message while the
 *  key-evidence module is not installed (404). */
export async function starRecords(cid: string, ids: number[], note?: string): Promise<{ added: number; already: number }> {
  try {
    return await request<{ added: number; already: number }>('POST', `/cases/${encodeURIComponent(cid)}/key-evidence`,
      { targets: ids.map((id) => ({ kind: 'artifact', id })), note: note || undefined });
  } catch (e) {
    if (e instanceof ApiError && e.status === 404 && /not found/i.test(e.message) && !/artifact/i.test(e.message)) {
      throw new ApiError(404, 'Key evidence is not available in this version.');
    }
    throw e;
  }
}
