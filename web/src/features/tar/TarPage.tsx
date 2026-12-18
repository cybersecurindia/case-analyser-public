// Route /cases/:caseId/tar — technology-assisted review (continuous active learning): review queue with "why ranked",
// gain curve, elusion tests (recall estimate), stopping recommendation and the court record (report / export).
// Ranking is a review aid; relevance decisions are the examiner's. Nothing is coded automatically.
import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Check, FileDown, FlaskConical, Plus, RefreshCw, ShieldCheck, Sparkles, Square, Target, X } from 'lucide-react';
import { Badge, Button, Card, Dialog, EmptyState, PillSelect, PillTabs, Skeleton, StatNumber } from '../../ui';
import { api } from '../../api/client';
import { useCaseDetail, useCaseId } from '../../lib/hooks';
import { fmtDate, fmtNum } from '../../lib/format';
import { toast } from '../../components/ui';
import { Page, PageHead, Field, TextInput, TextArea } from '../../pages/screenKit';
import { saveCaseExport } from '../exports/save';
import { pct, tarApi } from './api';
import type { TarGain, TarItem, TarProject, TarScopes, TarStopping } from './api';
import './tar.css';

const LABEL = 'Ranking is a review aid; relevance decisions are the examiner’s.';
type Tab = 'review' | 'progress' | 'validation' | 'record';
const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));
const key = (cid: string, ...k: unknown[]) => ['case', cid, 'tar', ...k];
const show = (o: { title: string; description?: string; tone?: string; duration?: number; action?: { label: string; onClick: () => void } }) =>
  toast(o.tone === 'warn' ? 'error' : o.tone === 'success' ? 'success' : 'info', o.title, o.description, o.action ? [o.action] : undefined);

export function TarPage() {
  const cid = useCaseId() || '';
  const projects = useQuery({ queryKey: key(cid, 'projects'), queryFn: () => tarApi.projects(cid), enabled: !!cid });
  const [pid, setPid] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [tab, setTab] = useState<Tab>('review');
  const list = projects.data || [];
  const cur = list.find((p) => p.id === pid) || list[list.length - 1];
  useEffect(() => { if (cur && cur.id !== pid) setPid(cur.id); }, [cur, pid]);
  return (
    <Page className="tar-page">
      <PageHead title="Technology-assisted review" subtitle="Continuous active learning: the model learns from your decisions and shows the most likely relevant documents first."
        badge={<Badge tone="neutral" variant="outline" shape="pill">review aid</Badge>}
        actions={<>
          {list.length > 1 && <PillSelect label="Project" size="sm" value={String(cur?.id ?? '')} onChange={(v) => setPid(Number(v))} options={list.map((p) => ({ value: String(p.id), label: p.name }))} />}
          <Button size="sm" variant="secondary" leadingIcon={<Plus size={14} aria-hidden="true" />} onClick={() => setCreating(true)}>New project</Button>
        </>} />
      {projects.isError ? <EmptyState variant="card" title="TAR unavailable" description={errText(projects.error)} actions={<Button onClick={() => projects.refetch()}>Retry</Button>} />
        : !projects.data ? <Skeleton variant="card" height={320} />
        : !cur ? <EmptyState variant="card" icon={<Sparkles size={22} aria-hidden="true" />} title="Start a technology-assisted review"
            description={`Choose a scope (saved search, tag, evidence or the whole case). You code documents Relevant / Not relevant; a model re-ranks the rest after every few decisions. ${LABEL}`}
            actions={<Button variant="primary" leadingIcon={<Plus size={15} aria-hidden="true" />} onClick={() => setCreating(true)}>New project</Button>} />
        : <Project cid={cid} p={cur} tab={tab} setTab={setTab} />}
      {creating && <CreateDialog cid={cid} onClose={() => setCreating(false)} onDone={(p) => { setCreating(false); setPid(p.id); setTab('review'); }} />}
    </Page>
  );
}

