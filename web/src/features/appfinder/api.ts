// API client for the unknown-app decoder ("Possible app data") — analyser/features/app_finder.py.
// Contract: scratchpad appfinder-contract.md. Results are CANDIDATES (heuristic guesses about what an unknown
// SQLite table holds) and never evidence until the examiner accepts them; accept / reject / run are audited
// server-side and refused on read-only cases (preview only computes).
import { useQuery } from '@tanstack/react-query';
import { cpath, req } from '../exports/api';

export type AfKind = 'chat' | 'call' | 'contact' | 'location' | 'web' | 'transaction' | 'other';
export type AfStatus = 'new' | 'accepted' | 'rejected';

export interface AfJoin { column: string; ref_table: string; ref_key: string; display: string[]; from?: number | null }
export interface AfTsField { column: string; format: string; tz?: string }
export interface AfDirection { column: string; outgoing: (string | number)[]; missed?: (string | number | null)[] }
export interface AfFields {
  ts?: AfTsField | null; text?: string | null; sender?: string | null; recipient?: string | null; direction?: AfDirection | null;
  conversation?: string | null; lat?: string | null; lon?: string | null; duration?: string | null; number?: string | null;
  name?: string | null; url?: string | null; title?: string | null; amount?: string | null; counterparty?: string | null;
  media?: string | null;
  [k: string]: unknown;
}
export interface AfMapping { table: string; joins?: AfJoin[]; fields: AfFields; [k: string]: unknown }

/** A reason is a sentence, or {text|reason, weight?}. */
export type AfReason = string | { text?: string; reason?: string; weight?: number; [k: string]: unknown };

export interface AfCandidate {
  id: number; item_id: number; db_table: string; kind: AfKind; confidence: number; mapping: AfMapping;
  reasons: AfReason[]; sample?: AfRow[]; row_count: number; app_guess?: string | null; status: AfStatus;
  decided_by?: string | null; decided_at?: string | null; definition_id?: number | string | null; engine_version?: string | null;
  /** denormalised item fields (optional) */
  item_name?: string | null; vpath?: string | null; item?: { id?: number; name?: string; vpath?: string; sha256?: string | null } | null;
  decision_reason?: string | null; decision_note?: string | null; item_vpath?: string | null; notes?: string[]; artifacts?: number | null; mapping_edited?: boolean; app_name?: string | null; artifacts_added?: number | null;
  [k: string]: unknown;
}
export interface AfColumn {
  name?: string; column?: string; type?: string; detected?: string; detected_type?: string; declared_type?: string;
  examples?: unknown[]; confidence?: number; distinct?: number; nulls?: number; [k: string]: unknown;
}
/** A decoded preview row: the mapping's field names, plus rowid and (optionally) per-field raw values / errors. */
export interface AfRow { rowid?: number; [k: string]: unknown }
export interface AfTableInfo { name: string; columns: (string | { name: string; type?: string })[]; row_count?: number }
export interface AfDetail extends AfCandidate {
  columns?: AfColumn[]; profile?: AfColumn[] | { columns?: AfColumn[] }; preview?: AfRow[] | { rows?: AfRow[] };
  tables?: AfTableInfo[]; formats?: string[]; recovered?: AfRow[]; preview_error?: string | null;
  joins_found?: AfJoin[]; mapping_detected?: AfMapping; scores?: Record<string, number>;
}
export interface AfList { total: number; items: AfCandidate[]; counts?: Record<string, number> }
export interface AfListQuery { status?: string; kind?: string; min_confidence?: number | string; item_id?: number | string; page?: number; page_size?: number }
export interface AfAcceptBody { mapping?: AfMapping; kind?: AfKind; app_name?: string; save_definition?: boolean }
export interface AfAcceptResult {
  artifacts_added: number; definition_id?: number | string | null;
  conversations?: (string | { key: string; title?: string })[]; [k: string]: unknown;
}

const base = (cid: string) => `${cpath(cid)}/app-finder`;

export const afApi = {
  list: (cid: string, q: AfListQuery = {}) => req<AfList>('GET', `${base(cid)}/candidates`, undefined, { ...q }),
  get: (cid: string, id: number) => req<AfDetail>('GET', `${base(cid)}/candidates/${id}`),
  preview: (cid: string, id: number, mapping: AfMapping, kind?: AfKind) =>
    req<{ rows?: AfRow[]; items?: AfRow[]; recovered?: AfRow[]; errors?: string[]; [k: string]: unknown } | AfRow[]>('POST', `${base(cid)}/candidates/${id}/preview`, { mapping, kind }),
  accept: (cid: string, id: number, b: AfAcceptBody) => req<AfAcceptResult>('POST', `${base(cid)}/candidates/${id}/accept`, b),
  reject: (cid: string, id: number, reason?: string) => req<{ ok?: boolean; [k: string]: unknown }>('POST', `${base(cid)}/candidates/${id}/reject`, { reason: reason || undefined }),
  run: (cid: string, itemIds?: number[]) => req<{ job_id?: number; id?: number; [k: string]: unknown }>('POST', `${base(cid)}/run`, itemIds?.length ? { item_ids: itemIds } : {}),
};

