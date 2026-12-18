// File carving UI (analyser/features/carving.py, analyser/image/carve/, docs/IMAGES.md "Carving"):
//  * CarveOptionsPanel - type picker built from GET /carve/types (every backend carver module appears automatically),
//    scope (unallocated / whole volume), file slack, fragment recovery, duplicates, per-type size limits;
//  * CarveReport - per-evidence carving report (counts per type, complete vs partial, unallocated vs slack) and the
//    on-demand "Carve…" dialog;
//  * SignatureLibrary - examiner-defined signatures (global + case), validated, CSV / JSON import and export.
// Owner: carving-engine agent.
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, FileSearch, Plus, ScanSearch, Trash2, TriangleAlert, Upload } from 'lucide-react';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { Badge, Button, Checkbox, Dialog, Toggle, cx } from '../../ui';
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import { ImgNote, Kv } from './parts';
import { toIso } from './api';
import './images.css';

// ------------------------------------------------------------------ types
export interface CarveType { type: string; label: string; group: string; default: boolean; max_size?: number | null }
export interface CarveCatalogue { types: CarveType[]; groups: string[]; signature_groups: string[]; end_modes: string[] }
export interface CarveOptions {
  types?: string[] | null; scope?: 'unallocated' | 'volume'; skip_allocated?: boolean; carve_slack?: boolean; slack_strings?: boolean;
  fragments?: boolean; i30_slack?: boolean; duplicates?: 'mark' | 'skip'; text?: boolean; keep_invalid?: boolean; alignment?: number;
  min_sizes?: Record<string, number>; max_sizes?: Record<string, number>;
}
export interface UserSignature {
  name: string; ext: string; group: string; header: string; header_offset: number; footer: string; max_size: number;
  end_mode: 'footer' | 'max_size' | 'next_header'; enabled: boolean; scope?: string;
}
interface TypeCount { valid?: number; partial?: number; invalid?: number; deduplicated?: number; duplicates?: number }
interface SourceCount { found: number; complete: number; partial: number; duplicates: number }
export interface CarveSummary {
  status: string; found: number; added: number; complete?: number; partial: number; deduplicated: number; duplicates_marked?: number;
  invalid_dropped: number; too_small_dropped?: number; fragmented?: number; bytes_scanned: number; slack_bytes_scanned?: number;
  slack_files?: number; i30_slack?: number; seconds?: number; finished_at?: number; started_at?: number;
  by_type: Record<string, TypeCount>; by_source?: Record<string, SourceCount>; options?: CarveOptions;
  user_signatures?: { count: number; sha256: string | null; names: string[] };
  load_errors?: Record<string, string>;
  volumes: { id: string; label: string; source: string | null; bytes: number; found: number; added: number;
    slack?: { files?: number; bytes?: number; objects?: number; text?: number; error?: string } | null }[];
}
interface CarveState { evidence_id: number; summary: CarveSummary | null; carved_items: number;
  job: { id: number; status: string; message: string | null; done: number; total: number; phase: string | null } | null }

// ------------------------------------------------------------------ transport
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
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}
const cp = (cid: string) => `/cases/${encodeURIComponent(cid)}`;

export const carveApi = {
  types: () => req<CarveCatalogue>('GET', '/carve/types'),
  state: (cid: string, ev: number) => req<CarveState>('GET', `${cp(cid)}/evidence/${ev}/carve`),
  start: (cid: string, ev: number, o: CarveOptions) => req<{ id: number }>('POST', `${cp(cid)}/evidence/${ev}/carve`, o),
  sigs: (cid: string) => req<{ case: UserSignature[]; global: UserSignature[]; effective: UserSignature[]; sha256: string | null }>('GET', `${cp(cid)}/carve/signatures`),
  saveCase: (cid: string, signatures: UserSignature[]) => req<{ signatures: UserSignature[]; sha256: string }>('PUT', `${cp(cid)}/carve/signatures`, { signatures }),
  saveGlobal: (signatures: UserSignature[]) => req<{ signatures: UserSignature[]; sha256: string }>('PUT', '/carve/signatures', { signatures }),
  validate: (body: { signatures?: UserSignature[]; text?: string }) => req<{ signatures: UserSignature[]; errors: string[] }>('POST', '/carve/signatures/validate', body),
};

