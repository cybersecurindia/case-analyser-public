// Wizard state of the Data export module and the request it produces.
import type { DxFilters, DxMode, DxOptions, DxOutput, DxRequest, DxScope } from './api';

export type ScopeKind = 'all' | 'evidence' | 'search' | 'items' | 'tags' | 'key_evidence' | 'vpath';

export interface WizState {
  scopeKind: ScopeKind;
  evidenceIds: number[];
  tagIds: number[];
  /** Scope handed over by the entry point (search / checked items / vpath); kept while the user flips kinds. */
  preset: DxScope | null;
  presetLabel: string;
  mode: DxMode;
  filters: DxFilters;
  options: DxOptions;
  output: DxOutput;
  title: string;
  titleEdited: boolean;
}

export const DEFAULT_OPTIONS: DxOptions = {
  include_deleted: true, include_recovered: true, include_carved: false, include_slack: false,
  expand_containers: false, category_by: 'signature', category_layout: 'flat',
  carved_split_partial: true, carved_duplicates: 'mark',
  app_data: true, app_data_formats: ['csv', 'xlsx', 'html'], deleted_db_records: true,
  restore_timestamps: true, verify_hashes: true,
};

export function scopeKindOf(s: DxScope | null): ScopeKind {
  if (!s) return 'all';
  if ('evidence_ids' in s) return 'evidence';
  if ('search' in s) return 'search';
  if ('item_ids' in s) return 'items';
  if ('tag_ids' in s) return 'tags';
  if ('key_evidence' in s) return 'key_evidence';
  if ('vpath_prefixes' in s) return 'vpath';
  return 'all';
}

export function initialState(preset: DxScope | null, presetLabel: string, tz: string): WizState {
  const kind = scopeKindOf(preset);
  return {
    scopeKind: kind,
    evidenceIds: preset && 'evidence_ids' in preset ? preset.evidence_ids : [],
    tagIds: preset && 'tag_ids' in preset ? preset.tag_ids : [],
    preset: kind === 'search' || kind === 'items' || kind === 'vpath' ? preset : null,
    presetLabel,
    mode: 'tree',
    filters: { dedupe: 'none', exclude_known: false },
    options: { ...DEFAULT_OPTIONS, timezone: tz || 'Asia/Kolkata' },
    output: { kind: 'folder', dest: '', split_gb: 4, password: null },
    title: '',
    titleEdited: false,
  };
}

export function buildScope(s: WizState): DxScope {
  switch (s.scopeKind) {
    case 'evidence': return { evidence_ids: s.evidenceIds };
    case 'tags': return { tag_ids: s.tagIds };
    case 'key_evidence': return { key_evidence: true };
    case 'search': case 'items': case 'vpath': return s.preset ?? { all: true };
    default: return { all: true };
  }
}

/** Only the options that matter for the chosen mode are sent (the planner ignores the rest anyway). */
export function buildRequest(s: WizState): DxRequest {
  const o = s.options;
  const common: DxOptions = { restore_timestamps: o.restore_timestamps, verify_hashes: true, timezone: o.timezone, category_by: o.category_by };
  const per: Record<string, DxOptions> = {
    tree: { include_deleted: o.include_deleted, include_recovered: o.include_recovered, include_carved: o.include_carved, include_slack: o.include_slack, expand_containers: o.expand_containers },
    category: { category_layout: o.category_layout, include_deleted: o.include_deleted, include_recovered: o.include_recovered, include_carved: o.include_carved, expand_containers: o.expand_containers, app_data: o.app_data, app_data_formats: o.app_data ? o.app_data_formats : [] },
    deleted: { category_layout: o.category_layout, include_recovered: o.include_recovered, deleted_db_records: o.deleted_db_records, app_data_formats: o.app_data_formats },
    carved: { carved_split_partial: o.carved_split_partial, carved_duplicates: o.carved_duplicates, include_slack: o.include_slack },
  };
  const f: DxFilters = {};
  for (const [k, v] of Object.entries(s.filters)) {
    if (v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length)) continue;
    (f as Record<string, unknown>)[k] = v;
  }
  const out: DxOutput = { ...s.output, dest: s.output.dest.trim(), password: s.output.kind === 'zip' && s.output.password ? s.output.password : null, split_gb: s.output.kind === 'zip' ? s.output.split_gb : null };
  return { mode: s.mode, scope: buildScope(s), filters: f, options: { ...common, ...per[s.mode] }, output: out, title: s.title.trim() || 'Data export' };
}

/** Rough check of a server-side destination path typed in a browser (the server validates again). */
export function destProblem(dest: string, casePath?: string | null): string | null {
  const d = dest.trim();
  if (!d) return 'Choose the destination folder.';
  const abs = /^\//.test(d) || /^[A-Za-z]:[\\/]/.test(d) || /^\\\\[^\\]+\\[^\\]+/.test(d);
  if (!abs) return 'Enter an absolute path (for example D:\\Exports\\Case-12 or /mnt/exports/case-12).';
  if (/[<>"|?*]/.test(d.replace(/^[A-Za-z]:/, '').replace(/^\\\\\?\\/, ''))) return 'The path contains characters Windows does not allow (< > " | ? *).';
  if (casePath) {
    const norm = (p: string) => p.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
    const c = norm(casePath); const x = norm(d);
    if (x === c || x.startsWith(`${c}/`)) return 'The export must not be written inside the case folder — choose a folder outside it.';
  }
  return null;
}
