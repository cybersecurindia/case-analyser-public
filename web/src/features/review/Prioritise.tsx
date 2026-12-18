// Prioritised review (Relativity Active Learning–style): project setup, dashboard (coding progress, model estimate,
// score distribution, elusion tests, model history) and entry to the prioritised queue. Scores are derived data —
// "AI-suggested priority, not a determination"; nothing is ever coded automatically.
import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { FlaskConical, Layers, Plus, RefreshCw, Settings2, Sparkles, Target } from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, PillSelect, ProgressLine, SegmentedPillBar, Skeleton, StatNumber, Toggle, useToast } from '../../ui';
import { qk, useExaminerName } from '../../lib/hooks';
import { fmtDate, fmtNum } from '../../lib/format';
import { errText, fmtPct, papi, rapi } from './api';
import type { ElusionTest, PrioBin, PrioDashboard, PrioMode, PrioProject, PrioSettings } from './api';

export function PrioritiseTab({ cid, projectId, onProject, onQueue, onBatch }: {
  cid: string; projectId: number | null; onProject: (id: number) => void; onQueue: (id: number) => void; onBatch: (batchId: number) => void;
}) {
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'prio', 'projects'), queryFn: () => papi.projects(cid), enabled: !!cid });
  const [setup, setSetup] = useState(false);
  const projects = useMemo(() => (q.data || []).filter((p) => p.active), [q.data]);
  const cur = projects.find((p) => p.id === projectId) || projects[0];
  useEffect(() => { if (cur && cur.id !== projectId) onProject(cur.id); }, [cur, projectId, onProject]);
  if (q.isError) return <EmptyState variant="card" title="Prioritised review unavailable" description={errText(q.error)} actions={<Button onClick={() => q.refetch()}>Retry</Button>} />;
  if (!q.data) return <Skeleton variant="card" height={300} />;
  return (
    <div className="rv-stack">
      {!cur ? (
        <EmptyState variant="card" icon={<Sparkles size={22} aria-hidden="true" />} title="Prioritise the review"
          description="A model learns from your coding decisions and ranks the documents not yet reviewed, so the most likely relevant ones come first. Scores are an AI-suggested priority, not a determination — nothing is coded automatically."
          actions={<Button variant="primary" leadingIcon={<Plus size={15} aria-hidden="true" />} onClick={() => setSetup(true)}>Set up a project</Button>} />
      ) : <ProjectView cid={cid} project={cur} projects={projects} onProject={onProject} onNew={() => setSetup(true)} onQueue={onQueue} onBatch={onBatch} />}
      {setup && <SetupDialog cid={cid} onClose={() => setSetup(false)} onDone={(p) => { setSetup(false); onProject(p.id); }} />}
    </div>
  );
}

