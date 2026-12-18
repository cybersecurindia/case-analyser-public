// API client + types for threat / IOC analysis (analyser/features/threat.py). Library routes under /api/threat
// (workstation store threat.db); case routes under /api/cases/{c}/threat.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

type QV = string | number | boolean | null | undefined;

function qs(params?: Record<string, QV>): string {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : '';
}

async function req<T>(method: string, path: string, body?: unknown, q?: Record<string, QV>): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path + qs(q), { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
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

const enc = encodeURIComponent;
const c = (cid: string) => `/cases/${enc(cid)}/threat`;

export type ScanKind = 'yara' | 'sigma' | 'ioc' | 'entropy';
export type RuleKind = 'yara' | 'sigma';
export type Severity = 'critical' | 'high' | 'medium' | 'low' | 'informational';

export interface Engine { available: boolean; version: string | null; licence?: string }
export interface ThreatSettings { auto_yara: boolean; auto_sigma: boolean; auto_ioc: boolean; auto_entropy: boolean; yara_max_mb: number; entropy_threshold: number }
export interface ThreatStatus {
  engines: { yara: Engine; sigma: Engine; evtx: Engine; pefile: Engine };
  settings: ThreatSettings;
  counts: { yara: number; sigma: number; ioc_lists: number; indicators: number };
  ioc_types: Record<string, string>;
  note: string;
  store: string;
}
export interface Problem { file: string | null; title?: string | null; error: string }
export interface RuleSet {
  uid: string; kind: RuleKind; name: string; description: string | null; enabled: boolean; current_version: number | null;
  auto_tag: string | null; created_at: string | null; created_by: string | null; updated_at: string | null; updated_by: string | null;
  sha256?: string; rule_count?: number; problems?: number; files?: number; engine?: string; imported_at?: string | null;
  imported_by?: string | null; origin?: string;
}
export interface RuleSetVersion { version: number; sha256: string; rule_count: number; problems: number; imported_at: string | null; imported_by: string | null; origin: string | null; engine: string | null }
export interface RuleInfo { title: string; id?: string | null; level?: string | null; attack?: string[]; source?: string; logsource?: Record<string, string> }
export interface RuleSetDetail extends RuleSet { versions: RuleSetVersion[]; version?: number; rules?: RuleInfo[]; problem_list?: Problem[]; file_hashes?: Record<string, string> }
export interface Validation { kind: RuleKind; rule_count: number; rules: RuleInfo[]; problems: Problem[]; engine: string | null; sha256: string; files: number }
export interface ImportRes { version: number; unchanged: boolean; rule_count: number; problems: Problem[]; sha256: string }

export interface IocList {
  uid: string; name: string; description: string | null; source: string | null; enabled: boolean; auto_tag: string | null;
  created_at: string | null; created_by: string | null; updated_at: string | null; updated_by: string | null;
  indicators?: number; by_type?: Record<string, number>;
}
export interface IocImportRes { format: string; added: number; duplicates: number; invalid: number; origin: string; sha256: string; invalid_rows: { row: number | string | null; value: string; error: string }[]; skipped_patterns?: number }
export interface Indicator { id: number; type: string; value: string; display: string | null; context: string | null; ref: string | null; labels: string[]; added_at: string | null }
export interface IndicatorPage { total: number; page: number; page_size: number; indicators: Indicator[]; imports: { at: string | null; actor: string | null; format: string; origin: string; sha256: string; added: number; duplicates: number; invalid: number }[] }

export interface Hit {
  id: number; run_id: number; kind: ScanKind; source_uid: string; source_name: string | null; source_version: number | null; source_sha256: string | null;
  rule: string; rule_ref: string | null; severity: Severity | null; where_found: string | null; matched: string | null;
  item_id: number | null; artifact_id: number | null; items: number; tags: string[]; ts: string | null; at: string | null;
  attack?: string[]; item_name?: string | null; item_vpath?: string | null; detail?: Record<string, unknown>;
}
export interface HitDetail extends Hit {
  detail: Record<string, unknown>;
  item_list: { item_id: number; artifact_id: number | null; name: string | null; vpath: string | null }[];
  run?: { id: number; started_at: string | null; actor: string | null; trigger: string | null; engine: Record<string, unknown>; params: Record<string, unknown> };
  note: string;
}
export interface Facets { kind: Record<string, number>; severity: Record<string, number>; sources: { kind: ScanKind; uid: string; name: string; hits: number; items: number }[] }
export interface HitPage { total: number; page: number; page_size: number; hits: Hit[]; facets: Facets; note: string }
export interface Summary extends Facets { hits: number; items: number }
export interface Run {
  id: number; kind: ScanKind; trigger: string | null; actor: string | null; started_at: string | null; finished_at: string | null; status: string;
  params: Record<string, unknown>; sources: { uid: string; name: string; version: number | null; sha256: string | null; rule_count: number | null }[];
  engine: Record<string, unknown>; stats: Record<string, unknown>; job_id: number | null;
}
export interface PeFacts {
  pe: boolean; machine?: string; compile_time?: number | null; compile_time_iso?: string | null; compile_time_note?: string; dll?: boolean; subsystem?: string | number;
  dotnet?: boolean; signature_present?: boolean; signature_note?: string; imphash?: string | null; imphash_engine?: string | null;
  packed_hint?: boolean; sections?: { name: string; virtual_size: number; raw_size: number; entropy: number | null }[]; error?: string;
}
export interface ItemSection {
  item_id: number; hits: (Hit & { detail: Record<string, unknown> })[]; note: string;
  entropy: { entropy: number; scanned: number; sampled: boolean; flagged: boolean; reason: string | null; pe: PeFacts | null; at: string | null; run_id: number } | null;
}
export interface RunBody { kind: ScanKind; sources?: string[]; scope?: { categories?: string[]; tag?: string; item_ids?: number[]; exts?: string[] }; auto_tag?: boolean; max_mb?: number; threshold?: number; min_size?: number; tag?: string }

export const threatApi = {
  status: () => req<ThreatStatus>('GET', '/threat/status'),
  saveSettings: (b: Partial<ThreatSettings>) => req<ThreatSettings>('PUT', '/threat/settings', b),
  rulesets: (kind?: RuleKind) => req<RuleSet[]>('GET', '/threat/rulesets', undefined, { kind }),
  ruleset: (uid: string, version?: number) => req<RuleSetDetail>('GET', `/threat/rulesets/${enc(uid)}`, undefined, { version }),
  rulesetFiles: (uid: string, version?: number) => req<{ uid: string; version: number; sha256: string; files: Record<string, string> }>('GET', `/threat/rulesets/${enc(uid)}/files`, undefined, { version }),
  validate: (b: { kind: RuleKind; files?: Record<string, string>; path?: string }) => req<Validation>('POST', '/threat/rulesets/validate', b),
  createRuleset: (b: { kind: RuleKind; name?: string; description?: string; auto_tag?: string | null; files?: Record<string, string>; path?: string }) =>
    req<RuleSet & { import: ImportRes }>('POST', '/threat/rulesets', b),
  importRuleset: (uid: string, b: { files?: Record<string, string>; path?: string }) => req<RuleSet & { import: ImportRes }>('POST', `/threat/rulesets/${enc(uid)}/import`, b),
  updateRuleset: (uid: string, b: Partial<{ name: string; description: string | null; enabled: boolean; auto_tag: string | null; current_version: number }>) =>
    req<RuleSet>('PUT', `/threat/rulesets/${enc(uid)}`, b),
  deleteRuleset: (uid: string) => req<{ deleted: string }>('DELETE', `/threat/rulesets/${enc(uid)}`),
  iocLists: () => req<IocList[]>('GET', '/threat/ioc-lists'),
  createIocList: (b: { name: string; description?: string; source?: string; auto_tag?: string | null; text?: string; filename?: string; path?: string; format?: string }) =>
    req<IocList & { import?: IocImportRes }>('POST', '/threat/ioc-lists', b),
  updateIocList: (uid: string, b: Partial<{ name: string; description: string | null; source: string | null; enabled: boolean; auto_tag: string | null }>) =>
    req<IocList>('PUT', `/threat/ioc-lists/${enc(uid)}`, b),
  deleteIocList: (uid: string) => req<{ deleted: string }>('DELETE', `/threat/ioc-lists/${enc(uid)}`),
  importIoc: (uid: string, b: { text?: string; filename?: string; path?: string; format?: string }) => req<IocImportRes>('POST', `/threat/ioc-lists/${enc(uid)}/import`, b),
  indicators: (uid: string, p: { q?: string; type?: string; page?: number; page_size?: number }) => req<IndicatorPage>('GET', `/threat/ioc-lists/${enc(uid)}/indicators`, undefined, p),
  deleteIndicator: (uid: string, id: number) => req<{ deleted: number }>('DELETE', `/threat/ioc-lists/${enc(uid)}/indicators/${id}`),
  toWatchlist: (uid: string, watchlist_uid: string) => req<{ added: number; duplicates: number; invalid_count: number }>('POST', `/threat/ioc-lists/${enc(uid)}/to-watchlist`, { watchlist_uid }),
  run: (cid: string, b: RunBody) => req<{ job_id: number }>('POST', `${c(cid)}/run`, b),
  runs: (cid: string) => req<Run[]>('GET', `${c(cid)}/runs`),
  summary: (cid: string) => req<Summary>('GET', `${c(cid)}/summary`),
  hits: (cid: string, p: { kind?: string; source_uid?: string; severity?: string; q?: string; item_id?: number; page?: number; page_size?: number }) =>
    req<HitPage>('GET', `${c(cid)}/hits`, undefined, p),
  hit: (cid: string, id: number) => req<HitDetail>('GET', `${c(cid)}/hits/${id}`),
  item: (cid: string, iid: number) => req<ItemSection>('GET', `${c(cid)}/items/${iid}`),
  xlsxUrl: (cid: string, p: Record<string, QV>) => `${API_BASE}${c(cid)}/hits.xlsx${qs(p)}`,
};

/** Read files chosen in a file input (multiple / folder) as {relative name: text}; rule files only. */
export async function readRuleFiles(list: FileList | null, kind: RuleKind): Promise<Record<string, string>> {
  const out: Record<string, string> = {};
  if (!list) return out;
  const re = kind === 'yara' ? /\.(yar|yara|rule|rules)$/i : /\.(ya?ml)$/i;
  for (const f of Array.from(list)) {
    const name = (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name;
    if (!re.test(name) || f.size > 5 * 1024 * 1024) continue;
    out[name] = await f.text();
  }
  return out;
}

export const KIND_LABEL: Record<ScanKind, string> = { yara: 'YARA', sigma: 'Sigma', ioc: 'IOC', entropy: 'Entropy / PE' };
export const SEV_TONE: Record<string, 'alert' | 'warn' | 'info' | 'neutral' | 'lavender'> = {
  critical: 'alert', high: 'alert', medium: 'warn', low: 'info', informational: 'neutral', none: 'neutral',
};
