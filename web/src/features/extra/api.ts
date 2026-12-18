// API client + types for the "extra" feature bundle (docs/FEATURES_B1.md §3–§7): chat conversations, e-mail
// threads, hash sets, automation, search-term report, locations. Mirrors src/api/client.ts (same base path,
// examiner header and error type) without editing it.
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import type { ItemSummary, Job, SearchRequest } from '../../api/types';

type QV = string | number | boolean | null | undefined;
type Query = Record<string, QV | QV[]>;

export function qs(params?: Query): string {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (Array.isArray(v)) { v.forEach((x) => { if (x !== undefined && x !== null && x !== '') u.append(k, String(x)); }); continue; }
    if (v === undefined || v === null || v === '') continue;
    u.set(k, String(v));
  }
  const s = u.toString();
  return s ? `?${s}` : '';
}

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
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('application/json')) return (await res.json()) as T;
  return (await res.text()) as unknown as T;
}

const get = <T,>(p: string, q?: Query, signal?: AbortSignal) => request<T>('GET', p + qs(q), undefined, signal);
const post = <T,>(p: string, b?: unknown) => request<T>('POST', p, b ?? {});
const put = <T,>(p: string, b?: unknown) => request<T>('PUT', p, b ?? {});
const del = <T,>(p: string) => request<T>('DELETE', p);
const c = (id: string) => `/cases/${encodeURIComponent(id)}`;

// ------------------------------------------------------------------------------------------- §5 conversations
export interface Conversation {
  key: string;
  chat: string;
  source_item_id: number;
  source_name: string;
  platform: string | null;
  participants: string[];
  message_count: number;
  first_ts: string | null;
  last_ts: string | null;
  custodian?: string | null;
  owner?: string | null;
  vpath?: string | null;
  hits?: number;
  /** Number of messages carrying an artifact tag (features/artifacttags). */
  tagged?: number;
}
export interface ConversationList { total: number; items: Conversation[]; page?: number; page_size?: number }

export interface ChatMessage {
  artifact_id: number;
  ts: string | null;
  sender: string | null;
  text: string | null;
  direction: 'in' | 'out' | 'system';
  attachments?: string[];
  hit?: boolean;
  locator: string | null;
  item_id?: number;
  /** Artifact-level tags on this message (features/artifacttags). */
  tags?: { id: number; name: string; color: string | null; note?: string | null }[];
}
export interface MessagesPage {
  total: number;
  owner?: string | null;
  items: ChatMessage[];
  /** optional extras (used when the server provides them) */
  has_more_before?: boolean;
  has_more_after?: boolean;
  owner_basis?: string | null;
  source_item_id?: number;
  source_name?: string;
  display_name?: string;
  platform?: string | null;
  vpath?: string | null;
  query_error?: string;
  offset?: number;
  hits?: number;
  conversation?: Conversation;
  page?: number;
  page_size?: number;
}
export interface MessagesQuery { around?: number; before?: number; after?: number; q?: string; page?: number; page_size?: number; tag?: string }

// ------------------------------------------------------------------------------------------------ §5 threads
export interface ThreadMessage {
  item_id: number;
  sent_at: string | null;
  from: string | null;
  from_name?: string | null;
  to: string[] | string | null;
  cc: string[] | string | null;
  subject: string | null;
  snippet: string | null;
  attachment_count: number;
  is_inclusive: boolean;
  in_reply_to_item?: number | null;
  depth: number;
  name?: string;
  custodian?: string | null;
}
export interface EmailThread { thread_id: number; subject: string | null; participants: string[]; items: ThreadMessage[] }

// ----------------------------------------------------------------------------------------------- §3 hash sets
export type HashCategory = 'known_bad' | 'known_good' | 'alert' | 'custom';
export const HASH_CATEGORIES: HashCategory[] = ['known_bad', 'alert', 'custom', 'known_good'];
export const HASH_CATEGORY_LABEL: Record<string, string> = { known_bad: 'Known bad', known_good: 'Known good', alert: 'Alert', custom: 'Custom' };

