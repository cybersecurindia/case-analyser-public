// Route /cases/:caseId/data-export — the "Export data" wizard (analyser/features/data_export/):
// 1 Scope → 2 Mode (tree / category / deleted / carved) → 3 Options & filters → 4 Output → 5 Review (dry-run plan) → Start,
// then live progress (cancel / resume) and the result; History of past exports on the side.
// Entry points pass a preset scope in the URL: dataExportHref(cid, scope, label) (Analyse, Evidence, Key evidence, Tags).
import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import { ArrowLeft, ArrowRight, FolderDown, Play } from 'lucide-react';
import { Button, Card, Stepper } from '../../ui';
import { api } from '../../api/client';
import { qk, useCaseDetail, useCaseId } from '../../lib/hooks';
import { useCaseTz } from '../../lib/format';
import { toast } from '../../components/ui';
import { Page, PageHead } from '../../pages/screenKit';
import { dxApi, MODE_LABEL, parseScope } from './api';
import { buildRequest, destProblem, initialState, type WizState } from './state';
import { ScopeStep, scopeReady } from './steps/ScopeStep';
import { ModeStep } from './steps/ModeStep';
import { OptionsStep } from './steps/OptionsStep';
import { OutputStep, outputProblem } from './steps/OutputStep';
import { ReviewStep } from './steps/ReviewStep';
import { RunView } from './RunView';
import { HistoryPanel } from './HistoryPanel';
import './dataexport.css';

const STEPS = [
  { id: 'scope', label: 'Scope' }, { id: 'mode', label: 'Layout' }, { id: 'options', label: 'Options' },
  { id: 'output', label: 'Output' }, { id: 'review', label: 'Review' },
];
const jobKey = (cid: string) => `ca.dx.job.${cid}`;

function scopeText(s: WizState, evLabels: Map<number, string>, tagNames: Map<number, string>): string {
  switch (s.scopeKind) {
    case 'all': return 'Whole case';
    case 'evidence': return s.evidenceIds.map((i) => evLabels.get(i) ?? `#${i}`).join(', ') || 'Evidence';
    case 'tags': return `Tag ${s.tagIds.map((i) => tagNames.get(i) ?? `#${i}`).join(', ')}`;
    case 'key_evidence': return 'Key evidence';
    case 'search': return s.presetLabel || 'Search results';
    case 'items': return s.presetLabel || 'Checked items';
    case 'vpath': return s.presetLabel || 'Folders';
  }
}

