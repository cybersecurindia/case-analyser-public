// API client for RAW search of disk images (analyser/features/rawsearch.py). Searches the bytes of an image (whole
// media or chosen volume areas) for literal terms in several encodings, regular expressions and hex patterns; hits are
// attributed to the owning file / slack / deleted entry / unallocated space / partition gap. Searches write case
// tables, so they are refused on read-only cases; viewing hits, context and exports are GETs and always allowed.
import { API_BASE, getExaminer } from '../../api/client';
import { cpath, req } from '../exports/api';

export type RsEncoding = 'latin1' | 'utf8' | 'utf16le' | 'utf16be';
export type RsTermType = 'literal' | 'regex' | 'hex';
export type RsArea = 'all' | 'allocated' | 'unallocated' | 'slack';
export type RsLocation = 'file' | 'resident' | 'deleted' | 'slack' | 'unallocated' | 'fs' | 'outside' | 'encrypted' | 'volume';

export interface RsTerm { term: string; type: RsTermType; encodings: RsEncoding[]; case_sensitive: boolean; whole_word: boolean }
export interface RsVolume { id: string; name: string; offset: number | null; size: number; fs_type: string | null; encrypted: string | null; unlocked: boolean; error?: string | null }
export interface RsEvidence {
  evidence_id: number; label: string; image_path: string; media_size: number | null; format: string | null; available: boolean;
  volumes: RsVolume[]; outside_bytes: number | null; error?: string;
}
export interface RsSources { evidence: RsEvidence[]; areas: RsArea[]; encodings: { id: RsEncoding; label: string }[]; locations: RsLocation[] }
export interface RsScope { mode: 'physical' | 'areas'; volumes?: Record<string, RsArea[]>; outside?: boolean }
export interface RsOptions { max_hits?: number; workers?: number; fragments?: boolean }
export interface RsVariant { idx: number; term_idx: number; encoding: string; label: string; kind: string; needle_hex: string | null; case_insensitive: boolean; whole_word: boolean; max_len: number }
export interface RsStats {
  bytes?: number; bytes_total?: number; seconds?: number; scan_seconds?: number; mb_per_s?: number | null; workers?: number; truncated?: boolean;
  fragment_hits?: number; by_location?: Record<string, number>; parts?: { source: string; area: string; bytes: number; note: string }[];
  skipped?: { term_idx: number; encoding: string; reason: string }[]; read_errors?: { source?: string; offset: number; length: number; error: string }[];
  engine?: string; [k: string]: unknown;
}
export interface RsRun {
  id: number; evidence_id: number; job_id: number | null; status: string; params: { terms: RsTerm[]; scope: RsScope; options: RsOptions; evidence_id: number };
  variants: RsVariant[] | null; stats: RsStats | null; hit_count: number; truncated: number; engine: string | null; image_path: string | null;
  created_at: number; created_by: string | null; finished_at: number | null; message: string | null;
  job_status?: string | null; job_done?: number | null; job_total?: number | null; job_message?: string | null; job_phase?: string | null;
  by_location?: Record<string, number>; by_term?: { term_idx: number; term: string; encoding: string; hits: number }[];
}
export interface RsHit {
  id: number; run_id: number; term_idx: number; term: string; encoding: string; source: string; offset: number; length: number;
  media_offset: number | null; sector: number | null; volume_id: string | null; volume_offset: number | null; fs_type: string | null;
  location: RsLocation; label: string | null; owner_path: string | null; owner_stream: string | null; owner_item_id: number | null;
  logical_offset: number | null; fragmented: number; spans: string | null; preview_before: string; preview_hit: string; preview_after: string;
  context_start: number; context_len: number; context_sha256: string; finding_id: number | null;
}
export interface RsHitPage { total: number; page: number; page_size: number; hits: RsHit[] }
export interface RsHitQuery { location?: string; term_idx?: number | string; encoding?: string; q?: string; page?: number; page_size?: number }
export interface RsContext { hit: RsHit; start: number; hex: string; hit_start: number; hit_length: number; text: string; text_order?: 'logical' | 'physical'; note?: string; encoding: string; verified: boolean | null }
export interface RsCarveResult {
  hit_id: number; window: { source: string; start: number; end: number }; found: number; note: string;
  covering: { file: string; type: string; offset: number; length: number; validation?: string; sha256: string }[];
  saved: { file: string; kind: string; sha256: string; length: number }[];
}

