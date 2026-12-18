// Disk-image API (docs/IMAGES.md, analyser/features/images.py) + a small mock layer used only while the backend
// endpoints are not available (enable with localStorage 'ca.images.mock' = '1'; never on by default).
import { API_BASE, ApiError, getExaminer } from '../../api/client';

// ------------------------------------------------------------------ types
export type ImageFormat = 'ewf' | 'raw' | 'vmdk' | 'vhdi' | 'qcow' | string;
export type VerifyStatus = 'not_run' | 'running' | 'match' | 'mismatch' | 'no_stored_hash' | 'error';
export type ImageProfile = 'triage' | 'user_first' | 'full' | 'full_carve';
export type StoreProfile = 'all' | 'user' | 'none';

export interface Acquisition {
  md5?: string | null; sha1?: string | null; sha256?: string | null;
  case_number?: string | null; evidence_number?: string | null; examiner?: string | null; notes?: string | null; description?: string | null;
  acquisition_date?: string | number | null; system_date?: string | number | null;
  acquisition_software?: string | null; acquisition_software_version?: string | null; acquisition_os?: string | null;
  model?: string | null; serial_number?: string | null; device_label?: string | null;
  media_type?: string | null; sector_size?: number | null; error_ranges?: [number, number][] | null;
  [k: string]: unknown;
}

export interface ImageVolume {
  id: string; offset: number; size: number; scheme: 'mbr' | 'gpt' | 'none' | 'vss' | string;
  type?: string | null; guid?: string | null; label?: string | null;
  encrypted: 'bitlocker' | 'luks' | null | string; unlocked: boolean;
  /** server label: 'Partition 2 (NTFS)', 'VSS 3 (NTFS 2024-03-01)' */
  display?: string | null;
  fs_type: 'ntfs' | 'fat' | 'exfat' | 'ext' | 'hfs' | 'apfs' | null | string;
  /** set by ingest (evidence_image.volumes): what happened to this volume */
  included?: boolean; processed?: boolean; items?: number; listed_only?: number; deleted?: number; error?: string | null;
}

export interface ImageProbe {
  path: string; format: ImageFormat; size: number; segments: string[]; acquisition: Acquisition; volumes: ImageVolume[];
  stored_hashes?: Hashes; warnings?: string[]; error?: string | null; seconds?: number;
}

export interface Hashes { md5?: string | null; sha1?: string | null; sha256?: string | null }
export interface VerifyResult {
  computed?: Hashes;
  stored?: Hashes;
  per_algorithm?: Record<string, boolean>;
  error?: string | null; seconds?: number | null; bytes?: number | null; read_errors?: unknown[] | null; status?: string;
  started_at?: string | number | null; finished_at?: string | number | null; by?: string | null;
  progress?: number | null; message?: string | null; job_id?: number | null;
  history?: { status: VerifyStatus; at?: string | number | null; by?: string | null; computed?: VerifyResult['computed']; message?: string | null }[];
}

export interface EvidenceImage {
  evidence_id: number; image_path: string; segments: string[]; format: ImageFormat; media_size: number;
  acquisition: Acquisition; verify_status: VerifyStatus; verify_result: VerifyResult | null;
  profile: ImageProfile | string | null; volumes: ImageVolume[];
  stored_hashes?: Hashes; verified_at?: string | null; verification_statement?: string | null;
  verify_job?: { id: number; status: string; message: string | null; done: number; total: number } | null;
  notes?: { scan?: { files?: number; folders?: number; deleted?: number; deleted_total?: number; orphans?: number; ads?: number;
    listed_only?: number; listed_only_total?: number; processed?: number; volumes?: number; profile?: string }; [k: string]: unknown } | null;
  scan_complete?: boolean | null;
  /** optional counts */
  listed_only?: number; deleted?: number; store_natives_profile?: StoreProfile | string | null;
}

export interface FsInfo {
  item_id: number; volume_id: string | null; fs_type: string | null;
  allocated: boolean | number | null; deleted: boolean | number | null;
  mft_entry?: number | null; mft_sequence?: number | null; inode?: number | null; parent_ref?: number | string | null;
  attributes?: number | string[] | string | null; owner_sid?: string | null; resident?: boolean | number | null;
  fn_created?: number | string | null; fn_modified?: number | string | null; fn_accessed?: number | string | null; fn_changed?: number | string | null;
  changed?: number | string | null;
  /** $STANDARD_INFORMATION / inode times (si_*), else the item's own times are used */
  si_created?: number | string | null; si_modified?: number | string | null; si_accessed?: number | string | null;
  created?: number | string | null; modified?: number | string | null; accessed?: number | string | null;
  listed_reason?: string | null;
  image?: { image_path?: string; format?: string; media_size?: number; verify_status?: VerifyStatus } | null;
  volume?: Partial<ImageVolume> & { label?: string | null } | null;
  listed_only?: boolean; processing?: string | null;
}

