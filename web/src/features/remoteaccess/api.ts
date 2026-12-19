// API client for Remote access & file transfers (analyser/features/remote_access.py). Owner: RA-CORE.
import { cpath, req } from '../exports/api';

export type Confidence = 'high' | 'medium' | 'low';
export type Found = 'found' | 'found_deleted' | 'trace_only' | 'not_found' | 'unknown';

export interface RaSource {
  artifact_id: number; item_id: number; log_path?: string | null; locator?: string | null; line?: number | null;
  raw_line?: string | null; source?: string | null; time_basis?: string | null; app?: string | null;
}
export interface RaSession {
  id: number; evidence_id: number; evidence?: string | null; app: string; platform?: string | null; direction: string;
  local_id?: string | null; remote_id?: string | null; remote_name?: string | null; remote_ip?: string | null;
  remote_port?: number | null; user?: string | null; session_type?: string | null; auth?: string | null;
  start_utc?: number | null; end_utc?: number | null; start_iso?: string | null; end_iso?: string | null;
  duration_s?: number | null; start_raw?: string | null; time_basis?: string | null; utc_basis?: string | null;
  tz_name?: string | null; sources: RaSource[]; merge_rule?: string | null; inferred?: boolean;
  inference_rule?: string | null; transfers?: number;
}
export interface RaMatchBrief { item_id: number; rule: string; confidence: Confidence; detail?: string | null; deleted: boolean; overwrite?: string | null }
export interface RaTransfer {
  id: number; evidence_id: number; evidence?: string | null; artifact_id?: number | null; session_id?: number | null;
  session_rule?: string | null; app: string; platform?: string | null; direction: string; file_name?: string | null;
  src_path?: string | null; dst_path?: string | null; folder?: string | null; files_count?: number | null;
  size?: number | null; ts_utc?: number | null; ts_iso?: string | null; ts_raw?: string | null; time_basis?: string | null;
  utc_basis?: string | null; status?: string | null; method?: string | null; inferred: boolean;
  inference_rule?: string | null; sources: RaSource[]; found: Found; found_note?: string | null;
  best_confidence?: Confidence | null; notes: string[]; matched?: RaMatchBrief | null; match_count?: number;
}
export interface RaMatch {
  transfer_id: number; item_id?: number | null; artifact_id?: number | null; rule: string; rule_label: string;
  confidence: Confidence; detail?: string | null; ts?: number | null; ts_iso?: string | null; deleted: boolean;
  overwrite?: string | null; item?: { name: string; vpath: string; evidence?: string | null } | null;
  record?: { type: string; title?: string | null; item_id: number } | null;
}
export interface RaLead {
  id?: number; kind: string; label: string; evidence_id: number; evidence?: string | null; session_id?: number | null;
  artifact_id?: number | null; item_id?: number | null; ts?: number | null; ts_iso?: string | null;
  delta_s?: number | null; title: string; detail: Record<string, unknown>;
}
export interface RaTool {
  artifact_id: number; item_id: number; evidence_id: number; evidence?: string | null; app: string; platform?: string | null;
  version?: string | null; install_path?: string | null; package?: string | null; local_id?: string | null;
  flags: Record<string, unknown>; fact?: string | null; title?: string | null; log_path?: string | null;
}
export interface RaSummary {
  apps: string[]; apps_found: number;
  sessions: { total: number; incoming: number; outgoing: number; unknown: number };
  transfers: { total: number; to_this_device: number; from_this_device: number; unknown: number; inferred: number };
  files_not_found: number; files_deleted: number; fraud_leads: number; zone_unknown: number;
  evidence: { evidence_id: number; label?: string | null; records: number }[];
  live?: boolean; stale?: boolean; run?: { id: number; at: number; actor?: string | null; trigger?: string; version?: string; params: Record<string, number> } | null;
  params?: Record<string, number>; version: string; lead_note: string; inferred_note: string;
  rules: Record<string, { label: string; confidence: Confidence }>; lead_kinds: Record<string, string>;
}
export interface RaRaw { item_id: number; name: string; vpath: string; available: boolean; line?: number | null; total_lines?: number; note?: string; lines: { n: number; text: string; hit: boolean }[] }
export interface RaTransferFilters { evidence_id?: number; app?: string; direction?: string; found?: string; confidence?: string; inferred?: string; q?: string; session_id?: number }

type Q = Record<string, string | number | boolean | undefined | null>;
const base = (cid: string) => `${cpath(cid)}/remote-access`;

export const raApi = {
  summary: (cid: string, evidence_id?: number) => req<RaSummary>('GET', `${base(cid)}/summary`, undefined, { evidence_id }),
  sessions: (cid: string, p: { evidence_id?: number; app?: string; direction?: string; q?: string } = {}) =>
    req<{ sessions: RaSession[]; total: number }>('GET', `${base(cid)}/sessions`, undefined, p as Q),
  session: (cid: string, id: number) => req<{ session: RaSession; transfers: RaTransfer[]; leads: RaLead[] }>('GET', `${base(cid)}/sessions/${id}`),
  transfers: (cid: string, p: RaTransferFilters = {}) =>
    req<{ transfers: RaTransfer[]; total: number }>('GET', `${base(cid)}/transfers`, undefined, p as Q),
  transfer: (cid: string, id: number) => req<{ transfer: RaTransfer; matches: RaMatch[]; session: RaSession | null }>('GET', `${base(cid)}/transfers/${id}`),
  leads: (cid: string, evidence_id?: number) => req<{ leads: RaLead[]; total: number; note: string }>('GET', `${base(cid)}/leads`, undefined, { evidence_id }),
  tools: (cid: string, evidence_id?: number) => req<{ tools: RaTool[] }>('GET', `${base(cid)}/tools`, undefined, { evidence_id }),
  raw: (cid: string, item_id: number, line?: number | null, context = 6) => req<RaRaw>('GET', `${base(cid)}/raw`, undefined, { item_id, line: line ?? undefined, context }),
  rebuild: (cid: string, params: Record<string, number>) => req<{ job_id: number; result: Record<string, number> }>('POST', `${base(cid)}/rebuild`, params, { wait: 1 }),
};