const base = (cid: string) => `${cpath(cid)}/rawsearch`;

export const rsApi = {
  sources: (cid: string) => req<RsSources>('GET', `${base(cid)}/sources`),
  validate: (cid: string, terms: RsTerm[]) => req<{ variants: RsVariant[]; skipped: RsStats['skipped'] }>('POST', `${base(cid)}/validate`, { terms }),
  start: (cid: string, b: { evidence_id: number; terms: RsTerm[]; scope: RsScope; options: RsOptions }) => req<{ run_id: number; job_id: number }>('POST', `${base(cid)}/runs`, b),
  runs: (cid: string) => req<{ runs: RsRun[] }>('GET', `${base(cid)}/runs`),
  run: (cid: string, rid: number) => req<RsRun>('GET', `${base(cid)}/runs/${rid}`),
  remove: (cid: string, rid: number) => req<{ ok: boolean }>('DELETE', `${base(cid)}/runs/${rid}`),
  hits: (cid: string, rid: number, q: RsHitQuery) => req<RsHitPage>('GET', `${base(cid)}/runs/${rid}/hits`, undefined, { ...q }),
  context: (cid: string, hid: number, radius = 256) => req<RsContext>('GET', `${base(cid)}/hits/${hid}/context`, undefined, { radius }),
  bookmark: (cid: string, hid: number, b: { title?: string; comment?: string; significance?: string } = {}) => req<{ id: number; title: string }>('POST', `${base(cid)}/hits/${hid}/bookmark`, b),
  carve: (cid: string, hid: number, b: { before?: number; after?: number } = {}) => req<RsCarveResult>('POST', `${base(cid)}/hits/${hid}/carve`, b),
};

/** Download the hit list (CSV / Excel) - fetched with the examiner header so the export is audited with a name. */
export async function downloadHits(cid: string, rid: number, format: 'csv' | 'xlsx', q: RsHitQuery = {}): Promise<string> {
  const u = new URLSearchParams({ format });
  for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null && v !== '' && k !== 'page' && k !== 'page_size') u.set(k, String(v));
  const headers: Record<string, string> = {};
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  const res = await fetch(`${API_BASE}${base(cid)}/runs/${rid}/export?${u}`, { headers });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `rawsearch-${rid}.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
  return res.headers.get('X-Content-SHA256') || '';
}

export const rsKey = (cid: string, ...rest: unknown[]) => ['case', cid, 'rawsearch', ...rest];

export const LOCATION_INFO: Record<RsLocation, { label: string; tone: 'success' | 'warn' | 'alert' | 'neutral' | 'info' | 'lavender' | 'dark'; hint: string }> = {
  file: { label: 'File', tone: 'success', hint: 'Logical data of an allocated file (or alternate data stream)' },
  resident: { label: 'Resident', tone: 'success', hint: 'Inside the MFT record of a file (NTFS resident data / attributes)' },
  deleted: { label: 'Deleted', tone: 'alert', hint: 'Data runs still recorded for a deleted entry' },
  slack: { label: 'Slack', tone: 'warn', hint: 'File slack: after the logical end of a file, inside its last cluster' },
  unallocated: { label: 'Unallocated', tone: 'lavender', hint: 'Free clusters not owned by any file or deleted entry the file system still lists' },
  fs: { label: 'FS metadata', tone: 'info', hint: 'File-system structures: directory entries, MFT records, journal, FAT…' },
  outside: { label: 'Outside', tone: 'dark', hint: 'Outside every partition: gaps, unpartitioned space' },
  encrypted: { label: 'Encrypted', tone: 'neutral', hint: 'Ciphertext of an encrypted volume on the media' },
  volume: { label: 'Volume', tone: 'neutral', hint: 'Volume without a readable file system' },
};

export const AREA_LABEL: Record<RsArea, string> = { all: 'Everything', allocated: 'Allocated', unallocated: 'Unallocated', slack: 'File slack' };
export const ENC_LABEL: Record<RsEncoding, string> = { latin1: 'ASCII / Latin-1', utf8: 'UTF-8', utf16le: 'UTF-16LE', utf16be: 'UTF-16BE' };
