// API client for the Encryption & Credentials view (analyser/features/crypto_credentials.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

type QV = string | number | boolean | null | undefined;

export interface CryptoTool {
  tool: string; category: string; category_label?: string; evidence_of: string[];
  first_seen?: number | null; last_seen?: number | null; artifact_count: number; disclaimer: string;
  note?: string; evidence_id?: number; artifact_id?: number;
}
export interface RecoveryKey {
  artifact_id: number; title: string; key_id?: string | null; protector?: string; source_kind?: string;
  recovery_key?: string; key_sha256?: string; file?: string; item_id: number; in_unlock_store?: boolean;
}
export interface CredentialRow {
  artifact_id: number; type: string; ts?: number | null; title: string; data: Record<string, unknown>;
  file?: string; item_id: number;
}
export interface EncryptedFile {
  item_id: number; name: string; vpath: string; ext: string; mime?: string; size?: number; reason: string; how_to_open: string;
}
export interface CryptoSummary {
  counts: Record<string, number>;
  encrypted_files: { items: number };
  anti_forensics: { total: number; by_category: Record<string, string[]> };
  note: string;
}

async function req<T>(cid: string, path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json', ...(init?.body ? { 'Content-Type': 'application/json' } : {}) };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/cases/${encodeURIComponent(cid)}${path}`, { headers, ...init });
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError(0, 'Cannot reach the analyser service. Is it running?');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

function qs(p: Record<string, QV>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== null && v !== '' && v !== false) u.set(k, String(v));
  return u.toString() ? `?${u}` : '';
}

export const cryptoSummary = (cid: string, evidence_id?: number) => req<CryptoSummary>(cid, `/crypto/summary${qs({ evidence_id })}`);
export const cryptoTools = (cid: string, category?: string) => req<{ tools: CryptoTool[]; categories: Record<string, string>; catalogue_version: string }>(cid, `/crypto/tools${qs({ category })}`);
export const cryptoRecoveryKeys = (cid: string) => req<{ recovery_keys: RecoveryKey[]; note: string }>(cid, '/crypto/recovery-keys');
export const cryptoCredentials = (cid: string, p: { kind?: string; q?: string; page?: number; page_size?: number } = {}) => req<{ credentials: CredentialRow[]; total: number; page: number; page_size: number }>(cid, `/crypto/credentials${qs(p)}`);
export const cryptoEncryptedFiles = (cid: string, p: { q?: string; page?: number; page_size?: number } = {}) => req<{ files: EncryptedFile[]; total: number; facets: Record<string, number>; note: string }>(cid, `/crypto/encrypted-files${qs(p)}`);
export const useRecoveryKey = (cid: string, aid: number, note?: string) => req<{ ok: boolean; value_stored: boolean; note: string }>(cid, `/crypto/recovery-keys/${aid}/use`, { method: 'POST', body: JSON.stringify({ note }) });
export const cryptoDecrypt = (cid: string, body: { artifact_id: number; password: string; reveal?: boolean }) => req<{ ok: boolean; unsupported?: boolean; reason?: string; revealed?: boolean; result?: Record<string, unknown>; note?: string }>(cid, '/crypto/decrypt', { method: 'POST', body: JSON.stringify(body) });
