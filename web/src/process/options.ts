// Processing options model, built-in presets and saved profiles (localStorage).
// Field names map 1:1 onto ingest options (analyser/ingest/options.py, docs/ARCHITECTURE.md).

export type OcrEngine = 'auto' | 'tesseract' | 'rapidocr';

export interface ProcOptions {
  // containers
  expand_archives: boolean;
  use_external_tools: boolean;
  max_depth: number;
  max_members: number;
  max_expand_bytes: number;
  max_ratio: number;
  // OCR
  ocr: boolean;
  ocr_images: boolean;
  ocr_langs: string;
  ocr_engine: OcrEngine;
  ocr_max_pages: number;
  ocr_timeout: number;
  // content & storage
  extract_entities: boolean;
  thumbnails: boolean;
  store_natives: boolean;
  // performance (null = one worker per CPU core)
  workers: number | null;
  // mobile extractions: selective decoding (null = every app decoder; else only the listed decoder names)
  mobile_apps: string[] | null;
  // finalise-step features (offline models; slow)
  transcribe: boolean;
  translate: boolean;
  // keychain secrets (GrayKey / Elcomsoft keychain files): false = masked + SHA-256 only
  include_secrets: boolean;
  // two-phase processing: first results fast, OCR / transcription / translation in phase 2 (analyser/ingest/speed.py)
  two_phase: boolean;
  // targeted processing (analyser/ingest/targeted.py): null = full processing; else only these modules' files
  targeted_modules: string[] | null;
  // disk images in targeted mode: 'full' = full file listing (slower); absent = quick triage (default)
  targeted_listing?: 'quick' | 'full';
}

export const GiB = 1024 ** 3;

export const DEFAULT_OPTIONS: ProcOptions = {
  expand_archives: true,
  use_external_tools: true,
  max_depth: 12,
  max_members: 100_000,
  max_expand_bytes: 20 * GiB,
  max_ratio: 200,
  ocr: true,
  ocr_images: false,
  ocr_langs: 'eng+hin',
  ocr_engine: 'auto',
  ocr_max_pages: 200,
  ocr_timeout: 60,
  extract_entities: true,
  thumbnails: true,
  store_natives: true,
  workers: null,
  mobile_apps: null,
  transcribe: false,
  translate: false,
  include_secrets: false,
  two_phase: false,
  targeted_modules: null,
};

export interface Profile {
  id: string;
  name: string;
  description: string;
  builtin?: boolean;
  options: ProcOptions;
}

export const PRESETS: Profile[] = [
  {
    id: 'default', name: 'Default', builtin: true,
    description: 'Balanced: expand every container, OCR scanned documents, copy natives into the case.',
    options: { ...DEFAULT_OPTIONS },
  },
  {
    id: 'triage', name: 'Fast triage', builtin: true,
    description: 'Quick look: index only (natives stay at the source), no OCR, no thumbnails, shallower nesting.',
    options: { ...DEFAULT_OPTIONS, store_natives: false, ocr: false, ocr_images: false, thumbnails: false, max_depth: 6 },
  },
  {
    id: 'full', name: 'Full with OCR', builtin: true,
    description: 'Thorough: OCR scanned documents and pictures/screenshots, deeper nesting, more pages per document.',
    options: { ...DEFAULT_OPTIONS, ocr: true, ocr_images: true, max_depth: 16, ocr_max_pages: 500, ocr_timeout: 120 },
  },
];

const KEY = 'cp.profiles.v1';
const LAST = 'cp.profile.last';

export function loadProfiles(): Profile[] {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || '[]') as Profile[];
    return raw.filter((p) => p && p.id && p.name).map((p) => ({ ...p, builtin: false, options: { ...DEFAULT_OPTIONS, ...p.options } }));
  } catch { return []; }
}

export function saveProfiles(list: Profile[]) {
  try { localStorage.setItem(KEY, JSON.stringify(list.filter((p) => !p.builtin))); } catch { /* ignore */ }
}

export function lastProfileId(): string {
  try { return localStorage.getItem(LAST) || 'default'; } catch { return 'default'; }
}
export function setLastProfileId(id: string) {
  try { localStorage.setItem(LAST, id); } catch { /* ignore */ }
}

export function sameOptions(a: ProcOptions, b: ProcOptions): boolean {
  const norm = (v: unknown) => (Array.isArray(v) ? JSON.stringify([...v].sort()) : v);
  return (Object.keys(DEFAULT_OPTIONS) as (keyof ProcOptions)[]).every((k) => norm(a[k]) === norm(b[k]));
}

/** Options sent with POST /cases/{c}/evidence (passwords and notes are per source/session, never in profiles). */
export function toIngestOptions(o: ProcOptions, passwords: string[], notes?: string): Record<string, unknown> {
  const out: Record<string, unknown> = { ...o, passwords };
  if (o.workers === null) delete out.workers;
  if (o.mobile_apps === null || o.mobile_apps === undefined) delete out.mobile_apps;
  if (!o.targeted_modules || !o.targeted_modules.length) { delete out.targeted_modules; delete out.targeted_listing; }
  if (out.targeted_listing === undefined) delete out.targeted_listing;
  if (notes && notes.trim()) out.notes = notes.trim();
  return out;
}

export function parsePasswords(s: string): string[] {
  return s.split(/\r?\n/).map((x) => x.replace(/\s+$/, '')).filter((x) => x.length > 0);
}

/** Short human summary of a profile's effect, used on the review step and in tooltips. */
export function optionsSummary(o: ProcOptions): string[] {
  const out: string[] = [];
  if (o.targeted_modules && o.targeted_modules.length) out.push(`Targeted: ${o.targeted_modules.map((m) => (m === 'remote_access' ? 'Remote access' : m)).join(', ')} (other files listed only${o.targeted_listing === 'full' ? ', full file listing' : ''})`);
  out.push(o.store_natives ? 'Self-contained (natives copied)' : 'Index only (natives stay at source)');
  out.push(o.expand_archives ? `Expand containers (depth ${o.max_depth})` : 'Containers not expanded');
  if (o.ocr || o.ocr_images) out.push(`OCR ${[o.ocr ? 'scans' : '', o.ocr_images ? 'pictures' : ''].filter(Boolean).join(' + ')} (${o.ocr_langs})`);
  else out.push('No OCR');
  if (o.extract_entities) out.push('Entities');
  if (o.thumbnails) out.push('Thumbnails');
  if (o.mobile_apps) out.push(o.mobile_apps.length ? `Decoders limited to: ${o.mobile_apps.join(', ')}` : 'No mobile app decoders');
  if (o.transcribe) out.push('Speech-to-text');
  if (o.two_phase) out.push('First results fast (two-phase)');
  if (o.translate) out.push('Machine translation');
  if (o.include_secrets) out.push('Keychain secrets stored in clear');
  out.push(o.workers ? `${o.workers} workers` : 'All CPU cores');
  return out;
}
