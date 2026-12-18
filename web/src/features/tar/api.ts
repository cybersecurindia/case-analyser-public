// API client for technology-assisted review / continuous active learning (analyser/features/tar.py).
// Ranking is a review aid; relevance decisions are the examiner's.
import { req, cpath } from '../exports/api';
import type { ItemSummary } from '../../api/types';

export type TarReason = 'top_ranked' | 'calibration_random' | 'seed_search' | 'random_initial' | 'examiner_selected' | 'elusion_sample' | 'recode';
export interface TarSettings {
  seed: number; C: number; retrain_every: number; auto_retrain: boolean; calibration_every: number; min_each: number;
  target_recall: number; confidence: number; yield_window: number; yield_max_rate: number; knee_min_reviewed: number;
}
export interface TarModel {
  id: number; version: number; trained_at: string | null; trained_by: string | null; trigger: string; positives: number; negatives: number;
  documents: number; features: number; labels_sha256: string; model_sha256: string; ranking_sha256: string; vectors_sha256: string;
  seconds: number | null; retrain_seconds: number | null; params?: Record<string, unknown>; metrics?: Record<string, unknown>;
}
export interface TarProject {
  id: number; name: string; scope: { type: string; description?: string }; scope_count: number; scope_sha256: string;
  field_key: string; field_label: string; positive: string; negative: string; negatives: string[]; seed_query: string | null;
  settings: TarSettings; status: 'active' | 'stopped'; created_at: string | null; created_by: string | null;
  positives: number; negatives_coded: number; coded: number; coded_other: number; uncoded: number; tar_decisions: number;
  ready: boolean; since_train: number; model: TarModel | null; training: boolean; label: string;
}
export interface TarItem extends ItemSummary { tar: { reason: TarReason; reason_label: string; rank: number | null; score: number | null; slot: number | null } }
export interface TarQueue { project: TarProject; items: TarItem[]; slot: number; remaining: number; held_for_elusion: number; model_version: number | null; label: string }
export interface TarTerm { term: string; kind: string; weight: number; highlight: boolean }
export interface TarWhy { model_version: number | null; score?: number | null; rank?: number | null; for?: TarTerm[]; against?: TarTerm[]; note: string; label: string; stale_features?: boolean }
export interface TarGain {
  points: { reviewed: number; relevant: number }[]; reviewed: number; relevant: number; scope: number; estimated_total_relevant: number | null;
  calibration: { sampled: number; relevant: number; rate: number | null; low: number | null; high: number | null; note: string }; baseline_note: string;
}
export interface TarEstimate {
  elusion_rate: number; elusion_low: number; elusion_high: number; eluded: number; eluded_low: number; eluded_high: number;
  recall: number | null; recall_low: number | null; recall_high: number | null; confidence: number; method: string;
}
export interface TarElusion {
  id: number; model_version: number | null; min_rank: number | null; population: number; excluded: number; found: number;
  sample_size: number; seed: number; confidence: number; created_at: string | null; created_by: string | null; coded: number; judged: number;
  relevant: number; complete: boolean; stale: number; estimate: TarEstimate | null; coders: Record<string, number>; note: string; stale_note?: string;
}
export interface TarPlan { n: number; basis: string; max_elusion_rate?: number }
export interface TarStopping {
  recommendation: 'continue' | 'validate' | 'stop_supported' | 'complete'; text: string; status: string; label: string;
  reviewed: number; relevant: number; uncoded: number;
  knee: { met: boolean; reason?: string; knee_at?: number; rho?: number; threshold?: number; reviewed?: number };
  yield: { met: boolean; reason?: string; window: number; relevant?: number; rate?: number; max_rate: number };
  elusion: { met: boolean; reason?: string; recall?: number | null; recall_low?: number | null; recall_high?: number | null; target_recall: number; confidence: number; test_id?: number };
  parameters: Record<string, string | number>;
}
export interface TarDecision {
  id: number; item_id: number; name: string | null; vpath: string | null; decision: 'relevant' | 'not_relevant'; choice: string; reason: TarReason;
  reason_label: string; slot: number; model_version: number | null; rank: number | null; score: number | null; elusion_id: number | null;
  coder: string | null; at: string | null; note: string | null;
}
export interface TarScopes {
  saved_searches: { id: number; name: string }[]; tags: { id: number; name: string; items: number }[];
  evidence: { id: number; label: string; items: number | null }[]; fields: { key: string; label: string; choices: string[] }[];
}
export interface TarCreate {
  name?: string; scope: Record<string, unknown>; field_key?: string; positive?: string; negative?: string; seed_query?: string; settings?: Partial<TarSettings>;
}

