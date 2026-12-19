// Exhibit / technical details of each evidence source (analyser/features/exhibit.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export interface ExRow { k: string; v: string | null; mono?: boolean }
export type ExPart =
  | { type: 'kv'; title?: string; rows: ExRow[]; source: string }
  | { type: 'table'; title?: string; columns: string[]; rows: (string | null)[][]; mono?: number[]; source: string; empty?: string }
  | { type: 'note'; text: string; tone: 'info' | 'warn' };
export interface ExSection { key: string; title: string; parts: ExPart[] }
export interface Exhibit { evidence_id: number; label: string; kind: string; kind_label: string; sections: ExSection[] }
export interface ExhibitFile { name: string; path: string; url: string; sha256: string; bytes: number; format: string }
export type ExhibitFormat = 'pdf' | 'docx' | 'html';

const c = (cid: string) => `${API_BASE}/cases/${encodeURIComponent(cid)}`;
async function call<T>(method: string, url: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const r = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try { const j = await r.json(); if (j?.detail) msg = String(j.detail); } catch { /* not json */ }
    throw new ApiError(r.status, msg);
  }
  return (await r.json()) as T;
}

export const exhibitApi = {
  one: (cid: string, evidenceId: number) => call<Exhibit>('GET', `${c(cid)}/exhibit/${evidenceId}`),
  /** GET download (browser): rendered on request, audited `report.exhibit`. */
  downloadUrl: (cid: string, fmt: ExhibitFormat, evidenceId?: number | null) =>
    `${c(cid)}/exhibit.${fmt}${evidenceId != null ? `?evidence_id=${evidenceId}` : ''}`,
  /** Written to <case>/exports/ (desktop Save dialog copies it), audited `report.exhibit`. */
  exportFile: (cid: string, fmt: ExhibitFormat, evidenceId?: number | null) =>
    call<ExhibitFile>('POST', `${c(cid)}/exhibit/export`, { format: fmt, evidence_id: evidenceId ?? null }),
};
export const exhibitKey = (cid: string, evidenceId: number) => ['case', cid, 'exhibit', evidenceId] as const;
