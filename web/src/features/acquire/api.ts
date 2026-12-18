// Forensic imaging API (analyser/features/acquire.py). Case Processor only; the reader edition gets 403.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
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

export type SourceKind = 'device' | 'volume' | 'logical' | 'file' | 'image';
export type ImageFormat = 'e01' | 'raw' | 'zip';

export interface Mount { mountpoint: string; fstype?: string | null; writable?: boolean }
export interface Partition { path?: string; name?: string; number?: number; size?: number | null; start_sector?: number; label?: string | null; mounts?: Mount[] }
export interface Drive {
  path: string; name: string; kind: 'device' | 'volume'; size: number | null; sector_size?: number;
  model?: string | null; serial?: string | null; bus?: string; removable?: boolean; system?: boolean;
  readable?: boolean; read_only_media?: boolean; backing_file?: string | null;
  partitions?: Partition[]; mounts?: Mount[]; label?: string | null; filesystem?: string | null; parent?: string;
  volumes?: string[];
}
export interface SourcesInfo { platform: string; elevated: boolean; note: string; drives: Drive[]; volumes: Drive[]; errors: string[] }

export interface Metadata { case_number: string; evidence_number: string; examiner: string; description: string; notes: string }

export interface AcquireRequest {
  source: { kind: SourceKind; path?: string; paths?: string[]; info?: Record<string, unknown> };
  format: ImageFormat; dest_dir: string; name: string;
  segment_size_mb: number; compression_level: number; retries: number; verify: boolean;
  sector_size?: number | null; zip_compression?: 'stored' | 'deflate';
  metadata: Metadata;
  case?: { id: string | null; add_as_evidence: boolean; label?: string | null };
  acknowledge_warnings?: boolean;
}

export interface CheckResult { source_size: number | null; problems: string[]; warnings: string[] }

export interface HashCompare { acquired: string | null; verified: string; match: boolean }
export interface Verification {
  result: 'match' | 'mismatch' | 'error' | 'cancelled'; reader?: string; error?: string;
  compare?: Record<string, HashCompare>; stored_in_image?: Record<string, string>; stored_match?: boolean;
  files_checked?: number; file_mismatches?: { path: string; problem: string }[];
}
export interface AcqRecord {
  status: string; format: ImageFormat; image_path?: string; segments?: { path: string; size: number }[];
  acquisition_hashes?: Record<string, string>; source_hashes?: Record<string, string>; verification?: Verification;
  bad_sector_count?: number; bad_sector_ranges?: { first_sector: number; count: number }[]; warnings?: string[];
  error?: string; log_txt?: string; log_pdf?: string; log_json?: string; started_at?: number; finished_at?: number;
  source_size?: number; media_size?: number; logical?: { files: number; folders: number; symlinks: number; unreadable: number; bytes: number };
  partial_files?: string[];
}
export interface Progress { phase: 'acquiring' | 'verifying'; done: number; total: number; rate: number; eta: number | null; bad_sectors?: number; current?: string }
export interface AcqJob {
  id: string; status: string; created_at: number; finished_at?: number; request: AcquireRequest;
  progress: Progress | null; warnings: string[]; source_size: number | null; record?: AcqRecord;
  evidence?: { evidence_id: number; job_id: number }; evidence_error?: string;
}

export const acqApi = {
  sources: () => req<SourcesInfo>('GET', '/acquire/sources'),
  check: (b: AcquireRequest) => req<CheckResult>('POST', '/acquire/check', b),
  start: (b: AcquireRequest) => req<{ job_id: string; warnings: string[] }>('POST', '/acquire/start', b),
  job: (id: string) => req<AcqJob>('GET', `/acquire/jobs/${encodeURIComponent(id)}`),
  jobs: () => req<{ jobs: AcqJob[] }>('GET', '/acquire/jobs'),
  cancel: (id: string) => req<{ status: string }>('POST', `/acquire/jobs/${encodeURIComponent(id)}/cancel`),
};
