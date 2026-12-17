// API client + types for findings, linked data, connections and the report builder (docs/FEATURES_B1.md §1, §2, §8).
// Mirrors web/src/api/client.ts conventions: JSON, X-Examiner header for the audit log, ApiError on failure.
import { useQueryClient } from '@tanstack/react-query';
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import type { Artifact, ItemSummary } from '../../api/types';
import { analyseHref } from '../../lib/searchState';

// ---------------------------------------------------------------- types

export type Significance = 'key' | 'supporting' | 'review';
export const SIGNIFICANCE: Significance[] = ['key', 'supporting', 'review'];
export const SIGNIFICANCE_LABEL: Record<Significance, string> = { key: 'Key evidence', supporting: 'Supporting', review: 'For review' };

export type ExcerptRef =
  | { type: 'text'; start: number; end: number }
  | { type: 'chat'; artifact_ids: number[] }
  | { type: 'hex'; offset: number; length: number };

/** Stored excerpt: the request locator plus what the server resolved (exact text, hash). */
export type StoredExcerpt = ExcerptRef & {
  text?: string | null;
  sha256?: string | null;
  /** chat excerpts may carry resolved lines */
  messages?: { artifact_id: number; ts: string | null; sender: string | null; text: string | null }[];
  [k: string]: unknown;
};

export type FindingTarget =
  | { kind: 'item'; item_id: number }
  | { kind: 'artifact'; artifact_id: number }
  | { kind: 'entity'; entity_id: number }
  | { kind: 'excerpt'; item_id: number; excerpt: ExcerptRef };

export interface FindingFolder {
  id: number;
  parent_id: number | null;
  name: string;
  description: string | null;
  position: number;
  count: number;
}

export interface EntityRef { id: number; type: string; value: string; display: string; items?: number; hits?: number }

export interface Provenance {
  item_id?: number | null;
  vpath?: string | null;
  name?: string | null;
  size?: number | null;
  md5?: string | null;
  sha1?: string | null;
  sha256?: string | null;
  mime?: string | null;
  category?: string | null;
  evidence?: { id?: number; label?: string | null; source_root?: string | null; manifest_sha256?: string | null } | null;
  custodian?: string | null;
  times?: Record<string, string | null | undefined> | null;
  locator?: string | null;
  artifact?: { type?: string; locator?: string | null; ts?: string | null } | null;
  entity?: { id?: number; type?: string; value?: string; display?: string; items?: number; hits?: number; custodians?: string[] } | null;
  excerpt_sha256?: string | null;
  captured_at?: string | null;
  tool_version?: string | null;
  [k: string]: unknown;
}

export interface FindingLink {
  id: number;
  kind: string;
  item_id: number | null;
  artifact_id: number | null;
  entity_id: number | null;
  label: string | null;
  source: 'auto' | 'examiner';
  included: boolean;
  item?: ItemSummary | null;
  artifact?: Artifact | null;
  entity?: EntityRef | null;
}

export interface Finding {
  id: number;
  folder_id: number | null;
  position: number;
  title: string;
  comment: string | null;
  significance: Significance;
  target_kind: 'item' | 'artifact' | 'entity' | 'excerpt';
  item_id: number | null;
  artifact_id: number | null;
  entity_id: number | null;
  excerpt: StoredExcerpt | null;
  provenance: Provenance;
  created_at: string | null;
  created_by: string | null;
  updated_at: string | null;
  updated_by: string | null;
  item?: ItemSummary | null;
  artifact?: Artifact | null;
  entity?: EntityRef | null;
  links?: FindingLink[];
  link_count?: number;
  /** per-kind link counts (list responses), e.g. {thread: 4, identifier: 2} */
  link_counts?: Record<string, number>;
  /** included links only (list responses, when provided) */
  included_count?: number;
  /** set by GET /items/{id}/findings: 'target' (the item is bookmarked) or 'link' (it is linked data) */
  match?: 'target' | 'link';
  link_kinds?: string[];
  [k: string]: unknown;
}

export interface FindingsList { total: number; items: Finding[] }

export interface ConnNode {
  id: string;
  kind: 'item' | 'entity' | 'person' | string;
  ref_id: number | string;
  label: string;
  category?: string | null;
  type?: string | null;
  count?: number | null;
  root?: boolean;
  [k: string]: unknown;
}
export interface ConnEdge { source: string; target: string; kind: string; weight: number; label?: string }
export interface ConnGraph { nodes: ConnNode[]; edges: ConnEdge[]; truncated: boolean; root?: string | string[] | null }

