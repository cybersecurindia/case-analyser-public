// Map data: the bundled offline basemap (analyser/features/basemap.py) and compact location points for a case.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export interface BasemapLayerInfo { id: string; title: string; kind: 'polygon' | 'line' | 'point'; features: number; bytes: number; sha256: string; url: string }
export interface OnlineTiles { url: string; attribution: string; max_zoom: number; warning: string; allowed: boolean; default: boolean }
export interface BasemapManifest {
  version: string;
  layers: BasemapLayerInfo[];
  attribution: string;
  licence_url: string;
  detail_bbox: [number, number, number, number];
  boundary_note: string;
  online_tiles: OnlineTiles;
}

export type Position = [number, number];
export interface Geometry { type: 'Point' | 'LineString' | 'MultiLineString' | 'Polygon' | 'MultiPolygon'; coordinates: unknown }
export interface Feature { type: 'Feature'; properties: Record<string, string | number | boolean | null | undefined>; geometry: Geometry }
export interface FeatureCollection { type: 'FeatureCollection'; features: Feature[] }

export type MarkerKind = 'photo' | 'video' | 'visit' | 'trip' | 'fix' | 'chat' | 'ufdr';
export const KINDS: MarkerKind[] = ['photo', 'video', 'visit', 'trip', 'fix', 'chat', 'ufdr'];

/** Row of GET /cases/{c}/map/points — see analyser/features/basemap.py POINT_COLUMNS. */
export type PointRow = [number, number, number, number, number | null, string, MarkerKind, number | null, number | null, number | null, number | null, 0 | 1];
export interface MapPoints {
  total: number;
  sources: Record<string, number>;
  kinds: Record<string, number>;
  custodians: string[];
  columns: string[];
  rows: PointRow[];
}

/** Filters shared with the Locations list. */
export interface MapFilters { custodian?: string; evidence_id?: number; source?: string; date_from?: string; date_to?: string }

async function req<T>(method: string, path: string, opts: { body?: BodyInit; json?: unknown; query?: Record<string, unknown>; signal?: AbortSignal } = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  let body = opts.body;
  if (opts.json !== undefined) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(opts.json); }
  if (opts.body instanceof Blob) headers['Content-Type'] = 'image/png';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(opts.query ?? {})) if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
  const q = u.toString();
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}${q ? `?${q}` : ''}`, { method, headers, body, signal: opts.signal });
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

const cpath = (cid: string) => `/cases/${encodeURIComponent(cid)}`;

export const mapApi = {
  manifest: (signal?: AbortSignal) => req<BasemapManifest>('GET', '/basemap', { signal }),
  layer: (id: string, signal?: AbortSignal) => req<FeatureCollection>('GET', `/basemap/layers/${encodeURIComponent(id)}.json`, { signal }),
  points: (cid: string, f: MapFilters, signal?: AbortSignal) => req<MapPoints>('GET', `${cpath(cid)}/map/points`, { query: { ...f }, signal }),
  event: (cid: string, action: 'online_tiles.enabled' | 'online_tiles.disabled', detail?: Record<string, unknown>) =>
    req<{ ok: boolean }>('POST', '/map/events', { json: { case: cid, action, detail } }),
  uploadPng: (cid: string, png: Blob, name: string, detail: Record<string, unknown>) =>
    req<{ url: string; sha256: string; bytes: number; name: string }>('POST', '/map/png', { body: png, query: { case: cid, name, detail: JSON.stringify(detail) } }),
};
