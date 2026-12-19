// New-case / add-evidence wizard: Case details → Evidence sources → Processing options → Review & start.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, ArrowRight, Play, TriangleAlert } from 'lucide-react';
import { useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtNum } from '../../lib/format';
import { Button } from '../../ui';
import { papi, type DupCheck, type ScanResult } from '../api';
import { DEFAULT_OPTIONS, PRESETS, lastProfileId, loadProfiles, parsePasswords, toIngestOptions, type ProcOptions } from '../options';
import { enqueue, getQueue, newKey, setQueue, type QueueItem } from '../queue';
import { rememberRecent } from '../recent';
import { useNotify } from '../notify';
import type { Go } from '../App';
import CaseStep, { type CaseForm } from './CaseStep';
import SourcesStep from './SourcesStep';
import OptionsStep from './OptionsStep';
import ReviewStep from './ReviewStep';
import WizardSteps from './WizardSteps';
import { imageIngestOptions, type ImageDraft } from '../../features/images';
import { TemplatePicker, tplApi, type TemplateSummary } from '../../features/templates';
import { mobileProblem, type MobileProbe } from './MobileSource';

export interface SourceDraft {
  key: string;
  path: string;
  label: string;
  custodian: string;
  notes: string;
  scan: ScanResult | null;
  scanning: boolean;
  scanError: string | null;
  /** 'image' = forensic disk image (probe instead of folder pre-scan); 'mobile' = mobile extraction file or
   * iTunes / Huawei backup folder (analyser/ingest/file_evidence.py); absent = folder */
  kind?: 'folder' | 'image' | 'mobile';
  image?: ImageDraft;
  mobile?: MobileProbe | null;
  /** password for an encrypted mobile extraction (added to this run's password list, never saved) */
  mobilePassword?: string;
  /** duplicate-source check against the evidence already in the case (add-evidence mode) */
  dup?: DupCheck | null;
  dupChecking?: boolean;
  /** the duplicate dialog is waiting for an answer */
  dupAsk?: boolean;
  /** 'new_only' = add only files whose content is not yet in the case */
  mode?: 'all' | 'new_only';
  /** targeted processing for this source only (one-click "Analyse remote access only"); null/absent = run options */
  targeted?: string[] | null;
  /** disk images: 'full' = full file listing (slower); absent = quick triage (targeted_listing) */
  targetedListing?: 'quick' | 'full';
}

export interface KwDraft { key: string; name: string; terms: string }

export interface WizardState {
  form: CaseForm;
  sources: SourceDraft[];
  options: ProcOptions;
  profileId: string;
  passwords: string;
  keywordLists: KwDraft[];
  /** case template (analyser/features/templates.py) applied right after the case is created; '' = none */
  templateId?: string;
}

