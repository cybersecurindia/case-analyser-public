// API client + types for custom artifacts (analyser/features/custom_artifacts.py, docs/CUSTOM_ARTIFACTS.md).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export type Kind = 'sqlite' | 'regex' | 'json' | 'csv' | 'xml' | 'python';
export type FieldType = 'text' | 'int' | 'float' | 'bool' | 'timestamp' | 'hex';
export type Scope = 'case' | 'library';

export interface FieldDef { name: string; source: string; type: FieldType; preset?: string; tz?: string; format?: string; entity?: string; label?: string }
export interface CommsDef {
  channel?: string; sender?: string; recipient?: string; party?: string; direction_field?: string; outgoing?: string[];
  chat?: string; text?: string; owner?: string; conversation?: boolean;
}
export interface OutputDef {
  name: string; artifact_type: string; category: string; fields: FieldDef[]; title?: string; ts_field?: string; comms?: CommsDef;
  max_records?: number;
  sql?: string; timeout?: number;                                  // sqlite
  pattern?: string; mode?: 'line' | 'multiline'; flags?: string; encoding?: string;   // regex
  records?: string; jsonl?: boolean;                               // json
  delimiter?: string; header?: boolean; skip_rows?: number;        // csv
  xpath?: string;                                                  // xml
}
export interface MatchDef {
  name?: string[]; path?: string[]; mime?: string[]; content?: string; max_size_mb?: number;
  tables?: string[]; columns?: Record<string, string[]>; keys?: string[]; root?: string; headers?: string[];
}
export interface Definition {
  schema?: string; id: string; name: string; version?: number; author?: string; created?: string; modified?: string;
  description?: string; enabled?: boolean; example?: boolean; kind: Kind; match: MatchDef; outputs: OutputDef[];
  code?: string; code_sha256?: string; sha256?: string; scope?: Scope; plugin_ack?: { by?: string; at?: string; code_sha256?: string };
}
export interface LastRun { version: number; sha256: string; trigger: string; at: string | null; items_scanned: number; items_matched: number; artifacts: number; record_errors: number }
export type DefSummary = Definition & {
  key: string; artifacts: number; items: number; last_run: LastRun | null; stale: boolean; artifact_types: string[];
  plugin_ready: boolean | null; invalid?: string;
};
export interface RunRow { id: number; key: string; version: number; sha256: string; trigger: string; actor: string | null; job_id: number | null; finished_at: string | null; items_scanned: number; items_matched: number; artifacts: number; record_errors: number; removed: number }
export interface ListResponse { case: DefSummary[]; library: DefSummary[]; runs: RunRow[]; job: { id: number; status: string; done: number; total: number; message: string | null } | null }
export interface Issue { path: string; message: string }
export interface Meta {
  kinds: { id: Kind; label: string }[]; field_types: FieldType[]; presets: { id: string; label: string }[]; categories: string[];
  entity_types: string[]; channels: string[]; plugin_ack_text: string; templates: Record<Kind, Definition>; library_dir: string; schema: string;
}
export interface TestRecord {
  n: number; locator: string; values: Record<string, unknown>; raw: Record<string, unknown>; ts: string | null; ts_basis: string | null;
  title: string; errors: string[]; entities: [string, string, string][];
  comm: { channel: string; sender: string; recipient: string; direction: string; chat: string; text: string | null } | null;
}
export interface TestOutput {
  name: string; artifact_type: string; category: string; fields: { name: string; type: string }[]; total: number; truncated: boolean;
  error_count: number; errors: { record: number | null; message: string }[]; records: TestRecord[]; conversation: boolean;
}
export interface TestResult {
  matched: boolean; reasons: string[]; errors: string[]; outputs: TestOutput[]; seconds?: number; timeout?: boolean;
  item?: { item_id: number; name: string; vpath: string; sha256: string };
  sample?: { sample_name: string; sample_sha256: string; sample_size: number; stored: boolean };
  definition?: { id: string; version: number; sha256: string };
  sample_artifact?: { type: string; category: string; ts: number | null; title: string; data: Record<string, unknown>; locator: string } | null;
}
export interface Candidate { item_id: number; name: string; vpath: string; size: number; mime: string; category: string; matches_rules: boolean }