export interface HashSet {
  uid: string;
  name: string;
  category: HashCategory | string;
  description: string | null;
  source_file: string | null;
  source_sha256: string | null;
  imported_at: string | null;
  entry_count: number;
  format?: string | null;
  source_size?: number | null;
  imported_by?: string | null;
  tool_version?: string | null;
  stats?: Record<string, unknown> | null;
}
/** Library import job (string id, tracked by the library — not a case job). */
export interface LibraryJob {
  id: string;
  kind: string;
  status: string;
  phase: string | null;
  done: number;
  total: number;
  message: string | null;
  params?: Record<string, unknown> | null;
  result?: Record<string, unknown> | null;
  started_at: string | null;
  finished_at: string | null;
}
export interface HashHitRef { set_name: string; category: string; set_uid?: string; label?: string | null; algo?: string }
export type HashHitItem = ItemSummary & { hash_hits?: HashHitRef[] };
export interface HashHits {
  total: number;
  sets: { set_uid: string; set_name: string; category: string; items: number }[];
  items: HashHitItem[];
  page?: number;
  page_size?: number;
  matched_at?: string | null;
}

// ---------------------------------------------------------------------------------------------- §4 automation
export type RuleCondition =
  | { type: 'search'; request: SearchRequest }
  | { type: 'hash'; category: string }
  | { type: 'keyword_list'; list_id: number }
  | { type: 'entity_type'; entity_type: string | string[] };
export type RuleAction =
  | { type: 'tag'; tag_id: number | null; tag_name?: string }
  | { type: 'finding_folder'; folder_name: string; significance?: 'key' | 'supporting' | 'review' }
  | { type: 'alert'; level: 'info' | 'warn' | 'alert'; message: string };
export interface AutomationRule {
  id: number;
  name: string;
  enabled: boolean;
  condition: RuleCondition;
  action: RuleAction;
  created_at?: string | null;
  last_run?: string | null;
  last_count?: number | null;
  /** server-side plain-text description */
  summary?: string | null;
}
export interface AutomationRunResult {
  error?: string;
  // tag
  tag_id?: number; tag?: string; tag_created?: boolean; tagged?: number; already_tagged?: number;
  // finding_folder
  folder_id?: number; folder?: string; folder_created?: boolean; created?: number; skipped_existing?: number; not_created_limit?: number;
  // alert
  level?: string; message?: string;
}
export interface AutomationRun {
  id: number;
  rule_id: number | null;
  rule_name?: string | null;
  at: string | null;
  trigger: string;
  matched: number | null;
  detail?: { action?: string; result?: AutomationRunResult; condition?: RuleCondition; triggered_by?: string | null; sample_item_ids?: number[] } | null;
}
export type RuleInput = { name: string; enabled?: boolean; condition: RuleCondition; action: RuleAction };

// ---------------------------------------------------------------------------------------- §6 search-term report
export interface StrRow {
  term: string;
  display?: string;
  is_regex?: boolean;
  case_sensitive?: boolean;
  keyword_id?: number | null;
  items: number;
  hits: number;
  unique_items: number;
  items_with_family: number;
  by_custodian: { name: string; items: number }[];
  by_category: { category: string; items: number }[];
  error?: string | null;
}
export interface StrReport {
  generated_at?: string;
  tool?: { name: string; version: string };
  case?: { name: string; case_number?: string | null; examiner?: string | null };
  source?: { type: string; list_id?: number; name?: string; last_run?: string | null } & Record<string, unknown>;
  scope?: SearchRequest | null;
  scope_description?: string;
  items_in_scope?: number;
  terms: StrRow[];
  totals: { terms?: number; items_any: number; hits?: number; with_family: number; by_custodian?: { name: string; items: number }[]; by_category?: { category: string; items: number }[] };
  definitions?: { column: string; definition: string }[];
  notes?: unknown;
}
export interface StrRequest { list_id?: number; terms?: string[]; scope?: SearchRequest }

// ----------------------------------------------------------------------------------------------- §7 locations
export interface Place { name: string; admin?: string | null; country: string; country_code?: string | null; distance_km: number }
export interface LocationRow {
  artifact_id: number;
  item_id: number;
  item_name: string;
  vpath?: string;
  ts: string | null;
  lat: number;
  lon: number;
  alt?: number | null;
  source: 'exif' | 'video' | 'chat' | 'takeout' | 'mobile' | 'other' | string;
  basis?: string;
  locator?: string | null;
  device?: string | null;
  custodian: string | null;
  is_duplicate?: boolean;
  place: Place | null;
  maps_url: string;
  /** Google Takeout records (source 'takeout'): visit / trip / point, as recorded by Google. */
  evidence_id?: number;
  kind?: 'visit' | 'trip' | 'point' | string;
  place_name?: string;
  address?: string;
  duration_min?: number;
  end_lat?: number;
  end_lon?: number;
  end_place?: Place | null;
  mode?: string;
  distance_m?: number;
}
export interface LocationsResponse {
  total: number;
  items: LocationRow[];
  sources?: Record<string, number>;
  page?: number;
  page_size?: number;
}
export interface LocationsQuery { custodian?: string; evidence_id?: number; date_from?: string; date_to?: string; source?: string; page?: number; page_size?: number; dir?: 'asc' | 'desc' }