export function DataExportPage() {
  const cid = useCaseId();
  const qc = useQueryClient();
  const [sp] = useSearchParams();
  const caseTz = useCaseTz();
  const cs = useCaseDetail(cid).data;
  const tags = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const preset = useMemo(() => parseScope(sp.get('scope')), [sp]);
  const presetLabel = sp.get('label') || '';
  const [s, setS] = useState<WizState>(() => initialState(preset, presetLabel, caseTz));
  const [step, setStep] = useState(0);
  const [confirm, setConfirm] = useState('');
  const [touched, setTouched] = useState(false);
  // ?job=<id> deep-links to a running / finished export; otherwise the last export started here is re-attached.
  const [jobId, setJobIdRaw] = useState<number | string | null>(() => { const q = sp.get('job'); if (q) return /^\d+$/.test(q) ? Number(q) : q; try { return JSON.parse(localStorage.getItem(jobKey(cid)) || 'null'); } catch { return null; } });
  const setJobId = (id: number | string | null) => { setJobIdRaw(id); try { if (id == null) localStorage.removeItem(jobKey(cid)); else localStorage.setItem(jobKey(cid), JSON.stringify(id)); } catch { /* private mode */ } };
  const headRef = useRef<HTMLDivElement>(null);

  // A new entry point (different preset in the URL) restarts the wizard.
  const presetKey = sp.get('scope') ?? '';
  const lastPreset = useRef(presetKey);
  useEffect(() => {
    if (lastPreset.current === presetKey) return;
    lastPreset.current = presetKey;
    setS(initialState(preset, presetLabel, caseTz)); setStep(0); setTouched(false); setConfirm('');
    if (presetKey) setJobId(null);
  }, [presetKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const set = (p: Partial<WizState>) => setS((x) => ({ ...x, ...p }));
  const evLabels = useMemo(() => new Map((cs?.evidence ?? []).map((e) => [e.id, e.label])), [cs]);
  const tagNames = useMemo(() => new Map((tags.data ?? []).map((t) => [t.id, t.name])), [tags.data]);
  const scopeLabel = scopeText(s, evLabels, tagNames);
  // Default title follows scope + mode until the examiner edits it.
  useEffect(() => { if (!s.titleEdited) set({ title: `${MODE_LABEL[s.mode]} — ${scopeLabel}`.slice(0, 120) }); }, [s.mode, scopeLabel, s.titleEdited]); // eslint-disable-line react-hooks/exhaustive-deps

  const request = useMemo(() => buildRequest(s), [s]);
  const reqKey = JSON.stringify(request);
  const plan = useQuery({ queryKey: qk.sub(cid, 'dx-plan', reqKey), queryFn: () => dxApi.plan(cid, request), enabled: step === 4 && !jobId, retry: false, staleTime: 30_000, meta: { silent: true } });
  const start = useMutation({
    mutationFn: () => dxApi.start(cid, request),
    onSuccess: (r) => { setJobId(r.job_id); qc.invalidateQueries({ queryKey: qk.sub(cid, 'dx-history') }); },
    onError: (e) => toast('error', 'The export could not start', (e as Error).message),
  });

  const blockers: (string | null)[] = [
    scopeReady(s),
    null,
    null,
    destProblem(s.output.dest, cs?.path) ?? outputProblem(s, confirm),
    plan.data ? (plan.data.free_space_ok === false ? 'Not enough free space at the destination.' : !plan.data.files && !plan.data.manifest_only ? 'Nothing to export.' : null) : plan.isError ? 'The plan failed.' : 'Calculating the plan…',
  ];
  const go = (i: number) => { setStep(i); setTimeout(() => headRef.current?.querySelector<HTMLElement>('.dx-step__title')?.focus(), 0); };
  const next = () => { if (step === 3) setTouched(true); if (!blockers[step]) go(step + 1); };

  const summary = [
    { label: 'Scope', value: scopeLabel },
    { label: 'Layout', value: MODE_LABEL[s.mode] },
    { label: 'Destination', value: s.output.dest || '—' },
    { label: 'Output', value: s.output.kind === 'zip' ? `ZIP${s.output.split_gb ? `, ${s.output.split_gb} GB parts` : ''}${s.output.password ? ', AES-256 password' : ''}` : 'Folder' },
    { label: 'Title', value: s.title || 'Data export' },
    ...(typeof plan.data?.raw.export_root === 'string' ? [{ label: 'Written to', value: plan.data.raw.export_root }] : []),
  ];

  return (
    <Page className="dx-page">
      <PageHead title={<span className="dx-h"><FolderDown size={22} aria-hidden /> Export data</span>}
        subtitle="Copy files out of the case — in their original folders, by category, deleted only or carved only — with a manifest (SHA-256 of every file, original path, status) and a summary PDF. Nothing in the case changes; the export is recorded in the audit log." />
      <div className="dx-layout">
        <Card className="dx-wizard" padding="md">
          {jobId != null ? (
            <RunView cid={cid} jobId={jobId} onResumed={(id) => setJobId(id)}
              onNew={() => { setJobId(null); setS(initialState(preset, presetLabel, caseTz)); setStep(0); setTouched(false); setConfirm(''); }}
              onClose={() => { setJobId(null); setStep(4); }} />
          ) : (
            <>
              <Stepper steps={STEPS.map((x, i) => ({ ...x, hint: i === step ? `Step ${i + 1} of ${STEPS.length}` : undefined }))} current={step} onStepClick={go} aria-label="Export steps" className="dx-stepper" />
              <div ref={headRef} className="dx-body" onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (step < 4) next(); else if (!blockers[4]) start.mutate(); }
              }}>
                {step === 0 && <ScopeStep cid={cid} s={s} set={set} />}
                {step === 1 && <ModeStep s={s} set={set} />}
                {step === 2 && <OptionsStep cid={cid} s={s} set={set} />}
                {step === 3 && <OutputStep cid={cid} s={s} set={set} confirm={confirm} setConfirm={setConfirm} touched={touched} />}
                {step === 4 && <ReviewStep plan={plan.data} loading={plan.isFetching} error={plan.isError ? (plan.error as Error).message : null} onRefresh={() => plan.refetch()} summary={summary} />}
              </div>
              <div className="dx-foot">
                <Button variant="ghost" leadingIcon={<ArrowLeft size={15} />} disabled={step === 0} onClick={() => go(step - 1)}>Back</Button>
                <span className="dx-foot__why dx-faint" aria-live="polite">{step < 4 && (step !== 3 || touched) ? blockers[step] ?? '' : ''}</span>
                {step < 4
                  ? <Button variant="primary" trailingIcon={<ArrowRight size={15} />} onClick={next} disabled={step !== 3 && !!blockers[step]} data-testid="dx-next">Next</Button>
                  : <Button variant="primary" leadingIcon={<Play size={15} />} onClick={() => start.mutate()} loading={start.isPending} disabled={!!blockers[4]} data-testid="dx-start">Start export</Button>}
              </div>
            </>
          )}
        </Card>
        <HistoryPanel cid={cid} activeId={jobId} onOpen={(id) => setJobId(id)} />
      </div>
    </Page>
  );
}
