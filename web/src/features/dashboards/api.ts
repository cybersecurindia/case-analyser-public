// API client for dashboards / pivots (analyser/features/dashboards.py).
import { req, cpath } from '../exports/api';
import type { SearchFilters } from '../../api/types';

export type Measure = 'items' | 'emails' | 'messages' | 'bytes' | 'keyword_hits';
export type ChartKind = 'bar' | 'stacked' | 'line' | 'heat';
export interface PivotSpec {
  measure: Measure; rows: string | null; cols: string | null; chart: ChartKind;
  scope?: { q?: string; filters?: SearchFilters } | null; keyword_list?: number | null; top?: number;
}
export interface PivotAxis { key: string; label: string; total: number }
export interface Pivot {
  spec: PivotSpec; measure: Measure; measure_label: string; row_dim: string | null; col_dim: string | null;
  row_label: string | null; col_label: string | null; rows: PivotAxis[]; cols: PivotAxis[]; values: number[][];
  grand_total: number; rows_omitted: number; cols_omitted: number; multi_valued: boolean; time_basis: string; took_ms: number;
}
export interface Saved { id: number; name: string; spec: PivotSpec; created_at: string; created_by: string | null }
export interface Options { measures: { key: Measure; label: string }[]; dimensions: { key: string; label: string }[]; keyword_lists: { id: number; name: string }[] }

const b = (cid: string) => `${cpath(cid)}/dashboards`;
export const dashApi = {
  options: (cid: string) => req<Options>('GET', `${b(cid)}/options`),
  pivot: (cid: string, s: PivotSpec) => req<Pivot>('POST', `${b(cid)}/pivot`, s),
  drill: (cid: string, spec: PivotSpec, row?: string | null, col?: string | null) =>
    req<{ q: string; filters: SearchFilters; exact: boolean; truncated: boolean; count?: number }>('POST', `${b(cid)}/drill`, { spec, row, col }),
  list: (cid: string) => req<{ items: Saved[] }>('GET', b(cid)),
  create: (cid: string, name: string, spec: PivotSpec) => req<Saved>('POST', b(cid), { name, spec }),
  update: (cid: string, id: number, body: { name?: string; spec?: PivotSpec }) => req<Saved>('PUT', `${b(cid)}/${id}`, body),
  remove: (cid: string, id: number) => req<{ deleted: number }>('DELETE', `${b(cid)}/${id}`),
  png: (cid: string, png_base64: string, title: string, spec: PivotSpec) => req<{ file: string; sha256: string; bytes: number }>('POST', `${b(cid)}/png`, { png_base64, title, spec }),
};
