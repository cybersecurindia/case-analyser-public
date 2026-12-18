// API client for peer review / QA (analyser/features/qa_review.py).
import { req, cpath } from '../exports/api';
import type { CertInfo, SignerSpec, VerifyResult } from '../signing/api';

export type Answer = 'yes' | 'no' | 'na';
export type QaVerdict = 'verified' | 'disputed' | 'query' | 'response';
export type Conclusion = 'approved' | 'approved_with_comments' | 'not_approved';
export interface HistoryRow { id: number; verdict?: QaVerdict; answer?: Answer; comment: string | null; at: string; by: string | null; review_id?: number; finding_sha256?: string }
export interface QaCounts { verified: number; disputed: number; query: number; not_reviewed: number; changed: number }
export interface QaFinding {
  id: number; title: string | null; missing: boolean; significance: string | null; vpath: string | null; sha256: string | null;
  created_by: string | null; content_sha256: string | null; verdict: QaVerdict | null; changed_since_review: boolean; history: HistoryRow[];
}
export interface QaReview {
  id: number; title: string; status: 'open' | 'signed_off'; reviewer: string | null; designation: string | null;
  conclusion: Conclusion | null; conclusion_label: string | null; signoff_comment: string | null; signed_off_at: string | null;
  opened_at: string; opened_by: string | null; report_id: number | null; report_files: { format: string; file: string; sha256: string }[] | null;
  statement_sha256: string | null; has_signature: boolean; signature_file: string | null; signer: CertInfo | null; self_review: boolean;
  checklist: { key: string; text: string; answer: Answer | null; comment: string | null; history: HistoryRow[] }[];
  findings: QaFinding[]; counts: QaCounts; checklist_answered: number; checklist_total: number; finding_examiners: string[];
}
export type QaSummary = Pick<QaReview, 'id' | 'title' | 'status' | 'reviewer' | 'designation' | 'conclusion' | 'conclusion_label' | 'opened_at' | 'opened_by' | 'signed_off_at' | 'report_id' | 'counts' | 'checklist_answered' | 'checklist_total' | 'has_signature' | 'statement_sha256' | 'self_review'> & { findings: number };
export interface FindingQaStatus { verdict: QaVerdict; label: string; review_id: number; review_status: string; by: string | null; at: string; comment: string | null; changed_since_review: boolean }

const base = (cid: string) => `${cpath(cid)}/qa`;

export const qaApi = {
  list: (cid: string) => req<{ reviews: QaSummary[]; open_review: number | null }>('GET', base(cid)),
  get: (cid: string, id: number) => req<QaReview>('GET', `${base(cid)}/reviews/${id}`),
  open: (cid: string, b: { title?: string; report_id?: number | null; reviewer?: string; designation?: string; finding_ids?: number[] }) => req<QaReview>('POST', `${base(cid)}/reviews`, b),
  answer: (cid: string, id: number, b: { key: string; answer: Answer; comment?: string }) => req<QaReview>('POST', `${base(cid)}/reviews/${id}/checklist`, b),
  verdict: (cid: string, id: number, fid: number, b: { verdict: QaVerdict; comment?: string }) => req<QaReview>('POST', `${base(cid)}/reviews/${id}/findings/${fid}`, b),
  signoff: (cid: string, id: number, b: { reviewer: string; designation: string; conclusion: Conclusion; comment?: string; sign?: { signer: SignerSpec; pin: string; timestamp?: boolean } }) =>
    req<{ statement_sha256: string; dsc_signed: boolean; review: QaReview }>('POST', `${base(cid)}/reviews/${id}/signoff`, b),
  verify: (cid: string, id: number) => req<{ hash_ok?: boolean; overall: string; statement_sha256?: string; signature?: VerifyResult }>('GET', `${base(cid)}/reviews/${id}/verify`),
  findingStatus: (cid: string) => req<{ items: Record<string, FindingQaStatus> }>('GET', `${base(cid)}/finding-status`),
  checklist: () => req<{ items: { key: string; text: string }[]; default: { key: string; text: string }[] }>('GET', '/qa/checklist'),
  saveChecklist: (b: { items?: { key?: string; text: string }[]; reset?: boolean }) => req<{ items: { key: string; text: string }[] }>('PUT', '/qa/checklist', b),
  reports: (cid: string) => req<{ items: { id: number; title: string; created_at: string }[] }>('GET', `${cpath(cid)}/reports`),
};