function ProjectView({ cid, project, projects, onProject, onNew, onQueue, onBatch }: {
  cid: string; project: PrioProject; projects: PrioProject[]; onProject: (id: number) => void; onNew: () => void; onQueue: (id: number) => void; onBatch: (id: number) => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const me = useExaminerName();
  const d = useQuery({ queryKey: qk.sub(cid, 'review', 'prio', 'dash', project.id), queryFn: () => papi.dashboard(cid, project.id),
    refetchInterval: (qq) => (qq.state.data?.project.training ? 1500 : false) });
  const [settings, setSettings] = useState(false);
  const [elusion, setElusion] = useState(false);
  const [busy, setBusy] = useState('');
  const refresh = () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'review') });
  const p = d.data?.project || project;
  const retrain = async () => {
    setBusy('train');
    try { await papi.train(cid, p.id); toast.show({ title: 'Training started', description: 'Scores update when the background job finishes.', tone: 'info', duration: 2500 }); setTimeout(refresh, 600); }
    catch (e) { toast.show({ title: 'Could not train', description: errText(e), tone: 'warn' }); } finally { setBusy(''); }
  };
  const batch = async () => {
    setBusy('batch');
    try { const b = await papi.batch(cid, p.id, { size: 50, reviewer: me || undefined }); refresh(); toast.show({ title: `${b.name} created`, description: `${b.total} documents in priority order`, tone: 'success', action: { label: 'Review', onClick: () => onBatch(b.id) } }); }
    catch (e) { toast.show({ title: 'Could not create the batch', description: errText(e), tone: 'warn' }); } finally { setBusy(''); }
  };
  return (
    <>
      <div className="rv-row">
        {projects.length > 1 ? <PillSelect label="Project" size="sm" value={String(p.id)} onChange={(v) => onProject(Number(v))} options={projects.map((x) => ({ value: String(x.id), label: x.name }))} />
          : <strong className="pr-projname">{p.name}</strong>}
        <Button size="sm" variant="ghost" leadingIcon={<Plus size={14} aria-hidden="true" />} onClick={onNew}>New project</Button>
        <span style={{ flex: 1 }} />
        <Button size="sm" variant="ghost" leadingIcon={<Settings2 size={14} aria-hidden="true" />} onClick={() => setSettings(true)}>Settings</Button>
        <Button size="sm" variant="ghost" leadingIcon={<RefreshCw size={14} aria-hidden="true" />} loading={busy === 'train' || p.training} disabled={!p.ready} onClick={retrain}>{p.training ? 'Training…' : 'Retrain now'}</Button>
        <Button size="sm" variant="secondary" leadingIcon={<Layers size={14} aria-hidden="true" />} loading={busy === 'batch'} onClick={batch}>Prioritised batch (50)</Button>
        <Button size="sm" variant="primary" leadingIcon={<Target size={14} aria-hidden="true" />} onClick={() => onQueue(p.id)}>{p.model ? 'Next most likely relevant' : 'Start training review'}</Button>
      </div>
      <div className="pr-disclaimer" role="note"><Sparkles size={14} aria-hidden="true" /><span><strong>AI-suggested priority, not a determination.</strong> Scores (0–100) only order documents for review; every decision is a reviewer’s. Training uses “{p.field_label} = {p.positive}” as positive and {p.negatives.map((x) => `“${x}”`).join(', ')} as negative examples.</span></div>
      {d.isError ? <EmptyState variant="card" title="Dashboard unavailable" description={errText(d.error)} />
        : !d.data ? <div className="rv-grid4"><Skeleton variant="card" height={130} /><Skeleton variant="card" height={130} /><Skeleton variant="card" height={130} /><Skeleton variant="card" height={130} /></div>
        : <Dashboard d={d.data} onElusion={() => setElusion(true)} onBatch={onBatch} />}
      {settings && <SettingsDialog cid={cid} project={p} onClose={() => setSettings(false)} onDone={() => { setSettings(false); refresh(); }} />}
      {elusion && <ElusionDialog cid={cid} project={p} onClose={() => setElusion(false)} onDone={(t) => { setElusion(false); refresh(); if (t.batch_id) toast.show({ title: `Elusion sample of ${t.sample_size} documents ready`, description: 'Code the sample to get the estimate.', tone: 'success', action: { label: 'Review sample', onClick: () => onBatch(t.batch_id as number) } }); }} />}
    </>
  );
}

