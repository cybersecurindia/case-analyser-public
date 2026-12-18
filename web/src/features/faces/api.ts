// Face clustering API (analyser/features/faces.py). Investigative aid, NOT identification: show DISCLAIMER with
// every cluster / similar-face result.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export const DISCLAIMER = 'Face matching — investigative aid, not identification; every match needs human verification';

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

export interface FaceModel { kind: string; name: string; licence: string; size: number; url: string; sha256: string; installed: boolean; attribution: string }
export interface FaceCapabilities {
  available: boolean; engine: { name: string; version: string } | null; models: FaceModel[]; models_dir: string; hint: string | null;
  disclaimer: string; disclaimer_long: string; params: Record<string, unknown>;
  install?: { status: 'running' | 'done' | 'failed'; done?: number; total?: number; error?: string };
}
export interface Clustering {
  id: number; created_at: string | null; created_by: string | null; threshold: number; k: number; method: string; model: string;
  models: Record<string, { name: string; sha256: string; licence: string }>; faces: number; clusters: number; singletons: number; seconds: number | null;
}
export interface FaceStatus {
  pictures: number; scanned: number; with_faces: number; faces: number; too_small: number; clustering: Clustering | null;
  persons_feature: boolean; available: boolean; default_threshold: number; threshold_range: [number, number];
  job: { id: number; status: string; phase: string | null; done: number; total: number; message: string | null } | null;
  disclaimer: string; disclaimer_long: string;
}
export interface Person { id: number; name: string; status: string; merged_into?: number }
export interface Cluster {
  id: number; clustering_id: number; ordinal: number; size: number; rep_face_id: number | null; cohesion: number | null;
  label: string | null; person_id: number | null; person: Person | null; note: string | null; label_by: string | null; label_at: string | null;
  carried_from: number | null; confirmed: number; rejected: number; pictures: number;
}
export type Band = 'strong' | 'possible' | 'weak';
export type MemberStatus = 'auto' | 'confirmed' | 'rejected';
export interface FaceRef {
  face_id: number; item_id: number; idx: number; box: { x: number; y: number; w: number; h: number }; score: number; size_px: number;
  source: string; name: string; vpath: string; sha256: string | null; date: string | null;
}
export interface Member extends FaceRef { sim: number; band: Band; status: MemberStatus; status_by: string | null; status_at: string | null }
export interface ClusterDetail extends Cluster { members: Member[]; clustering: Clustering }
export interface SimilarHit extends FaceRef { sim: number; band: Band; cluster: { id: number; label: string | null } | null }
export interface Similar { query: FaceRef | null; min_sim: number; model: string; reference_same_person: number; items: SimilarHit[] }

const c = (id: string) => `/cases/${encodeURIComponent(id)}/faces`;
const qs = (p: Record<string, string | number | undefined>) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== '') u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : '';
};

export const facesApi = {
  capabilities: () => request<FaceCapabilities>('GET', '/faces/capabilities'),
  install: () => request<{ status: string }>('POST', '/faces/models/install'),
  status: (cid: string) => request<FaceStatus>('GET', `${c(cid)}/status`),
  index: (cid: string, b: { threshold?: number; rescan?: boolean }) => request<{ job_id: number }>('POST', `${c(cid)}/index`, b),
  cluster: (cid: string, threshold: number) => request<{ job_id: number }>('POST', `${c(cid)}/cluster`, { threshold }),
  clusters: (cid: string, p: { page?: number; page_size?: number; labelled?: string; q?: string; min_size?: number }) =>
    request<{ clustering: Clustering | null; total: number; items: Cluster[] }>('GET', `${c(cid)}/clusters${qs(p)}`),
  cluster1: (cid: string, id: number) => request<ClusterDetail>('GET', `${c(cid)}/clusters/${id}`),
  update: (cid: string, id: number, b: { label?: string | null; person_id?: number | null; note?: string | null }) =>
    request<Cluster>('PUT', `${c(cid)}/clusters/${id}`, b),
  review: (cid: string, id: number, faceId: number, status: MemberStatus) =>
    request<{ status: MemberStatus }>('PUT', `${c(cid)}/clusters/${id}/members/${faceId}`, { status }),
  similar: (cid: string, faceId: number, minSim = 0.3) => request<Similar>('GET', `${c(cid)}/similar${qs({ face_id: faceId, min_sim: minSim, limit: 200 })}`),
  export: (cid: string, clusterIds?: number[]) =>
    request<{ file: string; sha256: string; bytes: number; clusters: number; faces: number }>('POST', `${c(cid)}/export`, { cluster_ids: clusterIds }),
  cropUrl: (cid: string, faceId: number, size = 128) => `${API_BASE}${c(cid)}/${faceId}/crop?size=${size}`,
  persons: (cid: string, q: string) =>
    request<{ items: { id: number; name: string }[] }>('GET', `/cases/${encodeURIComponent(cid)}/persons${qs({ q, status: 'active' })}`),
};
