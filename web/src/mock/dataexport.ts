// In-memory mock of the Data export endpoints (contract: dataexport-contract.md) for `VITE_MOCK=1 npm run dev`.
/* eslint-disable @typescript-eslint/no-explicit-any */
import type { IncomingMessage, ServerResponse } from 'node:http';
import * as F from './fixtures';

type Send = (res: ServerResponse, status: number, body: unknown) => void;
type Read = (req: IncomingMessage) => Promise<any>;

interface MJob { id: number; req: any; started: number; status: string; cancelledAt?: number; files: number; bytes: number; finished?: string }
const jobs: MJob[] = [];
const history: any[] = [];

function plan(b: any) {
  const all = F.items.filter((i) => !i.is_dir);
  const cats = (b?.filters?.categories as string[] | undefined) ?? [];
  const pick = all.filter((i) => !cats.length || cats.includes(i.category));
  const rows = new Map<string, any>();
  const groupOf = (c: string) => F.GROUPS.find(([, cs]) => cs.includes(c))?.[0] ?? 'Other';
  pick.forEach((i, n) => {
    const status = b.mode === 'deleted' && n % 7 === 0 ? 'manifest_only' : n % 23 === 0 ? 'skip' : 'export';
    const k = `${i.category}|${status}`;
    const r = rows.get(k) ?? { group: groupOf(i.category), category: i.category, status, files: 0, bytes: 0 };
    r.files += 1; r.bytes += i.size || 0; rows.set(k, r);
  });
  const counts = [...rows.values()];
  const exp = counts.filter((c) => c.status === 'export');
  const prefix = b.mode === 'tree' ? 'Laptop-HDD/Partition 2 (NTFS)' : b.mode === 'deleted' ? 'Deleted' : b.mode === 'carved' ? 'Carved' : '';
  return {
    files: exp.reduce((s, c) => s + c.files, 0), bytes: exp.reduce((s, c) => s + c.bytes, 0), counts,
    app_data_tables: b.mode === 'category' && b.options?.app_data ? [{ app: 'WhatsApp', table: 'messages', rows: 1243 }, { app: 'Phone', table: 'calls', rows: 310 }] : [],
    skipped: [{ reason: 'Content not available (listed only)', count: counts.filter((c) => c.status === 'skip').reduce((s, c) => s + c.files, 0) }, ...(b.mode === 'deleted' ? [{ reason: 'Overwritten — listed in the manifest only', count: counts.filter((c) => c.status === 'manifest_only').reduce((s, c) => s + c.files, 0) }] : [])].filter((x) => x.count),
    free_space_ok: true, free_bytes: 412_000_000_000, warnings: b.mode === 'carved' ? ['Carved files are fragments recovered by signature; names and times are not original.'] : [],
    sample: pick.slice(0, 20).map((i) => ({ export_rel_path: b.mode === 'tree' ? `${prefix}/${i.vpath.replace(/^[^/]*\//, '')}` : `${prefix ? `${prefix}/` : ''}${groupOf(i.category)}/${i.category}/${i.name}`, original_vpath: i.vpath, status: 'export' })),
  };
}

function progress(j: MJob) {
  const dur = 8000;
  const el = (j.cancelledAt ?? Date.now()) - j.started;
  const f = Math.min(1, el / dur);
  if (j.status === 'running' && f >= 1) {
    j.status = 'done'; j.finished = new Date().toISOString();
    history.unshift({ id: j.id, job_id: j.id, title: j.req.title, mode: j.req.mode, dest: j.req.output.dest, status: 'done', files: j.files, bytes: j.bytes, manifest_sha256: 'ab12'.repeat(16), by: 'DS Kerr', at: j.finished });
  }
  const fd = Math.round(j.files * f); const bd = Math.round(j.bytes * f);
  const it = F.items[(fd % F.items.length)];
  return {
    id: j.id, status: j.status, phase: j.status === 'running' ? 'copy' : j.status,
    progress: { files_done: fd, files_total: j.files, bytes_done: bd, bytes_total: j.bytes, rate_bps: j.bytes / (dur / 1000), eta_s: Math.max(0, (dur - el) / 1000), current: it?.vpath ?? null },
    resumable: j.status === 'cancelled' || j.status === 'failed',
    result: j.status === 'done' || j.status === 'cancelled' ? {
      dest: `${j.req.output.dest}/${j.req.title}`, manifest: 'manifest.csv', summary_pdf: 'export_summary.pdf', manifest_sha256: 'ab12'.repeat(16),
      exported: fd, manifest_only: 3, skipped: [{ reason: 'Content not available (listed only)', count: 2 }], verified: fd, mismatched: 0,
      counts: plan(j.req).counts,
    } : null,
    message: j.status === 'cancelled' ? 'Cancelled by examiner' : null,
  };
}

/** Returns true when the request was handled. */
export async function dataExportMock(rest: string, method: string, req: IncomingMessage, res: ServerResponse, send: Send, read: Read): Promise<boolean> {
  let m: RegExpMatchArray | null;
  if (!rest.startsWith('/data-export')) return false;
  if (rest === '/data-export/plan' && method === 'POST') { send(res, 200, plan(await read(req))); return true; }
  if (rest === '/data-export/start' && method === 'POST') {
    const b = await read(req); const p = plan(b);
    const j: MJob = { id: 9000 + jobs.length + 1, req: b, started: Date.now(), status: 'running', files: p.files, bytes: p.bytes };
    jobs.push(j); send(res, 200, { job_id: j.id }); return true;
  }
  if ((m = rest.match(/^\/data-export\/jobs\/(\d+)(\/cancel|\/resume)?$/))) {
    const j = jobs.find((x) => x.id === Number(m![1]));
    if (!j) { send(res, 404, { detail: 'job not found' }); return true; }
    if (m[2] === '/cancel') { j.status = 'cancelled'; j.cancelledAt = Date.now(); }
    if (m[2] === '/resume') { j.status = 'running'; j.started = Date.now() - ((j.cancelledAt ?? Date.now()) - j.started); j.cancelledAt = undefined; }
    send(res, 200, progress(j)); return true;
  }
  if (rest === '/data-export/history') { jobs.forEach(progress); send(res, 200, history); return true; }
  return false;
}