export interface ImageOptions {
  image_profile: ImageProfile;
  verify_image: boolean;
  include_vss: boolean;
  store_natives_profile: StoreProfile;
  hash_system_files?: boolean;
  bitlocker_keys: string[];
  /** volume ids to process (absent = all) */
  volumes?: string[];
  /** profile full_carve: carving options (features/images/carving.tsx, analyser/features/carving.py) */
  carve_options?: import('./carving').CarveOptions;
}

export const IMAGE_FILTER = 'Disk images (*.E01;*.Ex01;*.S01;*.dd;*.raw;*.img;*.001;*.vmdk;*.vhd;*.vhdx;*.qcow2;*.caarray)';
export const IMAGE_EXT = /\.(e01|ex01|s01|l01|dd|raw|img|001|vmdk|vhd|vhdx|qcow2?|caarray)$/i;  // .caarray = RAID / multi-disk array (features/volarrays)
export const isImagePath = (p: string) => IMAGE_EXT.test(p.trim().replace(/^"|"$/g, ''));

// ------------------------------------------------------------------ transport
const mockOn = () => { try { return localStorage.getItem('ca.images.mock') === '1'; } catch { return false; } };

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (mockOn()) return mock<T>(method, path, body);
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
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

const c = (id: string) => `/cases/${encodeURIComponent(id)}`;

/** null when the evidence is not a disk image (404) or the image feature is not installed. */
async function orNull<T>(p: Promise<T>, also: number[] = []): Promise<T | null> {
  try { return await p; } catch (e) { if (e instanceof ApiError && [404, 405, ...also].includes(e.status)) return null; throw e; }
}

export const imgApi = {
  probe: (path: string) => req<ImageProbe>('POST', '/process/image-probe', { path }),
  /** 400 = evidence exists but is a folder */
  image: (cid: string, evidenceId: number) => orNull(req<EvidenceImage>('GET', `${c(cid)}/evidence/${evidenceId}/image`), [400]),
  verify: (cid: string, evidenceId: number) => req<{ job_id: number }>('POST', `${c(cid)}/evidence/${evidenceId}/verify`, {}),
  fs: (cid: string, itemId: number) => orNull(req<FsInfo>('GET', `${c(cid)}/items/${itemId}/fs`)),
};

// ------------------------------------------------------------------ helpers
export const FORMAT_LABEL: Record<string, string> = {
  ewf: 'EnCase / Expert Witness (E01)', raw: 'Raw (dd)', vmdk: 'VMware disk (VMDK)', vhdi: 'Hyper-V disk (VHD/VHDX)', qcow: 'QEMU disk (QCOW2)',
};
export const fsLabel = (fs: string | null | undefined) => (fs ? ({ ntfs: 'NTFS', fat: 'FAT', exfat: 'exFAT', ext: 'ext2/3/4', hfs: 'HFS+', apfs: 'APFS' }[fs] || fs.toUpperCase()) : 'Unknown');

export function volumeName(v: Pick<ImageVolume, 'id' | 'fs_type' | 'label'> & { display?: string | null; encrypted?: string | null; unlocked?: boolean }): string {
  if (v.display) return v.display;
  const m = /^(p|vss)(\d+)$/.exec(v.id);
  const kind = m?.[1] === 'vss' ? 'VSS' : 'Partition';
  const n = m ? m[2] : v.id;
  const enc = (v as { encrypted?: string | null; unlocked?: boolean }).encrypted;
  const fs = v.fs_type ? fsLabel(v.fs_type) : enc && !(v as { unlocked?: boolean }).unlocked ? `${enc === 'luks' ? 'LUKS' : 'BitLocker'} locked` : 'unknown file system';
  return `${kind} ${Number(n) || n} (${fs})`;
}

/** epoch seconds (float) or ISO string → ISO string for lib/format. */
export function toIso(v: number | string | null | undefined): string | null {
  if (v === null || v === undefined || v === '') return null;
  if (typeof v === 'number') return Number.isFinite(v) ? new Date(v * 1000).toISOString() : null;
  if (/^\d+(\.\d+)?$/.test(v)) return new Date(Number(v) * 1000).toISOString();
  return v;
}

export const flag = (v: boolean | number | null | undefined) => (v === null || v === undefined ? null : !!v);

