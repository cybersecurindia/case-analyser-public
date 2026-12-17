// Case Processor API: process endpoints (analyser/api/routes/process.py) + the few shared ones it needs.
import { API_BASE, ApiError, getExaminer } from '../api/client';
import type { CaseSummary, Job, KeywordList, SystemInfo } from '../api/types';
import type { ProcOptions } from './options';

async function req<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal });
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError(0, 'Cannot reach the processing service.');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
    } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

const c = (id: string) => `/cases/${encodeURIComponent(id)}`;
const q = (o: Record<string, string | number | boolean | undefined | null>) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(o)) if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : '';
};

// ------------------------------------------------------------------ types
export interface CaseCreated extends CaseSummary { path: string }

export interface CaseInfo {
  id: string; path: string; name: string; description: string; examiner: string;
  case_number: string; agency: string; unit: string; offence: string; notes: string;
  created_at: string | null; tool?: string | null; tool_version?: string | null;
}
export type CaseInfoPatch = Partial<Pick<CaseInfo, 'name' | 'description' | 'examiner' | 'case_number' | 'agency' | 'unit' | 'offence' | 'notes'>>;

export interface ScanResult {
  path: string; files: number; folders: number; bytes: number; partial: boolean; seconds: number; errors: number;
  symlinks: number; hidden: number; distinct_ext: number;
  top_ext: { ext: string; count: number; bytes: number }[];
  containers: { archives: number; mail_stores: number; emails: number; total: number };
  container_bytes: number;
  ocr_candidates: { pdf: number; tiff: number; pictures: number };
  largest: { path: string; size: number }[];
  container_samples: { path: string; size: number; kind: 'archive' | 'mail_store' }[];
  oldest_mtime: string | null; newest_mtime: string | null;
}

export interface Defaults {
  options: Partial<ProcOptions>;
  cpu_count: number; workspace: string; platform: string;
}

export type StatusKey = 'ok' | 'encrypted' | 'corrupt' | 'limit' | 'unsupported' | 'error';

export interface EvStats {
  files: number; folders: number; items: number; pending: number; bytes: number; source_bytes: number; nested: number;
  containers: number; duplicates: number; by_status: Record<StatusKey, number>;
}

export interface LiveJob extends Job {
  evidence_id: number | null;
  elapsed: number | null;
  items_per_sec: number | null;
  avg_items_per_sec: number | null;
  current: string | null;
  current_secs: number | null;
  bytes_done: number | null;
  bytes_total: number | null;
  bytes_processed: number | null;
  phases: Record<string, number>;
  warnings: number | null;
  eta_seconds: number | null;
  alive: boolean | null;
}

export interface ProcEvidence {
  id: number; label: string; source_root: string; custodian: string | null; added_at: string | null; added_by: string | null;
  status: string; item_count: number; total_bytes: number; manifest_sha256: string | null; notes: string;
  options: Record<string, unknown>; stats: Partial<EvStats>; job_id: number | null;
}

export interface Issue {
  id: number; evidence_id: number; name: string; vpath: string; status: StatusKey; detail: string | null;
  category: string | null; size: number | null; depth: number;
}

export interface LogLine { t: number | null; clock?: string | null; level: 'info' | 'warn' | 'error'; msg: string }

export interface ProcTotals extends EvStats {
  expanded: number; ocr_docs: number; ocr_pages: number; needs_ocr: number; emails: number; artifacts: number; keyword_items: number;
}

export interface ProcStatus {
  case: CaseInfo;
  now: string;
  active: boolean;
  running_job_id: number | null;
  jobs: LiveJob[];
  background_jobs: Job[];
  evidence: ProcEvidence[];
  totals: ProcTotals;
  by_category: { category: string; group: string; count: number; bytes: number }[];
  issues: Issue[];
  issue_reasons: { status: StatusKey; reason: string; count: number }[];
  log: { job_id: number | null; lines: LogLine[] };
  first_started_at: string | null;
  last_finished_at: string | null;
  processing_seconds: number;
  stats_ms?: number;
}

export interface FolderCheck { path: string; exists: boolean; is_dir: boolean; created: boolean; writable: boolean }
export interface IssuesPage { total: number; page: number; page_size: number; counts: Partial<Record<StatusKey, number>>; items: Issue[] }
export interface ReportFile { name: string; path: string; bytes: number; url: string }

// ------------------------------------------------------------------ calls
export const papi = {
  system: () => req<SystemInfo>('GET', '/system'),
  defaults: () => req<Defaults>('GET', '/process/defaults'),
  scan: (path: string, max_seconds = 5, signal?: AbortSignal) => req<ScanResult>('POST', '/process/scan', { path, max_seconds }, signal),
  checkFolder: (path: string, create = false) => req<FolderCheck>('POST', '/process/check-folder', { path, create }),
  listCases: () => req<(CaseSummary & { path?: string; error?: string })[]>('GET', '/cases'),
  createCase: (b: { name: string; description?: string; examiner?: string; location?: string }) => req<CaseCreated>('POST', '/cases', b),
  openCase: (path: string) => req<CaseCreated>('POST', '/cases/open', { path }),
  info: (cid: string) => req<CaseInfo>('GET', `${c(cid)}/process/info`),
  setInfo: (cid: string, b: CaseInfoPatch) => req<CaseInfo>('PUT', `${c(cid)}/process/info`, b),
  status: (cid: string, o: { evidence_id?: number; log_job?: number } = {}) => req<ProcStatus>('GET', `${c(cid)}/process/status${q(o)}`),
  issues: (cid: string, o: { status?: string; evidence_id?: number; q?: string; page?: number; page_size?: number }) =>
    req<IssuesPage>('GET', `${c(cid)}/process/issues${q(o)}`),
  report: (cid: string) => req<ReportFile>('POST', `${c(cid)}/process/report`, {}),
  addEvidence: (cid: string, b: { path: string; label?: string; custodian?: string; options?: Record<string, unknown> }) =>
    req<{ evidence_id: number; job_id: number; queued?: boolean }>('POST', `${c(cid)}/evidence`, b),
  cancelJob: (cid: string, id: number) => req<Job>('POST', `${c(cid)}/jobs/${id}/cancel`, {}),
  keywordLists: (cid: string) => req<KeywordList[]>('GET', `${c(cid)}/keyword-lists`),
  createKeywordList: (cid: string, b: { name: string; terms: string }) => req<KeywordList>('POST', `${c(cid)}/keyword-lists`, b),
  exportUrl: (cid: string, name: string) => `${API_BASE}${c(cid)}/exports/${encodeURIComponent(name)}`,
};

export const isActive = (j: { status: string }) => j.status === 'running' || j.status === 'queued';
