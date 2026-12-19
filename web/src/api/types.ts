// Mirrors docs/API.md (v1). Keep in sync with the backend contract.

export interface TagRef { id: number; name: string; color: string | null }

export interface EmailSummary {
  from: string | null;
  from_name: string | null;
  to: string[];
  subject: string | null;
  sent_at: string | null;
  attachment_count: number;
}

export interface ItemSummary {
  id: number;
  name: string;
  vpath: string;
  ext: string;
  category: string;
  mime: string | null;
  size: number | null;
  mtime: string | null;
  ctime: string | null;
  doc_time: string | null;
  custodian: string | null;
  evidence_id: number;
  status: string;
  is_dir: boolean;
  is_container: boolean;
  archive_depth: number;
  is_duplicate: boolean;
  family_id: number | null;
  parent_id: number | null;
  child_count: number;
  has_thumb: boolean;
  ext_mismatch: boolean;
  /** Signature analysis status (match | alias | mismatch | newly_identified | unknown_signature | unknown | not_applicable). */
  sig_status?: string | null;
  tags: TagRef[];
  email: EmailSummary | null;
  hit_count?: number;
  snippet?: string;
  score?: number;
}

export interface Facet { value: string; label?: string; count: number }

export interface CaseSummary {
  id: string;
  path?: string | null;       // absolute case folder (desktop: used for native save/copy, MIRA Process hand-off)
  error?: string;
  name: string;
  description: string | null;
  examiner: string | null;
  created_at: string | null;
  items: number;
  bytes: number;
  /** Case flags (analyser/edition.py case_flags) — absent on older servers. */
  read_only?: boolean;          // portable / read-only case: every write is refused by the API
  portable_of?: string | null;  // name of the case this portable copy was exported from
  self_contained?: boolean;     // false: some evidence was indexed without stored natives (source still needed)
}

export interface Evidence {
  id: number;
  label: string;
  source_root: string;
  custodian: string | null;
  added_at: string | null;
  status: string;
  item_count: number;
  total_bytes: number;
  manifest_sha256: string | null;
}

export type JobStatus = 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | string;

