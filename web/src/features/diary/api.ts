// API client for the case diary / examination record (analyser/features/diary.py).
import { req, cpath } from '../exports/api';

export type DiaryKind = 'note' | 'step' | 'observation' | 'decision' | 'communication' | 'handling' | 'correction';
export interface DiaryEntry {
  id: number; recorded_at: string; author: string | null; kind: DiaryKind; kind_label: string; activity_at: string | null; late_entry: boolean;
  text: string; corrects: number | null; corrected_by: number[]; entry_hash: string; prev_hash: string;
  refs: { items?: { id: number; vpath: string; sha256: string | null }[]; findings?: { id: number; title: string }[]; evidence?: { id: number; label: string }[] };
}
export interface DiaryList { items: DiaryEntry[]; total: number; head: { id: number; hash: string } | null; kinds: { value: DiaryKind; label: string }[] }
export interface DiaryVerify { status: 'ok' | 'broken'; entries: number; head_hash: string | null; head_id: number | null; breaks: { entry_id: number; reason: string }[] }

const base = (cid: string) => `${cpath(cid)}/diary`;

export const diaryApi = {
  list: (cid: string, f: { kind?: string; q?: string } = {}) => req<DiaryList>('GET', base(cid), undefined, f),
  add: (cid: string, b: { kind: DiaryKind; text: string; activity_at?: string; item_ids?: number[]; finding_ids?: number[]; evidence_ids?: number[]; corrects?: number }) =>
    req<DiaryEntry>('POST', base(cid), b),
  verify: (cid: string) => req<DiaryVerify>('GET', `${base(cid)}/verify`),
  export: (cid: string, b: { format: 'docx' | 'pdf'; timezone?: string }) =>
    req<{ file: string; sha256: string; bytes: number; entries: number; chain_status: string; declaration_is_placeholder: boolean }>('POST', `${base(cid)}/export`, b),
};