// ------------------------------------------------------------------ mock (dev only)
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const MOCK_VOLS: ImageVolume[] = [
  { id: 'p1', offset: 1048576, size: 104857600, scheme: 'gpt', type: 'EFI System', label: 'EFI', encrypted: null, unlocked: true, fs_type: 'fat' },
  { id: 'p2', offset: 105906176, size: 255_000_000_000, scheme: 'gpt', type: 'Basic data', label: null, encrypted: null, unlocked: true, fs_type: 'ntfs' },
  { id: 'p3', offset: 255_105_906_176, size: 230_000_000_000, scheme: 'gpt', type: 'Basic data', label: 'DATA', encrypted: 'bitlocker', unlocked: false, fs_type: null },
  { id: 'p4', offset: 485_105_906_176, size: 650_000_000, scheme: 'gpt', type: 'Recovery', label: 'Recovery', encrypted: null, unlocked: true, fs_type: 'ntfs' },
];
const MOCK_ACQ: Acquisition = {
  md5: '9e107d9d372bb6826bd81d3542a419d6', sha1: '2fd4e1c67a2d28fced849ee1bb76e7391b93eb12', sha256: null,
  case_number: 'OSH-2024-017', evidence_number: 'RM/1', examiner: 'DC J. Patel', notes: 'Dell Latitude 5420 — internal NVMe',
  acquisition_date: '2024-03-12T09:41:07Z', system_date: '2024-03-12T09:40:52Z', acquisition_software: 'FTK Imager', acquisition_software_version: '4.7.1.2',
  acquisition_os: 'Windows 10', media_type: 'fixed', sector_size: 512, error_ranges: [],
};
async function mock<T>(method: string, path: string, body?: unknown): Promise<T> {
  await sleep(350);
  if (path === '/process/image-probe') {
    const p = String((body as { path: string }).path);
    if (/missing|nope/i.test(p)) throw new ApiError(400, `Not a readable disk image: ${p}`);
    const raw = /\.(dd|raw|img|001)$/i.test(p);
    return {
      path: p, format: raw ? 'raw' : 'ewf', size: 512_110_190_592,
      segments: raw ? [p] : Array.from({ length: 4 }, (_, i) => p.replace(/01$/i, String(i + 1).padStart(2, '0'))),
      acquisition: raw ? {} : MOCK_ACQ, volumes: MOCK_VOLS,
    } as T;
  }
  const mi = /\/evidence\/(\d+)\/image$/.exec(path);
  if (mi) {
    const id = Number(mi[1]);
    if (id % 2) throw new ApiError(404, 'Not a disk image');
    return {
      evidence_id: id, image_path: 'E:\\Exhibits\\RM-1\\laptop.E01', segments: ['E:\\Exhibits\\RM-1\\laptop.E01', 'E:\\Exhibits\\RM-1\\laptop.E02'],
      format: 'ewf', media_size: 512_110_190_592, acquisition: MOCK_ACQ, verify_status: 'match', profile: 'user_first',
      verify_result: { computed: { md5: MOCK_ACQ.md5!, sha1: MOCK_ACQ.sha1! }, stored: { md5: MOCK_ACQ.md5!, sha1: MOCK_ACQ.sha1! }, finished_at: '2024-03-14T11:02:00Z', by: 'DS Kerr',
        history: [{ status: 'match', at: '2024-03-14T11:02:00Z', by: 'DS Kerr' }] },
      volumes: MOCK_VOLS.map((v) => ({ ...v, included: v.id !== 'p4', processed: v.id === 'p1' || v.id === 'p2', items: v.id === 'p2' ? 412_331 : 41, listed_only: v.id === 'p2' ? 301_220 : 0, deleted: v.id === 'p2' ? 1_874 : 0, error: v.id === 'p3' ? 'BitLocker volume locked — no key supplied' : null })),
      listed_only: 301_220, deleted: 1_874, store_natives_profile: 'user',
    } as T;
  }
  if (/\/verify$/.test(path)) return { job_id: 999 } as T;
  const mf = /\/items\/(\d+)\/fs$/.exec(path);
  if (mf) {
    return {
      item_id: Number(mf[1]), volume_id: 'p2', fs_type: 'ntfs', allocated: false, deleted: true, mft_entry: 88412, mft_sequence: 7, inode: null,
      parent_ref: '5121-3', attributes: ['ARCHIVE', 'HIDDEN'], owner_sid: 'S-1-5-21-3623811015-3361044348-30300820-1013', resident: false,
      created: 1709200000, modified: 1709286400, accessed: 1709290000, changed: 1709286400,
      fn_created: 1709200000, fn_modified: 1709200000, fn_accessed: 1709200000, fn_changed: 1709200000,
      volume: { ...MOCK_VOLS[1] },
    } as T;
  }
  void method;
  throw new ApiError(404, 'mock: not found');
}

/** Stored acquisition hashes: server-normalised `stored_hashes`, else the acquisition dict spellings. */
export function storedHashes(x: { stored_hashes?: Hashes | null; acquisition?: Acquisition | null }): Hashes {
  const a = x.acquisition || {};
  const nested = (a.stored_hashes || a.hashes || {}) as Hashes;
  const s = x.stored_hashes || {};
  return { md5: s.md5 ?? nested.md5 ?? a.md5 ?? null, sha1: s.sha1 ?? nested.sha1 ?? a.sha1 ?? null, sha256: s.sha256 ?? nested.sha256 ?? a.sha256 ?? null };
}
