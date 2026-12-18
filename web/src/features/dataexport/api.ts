// API client for the Data export module (analyser/features/data_export/, contract: DX-1 engine, DX-2 renderers).
// POST /data-export/plan (dry run, no writes) → POST /data-export/start → GET /data-export/jobs/{id} (progress)
// → cancel / resume; GET /data-export/history. Normalisers keep the UI tolerant of small shape differences.
import { cpath, req } from '../exports/api';
import type { SearchRequest } from '../../api/types';

export type DxMode = 'tree' | 'category' | 'deleted' | 'carved';

export type DxScope =
  | { all: true }
  | { evidence_ids: number[] }
  | { item_ids: number[] }
  | { search: SearchRequest }
  | { tag_ids: number[] }
  | { key_evidence: true }
  | { vpath_prefixes: string[] };

export interface DxFilters {
  categories?: string[];
  date_from?: string; date_to?: string;
  size_min?: number; size_max?: number;
  exts?: string[];
  custodians?: string[];
  exclude_known?: boolean;
  dedupe?: 'none' | 'hash';
}

export interface DxOptions {
  include_deleted?: boolean; include_recovered?: boolean; include_carved?: boolean; include_slack?: boolean;
  expand_containers?: boolean;
  category_by?: 'signature' | 'extension';
  category_layout?: 'flat' | 'keep_path';
  carved_split_partial?: boolean;
  carved_duplicates?: 'skip' | 'mark';
  app_data?: boolean;
  app_data_formats?: ('csv' | 'xlsx' | 'html')[];
  deleted_db_records?: boolean;
  restore_timestamps?: boolean;
  verify_hashes?: boolean;
  timezone?: string;
}

export interface DxOutput { kind: 'folder' | 'zip'; dest: string; split_gb: number | null; password: string | null }

export interface DxRequest { mode: DxMode; scope: DxScope; filters: DxFilters; options: DxOptions; output: DxOutput; title: string }

/** One row of the plan / result breakdown. */
export interface DxCount { group: string; category: string; status: string; files: number; bytes: number }
export interface DxSkipped { reason: string; count: number; bytes?: number; examples?: string[] }
export interface DxSample { path: string; status?: string; original?: string; reason?: string }

export interface DxPlan {
  files: number;
  bytes: number;
  manifest_only: number;
  skipped_total: number;
  counts: DxCount[];
  app_data_tables: { app: string; table: string; rows: number }[];
  skipped: DxSkipped[];
  free_space_ok: boolean | null;
  free_bytes: number | null;
  required_bytes: number | null;
  warnings: string[];
  sample: DxSample[];
  raw: Record<string, unknown>;
}

export type DxJobStatus = 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'cancelling' | string;
export interface DxJob {
  id: number | string;
  status: DxJobStatus;
  phase: string | null;
  files_done: number; files_total: number;
  bytes_done: number; bytes_total: number;
  rate_bps: number | null;
  eta_s: number | null;
  current: string | null;
  message: string | null;
  error: string | null;
  resumable: boolean;
  dest: string | null;
  manifest: string | null;
  manifest_sha256: string | null;
  summary_pdf: string | null;
  counts: DxCount[];
  skipped: DxSkipped[];
  failed_files: { path: string; reason: string }[];
  failed_count: number;
  title: string | null;
  encrypted: boolean;
  started_at: string | null;
  exported: number; manifest_only: number; skipped_total: number; verified: number | null; mismatched: number | null;
  raw: Record<string, unknown>;
}

export interface DxHistory {
  id: number | string;
  title: string;
  mode: DxMode | string;
  dest: string;
  status: string;
  files: number; bytes: number;
  counts: Record<string, number>;
  manifest_sha256: string | null;
  by: string | null;
  at: string | null;
  job_id: number | string | null;
  raw: Record<string, unknown>;
}

// ---------------------------------------------------------------------------------------------- normalisers
type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => !!v && typeof v === 'object' && !Array.isArray(v);
const num = (...vs: unknown[]): number => { for (const v of vs) { const n = typeof v === 'string' ? Number(v) : v; if (typeof n === 'number' && Number.isFinite(n)) return n; } return 0; };
const numOrNull = (...vs: unknown[]): number | null => { for (const v of vs) { if (typeof v === 'number' && Number.isFinite(v)) return v; } return null; };
const str = (...vs: unknown[]): string | null => { for (const v of vs) if (typeof v === 'string' && v) return v; return null; };

const STATUS_KEYS: Record<string, string> = { exported: 'export', export: 'export', manifest_only: 'manifest_only', skipped: 'skip', skip: 'skip', failed: 'failed', not_exported: 'not_exported' };