// ---------------------------------------------------------------------------------------------------- client
/** The conversation key is "<item_id>:<chat>" — always url-encode it as one path segment. */
const convPath = (cid: string, key: string) => `${c(cid)}/conversations/${encodeURIComponent(key)}`;

function strQuery(b: StrRequest): Query {
  return { list_id: b.list_id, terms: b.terms?.length ? b.terms : undefined, scope: b.scope ? JSON.stringify(b.scope) : undefined };
}

export const xapi = {
  // conversations & threads
  conversations: (cid: string, q: { q?: string; custodian?: string; page?: number; page_size?: number; tag?: string }, signal?: AbortSignal) =>
    get<ConversationList>(`${c(cid)}/conversations`, q, signal),
  messages: (cid: string, key: string, q: MessagesQuery, signal?: AbortSignal) =>
    get<MessagesPage>(`${convPath(cid, key)}/messages`, q as Query, signal),
  artifactConversation: (cid: string, artifactId: number) =>
    get<{ key: string; chat: string; display_name?: string; source_item_id: number; seq: number }>(`${c(cid)}/artifacts/${artifactId}/conversation`),
  thread: (cid: string, threadId: number) => get<EmailThread>(`${c(cid)}/threads/${threadId}`),
  itemThread: (cid: string, itemId: number) => get<EmailThread>(`${c(cid)}/items/${itemId}/thread`),

  // hash sets (library is global; matching is per case)
  hashsets: () => get<HashSet[]>('/hashsets'),
  importHashset: (b: { path: string; name: string; category: string; description?: string }) =>
    post<{ job_id: string; job?: LibraryJob }>('/hashsets/import', b),
  hashsetJob: (id: string) => get<LibraryJob>(`/hashsets/jobs/${encodeURIComponent(id)}`),
  deleteHashset: (uid: string) => del<{ ok: boolean }>(`/hashsets/${encodeURIComponent(uid)}`),
  matchHashsets: (cid: string, set_uids?: string[]) => post<{ job_id: number }>(`${c(cid)}/hashsets/match`, set_uids ? { set_uids } : {}),
  hashHits: (cid: string, q: { category?: string; set_uid?: string; page?: number; page_size?: number }) =>
    get<HashHits>(`${c(cid)}/hashsets/hits`, q),
  caseJob: (cid: string, id: number) => get<Job>(`${c(cid)}/jobs/${id}`),

  // automation
  rules: (cid: string) => get<AutomationRule[] | { items: AutomationRule[] }>(`${c(cid)}/automation/rules`),
  createRule: (cid: string, b: RuleInput) => post<AutomationRule>(`${c(cid)}/automation/rules`, b),
  updateRule: (cid: string, id: number, b: Partial<RuleInput>) => put<AutomationRule>(`${c(cid)}/automation/rules/${id}`, b),
  deleteRule: (cid: string, id: number) => del<{ ok: boolean }>(`${c(cid)}/automation/rules/${id}`),
  runRules: (cid: string, rule_ids?: number[]) => post<{ job_id: number }>(`${c(cid)}/automation/run`, rule_ids ? { rule_ids } : {}),
  runs: (cid: string, limit = 50) => get<AutomationRun[] | { items: AutomationRun[] }>(`${c(cid)}/automation/runs`, { limit }),

  findingFolders: (cid: string) => get<{ id: number; parent_id: number | null; name: string; count: number }[]>(`${c(cid)}/findings/folders`),

  // search-term report
  searchTermReport: (cid: string, b: StrRequest) => post<StrReport>(`${c(cid)}/reports/search-terms`, b),
  searchTermReportUrl: (cid: string, fmt: 'csv' | 'html', b: StrRequest) => `${API_BASE}${c(cid)}/reports/search-terms.${fmt}${qs(strQuery(b))}`,

  // locations
  locations: (cid: string, q: LocationsQuery, signal?: AbortSignal) => get<LocationsResponse>(`${c(cid)}/locations`, q as Query, signal),
  locationsCsvUrl: (cid: string, q: LocationsQuery) => `${API_BASE}${c(cid)}/locations.csv${qs(q as Query)}`,
};

/** Some list endpoints may answer either `T[]` or `{items: T[]}`. */
export function asList<T>(v: T[] | { items: T[] } | undefined | null): T[] {
  if (!v) return [];
  return Array.isArray(v) ? v : Array.isArray(v.items) ? v.items : [];
}
