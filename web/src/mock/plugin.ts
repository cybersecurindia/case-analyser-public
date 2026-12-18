// Vite dev-server plugin that serves an in-memory mock of docs/API.md (VITE_MOCK=1 npm run dev).
/* eslint-disable @typescript-eslint/no-explicit-any */
import type { Plugin } from 'vite';
import type { IncomingMessage, ServerResponse } from 'node:http';
import * as F from './fixtures';
import { dataExportMock } from './dataexport';
import type { Facet, ItemSummary, Job, SearchFilters, SearchRequest } from '../api/types';

const { items, getItem, entities, artifacts, comms, tags, keywordLists, jobs, audit, cases, evidence, summary } = F;

function send(res: ServerResponse, status: number, body: unknown, type = 'application/json') {
  res.statusCode = status;
  res.setHeader('Content-Type', type);
  res.end(typeof body === 'string' || Buffer.isBuffer(body) ? body : JSON.stringify(body));
}
async function readBody(req: IncomingMessage): Promise<any> {
  const chunks: Buffer[] = [];
  for await (const c of req) chunks.push(c as Buffer);
  const s = Buffer.concat(chunks).toString('utf8');
  try { return s ? JSON.parse(s) : {}; } catch { return {}; }
}
const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

// ---------------- jobs simulation ----------------
const jobStart = new Map<number, number>();
function tickJob(j: Job): Job {
  const st = jobStart.get(j.id);
  if (st === undefined || j.status !== 'running') return j;
  const el = (Date.now() - st) / 1000;
  const dur = j.kind === 'ingest' ? 14 : 4;
  const total = j.kind === 'ingest' ? 1843 : 2;
  if (el >= dur) {
    Object.assign(j, { status: 'done', phase: 'done', done: total, total, message: 'Completed', finished_at: new Date().toISOString() });
    if (j.kind === 'export') j.result = { file: `export_${j.id}.zip`, count: 42, bytes: 18_400_000 };
    if (j.kind === 'ingest') { const ev = evidence.find((e) => e.id === (j.params as any)?.evidence_id); if (ev) { ev.status = 'done'; ev.item_count = total; ev.total_bytes = 2_300_000_000; } }
  } else if (j.kind === 'ingest') {
    const phase = el < 2 ? 'scan' : el < 11 ? 'process' : 'finalise';
    const done = phase === 'scan' ? 0 : phase === 'process' ? Math.floor(((el - 2) / 9) * total) : total;
    Object.assign(j, { phase, done, total: phase === 'scan' ? 0 : total, message: phase === 'scan' ? 'Walking source folder…' : phase === 'process' ? `Expanding containers · ${Math.floor(el * 37)} nested members` : 'Dedup, threading, near-duplicates…' });
  } else {
    Object.assign(j, { phase: 'run', done: Math.floor((el / dur) * total), total, message: 'Working…' });
  }
  return j;
}
function startJob(kind: string, params: any): Job {
  const j: Job = { id: jobs.length + 1, kind, status: 'running', phase: 'queued', done: 0, total: 0, message: 'Queued', params, result: null, started_at: new Date().toISOString(), finished_at: null };
  jobs.push(j); jobStart.set(j.id, Date.now());
  return j;
}

// ---------------- search ----------------
const SIZE_BANDS: [string, string, number, number][] = [
  ['0-10240', '< 10 KB', 0, 10240], ['10240-1048576', '10 KB – 1 MB', 10240, 1048576],
  ['1048576-104857600', '1 – 100 MB', 1048576, 104857600], ['104857600-', '> 100 MB', 104857600, Infinity],
];
const yearOf = (it: F.MockItem) => (it.doc_time || it.mtime || '').slice(0, 4);