/** Accepts a list of rows, {category: n}, {category: {files, bytes}}, or {group: {category: …}}. */
export function normCounts(v: unknown): DxCount[] {
  const out: DxCount[] = [];
  const row = (o: Obj, fallbackCat = '', fallbackGroup = ''): DxCount => ({
    group: str(o.group, o.group_name) ?? fallbackGroup,
    category: str(o.category, o.type, o.name, o.key) ?? fallbackCat,
    status: str(o.status, o.deleted_status) ?? 'export',
    files: num(o.files, o.count, o.n, o.items),
    bytes: num(o.bytes, o.size),
  });
  if (Array.isArray(v)) { for (const x of v) if (isObj(x)) out.push(row(x)); return out; }
  if (!isObj(v)) return out;
  for (const [k, x] of Object.entries(v)) {
    if (typeof x === 'number') out.push({ group: '', category: k, status: 'export', files: x, bytes: 0 });
    else if (isObj(x) && Object.keys(x).length && Object.entries(x).every(([kk, vv]) => typeof vv === 'number' && STATUS_KEYS[kk] !== undefined)) {
      // DX-1 result counts: {cat: {exported, manifest_only, skipped, failed, not_exported}}
      for (const [kk, vv] of Object.entries(x)) if (vv) out.push({ group: '', category: k, status: STATUS_KEYS[kk], files: vv as number, bytes: 0 });
    }
    else if (isObj(x) && ('files' in x || 'count' in x || 'bytes' in x)) {
      // DX-1 by_category: {cat: {group, files, bytes, manifest_only, skipped}} → one row per status
      out.push(row(x, k));
      const g = str(x.group) ?? '';
      if (num(x.manifest_only)) out.push({ group: g, category: k, status: 'manifest_only', files: num(x.manifest_only), bytes: 0 });
      if (num(x.skipped)) out.push({ group: g, category: k, status: 'skip', files: num(x.skipped), bytes: 0 });
    }
    else if (isObj(x)) for (const [k2, y] of Object.entries(x)) {
      if (typeof y === 'number') out.push({ group: k, category: k2, status: 'export', files: y, bytes: 0 });
      else if (isObj(y)) out.push(row(y, k2, k));
    }
  }
  return out;
}

function normSkipped(v: unknown): DxSkipped[] {
  if (Array.isArray(v)) {
    // either aggregated [{reason, count}] or entries [{path, reason}] → aggregate
    const agg = new Map<string, DxSkipped>();
    for (const x of v) {
      if (!isObj(x)) continue;
      const reason = str(x.reason, x.why) ?? 'skipped';
      const cur = agg.get(reason) ?? { reason, count: 0, bytes: 0, examples: [] };
      cur.count += 'count' in x || 'files' in x ? num(x.count, x.files) : 1;
      cur.bytes = (cur.bytes ?? 0) + num(x.bytes, x.size);
      const p = str(x.path, x.original_vpath, x.vpath, x.export_rel_path);
      if (p && (cur.examples!.length < 5)) cur.examples!.push(p);
      for (const e of (Array.isArray(x.examples) ? x.examples : []) as unknown[]) if (typeof e === 'string' && cur.examples!.length < 5) cur.examples!.push(e);
      agg.set(reason, cur);
    }
    return [...agg.values()].sort((a, b) => b.count - a.count);
  }
  if (isObj(v)) return Object.entries(v).map(([reason, x]) => (typeof x === 'number' ? { reason, count: x } : { reason, count: num((x as Obj)?.count, (x as Obj)?.files), bytes: num((x as Obj)?.bytes) })).sort((a, b) => b.count - a.count);
  return [];
}

function normSample(v: unknown): DxSample[] {
  if (!Array.isArray(v)) return [];
  return v.map((x) => (typeof x === 'string' ? { path: x } : isObj(x) ? {
    path: str(x.export_rel_path, x.path, x.rel_path, x.dest) ?? '',
    status: str(x.status) ?? undefined, original: str(x.original_vpath, x.vpath) ?? undefined, reason: str(x.reason) ?? undefined,
  } : { path: String(x) })).filter((s) => s.path).slice(0, 20);
}

