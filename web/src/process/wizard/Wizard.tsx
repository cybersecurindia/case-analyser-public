// New-case / add-evidence wizard: Case details → Evidence sources → Processing options → Review & start.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, ArrowRight, Check, Play } from 'lucide-react';
import { useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtNum } from '../../lib/format';
import { useToast } from '../../components/ui';
import { papi, type ScanResult } from '../api';
import { DEFAULT_OPTIONS, PRESETS, lastProfileId, loadProfiles, parsePasswords, toIngestOptions, type ProcOptions } from '../options';
import { enqueue, getQueue, newKey, setQueue, type QueueItem } from '../queue';
import { rememberRecent } from '../recent';
import type { Go } from '../App';
import CaseStep, { type CaseForm } from './CaseStep';
import SourcesStep from './SourcesStep';
import OptionsStep from './OptionsStep';
import ReviewStep from './ReviewStep';

export interface SourceDraft {
  key: string;
  path: string;
  label: string;
  custodian: string;
  notes: string;
  scan: ScanResult | null;
  scanning: boolean;
  scanError: string | null;
}

export interface KwDraft { key: string; name: string; terms: string }

export interface WizardState {
  form: CaseForm;
  sources: SourceDraft[];
  options: ProcOptions;
  profileId: string;
  passwords: string;
  keywordLists: KwDraft[];
}

type StepId = 'case' | 'sources' | 'options' | 'review';
const STEP_META: Record<StepId, { title: string; hint: string }> = {
  case: { title: 'Case details', hint: 'Name, reference, examiner, location' },
  sources: { title: 'Evidence sources', hint: 'Folders to process' },
  options: { title: 'Processing options', hint: 'Containers, OCR, keywords' },
  review: { title: 'Review & start', hint: 'Check and start processing' },
};

function initialState(): WizardState {
  const pid = lastProfileId();
  const prof = [...PRESETS, ...loadProfiles()].find((p) => p.id === pid) || PRESETS[0];
  let examiner = '';
  try { examiner = localStorage.getItem('ca.examiner') || ''; } catch { /* ignore */ }
  return {
    form: { name: '', case_number: '', examiner, agency: '', unit: '', description: '', location: '' },
    sources: [],
    options: { ...DEFAULT_OPTIONS, ...prof.options },
    profileId: prof.id,
    passwords: '',
    keywordLists: [],
  };
}

