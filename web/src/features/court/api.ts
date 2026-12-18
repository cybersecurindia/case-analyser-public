// API client + types for Court readiness (analyser/features/court.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

async function req<T>(method: string, path: string, body?: unknown, q?: Record<string, string | number | boolean | undefined>): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(q || {})) if (v !== undefined && v !== '') u.set(k, String(v));
  const qs = u.toString();
  let res: Response;
  try {
    res = await fetch(API_BASE + path + (qs ? `?${qs}` : ''), { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  const ct = res.headers.get('content-type') || '';
  return (ct.includes('json') ? await res.json() : await res.text()) as T;
}

const c = (id: string) => `/cases/${encodeURIComponent(id)}`;

export type CheckStatus = 'ok' | 'warn' | 'fail';
export interface IntegrityCheck { name: string; status: CheckStatus; summary: string; detail: Record<string, unknown> }
export interface ChainAnchor { algorithm: string; chain_id?: string; started_at?: number | null; backfilled_through?: number; sealed_rows?: number; head_id?: number | null; head_hash?: string; status?: string }
export interface IntegrityFlag { summary: string; detail?: Record<string, unknown>; flagged_at?: number }
export interface IntegrityReport {
  checked_at: number; mode: 'quick' | 'full'; status: CheckStatus; tool_version: string; secs: number;
  checks: IntegrityCheck[]; anchor: ChainAnchor; flags: Record<string, IntegrityFlag>;
  anchor_check?: { ok: boolean; reason: string };
}
export interface IntegrityStatus {
  flags: Record<string, IntegrityFlag>;
  last_verified: { at: number; status: string; mode: string; checked: number } | null;
  chain_started_at: number | null; backfill_note: string | null;
}
export interface CourtFile { file: string; sha256: string; bytes?: number; kind: string; doc_id?: string; exists: boolean; modified?: number | null; format?: string }
export interface OutputRow { name: string; kind: 'file' | 'folder'; bytes: number; sha256: string | null; modified: number; recorded_sha256: string | null; matches_record: boolean | null; files?: number; note?: string }
export interface ValidationRun {
  id: number; status: string; phase: string | null; message: string | null; started_at: number | null; finished_at: number | null;
  params: { suites?: string[] | null; ocr?: boolean } | null;
  result: { report_id: string; verdict: string; counts: Record<string, number>; files: { format: string; file: string; sha256: string; bytes: number }[]; failed: { id: string; title: string; expected: string; actual: string }[]; duration_secs: number } | null;
}
export interface VersionInfo { tool: string; semver: string; full_version: string; git_sha: string; git_dirty: boolean | null; build_date: string; source: string }
export interface DocEntry { name: string; title: string }

export const courtApi = {
  version: () => req<VersionInfo>('GET', '/version'),
  status: (cid: string) => req<IntegrityStatus>('GET', `${c(cid)}/integrity/status`),
  integrity: (cid: string, opts: { full?: boolean; anchor_id?: number; anchor_hash?: string } = {}) =>
    req<IntegrityReport>('GET', `${c(cid)}/integrity`, undefined, { full: opts.full ? 1 : undefined, anchor_id: opts.anchor_id, anchor_hash: opts.anchor_hash }),
  certificate: (cid: string, body: { formats?: string[]; evidence_ids?: number[]; outputs?: string[] }) =>
    req<{ doc_id: string; files: CourtFile[] }>('POST', `${c(cid)}/court/certificate`, body),
  files: (cid: string) => req<{ items: CourtFile[] }>('GET', `${c(cid)}/court/files`),
  outputs: (cid: string) => req<{ items: OutputRow[] }>('GET', `${c(cid)}/court/outputs`),
  fileUrl: (cid: string, name: string) => `${API_BASE}${c(cid)}/court/files/${encodeURIComponent(name)}`,
  startValidation: (cid: string, body: { suites?: string[]; ocr?: boolean }) => req<{ job_id: number }>('POST', `${c(cid)}/court/validation`, body),
  validationRuns: (cid: string) => req<{ items: ValidationRun[]; available: boolean }>('GET', `${c(cid)}/court/validation`),
  docs: () => req<{ items: DocEntry[] }>('GET', '/court/docs'),
  doc: (name: string) => req<string>('GET', `/court/docs/${encodeURIComponent(name)}`),
};