/** Error carrying the server's validation issues (422 {detail: {message, errors}}). */
export class CaError extends ApiError {
  issues: Issue[];
  constructor(status: number, message: string, issues: Issue[] = []) { super(status, message); this.issues = issues; }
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
    let issues: Issue[] = [];
    try {
      const j = await res.json();
      const d = j?.detail;
      if (typeof d === 'string') msg = d;
      else if (d && typeof d === 'object') { msg = d.message || JSON.stringify(d); issues = d.errors || []; }
    } catch { /* not json */ }
    throw new CaError(res.status, msg, issues);
  }
  return (await res.json()) as T;
}

const c = (cid: string) => `/cases/${encodeURIComponent(cid)}/custom-artifacts`;

export const caApi = {
  meta: (signal?: AbortSignal) => call<Meta>('GET', '/custom-artifacts/meta', undefined, signal),
  list: (cid: string, signal?: AbortSignal) => call<ListResponse>('GET', c(cid), undefined, signal),
  validate: (cid: string, definition: Definition, signal?: AbortSignal) =>
    call<{ definition: Definition; errors: Issue[]; warnings: Issue[]; valid: boolean }>('POST', `${c(cid)}/validate`, { definition }, signal),
  save: (cid: string, definition: Definition, scope: Scope) =>
    call<{ definition: Definition; warnings: Issue[] }>('POST', c(cid), { definition, scope }),
  enable: (cid: string, scope: Scope, id: string, enabled: boolean, ack?: string) =>
    call<Definition>('POST', `${c(cid)}/${scope}/${encodeURIComponent(id)}/enable`, { enabled, ack }),
  remove: (cid: string, scope: Scope, id: string) => call<{ deleted: string }>('DELETE', `${c(cid)}/${scope}/${encodeURIComponent(id)}`),
  clear: (cid: string, scope: Scope, id: string) => call<{ removed: number }>('POST', `${c(cid)}/${scope}/${encodeURIComponent(id)}/clear`),
  candidates: (cid: string, definition: Definition, q?: string, signal?: AbortSignal) =>
    call<{ items: Candidate[] }>('POST', `${c(cid)}/candidates`, { definition, q, limit: 50 }, signal),
  test: (cid: string, definition: Definition, itemId: number, confirmPlugin: boolean) =>
    call<TestResult>('POST', `${c(cid)}/test`, { definition, item_id: itemId, confirm_plugin: confirmPlugin, preview: 200 }),
  testUpload: (cid: string, definition: Definition, file: File, confirmPlugin: boolean) => {
    const f = new FormData();
    f.set('definition', JSON.stringify(definition));
    f.set('file', file);
    f.set('confirm_plugin', confirmPlugin ? 'true' : 'false');
    f.set('preview', '200');
    return call<TestResult>('POST', `${c(cid)}/test-upload`, undefined, undefined, f);
  },
  run: (cid: string, keys: string[]) => call<{ job_id: number }>('POST', `${c(cid)}/run`, { definition_ids: keys }),
  exportUrl: (cid: string, keys: string[]) => `${API_BASE}${c(cid)}/export?ids=${encodeURIComponent(keys.join(','))}`,
  exportText: async (cid: string, keys: string[]) => {
    const r = await fetch(`${API_BASE}${c(cid)}/export?ids=${encodeURIComponent(keys.join(','))}`, { headers: headers(false) });
    if (!r.ok) throw new ApiError(r.status, `${r.status} ${r.statusText}`);
    return r.text();
  },
  import: (cid: string, text: string, scope: Scope, overwrite: boolean) =>
    call<{ imported: { id: string; version: number; sha256: string; integrity: string }[]; errors: { id?: string; message: string }[] }>(
      'POST', `${c(cid)}/import`, { text, scope, overwrite }),
  job: (cid: string, id: number, signal?: AbortSignal) =>
    call<{ id: number; status: string; done: number; total: number; message: string | null }>('GET', `/cases/${encodeURIComponent(cid)}/jobs/${id}`, undefined, signal),
};

export const exportTo = (cid: string, ids: string[], dst: string) =>
  call<{ path: string; bytes: number }>('POST', `${c(cid)}/export-to`, { ids, dst });
