// Offline machine translation API (analyser/features/translations.py). Every translation is DERIVED data and must be
// shown with DISCLAIMER ("Machine translation — not a certified translation").
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import type { Job, SearchRequest } from '../../api/types';

export const DISCLAIMER = 'Machine translation — not a certified translation';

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
    try {
      const j = await res.json();
      if (j && j.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
    } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

export interface TrSegment {
  s: number; e: number; lang: string | null; t: string; ts: number; te: number;
  model: string | null; status: 'ok' | 'copied' | 'no_model' | 'empty'; via?: string;
}
export interface TrModelRef { id: string; name: string; version: string; sha256: string | null; licence: string; from: string; to: string }
export interface Translation {
  id: number; item_id: number; artifact_id: number | null; field: 'content' | 'message';
  source_lang: string | null; source_langs: string[]; target_lang: string; text: string; segments: TrSegment[];
  models: TrModelRef[]; engine: string | null; status: 'ok' | 'partial' | 'none'; seconds: number | null;
  job_id: number | null; created_at: string | null; created_by: string | null; source_sha256: string;
  source_chars: number; truncated: boolean; disclaimer: string; derived: true; stale?: boolean; source?: string;
}
export interface ItemTranslation {
  item_id: number; lang: string | null; lang_name: string | null; needs_translation: boolean; disclaimer: string;
  disclaimer_long: string; translation: Translation | null; chat_messages: number; messages_translated: number;
  source?: string; source_truncated?: boolean;
}
export interface TrMessage { artifact_id: number; ts: string | null; sender: string | null; chat: string | null; text: string; lang: string | null; translation: Translation | null }
export interface TrModel {
  id: string; from: string; to: string; name: string; version: string; licence: string; attribution: string; url: string;
  installed: boolean; downloadable: boolean; sha256?: string;
  install?: { status: 'running' | 'done' | 'failed'; done?: number; total?: number; error?: string };
}
export interface TrCapabilities {
  available: boolean; engine: { name: string; version: string; sentencepiece: string } | null; models: TrModel[];
  pairs: string[]; models_dir: string; disclaimer: string; disclaimer_long: string; languages: Record<string, string>;
  hint: string | null;
}
export interface RunTranslation {
  item_ids?: number[]; artifact_ids?: number[]; conversation_key?: string; search?: SearchRequest;
  target_lang?: 'en' | 'hi'; source_lang?: string; threads?: number; force?: boolean;
}

const c = (id: string) => `/cases/${encodeURIComponent(id)}`;

export const trapi = {
  capabilities: () => request<TrCapabilities>('GET', '/translations/capabilities'),
  install: (mid: string) => request<{ status: string }>('POST', `/translations/models/${encodeURIComponent(mid)}/install`),
  run: (cid: string, b: RunTranslation) => request<{ job_id: number; disclaimer: string }>('POST', `${c(cid)}/translations/run`, b),
  item: (cid: string, iid: number) => request<ItemTranslation>('GET', `${c(cid)}/items/${iid}/translation`),
  messages: (cid: string, iid: number, page = 1) =>
    request<{ total: number; page: number; page_size: number; items: TrMessage[]; disclaimer: string }>('GET', `${c(cid)}/items/${iid}/translations/messages?page=${page}&page_size=300`),
  artifacts: (cid: string, ids: number[]) =>
    request<{ disclaimer: string; items: Record<string, Translation> }>('GET', `${c(cid)}/translations/artifacts?ids=${ids.join(',')}`),
  conversation: (cid: string, key: string) =>
    request<{ key: string; messages: number; translated: number; disclaimer: string; items: Record<string, Translation> }>('GET', `${c(cid)}/conversations/${key}/translations`),
  matches: (cid: string, q: string, itemIds: number[]) =>
    request<{ disclaimer: string; matched_in: 'translation'; items: Record<string, string> }>('POST', `${c(cid)}/translations/matches`, { q, item_ids: itemIds }),
  job: (cid: string, id: number) => request<Job>('GET', `${c(cid)}/jobs/${id}`),
  cancel: (cid: string, id: number) => request<Job>('POST', `${c(cid)}/jobs/${id}/cancel`),
  exportUrl: (cid: string, tid: number) => `${API_BASE}${c(cid)}/translations/${tid}/export`,
};

export const LANG_NAMES: Record<string, string> = {
  hi: 'Hindi', 'hi-Latn': 'Hindi (romanised)', bn: 'Bengali', mr: 'Marathi', gu: 'Gujarati', pa: 'Punjabi', ta: 'Tamil',
  te: 'Telugu', kn: 'Kannada', ml: 'Malayalam', ur: 'Urdu', or: 'Odia', en: 'English', ne: 'Nepali',
};
export const langName = (l: string | null | undefined) => (l ? LANG_NAMES[l] || l : 'Unknown');