function Project({ cid, p, tab, setTab }: { cid: string; p: TarProject; tab: Tab; setTab: (t: Tab) => void }) {
  const [sample, setSample] = useState<number | null>(null);
  return (
    <div className="tar-stack">
      <div className="tar-banner" role="note"><Sparkles size={14} aria-hidden="true" /><span><strong>{LABEL}</strong> Scope: {p.scope.description} · {fmtNum(p.scope_count)} documents · coding “{p.field_label}”: relevant = “{p.positive}”, not relevant = “{p.negative}”.{p.status === 'stopped' && ' Review stopped by the examiner.'}</span></div>
      <div className="tar-kpis">
        <Card padding="md"><StatNumber size="l" value={fmtNum(p.coded)} label={`coded of ${fmtNum(p.scope_count)}`} labelPosition="below" /></Card>
        <Card padding="md"><StatNumber size="l" value={fmtNum(p.positives)} label="relevant found" labelPosition="below" /></Card>
        <Card padding="md"><StatNumber size="l" value={p.model ? `v${p.model.version}` : '—'} label={p.model ? `model · ${p.since_train} decision(s) since` : 'no model yet'} labelPosition="below" />{p.training && <Badge tone="lavender" variant="soft" shape="pill">Retraining…</Badge>}</Card>
        <Card padding="md"><StatNumber size="l" value={p.status === 'stopped' ? 'Stopped' : 'Active'} label={`retrain every ${p.settings.retrain_every} · random every ${p.settings.calibration_every || '—'}`} labelPosition="below" /></Card>
      </div>
      <PillTabs aria-label="TAR views" size="sm" value={tab} onChange={(t) => setTab(t as Tab)} items={[
        { id: 'review', label: sample ? 'Elusion sample' : 'Review' }, { id: 'progress', label: 'Progress & stopping' },
        { id: 'validation', label: 'Elusion tests' }, { id: 'record', label: 'Record & report' }]} />
      {tab === 'review' && <ReviewPane cid={cid} p={p} sample={sample} onSampleDone={() => setSample(null)} />}
      {tab === 'progress' && <ProgressPane cid={cid} p={p} />}
      {tab === 'validation' && <ValidationPane cid={cid} p={p} onCode={(t) => { setSample(t); setTab('review'); }} />}
      {tab === 'record' && <RecordPane cid={cid} p={p} />}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ review
function ReviewPane({ cid, p, sample, onSampleDone }: { cid: string; p: TarProject; sample: number | null; onSampleDone: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: key(cid, 'queue', p.id, sample), queryFn: async () => sample ? (await tarApi.elusionNext(cid, p.id, sample)) : tarApi.queue(cid, p.id, 6) });
  const [busy, setBusy] = useState(false);
  const items: TarItem[] = q.data?.items || [];
  const it = items[0];
  const code = async (d: 'relevant' | 'not_relevant') => {
    if (!it) return;
    setBusy(true);
    try {
      const r = await tarApi.code(cid, p.id, it.id, d);
      if (r.retrain_job) show({ title: 'Retraining in the background', description: 'The queue re-ranks when it finishes.', tone: 'info', duration: 2000 });
      await qc.invalidateQueries({ queryKey: key(cid) });
    } catch (e) { show({ title: 'Could not record the decision', description: errText(e), tone: 'warn' }); } finally { setBusy(false); }
  };
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest?.('input,textarea,[contenteditable]') || e.ctrlKey || e.metaKey || e.altKey || busy) return;
      if (e.key === '1') { e.preventDefault(); code('relevant'); } else if (e.key === '2') { e.preventDefault(); code('not_relevant'); }
    };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  });
  if (q.isError) return <EmptyState variant="card" title="Queue unavailable" description={errText(q.error)} />;
  if (!q.data) return <Skeleton variant="card" height={360} />;
  if (!it) return <EmptyState variant="card" title={sample ? 'Elusion sample coded' : 'Nothing left in the queue'}
    description={sample ? 'Every document of the sample has a decision. See the estimate under Elusion tests.' : 'Every document in the scope is coded or held for an elusion sample.'}
    actions={sample ? <Button onClick={onSampleDone}>Back to the review queue</Button> : undefined} />;
  const blind = it.tar.reason === 'elusion_sample';
  return (
    <div className="tar-review">
      <Card padding="md" className="tar-doc">
        <div className="tar-doc__head">
          <div className="tar-doc__title"><b>{it.name}</b><span className="tar-muted ui-mono">{it.vpath}</span></div>
          <Badge tone={blind ? 'warn' : it.tar.reason === 'calibration_random' ? 'info' : 'lavender'} variant="soft" shape="pill">{it.tar.reason_label}</Badge>
          {!blind && it.tar.rank != null && <span className="tar-muted ui-tnum">rank {fmtNum(it.tar.rank)} · score {it.tar.score?.toFixed(1)}</span>}
        </div>
        {blind && <div className="tar-note">Elusion sample: code without looking at scores (hidden). {sample && 'remaining' in (q.data as object) ? `${fmtNum((q.data as { remaining: number }).remaining)} left.` : ''}</div>}
        <DocText cid={cid} id={it.id} />
        <div className="tar-actions">
          <Button variant="primary" leadingIcon={<Check size={15} aria-hidden="true" />} loading={busy} disabled={p.status === 'stopped' && !blind} onClick={() => code('relevant')}>{p.positive} <kbd className="tar-kbd">1</kbd></Button>
          <Button variant="secondary" leadingIcon={<X size={15} aria-hidden="true" />} loading={busy} disabled={p.status === 'stopped' && !blind} onClick={() => code('not_relevant')}>{p.negative} <kbd className="tar-kbd">2</kbd></Button>
          <a className="tar-link" href={api.contentUrl(cid, it.id, true)}>Original file</a>
          {sample && <Button size="sm" variant="ghost" onClick={onSampleDone}>Leave sample</Button>}
        </div>
      </Card>
      <div className="tar-side">
        {!blind && <Why cid={cid} p={p} id={it.id} />}
        {!sample && <Card title="Next up" padding="sm">
          <ol className="tar-next">{items.slice(1).map((x) => <li key={x.id}><span>{x.name}</span><small className="tar-muted">{x.tar.reason_label}</small></li>)}</ol>
        </Card>}
      </div>
    </div>
  );
}

