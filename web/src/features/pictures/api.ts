// API client + types for picture intelligence (analyser/features/pictures.py). Everything except `item` is DERIVED.
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import type { ItemSummary } from '../../api/types';

export type PictureKind = 'photo' | 'screenshot' | 'document' | 'graphic' | 'meme' | 'other';
export const KINDS: PictureKind[] = ['photo', 'screenshot', 'document', 'graphic', 'meme', 'other'];
export const KIND_LABEL: Record<PictureKind, string> = {
  photo: 'Photo', screenshot: 'Screenshot', document: 'Document / scan', graphic: 'Graphic / logo', meme: 'Text on image', other: 'Unclassified',
};

export interface AiTag { tag: string; label: string; score: number }
export interface FaceBox { x: number; y: number; w: number; h: number; score: number }

export interface Picture {
  item: ItemSummary;
  sha256?: string | null;
  indexed: boolean;
  derived: true;
  kind: PictureKind | null;
  kind_label: string | null;
  confidence: number | null;
  method: string | null;
  reasons: string[];
  has_qr: boolean;
  group_id: number | null;
  group_size: number;
  width: number | null;
  height: number | null;
  camera: string | null;
  has_gps: boolean;
  source: 'native' | 'thumbnail' | null;
  ai_tags: AiTag[] | null;
  faces: number | null;
  face_boxes: FaceBox[] | null;
}

export interface Match extends Picture {
  distance: number;
  dhash_distance: number;
  colour_similarity: number;
  match: 'identical file' | 'whole' | 'crop';
  score: number;
}

export interface PictureList {
  total: number; page: number; page_size: number; method: string;
  counts: Record<PictureKind | 'all' | 'unindexed' | 'qr', number>;
  items: Picture[];
}

export interface AiModelInfo { available: boolean; installed: boolean; model: string; license: string; file: string; size: number }
export interface PictureStatus {
  pictures: number; indexed: number; pending: number; method: string;
  kinds: Record<PictureKind, number>;
  qr: number; groups: number; grouped: number; with_gps: number;
  cameras: { name: string; count: number }[];
  ai: { onnxruntime: string | null; tags: AiModelInfo; faces: AiModelInfo; tagged: number; checked: number; with_faces: number; notice: string };
  job: { id: number; status: string; phase: string | null; done: number | null; total: number | null; message: string | null } | null;
}

export interface SimilarResult { query: Picture | null; max_distance: number; total: number; items: Match[]; took_ms: number }
export interface ImageSearchResult {
  query: { name: string; size: number; sha256: string; width: number; height: number; phash: string; dhash: string; stored: false };
  exact: number[]; indexed: number; max_distance: number; total: number; items: Match[]; took_ms: number;
}
export interface PictureGroup { group_id: number; size: number; distinct_files: number; kinds: Record<string, number>; members: (Picture & { distance?: number; match?: string })[] }
export interface GroupList { total: number; page: number; page_size: number; rule: string; groups: PictureGroup[] }

export interface PictureQuery {
  category?: string; has_gps?: boolean; camera?: string; min_size?: number; group?: number; faces?: boolean; ai_tag?: string;
  q?: string; sort?: string; dir?: 'asc' | 'desc'; page?: number; page_size?: number;
}

function qs(params?: Record<string, unknown>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) if (v !== undefined && v !== null && v !== '' && v !== false) u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : '';
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  const form = typeof FormData !== 'undefined' && body instanceof FormData;
  if (body !== undefined && !form) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : form ? (body as FormData) : JSON.stringify(body), signal });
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

const c = (id: string) => `/cases/${encodeURIComponent(id)}/pictures`;

export const papi = {
  status: (cid: string, signal?: AbortSignal) => request<PictureStatus>('GET', `${c(cid)}/status`, undefined, signal),
  index: (cid: string, opts: { reindex?: boolean; ai?: boolean } = {}) => request<{ job_id: number }>('POST', `${c(cid)}/index`, opts),
  list: (cid: string, q: PictureQuery, signal?: AbortSignal) => request<PictureList>('GET', c(cid) + qs(q as Record<string, unknown>), undefined, signal),
  similar: (cid: string, itemId: number, maxDistance: number, signal?: AbortSignal) =>
    request<SimilarResult>('GET', `${c(cid)}/similar${qs({ item_id: itemId, max_distance: maxDistance })}`, undefined, signal),
  groups: (cid: string, page: number, signal?: AbortSignal) => request<GroupList>('GET', `${c(cid)}/groups${qs({ page, page_size: 20, members: 12 })}`, undefined, signal),
  searchByImage: (cid: string, file: File, maxDistance: number) => {
    const fd = new FormData();
    fd.append('file', file, file.name);
    fd.append('max_distance', String(maxDistance));
    return request<ImageSearchResult>('POST', `${c(cid)}/search-by-image`, fd);
  },
};

export const picturesHref = (caseId: string, similarTo?: number) =>
  `/cases/${encodeURIComponent(caseId)}/pictures${similarTo != null ? `?similar=${similarTo}` : ''}`;