export interface ReportFile { format: 'html' | 'pdf' | 'docx' | string; file: string; sha256: string; bytes: number; url?: string }
export interface ReportInclude {
  cover: boolean; toc: boolean; case_summary: boolean; evidence: boolean; methodology: boolean; findings: boolean;
  linked_data: boolean; excerpts: boolean; thumbnails: boolean; search_terms?: number | null; hash_hits: boolean;
  audit_summary: boolean; notes?: string;
}
export interface ReportRequest {
  title: string;
  /** folder ids in report order; null = Unfiled. Omit for every folder in board order (+ Unfiled). */
  folders?: (number | null)[];
  include: ReportInclude;
  formats: ('html' | 'pdf' | 'docx')[];
  examiner?: string;
  /** protective marking printed on every page (server default: "CONFIDENTIAL — LAW ENFORCEMENT SENSITIVE") */
  confidentiality?: string;
  /** IANA zone for timestamps in the report (server default: UTC) */
  timezone?: string;
}
export interface ReportRecord {
  id: number;
  /** human report number, e.g. "R-0001" */
  code?: string;
  status?: 'ready' | 'running' | 'incomplete' | string;
  title: string;
  settings?: Partial<ReportRequest> & Record<string, unknown> | null;
  created_at: string | null;
  created_by: string | null;
  files: ReportFile[] | null;
  [k: string]: unknown;
}

// ---------------------------------------------------------------- transport

type Query = Record<string, string | number | boolean | null | undefined>;
function qs(params?: Query): string {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue;
    u.set(k, String(v));
  }
  const s = u.toString();
  return s ? `?${s}` : '';
}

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

const c = (id: string) => `/cases/${encodeURIComponent(id)}`;

/** Normalise list endpoints that may return either an array or `{items}`. */
function arr<T>(v: T[] | { items?: T[] } | null | undefined): T[] {
  if (Array.isArray(v)) return v;
  return v?.items ?? [];
}

export const coreApi = {
  // folders
  folders: async (cid: string) => arr(await req<FindingFolder[] | { items: FindingFolder[] }>('GET', `${c(cid)}/findings/folders`)),
  createFolder: (cid: string, b: { name: string; parent_id?: number | null; description?: string }) =>
    req<FindingFolder>('POST', `${c(cid)}/findings/folders`, b),
  updateFolder: (cid: string, id: number, b: { name?: string; description?: string; parent_id?: number | null; position?: number }) =>
    req<FindingFolder>('PUT', `${c(cid)}/findings/folders/${id}`, b),
  deleteFolder: (cid: string, id: number) => req<unknown>('DELETE', `${c(cid)}/findings/folders/${id}`),

  // findings
  findings: (cid: string, q: { folder_id?: number | 'none' | null; significance?: string; q?: string } = {}) =>
    req<FindingsList>('GET', `${c(cid)}/findings${qs(q as Query)}`),
  finding: (cid: string, id: number) => req<Finding>('GET', `${c(cid)}/findings/${id}`),
  createFinding: (cid: string, b: { title?: string; comment?: string; significance?: Significance; folder_id?: number | null; target: FindingTarget }) =>
    req<Finding>('POST', `${c(cid)}/findings`, b),
  updateFinding: (cid: string, id: number, b: { title?: string; comment?: string; significance?: Significance; folder_id?: number | null; position?: number }) =>
    req<Finding>('PUT', `${c(cid)}/findings/${id}`, b),
  deleteFinding: (cid: string, id: number) => req<unknown>('DELETE', `${c(cid)}/findings/${id}`),
  reorder: (cid: string, folder_id: number | null, ids: number[]) => req<unknown>('POST', `${c(cid)}/findings/reorder`, { folder_id, ids }),
  addLink: (cid: string, id: number, b: { item_id?: number; artifact_id?: number; entity_id?: number; kind?: string; label?: string }) =>
    req<FindingLink>('POST', `${c(cid)}/findings/${id}/links`, { kind: 'related', ...b }),
  setLinkIncluded: (cid: string, id: number, lid: number, included: boolean) =>
    req<FindingLink>('PUT', `${c(cid)}/findings/${id}/links/${lid}`, { included }),
  deleteLink: (cid: string, id: number, lid: number) => req<unknown>('DELETE', `${c(cid)}/findings/${id}/links/${lid}`),
  refreshLinks: (cid: string, id: number) => req<Finding>('POST', `${c(cid)}/findings/${id}/refresh-links`),
  itemFindings: async (cid: string, itemId: number) =>
    arr(await req<Finding[] | { items: Finding[] }>('GET', `${c(cid)}/items/${itemId}/findings`)),

  // connections
  connections: (cid: string, q: { item_id?: number; entity_id?: number; identity?: string; depth?: number; limit?: number }, signal?: AbortSignal) =>
    req<ConnGraph>('GET', `${c(cid)}/connections${qs(q)}`, undefined, signal),

  // reports
  createReport: (cid: string, b: ReportRequest) => req<{ job_id: number }>('POST', `${c(cid)}/reports`, b),
  reports: async (cid: string) => arr(await req<ReportRecord[] | { items: ReportRecord[] }>('GET', `${c(cid)}/reports`)),
  /** App URL of a generated report file (also accepted as a `copy_file` / `open_external` source by the desktop shell). */
  reportFileUrl: (cid: string, id: number, format: string) => `${API_BASE}${c(cid)}/reports/${id}/files/${encodeURIComponent(format)}`,
};