function Dashboard({ d, onElusion, onBatch }: { d: PrioDashboard; onElusion: () => void; onBatch: (id: number) => void }) {
  const p = d.project;
  const m = p.model;
  const s = p.settings;
  const need = Math.max(0, s.min_each - d.positives) + Math.max(0, s.min_each - d.negatives);
  return (
    <div className="rv-stack">
      <div className="rv-grid4">
        <Card padding="md">
          <StatNumber size="l" value={fmtNum(d.positives + d.negatives)} label={`training decisions · ${fmtNum(d.coded)} of ${fmtNum(d.documents)} coded`} labelPosition="below" />
          {d.positives + d.negatives > 0 ? <SegmentedPillBar aria-label="Training decisions" height={22} labelStyle="text" segments={[
            { id: 'p', label: `Positive ${d.positives}`, value: d.positives, style: 'lime' },
            { id: 'n', label: `Negative ${d.negatives}`, value: d.negatives, style: 'lavender' }].filter((x) => x.value > 0) as never} />
            : <div className="rv-muted rv-small">No decisions yet.</div>}
          {d.ignored > 0 && <div className="rv-muted rv-small">{fmtNum(d.ignored)} coded with other choices (ignored for training)</div>}
          {need > 0 && <div className="rv-small rv-warn">Needs {s.min_each} positive and {s.min_each} negative decisions to train</div>}
        </Card>
        <Card padding="md">
          <StatNumber size="l" value={m ? `v${m.version}` : '—'} label={m ? `model · ${m.trigger === 'auto' ? 'auto-trained' : 'trained'} ${fmtDate(m.trained_at, { seconds: false })}` : 'no model yet'} labelPosition="below" />
          {m && <div className="pr-kv"><span>Cross-validated AUC</span><b className="ui-tnum">{m.cv_auc == null ? '—' : m.cv_auc.toFixed(3)}</b><span className="rv-muted">{m.cv_folds ? `${m.cv_folds}-fold` : ''}</span></div>}
          {m && <div className="rv-muted rv-small">{fmtNum(m.positives)} positive · {fmtNum(m.negatives)} negative · {fmtNum(m.features)} features</div>}
          {p.training && <Badge tone="lavender" variant="soft" shape="pill">Training in background…</Badge>}
        </Card>
        <Card padding="md">
          <StatNumber size="l" value={d.estimate ? fmtNum(d.estimate.likely_relevant_uncoded) : '—'} label="uncoded documents scoring ≥ 50" labelPosition="below" />
          {d.estimate && <div className="rv-small"><span className="rv-muted">Expected relevant remaining ≈ </span><b className="ui-tnum">{fmtNum(Math.round(d.estimate.expected_relevant_uncoded))}</b> <Badge tone="neutral" variant="outline" size="sm" shape="pill">model estimate</Badge></div>}
          {!d.estimate && <div className="rv-muted rv-small">Available after the first training.</div>}
        </Card>
        <Card padding="md">
          <StatNumber size="l" value={fmtNum(p.since_train)} label={m ? 'decisions since last training' : 'decisions so far'} labelPosition="below" />
          {s.auto_retrain ? <ProgressLine value={Math.min(p.since_train, s.retrain_every)} max={s.retrain_every} valueText={`retrains every ${s.retrain_every}`} tone="lavender" thickness={6} aria-label="Progress to next automatic training" />
            : <div className="rv-muted rv-small">Automatic retraining is off</div>}
          <div className="rv-muted rv-small">Queue: {s.mode === 'relevance' ? 'highest score first' : 'most uncertain first'}{s.uncertainty_every ? `, every ${s.uncertainty_every}th a ${s.mode === 'relevance' ? 'uncertainty' : 'random'} sample` : ''}</div>
        </Card>
      </div>
      <div className="pr-grid">
        <Card title="Score distribution" subtitle="Documents per score band · coded decisions show how well the model separates" padding="md">
          {d.histogram.length ? <Histogram bins={d.histogram} /> : <div className="rv-muted rv-small">No scores yet.</div>}
        </Card>
        <Card title="Elusion tests" subtitle="Random sample of low-score, uncoded documents — QC of what would not be reviewed" padding="md"
          action={<Button size="sm" variant="secondary" leadingIcon={<FlaskConical size={14} aria-hidden="true" />} disabled={!m} onClick={onElusion}>New test</Button>}>
          {d.elusion.length ? <div className="pr-tests">{d.elusion.map((t) => <ElusionRow key={t.id} t={t} onBatch={onBatch} />)}</div>
            : <div className="rv-muted rv-small">No elusion test yet. When the queue mostly shows low scores, draw a sample below a cutoff and code it to estimate recall.</div>}
        </Card>
      </div>
      <Card title="Model history" subtitle="Every training run is recorded (audit log: prioritise.train) with the hash of its training labels" padding="sm">
        <table className="rv-table">
          <thead><tr><th>Version</th><th>Trained</th><th>By</th><th>Trigger</th><th className="num">Positive</th><th className="num">Negative</th><th className="num">CV AUC</th><th className="num">Features</th><th>Labels SHA-256</th></tr></thead>
          <tbody>
            {d.models.map((x) => (
              <tr key={x.id}><td>v{x.version}{x.id === m?.id ? <Badge tone="success" variant="soft" size="sm" shape="pill" className="pr-cur">current</Badge> : null}</td>
                <td>{fmtDate(x.trained_at, { seconds: false })}</td><td>{x.trained_by || '—'}</td><td>{x.trigger}</td><td className="num">{fmtNum(x.positives)}</td><td className="num">{fmtNum(x.negatives)}</td>
                <td className="num">{x.cv_auc == null ? '—' : x.cv_auc.toFixed(3)}</td><td className="num">{fmtNum(x.features)}</td><td className="ui-mono rv-small" title={x.labels_sha256}>{x.labels_sha256.slice(0, 12)}…</td></tr>
            ))}
            {!d.models.length && <tr><td colSpan={9} className="rv-muted">No model trained yet.</td></tr>}
          </tbody>
        </table>
      </Card>
    </div>
  );
}

