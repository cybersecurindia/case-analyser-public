// Route /cases/:caseId/assistant — OPTIONAL offline AI assistant (analyser/features/assistant.py).
// AI-generated text is an investigative aid, never evidence: every answer shows the disclaimer, every sentence shows
// the items it cites, sentences the source check could not support are struck through with the reason, and the
// model + parameters are listed. Nothing here tags items or creates findings; an answer can be saved as a note
// labelled "AI-generated summary". Deep links: ?conversation=<key> | ?items=1,2,3 | ?person=<id> | ?identifier=<x>.
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Bot, CheckCircle2, CircleHelp, Download, FileSearch, NotebookPen, Save, Sparkles, Trash2, XCircle } from 'lucide-react';
import { Badge, Button, Card, EmptyState, PillSelect, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { api } from '../../api/client';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { toast } from '../../components/ui';
import { Page, PageHead, Field, TextInput, TextArea } from '../../pages/screenKit';
import { aiApi, DISCLAIMER, KIND_LABEL, type AiCapabilities, type Sentence, type SummaryBody, type SummaryTarget } from './api';
import './assistant.css';

type Tab = 'ask' | 'summarise' | 'history' | 'notes';
const LANGS = [{ value: 'auto', label: 'Answer language: same as question' }, { value: 'en', label: 'English' }, { value: 'hi', label: 'Hindi (हिन्दी)' }];
const fmtBytes = (n: number) => (n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.round(n / 1e6)} MB`);

function Disclaimer({ long }: { long?: string }) {
  return (
    <div className="ai-disclaimer" role="note">
      <AlertTriangle size={16} aria-hidden="true" />
      <div><strong>{DISCLAIMER}.</strong> {long ?? 'Read the cited items before relying on any sentence; flagged sentences were not supported by the cited passages.'}</div>
    </div>
  );
}

// ------------------------------------------------------------------ setup (models)
function Setup({ cap }: { cap: AiCapabilities }) {
  const qc = useQueryClient();
  const inst = useMutation({
    mutationFn: (mid: string) => aiApi.install(mid),
    onSuccess: () => { toast('info', 'Model download started', 'The file hash is checked against the pinned SHA-256 before it is used.'); qc.invalidateQueries({ queryKey: ['assistant-cap'] }); },
    onError: (e) => toast('error', 'Install failed', (e as Error).message),
  });
  return (
    <Card className="ai-setup">
      <h2 className="ui-title"><Bot size={18} aria-hidden="true" /> Offline assistant is not set up</h2>
      <p className="ui-small ui-muted">{cap.hint}</p>
      <p className="ui-small">Engine: {cap.engine ? `${cap.engine.name} ${cap.engine.version}${cap.engine.gpu ? ' (GPU offload available)' : ' (CPU)'}` : 'not installed'}</p>
      <ul className="ai-models">
        {cap.models.map((m) => (
          <li key={m.id} className="ai-model">
            <div>
              <div className="ai-model__name">{m.name} {m.recommended && <Badge tone="lavender" variant="soft" size="sm">Recommended</Badge>} {m.installed && <Badge tone="success" variant="soft" size="sm">Installed</Badge>}</div>
              <div className="ui-small ui-muted">{m.licence} · {fmtBytes(m.size)} · needs ~{m.ram_gb} GB RAM · {m.note}</div>
              <div className="ui-small ui-muted ai-mono">SHA-256 {m.pinned_sha256.slice(0, 24)}… · {m.repo}@{m.revision.slice(0, 8)}</div>
              {m.install?.status === 'running' && <div className="ui-small">Downloading… {m.install.total ? Math.round(((m.install.done ?? 0) / m.install.total) * 100) : 0}%</div>}
              {m.install?.status === 'failed' && <div className="ui-small ai-bad">{m.install.error}</div>}
            </div>
            {!m.installed && <Button size="sm" variant="secondary" disabled={!cap.engine || m.install?.status === 'running'} loading={inst.isPending && inst.variables === m.id} onClick={() => inst.mutate(m.id)}>Install</Button>}
          </li>
        ))}
      </ul>
      <p className="ui-small ui-muted">Only permissively licensed models (Apache-2.0 / MIT) can be installed. Llama / Gemma community licences and the Qwen research licence (Qwen2.5-3B, 72B) are refused. Models are stored in {cap.models_dir}.</p>
    </Card>
  );
}

// ------------------------------------------------------------------ run view
const STATUS_META: Record<Sentence['status'], { label: string; tone: 'success' | 'warn' | 'alert' | 'neutral'; icon: JSX.Element }> = {
  supported: { label: 'Supported by cited source', tone: 'success', icon: <CheckCircle2 size={14} /> },
  weak: { label: 'Partly supported', tone: 'warn', icon: <CircleHelp size={14} /> },
  unsupported: { label: 'Flagged — not supported', tone: 'alert', icon: <XCircle size={14} /> },
  no_answer: { label: 'No answer in sources', tone: 'neutral', icon: <CircleHelp size={14} /> },
};

function RunView({ cid, runId, jobId }: { cid: string; runId: number; jobId?: number | null }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const job = useQuery({
    queryKey: qk.sub(cid, 'job', jobId), queryFn: () => api.job(cid, jobId!), enabled: !!jobId,
    refetchInterval: (q) => (q.state.data && !['queued', 'running'].includes(q.state.data.status) ? false : 1000),
  });
  const finished = !jobId || (job.data && !['queued', 'running'].includes(job.data.status));
  const run = useQuery({ queryKey: qk.sub(cid, 'assistant-run', runId, finished), queryFn: () => aiApi.run(cid, runId), refetchInterval: finished ? false : 2000 });
  const [showSources, setShowSources] = useState(false);
  const [showPrompt, setShowPrompt] = useState(false);
  const save = useMutation({
    mutationFn: () => aiApi.saveNote(cid, { run_id: runId }),
    onSuccess: (n) => { toast('success', 'Saved as note', `${n.label}: “${n.title}” — ${n.excluded.length} flagged sentence(s) left out`); qc.invalidateQueries({ queryKey: qk.sub(cid, 'assistant-notes') }); },
    onError: (e) => toast('error', 'Could not save', (e as Error).message),
  });
  const exportTxt = async () => {
    try {
      const b = await aiApi.exportText(cid, runId);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(b);
      a.download = `ai-answer-${runId}.txt`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    } catch (e) { toast('error', 'Export failed', (e as Error).message); }
  };
  const r = run.data;
  if (!r) return <Card><SkeletonGroup label="Loading answer"><Skeleton lines={4} /></SkeletonGroup></Card>;
  const open = (itemId: number) => nav(analyseHref(cid, { item: itemId }));
  const busy = r.status === 'queued' || r.status === 'running';
  return (
    <Card className="ai-run" aria-busy={busy}>
      <div className="ai-run__head">
        <div>
          <div className="ui-micro ui-muted">{KIND_LABEL[r.kind]} · run #{r.id}{r.created_by ? ` · ${r.created_by}` : ''}</div>
          {r.question && <h3 className="ui-title ai-run__q">{r.question}</h3>}
        </div>
        <Badge tone="lavender" variant="soft" size="sm" icon={<Sparkles size={12} />}>AI-generated</Badge>
      </div>
      {busy && <div className="ai-busy"><Bot size={16} /> {job.data?.message ?? 'Generating…'} (a local model on the CPU can take a minute)</div>}
      {r.status === 'failed' && <div className="ai-bad">Failed: {r.error}</div>}
      {r.status === 'done' && (
        <>
          <ol className="ai-sentences">
            {r.sentences.map((s, i) => {
              const m = STATUS_META[s.status];
              return (
                <li key={i} className={`ai-sent ai-sent--${s.status}`}>
                  <span className={`ai-sent__icon ai-tone-${m.tone}`} title={m.label} aria-label={m.label}>{m.icon}</span>
                  <div className="ai-sent__body">
                    <span className="ai-sent__text">{s.text}</span>
                    {s.citations.map((c) => (
                      <button key={c.label} type="button" className="ai-cite" title={`Open item ${c.item_id}${c.artifact_ids.length ? ` (record ${c.artifact_ids[0]})` : ''} — source ${c.label}`} onClick={() => open(c.item_id)}>
                        #{c.item_id}{c.artifact_ids.length ? `·${c.artifact_ids[0]}` : ''}
                      </button>
                    ))}
                    {s.problems.length > 0 && <div className="ai-sent__why">{s.problems.join('; ')}</div>}
                  </div>
                </li>
              );
            })}
          </ol>
          <div className="ai-run__stats ui-small ui-muted">
            {r.supported ?? 0} sentence(s) passed the source check · {r.flagged ?? 0} flagged
            {r.sources_note ? ` · ${r.sources_note}` : ''}
          </div>
          <div className="ai-run__actions">
            <Button size="sm" variant="secondary" leadingIcon={<Save size={14} />} disabled={!r.supported} loading={save.isPending} onClick={() => save.mutate()}>Save as note</Button>
            <Button size="sm" variant="ghost" leadingIcon={<Download size={14} />} onClick={exportTxt}>Export text</Button>
            <Button size="sm" variant="ghost" leadingIcon={<FileSearch size={14} />} onClick={() => setShowSources((v) => !v)}>{showSources ? 'Hide' : 'Show'} sources ({r.sources.length})</Button>
            <Button size="sm" variant="ghost" onClick={() => setShowPrompt((v) => !v)}>{showPrompt ? 'Hide' : 'Show'} prompt &amp; raw output</Button>
          </div>
          {showSources && (
            <ul className="ai-sources">
              {r.sources.map((s) => (
                <li key={s.label}>
                  <div className="ai-sources__head">
                    <strong>[{s.label}]</strong>
                    <button type="button" className="ai-cite" onClick={() => open(s.item_id)}>#{s.item_id}</button>
                    <span className="ui-small ui-muted ai-ellipsis">{s.title} {s.vpath ? `· ${s.vpath}` : ''}{s.origin === 'machine translation' ? ' · machine translation' : ''}</span>
                  </div>
                  <pre className="ai-sources__text">{s.text}</pre>
                </li>
              ))}
            </ul>
          )}
          {showPrompt && (
            <div className="ai-raw">
              <div className="ui-small ui-muted">Prompt SHA-256 {r.prompt_sha256}</div>
              <pre>{r.prompt}</pre>
              <div className="ui-small ui-muted">Raw model output SHA-256 {r.answer_sha256}</div>
              <pre>{r.answer_raw}</pre>
            </div>
          )}
          <div className="ai-meta ui-small ui-muted">
            Model: {r.model_name ?? '—'}{r.model_sha256 ? ` · SHA-256 ${r.model_sha256.slice(0, 16)}…` : ''} · {r.engine ?? ''} · temperature {String(r.params.temperature ?? '—')}, top_k {String(r.params.top_k ?? '—')}, seed {String(r.params.seed ?? '—')}, context {String(r.params.n_ctx ?? '—')}, {String(r.params.threads ?? '—')} threads
            {r.completion_tokens ? ` · ${fmtNum(r.prompt_tokens ?? 0)} prompt + ${fmtNum(r.completion_tokens)} answer tokens in ${r.seconds}s (${r.tokens_per_s} tok/s)` : ''}
            {' · check: '}{r.verify_method}
          </div>
        </>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ ask / summarise forms
function useStart(cid: string, onStarted: (run: number, job: number) => void) {
  const qc = useQueryClient();
  return (p: Promise<{ run_id: number; job_id: number }>) => p.then((r) => { onStarted(r.run_id, r.job_id); qc.invalidateQueries({ queryKey: qk.sub(cid, 'assistant-runs') }); })
    .catch((e) => toast('error', 'Could not start', (e as Error).message));
}

function AskForm({ cid, cap, onStarted }: { cid: string; cap: AiCapabilities; onStarted: (run: number, job: number) => void }) {
  const [q, setQ] = useState('');
  const [lang, setLang] = useState('auto');
  const [model, setModel] = useState(cap.default_model ?? '');
  const start = useStart(cid, onStarted);
  const [busy, setBusy] = useState(false);
  const submit = async () => { setBusy(true); await start(aiApi.ask(cid, { question: q, lang, model: model || undefined })); setBusy(false); };
  return (
    <Card className="ai-form">
      <Field label="Question about this case (English or Hindi)" hint="Passages are retrieved by full-text search (duplicates collapsed); the model answers only from them and must cite them.">
        <TextArea rows={3} value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Who was paid for the Kanpur consignment?  /  कानपुर का माल किसने भेजा?" onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && q.trim()) submit(); }} />
      </Field>
      <div className="ai-form__row">
        <PillSelect label="Answer language" value={lang} onChange={setLang} options={LANGS} size="sm" />
        <ModelSelect cap={cap} value={model} onChange={setModel} />
        <Button variant="primary" leadingIcon={<Sparkles size={15} />} disabled={!q.trim()} loading={busy} onClick={submit}>Ask</Button>
      </div>
    </Card>
  );
}

function ModelSelect({ cap, value, onChange }: { cap: AiCapabilities; value: string; onChange: (v: string) => void }) {
  const opts = cap.models.filter((m) => m.installed).map((m) => ({ value: m.id, label: m.name }));
  if (opts.length <= 1) return null;
  return <PillSelect label="Model" value={value} onChange={onChange} options={opts} size="sm" />;
}

function SummariseForm({ cid, cap, onStarted }: { cid: string; cap: AiCapabilities; onStarted: (run: number, job: number) => void }) {
  const [sp] = useSearchParams();
  const initial: SummaryTarget = sp.get('items') ? 'items' : sp.get('person') || sp.get('identifier') ? 'person' : 'conversation';
  const [target, setTarget] = useState<SummaryTarget>(initial);
  const [conv, setConv] = useState(sp.get('conversation') ?? '');
  const [items, setItems] = useState(sp.get('items') ?? '');
  const [person, setPerson] = useState(sp.get('person') ?? sp.get('identifier') ?? '');
  const [focus, setFocus] = useState('');
  const [lang, setLang] = useState('en');
  const [model, setModel] = useState(cap.default_model ?? '');
  const [busy, setBusy] = useState(false);
  const start = useStart(cid, onStarted);
  const body = (): SummaryBody | null => {
    const base = { focus: focus || undefined, lang: lang as SummaryBody['lang'], model: model || undefined };
    if (target === 'conversation') return conv.trim() ? { ...base, target, conversation_key: conv.trim() } : null;
    if (target === 'items') {
      const ids = items.split(/[\s,;#]+/).map((x) => parseInt(x, 10)).filter((n) => Number.isFinite(n));
      return ids.length ? { ...base, target, item_ids: ids } : null;
    }
    const p = person.trim();
    if (!p) return null;
    return /^\d+$/.test(p) && sp.get('person') === p ? { ...base, target, person_id: Number(p) } : { ...base, target, identifier: p };
  };
  const b = body();
  const submit = async () => { if (!b) return; setBusy(true); await start(aiApi.summarise(cid, b)); setBusy(false); };
  return (
    <Card className="ai-form">
      <PillTabs aria-label="What to summarise" size="sm" value={target} onChange={(v) => setTarget(v as SummaryTarget)}
        items={[{ id: 'conversation', label: 'Conversation' }, { id: 'items', label: 'Selected items' }, { id: 'person', label: 'Person' }]} />
      {target === 'conversation' && (
        <Field label="Conversation key" hint="The key is the last part of the chat's address in Conversations (…/conversations/<key>); links to this page with ?conversation=<key> fill it in. Long chats are sampled (evenly spaced runs of messages) and the summary says so.">
          <TextInput value={conv} onChange={(e) => setConv(e.target.value)} placeholder="e.g. 123:Family group" />
        </Field>
      )}
      {target === 'items' && (
        <Field label="Item IDs" hint="Comma-separated, up to 200 items. Long texts are shortened to fit the model's context.">
          <TextInput value={items} onChange={(e) => setItems(e.target.value)} placeholder="e.g. 101, 102, 240" />
        </Field>
      )}
      {target === 'person' && (
        <Field label={sp.get('person') ? 'Person profile' : 'Phone number, e-mail address or chat name'} hint="All communications of this person (identity resolution / person profile) are summarised, sampled evenly in time when there are many.">
          <TextInput value={person} onChange={(e) => setPerson(e.target.value)} placeholder="e.g. +91 98xxxxxxxx" />
        </Field>
      )}
      <Field label="Focus (optional)"><TextInput value={focus} onChange={(e) => setFocus(e.target.value)} placeholder="e.g. payments and meeting places" /></Field>
      <div className="ai-form__row">
        <PillSelect label="Summary language" value={lang} onChange={setLang} options={LANGS.slice(1)} size="sm" />
        <ModelSelect cap={cap} value={model} onChange={setModel} />
        <Button variant="primary" leadingIcon={<Sparkles size={15} />} disabled={!b} loading={busy} onClick={submit}>Summarise</Button>
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ history / notes
function History({ cid, onOpen }: { cid: string; onOpen: (id: number) => void }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'assistant-runs'), queryFn: () => aiApi.runs(cid) });
  if (!q.data) return <Card><Skeleton lines={4} /></Card>;
  if (!q.data.items.length) return <Card><EmptyState title="No AI runs yet" description="Questions and summaries appear here with the model and parameters used." /></Card>;
  return (
    <Card padding="none">
      <ul className="ai-list">
        {q.data.items.map((r) => (
          <li key={r.id}>
            <button type="button" className="ai-list__row" onClick={() => onOpen(r.id)}>
              <span className="ui-micro ui-muted">#{r.id} · {KIND_LABEL[r.kind]} · {r.created_at?.replace('T', ' ').slice(0, 16)}</span>
              <span className="ai-ellipsis">{r.question ?? (r.scope.conversation_key as string) ?? (r.scope.identifier as string) ?? ''}</span>
              <span className="ui-small ui-muted">{r.status === 'done' ? `${r.supported ?? 0} checked · ${r.flagged ?? 0} flagged` : r.status}</span>
            </button>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Notes({ cid }: { cid: string }) {
  const qc = useQueryClient();
  const nav = useNavigate();
  const q = useQuery({ queryKey: qk.sub(cid, 'assistant-notes'), queryFn: () => aiApi.notes(cid) });
  const del = useMutation({
    mutationFn: (id: number) => aiApi.deleteNote(cid, id),
    onSuccess: () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'assistant-notes') }),
  });
  if (!q.data) return <Card><Skeleton lines={4} /></Card>;
  if (!q.data.items.length) return <Card><EmptyState title="No saved notes" description="Use “Save as note” on an answer. Only sentences that passed the source check are saved, labelled “AI-generated summary”." /></Card>;
  return (
    <div className="ai-notes">
      {q.data.items.map((n) => (
        <Card key={n.id} className="ai-note">
          <div className="ai-run__head">
            <div><Badge tone="lavender" variant="soft" size="sm" icon={<NotebookPen size={12} />}>{n.label}</Badge> <strong>{n.title}</strong></div>
            <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={14} />} onClick={() => { if (confirm('Delete this AI note? (audited)')) del.mutate(n.id); }}>Delete</Button>
          </div>
          <p className="ai-note__text">{n.text}</p>
          <div className="ui-small ui-muted">
            Cites {n.cited_items.map((i) => <button key={i} type="button" className="ai-cite" onClick={() => nav(analyseHref(cid, { item: i }))}>#{i}</button>)}
            {n.excluded.length ? ` · ${n.excluded.length} flagged sentence(s) not saved` : ''} · run #{n.run_id} · {n.created_by ?? ''} {n.created_at?.replace('T', ' ').slice(0, 16)}
          </div>
        </Card>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ page
export function AssistantPage() {
  const cid = useCaseId();
  const [sp, setSp] = useSearchParams();
  const cap = useQuery({ queryKey: ['assistant-cap'], queryFn: aiApi.capabilities, refetchInterval: (q) => (q.state.data?.models.some((m) => m.install?.status === 'running') ? 2000 : false) });
  const deep = sp.get('conversation') || sp.get('items') || sp.get('person') || sp.get('identifier');
  const [tab, setTab] = useState<Tab>(deep ? 'summarise' : 'ask');
  const runParam = Number(sp.get('run') || 0) || null;
  const [current, setCurrent] = useState<{ run: number; job?: number | null } | null>(runParam ? { run: runParam } : null);
  useEffect(() => { if (runParam && runParam !== current?.run) setCurrent({ run: runParam }); }, [runParam]); // eslint-disable-line react-hooks/exhaustive-deps
  const onStarted = (run: number, job: number) => { setCurrent({ run, job }); const n = new URLSearchParams(sp); n.set('run', String(run)); setSp(n, { replace: true }); };
  const tabs = useMemo(() => [
    { id: 'ask', label: 'Ask' }, { id: 'summarise', label: 'Summarise' }, { id: 'history', label: 'History' }, { id: 'notes', label: 'Notes' },
  ], []);
  const c = cap.data;
  return (
    <Page className="ai-page">
      <PageHead title="AI assistant" badge={<Badge tone="warn" variant="soft" size="sm">Investigative aid · not evidence</Badge>}
        subtitle="Offline local model: questions and summaries drafted from passages of this case, every sentence checked against the items it cites." />
      <Disclaimer long={c?.disclaimer_long} />
      {!c ? <Card><Skeleton lines={3} /></Card> : !c.available ? <Setup cap={c} /> : (
        <>
          <PillTabs aria-label="Assistant" value={tab} onChange={(v) => setTab(v as Tab)} items={tabs} />
          {tab === 'ask' && <AskForm cid={cid} cap={c} onStarted={onStarted} />}
          {tab === 'summarise' && <SummariseForm cid={cid} cap={c} onStarted={onStarted} />}
          {tab === 'history' && <History cid={cid} onOpen={(id) => { setCurrent({ run: id }); setTab('ask'); }} />}
          {tab === 'notes' && <Notes cid={cid} />}
          {(tab === 'ask' || tab === 'summarise') && current && <RunView key={current.run} cid={cid} runId={current.run} jobId={current.job} />}
        </>
      )}
    </Page>
  );
}