export const afKey = (cid: string, ...rest: unknown[]) => ['case', cid, 'app-finder', ...rest];

/** Number of NEW candidates (rail "More views" badge, Overview card). Silent: older backends have no endpoint. */
export function useAppFinderNew(cid: string | undefined) {
  return useQuery({
    queryKey: afKey(cid || '', 'new-count'),
    queryFn: () => afApi.list(cid!, { status: 'new', page_size: 1 }),
    enabled: !!cid, retry: false, staleTime: 60_000, meta: { silent: true },
    select: (d) => d.total,
  });
}

// ------------------------------------------------------------------ normalisers (tolerant of small shape changes)
export const colName = (c: AfColumn) => String(c.name ?? c.column ?? '');
const TRIVIAL_TAGS = new Set(['int', 'empty', 'zero', 'bool']);
/** Detected type: the engine's role when given, else the time format, else the dominant value tag. */
export function colType(c: AfColumn): string {
  const v = c.detected ?? c.detected_type ?? c.role ?? c.type;
  if (v) return String(v);
  const ts = c.ts as { format?: string } | null | undefined;
  if (ts?.format) return `time (${ts.format})`;
  const tags = (c.tags || {}) as Record<string, number>;
  const top = Object.entries(tags).filter(([t]) => !t.startsWith('ts:') && !TRIVIAL_TAGS.has(t)).sort((a, b) => b[1] - a[1])[0];
  if (top && top[1] >= 0.3) return top[0];
  const types = (c.types || {}) as Record<string, number>;
  const tt = Object.entries(types).sort((a, b) => b[1] - a[1])[0];
  return tt && tt[1] ? tt[0] : '';
}
/** Confidence of the detected type (0..1) when the engine gives one. */
export function colConf(c: AfColumn): number | null {
  if (typeof c.confidence === 'number') return c.confidence;
  const ts = c.ts as { fraction?: number } | null | undefined;
  if (!(c.detected ?? c.detected_type ?? c.role) && typeof ts?.fraction === 'number') return ts.fraction;
  const t = colType(c);
  if (TRIVIAL_TAGS.has(t)) return null;
  const tags = (c.tags || {}) as Record<string, number>;
  return typeof tags[t] === 'number' ? tags[t] : null;
}
export function columnsOf(d: AfDetail | undefined): AfColumn[] {
  if (!d) return [];
  if (Array.isArray(d.columns)) return d.columns;
  if (Array.isArray(d.profile)) return d.profile;
  if (d.profile && Array.isArray(d.profile.columns)) return d.profile.columns;
  return [];
}
export function previewOf(d: AfDetail | undefined): AfRow[] {
  if (!d) return [];
  if (Array.isArray(d.preview)) return d.preview;
  if (d.preview && Array.isArray(d.preview.rows)) return d.preview.rows;
  return d.sample || [];
}
export function rowsOfPreview(r: Awaited<ReturnType<typeof afApi.preview>> | undefined): AfRow[] {
  if (!r) return [];
  if (Array.isArray(r)) return r;
  return (r.rows || r.items || []) as AfRow[];
}
/** Look-up tables for the join editor: the engine's list when given, else what the found / mapped joins name. */
export function tablesOf(d: AfDetail | undefined, m: AfMapping | undefined): AfTableInfo[] {
  if (!d) return [];
  if (Array.isArray(d.tables) && d.tables.length) return d.tables;
  const by = new Map<string, Set<string>>();
  for (const j of [...(d.joins_found || []), ...(d.mapping_detected?.joins || []), ...(d.mapping?.joins || []), ...(m?.joins || [])]) {
    if (!j?.ref_table) continue;
    const s = by.get(j.ref_table) || new Set<string>();
    if (j.ref_key) s.add(j.ref_key);
    for (const x of j.display || []) s.add(x);
    by.set(j.ref_table, s);
  }
  return Array.from(by.entries()).map(([name, cols]) => ({ name, columns: Array.from(cols) }));
}
export const reasonText = (r: AfReason) => (typeof r === 'string' ? r : String(r.text ?? r.reason ?? JSON.stringify(r)));
export const itemPath = (c: AfCandidate) => String(c.item_vpath ?? c.vpath ?? c.item?.vpath ?? c.item_name ?? c.item?.name ?? `item #${c.item_id}`);
export const itemName = (c: AfCandidate) => {
  const n = c.item_name ?? c.item?.name;
  if (n) return String(n);
  const p = itemPath(c);
  return p.split(/[/\\]/).pop() || p;
};