export interface Job {
  id: number;
  kind: string;
  status: JobStatus;
  phase: string | null;
  done: number;
  total: number;
  message: string | null;
  params: Record<string, unknown> | null;
  result: Record<string, unknown> | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface CaseDetail extends CaseSummary {
  evidence: Evidence[];
  running_jobs: Job[];
}

export type InsightLevel = 'info' | 'warn' | 'alert';
export interface Insight {
  level: InsightLevel;
  title: string;
  detail: string;
  action?: { view: string; params: Record<string, unknown> };
}

export interface Overview {
  totals: {
    items: number; files: number; containers: number; folders: number; bytes: number;
    emails: number; artifacts: number; entities: number; duplicates: number;
    near_dup_groups: number; tagged: number;
  };
  by_category: { category: string; group: string; count: number; bytes: number }[];
  by_status: Facet[];
  by_custodian: Facet[];
  by_year: { year: number; count: number }[];
  top_ext: Facet[];
  top_senders: { address: string; name: string | null; count: number }[];
  top_entities: { type: string; value: string; display: string; items: number; id?: number }[];
  insights: Insight[];
  /** Counts by signature status / deleted-file status (analyser/features/recovery.py); null when none. */
  recovery?: { signature: { status: string; label: string; short: string; count: number }[]; deleted: { status: string; label: string; count: number }[]; metacarved: number } | null;
}

export interface EvidenceOptions {
  expand_archives?: boolean;
  store_natives?: boolean;
  max_depth?: number;
  max_members?: number;
  max_expand_bytes?: number;
  max_ratio?: number;
  passwords?: string[];
  workers?: number;
  extract_entities?: boolean;
  thumbnails?: boolean;
  ocr?: boolean;
  ocr_images?: boolean;
  ocr_langs?: string;
  ocr_max_pages?: number;
  ocr_timeout?: number;
  ocr_engine?: 'auto' | 'tesseract' | 'rapidocr';
}

export interface OcrEngineInfo { name: string; version: string; languages: string[]; path?: string }
export interface SystemInfo {
  ocr: { available: boolean; engines: OcrEngineInfo[]; languages: string[]; default_langs?: string; preferred?: string | null; hint?: string | null };
  archives: Record<string, unknown>;
}

export interface TreeNode {
  id: number;
  name: string;
  is_dir: boolean;
  is_container: boolean;
  category: string;
  size: number | null;
  child_count: number;
  status: string;
}

export interface CategoryGroup {
  group: string;
  categories: { category: string; count: number; bytes: number }[];
}

export interface SearchFilters {
  category?: string[]; group?: string[]; ext?: string[]; custodian?: string[]; evidence?: number[];
  tag?: number[]; status?: string[]; mime?: string[];
  entity?: number[];
  keyword_list?: number[]; keyword?: number[];
  date_field?: 'doc_time' | 'mtime' | 'ctime' | 'sent_at';
  date_from?: string; date_to?: string;
  size_min?: number; size_max?: number;
  in_archive?: boolean; has_text?: boolean; ext_mismatch?: boolean;
  /** Signature analysis / deleted-file status / recovered by metadata carving (analyser/features/recovery.py). */
  sig_status?: string[]; deleted_status?: string[]; metacarved?: boolean;
  hide_duplicates?: boolean;
  /** Starred items only: item marked key evidence OR any of its artifacts (analyser/features/key_evidence.py). */
  key_evidence?: boolean;
  /** Items deleted on the file system (disk images) / listed only (content not processed). */
  deleted?: boolean;
  listed_only?: boolean;
  family_id?: number; parent_id?: number; thread_id?: number; near_dup_group?: number;
  from?: string[]; to?: string[];
  /** Address appears as sender OR any recipient (OR within the list). */
  participant?: string[];
  /** Recipient fields searched by to[] / participant[] and the recipient facet (default all three). */
  recipient_fields?: ('to' | 'cc' | 'bcc')[];
  to_mode?: 'any' | 'all';
  /** Expand each selected address to all addresses of the same person (identity resolution). */
  merge_identities?: boolean;
  /** UI-only: sender/recipient facet checkboxes write participant[] instead of from[] / to[]. */
  addr_mode?: 'participant';
  ids?: number[];
  /** Examiner-defined persons (analyser/features/persons.py): items reached by their identifiers. */
  person?: number[];
  // UI-only (not part of contract, used by mock/backends that support it):
  year?: string[]; entity_type?: string[]; size_band?: string[];
}

export type SortField = 'score' | 'name' | 'size' | 'mtime' | 'doc_time' | 'category' | 'ext' | 'hits' | 'from' | 'to';
export interface SearchRequest {
  q?: string;
  filters?: SearchFilters;
  include_dirs?: boolean;
  sort?: { field: SortField; dir: 'asc' | 'desc' };
  page?: number;
  page_size?: number;
  facets?: boolean;
}

export type FacetKey = 'category' | 'group' | 'ext' | 'custodian' | 'status' | 'tag' | 'year' | 'entity_type' | 'size_band' | 'sender' | 'recipient' | 'deleted' | 'processing' | 'sig_status' | 'deleted_status';
export interface SearchResponse {
  total: number;
  took_ms: number;
  page: number;
  page_size: number;
  items: ItemSummary[];
  facets?: Partial<Record<FacetKey, Facet[]>>;
  /** Distinct addresses behind the (top-N) sender / recipient facets. */
  facet_totals?: { sender?: number; recipient?: number };
  /** merge_identities: selected address -> the same person's other addresses. */
  address_aliases?: Record<string, string[]>;
  query_error?: string;
}

export interface EmailAddressList { role: 'sender' | 'recipient'; total: number; items: Facet[] }

export interface EmailDetail extends EmailSummary {
  cc: string[]; bcc: string[];
  message_id: string | null; in_reply_to: string | null;
  thread_id: number | null; thread_count: number;
}

export interface ItemEntity { id: number; type: string; value: string; display: string; count: number }
export interface KeywordHit { keyword_id: number; term: string; list_id: number; list_name: string; count: number; snippet: string | null }

export interface ItemDetail extends Omit<ItemSummary, 'email'> {
  md5: string | null; sha1: string | null; sha256: string | null;
  atime: string | null;
  stored: boolean;
  status_detail: string | null;
  meta: Record<string, unknown> | null;
  lang: string | null;
  text_len: number;
  ancestors: { id: number; name: string; is_container: boolean }[];
  email: EmailDetail | null;
  family: ItemSummary[];
  duplicates: ItemSummary[];
  near_duplicates: ItemSummary[];
  entities: ItemEntity[];
  keyword_hits: KeywordHit[];
  artifact_count: number;
}

export interface ItemText { text: string; length: number; truncated: boolean; highlights: [number, number][] }
export interface HexPage { offset: number; length: number; total: number; data_b64: string }
export interface Paged<T> { total: number; items: T[] }

export interface Artifact {
  id: number; item_id: number; item_name: string; type: string; category: string;
  ts: string | null; title: string | null; data: Record<string, unknown> | null; locator: string | null;
}
export interface ArtifactsResponse extends Paged<Artifact> { types: Facet[] }

export interface EntityRow { id: number; type: string; value: string; display: string; items: number; hits: number; custodians: string[] | string | null }
export interface EntitiesResponse extends Paged<EntityRow> { types: Facet[] }
export interface EntityDetail { entity: EntityRow; items: ItemSummary[] }

export interface GraphNode { id: string; label: string; type: 'email' | 'phone' | 'name' | string; count: number; custodian_owner: boolean }
export interface GraphEdge { source: string; target: string; weight: number; first: string | null; last: string | null; channels: string[] }
export interface Graph { nodes: GraphNode[]; edges: GraphEdge[] }
export interface GraphMessage { ts: string | null; channel: string; sender: string; recipient: string; item_id: number | null; artifact_id: number | null; title: string | null }

export type Bucket = 'auto' | 'year' | 'month' | 'day' | 'hour';
export interface TimelineResponse { bucket: Bucket; buckets: { t: string; count: number; by_category: Record<string, number> }[] }
export interface TimelineEvent { ts: string; kind: 'item' | 'artifact'; id: number; item_id: number; category: string; title: string | null; field: string | null }

export interface KeywordTerm { id: number; term: string; is_regex: boolean; case_sensitive: boolean; items: number; hits: number }
export interface KeywordList { id: number; name: string; created_at: string | null; last_run: string | null; terms: KeywordTerm[]; items: number; job_id?: number }
export interface KeywordMatrix { terms: { id: number; term: string }[]; columns: string[]; cells: number[][]; row_totals: number[]; col_totals: number[] }

export interface Tag { id: number; name: string; color: string | null; count: number; group_id?: number | null; records?: number }
export interface SavedSearch { id: number; name: string; query: SearchRequest; created_at?: string | null; description?: string; updated_at?: string | null }
export interface AuditEntry { id: number; at: string; actor: string | null; action: string; target: string | null; detail: unknown }

export interface SavedFile { path: string; bytes: number; sha256: string; verified?: boolean | null }
export interface Health { ok: boolean; tool: string; version: string; workspace: string }

export interface ExportRequest {
  item_ids?: number[]; search?: SearchRequest; tag_id?: number;
  include_natives: boolean; include_family?: boolean; format: 'zip';
}

// ---- case record (GET /cases/{c}/process/info) ----
export interface CaseInfo {
  id: string; path: string | null; name: string; description: string; examiner: string;
  case_number: string; agency: string; unit: string; offence: string; notes: string;
  created_at: string | null; tool: string | null; tool_version: string | null;
}

// ---- feature bundle 1 summaries used by the shell (docs/FEATURES_B1.md); the feature UIs own the full shapes ----
export interface FindingsSummary { total: number; items: { id: number; significance?: string | null }[] }
export interface HashHitsSummary { total: number; sets?: { set_uid: string; set_name: string; category: string; items: number }[] }