export function useCarveTypes() {
  return useQuery({ queryKey: ['carve', 'types'], queryFn: carveApi.types, staleTime: 10 * 60_000, retry: false, meta: { silent: true } });
}

// ------------------------------------------------------------------ options panel
const kb = (n: number | undefined) => (n ? String(Math.round(n / 1024)) : '');

export function CarveOptionsPanel({ value, onChange, compact }: { value: CarveOptions; onChange: (o: CarveOptions) => void; compact?: boolean }) {
  const q = useCarveTypes();
  const cat = q.data;
  const set = (p: Partial<CarveOptions>) => onChange({ ...value, ...p });
  const defaults = useMemo(() => (cat ? cat.types.filter((t) => t.default).map((t) => t.type) : []), [cat]);
  const selected = new Set(value.types && value.types.length ? value.types : defaults);
  const toggle = (types: string[], on: boolean) => {
    const s = new Set(selected);
    types.forEach((t) => (on ? s.add(t) : s.delete(t)));
    set({ types: cat ? cat.types.map((t) => t.type).filter((t) => s.has(t)) : [...s] });
  };
  const sizeRow = (t: CarveType) => (
    <tr key={t.type}>
      <td>{t.label}</td>
      <td><input className="img-input img-input--num" inputMode="numeric" aria-label={`Minimum size of ${t.label} in KB`} placeholder="0"
        value={kb(value.min_sizes?.[t.type])} onChange={(e) => set({ min_sizes: { ...value.min_sizes, [t.type]: Number(e.target.value || 0) * 1024 } })} /></td>
      <td><input className="img-input img-input--num" inputMode="numeric" aria-label={`Maximum size of ${t.label} in KB`} placeholder={t.max_size ? kb(t.max_size) : ''}
        value={kb(value.max_sizes?.[t.type])} onChange={(e) => set({ max_sizes: { ...value.max_sizes, [t.type]: Number(e.target.value || 0) * 1024 } })} /></td>
    </tr>
  );
  return (
    <div className={cx('carve-opts', compact && 'is-compact')} data-testid="carve-options">
      {q.isError && <ImgNote tone="warn" icon={<TriangleAlert size={15} />}>The list of carvable types could not be loaded; the default set is used.</ImgNote>}
      {cat && (
        <div className="carve-groups" role="group" aria-label="File types to carve">
          {cat.groups.map((g) => {
            const ts = cat.types.filter((t) => t.group === g);
            const on = ts.filter((t) => selected.has(t.type)).length;
            return (
              <fieldset key={g} className="carve-group">
                <legend><Checkbox checked={on === ts.length} indeterminate={on > 0 && on < ts.length} onChange={(v) => toggle(ts.map((t) => t.type), v)}
                  label={<b>{g === 'Financial' ? 'Financial (Tally)' : g}</b>} /> <span className="ui-small ui-muted ui-tnum">{on}/{ts.length}</span></legend>
                <div className="carve-group__types">
                  {ts.map((t) => <Checkbox key={t.type} checked={selected.has(t.type)} onChange={(v) => toggle([t.type], v)} label={t.label} />)}
                </div>
              </fieldset>
            );
          })}
        </div>
      )}
      <div className="carve-switches">
        <div className="img-choices img-choices--2" role="radiogroup" aria-label="Where to carve">
          {([['unallocated', 'Unallocated space only', 'Free clusters of each file system (default) - plus file slack below.'],
            ['volume', 'Whole volume', 'Every sector of the volume, including allocated areas.']] as const).map(([id, name, text]) => (
            <button key={id} type="button" role="radio" aria-checked={(value.scope || 'unallocated') === id}
              className={cx('img-choice', (value.scope || 'unallocated') === id && 'is-on')} onClick={() => set({ scope: id })}>
              <span className="img-choice__head"><span className="img-radio" aria-hidden="true" /><b>{name}</b></span>
              <span className="img-choice__text">{text}</span>
            </button>
          ))}
        </div>
        {value.scope === 'volume' && <Checkbox checked={value.skip_allocated !== false} onChange={(v) => set({ skip_allocated: v })} label="Skip signatures inside allocated files (recommended)" />}
        <Toggle size="sm" checked={value.carve_slack !== false && value.scope !== 'volume'} disabled={value.scope === 'volume'} onChange={(v) => set({ carve_slack: v })}
          label="File slack" description="Bytes between the end of each file and the end of its last cluster: carved objects and readable text fragments, listed under [File slack] with the owning file." />
        <Toggle size="sm" checked={value.fragments !== false} onChange={(v) => set({ fragments: v })}
          label="Recover fragmented pictures" description="Bifragment gap carving for JPEG: a picture split in two pieces is reassembled only when every block decodes and it ends correctly." />
        <Toggle size="sm" checked={value.i30_slack !== false} onChange={(v) => set({ i30_slack: v })}
          label="NTFS folder-index slack ($I30)" description="Names, sizes and times of files that were once in a folder, from the slack of NTFS directory indexes." />
        <Checkbox checked={(value.duplicates || 'mark') === 'mark'} onChange={(v) => set({ duplicates: v ? 'mark' : 'skip' })}
          label="Keep carved files identical to an existing file, marked as duplicates (unchecked: do not add them)" />
        {!compact && <Checkbox checked={!!value.text} onChange={(v) => set({ text: v })} label="Plain-text runs from unallocated space (size-capped)" />}
        {!compact && <Checkbox checked={!!value.keep_invalid} onChange={(v) => set({ keep_invalid: v })} label="Keep invalid hits (header found but content does not parse)" />}
      </div>
      {cat && (
        <details className="carve-sizes">
          <summary className="ui-small">Per-type size limits (KB)</summary>
          <table className="img-table img-table--dense"><thead><tr><th>Type</th><th>Minimum</th><th>Maximum</th></tr></thead>
            <tbody>{cat.types.filter((t) => selected.has(t.type)).map(sizeRow)}</tbody></table>
        </details>
      )}
    </div>
  );
}

