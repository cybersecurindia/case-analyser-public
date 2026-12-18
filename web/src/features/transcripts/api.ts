// Client for speech-to-text transcripts and video key frames (analyser/features/transcripts.py). All DERIVED.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export const NOTICE = 'Automatic transcript — verify against the audio';

export interface TranscriptSegment {
  seq: number;
  start: number;
  end: number;
  text: string;
  avg_logprob: number | null;
  no_speech_prob: number | null;
  /** exp(avg log-prob), 0..1 — a model score, not a calibrated probability */
  confidence: number | null;
  script: string | null;
  flag: string | null;
  /** UTF-16 offsets of this segment's line in the item's indexed text (for text excerpts) */
  text_start: number | null;
  text_end: number | null;
}

export interface TranscriptInfo {
  item_id: number;
  item_sha256: string | null;
  engine: string;
  engine_version: string | null;
  model: string;
  model_revision: string | null;
  model_sha256: string | null;
  language: string | null;
  language_probability: number | null;
  language_requested: string | null;
  duration: number | null;
  secs: number | null;
  segments: number;
  avg_confidence: number | null;
  created_at: number;
  created_by: string | null;
  detail: Record<string, unknown>;
  stale: boolean;
  indexed: boolean | null;
}

export interface Keyframe { seq: number; t: number; width: number | null; height: number | null; score: number | null; method: string | null }

export interface ItemTranscript {
  item_id: number;
  media: 'audio' | 'video' | null;
  notice: string;
  derived: true;
  transcript: TranscriptInfo | null;
  segments: TranscriptSegment[];
  keyframes: Keyframe[];
  terms: string[];
  hits: number[];
}

export interface ModelInfo { name: string; label: string; installed: boolean; bytes: number; repo: string; revision: string; sha256: string; default: boolean }

export interface TranscriptStatus {
  available: boolean;
  engine: { name: string; version: string; ctranslate2: string } | null;
  decoder: string | null;
  models: ModelInfo[];
  default_model: string;
  languages: Record<string, string>;
  notice: string;
  hint: string | null;
  cpu_count: number;
  default_threads: number;
  media_items: number;
  video_items: number;
  transcribed: number;
  audio_seconds: number;
  keyframed: number;
  job: { id: number; status: string; phase: string | null; done: number; total: number; message: string | null } | null;
}

export interface RunRequest {
  item_ids?: number[];
  filter?: { q?: string; filters?: Record<string, unknown> };
  model?: string;
  language?: string;
  candidates?: string[];
  threads?: number;
  transcribe?: boolean;
  keyframes?: boolean;
  keyframe_method?: 'scene' | 'uniform';
  interval?: number;
  max_frames?: number;
  redo?: boolean;
  download?: boolean;
}

const c = (cid: string) => `${API_BASE}/cases/${encodeURIComponent(cid)}`;

async function call<T>(method: string, url: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

export const transcriptsApi = {
  status: (cid: string) => call<TranscriptStatus>('GET', `${c(cid)}/transcripts/status`),
  item: (cid: string, id: number, q?: string) =>
    call<ItemTranscript>('GET', `${c(cid)}/items/${id}/transcript${q ? `?q=${encodeURIComponent(q)}` : ''}`),
  run: (cid: string, body: RunRequest) => call<{ job_id: number; items: number }>('POST', `${c(cid)}/transcripts/run`, body),
  download: (cid: string, model: string) => call<{ job_id: number }>('POST', `${c(cid)}/transcripts/models/${encodeURIComponent(model)}/download`),
  keyframeUrl: (cid: string, id: number, seq: number) => `${c(cid)}/items/${id}/keyframes/${seq}`,
};

export const tk = {
  status: (cid: string) => ['case', cid, 'transcripts', 'status'] as const,
  item: (cid: string, id: number, q?: string) => ['case', cid, 'item', id, 'transcript', q || ''] as const,
};

/** 75.3 -> "01:15.3", 3725 -> "1:02:05" */
export function fmtTs(t: number, precise = true): string {
  const s = Math.max(0, t);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const ss = precise && h === 0 ? sec.toFixed(1).padStart(4, '0') : String(Math.floor(sec)).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${String(m).padStart(2, '0')}:${ss}`;
}

const LANG: Record<string, string> = { hi: 'Hindi', en: 'English', ur: 'Urdu', bn: 'Bengali', pa: 'Punjabi', mr: 'Marathi', gu: 'Gujarati', ta: 'Tamil', te: 'Telugu', kn: 'Kannada', ml: 'Malayalam', ne: 'Nepali' };
export const langName = (code: string | null | undefined) => (code ? LANG[code] || code.toUpperCase() : 'Unknown');

const AUDIO_EXT = new Set(['opus', 'ogg', 'oga', 'm4a', 'aac', 'mp3', 'wav', 'amr', 'awb', '3ga', 'flac', 'wma', 'aif', 'aiff', 'caf', 'mka', 'weba', 'ac3', 'gsm', 'spx']);
const VIDEO_EXT = new Set(['mp4', 'm4v', 'mov', '3gp', '3g2', 'mkv', 'webm', 'avi', 'wmv', 'flv', 'mpg', 'mpeg', 'ts', 'mts', 'm2ts', 'vob', 'ogv', 'asf']);

/** 'audio' | 'video' | null for an item (same rule as the server). */
export function mediaKind(d: { category?: string | null; mime?: string | null; ext?: string | null; is_dir?: boolean }): 'audio' | 'video' | null {
  if (d.is_dir) return null;
  const mime = (d.mime || '').toLowerCase();
  const ext = (d.ext || '').toLowerCase();
  if (d.category === 'Video' || mime.startsWith('video/') || VIDEO_EXT.has(ext)) return 'video';
  if (d.category === 'Audio' || mime.startsWith('audio/') || AUDIO_EXT.has(ext)) return 'audio';
  return null;
}