function Histogram({ bins }: { bins: PrioBin[] }) {
  const max = Math.max(1, ...bins.map((b) => b.uncoded + b.positive + b.negative));
  const h = (n: number) => `${(n / max) * 100}%`;
  return (
    <div className="pr-hist">
      <div className="pr-hist__plot" role="img" aria-label="Score distribution: documents per 5-point score band">
        {bins.map((b) => (
          <div key={b.from} className="pr-hist__col" title={`Score ${b.from}–${b.to}: ${b.uncoded} uncoded, ${b.positive} coded positive, ${b.negative} coded negative`}>
            <span className="pr-hist__seg is-neg" style={{ height: h(b.negative) }} />
            <span className="pr-hist__seg is-pos" style={{ height: h(b.positive) }} />
            <span className="pr-hist__seg is-unc" style={{ height: h(b.uncoded) }} />
          </div>
        ))}
      </div>
      <div className="pr-hist__axis rv-muted"><span>0</span><span>25</span><span>50</span><span>75</span><span>100</span></div>
      <div className="pr-legend rv-small"><span><i className="is-unc" />Uncoded</span><span><i className="is-pos" />Coded positive</span><span><i className="is-neg" />Coded negative</span></div>
    </div>
  );
}

function ElusionRow({ t, onBatch }: { t: ElusionTest; onBatch: (id: number) => void }) {
  const e = t.estimate;
  return (
    <div className="pr-test">
      <div className="pr-test__head">
        <strong>Test {t.id}</strong>
        <span className="rv-muted rv-small">score &lt; {t.cutoff} · {fmtNum(t.sample_size)} of {fmtNum(t.population)} · model v{t.model_version} · {fmtDate(t.created_at, { seconds: false })}</span>
        <span style={{ flex: 1 }} />
        {t.batch_id && <Button size="sm" variant="ghost" onClick={() => onBatch(t.batch_id as number)}>{t.complete ? 'Open sample' : 'Review sample'}</Button>}
      </div>
      <ProgressLine value={t.reviewed} max={Math.max(1, t.sample_size)} valueText={`${t.reviewed} / ${t.sample_size} coded`} thickness={5} tone={t.complete ? 'lime' : 'lavender'} aria-label={`Elusion test ${t.id} progress`} />
      {e ? (
        <div className="pr-test__est">
          <div><span className="ui-micro rv-muted">Estimated recall</span><b className="ui-tnum">{fmtPct(e.recall)}</b><span className="rv-muted rv-small">95% CI {fmtPct(e.recall_low)}–{fmtPct(e.recall_high)}</span></div>
          <div><span className="ui-micro rv-muted">Elusion rate</span><b className="ui-tnum">{fmtPct(e.elusion_rate, 1)}</b><span className="rv-muted rv-small">{fmtPct(e.elusion_low, 1)}–{fmtPct(e.elusion_high, 1)}</span></div>
          <div><span className="ui-micro rv-muted">Relevant left below cutoff</span><b className="ui-tnum">≈ {fmtNum(Math.round(e.eluded))}</b><span className="rv-muted rv-small">{fmtNum(Math.round(e.eluded_low))}–{fmtNum(Math.round(e.eluded_high))}</span></div>
          <Badge tone="warn" variant="soft" size="sm" shape="pill">{t.complete ? 'Estimate' : 'Provisional estimate'}</Badge>
        </div>
      ) : <div className="rv-muted rv-small">Code the sample to compute the estimate ({t.positives} relevant so far).</div>}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- dialogs
function SettingsFields({ s, set }: { s: PrioSettings; set: (p: Partial<PrioSettings>) => void }) {
  return (
    <>
      <div className="rv-formrow">
        <label className="rv-label">Retrain every (decisions)<input className="rv-input" type="number" min={1} value={s.retrain_every} onChange={(e) => set({ retrain_every: Number(e.target.value) })} /></label>
        <label className="rv-label">Sample every (0 = off)<input className="rv-input" type="number" min={0} value={s.uncertainty_every} onChange={(e) => set({ uncertainty_every: Number(e.target.value) })} /></label>
      </div>
      <div className="rv-label">Queue order<PillSelect label="Queue order" value={s.mode} onChange={(v) => set({ mode: v as PrioMode })}
        options={[{ value: 'relevance', label: 'Most likely relevant first' }, { value: 'uncertainty', label: 'Most uncertain first (fastest learning)' }]} /></div>
      <Toggle checked={s.auto_retrain} onChange={(v) => set({ auto_retrain: v })} label="Retrain automatically in the background" description="A new model version is trained after the set number of new decisions on this field." />
      <div className="rv-formrow">
        <label className="rv-label">Random seed<input className="rv-input" type="number" value={s.seed} onChange={(e) => set({ seed: Number(e.target.value) })} /></label>
        <label className="rv-label">Minimum of each class<input className="rv-input" type="number" min={2} value={s.min_each} onChange={(e) => set({ min_each: Number(e.target.value) })} /></label>
      </div>
    </>
  );
}

const DEFAULTS: PrioSettings = { retrain_every: 20, auto_retrain: true, uncertainty_every: 10, mode: 'relevance', seed: 1729, C: 4, min_each: 5 };

function SetupDialog({ cid, onClose, onDone }: { cid: string; onClose: () => void; onDone: (p: PrioProject) => void }) {
  const toast = useToast();
  const fq = useQuery({ queryKey: qk.sub(cid, 'review', 'fields'), queryFn: () => rapi.fields(cid) });
  const fields = (fq.data || []).filter((f) => f.active && (f.kind === 'single' || f.kind === 'multi') && f.choices.length > 1);
  const [key, setKey] = useState('');
  const field = fields.find((f) => f.key === key) || fields[0];
  const [pos, setPos] = useState('');
  const positive = field && field.choices.includes(pos) ? pos : field?.choices[0] || '';
  const [neg, setNeg] = useState<string[] | null>(null);
  const negatives = neg ?? (field ? field.choices.filter((c) => c !== positive && !/further|review/i.test(c)) : []);
  const [s, setS] = useState<PrioSettings>(DEFAULTS);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (!field) return;
    setBusy(true);
    try { onDone(await papi.create(cid, { field_key: field.key, positive, negatives: negatives.filter((x) => x !== positive), settings: s })); }
    catch (e) { toast.show({ title: 'Could not create the project', description: errText(e), tone: 'alert' }); } finally { setBusy(false); }
  };
  return (
    <Dialog open onClose={onClose} title="New prioritisation project" size="md" description="The model learns from coding decisions on one field. Scores are an AI-suggested priority, not a determination."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!field || !negatives.filter((x) => x !== positive).length} onClick={submit}>Create project</Button></>}>
      {!fq.data ? <Skeleton lines={4} /> : !field ? <div className="rv-muted">No choice field with at least two choices exists (Coding fields tab).</div> : (
        <div className="rv-form">
          <div className="rv-formrow">
            <div className="rv-label">Coding field<PillSelect label="Coding field" value={field.key} onChange={(v) => { setKey(v); setPos(''); setNeg(null); }} options={fields.map((f) => ({ value: f.key, label: f.label }))} /></div>
            <div className="rv-label">Positive choice<PillSelect label="Positive choice" value={positive} onChange={(v) => { setPos(v); setNeg(null); }} options={field.choices.map((c) => ({ value: c, label: c }))} /></div>
          </div>
          <div className="rv-label">Negative examples
            <div className="pr-negs">{field.choices.filter((c) => c !== positive).map((c) => <Checkbox key={c} checked={negatives.includes(c)} onChange={(v) => setNeg(v ? [...negatives, c] : negatives.filter((x) => x !== c))} label={c} />)}</div>
            <span className="rv-muted rv-small">Choices left unticked (e.g. “Needs further review”) are ignored for training.</span>
          </div>
          <SettingsFields s={s} set={(p) => setS((x) => ({ ...x, ...p }))} />
        </div>
      )}
    </Dialog>
  );
}