/** Options for the API: drop empty size maps. */
export function carveOptionsOut(o: CarveOptions): CarveOptions {
  const clean = (m?: Record<string, number>) => {
    const r = Object.fromEntries(Object.entries(m || {}).filter(([, v]) => v > 0));
    return Object.keys(r).length ? r : undefined;
  };
  return { ...o, min_sizes: clean(o.min_sizes), max_sizes: clean(o.max_sizes) };
}

// ------------------------------------------------------------------ report + on-demand carving
const LABEL_SRC: Record<string, string> = { unallocated: 'Unallocated space', slack: 'File slack', volume: 'Whole volume' };

export function CarveReport({ cid, evidenceId, canRun = true }: { cid: string; evidenceId: number; canRun?: boolean }) {
  const qc = useQueryClient();
  const types = useCarveTypes();
  const q = useQuery({
    queryKey: ['case', cid, 'carve', evidenceId], queryFn: () => carveApi.state(cid, evidenceId), retry: false, meta: { silent: true },
    refetchInterval: (x) => { const j = (x.state.data as CarveState | undefined)?.job; return j && (j.status === 'running' || j.status === 'queued') ? 2500 : false; },
  });
  const [open, setOpen] = useState(false);
  const [sigOpen, setSigOpen] = useState(false);
  const [opts, setOpts] = useState<CarveOptions>({});
  const start = useMutation({
    mutationFn: () => carveApi.start(cid, evidenceId, carveOptionsOut(opts)),
    onSuccess: () => { setOpen(false); qc.invalidateQueries({ queryKey: ['case', cid, 'carve', evidenceId] }); },
  });
  const st = q.data;
  const s = st?.summary;
  const job = st?.job;
  const running = !!job && (job.status === 'running' || job.status === 'queued');
  const label = (t: string) => types.data?.types.find((x) => x.type === t)?.label || (t.startsWith('user:') ? `User: ${t.slice(5)}` : t === 'slack_text' ? 'Slack text fragments' : t.toUpperCase());
  return (
    <div className="carve-report" data-testid="carve-report">
      <div className="carve-report__head">
        <ScanSearch size={15} aria-hidden="true" />
        <b>File carving</b>
        {running ? <Badge tone="info" size="sm">{job!.status === 'queued' ? 'Queued' : `Running${job!.total ? ` · ${Math.round((100 * job!.done) / job!.total)}%` : ''}`}</Badge>
          : s?.status === 'complete' ? <Badge tone="success" size="sm" variant="soft">Done</Badge>
            : <Badge tone="neutral" size="sm" variant="outline">Not run</Badge>}
        <span className="carve-report__sp" />
        {canRun && <Button size="sm" variant="secondary" leadingIcon={<FileSearch size={14} />} onClick={() => setSigOpen(true)}>Signatures…</Button>}
        {canRun && <Button size="sm" variant={s ? 'secondary' : 'primary'} leadingIcon={<ScanSearch size={14} />} disabled={running} onClick={() => setOpen(true)}>{s ? 'Carve again…' : 'Carve…'}</Button>}
      </div>
      {s && (
        <>
          <Kv rows={[
            ['Carved files', <span key="a" className="ui-tnum">{fmtNum(s.added)} added of {fmtNum(s.found)} found · {fmtNum(s.complete ?? s.added - s.partial)} complete · {fmtNum(s.partial)} partial{s.fragmented ? ` · ${fmtNum(s.fragmented)} reassembled from fragments` : ''}</span>],
            ['Duplicates', <span key="d" className="ui-tnum">{fmtNum(s.duplicates_marked || 0)} marked as duplicates of file-system files{s.deduplicated ? ` · ${fmtNum(s.deduplicated)} not added` : ''}</span>],
            ['Dropped', <span key="x" className="ui-tnum">{fmtNum(s.invalid_dropped)} invalid{s.too_small_dropped ? ` · ${fmtNum(s.too_small_dropped)} below the minimum size` : ''}</span>],
            ['Scanned', <span key="s" className="ui-tnum">{fmtBytes(s.bytes_scanned)}{s.slack_files ? ` + file slack of ${fmtNum(s.slack_files)} files (${fmtBytes(s.slack_bytes_scanned || 0)})` : ''}{s.seconds != null ? ` · ${Math.round(s.seconds)} s` : ''}</span>],
            ...(s.i30_slack ? [['$I30 slack', `${fmtNum(s.i30_slack)} earlier file names recovered from NTFS folder indexes`] as [string, string]] : []),
            ...(s.user_signatures?.count ? [['User signatures', <span key="u">{fmtNum(s.user_signatures.count)} used · library SHA-256 <span className="ui-mono">{s.user_signatures.sha256?.slice(0, 16)}…</span></span>] as [string, React.ReactNode]] : []),
            ...(s.finished_at ? [['Finished', fmtDate(toIso(s.finished_at))] as [string, string]] : []),
          ]} />
          {s.by_source && Object.keys(s.by_source).length > 0 && (
            <div className="carve-src">{Object.entries(s.by_source).map(([k, v]) => (
              <span key={k} className="carve-src__chip"><b>{LABEL_SRC[k] || k}</b> <span className="ui-tnum">{fmtNum(v.found)}</span> <span className="ui-muted ui-small">({fmtNum(v.complete)} complete, {fmtNum(v.partial)} partial{v.duplicates ? `, ${fmtNum(v.duplicates)} duplicates` : ''})</span></span>
            ))}</div>
          )}
          <div className="img-tablewrap">
            <table className="img-table img-table--dense" aria-label="Carved files per type">
              <thead><tr><th>Type</th><th className="is-num">Complete</th><th className="is-num">Partial</th><th className="is-num">Duplicates</th></tr></thead>
              <tbody>{Object.entries(s.by_type).sort((a, b) => label(a[0]).localeCompare(label(b[0]))).map(([t, c]) => (
                <tr key={t}><td>{label(t)}</td><td className="is-num ui-tnum">{fmtNum(c.valid || 0)}</td><td className="is-num ui-tnum">{fmtNum(c.partial || 0)}</td>
                  <td className="is-num ui-tnum">{fmtNum((c.duplicates || 0) + (c.deduplicated || 0))}</td></tr>
              ))}</tbody>
            </table>
          </div>
        </>
      )}
      {s?.load_errors && Object.keys(s.load_errors).length > 0 && (
        <ImgNote tone="alert" icon={<TriangleAlert size={15} />}>Some carver modules did not load, so their file types were not carved: {Object.entries(s.load_errors).map(([m, e]) => `${m} (${e})`).join('; ')}</ImgNote>
      )}
      {job?.status === 'failed' && <ImgNote tone="alert" icon={<TriangleAlert size={15} />}>{job.message || 'Carving failed.'}</ImgNote>}
      <Dialog open={open} onClose={() => setOpen(false)} size="lg" title="Carve files from this image"
        description="Recovers files by their content. Carved files are named by their sector (Carved_<sector>.<ext>), never given an invented name; partial files are flagged. The image is only read."
        footer={<><Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button><Button loading={start.isPending} leadingIcon={<ScanSearch size={14} />} onClick={() => start.mutate()}>Start carving</Button></>}>
        <CarveOptionsPanel value={opts} onChange={setOpts} />
        {start.error && <ImgNote tone="alert">{(start.error as Error).message}</ImgNote>}
      </Dialog>
      {sigOpen && <SignatureLibrary cid={cid} onClose={() => setSigOpen(false)} />}
    </div>
  );
}

