// API client for portable cases + self-contained check (analyser/features/portable.py, analyser/edition.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal });
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j && j.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
    } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}
const c = (id: string) => `/cases/${encodeURIComponent(id)}`;

export type PortableScope = 'findings' | 'tags' | 'search' | 'all';

export interface PortableRequest {
  scope: PortableScope;
  folder_ids?: number[];
  tag_ids?: number[];
  search?: { q: string };
  include_family: boolean;
  include_linked: boolean;
  include_reports: boolean;
  dest_dir?: string;
  name?: string;
  note?: string;
}

export interface PortablePreview { items: number; files: number; bytes: number; structural_items: number; findings: number | null }

export interface PortableCounts {
  items: number; structural_items: number; files: number; bytes: number; findings: number; finding_links: number;
  dropped_links: number; tags: number; tagged_items: number; blobs: number; bytes_original: number; bytes_stored: number; reports: number;
}
export interface PortableResult {
  path: string; name: string; manifest: string; manifest_sha256: string; items_digest: string; counts: PortableCounts;
  packs: number; warnings: string[]; notes: string[]; bytes_on_disk: number;
}

export interface VerifyResult {
  checked: number; ok: number; failed: string[]; failed_count?: number; missing_items?: number[]; passed?: boolean;
  manifest?: { ok?: boolean; manifest_sha256: string; packs_ok: number; packs_failed: string[]; items_digest_ok: boolean | null; error?: string } | null;
}

export interface SelfCheck {
  ok: boolean;
  verdict: string;
  read_only: boolean;
  portable_of: string | null;
  self_contained: boolean;
  portable?: { source_name: string; source_id: string | null; created_at: string | null; created_by: string | null; note: string | null };
  items: { files: number; stored: number; not_stored: number; not_stored_by_status: { status: string; count: number }[]; structural: number; structural_files?: number; bytes: number; bytes_stored: number };
  blobs: { count: number; bytes_original: number; bytes_on_disk: number; missing: number; missing_thumbnails: number };
  packs: { file: string; bytes: number }[];
  missing_packs: string[];
  evidence: { id: number; label: string; source_root: string; status: string; store_natives: boolean; source_available: boolean }[];
  portable_manifest: boolean;
  last_verify: { job_id: number; status: string; result: VerifyResult | null; finished_at: string | null; message: string | null } | null;
}

export interface FindingFolder { id: number; parent_id: number | null; name: string; count: number }

export interface EditionInfo { edition: 'full' | 'reader'; reader: boolean; can_process: boolean; can_create_case: boolean; can_annotate: boolean; can_export_portable: boolean }

export const papi = {
  selfcheck: (cid: string) => request<SelfCheck>('GET', `${c(cid)}/selfcheck`),
  verify: (cid: string) => request<{ job_id: number }>('POST', `${c(cid)}/selfcheck/verify`, {}),
  preview: (cid: string, b: PortableRequest, signal?: AbortSignal) => request<PortablePreview>('POST', `${c(cid)}/portable/preview`, b, signal),
  create: (cid: string, b: PortableRequest) => request<{ job_id: number; dest: string }>('POST', `${c(cid)}/portable`, b),
  folders: (cid: string) => request<FindingFolder[]>('GET', `${c(cid)}/findings/folders`),
  edition: () => request<{ edition: string; edition_info?: EditionInfo }>('GET', '/system'),
};