function parseQuery(q: string, f: SearchFilters): { terms: string[]; f: SearchFilters; error?: string } {
  const terms: string[] = []; const nf: SearchFilters = { ...f };
  if ((q.match(/"/g) || []).length % 2) return { terms, f: nf, error: 'Unbalanced quotes in query' };
  const toks = q.match(/(\w+:"[^"]+"|"[^"]+"|\S+)/g) || [];
  for (const raw of toks) {
    const m = raw.match(/^(\w+):(.+)$/);
    const val = m ? m[2].replace(/^"|"$/g, '') : '';
    if (m && m[1] === 'ext') nf.ext = [...(nf.ext || []), val.toLowerCase()];
    else if (m && (m[1] === 'cat' || m[1] === 'category')) nf.category = [...(nf.category || []), val];
    else if (m && m[1] === 'from') nf.from = [...(nf.from || []), val];
    else if (m && m[1] === 'to') nf.to = [...(nf.to || []), val];
    else if (m && m[1] === 'custodian') nf.custodian = [...(nf.custodian || []), val];
    else if (m && m[1] === 'status') nf.status = [...(nf.status || []), val];
    else if (m && m[1] === 'after') nf.date_from = val;
    else if (m && m[1] === 'before') nf.date_to = val;
    else if (m && m[1] === 'tag') { const t = tags.find((x) => x.name.toLowerCase() === val.toLowerCase()); if (t) nf.tag = [...(nf.tag || []), t.id]; }
    else if (m && m[1] === 'dup' && val === 'no') nf.hide_duplicates = true;
    else if (/^size[<>]/.test(raw)) { /* ignore in mock */ }
    else if (['AND', 'OR', 'NOT'].includes(raw)) { /* mock: implicit */ }
    else terms.push(raw.replace(/^(name|content|meta):/, '').replace(/^"|"$/g, '').replace(/[()]/g, ''));
  }
  return { terms: terms.filter(Boolean), f: nf };
}
function termRe(t: string) { return F.termRegex(t.endsWith('*') ? t : t); }

function matches(it: F.MockItem, terms: string[], f: SearchFilters, includeDirs: boolean): boolean {
  if (it.is_dir && !includeDirs && f.parent_id === undefined) return false;
  const inArr = <T,>(a: T[] | undefined, v: T) => !a || !a.length || a.includes(v);
  if (!inArr(f.category, it.category)) return false;
  if (!inArr(f.group, F.GROUP_OF[it.category])) return false;
  if (!inArr(f.ext, it.ext)) return false;
  if (!inArr(f.custodian, it.custodian ?? '')) return false;
  if (!inArr(f.evidence, it.evidence_id)) return false;
  if (!inArr(f.status, it.status)) return false;
  if (!inArr(f.ids, it.id)) return false;
  if (!inArr(f.year, yearOf(it))) return false;
  if (f.tag?.length && !f.tag.every((t) => it.tags.some((x) => x.id === t))) return false;
  if (f.entity?.length && !f.entity.every((e) => it.entity_ids.includes(e))) return false;
  if (f.entity_type?.length && !it.entity_ids.some((id) => f.entity_type!.includes(entities[id - 1].type))) return false;
  if (f.keyword?.length && !f.keyword.some((k) => it.kw[k])) return false;
  if (f.keyword_list?.length && !keywordLists.filter((l) => f.keyword_list!.includes(l.id)).some((l) => l.terms.some((t) => it.kw[t.id]))) return false;
  if (f.parent_id !== undefined && it.parent_id !== f.parent_id) return false;
  if (f.family_id !== undefined && it.family_id !== f.family_id) return false;
  if (f.near_dup_group !== undefined && it.near_dup_group !== f.near_dup_group) return false;
  if (f.thread_id !== undefined && (it.email as any)?.thread_id !== f.thread_id) return false;
  if (f.hide_duplicates && it.is_duplicate) return false;
  if (f.ext_mismatch && !it.ext_mismatch) return false;
  if (f.in_archive !== undefined && (it.archive_depth > 0) !== f.in_archive) return false;
  if (f.has_text && !it.text) return false;
  if (f.from?.length && !f.from.some((x) => it.email?.from?.toLowerCase().includes(x.toLowerCase()))) return false;
  if (f.to?.length && !f.to.some((x) => it.email?.to.some((t) => t.toLowerCase().includes(x.toLowerCase())))) return false;
  if (f.size_min !== undefined && (it.size ?? 0) < f.size_min) return false;
  if (f.size_max !== undefined && (it.size ?? 0) >= f.size_max) return false;
  const dt = (f.date_field === 'mtime' ? it.mtime : f.date_field === 'sent_at' ? it.email?.sent_at : it.doc_time || it.mtime) || '';
  if (f.date_from && (!dt || dt < f.date_from)) return false;
  if (f.date_to && (!dt || dt.slice(0, f.date_to.length) > f.date_to)) return false;
  for (const t of terms) { const re = termRe(t); if (!re.test(it.text) && !re.test(it.name) && !re.test(it.email?.subject || '')) return false; }
  return true;
}
function snippetFor(it: F.MockItem, terms: string[]): string | undefined {
  if (!terms.length) return undefined;
  const src = it.text || it.email?.subject || it.name;
  const re = termRe(terms[0]); const m = re.exec(src);
  const start = m ? Math.max(0, m.index - 60) : 0;
  let s = esc(src.slice(start, start + 170).replace(/\s+/g, ' '));
  for (const t of terms) s = s.replace(termRe(esc(t)), (x) => `<mark>${x}</mark>`);
  return (start > 0 ? '… ' : '') + s + ' …';
}
const facet = (vals: string[], label?: (v: string) => string): Facet[] => {
  const m = new Map<string, number>(); vals.forEach((v) => v && m.set(v, (m.get(v) || 0) + 1));
  return [...m.entries()].sort((a, b) => b[1] - a[1]).map(([value, count]) => ({ value, count, ...(label ? { label: label(value) } : {}) }));
};
function doSearch(req: SearchRequest) {
  const t0 = Date.now();
  const p = parseQuery(req.q || '', req.filters || {});
  if (p.error) return { total: 0, took_ms: 1, page: 1, page_size: req.page_size || 100, items: [], query_error: p.error };
  const res = items.filter((it) => matches(it, p.terms, p.f, !!req.include_dirs));
  const sort = req.sort || { field: 'doc_time', dir: 'desc' };
  const key = (it: F.MockItem): any => {
    switch (sort.field) {
      case 'name': return it.name.toLowerCase(); case 'size': return it.size ?? -1; case 'mtime': return it.mtime || '';
      case 'category': return it.category; case 'ext': return it.ext; case 'hits': return Object.values(it.kw).reduce((a, b) => a + b, 0);
      case 'score': return p.terms.reduce((s, t) => s + (it.text.match(termRe(t)) || []).length, 0);
      default: return it.doc_time || it.mtime || '';
    }
  };
  res.sort((a, b) => { const x = key(a), y = key(b); return (x < y ? -1 : x > y ? 1 : 0) * (sort.dir === 'asc' ? 1 : -1); });
  const page = req.page || 1; const ps = Math.min(req.page_size || 100, 1000);
  const kwIds = [...(p.f.keyword || []), ...keywordLists.filter((l) => p.f.keyword_list?.includes(l.id)).flatMap((l) => l.terms.map((t) => t.id))];
  const out: ItemSummary[] = res.slice((page - 1) * ps, page * ps).map((it) => ({
    ...summary(it), snippet: snippetFor(it, p.terms), score: p.terms.length ? p.terms.reduce((s, t) => s + (it.text.match(termRe(t)) || []).length, 0) : undefined,
    hit_count: kwIds.length ? kwIds.reduce((s, k) => s + (it.kw[k] || 0), 0) : undefined,
  }));
  const facets = req.facets === false ? undefined : {
    category: facet(res.map((i) => i.category)), group: facet(res.map((i) => F.GROUP_OF[i.category])), ext: facet(res.map((i) => i.ext)).slice(0, 30),
    custodian: facet(res.map((i) => i.custodian || '')), status: facet(res.map((i) => i.status)),
    tag: facet(res.flatMap((i) => i.tags.map((t) => String(t.id))), (v) => tags.find((t) => String(t.id) === v)?.name || v),
    year: facet(res.map(yearOf)).sort((a, b) => b.value.localeCompare(a.value)),
    entity_type: facet(res.flatMap((i) => [...new Set(i.entity_ids.map((e) => entities[e - 1].type))])),
    size_band: SIZE_BANDS.map(([v, l, lo, hi]) => ({ value: v, label: l, count: res.filter((i) => (i.size ?? 0) >= lo && (i.size ?? 0) < hi).length })).filter((x) => x.count),
  };
  return { total: res.length, took_ms: Date.now() - t0 + 3, page, page_size: ps, items: out, facets };
}

// ---------------- detail ----------------
function detail(it: F.MockItem) {
  const anc: { id: number; name: string; is_container: boolean }[] = [];
  let p = it.parent_id ? getItem(it.parent_id) : undefined;
  while (p) { anc.unshift({ id: p.id, name: p.name, is_container: p.is_container }); p = p.parent_id ? getItem(p.parent_id) : undefined; }
  const fam = it.family_id ? items.filter((x) => x.family_id === it.family_id && x.id !== it.id) : [];
  const dups = it.sha256 ? items.filter((x) => x.sha256 === it.sha256 && x.id !== it.id) : [];
  const nd = it.near_dup_group ? items.filter((x) => x.near_dup_group === it.near_dup_group && x.id !== it.id) : [];
  const ents = it.entity_ids.map((id) => entities[id - 1]).map((e) => ({ id: e.id, type: e.type, value: e.value, display: e.display, count: Math.max(1, (it.text.split(e.display).length - 1)) }));
  const hits = keywordLists.flatMap((l) => l.terms.filter((t) => it.kw[t.id]).map((t) => ({ keyword_id: t.id, term: t.term, list_id: l.id, list_name: l.name, count: it.kw[t.id], snippet: snippetFor(it, [t.term.replace(/^\/|\/$/g, '')]) ?? null })));
  const { text: _t, near_dup_group: _n, entity_ids: _e, kw: _k, ...rest } = it;
  return { ...rest, tags: [...it.tags], ancestors: anc, family: fam.map(summary), duplicates: dups.map(summary), near_duplicates: nd.map(summary), entities: ents, keyword_hits: hits,
    email: it.email ? { ...it.email, thread_count: items.filter((x) => (x.email as any)?.thread_id === (it.email as any).thread_id).length } : null };
}

function svgImage(id: number, w = 640, h = 480) {
  const hue = (id * 47) % 360;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 640 480"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="hsl(${hue},45%,55%)"/><stop offset="1" stop-color="hsl(${(hue + 60) % 360},40%,25%)"/></linearGradient></defs><rect width="640" height="480" fill="url(#g)"/><circle cx="${200 + (id % 5) * 50}" cy="170" r="70" fill="hsla(${hue},80%,85%,.7)"/><path d="M0 380 L180 250 L320 350 L470 210 L640 360 L640 480 L0 480Z" fill="hsla(${hue},30%,15%,.6)"/><text x="24" y="456" font-family="sans-serif" font-size="22" fill="#fff" opacity=".8">IMG #${id}</text></svg>`;
}
function pdfFor(text: string) {
  const lines = text.split(/\n|(?<=\.)\s/).slice(0, 30).map((l, i) => `BT /F1 11 Tf 56 ${760 - i * 16} Td (${l.replace(/[()\\]/g, '')}) Tj ET`).join('\n');
  const objs = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R] /Count 1 >>', '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>', `<< /Length ${lines.length} >>\nstream\n${lines}\nendstream`, '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'];
  let out = '%PDF-1.4\n'; const offs: number[] = [];
  objs.forEach((o, i) => { offs.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const x = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n${offs.map((o) => String(o).padStart(10, '0') + ' 00000 n \n').join('')}trailer << /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${x}\n%%EOF`;
  return out;
}
function nativeBytes(it: F.MockItem): { body: string | Buffer; type: string } {
  if (it.category === 'Picture') return { body: svgImage(it.id), type: 'image/svg+xml' };
  if (it.category === 'PDF') return { body: pdfFor(it.text || it.name), type: 'application/pdf' };
  if (it.ext === 'html') return { body: `<html><body><h1>${esc(it.name)}</h1><p>${esc(it.text)}</p></body></html>`, type: 'text/html' };
  if (it.email) return { body: `From: ${it.email.from_name} <${it.email.from}>\r\nTo: ${it.email.to.join(', ')}\r\nSubject: ${it.email.subject}\r\nDate: ${it.email.sent_at}\r\n\r\n${it.text}`, type: 'message/rfc822' };
  const head = it.category === 'Word Processing' || it.category === 'Spreadsheet' ? 'PK\u0003\u0004\u0014\u0000\u0006\u0000' : '';
  return { body: Buffer.from(head + (it.text || `binary content of ${it.name}`).repeat(3), 'latin1'), type: it.mime || 'application/octet-stream' };
}

function overview() {
  const files = items.filter((i) => !i.is_dir);
  const byCat = F.GROUPS.flatMap(([g, cs]) => cs.map((c) => { const xs = files.filter((i) => i.category === c); return { category: c, group: g, count: xs.length, bytes: xs.reduce((s, i) => s + (i.size || 0), 0) }; })).filter((x) => x.count);
  const years = facet(files.map(yearOf)).map((f) => ({ year: Number(f.value), count: f.count })).sort((a, b) => a.year - b.year);
  const senders = facet(files.filter((i) => i.email).map((i) => i.email!.from || '')).slice(0, 10).map((f) => ({ address: f.value, name: F.people.find((p) => p.email === f.value)?.name ?? null, count: f.count }));
  const topEnt = [...entities].sort((a, b) => b.itemIds.size - a.itemIds.size).slice(0, 15).map((e) => ({ id: e.id, type: e.type, value: e.value, display: e.display, items: e.itemIds.size }));
  const enc = files.filter((i) => i.status === 'encrypted').length;
  const card = entities.find((e) => e.type === 'card');
  return {
    totals: { items: items.length, files: files.length, containers: files.filter((i) => i.is_container).length, folders: items.length - files.length, bytes: files.reduce((s, i) => s + (i.size || 0), 0),
      emails: files.filter((i) => i.category === 'Email').length, artifacts: artifacts.length, entities: entities.length, duplicates: files.filter((i) => i.is_duplicate).length,
      near_dup_groups: F.NEAR_DUP_GROUPS, tagged: files.filter((i) => i.tags.length).length },
    by_category: byCat, by_status: facet(files.map((i) => i.status)), by_custodian: facet(files.map((i) => i.custodian || '')), by_year: years,
    top_ext: facet(files.map((i) => i.ext)).slice(0, 15), top_senders: senders, top_entities: topEnt,
    insights: [
      { level: 'alert', title: `Card numbers found in ${card?.itemIds.size ?? 0} items`, detail: 'Payment card numbers (Luhn-valid) were detected in document and email text.', action: { view: 'analyse', params: { filters: { entity_type: ['card'] } } } },
      { level: 'warn', title: `${enc} encrypted items could not be examined`, detail: 'No password in the supplied list matched. Add passwords and re-run ingest to expand them.', action: { view: 'analyse', params: { filters: { status: ['encrypted'] } } } },
      { level: 'warn', title: '1 file has an extension that does not match its content', detail: 'holiday.jpg is actually a PDF document.', action: { view: 'analyse', params: { filters: { ext_mismatch: true } } } },
      { level: 'info', title: 'Most active pair: Mara Quinn ↔ Dmitri Sokol', detail: 'Chat messages between the two custodial phones peak in March 2024.', action: { view: 'communications', params: { focus: F.people[1].phone } } },
      { level: 'info', title: `Keyword list 'Drugs & logistics' hit ${keywordLists[0].items} items, mostly Email`, detail: 'Run the keyword matrix to see the breakdown per category.', action: { view: 'analyse', params: { filters: { keyword_list: [1] } } } },
    ],
  };
}

function graph(q: URLSearchParams) {
  const channel = q.get('channel'); const minW = Number(q.get('min_weight') || 1); const focus = q.get('focus');
  const cs = comms.filter((c) => !channel || c.channel === channel);
  const em = new Map<string, any>();
  for (const c of cs) {
    const [a, b] = [c.sender, c.recipient].sort(); const k = a + '|' + b;
    const e = em.get(k) || { source: a, target: b, weight: 0, first: c.ts, last: c.ts, channels: [] as string[] };
    e.weight++; if (c.ts < e.first) e.first = c.ts; if (c.ts > e.last) e.last = c.ts; if (!e.channels.includes(c.channel)) e.channels.push(c.channel);
    em.set(k, e);
  }
  let edges = [...em.values()].filter((e) => e.weight >= minW);
  if (focus) edges = edges.filter((e) => e.source === focus || e.target === focus);
  const count = new Map<string, number>();
  edges.forEach((e) => { count.set(e.source, (count.get(e.source) || 0) + e.weight); count.set(e.target, (count.get(e.target) || 0) + e.weight); });
  const label = (id: string) => F.people.find((p) => p.email === id || p.phone === id)?.name ?? id;
  const nodes = [...count.entries()].map(([id, n]) => ({ id, label: label(id), type: id.includes('@') ? 'email' : 'phone', count: n, custodian_owner: ['Viktor Hale', 'Mara Quinn'].includes(label(id)) }));
  return { nodes, edges };
}

function timeline(q: URLSearchParams) {
  const from = q.get('date_from') || ''; const to = q.get('date_to') || ''; let bucket = q.get('bucket') || 'auto';
  const cat = q.get('category');
  const evs = [
    ...items.filter((i) => !i.is_dir).map((i) => ({ ts: i.doc_time || i.mtime || '', category: i.category })),
    ...artifacts.filter((a) => a.ts).map((a) => ({ ts: a.ts!, category: a.category })),
  ].filter((e) => e.ts && (!from || e.ts >= from) && (!to || e.ts <= (to.length === 10 ? `${to}T99` : to)) && (!cat || cat.split(',').includes(e.category)));
  if (bucket === 'auto') {
    const ts = evs.map((e) => Date.parse(e.ts)); const span = ts.length ? (Math.max(...ts) - Math.min(...ts)) / 86400000 : 0;
    bucket = span > 1500 ? 'year' : span > 90 ? 'month' : span > 4 ? 'day' : 'hour';
  }
  const len = bucket === 'year' ? 4 : bucket === 'month' ? 7 : bucket === 'day' ? 10 : 13;
  const m = new Map<string, any>();
  for (const e of evs) {
    const k = e.ts.slice(0, len); const b = m.get(k) || { t: k, count: 0, by_category: {} as Record<string, number> };
    b.count++; b.by_category[e.category] = (b.by_category[e.category] || 0) + 1; m.set(k, b);
  }
  const fmtT = (k: string) => (len === 4 ? `${k}-01-01T00:00:00Z` : len === 7 ? `${k}-01T00:00:00Z` : len === 10 ? `${k}T00:00:00Z` : `${k}:00:00Z`);
  return { bucket, buckets: [...m.values()].sort((a, b) => a.t.localeCompare(b.t)).map((b) => ({ ...b, t: fmtT(b.t) })) };
}

function paged<T>(arr: T[], q: URLSearchParams, def = 100) {
  const page = Number(q.get('page') || 1); const ps = Number(q.get('page_size') || def);
  return { total: arr.length, items: arr.slice((page - 1) * ps, page * ps) };
}

// ---------------- router ----------------
async function handle(req: IncomingMessage, res: ServerResponse) {
  const url = new URL(req.url || '/', 'http://x');
  const path = url.pathname.replace(/^\/api/, '');
  const q = url.searchParams; const method = req.method || 'GET';
  await new Promise((r) => setTimeout(r, 60 + Math.random() * 120)); // realistic latency
  let m: RegExpMatchArray | null;

  if (path === '/health') return send(res, 200, { ok: true, tool: 'Case Analyser (mock)', version: 'mock', workspace: 'C:\\Cases' });
  if (path === '/cases' && method === 'GET') return send(res, 200, cases);
  if (path === '/cases/open' && method === 'POST') {
    const b = await readBody(req);
    const p = String(b.path || '').replace(/[\\/]case\.db$/i, '');
    const c = cases.find((x) => x.path === p || p.toLowerCase().includes(x.id));
    return c ? send(res, 200, c) : send(res, 404, { detail: `Not a case folder: ${p}` });
  }
  if ((m = path.match(/^\/cases\/[^/]+\/(items\/\d+|report)\/save$/)) && method === 'POST') {
    const b = await readBody(req); return send(res, 200, { path: b.dst, bytes: 1234, sha256: '0'.repeat(64), verified: true });
  }
  if (path === '/cases' && method === 'POST') {
    const b = await readBody(req);
    if (!b.name) return send(res, 400, { detail: 'name is required' });
    const c = { id: String(b.name).toLowerCase().replace(/[^a-z0-9]+/g, '-'), name: b.name, description: b.description ?? null, examiner: b.examiner ?? null, created_at: new Date().toISOString(), items: 0, bytes: 0 };
    cases.push(c); return send(res, 200, c);
  }
  if (!(m = path.match(/^\/cases\/([^/]+)(\/.*)?$/))) return send(res, 404, { detail: 'Not found' });
  const cid = decodeURIComponent(m[1]); const rest = m[2] || '';
  const cs = cases.find((c) => c.id === cid);
  if (!cs) return send(res, 404, { detail: `Case '${cid}' not found` });
  const empty = cid !== 'operation-nightjar';
  jobs.forEach(tickJob);

  if (await dataExportMock(rest, method, req, res, send, readBody)) return;
  if (rest === '/process/info') return send(res, 200, F.caseInfo(cs, empty));
  if (rest === '' ) return send(res, 200, { ...cs, evidence: empty ? [] : evidence, running_jobs: empty ? [] : jobs.filter((j) => j.status === 'running') });
  if (empty) {
    // fresh case: everything empty
    if (rest === '/overview') return send(res, 200, { totals: { items: 0, files: 0, containers: 0, folders: 0, bytes: 0, emails: 0, artifacts: 0, entities: 0, duplicates: 0, near_dup_groups: 0, tagged: 0 }, by_category: [], by_status: [], by_custodian: [], by_year: [], top_ext: [], top_senders: [], top_entities: [], insights: [] });
    if (rest === '/categories') return send(res, 200, F.GROUPS.map(([g, c]) => ({ group: g, categories: c.map((x) => ({ category: x, count: 0, bytes: 0 })) })));
    if (rest === '/search') return send(res, 200, { total: 0, took_ms: 1, page: 1, page_size: 100, items: [], facets: {} });
    if (rest === '/evidence' && method === 'POST') return send(res, 400, { detail: 'Mock: add evidence to the demo case instead' });
    if (['/jobs', '/tags', '/keyword-lists', '/tree', '/saved-searches'].includes(rest)) return send(res, 200, []);
    return send(res, 200, { total: 0, items: [], types: [], nodes: [], edges: [], buckets: [], bucket: 'year', terms: [], columns: [], cells: [], row_totals: [], col_totals: [] });
  }

  if (rest === '/overview') return send(res, 200, overview());
  if (rest === '/evidence' && method === 'POST') {
    const b = await readBody(req);
    if (!b.path) return send(res, 400, { detail: 'path is required' });
    const id = evidence.length + 1;
    evidence.push({ id, label: b.label || b.path.split(/[\\/]/).pop(), source_root: b.path, custodian: b.custodian ?? null, added_at: new Date().toISOString(), status: 'processing', item_count: 0, total_bytes: 0, manifest_sha256: null });
    const j = startJob('ingest', { evidence_id: id, options: b.options });
    return send(res, 200, { evidence_id: id, job_id: j.id });
  }
  if (rest === '/jobs') return send(res, 200, [...jobs].reverse());
  if ((m = rest.match(/^\/jobs\/(\d+)$/))) { const j = jobs.find((x) => x.id === Number(m![1])); return j ? send(res, 200, j) : send(res, 404, { detail: 'job not found' }); }
  if ((m = rest.match(/^\/jobs\/(\d+)\/cancel$/))) { const j = jobs.find((x) => x.id === Number(m![1]))!; Object.assign(j, { status: 'cancelled', finished_at: new Date().toISOString(), message: 'Cancelled by examiner' }); return send(res, 200, j); }

  if (rest === '/tree') {
    const pid = q.get('parent_id') ? Number(q.get('parent_id')) : null;
    const kids = items.filter((i) => i.parent_id === pid).sort((a, b) => Number(b.is_dir || b.is_container) - Number(a.is_dir || a.is_container) || a.name.localeCompare(b.name));
    return send(res, 200, kids.map((i) => ({ id: i.id, name: i.name, is_dir: i.is_dir, is_container: i.is_container, category: i.category, size: i.size, child_count: i.child_count, status: i.status })));
  }
  if (rest === '/categories') {
    return send(res, 200, F.GROUPS.map(([g, cats]) => ({ group: g, categories: cats.map((c) => { const xs = items.filter((i) => i.category === c && !i.is_dir); return { category: c, count: c === 'Folder' ? items.filter((i) => i.is_dir).length : xs.length, bytes: xs.reduce((s, i) => s + (i.size || 0), 0) }; }) })));
  }
  if (rest === '/search' && method === 'POST') return send(res, 200, doSearch(await readBody(req)));

  if ((m = rest.match(/^\/items\/(\d+)(\/\w+)?$/))) {
    const it = getItem(Number(m[1])); if (!it) return send(res, 404, { detail: 'item not found' });
    const sub = m[2] || '';
    if (sub === '') return send(res, 200, detail(it));
    if (sub === '/children') return send(res, 200, paged(items.filter((i) => i.parent_id === it.id).map(summary), q, 500));
    if (sub === '/text') {
      const text = it.email ? `From: ${it.email.from_name} <${it.email.from}>\nTo: ${it.email.to.join(', ')}\nSubject: ${it.email.subject}\n\n${it.text}` : it.text;
      const hl: [number, number][] = [];
      for (const t of parseQuery(q.get('q') || '', {}).terms) { const re = termRe(t); let mm; while ((mm = re.exec(text))) { hl.push([mm.index, mm.index + mm[0].length]); if (!mm[0].length) break; } }
      return send(res, 200, { text, length: text.length, truncated: false, highlights: hl.sort((a, b) => a[0] - b[0]) });
    }
    if (sub === '/hex') {
      const { body } = nativeBytes(it); const buf = Buffer.isBuffer(body) ? body : Buffer.from(body, 'utf8');
      const off = Number(q.get('offset') || 0); const len = Number(q.get('length') || 4096);
      const slice = buf.subarray(off, off + len);
      return send(res, 200, { offset: off, length: slice.length, total: buf.length, data_b64: slice.toString('base64') });
    }
    if (sub === '/content') { const { body, type } = nativeBytes(it); if (q.get('download')) res.setHeader('Content-Disposition', `attachment; filename="${it.name}"`); return send(res, 200, body, type); }
    if (sub === '/thumb') return it.has_thumb ? send(res, 200, svgImage(it.id, 256, 192), 'image/svg+xml') : send(res, 404, { detail: 'no thumb' });
  }

  if (rest === '/artifacts') {
    const type = q.get('type'); const qq = (q.get('q') || '').toLowerCase(); const iid = q.get('item_id');
    const base = artifacts.filter((a) => (!qq || (a.title || '').toLowerCase().includes(qq) || JSON.stringify(a.data).toLowerCase().includes(qq)) && (!iid || a.item_id === Number(iid)));
    const list = base.filter((a) => !type || a.type === type).sort((a, b) => (b.ts || '').localeCompare(a.ts || ''));
    return send(res, 200, { ...paged(list, q, 100), types: facet(base.map((a) => a.type)) });
  }
  if (rest === '/entities') {
    const type = q.get('type'); const qq = (q.get('q') || '').toLowerCase();
    const base = entities.filter((e) => !qq || e.display.toLowerCase().includes(qq));
    const list = base.filter((e) => !type || e.type === type).sort((a, b) => (q.get('sort') === 'value' ? a.value.localeCompare(b.value) : b.itemIds.size - a.itemIds.size));
    const rows = list.map((e) => ({ id: e.id, type: e.type, value: e.value, display: e.display, items: e.itemIds.size, hits: e.hits, custodians: [...new Set([...e.itemIds].map((i) => getItem(i)?.custodian).filter(Boolean))] }));
    return send(res, 200, { ...paged(rows, q, 100), types: facet(base.map((e) => e.type)) });
  }
  if ((m = rest.match(/^\/entities\/(\d+)$/))) {
    const e = entities[Number(m[1]) - 1]; if (!e) return send(res, 404, { detail: 'entity not found' });
    return send(res, 200, { entity: { id: e.id, type: e.type, value: e.value, display: e.display, items: e.itemIds.size, hits: e.hits, custodians: [] }, items: [...e.itemIds].map((i) => summary(getItem(i)!)) });
  }
  if (rest === '/graph') return send(res, 200, graph(q));
  if (rest === '/graph/messages') {
    const a = q.get('a'); const b = q.get('b');
    const list = comms.filter((c) => (c.sender === a && c.recipient === b) || (c.sender === b && c.recipient === a)).sort((x, y) => x.ts.localeCompare(y.ts));
    return send(res, 200, paged(list, q, 100));
  }
  if (rest === '/timeline') return send(res, 200, timeline(q));
  if (rest === '/timeline/events') {
    const from = q.get('date_from') || ''; const to = q.get('date_to') || ''; const cat = q.get('category');
    const evs = [
      ...items.filter((i) => !i.is_dir).map((i) => ({ ts: i.doc_time || i.mtime || '', kind: 'item' as const, id: i.id, item_id: i.id, category: i.category, title: i.email?.subject || i.name, field: i.doc_time ? 'doc_time' : 'mtime' })),
      ...artifacts.filter((a) => a.ts).map((a) => ({ ts: a.ts!, kind: 'artifact' as const, id: a.id, item_id: a.item_id, category: a.category, title: a.title, field: a.type })),
    ].filter((e) => e.ts && (!from || e.ts >= from) && (!to || e.ts <= to) && (!cat || cat.split(',').includes(e.category))).sort((a, b) => a.ts.localeCompare(b.ts));
    return send(res, 200, paged(evs, q, 200));
  }
  if (rest === '/keyword-lists' && method === 'GET') return send(res, 200, keywordLists);
  if (rest === '/keyword-lists' && method === 'POST') {
    const b = await readBody(req);
    const startId = Math.max(...keywordLists.flatMap((l) => l.terms.map((t) => t.id))) + 1;
    const terms = String(b.terms || '').split('\n').map((s) => s.trim()).filter(Boolean).map((t, i) => ({ id: startId + i, term: t.replace(/^case:/, ''), is_regex: /^\/.*\/$/.test(t), case_sensitive: t.startsWith('case:'), items: 0, hits: 0 }));
    const l = { id: keywordLists.length + 1, name: b.name || 'Untitled', created_at: new Date().toISOString(), last_run: new Date().toISOString(), items: 0, terms };
    keywordLists.push(l); F.runKeywords();
    const j = startJob('keywords', { list_id: l.id });
    return send(res, 200, { ...l, job_id: j.id });
  }
  if ((m = rest.match(/^\/keyword-lists\/(\d+)$/)) && method === 'DELETE') { const i = keywordLists.findIndex((l) => l.id === Number(m![1])); keywordLists.splice(i, 1); return send(res, 200, { ok: true }); }
  if ((m = rest.match(/^\/keyword-lists\/(\d+)\/run$/))) { const j = startJob('keywords', { list_id: Number(m[1]) }); return send(res, 200, { job_id: j.id }); }
  if (rest === '/keyword-matrix') {
    const lid = q.get('list_id'); const ls = keywordLists.filter((l) => !lid || l.id === Number(lid));
    const terms = ls.flatMap((l) => l.terms);
    const colSet = new Set<string>(); items.forEach((i) => terms.some((t) => i.kw[t.id]) && colSet.add(i.category));
    const columns = [...colSet].sort();
    const cells = terms.map((t) => columns.map((c) => items.filter((i) => i.category === c && i.kw[t.id]).length));
    return send(res, 200, { terms: terms.map((t) => ({ id: t.id, term: t.term })), columns, cells, row_totals: cells.map((r) => r.reduce((a, b) => a + b, 0)), col_totals: columns.map((_, ci) => cells.reduce((s, r) => s + r[ci], 0)) });
  }
  if (rest === '/tags' && method === 'GET') { tags.forEach((t) => (t.count = items.filter((i) => i.tags.some((x) => x.id === t.id)).length)); return send(res, 200, tags); }
  if (rest === '/tags' && method === 'POST') { const b = await readBody(req); const t = { id: Math.max(0, ...tags.map((x) => x.id)) + 1, name: b.name, color: b.color ?? null, count: 0 }; tags.push(t); return send(res, 200, t); }
  if ((m = rest.match(/^\/tags\/(\d+)$/)) && method === 'DELETE') { const id = Number(m[1]); tags.splice(tags.findIndex((t) => t.id === id), 1); items.forEach((i) => (i.tags = i.tags.filter((t) => t.id !== id))); return send(res, 200, { ok: true }); }
  if (rest === '/tag-items') {
    const b = await readBody(req); const t = tags.find((x) => x.id === b.tag_id); if (!t) return send(res, 400, { detail: 'unknown tag' });
    let n = 0; for (const id of b.item_ids || []) { const it = getItem(id); if (it && !it.tags.some((x) => x.id === t.id)) { it.tags.push({ id: t.id, name: t.name, color: t.color }); n++; } }
    audit.unshift({ id: audit.length + 1, at: new Date().toISOString(), actor: String(req.headers['x-examiner'] || 'examiner'), action: 'tag.items', target: `tag:${t.id}`, detail: { count: n } });
    return send(res, 200, { tagged: n });
  }
  if (rest === '/untag-items') { const b = await readBody(req); let n = 0; for (const id of b.item_ids || []) { const it = getItem(id); if (it) { const before = it.tags.length; it.tags = it.tags.filter((x) => x.id !== b.tag_id); n += before - it.tags.length; } } return send(res, 200, { untagged: n }); }
  if (rest === '/saved-searches') return send(res, 200, method === 'POST' ? { id: 1, ...(await readBody(req)) } : []);
  if (rest === '/verify') return send(res, 200, { job_id: startJob('verify', {}).id });
  if (rest === '/export') { const b = await readBody(req); return send(res, 200, { job_id: startJob('export', b).id }); }
  if ((m = rest.match(/^\/exports\/(.+)$/))) { res.setHeader('Content-Disposition', `attachment; filename="${m[1]}"`); return send(res, 200, Buffer.from('PK\u0005\u0006' + '\u0000'.repeat(18), 'latin1'), 'application/zip'); }
  if (rest === '/report') {
    const b = await readBody(req); const tagged = items.filter((i) => !b.tag_id || i.tags.some((t) => t.id === b.tag_id)).filter((i) => i.tags.length).slice(0, 50);
    return send(res, 200, `<!doctype html><html><head><title>${esc(b.title || 'Case report')}</title><style>body{font:14px system-ui;margin:40px;color:#222}td,th{border-bottom:1px solid #ddd;padding:6px 10px;text-align:left}</style></head><body><h1>${esc(b.title || cs.name)} — report</h1><p>Generated ${new Date().toISOString()}</p><table><tr><th>ID</th><th>Name</th><th>Category</th><th>Path</th></tr>${tagged.map((i) => `<tr><td>${i.id}</td><td>${esc(i.name)}</td><td>${i.category}</td><td>${esc(i.vpath)}</td></tr>`).join('')}</table></body></html>`, 'text/html');
  }
  if (rest === '/audit') return send(res, 200, paged(audit, q, 50));
  return send(res, 404, { detail: `Mock: no route ${method} ${path}` });
}

export function mockApiPlugin(): Plugin {
  return {
    name: 'case-analyser-mock-api',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        if (!req.url || !req.url.startsWith('/api/')) return next();
        handle(req, res).catch((e) => send(res, 500, { detail: String(e) }));
      });
      // eslint-disable-next-line no-console
      console.log('\n  ▸ Case Analyser MOCK API enabled (in-memory fixtures)\n');
    },
  };
}

// keep type import referenced
export type _Unused = Facet;