function SettingsDialog({ cid, project, onClose, onDone }: { cid: string; project: PrioProject; onClose: () => void; onDone: () => void }) {
  const toast = useToast();
  const [s, setS] = useState<PrioSettings>(project.settings);
  const [name, setName] = useState(project.name);
  const [busy, setBusy] = useState(false);
  const save = async (active = true) => {
    setBusy(true);
    try { await papi.update(cid, project.id, active ? { name, settings: s } : { active: false }); onDone(); }
    catch (e) { toast.show({ title: 'Could not save', description: errText(e), tone: 'alert' }); } finally { setBusy(false); }
  };
  return (
    <Dialog open onClose={onClose} title="Project settings" size="md" description="Changes are recorded in the audit log and apply from the next training run."
      footer={<><Button variant="ghost" onClick={() => { if (window.confirm('Retire this project? Its models and history are kept.')) void save(false); }}>Retire project</Button><span style={{ flex: 1 }} /><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={() => save()}>Save</Button></>}>
      <div className="rv-form">
        <label className="rv-label">Name<input className="rv-input" value={name} onChange={(e) => setName(e.target.value)} /></label>
        <SettingsFields s={s} set={(p) => setS((x) => ({ ...x, ...p }))} />
      </div>
    </Dialog>
  );
}