export function normPlan(v: unknown): DxPlan {
  const o: Obj = isObj(v) ? v : {};
  const totals: Obj = isObj(o.totals) ? o.totals : {};
  const counts = normCounts(o.counts ?? o.by_category ?? o.categories);
  const skipped = normSkipped(o.skipped ?? o.skipped_reasons);
  const fs: Obj = isObj(o.free_space) ? o.free_space : { free: o.free_space };
  const byStatus: Obj = isObj(o.by_status) ? o.by_status : {};
  const exportRows = counts.filter((c) => c.status === 'export');
  const warnings = (Array.isArray(o.warnings) ? o.warnings : []).map((w) => (typeof w === 'string' ? w : isObj(w) ? str(w.message, w.text, w.detail) ?? JSON.stringify(w) : String(w)));
  const tables = (Array.isArray(o.app_data_tables) ? o.app_data_tables : Array.isArray(o.app_data) ? o.app_data : []) as unknown[];
  return {
    files: num(o.files, totals.files, exportRows.reduce((s, c) => s + c.files, 0)),
    bytes: num(o.bytes, totals.bytes, exportRows.reduce((s, c) => s + c.bytes, 0)),
    manifest_only: num(o.manifest_only, totals.manifest_only, byStatus.manifest_only, counts.filter((c) => c.status === 'manifest_only').reduce((s, c) => s + c.files, 0)),
    skipped_total: num(o.skipped_total, totals.skipped, byStatus.skip, byStatus.skipped, skipped.reduce((s, x) => s + x.count, 0)),
    counts,
    // DX-1: app_data [{kind: 'app_data'|'db_records', path, records}]
    app_data_tables: tables.filter(isObj).map((t) => ({ app: str(t.app, t.application, t.path) ?? '', table: str(t.table, t.name, t.kind === 'db_records' ? 'deleted records' : t.kind === 'app_data' ? '' : t.kind) ?? '', rows: num(t.rows, t.count, t.records) })),
    skipped,
    free_space_ok: typeof o.free_space_ok === 'boolean' ? o.free_space_ok : typeof fs.ok === 'boolean' ? fs.ok : null,
    free_bytes: numOrNull(o.free_bytes, fs.free, fs.free_bytes),
    required_bytes: numOrNull(o.required_bytes, fs.required, fs.required_bytes, typeof o.bytes === 'number' ? o.bytes + 64 * 1048576 : null),
    warnings,
    sample: normSample(o.sample ?? o.sample_paths ?? o.samples),
    raw: o,
  };
}

export function normJob(v: unknown): DxJob {
  const o: Obj = isObj(v) ? v : {};
  const p: Obj = isObj(o.progress) ? o.progress : {};
  const r: Obj = isObj(o.result) ? o.result : {};
  const h: Obj = isObj(o.history) ? o.history : {};
  const g = (k: string) => p[k] ?? o[k] ?? r[k];
  const done = (str(o.status) ?? '') === 'done';
  const root = str(g('dest'), r.export_root, h.export_root, g('output_dir'), g('output_path'));
  const failed = (Array.isArray(g('failed_files')) ? g('failed_files') : Array.isArray(g('errors')) ? g('errors') : []) as unknown[];
  return {
    id: (o.id ?? o.job_id ?? '') as number | string,
    status: str(o.status, p.status) ?? 'running',
    phase: str(g('phase')),
    files_done: num(g('files_done'), g('done_files'), g('done')),
    files_total: num(g('files_total'), g('total_files'), g('total')),
    bytes_done: num(g('bytes_done'), g('done_bytes')),
    bytes_total: num(g('bytes_total'), g('total_bytes')),
    rate_bps: numOrNull(g('rate_bps'), g('bytes_per_s'), g('rate')),
    eta_s: numOrNull(g('eta_s'), g('eta_seconds'), g('eta')),
    current: str(g('current'), g('current_file'), g('current_path')),
    message: str(o.message, p.message),
    error: str(o.error, r.error, o.status === 'failed' ? o.message : null),
    resumable: o.resumable === true || r.resumable === true || ((o.status === 'failed' || o.status === 'cancelled') && o.resumable !== false),
    dest: root,
    // DX-1 writes manifest.csv / .xlsx / .json and export_summary.pdf at the export root
    manifest: str(g('manifest'), g('manifest_csv'), g('manifest_path')) ?? (done && root && (r.manifest_sha256 || h.manifest_sha256) ? 'manifest.csv' : null),
    manifest_sha256: str(g('manifest_sha256'), h.manifest_sha256),
    summary_pdf: str(typeof g('summary_pdf') === 'string' ? g('summary_pdf') : null, g('summary_path')) ?? (done && root && r.summary_pdf_sha256 ? 'export_summary.pdf' : null),
    title: str(h.title, isObj(o.params) && isObj(o.params.request) ? o.params.request.title : null),
    encrypted: h.encrypted === true || h.encrypted === 1,
    started_at: str(o.started_at),
    failed_count: num(g('failed'), h.failed),
    counts: normCounts(g('counts') ?? h.counts),
    skipped: normSkipped(g('skipped')),
    failed_files: failed.map((f) => (typeof f === 'string' ? { path: f, reason: '' } : isObj(f) ? { path: str(f.path, f.export_rel_path, f.original_vpath) ?? '', reason: str(f.reason, f.error) ?? '' } : null)).filter((f): f is { path: string; reason: string } => !!f),
    exported: num(g('exported'), g('files_written'), h.files, g('files_exported'), g('files_done')),
    manifest_only: num(g('manifest_only'), h.manifest_only),
    skipped_total: num(g('skipped_total'), g('skipped_count'), h.skipped),
    verified: numOrNull(g('verified'), g('hash_verified')),
    mismatched: numOrNull(g('mismatched'), g('hash_mismatch'), h.mismatches),
    raw: o,
  };
}

