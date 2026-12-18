// API client + types for examiner plugins (analyser/features/plugins.py, docs/plugins/README.md).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export type Kind = 'parser' | 'enricher' | 'report' | 'action';
export type Scope = 'global' | 'case';

export interface PluginFile { path: string; size: number; sha256: string }
export interface LastRun { status: string; trigger: string; at: string | null; version: string; sha256: string }
export interface Plugin {
  key: string; scope: Scope; id: string; name: string; version: string; kind: Kind; author: string; description: string;
  sha256: string | null; valid: boolean; error: string | null; tampered: boolean; warnings?: string[];
  permissions: string[]; permission_text: string[]; api_version: string;
  match?: { ext?: string[]; mime?: string[]; name?: string[]; path?: string[]; magic?: { offset: number; hex: string }[]; max_size_mb?: number } | null;
  settings: Record<string, string | number | boolean | null>; limits?: { timeout_s: number; memory_mb: number };
  run_on_ingest?: boolean; label?: string | null; installed_at?: string | null; installed_by?: string | null; source_name?: string | null;
  files: PluginFile[];
  // per case
  case_enabled?: boolean; stale?: boolean; runnable?: boolean; reason?: string | null;
  case_settings?: Record<string, unknown>; params?: Record<string, unknown>; enabled_by?: string | null; enabled_at?: string | null;
  enabled_sha256?: string | null; artifacts?: number; tags?: number; last_run?: LastRun;
}
export interface RunRow {
  id: number; key: string; plugin_id: string; version: string; sha256: string; kind: Kind; trigger: string; actor: string | null;
  job_id: number | null; started_at: string | null; finished_at: string | null; status: string; items_scanned: number;
  items_matched: number; artifacts: number; tags: number; errors: number; timeouts: number; crashes: number;
  errors_sample?: { item_id: number | null; status: string; error: string; traceback?: string | null }[];
  params?: Record<string, unknown>; limits?: Record<string, unknown>; summary?: unknown; message?: string | null; log?: string[];
}
export interface CaseList {
  api_version: string; warning: string; ack_text: string; permissions: Record<string, string>; global_dir: string; case_dir: string;
  plugins: Plugin[]; runs: RunRow[]; job: { id: number; status: string; done: number; total: number; message: string | null } | null;
}
export interface Inspection {
  manifest: Plugin & { permissions: string[] }; errors: string[]; warnings: string[]; sha256: string; files: PluginFile[]; permission_text: string[];
}
export type Block =
  | { t: 'p'; text: string; style?: string } | { t: 'subhead'; text: string } | { t: 'heading'; text: string }
  | { t: 'note'; text: string; tone?: 'info' | 'warn' } | { t: 'kv'; rows: { k: string; v: string }[] }
  | { t: 'stats'; items: [string, string][] } | { t: 'list'; items: string[] }
  | { t: 'table'; columns: { label: string; mono?: boolean; align?: string | null }[]; rows: string[][]; empty?: string };
export interface Section { title: string; summary?: string | null; blocks: Block[] }
export interface ReportResult { run: RunRow & { run_id: number }; section: Section; file?: { name: string; sha256: string; bytes: number; format: string; url: string } }
export interface ActionDef { key: string; label: string; name: string; version: string; permissions: string[] }
export interface ActionResult { key: string; status: string; run_id: number; counts: Record<string, number>; message: string | null; section: Section | null; errors_sample?: RunRow['errors_sample'] }

export class PluginError extends ApiError {
  errors: string[];
  constructor(status: number, message: string, errors: string[] = []) { super(status, message); this.errors = errors; }
}

function headers(json = true): Record<string, string> {
  const h: Record<string, string> = { Accept: 'application/json' };
  if (json) h['Content-Type'] = 'application/json';
  const ex = getExaminer();
  if (ex) h['X-Examiner'] = ex;
  return h;
}

async function call<T>(method: string, path: string, body?: unknown, signal?: AbortSignal, form?: FormData): Promise<T> {
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers: headers(!form), body: form ?? (body === undefined ? undefined : JSON.stringify(body)), signal });
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    let errors: string[] = [];
    try {
      const j = await res.json();
      const d = j?.detail;
      if (typeof d === 'string') msg = d;
      else if (d && typeof d === 'object') { msg = d.message || JSON.stringify(d); errors = d.errors || []; }
    } catch { /* not json */ }
    throw new PluginError(res.status, msg, errors);
  }
  return (await res.json()) as T;
}

const c = (cid: string) => `/cases/${encodeURIComponent(cid)}/plugins`;
const one = (cid: string, key: string) => { const [scope, id] = key.split(':'); return `${c(cid)}/${scope}/${encodeURIComponent(id)}`; };

export const plgApi = {
  list: (cid: string, signal?: AbortSignal) => call<CaseList>('GET', c(cid), undefined, signal),
  runs: (cid: string, key?: string, limit = 50, signal?: AbortSignal) =>
    call<RunRow[]>('GET', `${c(cid)}/runs?limit=${limit}${key ? `&key=${encodeURIComponent(key)}` : ''}`, undefined, signal),
  actions: (cid: string, signal?: AbortSignal) => call<ActionDef[]>('GET', `${c(cid)}/actions`, undefined, signal),
  inspectPath: (path: string) => call<Inspection>('POST', '/plugins/inspect', { path }),
  inspectUpload: (file: File) => { const f = new FormData(); f.set('file', file); return call<Inspection>('POST', '/plugins/inspect-upload', undefined, undefined, f); },
  installPath: (cid: string, scope: Scope, path: string, expect: string) =>
    call<Plugin>('POST', scope === 'global' ? '/plugins/install' : `${c(cid)}/install`, { path, expect_sha256: expect }),
  installUpload: (cid: string, scope: Scope, file: File, expect: string) => {
    const f = new FormData();
    f.set('file', file);
    f.set('expect_sha256', expect);
    return call<Plugin>('POST', scope === 'global' ? '/plugins/upload' : `${c(cid)}/upload`, undefined, undefined, f);
  },
  uninstall: (cid: string, key: string) => {
    const [scope, id] = key.split(':');
    return call<{ uninstalled: string }>('DELETE', scope === 'global' ? `/plugins/${encodeURIComponent(id)}` : `${c(cid)}/case/${encodeURIComponent(id)}`);
  },
  enable: (cid: string, p: Plugin, enabled: boolean, settings?: Record<string, unknown>) =>
    call<Plugin>('POST', `${one(cid, p.key)}/enable`, { enabled, ack_sha256: p.sha256, ack_permissions: p.permissions, ack_code: enabled, ...(settings ? { settings } : {}) }),
  settings: (cid: string, key: string, settings: Record<string, unknown>) => call<Plugin>('POST', `${one(cid, key)}/settings`, { settings }),
  clear: (cid: string, key: string) => call<{ removed: number }>('POST', `${one(cid, key)}/clear`),
  run: (cid: string, keys: string[]) => call<{ job_id: number }>('POST', `${c(cid)}/run`, { keys }),
  report: (cid: string, key: string, format: 'json' | 'html' | 'pdf' | 'docx') => call<ReportResult>('POST', `${one(cid, key)}/report`, { format }),
  action: (cid: string, key: string, itemIds: number[]) => call<ActionResult>('POST', `${one(cid, key)}/action`, { item_ids: itemIds }),
  job: (cid: string, id: number, signal?: AbortSignal) =>
    call<{ id: number; status: string; done: number; total: number; message: string | null }>('GET', `/cases/${encodeURIComponent(cid)}/jobs/${id}`, undefined, signal),
  fileUrl: (url: string) => API_BASE + url.replace(/^\/api/, ''),
};
