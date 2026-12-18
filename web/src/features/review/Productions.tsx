import { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Lock, PackageCheck, Plus } from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, PillSelect, Skeleton, StripedProgress, useToast } from '../../ui';
import { api } from '../../api/client';
import { qk } from '../../lib/hooks';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { errText, rapi } from './api';
import type { BatchSource, Production, ProductionSettings } from './api';
import { useSources } from './Batches';

export function ProductionsTab({ cid }: { cid: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'productions'), queryFn: () => rapi.productions(cid), enabled: !!cid });
  const [sel, setSel] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const list = q.data || [];
  const current = list.find((p) => p.id === sel) || list[0];
  const refresh = () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'review') });
  if (q.isError) return <EmptyState variant="card" title="Productions unavailable" description={errText(q.error)} />;
  if (!q.data) return <Skeleton variant="card" height={300} />;
  return (
    <div className="rv-stack">
      {!list.length ? (
        <EmptyState variant="card" icon={<PackageCheck size={22} aria-hidden="true" />} title="No productions yet"
          description="A production is a numbered set of documents with endorsed PDFs, natives, text, a Concordance DAT / OPT load file and a privilege log."
          actions={<Button variant="primary" onClick={() => setCreating(true)}>New production</Button>} />
      ) : (
        <div className="rv-prod">
          <div className="rv-prod__list">
            <Button variant="primary" size="sm" block leadingIcon={<Plus size={14} aria-hidden="true" />} onClick={() => setCreating(true)}>New production</Button>
            {list.map((p) => (
              <button key={p.id} type="button" className={`rv-prodrow${current?.id === p.id ? ' is-active' : ''}`} onClick={() => setSel(p.id)}>
                <span className="rv-prodrow__name ui-ellipsis">{p.name}</span>
                <Badge tone={p.status === 'locked' ? 'success' : 'neutral'} variant="soft" shape="pill" size="sm" icon={p.status === 'locked' ? <Lock size={10} aria-hidden="true" /> : undefined}>{p.status === 'locked' ? 'Locked' : 'Draft'}</Badge>
                <span className="rv-muted rv-small ui-ellipsis">{p.first ? `${p.first} – ${p.last}` : `${fmtNum(p.counts?.documents ?? 0)} documents`}</span>
              </button>
            ))}
          </div>
          {current && <ProductionDetail key={current.id} cid={cid} id={current.id} onChanged={refresh} onDeleted={() => { setSel(null); refresh(); }} />}
        </div>
      )}
      {creating && <NewProductionDialog cid={cid} onClose={() => setCreating(false)} onDone={(p) => { setCreating(false); setSel(p.id); refresh(); }} />}
    </div>
  );
}

const NATIVES = { none: 'No natives', spreadsheets: 'Spreadsheets as natives', all: 'All documents as natives' };
const PRIV = { placeholder: 'Withhold with a slip sheet', exclude: 'Leave out', produce: 'Produce (no withholding)' };

