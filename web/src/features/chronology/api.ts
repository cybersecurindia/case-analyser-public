// API client for the fact chronology (analyser/features/chronology.py).
import { req, cpath } from '../exports/api';

export type Precision = 'exact' | 'day' | 'month' | 'approx';
export type FactStatus = 'agreed' | 'disputed' | 'under_review';
export type FactSignificance = 'key' | 'supporting' | 'background';

export interface Fact {
  id: number; ts: string | null; date_local: string | null; zone: string | null; precision: Precision;
  description: string; significance: FactSignificance; status: FactStatus; issues: string[]; notes: string | null;
  source: 'manual' | 'finding'; created_at: string; created_by: string | null; updated_at: string | null; updated_by: string | null;
  people: { name: string; entity_id: number | null }[]; finding_ids: number[]; item_ids: number[];
  findings: { id: number; title: string; item_id?: number; vpath?: string; sha256?: string; missing?: boolean }[];
  items: { id: number; name: string; vpath?: string; sha256?: string; missing?: boolean }[];
  display_date: string; day: string;
}
export interface FactBody {
  date?: string | null; zone?: string | null; precision?: Precision; description?: string; significance?: FactSignificance;
  status?: FactStatus; people?: string[]; issues?: string[]; notes?: string | null; finding_ids?: number[]; item_ids?: number[];
}
export interface FactList {
  total: number; all: number; items: Fact[]; people: { name: string; count: number }[]; issues: { name: string; count: number }[];
  counts: Record<FactStatus, number>;
}
export interface Proposal {
  finding_id: number; title: string; ts: string | null; date_basis: string | null; description: string; people: string[];
  significance: FactSignificance; item_ids: number[]; vpath?: string; sha256?: string;
}
export interface FactFilters { person?: string; issue?: string; status?: string; significance?: string }

const base = (cid: string) => `${cpath(cid)}/chronology`;

export const chronoApi = {
  list: (cid: string, f: FactFilters = {}) => req<FactList>('GET', `${base(cid)}/facts`, undefined, { ...f }),
  create: (cid: string, b: FactBody) => req<Fact>('POST', `${base(cid)}/facts`, b),
  update: (cid: string, id: number, b: FactBody) => req<Fact>('PUT', `${base(cid)}/facts/${id}`, b),
  remove: (cid: string, id: number) => req<{ deleted: number }>('DELETE', `${base(cid)}/facts/${id}`),
  proposals: (cid: string) => req<{ items: Proposal[] }>('GET', `${base(cid)}/proposals`),
  fromFindings: (cid: string, ids: number[]) => req<{ items: Fact[] }>('POST', `${base(cid)}/from-findings`, { finding_ids: ids }),
  people: (cid: string) => req<{ items: string[] }>('GET', `${base(cid)}/people`),
  export: (cid: string, b: { format: 'docx' | 'pdf' | 'xlsx'; filters?: Record<string, unknown>; title?: string; timezone?: string }) =>
    req<{ file: string; sha256: string; bytes: number; format: string; facts: number }>('POST', `${base(cid)}/export`, b),
  findings: (cid: string) => req<{ items: { id: number; title: string; significance: string }[] }>('GET', `${cpath(cid)}/findings`, undefined, { page_size: 2000 }),
};