function DocText({ cid, id }: { cid: string; id: number }) {
  const q = useQuery({ queryKey: ['case', cid, 'text', id], queryFn: () => api.text(cid, id) });
  if (!q.data) return <Skeleton variant="card" height={240} />;
  if (!q.data.text) return <div className="tar-muted">No extracted text — open the original file. The model ranks it from metadata only.</div>;
  return <pre className="tar-text">{q.data.text.slice(0, 200000)}</pre>;
}

function Why({ cid, p, id }: { cid: string; p: TarProject; id: number }) {
  const q = useQuery({ queryKey: key(cid, 'why', p.id, id, p.model?.id), queryFn: () => tarApi.why(cid, p.id, id), enabled: !!p.model });
  const terms = [...(q.data?.for || []), ...(q.data?.against || [])];
  const max = Math.max(0.0001, ...terms.map((t) => Math.abs(t.weight)));
  return (
    <Card title="Why ranked here" subtitle="Features that moved this document up or down (tf-idf × model weight)" padding="sm">
      {!p.model ? <div className="tar-muted tar-small">No model yet: documents come from the seed search, then in seeded random order.</div>
        : !q.data ? <Skeleton variant="card" height={120} />
        : <div className="tar-why">
            {(q.data.for || []).length > 0 && <div className="tar-why__h">Raise the rank</div>}
            {(q.data.for || []).map((t) => <span key={`f${t.kind}${t.term}`} className="tar-term is-for" title={`${t.kind} · +${t.weight.toFixed(3)} log-odds`}><i style={{ width: `${Math.max(6, (Math.abs(t.weight) / max) * 100)}%` }} />{t.term}{t.kind !== 'text' && <small>{t.kind}</small>}</span>)}
            {(q.data.against || []).length > 0 && <div className="tar-why__h">Lower the rank</div>}
            {(q.data.against || []).map((t) => <span key={`a${t.kind}${t.term}`} className="tar-term is-against" title={`${t.kind} · ${t.weight.toFixed(3)} log-odds`}><i style={{ width: `${Math.max(6, (Math.abs(t.weight) / max) * 100)}%` }} />{t.term}{t.kind !== 'text' && <small>{t.kind}</small>}</span>)}
            <div className="tar-muted tar-small">{q.data.note}</div>
          </div>}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ progress
function ProgressPane({ cid, p }: { cid: string; p: TarProject }) {
  const qc = useQueryClient();
  const g = useQuery({ queryKey: key(cid, 'gain', p.id, p.coded), queryFn: () => tarApi.gain(cid, p.id) });
  const s = useQuery({ queryKey: key(cid, 'stop', p.id, p.coded, p.status), queryFn: () => tarApi.stopping(cid, p.id) });
  const [decide, setDecide] = useState<'stop' | 'resume' | null>(null);
  return (
    <div className="tar-grid2">
      <Card title="Gain curve" subtitle="Relevant documents found against documents reviewed (elusion samples excluded)" padding="md">
        {g.data ? <GainChart g={g.data} /> : <Skeleton variant="card" height={240} />}
        {g.data && <div className="tar-small tar-muted">{g.data.baseline_note} Random calibration: {g.data.calibration.relevant} relevant of {g.data.calibration.sampled} ({pct(g.data.calibration.rate)}). {g.data.calibration.note}</div>}
      </Card>
      <Card title="Stopping" subtitle="A recommendation from the statistics; the decision is yours" padding="md"
        action={p.status === 'active' ? <Button size="sm" variant="secondary" leadingIcon={<Square size={13} aria-hidden="true" />} onClick={() => setDecide('stop')}>Stop review…</Button>
          : <Button size="sm" variant="secondary" leadingIcon={<RefreshCw size={13} aria-hidden="true" />} onClick={() => setDecide('resume')}>Resume…</Button>}>
        {s.data ? <StopView s={s.data} /> : <Skeleton variant="card" height={200} />}
      </Card>
      {decide && <DecideDialog cid={cid} p={p} action={decide} onClose={() => setDecide(null)} onDone={() => { setDecide(null); qc.invalidateQueries({ queryKey: key(cid) }); }} />}
    </div>
  );
}

function GainChart({ g }: { g: TarGain }) {
  const [hover, setHover] = useState<number | null>(null);
  const W = 520, H = 240, L = 44, B = 28, T = 12, R = 12;
  const pts = g.points;
  const xmax = Math.max(1, g.reviewed), ymax = Math.max(1, g.relevant);
  const base = g.estimated_total_relevant != null && g.scope ? g.estimated_total_relevant / g.scope : null;
  const x = (v: number) => L + (v / xmax) * (W - L - R);
  const y = (v: number) => H - B - (v / ymax) * (H - B - T);
  const path = pts.map((d, i) => `${i ? 'L' : 'M'}${x(d.reviewed).toFixed(1)},${y(d.relevant).toFixed(1)}`).join('');
  if (!g.reviewed) return <div className="tar-muted tar-small">No decisions yet.</div>;
  const hp = hover == null ? null : pts[hover];
  return (
    <div className="tar-chart">
      <div className="tar-legend"><span><i className="is-cal" />Review order (CAL)</span>{base != null && <span><i className="is-rand" />Random order (expected)</span>}</div>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Gain curve: ${g.relevant} relevant found in ${g.reviewed} documents reviewed`}
        onPointerMove={(e) => { const r = (e.currentTarget as SVGSVGElement).getBoundingClientRect(); const vx = ((e.clientX - r.left) / r.width) * W; const t = ((vx - L) / (W - L - R)) * xmax; let bi = 0; pts.forEach((d, i) => { if (Math.abs(d.reviewed - t) < Math.abs(pts[bi].reviewed - t)) bi = i; }); setHover(bi); }}
        onPointerLeave={() => setHover(null)}>
        {[0, 0.5, 1].map((f) => <g key={f}><line x1={L} x2={W - R} y1={y(ymax * f)} y2={y(ymax * f)} className="tar-grid" /><text x={L - 6} y={y(ymax * f) + 4} className="tar-axis" textAnchor="end">{Math.round(ymax * f)}</text></g>)}
        <text x={L} y={H - 8} className="tar-axis">0</text><text x={W - R} y={H - 8} className="tar-axis" textAnchor="end">{fmtNum(xmax)} reviewed</text>
        {base != null && <line x1={x(0)} y1={y(0)} x2={x(xmax)} y2={y(Math.min(ymax, base * xmax))} className="tar-rand" />}
        <path d={path} className="tar-cal" />
        {hp && <g><line x1={x(hp.reviewed)} x2={x(hp.reviewed)} y1={T} y2={H - B} className="tar-cross" /><circle cx={x(hp.reviewed)} cy={y(hp.relevant)} r={4} className="tar-dot" /></g>}
      </svg>
      {hp && <div className="tar-tip ui-tnum">{fmtNum(hp.reviewed)} reviewed · {fmtNum(hp.relevant)} relevant</div>}
    </div>
  );
}

function StopView({ s }: { s: TarStopping }) {
  const tone = s.recommendation === 'stop_supported' || s.recommendation === 'complete' ? 'success' : s.recommendation === 'validate' ? 'warn' : 'neutral';
  const row = (name: string, met: boolean, text: string) => <li><Badge tone={met ? 'success' : 'neutral'} variant="soft" size="sm" shape="pill">{met ? 'met' : 'not met'}</Badge><b>{name}</b><span>{text}</span></li>;
  return (
    <div className="tar-stop">
      <Badge tone={tone} variant="soft" shape="pill">{{ continue: 'Continue', validate: 'Validate with an elusion test', stop_supported: 'Statistics support stopping', complete: 'Complete' }[s.recommendation]}</Badge>
      <p>{s.text}</p>
      <ul className="tar-crit">
        {row('Elusion test', s.elusion.met, s.elusion.recall != null ? `recall ${pct(s.elusion.recall)} (${pct(s.elusion.recall_low)}–${pct(s.elusion.recall_high)}, ${pct(s.elusion.confidence, 0)}) vs target ${pct(s.elusion.target_recall, 0)}${s.elusion.reason ? ` — ${s.elusion.reason}` : ''}` : s.elusion.reason || '')}
        {row('Knee of the gain curve', s.knee.met, s.knee.rho != null ? `slope ratio ${s.knee.rho} vs ${s.knee.threshold} (knee at ${s.knee.knee_at})` : s.knee.reason || '')}
        {row('Recent yield', s.yield.met, s.yield.relevant != null ? `${s.yield.relevant} relevant in the last ${s.yield.window} top-ranked (max ${pct(s.yield.max_rate)})` : s.yield.reason || '')}
      </ul>
      <div className="tar-small tar-muted">Rule: {String(s.parameters.rule)}. Knee: {String(s.parameters.knee_rule)}. {s.label}</div>
    </div>
  );
}

function DecideDialog({ cid, p, action, onClose, onDone }: { cid: string; p: TarProject; action: 'stop' | 'resume'; onClose: () => void; onDone: () => void }) {
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const go = async () => {
    setBusy(true);
    try { await tarApi.decide(cid, p.id, action, note); onDone(); } catch (e) { show({ title: 'Not recorded', description: errText(e), tone: 'warn' }); } finally { setBusy(false); }
  };
  return (
    <Dialog open onClose={onClose} title={action === 'stop' ? 'Stop the review' : 'Resume the review'}
      description={action === 'stop' ? 'Your decision and reason are recorded in the audit log and the TAR report together with the statistics shown now.' : 'The queue serves documents again.'}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={action === 'stop' && !note.trim()} onClick={go}>{action === 'stop' ? 'Record stop decision' : 'Resume'}</Button></>}>
      <Field label={action === 'stop' ? 'Reason (required)' : 'Note'}><TextArea value={note} onChange={(e) => setNote(e.target.value)} rows={3} /></Field>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------------ validation
function ValidationPane({ cid, p, onCode }: { cid: string; p: TarProject; onCode: (t: number) => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: key(cid, 'elusion', p.id, p.coded), queryFn: () => tarApi.elusion(cid, p.id) });
  const [open, setOpen] = useState(false);
  const [n, setN] = useState('');
  const [seed, setSeed] = useState(String(p.settings.seed));
  const [minRank, setMinRank] = useState('');
  const [busy, setBusy] = useState(false);
  const create = async () => {
    setBusy(true);
    try {
      const t = await tarApi.createElusion(cid, p.id, { sample_size: n ? Number(n) : undefined, seed: Number(seed), min_rank: minRank ? Number(minRank) : null });
      setOpen(false); qc.invalidateQueries({ queryKey: key(cid) }); onCode(t.id);
    } catch (e) { show({ title: 'Could not draw the sample', description: errText(e), tone: 'warn' }); } finally { setBusy(false); }
  };
  if (!q.data) return <Skeleton variant="card" height={240} />;
  return (
    <Card title="Elusion tests" subtitle="A seeded random sample of the uncoded documents, coded blind to the score, estimates how many relevant documents remain" padding="md"
      action={<Button size="sm" variant="secondary" leadingIcon={<FlaskConical size={14} aria-hidden="true" />} onClick={() => { setN(String(q.data.suggested.n)); setOpen(true); }}>New elusion test</Button>}>
      {q.data.tests.length === 0 ? <div className="tar-muted tar-small">No elusion test yet. Draw one when the queue stops finding relevant documents.</div> :
        <table className="tar-table">
          <thead><tr><th>Test</th><th>Drawn</th><th>Seed</th><th className="num">Eligible</th><th className="num">Coded</th><th className="num">Relevant</th><th>Recall (CI)</th><th>Relevant left (CI)</th><th /></tr></thead>
          <tbody>{q.data.tests.map((t) => <tr key={t.id}>
            <td>#{t.id}{t.stale > 0 && <Badge tone="warn" variant="soft" size="sm" shape="pill">out of date</Badge>}</td>
            <td>{fmtDate(t.created_at, { seconds: false })} · {t.created_by || '—'}</td><td className="ui-tnum">{t.seed}</td>
            <td className="num">{fmtNum(t.population)}</td><td className="num">{t.coded} / {t.sample_size}</td><td className="num">{t.relevant}</td>
            <td>{t.estimate?.recall != null ? `${pct(t.estimate.recall)} (${pct(t.estimate.recall_low)}–${pct(t.estimate.recall_high)})` : '—'}</td>
            <td>{t.estimate ? `${fmtNum(Math.round(t.estimate.eluded))} (${fmtNum(Math.round(t.estimate.eluded_low))}–${fmtNum(Math.round(t.estimate.eluded_high))})` : '—'}</td>
            <td>{!t.complete && <Button size="sm" variant="primary" leadingIcon={<Target size={13} aria-hidden="true" />} onClick={() => onCode(t.id)}>Code sample</Button>}</td>
          </tr>)}</tbody>
        </table>}
      <div className="tar-small tar-muted">Exact Clopper-Pearson interval. Recall = relevant found / (found + estimated relevant left). An estimate for the examiner, not a determination.</div>
      {open && <Dialog open onClose={() => setOpen(false)} title="Draw an elusion sample" description={`Suggested size: ${q.data.suggested.n} — ${q.data.suggested.basis}.`}
        footer={<><Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button><Button variant="primary" loading={busy} onClick={create}>Draw sample</Button></>}>
        <div className="tar-form">
          <Field label="Sample size"><TextInput value={n} onChange={(e) => setN(e.target.value.replace(/\D/g, ''))} /></Field>
          <Field label="Random seed" hint="Recorded; the same seed and documents give the same sample"><TextInput value={seed} onChange={(e) => setSeed(e.target.value.replace(/\D/g, ''))} /></Field>
          <Field label="Only below rank (optional)" hint="Leave empty to sample every uncoded document (recommended)"><TextInput value={minRank} onChange={(e) => setMinRank(e.target.value.replace(/\D/g, ''))} /></Field>
        </div>
      </Dialog>}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ record
function RecordPane({ cid, p }: { cid: string; p: TarProject }) {
  const nav = useNavigate();
  const detail = useCaseDetail(cid);
  const [page, setPage] = useState(0);
  const d = useQuery({ queryKey: key(cid, 'decisions', p.id, page, p.tar_decisions), queryFn: () => tarApi.decisions(cid, p.id, page * 100, 100) });
  const m = useQuery({ queryKey: key(cid, 'models', p.id, p.model?.id), queryFn: () => tarApi.models(cid, p.id) });
  const [busy, setBusy] = useState('');
  const run = async (what: string, fn: () => Promise<void>) => { setBusy(what); try { await fn(); } catch (e) { show({ title: 'Failed', description: errText(e), tone: 'warn' }); } finally { setBusy(''); } };
  const casePath = (detail.data as { path?: string } | undefined)?.path;
  return (
    <div className="tar-stack">
      <div className="tar-row">
        <Button size="sm" variant="primary" leadingIcon={<FileDown size={14} aria-hidden="true" />} loading={busy === 'report'} onClick={() => run('report', async () => { await tarApi.report(cid, p.id, ['pdf', 'docx', 'html']); show({ title: 'TAR report is being built', description: 'PDF, Word and HTML — file hashes are recorded in the audit log.', tone: 'success', action: { label: 'Reports', onClick: () => nav(`/cases/${encodeURIComponent(cid)}/reports`) } }); })}>Court report (PDF / Word)</Button>
        <Button size="sm" variant="secondary" loading={busy === 'json'} onClick={() => run('json', async () => { const r = await tarApi.exportFile(cid, p.id, 'json'); await saveCaseExport(cid, casePath, r.file, r.sha256, r.bytes); })}>Full record (JSON)</Button>
        <Button size="sm" variant="secondary" loading={busy === 'csv'} onClick={() => run('csv', async () => { const r = await tarApi.exportFile(cid, p.id, 'csv'); await saveCaseExport(cid, casePath, r.file, r.sha256, r.bytes); })}>Decision log (CSV)</Button>
        <Button size="sm" variant="ghost" leadingIcon={<ShieldCheck size={14} aria-hidden="true" />} disabled={!p.model} loading={busy === 'verify'} onClick={() => run('verify', async () => { const r = await tarApi.verify(cid, p.id); show({ title: r.reproduced ? `Model v${r.version} reproduced` : `Model v${r.version} NOT reproduced`, description: r.reproduced ? 'Re-run from the recorded decisions: same features, same ranking hash.' : 'See the audit log (tar.verify) for the hashes.', tone: r.reproduced ? 'success' : 'warn' }); })}>Re-run and verify ranking</Button>
      </div>
      <Card title="Decision log" subtitle="Every decision made through the TAR queue: who, when, why the document was shown" padding="sm">
        {!d.data ? <Skeleton variant="card" height={200} /> : <>
          <table className="tar-table">
            <thead><tr><th>#</th><th>When</th><th>Coder</th><th>Document</th><th>Decision</th><th>Shown because</th><th className="num">Rank</th><th>Model</th></tr></thead>
            <tbody>{d.data.items.map((x) => <tr key={x.id}><td className="ui-tnum">{x.id}</td><td>{fmtDate(x.at)}</td><td>{x.coder || '—'}</td><td title={x.vpath || ''}>{x.name}</td>
              <td><Badge tone={x.decision === 'relevant' ? 'success' : 'neutral'} variant="soft" size="sm" shape="pill">{x.choice}</Badge></td><td>{x.reason_label}</td>
              <td className="num">{x.rank ?? '—'}</td><td>{x.model_version ? `v${x.model_version}` : '—'}</td></tr>)}</tbody>
          </table>
          <div className="tar-row tar-small"><span className="tar-muted">{fmtNum(d.data.total)} decisions</span><Button size="sm" variant="ghost" disabled={page === 0} onClick={() => setPage(page - 1)}>Newer</Button><Button size="sm" variant="ghost" disabled={(page + 1) * 100 >= d.data.total} onClick={() => setPage(page + 1)}>Older</Button></div>
        </>}
      </Card>
      <Card title="Model history" subtitle="Append-only; labels and ranking hashes allow any version to be re-run" padding="sm">
        <table className="tar-table">
          <thead><tr><th>Version</th><th>Trained</th><th>By</th><th>Trigger</th><th className="num">Relevant / not</th><th className="num">Retrain (s)</th><th>Labels SHA-256</th><th>Ranking SHA-256</th></tr></thead>
          <tbody>{(m.data || []).map((x) => <tr key={x.id}><td>v{x.version}</td><td>{fmtDate(x.trained_at, { seconds: false })}</td><td>{x.trained_by || '—'}</td><td>{x.trigger}</td>
            <td className="num">{x.positives} / {x.negatives}</td><td className="num">{x.retrain_seconds ?? '—'}</td>
            <td className="ui-mono tar-small" title={x.labels_sha256}>{x.labels_sha256.slice(0, 12)}…</td><td className="ui-mono tar-small" title={x.ranking_sha256}>{x.ranking_sha256.slice(0, 12)}…</td></tr>)}</tbody>
        </table>
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ create
function CreateDialog({ cid, onClose, onDone }: { cid: string; onClose: () => void; onDone: (p: TarProject) => void }) {
  const qc = useQueryClient();
  const sc = useQuery({ queryKey: key(cid, 'scopes'), queryFn: () => tarApi.scopes(cid) });
  const [type, setType] = useState('all');
  const [ref, setRef] = useState('');
  const [name, setName] = useState('');
  const [seedQuery, setSeedQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const opts = useMemo(() => refOptions(sc.data, type), [sc.data, type]);
  useEffect(() => { setRef(opts[0]?.value || ''); }, [opts]);
  const scope = type === 'all' ? { type } : type === 'saved_search' ? { type, saved_search_id: Number(ref) } : type === 'tag' ? { type, tag_id: Number(ref) } : { type, evidence_ids: [Number(ref)] };
  const go = async () => {
    setBusy(true);
    try { const p = await tarApi.create(cid, { name: name || undefined, scope, seed_query: seedQuery || undefined }); await qc.invalidateQueries({ queryKey: key(cid) }); onDone(p); }
    catch (e) { show({ title: 'Could not create the project', description: errText(e), tone: 'warn' }); } finally { setBusy(false); }
  };
  return (
    <Dialog open onClose={onClose} title="New TAR project" description="The scope is frozen as a snapshot (its hash is recorded). Decisions use the Relevance coding field, shared with the Review screen."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={type !== 'all' && !ref} onClick={go}>Create</Button></>}>
      <div className="tar-form">
        <Field label="Scope"><PillTabs aria-label="Scope type" size="sm" value={type} onChange={setType} items={[{ id: 'all', label: 'Whole case' }, { id: 'saved_search', label: 'Saved search' }, { id: 'tag', label: 'Tag' }, { id: 'evidence', label: 'Evidence' }]} /></Field>
        {type !== 'all' && (opts.length ? <PillSelect label="Source" size="sm" value={ref} onChange={setRef} options={opts} /> : <div className="tar-muted tar-small">None in this case.</div>)}
        <Field label="Seed search (optional)" hint="Documents matching it are shown first, before the model exists (full-text query syntax)"><TextInput value={seedQuery} onChange={(e) => setSeedQuery(e.target.value)} placeholder="e.g. hawala OR हवाला" /></Field>
        <Field label="Name (optional)"><TextInput value={name} onChange={(e) => setName(e.target.value)} /></Field>
      </div>
    </Dialog>
  );
}

function refOptions(s: TarScopes | undefined, type: string): { value: string; label: string }[] {
  if (!s) return [];
  if (type === 'saved_search') return s.saved_searches.map((x) => ({ value: String(x.id), label: x.name }));
  if (type === 'tag') return s.tags.map((x) => ({ value: String(x.id), label: `${x.name} (${x.items})` }));
  if (type === 'evidence') return s.evidence.map((x) => ({ value: String(x.id), label: x.label }));
  return [];
}
