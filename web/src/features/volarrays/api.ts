// RAID / multi-disk arrays (analyser/features/volume_arrays.py). Case Processor only; the reader edition gets 403.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, 'Cannot reach the processing service.');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
    } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

export type ArrayKind = 'auto' | 'md' | 'raid' | 'lvm' | 'ldm';
export interface MemberSpec { image: string | null; volume?: string | null; offset?: number; size?: number; label?: string }
export interface ScanMember extends MemberSpec {
  kind: 'md' | 'lvm' | 'ldm'; group: string; name?: string; role?: number | null; level?: string; raid_disks?: number;
  state?: string; events?: number; version?: string; pv_uuid?: string; disk_guid?: string; partition_type?: string;
}
export interface ScanGroup {
  kind: 'md' | 'lvm' | 'ldm'; id: string; name: string; members: ScanMember[]; complete: boolean;
  missing: number[] | number; note?: string; suggested_descriptor: { name: string; kind: ArrayKind; members: MemberSpec[] };
}
export interface ScanResult { images: { path: string; format?: string; size?: number; error?: string; members: ScanMember[] }[]; groups: ScanGroup[]; note: string }
export interface RaidParams { level: string; chunk: number; layout: string; start_offset: number; near?: number }
export interface RaidCandidate { level: string; chunk: number; layout: string | null; start_offset: number; order: number[]; score: number; evidence: string[] }
export interface RaidTest { tried: number; capped: boolean; candidates: RaidCandidate[]; best_score: number; top_score_ties: number; unique: boolean; note: string }
export interface CreateResult {
  path: string; descriptor: Record<string, unknown>;
  probe: { error?: string; format?: string; size?: number; volumes?: { id: string; display?: string; fs_type?: string | null; error?: string }[] };
}
export interface ArrayEntry { path: string; name?: string; kind?: ArrayKind; members?: MemberSpec[]; created?: string; created_by?: string; error?: string }

export const arraysApi = {
  scan: (paths: string[]) => req<ScanResult>('POST', '/process/arrays/scan', { paths }),
  testRaid: (members: (MemberSpec | null)[], opts: { levels?: string[]; chunks?: number[]; layouts?: string[]; offsets?: number[] } = {}) =>
    req<RaidTest>('POST', '/process/arrays/test-raid', { members, ...opts }),
  list: (cid: string) => req<{ arrays: ArrayEntry[] }>('GET', `/cases/${encodeURIComponent(cid)}/process/arrays`),
  create: (cid: string, body: { name: string; kind: ArrayKind; members: (MemberSpec | null)[]; raid?: RaidParams }) =>
    req<CreateResult>('POST', `/cases/${encodeURIComponent(cid)}/process/arrays`, body),
};
