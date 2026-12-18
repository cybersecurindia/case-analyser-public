// API client for digital signatures (analyser/features/signing.py) and the user-supplied legal wording
// (analyser/features/signing_texts.py).
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import { req, cpath } from '../exports/api';

export interface CertInfo {
  subject: string; subject_cn: string | null; issuer: string; issuer_cn: string | null; serial: string;
  not_before: string; not_after: string; expired: boolean; sha256: string; key_usage: string[]; is_ca: boolean;
  self_signed: boolean; signing_capable: boolean;
}
export interface TokenCert extends CertInfo { cert_id: string; cert_label: string | null }
export interface Token { slot: number; label: string; manufacturer: string; model: string; serial: string; protected_auth: boolean; certificates: TokenCert[]; error?: string }
export interface SigningConfig { pkcs11_module: string; tsa_url: string; tsa_enabled: boolean; reason: string; location: string; pfx_path: string }
export interface SigningStatus {
  libraries: { pyhanko: string | null; pkcs11: string | null; certvalidator: string | null; can_sign: boolean; can_use_tokens: boolean };
  config: SigningConfig; module_exists: boolean; anchors: number;
  known_modules: { vendor: string; paths: { path: string; exists: boolean }[] }[];
  notes: { revocation: string; pfx: string };
}
export type SignerSpec =
  | { kind: 'pkcs11'; module?: string; token_label?: string; slot?: number; cert_id?: string; protected_auth?: boolean }
  | { kind: 'pfx'; path?: string };
export interface SignRecord {
  id: number; kind: 'pades' | 'cms'; level: string; purpose: string; source_file: string; source_sha256: string;
  output_file: string; output_sha256: string; signer_subject: string | null; signer_issuer: string | null; signer_serial: string | null;
  cert_sha256: string | null; cert_not_after: string | null; source_kind: string; token: string | null; tsa_url: string | null;
  reason: string | null; location: string | null; signed_at: number; signed_by: string | null;
}
export interface CaseFile { file: string; bytes: number; modified: number; pdf: boolean; signature: boolean; signed_output: boolean; signatures: number[] }
export type Verdict = 'valid' | 'valid_untrusted' | 'invalid' | 'error' | 'unsigned';
export interface SignatureCheck {
  field?: string; verdict: Verdict; summary: string; intact: boolean; valid: boolean; trusted: boolean; signer?: CertInfo | null;
  signing_time?: string | null; timestamp?: { time: string | null; intact: boolean; valid: boolean; trusted: boolean; tsa: string | null } | null;
  chain?: CertInfo[]; notes: string[]; coverage?: string | null; modification_level?: string | null; covers_whole_file?: boolean;
}
export interface VerifyResult { kind: 'pdf' | 'cms'; sha256: string; bytes: number; signatures: SignatureCheck[]; anchors: number; overall: Verdict; file?: string; signature_file?: string | null }
export interface TrustCert extends CertInfo { kind: 'anchors' | 'intermediates' }
export interface LegalText { key: string; title: string; used_in: string; text: string; placeholder: string; is_placeholder: boolean }

async function upload<T>(path: string, fd: FormData): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  let res: Response;
  try { res = await fetch(API_BASE + path, { method: 'POST', headers, body: fd }); } catch { throw new ApiError(0, 'Cannot reach the analyser service. Is it running?'); }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

export const signingApi = {
  status: () => req<SigningStatus>('GET', '/signing/status'),
  saveConfig: (b: Partial<SigningConfig>) => req<SigningConfig>('PUT', '/signing/config', b),
  tokens: (module?: string) => req<{ module: string; tokens: Token[] }>('POST', '/signing/tokens', { module }),
  trust: () => req<{ items: TrustCert[] }>('GET', '/signing/trust'),
  addTrust: (file: File, kind: 'anchors' | 'intermediates') => { const fd = new FormData(); fd.append('file', file); fd.append('kind', kind); return upload<{ added: TrustCert[] }>('/signing/trust', fd); },
  removeTrust: (sha: string) => req<{ removed: string }>('DELETE', `/signing/trust/${sha}`),
  verifyUpload: (file: File, signature?: File | null) => { const fd = new FormData(); fd.append('file', file); if (signature) fd.append('signature', signature); return upload<VerifyResult>('/signing/verify', fd); },
  files: (cid: string) => req<{ files: CaseFile[]; records: SignRecord[] }>('GET', `${cpath(cid)}/signing/files`),
  sign: (cid: string, b: { file: string; mode: 'pades' | 'cms'; signer: SignerSpec; pin: string; reason?: string; location?: string; timestamp?: boolean }) =>
    req<{ id: number; level: string; output_file: string; output_sha256: string; signer: CertInfo }>('POST', `${cpath(cid)}/signing/sign`, b),
  manifest: (cid: string, b: { signer: SignerSpec; pin: string; timestamp?: boolean }) =>
    req<{ id: number; manifest_file: string; manifest_sha256: string; signature_file: string; signature_sha256: string; signer: CertInfo; exports_listed: number }>('POST', `${cpath(cid)}/signing/manifest`, b),
  verify: (cid: string, file: string, signature?: string) => req<VerifyResult>('POST', `${cpath(cid)}/signing/verify`, { file, signature }),
  texts: () => req<{ items: LegalText[] }>('GET', '/court-texts'),
  saveTexts: (b: Record<string, string>) => req<{ items: LegalText[] }>('PUT', '/court-texts', b),
};
