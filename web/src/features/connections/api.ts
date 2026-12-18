// API client for file provenance (analyser/features/connections_provenance.py) and the super timeline
// (analyser/features/supertimeline.py). Owner: CON (batch 9).
import { cpath, req } from '../exports/api';

export type Confidence = 'high' | 'medium' | 'low';
export type ProvNodeKind = 'item' | 'artifact' | 'url' | 'volume' | 'device' | 'identifier' | 'person' | 'entity';

export interface ProvNode {
  id: string; kind: ProvNodeKind; ref_id: number | string; label: string; sub?: string | null; ts?: string | null;
  root?: boolean; evidence_id?: number | null; evidence?: string | null; item_id?: number | null;
  path?: string | null; sha256?: string | null; size?: number | null; deleted?: boolean;
  zone?: Record<string, string>; first_connected?: string | null; last_connected?: string | null;
  volume_serial?: string | null; volume_label?: string | null; drive?: string | null; drive_type?: string | null;
  [k: string]: unknown;
}
export interface ProvEdge { source: string; target: string; kind: string; rule: string; confidence: Confidence; detail?: string | null; ts?: string | null }
export interface ProvStep { ts: string | null; text: string; rule: string; confidence: Confidence; node: string; relation: string }
export interface ProvGraph {
  root: string; nodes: ProvNode[]; edges: ProvEdge[]; story: ProvStep[]; story_text: string; truncated: boolean;
  index: { built: boolean; stale: boolean; reason?: string | null; keys?: number; built_at?: string | null } | null;
  rules: Record<string, { label: string; confidence: Confidence }>; notes: string[]; note: string; key_version?: string;
}
export interface ProvStatus { built: boolean; stale: boolean; reason?: string | null; keys?: number; built_at?: string | null; key_version: string; rules: Record<string, { label: string; confidence: Confidence }> }
export interface ProvQuery { depth?: 1 | 2; limit?: number; min_confidence?: Confidence }

export const provApi = {
  item: (cid: string, id: number, q: ProvQuery = {}) => req<ProvGraph>('GET', `${cpath(cid)}/connections/item/${id}`, undefined, q as Record<string, number | string>),
  artifact: (cid: string, id: number, q: ProvQuery = {}) => req<ProvGraph>('GET', `${cpath(cid)}/connections/artifact/${id}`, undefined, q as Record<string, number | string>),
  identifier: (cid: string, value: string, limit?: number) => req<ProvGraph>('GET', `${cpath(cid)}/connections/identifier`, undefined, { value, limit }),
  status: (cid: string) => req<ProvStatus>('GET', `${cpath(cid)}/provenance/status`),
  rebuild: (cid: string) => req<{ job_id: number }>('POST', `${cpath(cid)}/provenance/rebuild`),
};

export const provenanceHref = (cid: string, p: { item?: number; artifact?: number; identifier?: string }) => {
  const s = new URLSearchParams();
  if (p.item != null) s.set('item', String(p.item));
  if (p.artifact != null) s.set('artifact', String(p.artifact));
  if (p.identifier) s.set('identifier', p.identifier);
  return `/cases/${encodeURIComponent(cid)}/provenance?${s.toString()}`;
};

// ------------------------------------------------------------------ super timeline
export interface StState { built: boolean; stale: boolean; reason?: string | null; needs_full?: boolean; built_at?: string | null; total: number; version?: string | null }
export interface StType { key: string; label: string; group: string; count: number; note: string }
export interface StEvidence {
  id: number; label: string; count: number; timezone?: { tz_name: string; source: string } | null;
  basis: Record<string, number>; implausible?: { before_1980: number; after_added: number } | null; notes: string[];
}
export interface StSummary {
  state: StState; total: number; span: { from: string | null; to: string | null }; types: StType[]; evidence: StEvidence[];
  custodians: { id: number; name: string }[]; label: string; groups: string[]; event_version: string; macb: Record<string, string>;
}
export interface StEvent {
  id: number; ts: string; etype: string; type_label: string; group: string; sub: string | null; sub_label: string | null;
  item_id: number | null; artifact_id: number | null; evidence_id: number | null; evidence: string | null; custodian: string | null;
  title: string | null; path: string | null; sha256: string | null; basis: string | null; basis_label: string | null;
  ts_basis: string | null; deleted: boolean; folder: boolean;
}
export interface StWindow { center: string; from: string; to: string; minutes: number; event_id: number | null }
export interface StPage { total: number | null; total_capped?: boolean | null; items: StEvent[]; next_cursor: string | null; prev_cursor: string | null; window: StWindow | null }
export interface StBucket { t: string; count: number; by_group: Record<string, number> }
export interface StDensity {
  bucket: string; buckets: StBucket[]; gaps: { from: string; to: string; buckets: number }[];
  spikes: { t: string; count: number; median: number; score: number | null }[]; out_of_range?: number; sparse?: boolean;
  method?: { gap: string; spike: string; note: string };
}
export interface StFilters {
  types?: string[]; evidence?: number[]; custodian?: number[]; date_from?: string; date_to?: string;
  around?: string; minutes?: number; folders?: boolean; deleted?: boolean;
}

export function stQuery(f: StFilters): Record<string, string | number | undefined> {
  return {
    types: f.types?.length ? f.types.join(',') : undefined,
    evidence: f.evidence?.length ? f.evidence.join(',') : undefined,
    custodian: f.custodian?.length ? f.custodian.join(',') : undefined,
    date_from: f.date_from || undefined, date_to: f.date_to || undefined,
    around: f.around || undefined, minutes: f.around ? f.minutes ?? 10 : undefined,
    folders: f.folders ? 1 : undefined, deleted: f.deleted ? 1 : undefined,
  };
}

export const stApi = {
  summary: (cid: string) => req<StSummary>('GET', `${cpath(cid)}/supertimeline/summary`),
  events: (cid: string, f: StFilters, cursor?: string | null, dir: 'asc' | 'desc' | 'before' | 'desc_before' = 'asc', page_size = 100) =>
    req<StPage>('GET', `${cpath(cid)}/supertimeline/events`, undefined, { ...stQuery(f), cursor: cursor || undefined, dir, page_size }),
  density: (cid: string, f: StFilters, bucket = 'auto') =>
    req<StDensity>('GET', `${cpath(cid)}/supertimeline/density`, undefined, { ...stQuery(f), bucket }),
  rebuild: (cid: string, full = true) => req<{ job_id: number }>('POST', `${cpath(cid)}/supertimeline/rebuild`, undefined, { full: full ? 1 : 0 }),
  export: (cid: string, format: 'csv' | 'xlsx', f: StFilters, timezone?: string | null) =>
    req<{ job_id: number }>('POST', `${cpath(cid)}/supertimeline/export`, { format, filters: stQuery(f), timezone }),
};

export const superTimelineHref = (cid: string, p: { around?: string; minutes?: number; types?: string[] } = {}) => {
  const s = new URLSearchParams();
  if (p.around) s.set('around', p.around);
  if (p.minutes) s.set('minutes', String(p.minutes));
  if (p.types?.length) s.set('types', p.types.join(','));
  const q = s.toString();
  return `/cases/${encodeURIComponent(cid)}/super-timeline${q ? `?${q}` : ''}`;
};