// ------------------------------------------------------------------ user-defined signatures
const EMPTY: UserSignature = { name: '', ext: '', group: 'Other', header: '', header_offset: 0, footer: '', max_size: 10 * 1024 * 1024, end_mode: 'max_size', enabled: true };

export function SignatureLibrary({ cid, onClose }: { cid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const cat = useCarveTypes();
  const q = useQuery({ queryKey: ['case', cid, 'carve-sigs'], queryFn: () => carveApi.sigs(cid), retry: false });
  const [scope, setScope] = useState<'case' | 'global'>('case');
  const [rows, setRows] = useState<UserSignature[] | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [importText, setImportText] = useState('');
  const base = q.data ? (scope === 'case' ? q.data.case : q.data.global) : [];
  const list = rows ?? base;
  const edit = (i: number, p: Partial<UserSignature>) => setRows(list.map((r, j) => (j === i ? { ...r, ...p } : r)));
  const save = useMutation({
    mutationFn: async () => {
      const v = await carveApi.validate({ signatures: list });
      if (v.errors.length) { setErrors(v.errors); throw new Error(`${v.errors.length} problem(s) - nothing saved`); }
      return scope === 'case' ? carveApi.saveCase(cid, v.signatures) : carveApi.saveGlobal(v.signatures);
    },
    onSuccess: () => { setErrors([]); setRows(null); qc.invalidateQueries({ queryKey: ['case', cid, 'carve-sigs'] }); },
  });
  const doImport = async () => {
    const v = await carveApi.validate({ text: importText });
    setErrors(v.errors);
    if (v.signatures.length) setRows([...list, ...v.signatures]);
    setImportText('');
  };
  const groups = cat.data?.signature_groups || ['Documents', 'Mail', 'Pictures', 'Video', 'Audio', 'Archives', 'System', 'Financial', 'Other'];
  const exportHref = (fmt: string) => `${API_BASE}/carve/signatures/export?scope=${scope}${scope === 'case' ? `&case=${encodeURIComponent(cid)}` : ''}&format=${fmt}`;
  return (
    <Dialog open onClose={onClose} size="lg" title="Carving signatures"
      description="Your own file-type signatures (like X-Ways file type signatures / FTK custom carvers). Header in hex, ?? = any byte. Case signatures apply to this case only and override global ones of the same name. The SHA-256 of the set used is recorded in every carving report."
      footer={<><Button variant="secondary" onClick={onClose}>Close</Button><Button loading={save.isPending} disabled={rows === null} onClick={() => save.mutate()}>Save {scope === 'case' ? 'case' : 'global'} signatures</Button></>}>
      <div className="carve-sigs" data-testid="carve-signatures">
        <div className="carve-sigs__bar">
          <div className="img-choices img-choices--2" role="radiogroup" aria-label="Library">
            {(['case', 'global'] as const).map((s) => (
              <button key={s} type="button" role="radio" aria-checked={scope === s} className={cx('img-choice', scope === s && 'is-on')} onClick={() => { setScope(s); setRows(null); setErrors([]); }}>
                <span className="img-choice__head"><span className="img-radio" aria-hidden="true" /><b>{s === 'case' ? 'This case' : 'All cases on this computer'}</b></span>
              </button>
            ))}
          </div>
          <span className="carve-report__sp" />
          <a className="ui-small" href={exportHref('json')}><Download size={13} aria-hidden="true" /> JSON</a>
          <a className="ui-small" href={exportHref('csv')}><Download size={13} aria-hidden="true" /> CSV</a>
        </div>
        {q.data?.sha256 && <div className="ui-small ui-muted">Signatures in effect for this case: {fmtNum(q.data.effective.length)} · SHA-256 <span className="ui-mono">{q.data.sha256.slice(0, 16)}…</span></div>}
        <div className="img-tablewrap">
          <table className="img-table img-table--dense carve-sigs__table">
            <thead><tr><th>On</th><th>Name</th><th>Ext</th><th>Group</th><th>Header (hex)</th><th>At</th><th>Footer (hex)</th><th>End</th><th>Max (KB)</th><th aria-label="Remove" /></tr></thead>
            <tbody>
              {list.map((r, i) => (
                <tr key={i}>
                  <td><Checkbox checked={r.enabled} onChange={(v) => edit(i, { enabled: v })} aria-label={`Enable ${r.name}`} /></td>
                  <td><input className="img-input" value={r.name} aria-label="Name" onChange={(e) => edit(i, { name: e.target.value })} /></td>
                  <td><input className="img-input img-input--num" value={r.ext} aria-label="Extension" onChange={(e) => edit(i, { ext: e.target.value })} /></td>
                  <td><select className="img-input" value={r.group} aria-label="Group" onChange={(e) => edit(i, { group: e.target.value })}>{groups.map((g) => <option key={g}>{g}</option>)}</select></td>
                  <td><input className="img-input is-mono" value={r.header} aria-label="Header hex" placeholder="25 50 44 46 ??" onChange={(e) => edit(i, { header: e.target.value })} /></td>
                  <td><input className="img-input img-input--num" inputMode="numeric" value={String(r.header_offset)} aria-label="Header offset" onChange={(e) => edit(i, { header_offset: Number(e.target.value || 0) })} /></td>
                  <td><input className="img-input is-mono" value={r.footer} aria-label="Footer hex" onChange={(e) => edit(i, { footer: e.target.value })} /></td>
                  <td><select className="img-input" value={r.end_mode} aria-label="End mode" onChange={(e) => edit(i, { end_mode: e.target.value as UserSignature['end_mode'] })}>
                    <option value="footer">Footer</option><option value="max_size">Maximum size</option><option value="next_header">Next header</option></select></td>
                  <td><input className="img-input img-input--num" inputMode="numeric" value={kb(r.max_size)} aria-label="Maximum size KB" onChange={(e) => edit(i, { max_size: Number(e.target.value || 0) * 1024 })} /></td>
                  <td><button type="button" className="carve-x" aria-label={`Remove ${r.name || 'signature'}`} onClick={() => setRows(list.filter((_, j) => j !== i))}><Trash2 size={14} /></button></td>
                </tr>
              ))}
              {!list.length && <tr><td colSpan={10} className="ui-small ui-muted">No signatures yet.</td></tr>}
            </tbody>
          </table>
        </div>
        <div><Button size="sm" variant="secondary" leadingIcon={<Plus size={14} />} onClick={() => setRows([...list, { ...EMPTY }])}>Add signature</Button></div>
        <details className="carve-sizes">
          <summary className="ui-small"><Upload size={13} aria-hidden="true" /> Import (CSV with a header row, or JSON)</summary>
          <textarea className="img-input carve-sigs__import" rows={4} value={importText} aria-label="Signatures to import"
            placeholder="name,ext,group,header,header_offset,footer,max_size,end_mode,enabled" onChange={(e) => setImportText(e.target.value)} />
          <Button size="sm" variant="secondary" disabled={!importText.trim()} onClick={() => void doImport()}>Add to the list</Button>
        </details>
        {errors.length > 0 && <ImgNote tone="alert" icon={<TriangleAlert size={15} />}><ul className="carve-errs">{errors.slice(0, 20).map((e) => <li key={e}>{e}</li>)}</ul></ImgNote>}
        {save.error && !errors.length && <ImgNote tone="alert">{(save.error as Error).message}</ImgNote>}
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------ item detail: how a carved file was recovered
interface CarvedMeta {
  source_offset: number; media_offset: number | null; length: number; sector?: number; volume: string; type: string | null; method: string | null;
  validation: string | null; status: string; complete?: boolean; source?: string; detail: string | null; sha256_at_carve: string | null;
  runs?: [number, number][]; media_runs?: [number, number][] | null; fragments?: number; slack_of?: string; slack_offset?: number;
  slack_length?: number; duplicate_of?: string; strings?: string[]; name_note?: string;
}

export function CarvedSection({ meta }: { meta?: Record<string, unknown> | null }) {
  const m = (meta?.carved || null) as CarvedMeta | null;
  if (!m) return null;
  const complete = m.complete ?? m.validation === 'valid';
  const rows: [string, React.ReactNode][] = [
    ['Recovered from', m.source === 'slack' ? <span key="s">File slack of <span className="ui-mono img-break">{m.slack_of}</span></span> : LABEL_SRC[m.source || 'unallocated'] || m.source],
    ['Volume offset', <span key="o" className="ui-mono">{fmtNum(m.source_offset)} (sector {fmtNum(m.sector ?? Math.floor(m.source_offset / 512))}{m.source_offset % 512 ? ` + ${m.source_offset % 512} bytes` : ''})</span>],
    ['Media offset', m.media_offset != null ? <span key="mo" className="ui-mono">{fmtNum(m.media_offset)}</span> : 'not applicable (encrypted volume: offset in decrypted content)'],
    ['Length', `${fmtBytes(m.length)} (${fmtNum(m.length)} bytes)`],
    ['Type', m.type || '—'],
    ['Method', m.method || '—'],
    ['Validation', m.detail || m.validation || '—'],
  ];
  if (m.runs && m.runs.length > 1) {
    rows.push(['Fragments', <ol key="r" className="carve-runs">{m.runs.map(([a, n], i) => <li key={i} className="ui-mono">volume offset {fmtNum(a)} · {fmtNum(n)} bytes{m.media_runs?.[i] ? ` · media ${fmtNum(m.media_runs[i][0])}` : ''}</li>)}</ol>]);
  }
  if (m.duplicate_of) rows.push(['Duplicate of', <span key="d" className="ui-mono img-break">{m.duplicate_of}</span>]);
  if (m.sha256_at_carve) rows.push(['SHA-256 at carving', <span key="h" className="ui-mono img-break">{m.sha256_at_carve}</span>]);
  return (
    <section className="img-sec" aria-label="Carving" data-testid="carved-section">
      <h4 className="img-sec__title">Carved file</h4>
      <div className="img-fstab__badges">
        {complete ? <Badge tone="success" size="sm" variant="soft">Complete</Badge> : <Badge tone="warn" size="sm">Partial</Badge>}
        {m.runs && m.runs.length > 1 && <Badge tone="info" size="sm" variant="soft">Reassembled from {m.runs.length} fragments</Badge>}
        {m.source === 'slack' && <Badge tone="lavender" size="sm" variant="soft">File slack</Badge>}
        {m.duplicate_of && <Badge tone="neutral" size="sm" variant="outline">Duplicate</Badge>}
      </div>
      <Kv rows={rows} />
      {m.strings && m.strings.length > 0 && (
        <details className="carve-sizes"><summary className="ui-small">{fmtNum(m.strings.length)} text fragment(s)</summary>
          <ul className="carve-strings">{m.strings.map((s, i) => <li key={i} className="ui-mono">{s}</li>)}</ul></details>
      )}
      <div className="ui-small ui-muted">{m.name_note || 'Carved data: the original file name and path are unknown.'}</div>
    </section>
  );
}