type StepId = 'case' | 'sources' | 'options' | 'review';
const STEP_META: Record<StepId, { title: string; hint: string; lead: string }> = {
  case: { title: 'Case details', hint: 'Name, reference, location', lead: 'These details are stored in the case and printed on processing and examination reports.' },
  sources: { title: 'Evidence sources', hint: 'Folders, disk images or mobile extractions', lead: 'Add each pre-extracted logical folder, forensic disk image or mobile extraction (one per device or custodian). Folders are pre-scanned and images and mobile extractions are read (partitions, device, encryption) so you can see what will be processed; processing runs them one after another.' },
  options: { title: 'Processing options', hint: 'Containers, OCR, keywords', lead: 'Choose what processing extracts. Options apply to every evidence source added in this run.' },
  review: { title: 'Review & start', hint: 'Check and start', lead: 'Processing runs in the background — you can close this window; it continues and the dashboard picks it up again when you reopen the case.' },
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
  const toast = useNotify();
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

  const pickTemplate = useCallback((id: string, t: TemplateSummary | null) => {
    // the template's processing preset is merged into the options the examiner reviews in the next step
    const known = t ? Object.fromEntries(Object.entries(t.processing).filter(([k]) => k in DEFAULT_OPTIONS)) : {};
    setSt((s) => ({ ...s, templateId: id, options: { ...s.options, ...known } as ProcOptions }));
  }, []);

  const step = steps[idx];
  const sourceProblems = useMemo(() => {
    const p: string[] = [];
    if (!st.sources.length) p.push('Add at least one evidence folder, disk image or mobile extraction.');
    if (st.sources.some((s) => s.scanning)) p.push(st.sources.some((s) => s.scanning && s.kind === 'image') ? 'Waiting for the disk image to be read…' : st.sources.some((s) => s.scanning && s.kind === 'mobile') ? 'Waiting for the mobile extraction to be read…' : 'Waiting for the pre-scan to finish…');
    const unsup = st.sources.filter((s) => s.kind === 'mobile' && mobileProblem(s.mobile));
    if (unsup.length) p.push(`${unsup[0].label || unsup[0].path} cannot be processed (${unsup[0].mobile?.label || 'format not supported'}) — see its details, then remove it.`);
    if (st.sources.some((s) => s.dupAsk)) p.push('Decide how to add the source that is already in this case.');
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
    document.querySelector('.pp-content')?.scrollTo(0, 0);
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
      if (mode === 'new' && st.templateId) {
        setStarting('Applying case template…');
        try {
          await tplApi.apply(caseId, st.templateId, undefined, false);
        } catch (e) {
          toast('error', 'Case template not applied', `${(e as Error).message} — apply it later in MIRA Examine › Templates.`);
        }
      }
      const lists = st.keywordLists.filter((l) => l.name.trim() && l.terms.trim());
      for (const l of lists) {
        setStarting(`Creating keyword list “${l.name.trim()}”…`);
        await papi.createKeywordList(caseId, { name: l.name.trim(), terms: l.terms });
      }
      setStarting('Queueing evidence…');
      const pw = parsePasswords(st.passwords);
      const items: QueueItem[] = st.sources.map((s) => {
        const spw = s.kind === 'mobile' && s.mobilePassword?.trim() && !pw.includes(s.mobilePassword.trim()) ? [...pw, s.mobilePassword.trim()] : pw;
        return {
        key: newKey(), path: s.path, label: s.label.trim(), custodian: s.custodian.trim(), notes: s.notes.trim(),
        options: {
          ...(s.kind === 'image' && s.image ? { ...toIngestOptions(st.options, spw, s.notes), ...imageIngestOptions(s.image) } : toIngestOptions(st.options, spw, s.notes)),
          ...(s.mode === 'new_only' ? { mode: 'new_only' } : {}),
          ...(s.targeted && s.targeted.length ? { targeted_modules: s.targeted, ...(s.targetedListing ? { targeted_listing: s.targetedListing } : {}) } : {}),
        },
        ...(s.kind === 'image' ? { kind: 'image' as const } : s.kind === 'mobile' ? { kind: 'mobile' as const } : {}),
        profile: st.profileId, added_at: new Date().toISOString(),
        scan: s.kind === 'image' && s.image?.probe ? { files: 0, folders: 0, bytes: s.image.probe.size, partial: true, containers: 0 }
          : s.kind === 'mobile' && s.mobile ? { files: 0, folders: 0, bytes: s.mobile.size || 0, partial: true, containers: 1 }
            : s.scan ? { files: s.scan.files, folders: s.scan.folders, bytes: s.scan.bytes, partial: s.scan.partial, containers: s.scan.containers.total } : null,
        };
      });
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
  const totals = st.sources.reduce((a, s) => ({ files: a.files + (s.scan?.files || 0), bytes: a.bytes + (s.scan?.bytes || s.image?.probe?.size || s.mobile?.size || 0) }), { files: 0, bytes: 0 });
  const stepSummary = (s: StepId): string => {
    if (s === 'case') return st.form.name.trim() || STEP_META.case.hint;
    if (s === 'sources') return st.sources.length ? `${st.sources.length} source${st.sources.length > 1 ? 's' : ''} · ${st.sources.every((x) => x.kind === 'image' || x.kind === 'mobile') ? '' : `${fmtNum(totals.files)} files · `}${fmtBytes(totals.bytes)}` : STEP_META.sources.hint;
    if (s === 'options') {
      const p = [...PRESETS, ...loadProfiles()].find((x) => x.id === st.profileId);
      const kw = st.keywordLists.filter((l) => l.name.trim() && l.terms.trim()).length;
      return `${p?.name || 'Custom'}${kw ? ` · ${kw} keyword list${kw > 1 ? 's' : ''}` : ''}`;
    }
    return STEP_META.review.hint;
  };
  const cancel = () => (cid ? go({ kind: 'case', cid, tab: 'processing' }) : go({ kind: 'start' }));

  return (
    <div className="pp-page pp-wiz">
      <header className="pp-pagehead">
        <div className="pp-pagehead__titles">
          <div className="ui-micro ui-muted">
            {mode === 'new' ? 'New case' : <>Add evidence · {caseStatus.data?.case.name || '…'}{caseStatus.data ? ` · ${caseStatus.data.evidence.length} source${caseStatus.data.evidence.length === 1 ? '' : 's'} already in case` : ''}</>}
          </div>
          <h1 className="ui-display-m pp-pagehead__title">{STEP_META[step].title}</h1>
          <p className="pp-pagehead__lead">{STEP_META[step].lead}</p>
        </div>
        <Button variant="ghost" leadingIcon={<ArrowLeft size={15} />} onClick={cancel}>Cancel</Button>
      </header>

      <WizardSteps current={idx} steps={steps.map((s) => ({ id: s, label: STEP_META[s].title, hint: stepSummary(s) }))}
        reachable={(i) => i <= maxIdx || i === idx + 1} onPick={goto} />

      <div className="pp-wiz__body">
        {step === 'case' && (
          <div className="pp-stack">
            <CaseStep form={st.form} setForm={(f) => update('form', f)} onLocationChecked={setLocationOk} />
            <TemplatePicker value={st.templateId || ''} onChange={pickTemplate} />
          </div>
        )}
        {step === 'sources' && <SourcesStep cid={cid} sources={st.sources} setSources={(f) => update('sources', f)}
          existing={caseStatus.data?.evidence || []} problems={sourceProblems} />}
        {step === 'options' && <OptionsStep st={st} update={update} existingLists={existingLists.data || []} />}
        {step === 'review' && <ReviewStep mode={mode} st={st} caseName={caseStatus.data?.case.name}
          casePath={caseStatus.data?.case.path} existingLists={existingLists.data || []} cpu={defaults.data?.cpu_count}
          error={startError} onEdit={(s) => goto(steps.indexOf(s as StepId))} />}
      </div>

      <footer className="pp-wiz__foot">
        <Button variant="secondary" leadingIcon={<ArrowLeft size={15} />} onClick={() => setIdx(Math.max(0, idx - 1))} disabled={idx === 0 || !!starting}>Back</Button>
        <span className="ui-small ui-muted ui-tnum">Step {idx + 1} of {steps.length}</span>
        <div className="pp-grow" />
        {err && <span className="pp-foot__err" role="status"><TriangleAlert size={15} aria-hidden="true" /> {err}</span>}
        {step !== 'review' ? (
          <Button variant="primary" disabled={!!err} trailingIcon={<ArrowRight size={15} />} onClick={() => goto(idx + 1)}>Next: {STEP_META[steps[idx + 1]].title}</Button>
        ) : (
          <Button variant="accent" size="lg" loading={!!starting} disabled={!st.sources.length} leadingIcon={<Play size={16} />} onClick={start}>
            {starting || (mode === 'new' ? 'Create case & start processing' : `Start processing ${st.sources.length} source${st.sources.length > 1 ? 's' : ''}`)}
          </Button>
        )}
      </footer>
    </div>
  );
}
