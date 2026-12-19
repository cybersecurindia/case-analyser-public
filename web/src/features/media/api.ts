// API client for the Media artifacts view (analyser/features/media_artifacts.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

type QV = string | number | boolean | null | undefined;

export interface ItemRef { id: number; name: string; vpath: string; has_thumb: boolean; size: number | null; category: string | null; deleted: boolean }
export interface ThumbMatch { item_id: number; how: string; distance: number | null; deleted: boolean }
export interface ThumbRow {
  key: string; item_id: number | null; derived_id: number | null; source_item_id?: number; has_thumb?: boolean;
  cache: Record<string, unknown> | null; format: string | null; source_status: string; method: string | null;
  best_item_id: number | null; matches: ThumbMatch[]; status_note: string;
  item?: ItemRef | null; best_item?: ItemRef | null; source_item?: ItemRef | null;
}
export interface Page<T> { total: number; page: number; page_size: number; rows: T[]; note?: string; presence?: string }
export interface ArtRow { id: number; item_id: number; ts: string | null; title: string; data: Record<string, unknown>; locator: string | null; source?: ItemRef | null }
export interface CacheRow extends ArtRow { body_item_id: number | null; derived_id: number | null; derived?: { has_thumb: boolean; has_content: boolean; size: number | null }; body?: ItemRef | null }
export interface LivePair { id: number; content_id: string | null; still_item_id: number; movie_item_id: number | null; method: string; artifact_id: number | null; data: Record<string, unknown>; still?: ItemRef | null; movie?: ItemRef | null }
export interface MotionPhoto { video_item_id: number; still_item_id: number; motion_photo: Record<string, unknown>; still?: ItemRef | null; video?: ItemRef | null }
export interface VideoGroup { id: number; group_key: string; mode: string; pieces: Record<string, unknown>[]; runs: { pieces?: number; size?: number; sha256?: string; derived_id?: number | null }[]; gaps: unknown[]; artifact_id: number | null }
export interface Summary {
  artifact_counts: Record<string, number>; thumbnails: { total: number; by_status: Record<string, number>; by_format: Record<string, number> };
  cache_objects_by_kind: Record<string, number>; players: Record<string, number>; motion_photo_videos: number; notes: Record<string, string>;
}

async function get<T>(cid: string, path: string, p: Record<string, QV> = {}, signal?: AbortSignal): Promise<T> {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/cases/${encodeURIComponent(cid)}/media-artifacts/${path}${u.toString() ? `?${u}` : ''}`, { headers, signal });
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

export const mediaApi = {
  summary: (cid: string, s?: AbortSignal) => get<Summary>(cid, 'summary', {}, s),
  thumbnails: (cid: string, p: { status?: string; format?: string; page?: number; page_size?: number }, s?: AbortSignal) =>
    get<Page<ThumbRow> & { status_text: Record<string, string> }>(cid, 'thumbnails', p, s),
  live: (cid: string, s?: AbortSignal) => get<{ pairs: LivePair[]; motion_photos: MotionPhoto[] }>(cid, 'live-photos', {}, s),
  played: (cid: string, p: { player?: string; q?: string; page?: number; page_size?: number }, s?: AbortSignal) => get<Page<ArtRow>>(cid, 'played', p, s),
  cache: (cid: string, p: { kind?: string; q?: string; page?: number; page_size?: number }, s?: AbortSignal) => get<Page<CacheRow>>(cid, 'cache', p, s),
  video: (cid: string, s?: AbortSignal) => get<{ groups: VideoGroup[]; presence: string; note: string }>(cid, 'video-fragments', {}, s),
  derivedThumb: (cid: string, id: number) => `${API_BASE}/cases/${encodeURIComponent(cid)}/media-artifacts/derived/${id}/thumb`,
  derivedContent: (cid: string, id: number) => `${API_BASE}/cases/${encodeURIComponent(cid)}/media-artifacts/derived/${id}/content`,
};
