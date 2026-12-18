// API client for case templates by crime type (analyser/features/templates.py).
import { API_BASE } from '../../api/client';
import { req, cpath } from '../exports/api';

export type Strength = 'strong' | 'context';
export interface Pack { id: string; name: string; strength: Strength; languages: string[]; terms: string[]; note: string }
export interface Pattern { id: string; name: string; regex: string; case_sensitive: boolean; strength: Strength; description: string }
export interface TplRule {
  name: string; enabled: boolean;
  condition: { type: 'keyword_pack'; packs: string[] } | { type: 'entity_type'; entity_type: string[] } | { type: 'hash'; category: string } | { type: 'search'; request: unknown };
  action: { type: 'tag'; tag_name: string } | { type: 'finding_folder'; folder_name: string; significance: string } | { type: 'alert'; level: string; message: string };
}
export interface Template {
  schema: string; id: string; name: string; version: string; status: string; summary: string; law: string[]; sensitive: boolean;
  handling_note?: string; review_note?: string; packs: Pack[]; patterns: Pattern[]; entity_types: string[]; artifact_categories: string[];
  processing: Record<string, boolean | number | string>; processing_notes: string[]; rules: TplRule[];
  hash_sets: { categories: string[]; required: boolean; guidance: string };
  report_sections: { name: string; description: string }[]; checklist: { id: string; question: string; hint: string }[];
}
export interface TemplateSummary {
  id: string; name: string; version: string; status: string; summary: string; law: string[]; sensitive: boolean;
  source: 'bundled' | 'user'; overrides_bundled: boolean; bundled_version: string | null; sha256: string; user_error?: string | null;
  error?: string; processing: Record<string, boolean | number | string>;
  counts: { packs: number; terms: number; patterns: number; rules: number; report_sections: number; checklist: number };
}
export interface TemplateEntry { template: Template; source: 'bundled' | 'user'; overrides_bundled: boolean; bundled_version: string | null; sha256: string; disclaimer: string }
export interface Include { keyword_lists: boolean; rules: boolean; report_sections: boolean; checklist: boolean }
export interface Plan {
  template: { id: string; name: string; version: string }; include: Include;
  keyword_lists: { ref: string; name: string; strength: Strength; terms: number; action: 'create' | 'reuse'; id: number | null }[];
  rules: { name: string; enabled: boolean; action: 'create' | 'reuse'; id: number | null }[];
  folders: { name: string; action: 'create' | 'reuse'; id: number | null }[];
  checklist: { add: number; already_present: number };
  processing: Record<string, boolean | number | string>; processing_notes: string[];
  prior_applications: { id: number; version: string; applied_at: string; sha256: string }[];
  case_items: number; hash_sets: Template['hash_sets']; disclaimer: string;
}
export interface Changes {
  keyword_lists: { id: number; name: string; ref: string; created: boolean; terms: number; strength?: Strength }[];
  rules: { id: number; name: string; created: boolean; enabled?: boolean; summary?: string }[];
  folders: { id: number; name: string; created: boolean }[];
  checklist: { added: number; already_present: number };
  skipped: { rule: string; reason: string }[];
  processing_recommended: Record<string, boolean | number | string>;
}
export interface Application {
  id: number; template_id: string; template_name: string; version: string; sha256: string; source: string;
  options: { include?: Include }; changes: Changes; applied_at: string; applied_by: string | null;
  removed_at: string | null; removed_by: string | null;
  removal: { keyword_lists: number[]; rules: number[]; folders: number[]; kept: Record<string, unknown>[]; checklist: unknown[] } | null;
  sensitive: boolean; handling_note?: string; review_note?: string; entity_types: string[]; artifact_categories: string[];
  processing_notes: string[]; hash_sets: Template['hash_sets'] | null; law: string[]; run_started?: boolean;
}
export type CheckStatus = 'open' | 'answered' | 'not_applicable';
export interface CheckItem {
  id: number; application_id: number; template_id: string; qid: string; question: string; hint: string | null;
  status: CheckStatus; answer: string | null; updated_at: string | null; updated_by: string | null;
}
export interface HitTerm { pack: string; term: string; strength: Strength; docs_hit: number; rate: number; examples: { doc: number | string; snippet: string }[] }
export interface HitReport {
  template: string; version: string; docs: number; partial: boolean; strong_docs_hit: number; strong_rate: number;
  packs: { pack: string; name: string; strength: Strength; docs_hit: number; rate: number }[]; terms: HitTerm[];
  case_items: number; limited: boolean; note: string;
}

const enc = encodeURIComponent;

export const tplApi = {
  library: () => req<{ items: TemplateSummary[]; disclaimer: string }>('GET', '/templates'),
  get: (id: string) => req<TemplateEntry>('GET', `/templates/${enc(id)}`),
  validate: (template: unknown) => req<{ ok: boolean; error?: string; template?: Template; sha256?: string }>('POST', '/templates/validate', { template }),
  save: (template: unknown, opts: { replace?: boolean; import?: boolean } = {}) => req<TemplateSummary>('POST', '/templates', { template, ...opts }),
  copy: (id: string, b: { id: string; name?: string }) => req<TemplateSummary>('POST', `/templates/${enc(id)}/copy`, b),
  remove: (id: string) => req<{ deleted: string; restored: TemplateSummary | null }>('DELETE', `/templates/${enc(id)}`),
  exportUrl: (id: string) => `${API_BASE}/templates/${enc(id)}/export`,
  audit: () => req<{ items: Record<string, unknown>[] }>('GET', '/templates/audit'),
  // case
  caseState: (cid: string) => req<{ applications: Application[]; checklist: CheckItem[]; disclaimer: string }>('GET', `${cpath(cid)}/templates`),
  preview: (cid: string, template_id: string, include?: Include) => req<Plan>('POST', `${cpath(cid)}/templates/preview`, { template_id, include }),
  apply: (cid: string, template_id: string, include?: Include, run_now = true) => req<Application>('POST', `${cpath(cid)}/templates/apply`, { template_id, include, run_now }),
  unapply: (cid: string, aid: number) => req<Application>('POST', `${cpath(cid)}/templates/applications/${aid}/remove`),
  check: (cid: string, id: number, b: { status?: CheckStatus; answer?: string | null }) => req<CheckItem>('PUT', `${cpath(cid)}/templates/checklist/${id}`, b),
  checklistCsvUrl: (cid: string) => `${API_BASE}${cpath(cid)}/templates/checklist.csv`,
  test: (cid: string, id: string) => req<HitReport>('GET', `${cpath(cid)}/templates/${enc(id)}/test`),
};

/** Processing-option labels for the preset summary (keys of ProcOptions). */
export const PROC_LABELS: Record<string, string> = {
  ocr: 'OCR scanned documents', ocr_images: 'OCR pictures / screenshots', ocr_langs: 'OCR languages', ocr_engine: 'OCR engine',
  ocr_max_pages: 'OCR pages per document', ocr_timeout: 'OCR seconds per page', extract_entities: 'Extract identifiers',
  thumbnails: 'Thumbnails', store_natives: 'Copy natives into the case', expand_archives: 'Expand archives',
  use_external_tools: 'External archive tools', max_depth: 'Nesting depth', transcribe: 'Speech-to-text (offline)',
  translate: 'Machine translation (offline)',
};

export function procText(k: string, v: boolean | number | string): string {
  const label = PROC_LABELS[k] || k;
  return typeof v === 'boolean' ? `${label}: ${v ? 'on' : 'off'}` : `${label}: ${v}`;
}