// ---------------------------------------------------------------- query keys

export const fk = {
  all: (cid: string) => ['case', cid, 'findings'] as const,
  folders: (cid: string) => ['case', cid, 'findings', 'folders'] as const,
  list: (cid: string, params: unknown) => ['case', cid, 'findings', 'list', params] as const,
  detail: (cid: string, id: number) => ['case', cid, 'findings', 'detail', id] as const,
  item: (cid: string, itemId: number) => ['case', cid, 'findings', 'item', itemId] as const,
  connections: (cid: string, params: unknown) => ['case', cid, 'connections', params] as const,
  reports: (cid: string) => ['case', cid, 'reports-b1'] as const,
};

/** Invalidate everything findings-related (folders, lists, details, per-item badges, connections). */
export function useInvalidateFindings(cid: string) {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: fk.all(cid) });
}

// ---------------------------------------------------------------- helpers

export const shortHash = (h?: string | null, n = 8) => (h ? (h.length > 2 * n + 1 ? `${h.slice(0, n)}…${h.slice(-n)}` : h) : '—');

export const LINK_KIND_LABEL: Record<string, string> = {
  family: 'Family',
  thread: 'E-mail thread',
  conversation: 'Conversation',
  participant: 'Participants',
  identifier: 'Identifiers',
  connected: 'Connected items',
  duplicate: 'Duplicates',
  near_duplicate: 'Near-duplicates',
  related: 'Added by examiner',
};
export const LINK_KIND_ORDER = ['family', 'thread', 'conversation', 'participant', 'identifier', 'connected', 'duplicate', 'near_duplicate', 'related'];
export const linkKindLabel = (k: string) => LINK_KIND_LABEL[k] ?? k.replace(/_/g, ' ').replace(/^./, (s) => s.toUpperCase());

/** Per-kind counts for a finding (list responses carry link_counts; detail responses carry links). */
export function linkCounts(f: Finding): [string, number][] {
  let m: Record<string, number> | undefined = f.link_counts;
  if (!m && f.links) {
    m = {};
    for (const l of f.links) if (l.included !== false) m[l.kind] = (m[l.kind] || 0) + 1;
  }
  if (!m) return [];
  return Object.entries(m)
    .filter(([, n]) => n > 0)
    .sort((a, b) => (LINK_KIND_ORDER.indexOf(a[0]) + 99) % 99 - (LINK_KIND_ORDER.indexOf(b[0]) + 99) % 99);
}

export function totalLinks(f: Finding): number {
  if (typeof f.link_count === 'number') return f.link_count;
  if (f.links) return f.links.length;
  return linkCounts(f).reduce((s, [, n]) => s + n, 0);
}

const LAST_FOLDER = (cid: string) => `ca.findings.lastFolder.${cid}`;
export function rememberFolder(cid: string, id: number | null) {
  try { localStorage.setItem(LAST_FOLDER(cid), id == null ? 'none' : String(id)); } catch { /* ignore */ }
}
export function lastFolder(cid: string): number | null | undefined {
  try {
    const v = localStorage.getItem(LAST_FOLDER(cid));
    if (v == null) return undefined;
    if (v === 'none') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : undefined;
  } catch { return undefined; }
}

/** Analyse deep link for an item (same URL contract as the rest of the Examiner: ids filter + selected item). */
export const analyseItemHref = (cid: string, itemId: number) => analyseHref(cid, { filters: { ids: [itemId] }, item: itemId });
export const findingsHref = (cid: string, findingId?: number, folder?: string) => {
  const p = new URLSearchParams();
  if (folder) p.set('folder', folder);
  if (findingId) p.set('finding', String(findingId));
  const s = p.toString();
  return `/cases/${encodeURIComponent(cid)}/findings${s ? `?${s}` : ''}`;
};
export const connectionsHref = (cid: string, q: { item?: number; entity?: number; identity?: string }) => {
  const p = new URLSearchParams();
  if (q.item) p.set('item', String(q.item));
  if (q.entity) p.set('entity', String(q.entity));
  if (q.identity) p.set('identity', q.identity);
  return `/cases/${encodeURIComponent(cid)}/connections?${p.toString()}`;
};