function ElusionDialog({ cid, project, onClose, onDone }: { cid: string; project: PrioProject; onClose: () => void; onDone: (t: ElusionTest) => void }) {
  const toast = useToast();
  const me = useExaminerName();
  const [cutoff, setCutoff] = useState(30);
  const [size, setSize] = useState(100);
  const [batch, setBatch] = useState(true);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try { onDone(await papi.elusion(cid, project.id, { cutoff, sample_size: size, create_batch: batch, reviewer: me || undefined })); }
    catch (e) { toast.show({ title: 'Could not create the test', description: errText(e), tone: 'alert' }); } finally { setBusy(false); }
  };
  return (
    <Dialog open onClose={onClose} title="New elusion test" size="sm"
      description="A seeded random sample of uncoded documents scoring below the cutoff. Code them normally; the share found relevant estimates what the low-score pile still contains and the recall of the review so far."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={cutoff <= 0 || cutoff > 100 || size < 1} onClick={submit}>Draw sample</Button></>}>
      <div className="rv-form">
        <div className="rv-formrow">
          <label className="rv-label">Score cutoff (below)<input className="rv-input" type="number" min={1} max={100} value={cutoff} onChange={(e) => setCutoff(Number(e.target.value))} /></label>
          <label className="rv-label">Sample size<input className="rv-input" type="number" min={1} max={5000} value={size} onChange={(e) => setSize(Number(e.target.value))} /></label>
        </div>
        <Checkbox checked={batch} onChange={setBatch} label="Create a review batch for the sample" />
        <div className="rv-muted rv-small">Results are statistical estimates (95% Wilson interval) and are always labelled as estimates.</div>
      </div>
    </Dialog>
  );
}
