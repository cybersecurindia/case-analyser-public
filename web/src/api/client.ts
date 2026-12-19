import type {
  ArtifactsResponse, AuditEntry, Bucket, CaseDetail, CaseInfo, FindingsSummary, HashHitsSummary, CaseSummary, CategoryGroup, EntitiesResponse, EntityDetail,
  EmailAddressList, EvidenceOptions, ExportRequest, Graph, Health, SavedFile, GraphMessage, HexPage, ItemDetail, ItemSummary, ItemText, Job,
  KeywordList, KeywordMatrix, Overview, Paged, SavedSearch, SearchRequest, SearchResponse, SystemInfo, Tag, TimelineEvent,
  TimelineResponse, TreeNode,
} from './types';

export const API_BASE = '/api';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export function getExaminer(): string {
  try { return localStorage.getItem('ca.examiner') || ''; } catch { return ''; }
}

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

export const api = {
  system: () => get<SystemInfo>('/system'),
  health: () => get<Health>('/health'),
  // cases
  listCases: () => get<CaseSummary[]>('/cases'),
  createCase: (b: { name: string; description?: string; examiner?: string }) => post<CaseSummary>('/cases', b),
  openCase: (path: string) => post<CaseSummary>('/cases/open', { path }),
  getCase: (cid: string) => get<CaseDetail>(c(cid)),
  overview: (cid: string) => get<Overview>(`${c(cid)}/overview`),
  /** Case record: number, agency, unit… (also written by MIRA Process). */
  caseInfo: (cid: string) => get<CaseInfo>(`${c(cid)}/process/info`),
  /** Feature bundle 1 counts for the shell (404 until the feature backend is present — callers treat that as "not available"). */
  findingsSummary: (cid: string, significance?: string) => get<FindingsSummary>(`${c(cid)}/findings`, { significance }),
  hashHitsSummary: (cid: string, category?: string) => get<HashHitsSummary>(`${c(cid)}/hashsets/hits`, { category, page: 1 }),

  // evidence & jobs
  addEvidence: (cid: string, b: { path: string; label?: string; custodian?: string; options?: EvidenceOptions }) =>
    post<{ evidence_id: number; job_id: number }>(`${c(cid)}/evidence`, b),
  jobs: (cid: string) => get<Job[]>(`${c(cid)}/jobs`),
  job: (cid: string, id: number) => get<Job>(`${c(cid)}/jobs/${id}`),
  cancelJob: (cid: string, id: number) => post<Job>(`${c(cid)}/jobs/${id}/cancel`),

  // browse
  tree: (cid: string, parentId?: number | null) => get<TreeNode[]>(`${c(cid)}/tree`, { parent_id: parentId ?? undefined }),
  categories: (cid: string) => get<CategoryGroup[]>(`${c(cid)}/categories`),

  // search
  search: (cid: string, req: SearchRequest, signal?: AbortSignal) => request<SearchResponse>('POST', `${c(cid)}/search`, req, signal),
  emailAddresses: (cid: string, p: { role: 'sender' | 'recipient'; q?: string; limit?: number; within?: SearchRequest; recipient_fields?: string[] }, signal?: AbortSignal) =>
    get<EmailAddressList>(`${c(cid)}/email-addresses`, { role: p.role, q: p.q || undefined, limit: p.limit, within: p.within ? JSON.stringify(p.within) : undefined, recipient_fields: p.recipient_fields?.join(',') || undefined }, signal),
  emailAliases: (cid: string, addrs: string[]) => get<Record<string, string[]>>(`${c(cid)}/email-addresses/aliases?${addrs.map((a) => `addr=${encodeURIComponent(a)}`).join('&')}`),

  // items
  item: (cid: string, id: number) => get<ItemDetail>(`${c(cid)}/items/${id}`),
  children: (cid: string, id: number, page = 1, page_size = 500) =>
    get<Paged<ItemSummary>>(`${c(cid)}/items/${id}/children`, { page, page_size }),
  text: (cid: string, id: number, q?: string) => get<ItemText>(`${c(cid)}/items/${id}/text`, { q }),
  hex: (cid: string, id: number, offset: number, length = 4096) => get<HexPage>(`${c(cid)}/items/${id}/hex`, { offset, length }),
  contentUrl: (cid: string, id: number, download = false) => `${API_BASE}${c(cid)}/items/${id}/content${download ? '?download=1' : ''}`,
  thumbUrl: (cid: string, id: number) => `${API_BASE}${c(cid)}/items/${id}/thumb`,

  // artifacts / entities
  artifacts: (cid: string, q: Query) => get<ArtifactsResponse>(`${c(cid)}/artifacts`, q),
  entities: (cid: string, q: Query) => get<EntitiesResponse>(`${c(cid)}/entities`, q),
  entity: (cid: string, id: number) => get<EntityDetail>(`${c(cid)}/entities/${id}`),

  // graph
  graph: (cid: string, q: Query) => get<Graph>(`${c(cid)}/graph`, q),
  graphMessages: (cid: string, a: string, b: string, page = 1) =>
    get<Paged<GraphMessage>>(`${c(cid)}/graph/messages`, { a, b, page }),

  // timeline
  timeline: (cid: string, q: { date_from?: string; date_to?: string; bucket?: Bucket; category?: string; q?: string }) =>
    get<TimelineResponse>(`${c(cid)}/timeline`, q),
  timelineEvents: (cid: string, q: Query) => get<Paged<TimelineEvent>>(`${c(cid)}/timeline/events`, q),

  // keywords
  keywordLists: (cid: string) => get<KeywordList[]>(`${c(cid)}/keyword-lists`),
  createKeywordList: (cid: string, b: { name: string; terms: string }) => post<KeywordList>(`${c(cid)}/keyword-lists`, b),
  updateKeywordList: (cid: string, id: number, b: { name: string; terms: string }) => put<KeywordList>(`${c(cid)}/keyword-lists/${id}`, b),
  deleteKeywordList: (cid: string, id: number) => del<{ ok: boolean }>(`${c(cid)}/keyword-lists/${id}`),
  runKeywordList: (cid: string, id: number) => post<{ job_id: number }>(`${c(cid)}/keyword-lists/${id}/run`),
  keywordMatrix: (cid: string, listId?: number) => get<KeywordMatrix>(`${c(cid)}/keyword-matrix`, { list_id: listId }),

  // tags
  tags: (cid: string) => get<Tag[]>(`${c(cid)}/tags`),
  createTag: (cid: string, b: { name: string; color?: string }) => post<Tag>(`${c(cid)}/tags`, b),
  deleteTag: (cid: string, id: number) => del<{ ok: boolean }>(`${c(cid)}/tags/${id}`),
  tagItems: (cid: string, b: { tag_id: number; item_ids: number[]; note?: string; include_family?: boolean }) =>
    post<{ tagged: number; batch_id?: number | null; exclusive_removed?: Record<string, number> }>(`${c(cid)}/tag-items`, b),
  undoTagBatch: (cid: string, id: number) => post<{ ok: boolean }>(`${c(cid)}/tag-batches/${id}/undo`, {}),
  untagItems: (cid: string, b: { tag_id: number; item_ids: number[] }) => post<{ untagged: number }>(`${c(cid)}/untag-items`, b),

  // saved searches
  savedSearches: (cid: string) => get<SavedSearch[]>(`${c(cid)}/saved-searches`),
  saveSearch: (cid: string, b: { name: string; query: SearchRequest; description?: string }) => post<SavedSearch>(`${c(cid)}/saved-searches`, b),
  updateSavedSearch: (cid: string, id: number, b: { name?: string; description?: string; query?: SearchRequest }) => request<SavedSearch>('PATCH', `${c(cid)}/saved-searches/${id}`, b),
  deleteSavedSearch: (cid: string, id: number) => del<{ ok: boolean }>(`${c(cid)}/saved-searches/${id}`),

  // verify / export / report / audit
  verify: (cid: string) => post<{ job_id: number }>(`${c(cid)}/verify`),
  exportItems: (cid: string, b: ExportRequest) => post<{ job_id: number }>(`${c(cid)}/export`, b),
  exportUrl: (cid: string, name: string) => `${API_BASE}${c(cid)}/exports/${encodeURIComponent(name)}`,
  report: (cid: string, b: { tag_id?: number; title?: string }) => post<string>(`${c(cid)}/report`, b),
  // desktop: write straight to a path chosen in the native Save dialog
  saveNative: (cid: string, id: number, dst: string) => post<SavedFile>(`${c(cid)}/items/${id}/save`, { dst }),
  saveReport: (cid: string, b: { dst: string; tag_id?: number; title?: string }) => post<SavedFile>(`${c(cid)}/report/save`, b),
  audit: (cid: string, page = 1, action?: string) => get<Paged<AuditEntry>>(`${c(cid)}/audit`, { page, action }),
};