export function normHistory(v: unknown): DxHistory[] {
  const list = Array.isArray(v) ? v : isObj(v) && Array.isArray(v.items) ? v.items : isObj(v) && Array.isArray(v.exports) ? v.exports : [];
  return (list as unknown[]).filter(isObj).map((o) => {
    const c = isObj(o.counts) ? o.counts : {};
    const counts: Record<string, number> = {};
    for (const [k, x] of Object.entries(c)) if (typeof x === 'number') counts[k] = x;
    return {
      id: (o.id ?? o.job_id ?? '') as number | string,
      title: str(o.title) ?? 'Untitled export',
      mode: str(o.mode) ?? '',
      dest: str(o.export_root, o.dest, o.output_dir) ?? '',
      status: str(o.status) ?? 'done',
      files: num(o.files, counts.exported, counts.files),
      bytes: num(o.bytes, counts.bytes),
      counts,
      manifest_sha256: str(o.manifest_sha256),
      by: str(o.by, o.by_user, o.examiner, o.actor),
      at: str(o.at, o.finished_at, o.started_at, o.created_at),
      job_id: (o.job_id ?? null) as number | string | null,
      raw: o,
    };
  });
}

// ---------------------------------------------------------------------------------------------- client
const base = (cid: string) => `${cpath(cid)}/data-export`;

export const dxApi = {
  plan: async (cid: string, b: DxRequest) => normPlan(await req<unknown>('POST', `${base(cid)}/plan`, b)),
  start: (cid: string, b: DxRequest) => req<{ job_id: number | string }>('POST', `${base(cid)}/start`, b),
  job: async (cid: string, id: number | string) => normJob(await req<unknown>('GET', `${base(cid)}/jobs/${encodeURIComponent(String(id))}`)),
  cancel: (cid: string, id: number | string) => req<unknown>('POST', `${base(cid)}/jobs/${encodeURIComponent(String(id))}/cancel`, {}),
  resume: (cid: string, id: number | string, password?: string) => req<{ job_id?: number | string }>('POST', `${base(cid)}/jobs/${encodeURIComponent(String(id))}/resume`, password ? { password } : {}),
  history: async (cid: string) => normHistory(await req<unknown>('GET', `${base(cid)}/history`)),
};

// ---------------------------------------------------------------------------------------------- entry points
/** Route of the wizard with a preset scope (Analyse, Evidence, Key evidence, Tags). `label` describes the scope. */
export function dataExportHref(cid: string, scope?: DxScope, label?: string): string {
  const q = new URLSearchParams();
  if (scope) q.set('scope', JSON.stringify(scope));
  if (label) q.set('label', label);
  const s = q.toString();
  return `/cases/${encodeURIComponent(cid)}/data-export${s ? `?${s}` : ''}`;
}

/** Search request without paging / facets — what the export plans against. */
export function searchScope(s: SearchRequest): DxScope {
  const r = s as SearchRequest & { fuzzy?: boolean };
  return { search: { q: r.q, filters: r.filters, ...(r.include_dirs ? { include_dirs: r.include_dirs } : {}), ...(r.fuzzy ? { fuzzy: true } : {}) } as SearchRequest };
}

export function parseScope(raw: string | null): DxScope | null {
  if (!raw) return null;
  try {
    const v = JSON.parse(raw) as unknown;
    if (!isObj(v)) return null;
    if (v.all === true) return { all: true };
    if (v.key_evidence === true) return { key_evidence: true };
    for (const k of ['evidence_ids', 'item_ids', 'tag_ids'] as const) {
      if (Array.isArray(v[k])) return { [k]: (v[k] as unknown[]).map(Number).filter(Number.isFinite) } as DxScope;
    }
    if (Array.isArray(v.vpath_prefixes)) return { vpath_prefixes: (v.vpath_prefixes as unknown[]).map(String) };
    if (isObj(v.search)) return { search: v.search as unknown as SearchRequest };
  } catch { /* ignore */ }
  return null;
}

export const MODE_LABEL: Record<DxMode, string> = {
  tree: 'Full file & folder structure', category: 'By category', deleted: 'Deleted data by category', carved: 'Carved data by category',
};
