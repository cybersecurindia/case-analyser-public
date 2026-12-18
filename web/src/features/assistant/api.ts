// Offline AI assistant API (analyser/features/assistant.py). Everything returned is AI-GENERATED text: an
// investigative aid, never evidence. Show DISCLAIMER wherever an answer is shown.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export const DISCLAIMER = 'AI-generated — investigative aid, not evidence';

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

export interface LlmModel {
  id: string; name: string; params: string; licence: string; repo: string; revision: string; size: number; files: string[];
  pinned_sha256: string; installed: boolean; recommended: boolean; note: string | null; ram_gb: number | null; attribution: string;
  sha256?: string; install?: { status: 'running' | 'done' | 'failed'; done?: number; total?: number; error?: string };
}
export interface AiCapabilities {
  available: boolean; engine: { name: string; version: string; gpu: boolean } | null; models: LlmModel[]; installed: string[];
  default_model: string | null; models_dir: string; disclaimer: string; disclaimer_long: string; hint: string | null;
  params: Record<string, number>;
}
export interface Citation { label: string; item_id: number; artifact_ids: number[] }
export type SentenceStatus = 'supported' | 'weak' | 'unsupported' | 'no_answer';
export interface Sentence { text: string; citations: Citation[]; status: SentenceStatus; problems: string[]; support: number | null }
export interface Source {
  label: string; item_id: number; artifact_ids: number[]; kind: string | null; origin: string | null; title: string | null;
  vpath: string | null; date: string | null; truncated?: boolean; chars: number; sha256: string; text: string;
}
export type RunKind = 'ask' | 'summary_conversation' | 'summary_items' | 'summary_person';
export interface RunSummary {
  id: number; kind: RunKind; question: string | null; scope: Record<string, unknown>; lang: string; status: string;
  job_id: number | null; supported: number | null; flagged: number | null; model_id: string | null; model_name: string | null;
  model_sha256: string | null; engine: string | null; params: Record<string, unknown>; prompt_tokens: number | null;
  completion_tokens: number | null; seconds: number | null; tokens_per_s: number | null; error: string | null;
  created_at: string | null; created_by: string | null; finished_at: string | null; sources_note: string | null;
  disclaimer: string; ai_generated: true;
}
export interface Run extends RunSummary {
  sources: Source[]; sentences: Sentence[]; checked_text: string | null; verify_method: string | null;
  answer_raw: string | null; answer_sha256: string | null; prompt: string | null; prompt_sha256: string | null;
}
export interface Note {
  id: number; run_id: number; label: string; title: string; text: string; sentences: Sentence[]; excluded: Sentence[];
  cited_items: number[]; comment: string | null; created_at: string | null; created_by: string | null;
}
export type SummaryTarget = 'conversation' | 'items' | 'person';
export interface SummaryBody {
  target: SummaryTarget; conversation_key?: string; item_ids?: number[]; identifier?: string; person_id?: number;
  focus?: string; lang?: 'auto' | 'en' | 'hi'; model?: string;
}

const c = (id: string) => `/cases/${encodeURIComponent(id)}/assistant`;

export const aiApi = {
  capabilities: () => request<AiCapabilities>('GET', '/assistant/capabilities'),
  install: (mid: string) => request<{ status: string }>('POST', `/assistant/models/${encodeURIComponent(mid)}/install`),
  ask: (cid: string, b: { question: string; lang?: string; model?: string }) =>
    request<{ run_id: number; job_id: number; disclaimer: string }>('POST', `${c(cid)}/ask`, b),
  summarise: (cid: string, b: SummaryBody) => request<{ run_id: number; job_id: number; disclaimer: string }>('POST', `${c(cid)}/summarise`, b),
  runs: (cid: string, page = 1) => request<{ total: number; items: RunSummary[] }>('GET', `${c(cid)}/runs?page=${page}`),
  run: (cid: string, id: number) => request<Run>('GET', `${c(cid)}/runs/${id}`),
  notes: (cid: string) => request<{ items: Note[]; label: string }>('GET', `${c(cid)}/notes`),
  saveNote: (cid: string, b: { run_id: number; title?: string; comment?: string }) => request<Note>('POST', `${c(cid)}/notes`, b),
  deleteNote: (cid: string, id: number) => request<{ deleted: number }>('DELETE', `${c(cid)}/notes/${id}`),
  /** Plain-text export (audited); returned as a Blob for download. */
  exportText: async (cid: string, id: number): Promise<Blob> => {
    const headers: Record<string, string> = {};
    const ex = getExaminer();
    if (ex) headers['X-Examiner'] = ex;
    const r = await fetch(`${API_BASE}${c(cid)}/runs/${id}/export`, { headers });
    if (!r.ok) throw new ApiError(r.status, `${r.status} ${r.statusText}`);
    return r.blob();
  },
};

export const KIND_LABEL: Record<RunKind, string> = {
  ask: 'Question', summary_conversation: 'Conversation summary', summary_items: 'Items summary', summary_person: 'Person summary',
};
