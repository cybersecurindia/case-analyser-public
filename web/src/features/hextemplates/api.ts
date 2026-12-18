// Hex-viewer data-structure templates (analyser/features/hextemplates.py). Read-only interpretation of bytes.
import { API_BASE, ApiError, getExaminer } from '../../api/client';

export interface HexTemplateSummary {
  id: string; name: string; category?: string | null; description?: string | null; source?: 'built-in' | 'user' | string;
  applies_at?: string | null; max_size?: number; endian?: string; version?: number;
}
export interface HexTemplateField {
  name: string; depth: number; offset: number; size: number; type?: string; value?: number | string;
  display?: string | null; raw?: string; ok?: boolean; note?: string; error?: string; group?: boolean;
}
export interface HexTemplateResult {
  template: HexTemplateSummary; base: number; length: number; total: number; fields: HexTemplateField[];
  errors: string[]; mismatches: string[]; matches: boolean; notice: string;
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}
const enc = encodeURIComponent;

export const hexTplApi = {
  list: () => req<{ templates: HexTemplateSummary[]; user_dir: string | null; notice: string }>('GET', '/hex-templates'),
  decode: (cid: string, item: number, template: string, offset: number) =>
    req<HexTemplateResult>('GET', `/cases/${enc(cid)}/items/${item}/hex-template?template=${enc(template)}&offset=${offset}`),
  suggest: (cid: string, item: number, offset: number) =>
    req<{ offset: number; suggestions: (HexTemplateSummary & { checked: number })[] }>('GET', `/cases/${enc(cid)}/items/${item}/hex-template-suggest?offset=${offset}`),
  validate: (template: unknown) => req<{ errors: string[] }>('POST', '/hex-templates/validate', { template }),
  save: (template: unknown) => req<{ ok: boolean; id: string; path: string }>('POST', '/hex-templates', { template }),
  remove: (id: string) => req<{ ok: boolean }>('DELETE', `/hex-templates/${enc(id)}`),
};