function ProductionDetail({ cid, id, onChanged, onDeleted }: { cid: string; id: number; onChanged: () => void; onDeleted: () => void }) {
  const toast = useToast();
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'production', id), queryFn: () => rapi.production(cid, id) });
  const files = useQuery({ queryKey: qk.sub(cid, 'review', 'production-files', id), queryFn: () => rapi.productionFiles(cid, id) });
  const [job, setJob] = useState<number | null>(null);
  const [prog, setProg] = useState<{ done: number; total: number; message: string } | null>(null);
  useEffect(() => {
    if (job == null) return undefined;
    let stop = false;
    const tick = async () => {
      try {
        const j = await api.job(cid, job);
        if (stop) return;
        setProg({ done: j.done, total: j.total, message: j.message || '' });
        if (j.status === 'done' || j.status === 'failed' || j.status === 'cancelled') {
          setJob(null); setProg(null); onChanged();
          toast.show(j.status === 'done' ? { title: 'Production generated', description: j.message || undefined, tone: 'success' } : { title: 'Production failed', description: j.message || undefined, tone: 'alert', duration: 12000 });
          return;
        }
      } catch { /* keep polling */ }
      if (!stop) window.setTimeout(tick, 700);
    };
    void tick();
    return () => { stop = true; };
  }, [job, cid, onChanged, toast]);
  const p = q.data;
  if (q.isError) return <EmptyState variant="card" title="Production unavailable" description={errText(q.error)} />;
  if (!p) return <Skeleton variant="card" height={300} />;
  const s = p.settings;
  const run = async () => {
    if (p.status === 'draft' && !window.confirm(`Generate "${p.name}"? This issues the numbers and locks the production: its documents and numbers can no longer change.`)) return;
    try { setJob((await rapi.runProduction(cid, id)).job_id); } catch (e) { toast.show({ title: 'Could not start', description: errText(e), tone: 'alert' }); }
  };
  const c = p.counts;
  const r = p.result;
  const top = (files.data?.files || []).filter((f) => !/^(PDF|TEXT|NATIVES)\//.test(f.path));
  return (
    <div className="rv-stack" style={{ minWidth: 0 }}>
      <Card padding="md" title={p.name}
        subtitle={p.status === 'locked' ? `Locked ${fmtDate(p.locked_at)} by ${p.locked_by || 'unnamed'} · numbers ${p.first} – ${p.last}` : `Draft · numbering will start at ${s.prefix}${String(p.next_start ?? 1).padStart(s.padding, '0')}`}
        action={<div className="rv-row">
          {p.status === 'draft' && <Button size="sm" variant="ghost" onClick={async () => { if (window.confirm('Delete this draft?')) { try { await rapi.deleteProduction(cid, id); onDeleted(); } catch (e) { toast.show({ title: 'Could not delete', description: errText(e), tone: 'alert' }); } } }}>Delete draft</Button>}
          <Button size="sm" variant="primary" loading={job != null} disabled={!c?.documents} onClick={run}>{p.status === 'locked' ? 'Re-run (same numbers)' : 'Generate & lock'}</Button>
        </div>}>
        {prog && <StripedProgress value={prog.done} max={Math.max(1, prog.total)} label={prog.message} valueText={prog.message} showValue />}
        {p.source_error && <div className="rv-warn rv-small">{p.source_error}</div>}
        <div className="rv-kv">
          <div><span className="ui-micro rv-muted">Documents</span><b className="ui-tnum">{fmtNum(c?.documents ?? 0)}</b></div>
          <div><span className="ui-micro rv-muted">Pages</span><b className="ui-tnum">{c?.pages != null ? fmtNum(c.pages) : '—'}</b></div>
          <div><span className="ui-micro rv-muted">Withheld</span><b className="ui-tnum">{fmtNum(c?.withheld ?? 0)}</b></div>
          <div><span className="ui-micro rv-muted">Redacted</span><b className="ui-tnum">{fmtNum(c?.redacted ?? 0)}</b></div>
          <div><span className="ui-micro rv-muted">Natives</span><b className="ui-tnum">{fmtNum(c?.natives ?? 0)}</b></div>
        </div>
        <div className="rv-muted rv-small">
          {describeSource(p.source)} · numbering per {s.numbering} · {s.endorse_number ? 'number endorsed on every page' : 'no number endorsement'}
          {s.confidentiality ? ` · “${s.confidentiality}”` : ''} · {NATIVES[s.natives]} · privileged: {PRIV[s.privileged].toLowerCase()} · redactions {s.apply_redactions ? 'applied' : 'not applied'}
        </div>
      </Card>
      {r && (
        <Card padding="md" title="Output" subtitle={`${r.path} · ${fmtNum(r.files)} files · ${fmtBytes(r.bytes)} · generated ${fmtDate(r.generated_at)}`}>
          <table className="rv-table">
            <thead><tr><th>File</th><th className="num">Size</th><th>SHA-256</th></tr></thead>
            <tbody>{top.map((f) => <tr key={f.path}><td><a className="rv-link" href={rapi.fileUrl(cid, id, f.path)}>{f.path}</a></td><td className="num">{fmtBytes(f.bytes)}</td><td className="ui-mono rv-small rv-muted">{f.sha256.slice(0, 24)}…</td></tr>)}</tbody>
          </table>
          <div className="rv-muted rv-small">Privilege log entries: {r.privilege_log_entries}. PDF/, TEXT/ and NATIVES/ hold one file per control number; manifest.json lists the SHA-256 of every file (manifest {r.manifest_sha256.slice(0, 16)}…).</div>
        </Card>
      )}
      {p.documents && (
        <Card padding="sm" title="Documents">
          <div className="rv-doclist ui-scroll">
            <table className="rv-table rv-table--rows">
              <thead><tr><th>Begin</th><th>End</th><th className="num">Pages</th><th>Document</th><th>Treatment</th></tr></thead>
              <tbody>{p.documents.slice(0, 2000).map((d) => (
                <tr key={d.item_id}><td className="ui-mono">{d.begdoc}</td><td className="ui-mono">{d.enddoc}</td><td className="num">{d.pages}</td>
                  <td className="ui-ellipsis" style={{ maxWidth: 380 }}>{d.withheld ? <span className="rv-muted">(withheld)</span> : <a className="rv-link" href={rapi.fileUrl(cid, id, `PDF/${d.begdoc}.pdf`)} target="_blank" rel="noreferrer">{d.name}</a>}</td>
                  <td>{d.withheld ? <Badge tone="alert" variant="soft" size="sm">Withheld</Badge> : d.redacted ? <Badge tone="warn" variant="soft" size="sm">Redacted</Badge> : d.native ? <Badge tone="info" variant="soft" size="sm">Native</Badge> : <span className="rv-muted">Produced</span>}</td></tr>
              ))}</tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}

function describeSource(s: BatchSource): string {
  if (s.type === 'coding') return `Coded ${Object.entries(s.coding || {}).map(([k, v]) => `${k} = ${Array.isArray(v) ? v.join(' / ') : 'set'}`).join(', ') || 'documents'}`;
  if (s.type === 'search') return `Search “${s.search?.q || 'all documents'}”`;
  return { saved_search: 'Saved search', tag: 'Tag', folder: 'Findings folder', batch: 'Batch', items: 'Selected documents' }[s.type] + (s.coding ? ' (filtered by coding)' : '');
}

type Src = 'coding' | 'tag' | 'batch' | 'saved_search' | 'search';

function NewProductionDialog({ cid, onClose, onDone }: { cid: string; onClose: () => void; onDone: (p: Production) => void }) {
  const toast = useToast();
  const src = useSources(cid);
  const batches = useQuery({ queryKey: qk.sub(cid, 'review', 'batches'), queryFn: () => rapi.batches(cid) });
  const [name, setName] = useState('');
  const [type, setType] = useState<Src>('coding');
  const [ref, setRef] = useState('');
  const [query, setQuery] = useState('');
  const [onlyRelevant, setOnlyRelevant] = useState(true);
  const [st, setSt] = useState<ProductionSettings>({ prefix: 'PROD', start: null, padding: 7, numbering: 'page', endorse_number: true, confidentiality: '', natives: 'spreadsheets', privileged: 'placeholder', apply_redactions: true, include_text: true, sort: 'id' });
  const [busy, setBusy] = useState(false);
  const up = <K extends keyof ProductionSettings>(k: K, v: ProductionSettings[K]) => setSt((s) => ({ ...s, [k]: v }));
  const next = useQuery({ queryKey: qk.sub(cid, 'review', 'next-number', st.prefix), queryFn: () => rapi.nextNumber(cid, st.prefix), enabled: /^[A-Za-z0-9][\w.-]*$/.test(st.prefix) });
  const relevant = { relevance: ['Relevant'] };
  const source: BatchSource | null = type === 'coding' ? { type: 'coding', coding: relevant }
    : type === 'search' ? { type: 'search', search: { q: query }, ...(onlyRelevant ? { coding: relevant } : {}) }
    : ref ? { type, [type === 'tag' ? 'tag_id' : type === 'batch' ? 'batch_id' : 'saved_search_id']: Number(ref), ...(onlyRelevant ? { coding: relevant } : {}) } as BatchSource : null;
  const submit = async () => {
    if (!source) return;
    setBusy(true);
    try { onDone(await rapi.createProduction(cid, { name: name.trim() || undefined, source, settings: st })); }
    catch (e) { toast.show({ title: 'Production not created', description: errText(e), tone: 'alert' }); } finally { setBusy(false); }
  };
  const opts = type === 'tag' ? src.tags : type === 'batch' ? (batches.data || []) : src.saved;
  const startNo = st.start ?? next.data?.next ?? 1;
  return (
    <Dialog open onClose={onClose} size="lg" title="New production" description="Creates a draft you can check before generating. Generating issues the numbers and locks the set."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!source || !st.prefix} onClick={submit}>Create draft</Button></>}>
      <div className="rv-form">
        <div className="rv-formrow">
          <label className="rv-label">Name<input className="rv-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Production 001" autoFocus /></label>
          <div className="rv-label">Documents
            <PillSelect label="Production source" value={type} onChange={(v) => { setType(v); setRef(''); }} options={[{ value: 'coding', label: 'Coded Relevant' }, { value: 'tag', label: 'Tag' }, { value: 'batch', label: 'Batch' }, { value: 'saved_search', label: 'Saved search' }, { value: 'search', label: 'Search query' }]} />
          </div>
        </div>
        {type === 'search' && <label className="rv-label">Query<input className="rv-input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="empty = every document" /></label>}
        {(type === 'tag' || type === 'batch' || type === 'saved_search') && (
          <select className="rv-input" value={ref} onChange={(e) => setRef(e.target.value)} aria-label="Source">
            <option value="">{opts.length ? 'Choose…' : 'Nothing available'}</option>{opts.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
          </select>
        )}
        {type !== 'coding' && <Checkbox checked={onlyRelevant} onChange={setOnlyRelevant} label="Only documents coded Relevant" />}
        <div className="rv-formrow">
          <label className="rv-label">Number prefix<input className="rv-input" value={st.prefix} onChange={(e) => up('prefix', e.target.value.trim())} maxLength={20} /></label>
          <label className="rv-label">Start at<input className="rv-input" type="number" min={0} value={st.start ?? ''} placeholder={`${next.data?.next ?? 1} (continues)`} onChange={(e) => up('start', e.target.value === '' ? null : Number(e.target.value))} /></label>
          <label className="rv-label">Digits<input className="rv-input" type="number" min={1} max={12} value={st.padding} onChange={(e) => up('padding', Number(e.target.value) || 7)} /></label>
        </div>
        <div className="rv-muted rv-small">First number: <span className="ui-mono">{st.prefix}{String(startNo).padStart(st.padding, '0')}</span></div>
        <div className="rv-formrow">
          <div className="rv-label">Numbering<PillSelect label="Numbering" value={st.numbering} onChange={(v) => up('numbering', v)} options={[{ value: 'page', label: 'Per page (Bates)' }, { value: 'document', label: 'Per document' }]} /></div>
          <div className="rv-label">Natives<PillSelect label="Natives" value={st.natives} onChange={(v) => up('natives', v)} options={(Object.keys(NATIVES) as (keyof typeof NATIVES)[]).map((k) => ({ value: k, label: NATIVES[k] }))} /></div>
          <div className="rv-label">Privileged documents<PillSelect label="Privileged documents" value={st.privileged} onChange={(v) => up('privileged', v)} options={(Object.keys(PRIV) as (keyof typeof PRIV)[]).map((k) => ({ value: k, label: PRIV[k] }))} /></div>
        </div>
        <label className="rv-label">Confidentiality text (footer, left)<input className="rv-input" value={st.confidentiality} onChange={(e) => up('confidentiality', e.target.value)} maxLength={160} placeholder="e.g. CONFIDENTIAL" /></label>
        <Checkbox checked={st.endorse_number} onChange={(v) => up('endorse_number', v)} label="Endorse the control number in the footer of every page" />
        <Checkbox checked={st.apply_redactions} onChange={(v) => up('apply_redactions', v)} label="Apply redactions (burned in; redacted pages become images)" />
        <Checkbox checked={st.include_text} onChange={(v) => up('include_text', v)} label="Include extracted text files" />
      </div>
    </Dialog>
  );
}
