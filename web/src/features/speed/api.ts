// API client for processing speed (analyser/features/speed.py): estimates, GPU setting, two-phase status.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

async function call<T>(method: 'GET' | 'PUT' | 'POST', path: string, body?: unknown): Promise<T> {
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

export interface Range { low: number; likely: number; high: number }
export interface Estimate {
  stages: Record<string, Range & { calibration_runs: number }>;
  total: Range; first_results: Range; files: number; bytes: number; partial_count: boolean;
  effective_workers: number; calibrated: boolean; calibrated_stages: string[]; text: string; method: string;
  two_phase?: boolean; counts?: Record<string, [number, number]>; notice?: string;
}
export interface Acceleration {
  setting: 'auto' | 'off'; gpu: string | null; gpu_available: boolean; speech_translation: string; picture_models: string;
  gpu_fallback: Record<string, string> | null; gpus: { name: string; memory_mb: number | null; driver: string }[];
  ctranslate2: string | null; onnxruntime: string | null; onnx_providers: string[]; notice: string;
}
export interface DeepEvidence {
  evidence_id: number; label?: string; status: 'phase1' | 'pending' | 'running' | 'done' | 'failed' | 'cancelled';
  deep_job_id: number | null; items_total: number | null; items_pending: number; deferred: Record<string, unknown> | null;
}
export interface DeepStatus { incomplete: boolean; items_pending: number; evidence: DeepEvidence[]; active: number[]; message?: string }
export interface DeepItem { item_id: number; pending: boolean; reason: string | null; text: string | null }

const c = (id: string) => `/cases/${encodeURIComponent(id)}`;
export const speedApi = {
  estimate: (path: string, options: Record<string, unknown>) => call<Estimate>('POST', '/process/estimate', { path, options }),
  acceleration: () => call<Acceleration>('GET', '/process/acceleration'),
  setAcceleration: (gpu: 'auto' | 'off') => call<Acceleration>('PUT', '/process/acceleration', { gpu }),
  deepStatus: (cid: string) => call<DeepStatus>('GET', `${c(cid)}/deep/status`),
  deepItem: (cid: string, iid: number) => call<DeepItem>('GET', `${c(cid)}/deep/items/${iid}`),
  resume: (cid: string, ev: number) => call<{ job_id: number; queued: boolean }>('POST', `${c(cid)}/process/deep/${ev}/resume`),
};

export function fmtSecs(s: number): string {
  s = Math.max(0, s);
  if (s < 90) return `${Math.max(1, Math.round(s))} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1)} h`;
}
export const fmtRange = (r: Range) => `${fmtSecs(r.low)} – ${fmtSecs(r.high)}`;