export default function Wizard({ mode, cid, go }: { mode: 'new' | 'add'; cid?: string; go: Go }) {
  const steps: StepId[] = mode === 'new' ? ['case', 'sources', 'options', 'review'] : ['sources', 'options', 'review'];
  const [idx, setIdx] = useState(0);
  const [maxIdx, setMaxIdx] = useState(0);
  const [st, setSt] = useState<WizardState>(initialState);
  const [starting, setStarting] = useState<string | null>(null);
  const [startError, setStartError] = useState<string | null>(null);
  const [locationOk, setLocationOk] = useState<boolean | null>(null);
  const desk = useDesktop();
  const toast = useToast();
  const qc = useQueryClient();

  const defaults = useQuery({ queryKey: ['pdefaults'], queryFn: papi.defaults, staleTime: Infinity });
  const caseStatus = useQuery({ queryKey: ['pstatus', cid], queryFn: () => papi.status(cid!), enabled: !!cid });
  const existingLists = useQuery({ queryKey: ['kwlists', cid], queryFn: () => papi.keywordLists(cid!), enabled: !!cid, meta: { silent: true } });

  // default case location: desktop shell's Documents\Cases (else the server workspace)
  useEffect(() => {
    if (mode !== 'new' || st.form.location) return;
    let cancelled = false;
    (async () => {
      let loc = '';
      if (desk.api) {
        try { loc = (await desk.api.app_info()).default_case_dir || ''; } catch { /* ignore */ }
      }
      if (!loc && defaults.data) loc = defaults.data.workspace;
      if (loc && !cancelled) setSt((s) => (s.form.location ? s : { ...s, form: { ...s.form, location: loc } }));
    })();
    return () => { cancelled = true; };
  }, [mode, desk.api, defaults.data, st.form.location]);

  const update = useCallback(<K extends keyof WizardState>(k: K, v: WizardState[K] | ((p: WizardState[K]) => WizardState[K])) => {
    setSt((s) => ({ ...s, [k]: typeof v === 'function' ? (v as (p: WizardState[K]) => WizardState[K])(s[k]) : v }));
  }, []);

  const step = steps[idx];
  const sourceProblems = useMemo(() => {
    const p: string[] = [];
    if (!st.sources.length) p.push('Add at least one evidence folder.');
    if (st.sources.some((s) => s.scanning)) p.push('Waiting for the pre-scan to finish…');
    const bad = st.sources.filter((s) => s.scanError);
    if (bad.length) p.push(`${bad.length} source${bad.length > 1 ? 's' : ''} cannot be read — fix or remove ${bad.length > 1 ? 'them' : 'it'}.`);
    return p;
  }, [st.sources]);

  const canNext = (s: StepId): string | null => {
    if (s === 'case') {
      if (!st.form.name.trim()) return 'Enter a case name.';
      if (!st.form.location.trim()) return 'Choose where the case folder is created.';
      if (locationOk === false) return 'The case location is not a writable folder.';
    }
    if (s === 'sources' && sourceProblems.length) return sourceProblems[0];
    return null;
  };

  const goto = (i: number) => {
    for (let k = 0; k < i; k++) {
      const err = canNext(steps[k]);
      if (err) { setIdx(k); toast('error', STEP_META[steps[k]].title, err); return; }
    }
    setIdx(i);
    setMaxIdx((m) => Math.max(m, i));
  };

  const start = async () => {
    setStartError(null);
    let caseId = cid || '';
    let casePath = caseStatus.data?.case.path || '';
    try {
      if (mode === 'new') {
        setStarting('Creating case folder…');
        const f = st.form;
        if (f.examiner.trim()) { try { localStorage.setItem('ca.examiner', f.examiner.trim()); } catch { /* ignore */ } }
        const c = await papi.createCase({ name: f.name.trim(), description: f.description.trim() || undefined, examiner: f.examiner.trim() || undefined, location: f.location.trim() || undefined });
        caseId = c.id;
        casePath = c.path;
        const extra = { case_number: f.case_number.trim(), agency: f.agency.trim(), unit: f.unit.trim() };
        if (Object.values(extra).some(Boolean)) {
          setStarting('Saving case details…');
          await papi.setInfo(caseId, extra);
        }
        rememberRecent({ path: c.path, name: c.name, id: c.id });
      }
      const lists = st.keywordLists.filter((l) => l.name.trim() && l.terms.trim());
      for (const l of lists) {
        setStarting(`Creating keyword list “${l.name.trim()}”…`);
        await papi.createKeywordList(caseId, { name: l.name.trim(), terms: l.terms });
      }
      setStarting('Queueing evidence…');
      const pw = parsePasswords(st.passwords);
      const items: QueueItem[] = st.sources.map((s) => ({
        key: newKey(), path: s.path, label: s.label.trim(), custodian: s.custodian.trim(), notes: s.notes.trim(),
        options: toIngestOptions(st.options, pw, s.notes), profile: st.profileId, added_at: new Date().toISOString(),
        scan: s.scan ? { files: s.scan.files, folders: s.scan.folders, bytes: s.scan.bytes, partial: s.scan.partial, containers: s.scan.containers.total } : null,
      }));
      // a new run starts when nothing from the previous one is still running or waiting
      const prev = getQueue(casePath);
      if (prev && !prev.pending.length && !caseStatus.data?.active) {
        setQueue(casePath, caseId, (q) => ({ ...q, started: [], error: null, paused: false }));
      }
      enqueue(casePath, caseId, items);
      qc.invalidateQueries({ queryKey: ['pstatus', caseId] });
      qc.invalidateQueries({ queryKey: ['cases'] });
      toast('success', mode === 'new' ? 'Case created — processing started' : 'Evidence queued',
        `${items.length} evidence source${items.length > 1 ? 's' : ''} will be processed one after another.`);
      go({ kind: 'case', cid: caseId, tab: 'processing' }, { replace: true });
    } catch (e) {
      const msg = (e as Error).message;
      setStartError(msg);
      if (mode === 'new' && caseId) {
        toast('error', 'Case created, but processing could not be queued', msg);
        go({ kind: 'case', cid: caseId, tab: 'processing' }, { replace: true });
      }
    } finally {
      setStarting(null);
    }
  };

  const err = canNext(step);
  const totals = st.sources.reduce((a, s) => ({ files: a.files + (s.scan?.files || 0), bytes: a.bytes + (s.scan?.bytes || 0) }), { files: 0, bytes: 0 });
  const stepSummary = (s: StepId): string => {
    if (s === 'case') return st.form.name.trim() || STEP_META.case.hint;
    if (s === 'sources') return st.sources.length ? `${st.sources.length} source${st.sources.length > 1 ? 's' : ''} · ${fmtNum(totals.files)} files · ${fmtBytes(totals.bytes)}` : STEP_META.sources.hint;
    if (s === 'options') {
      const p = [...PRESETS, ...loadProfiles()].find((x) => x.id === st.profileId);
      const kw = st.keywordLists.filter((l) => l.name.trim() && l.terms.trim()).length;
      return `${p?.name || 'Custom'}${kw ? ` · ${kw} keyword list${kw > 1 ? 's' : ''}` : ''}`;
    }
    return STEP_META.review.hint;
  };

  return (
    <div className="pp-split">
      <aside className="pp-rail">
        <div className="pp-rail-h">
          <div className="section-title">{mode === 'new' ? 'New case' : 'Add evidence'}</div>
          {mode === 'add' && caseStatus.data && (
            <div className="pp-rail-case">
              <b className="ellipsis">{caseStatus.data.case.name}</b>
              {caseStatus.data.case.case_number && <span className="faint small">{caseStatus.data.case.case_number}</span>}
              <span className="faint small">{caseStatus.data.evidence.length} evidence source{caseStatus.data.evidence.length === 1 ? '' : 's'} already in case</span>
            </div>
          )}
        </div>
        <nav className="pp-steps">
          {steps.map((s, i) => {
            const state = i < idx ? 'done' : i === idx ? 'cur' : 'todo';
            return (
              <button key={s} className={`pp-step ${state}`} onClick={() => (i <= maxIdx || i === idx + 1 ? goto(i) : undefined)} disabled={i > maxIdx + 1}>
                <span className="num">{state === 'done' ? <Check size={13} strokeWidth={3} /> : i + 1}</span>
                <span className="grow" style={{ minWidth: 0 }}>
                  <span className="t">{STEP_META[s].title}</span>
                  <span className="h ellipsis">{stepSummary(s)}</span>
                </span>
              </button>
            );
          })}
        </nav>
        <div className="grow" />
        <button className="btn ghost sm" style={{ alignSelf: 'flex-start' }} onClick={() => (cid ? go({ kind: 'case', cid, tab: 'processing' }) : go({ kind: 'start' }))}>
          <ArrowLeft size={14} /> Cancel
        </button>
      </aside>
      <div className="pp-wiz">
        <div className="pp-wiz-scroll">
          <div className="pp-wiz-inner">
            {step === 'case' && <CaseStep form={st.form} setForm={(f) => update('form', f)} onLocationChecked={setLocationOk} />}
            {step === 'sources' && <SourcesStep sources={st.sources} setSources={(f) => update('sources', f)}
              existing={caseStatus.data?.evidence || []} problems={sourceProblems} />}
            {step === 'options' && <OptionsStep st={st} update={update} existingLists={existingLists.data || []} />}
            {step === 'review' && <ReviewStep mode={mode} st={st} caseName={caseStatus.data?.case.name}
              casePath={caseStatus.data?.case.path} existingLists={existingLists.data || []} cpu={defaults.data?.cpu_count}
              error={startError} onEdit={(s) => goto(steps.indexOf(s as StepId))} />}
          </div>
        </div>
        <div className="pp-wiz-foot">
          <button className="btn" onClick={() => setIdx(Math.max(0, idx - 1))} disabled={idx === 0 || !!starting}><ArrowLeft size={14} /> Back</button>
          <span className="faint small">Step {idx + 1} of {steps.length}</span>
          <div className="grow" />
          {err && <span className="small" style={{ color: 'var(--warn)' }}>{err}</span>}
          {step !== 'review' ? (
            <button className="btn primary" disabled={!!err} onClick={() => goto(idx + 1)}>Next: {STEP_META[steps[idx + 1]].title} <ArrowRight size={14} /></button>
          ) : (
            <button className="btn primary pp-startbtn" disabled={!!starting || !st.sources.length} onClick={start}>
              <Play size={14} /> {starting || (mode === 'new' ? 'Create case & start processing' : `Start processing ${st.sources.length} source${st.sources.length > 1 ? 's' : ''}`)}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