const base = (cid: string) => `${cpath(cid)}/tar`;
const p = (cid: string, id: number) => `${base(cid)}/projects/${id}`;

export const tarApi = {
  scopes: (cid: string) => req<TarScopes>('GET', `${base(cid)}/scopes`),
  projects: (cid: string) => req<TarProject[]>('GET', `${base(cid)}/projects`),
  create: (cid: string, b: TarCreate) => req<TarProject>('POST', `${base(cid)}/projects`, b),
  update: (cid: string, id: number, b: { name?: string; settings?: Partial<TarSettings> }) => req<TarProject>('PUT', p(cid, id), b),
  train: (cid: string, id: number) => req<{ job_id: number }>('POST', `${p(cid, id)}/train`, {}),
  queue: (cid: string, id: number, limit = 5) => req<TarQueue>('GET', `${p(cid, id)}/queue`, undefined, { limit }),
  code: (cid: string, id: number, item_id: number, decision: 'relevant' | 'not_relevant', note?: string) =>
    req<{ decision_id: number; reason: TarReason; retrain_job: number | null }>('POST', `${p(cid, id)}/code`, { item_id, decision, note }),
  why: (cid: string, id: number, item: number) => req<TarWhy>('GET', `${p(cid, id)}/items/${item}/why`),
  gain: (cid: string, id: number) => req<TarGain>('GET', `${p(cid, id)}/gain`),
  decisions: (cid: string, id: number, offset = 0, limit = 100) => req<{ total: number; items: TarDecision[] }>('GET', `${p(cid, id)}/decisions`, undefined, { offset, limit }),
  models: (cid: string, id: number) => req<TarModel[]>('GET', `${p(cid, id)}/models`),
  elusion: (cid: string, id: number) => req<{ tests: TarElusion[]; suggested: TarPlan; uncoded: number; found: number }>('GET', `${p(cid, id)}/elusion`),
  createElusion: (cid: string, id: number, b: { sample_size?: number; seed?: number; min_rank?: number | null }) => req<TarElusion & { suggested: TarPlan }>('POST', `${p(cid, id)}/elusion`, b),
  elusionNext: (cid: string, id: number, t: number) => req<{ test: TarElusion; items: TarItem[]; remaining: number; note: string }>('GET', `${p(cid, id)}/elusion/${t}/next`),
  stopping: (cid: string, id: number) => req<TarStopping>('GET', `${p(cid, id)}/stopping`),
  decide: (cid: string, id: number, action: 'stop' | 'resume', note?: string) => req<TarProject>('POST', `${p(cid, id)}/decision`, { action, note }),
  verify: (cid: string, id: number) => req<{ reproduced: boolean; ranking_match: boolean; model_match: boolean; version: number; seconds: number }>('POST', `${p(cid, id)}/verify`, {}),
  report: (cid: string, id: number, formats: string[]) => req<{ job_id: number }>('POST', `${p(cid, id)}/report`, { formats }),
  exportFile: (cid: string, id: number, format: 'json' | 'csv') => req<{ file: string; sha256: string; bytes: number }>('POST', `${p(cid, id)}/export`, { format }),
};

export const pct = (v: number | null | undefined, d = 1) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`);
