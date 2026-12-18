// Route /cases/:caseId/custom-artifacts — examiner-defined parsers (analyser/features/custom_artifacts.py):
// definitions of this case + the shared library, form / raw JSON editor, live test, run on case, import / export.
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Braces, Copy, Download, FileJson, FileUp, FlaskConical, History, Library, Play, Plus, Puzzle, Save, ShieldAlert, Trash2, TriangleAlert, Undo2,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, IconButton, Menu, PillTabs, SkeletonGroup, Skeleton, Switch, Tooltip, cx } from '../../ui';
import { useCaseId } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { bridge } from '../../lib/desktop';
import { PageHeader, fmtDate, useNotify, useTz } from '../extra/shared';
import { caApi, exportTo, type DefSummary, type Definition, type Issue, type Kind, type Scope } from './api';
import { DefinitionForm, issueMap } from './DefinitionForm';
import { LiveTest } from './LiveTest';
import '../extra/extra.css';
import './custom.css';

const TABS = [
  { id: 'form', label: 'Definition' },
  { id: 'json', label: 'Raw JSON' },
  { id: 'test', label: 'Live test' },
  { id: 'runs', label: 'Runs & results' },
] as const;
type TabId = (typeof TABS)[number]['id'];
const KIND_TONE: Record<Kind, 'info' | 'lavender' | 'success' | 'neutral' | 'warn' | 'alert'> = {
  sqlite: 'info', regex: 'lavender', json: 'success', csv: 'neutral', xml: 'neutral', python: 'alert',
};
const strip = (d: Definition): Definition => {
  const x = { ...d } as Definition & Record<string, unknown>;
  for (const k of ['key', 'artifacts', 'items', 'last_run', 'stale', 'artifact_types', 'plugin_ready', 'invalid']) delete x[k];
  return x;
};

export function CustomArtifactsPage() {
  useTz();
  const cid = useCaseId();
  const qc = useQueryClient();
  const nav = useNavigate();
  const notify = useNotify();
  const [sp, setSp] = useSearchParams();
  const sel = sp.get('def') ?? '';
  const tab = (TABS.some((t) => t.id === sp.get('tab')) ? sp.get('tab') : 'form') as TabId;
  const setParam = (k: string, v?: string) => { const n = new URLSearchParams(sp); if (v) n.set(k, v); else n.delete(k); setSp(n, { replace: true }); };

  const meta = useQuery({ queryKey: ['custom-artifacts', 'meta'], queryFn: ({ signal }) => caApi.meta(signal), staleTime: Infinity });
  const list = useQuery({ queryKey: ['case', cid, 'custom-artifacts', 'list'], queryFn: ({ signal }) => caApi.list(cid, signal) });
  const all = useMemo(() => [...(list.data?.case ?? []), ...(list.data?.library ?? [])], [list.data]);
  const current = all.find((d) => d.key === sel);
  const isNew = sel.startsWith('new:');

  // ---- draft
  const [draft, setDraft] = useState<Definition | null>(null);
  const [draftScope, setDraftScope] = useState<Scope>('case');
  const [dirty, setDirty] = useState(false);
  const loadedKey = useRef<string>('');
  useEffect(() => {
    if (!meta.data) return;
    if (isNew && loadedKey.current !== sel) {
      const kind = (sel.slice(4) || 'sqlite') as Kind;
      setDraft({ ...structuredClone(meta.data.templates[kind] ?? meta.data.templates.sqlite) });
      setDraftScope('case');
      setDirty(false);
      loadedKey.current = sel;
    } else if (current && (loadedKey.current !== sel || !dirty)) {
      setDraft(strip(structuredClone(current)));
      setDraftScope(current.scope ?? 'case');
      setDirty(false);
      loadedKey.current = sel;
    }
  }, [sel, current, meta.data]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!sel && all.length && list.data) setParam('def', (list.data.case[0] ?? list.data.library[0]).key); }, [list.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const edit = (d: Definition) => { setDraft(d); setDirty(true); };

  // ---- live validation (debounced)
  const [issues, setIssues] = useState<{ errors: Issue[]; warnings: Issue[] }>({ errors: [], warnings: [] });
  useEffect(() => {
    if (!draft) return;
    const ac = new AbortController();
    const t = setTimeout(() => {
      caApi.validate(cid, draft, ac.signal).then((r) => setIssues({ errors: r.errors, warnings: r.warnings })).catch(() => undefined);
    }, 350);
    return () => { clearTimeout(t); ac.abort(); };
  }, [draft, cid]);
  const imap = useMemo(() => issueMap(issues.errors), [issues.errors]);

  // ---- job tracking
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useQuery({
    queryKey: ['case', cid, 'custom-artifacts', 'job', jobId],
    queryFn: ({ signal }) => caApi.job(cid, jobId!, signal),
    enabled: jobId != null,
    refetchInterval: (q) => (q.state.data && ['done', 'failed', 'cancelled'].includes(q.state.data.status) ? false : 700),
  });
  useEffect(() => {
    const j = job.data;
    if (!j || !['done', 'failed', 'cancelled'].includes(j.status)) return;
    setJobId(null);
    qc.invalidateQueries({ queryKey: ['case', cid] });
    notify(j.status === 'done' ? 'success' : 'alert', j.status === 'done' ? 'Custom artifacts parsed' : `Run ${j.status}`, j.message ?? undefined);
  }, [job.data]); // eslint-disable-line react-hooks/exhaustive-deps

  const refresh = () => qc.invalidateQueries({ queryKey: ['case', cid, 'custom-artifacts', 'list'] });
  const [busy, setBusy] = useState<string | null>(null);
  const act = async (what: string, fn: () => Promise<void>) => {
    setBusy(what);
    try { await fn(); } catch (e) {
      const ce = e as { message: string; issues?: Issue[] };
      notify('alert', `${what} failed`, ce.issues?.length ? `${ce.issues[0].path}: ${ce.issues[0].message}` : ce.message);
    } finally { setBusy(null); }
  };

  const save = (scope: Scope) => act('Save', async () => {
    if (!draft) return;
    const r = await caApi.save(cid, draft, scope);
    setDirty(false);
    loadedKey.current = '';
    await refresh();
    setParam('def', `${scope}:${r.definition.id}`);
    notify('success', `Saved ${r.definition.name}`, `${scope === 'case' ? 'This case' : 'Shared library'} · version ${r.definition.version} · SHA-256 ${r.definition.sha256?.slice(0, 12)}…`);
  });
  const runOn = (keys: string[]) => act('Run', async () => {
    const r = await caApi.run(cid, keys);
    setJobId(r.job_id);
    notify('info', 'Parsing started', `Job #${r.job_id}: matching items are read from the case store; previous results of the definition are replaced.`);
  });
  const [plugDlg, setPlugDlg] = useState<DefSummary | null>(null);
  const toggle = (d: DefSummary, on: boolean) => {
    if (on && d.kind === 'python') { setPlugDlg(d); return; }
    act(on ? 'Enable' : 'Disable', async () => { await caApi.enable(cid, d.scope ?? 'case', d.id, on); await refresh(); });
  };
  const [delDlg, setDelDlg] = useState<DefSummary | null>(null);
  const [impDlg, setImpDlg] = useState(false);

  const doExport = (keys: string[]) => act('Export', async () => {
    const b = bridge();
    const name = keys.length === 1 ? `${keys[0].split(':')[1]}.json` : 'custom-artifacts-export.json';
    if (b) {
      const dst = await b.save_file(name, 'JSON (*.json)');
      if (!dst) return;
      const r = await exportTo(cid, keys, dst);
      notify('success', 'Definition exported', r.path);
      return;
    }
    const text = await caApi.exportText(cid, keys);
    const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
    const a = document.createElement('a');
    a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30_000);
  });

  const running = jobId != null && job.data && !['done', 'failed', 'cancelled'].includes(job.data.status);
  const nCase = list.data?.case.length ?? 0;
  const nLib = list.data?.library.length ?? 0;

  return (
    <div className="xa-page xa-page--fill ca-page">
      <PageHeader
        eyebrow="Tools"
        title="Custom artifacts"
        subtitle={<>Your own parsers for apps the built-in parsers do not know (SQLite, text / regex, JSON, CSV, XML, Python plugins). Results appear on the Artifacts page under their own type, each record carrying the definition&apos;s version and SHA-256.</>}
        actions={<>
          <Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => setImpDlg(true)}>Import</Button>
          <NewMenu kinds={meta.data?.kinds ?? []} onPick={(k) => confirmLeave(dirty) && setParam('def', `new:${k}`)} />
        </>}
      />
      {running && job.data && (
        <Card padding="sm" className="ca-jobbar">
          <span className="ui-small"><span className="ca-strong">Parsing…</span> {fmtNum(job.data.done)} / {fmtNum(job.data.total)} item(s){job.data.message ? ` · ${job.data.message}` : ''}</span>
          <progress max={Math.max(1, job.data.total)} value={job.data.done} aria-label="Custom artifacts job progress" />
        </Card>
      )}
      <div className="ca-layout">
        <aside className="ca-side ui-scroll" aria-label="Definitions">
          {list.isLoading ? <Card><SkeletonGroup label="Loading definitions">{[0, 1, 2, 3].map((i) => <Skeleton key={i} lines={2} />)}</SkeletonGroup></Card> : list.isError ? (
            <Card><EmptyState title="Could not load definitions" description={(list.error as Error).message} actions={<Button size="sm" onClick={() => list.refetch()}>Retry</Button>} /></Card>
          ) : <>
            <DefGroup title="This case" icon={<Puzzle size={15} />} count={nCase} items={list.data!.case} sel={sel} onSel={(k) => confirmLeave(dirty) && setParam('def', k)} onToggle={toggle}
              empty="No case definitions yet. Create one, or copy a library definition into the case." />
            <DefGroup title="Shared library" icon={<Library size={15} />} count={nLib} items={list.data!.library} sel={sel} onSel={(k) => confirmLeave(dirty) && setParam('def', k)} onToggle={toggle}
              empty="Library is empty." hint={meta.data?.library_dir} />
            {isNew && <p className="ui-small ui-muted ca-pad">Editing a new {sel.slice(4)} definition (not saved).</p>}
          </>}
        </aside>

        <section className="ca-main ui-scroll" aria-label="Definition editor">
          {!draft || !meta.data ? (
            list.data && !all.length && !isNew ? (
              <Card padding="lg"><EmptyState icon={<Puzzle size={22} />} title="No definitions" description="Create a definition or import one shared by another lab." /></Card>
            ) : <Card><SkeletonGroup label="Loading editor"><Skeleton lines={6} /></SkeletonGroup></Card>
          ) : (
            <>
              <Card padding="md" className="ca-head">
                <div className="ca-head__row">
                  <div className="ca-head__titles">
                    <div className="ca-head__badges">
                      <Badge size="sm" tone={KIND_TONE[draft.kind]} variant="soft">{meta.data.kinds.find((k) => k.id === draft.kind)?.label}</Badge>
                      <Badge size="sm" tone="neutral" variant="outline">{isNew ? 'new' : draftScope === 'case' ? 'This case' : 'Library'}</Badge>
                      {!isNew && <Badge size="sm" tone="neutral" variant="soft">v{current?.version ?? draft.version}</Badge>}
                      {current?.example && <Badge size="sm" tone="lavender" variant="soft">Example</Badge>}
                      {dirty && <Badge size="sm" tone="warn" variant="soft">Unsaved changes</Badge>}
                      {current?.stale && !dirty && <Tooltip content="The definition changed since its results were produced. Run it again to refresh them."><span tabIndex={0}><Badge size="sm" tone="warn" variant="soft">Results from v{current.last_run?.version}</Badge></span></Tooltip>}
                    </div>
                    <h2 className="ca-head__title">{draft.name || 'Untitled definition'}</h2>
                    <div className="ui-small ui-muted ca-head__meta">
                      {!isNew && current?.sha256 && <span>SHA-256 <span className="ui-mono">{current.sha256.slice(0, 16)}…</span></span>}
                      {current?.author && <span>by {current.author}</span>}
                      {current?.modified && <span>modified {fmtDate(current.modified)}</span>}
                      {current && <span>{fmtNum(current.artifacts)} record(s) in {fmtNum(current.items)} item(s)</span>}
                    </div>
                  </div>
                  <div className="ca-head__actions">
                    {current && (
                      <Switch size="sm" checked={!!current.enabled} onChange={(v) => toggle(current, v)} label="Apply at ingest"
                        disabled={busy != null} />
                    )}
                  </div>
                </div>
                <div className="ca-head__bar">
                  <Button size="sm" variant="primary" leadingIcon={<Save size={14} />} loading={busy === 'Save'} disabled={issues.errors.length > 0 || (!dirty && !isNew)}
                    onClick={() => save(isNew ? 'case' : draftScope)}>{isNew ? 'Save to case' : 'Save'}{!isNew && dirty ? ' (new version)' : ''}</Button>
                  <Button size="sm" variant="secondary" leadingIcon={<Copy size={14} />} disabled={issues.errors.length > 0}
                    onClick={() => save(draftScope === 'case' && !isNew ? 'library' : isNew ? 'library' : 'case')}>
                    {draftScope === 'case' || isNew ? 'Save to library' : 'Copy to case'}
                  </Button>
                  <Button size="sm" variant="secondary" leadingIcon={<FlaskConical size={14} />} onClick={() => setParam('tab', 'test')}>Live test</Button>
                  <Tooltip content={dirty ? 'Save first: runs use the saved version so its SHA-256 is recorded' : 'Parse every matching item of this case now (replaces this definition\u2019s earlier results)'}>
                    <span><Button size="sm" variant="secondary" leadingIcon={<Play size={14} />} disabled={!current || dirty || !!running || (current.kind === 'python' && !current.plugin_ready)} loading={busy === 'Run'} onClick={() => current && runOn([current.key])}>Run on case</Button></span>
                  </Tooltip>
                  <span className="ca-spacer" />
                  {dirty && !isNew && <Button size="sm" variant="ghost" leadingIcon={<Undo2 size={14} />} onClick={() => { setDraft(strip(structuredClone(current!))); setDirty(false); }}>Discard</Button>}
                  {current && <IconButton size="sm" variant="ghost" label="Export definition file" icon={<Download size={15} />} onClick={() => doExport([current.key])} />}
                  {current && <IconButton size="sm" variant="ghost" label="Delete definition" icon={<Trash2 size={15} />} onClick={() => setDelDlg(current)} />}
                </div>
                {(issues.errors.length > 0 || issues.warnings.length > 0) && (
                  <ul className="ca-issues" aria-live="polite">
                    {issues.errors.slice(0, 6).map((e, i) => <li key={`e${i}`} className="ca-danger ui-small"><TriangleAlert size={13} /> <span className="ui-mono">{e.path || 'definition'}</span> {e.message}</li>)}
                    {issues.errors.length > 6 && <li className="ui-small ca-danger">… {issues.errors.length - 6} more</li>}
                    {issues.warnings.slice(0, 3).map((e, i) => <li key={`w${i}`} className="ui-small ui-muted"><span className="ui-mono">{e.path}</span> {e.message}</li>)}
                  </ul>
                )}
              </Card>

              <div className="ca-tabs">
                <PillTabs size="sm" aria-label="Editor views" value={tab} onChange={(v) => setParam('tab', v === 'form' ? undefined : v)}
                  items={TABS.map((t) => ({ id: t.id, label: t.label, icon: t.id === 'json' ? <Braces size={14} /> : t.id === 'test' ? <FlaskConical size={14} /> : t.id === 'runs' ? <History size={14} /> : <FileJson size={14} /> }))} />
              </div>
              {tab === 'form' && <DefinitionForm def={draft} onChange={edit} meta={meta.data} issues={imap} isNew={isNew} />}
              {tab === 'json' && <RawJson def={draft} onApply={edit} />}
              {tab === 'test' && <LiveTest cid={cid} def={draft} onUseFields={(i, fields) => { edit({ ...draft, outputs: draft.outputs.map((o, j) => (j === i ? { ...o, fields } : o)) }); setParam('tab', undefined); }} />}
              {tab === 'runs' && <Runs current={current} runs={(list.data?.runs ?? []).filter((r) => r.key === current?.key)} onOpen={(t) => nav(`/cases/${encodeURIComponent(cid)}/artifacts?type=${encodeURIComponent(t)}`)}
                onClear={() => current && act('Clear', async () => { const r = await caApi.clear(cid, current.scope ?? 'case', current.id); await qc.invalidateQueries({ queryKey: ['case', cid] }); notify('success', 'Results removed', `${r.removed} record(s) removed from the case`); })} />}
            </>
          )}
        </section>
      </div>

      <PluginDialog d={plugDlg} ack={meta.data?.plugin_ack_text ?? ''} onClose={() => setPlugDlg(null)}
        onConfirm={(d) => act('Enable', async () => { await caApi.enable(cid, d.scope ?? 'case', d.id, true, meta.data?.plugin_ack_text); setPlugDlg(null); await refresh(); notify('warn', 'Plugin enabled', `${d.name}: code SHA-256 ${d.code_sha256?.slice(0, 12)}… recorded in the audit log`); })} />
      <Dialog open={!!delDlg} onClose={() => setDelDlg(null)} title={`Delete “${delDlg?.name}”?`} size="sm"
        description={delDlg?.scope === 'library' ? 'Removes the definition from the shared library (all cases on this computer). Results already parsed in cases are kept until you clear them.' : 'Removes the definition from this case. Its parsed results stay until you clear them (Runs & results).'}
        footer={<><Button size="sm" variant="ghost" onClick={() => setDelDlg(null)}>Cancel</Button><Button size="sm" variant="danger" onClick={() => delDlg && act('Delete', async () => { await caApi.remove(cid, delDlg.scope ?? 'case', delDlg.id); setDelDlg(null); setParam('def', undefined); await refresh(); })}>Delete</Button></>} />
      <ImportDialog open={impDlg} onClose={() => setImpDlg(false)} onImport={(text, scope, overwrite) => act('Import', async () => {
        const r = await caApi.import(cid, text, scope, overwrite);
        await refresh();
        setImpDlg(false);
        const bad = r.imported.filter((x) => x.integrity === 'MISMATCH');
        notify(r.errors.length || bad.length ? 'warn' : 'success', `Imported ${r.imported.length} definition(s)`,
          [...r.imported.map((x) => `${x.id} v${x.version}: hash ${x.integrity}`), ...r.errors.map((e) => `${e.id ?? '?'}: ${e.message}`)].join(' · '));
        if (r.imported[0]) setParam('def', `${scope}:${r.imported[0].id}`);
      })} />
    </div>
  );
}

function NewMenu({ kinds, onPick }: { kinds: { id: Kind; label: string }[]; onPick: (k: Kind) => void }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [open, setOpen] = useState(false);
  return (
    <>
      <span ref={setAnchor}><Button size="sm" variant="primary" leadingIcon={<Plus size={14} />} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)}>New definition</Button></span>
      <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} placement="bottom-end" aria-label="New definition kind"
        items={kinds.map((k) => ({ id: k.id, label: k.label, icon: k.id === 'python' ? <ShieldAlert size={14} /> : undefined, onSelect: () => { setOpen(false); onPick(k.id); } }))} />
    </>
  );
}

function confirmLeave(dirty: boolean) {
  return !dirty || window.confirm('Discard unsaved changes to this definition?');
}

function DefGroup({ title, icon, count, items, sel, onSel, onToggle, empty, hint }: {
  title: string; icon: ReactNode; count: number; items: DefSummary[]; sel: string; onSel: (k: string) => void; onToggle: (d: DefSummary, on: boolean) => void; empty: string; hint?: string;
}) {
  return (
    <Card padding="none" className="ca-group">
      <div className="ca-group__head" title={hint}>{icon}<span className="ca-strong">{title}</span><Badge size="sm" tone="neutral" variant="soft">{count}</Badge></div>
      {!items.length ? <p className="ui-small ui-muted ca-pad">{empty}</p> : (
        <ul className="ca-deflist" aria-label={title}>
          {items.map((d) => (
            <li key={d.key} className={cx('ca-def', sel === d.key && 'is-selected')}>
              <button type="button" className="ca-def__main" aria-current={sel === d.key ? 'true' : undefined} onClick={() => onSel(d.key)}>
                <span className="ca-def__title">{d.kind === 'python' && <ShieldAlert size={13} className="ca-danger" aria-label="Python plugin" />}<span className="ca-def__name">{d.name}</span></span>
                <span className="ca-def__sub ui-small">
                  <span className="ui-mono">{d.kind}</span> · v{d.version}
                  {d.artifacts ? <> · {fmtNum(d.artifacts)} rec.</> : null}
                  {d.stale && <Badge size="sm" tone="warn" variant="soft">stale</Badge>}
                </span>
              </button>
              <Tooltip content={d.enabled ? 'Applied automatically at ingest' : 'Not applied at ingest (run it manually)'}>
                <span className="ca-def__sw"><Switch size="sm" checked={!!d.enabled} onChange={(v) => onToggle(d, v)} label={<span className="ca-sr">Apply {d.name} at ingest</span>} /></span>
              </Tooltip>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function RawJson({ def, onApply }: { def: Definition; onApply: (d: Definition) => void }) {
  const text = useMemo(() => JSON.stringify(def, null, 2), [def]);
  const [val, setVal] = useState(text);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setVal(text); setErr(null); }, [text]);
  const changed = val !== text;
  return (
    <Card padding="md" headingLevel={3} title="Raw JSON" subtitle="The complete definition, exactly as it is stored and shared. Every option is available here, including those the form does not show."
      action={<div className="ca-row-actions"><Button size="sm" variant="ghost" disabled={!changed} onClick={() => { setVal(text); setErr(null); }}>Revert</Button>
        <Button size="sm" variant="primary" disabled={!changed} onClick={() => { try { const d = JSON.parse(val); if (!d || typeof d !== 'object' || Array.isArray(d)) throw new Error('must be a JSON object'); onApply(d); setErr(null); } catch (e) { setErr((e as Error).message); } }}>Apply to editor</Button></div>}>
      {err && <p className="ca-field__issue" role="alert">Invalid JSON: {err}</p>}
      <textarea className="xa-input ui-mono ca-json" value={val} onChange={(e) => setVal(e.target.value)} spellCheck={false} aria-label="Definition JSON" />
    </Card>
  );
}

function Runs({ current, runs, onOpen, onClear }: { current?: DefSummary; runs: { id: number; version: number; sha256: string; trigger: string; actor: string | null; finished_at: string | null; items_scanned: number; items_matched: number; artifacts: number; record_errors: number; removed: number }[]; onOpen: (type: string) => void; onClear: () => void }) {
  if (!current) return <Card padding="lg"><EmptyState title="Save the definition first" description="Runs and results are listed for saved definitions." /></Card>;
  return (
    <div className="ca-runs">
      <Card padding="md" headingLevel={3} title="Results in this case"
        action={current.artifacts ? <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={14} />} onClick={onClear}>Clear results</Button> : undefined}>
        <div className="ca-types">
          {current.artifact_types.map((t) => (
            <button type="button" key={t} className="ca-typecard" onClick={() => onOpen(t)}>
              <span className="ui-mono ca-strong">{t}</span><span className="ui-small ui-muted">Open on the Artifacts page →</span>
            </button>
          ))}
        </div>
        <p className="ui-small ui-muted">{fmtNum(current.artifacts)} record(s) from {fmtNum(current.items)} item(s). Each carries <span className="ui-mono">data._custom</span> (definition id, version, SHA-256) and a locator <span className="ui-mono">custom:{current.id}@v…</span>; re-running replaces them (same records keep their ids, so bookmarks stay valid).</p>
      </Card>
      <Card padding="none" headingLevel={3} title={<span className="ca-pad-title">Run history</span>}>
        {!runs.length ? <p className="ui-small ui-muted ca-pad">Not run on this case yet.</p> : (
          <div className="xa-tablewrap">
            <table className="xa-table ca-runtable">
              <thead><tr><th>Finished</th><th>Trigger</th><th>Version</th><th>SHA-256</th><th className="is-num">Items scanned</th><th className="is-num">Matched</th><th className="is-num">Records</th><th className="is-num">Row errors</th><th className="is-num">Removed</th><th>By</th></tr></thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.id}>
                    <td className="ca-nowrap">{fmtDate(r.finished_at)}</td>
                    <td><Badge size="sm" tone={r.trigger === 'ingest' ? 'info' : 'neutral'} variant="soft">{r.trigger}</Badge></td>
                    <td>v{r.version}</td>
                    <td className="ui-mono ui-small">{r.sha256?.slice(0, 12)}…</td>
                    <td className="is-num">{fmtNum(r.items_scanned)}</td>
                    <td className="is-num">{fmtNum(r.items_matched)}</td>
                    <td className="is-num">{fmtNum(r.artifacts)}</td>
                    <td className={cx('is-num', r.record_errors > 0 && 'ca-danger')}>{fmtNum(r.record_errors)}</td>
                    <td className="is-num">{fmtNum(r.removed)}</td>
                    <td className="ui-small">{r.actor ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

function PluginDialog({ d, ack, onClose, onConfirm }: { d: DefSummary | null; ack: string; onClose: () => void; onConfirm: (d: DefSummary) => void }) {
  const [ok, setOk] = useState(false);
  useEffect(() => setOk(false), [d]);
  return (
    <Dialog open={!!d} onClose={onClose} title="Enable a Python plugin?" size="md"
      description="This definition runs examiner-supplied Python code with the permissions of Case Analyser. Only enable code you have reviewed or that comes from a trusted source."
      footer={<><Button size="sm" variant="ghost" onClick={onClose}>Cancel</Button><Button size="sm" variant="danger" disabled={!ok} onClick={() => d && onConfirm(d)}>Enable plugin</Button></>}>
      {d && (
        <div className="ca-plugdlg">
          <p className="ui-small">Plugin <span className="ca-strong">{d.name}</span> · code SHA-256 <span className="ui-mono">{d.code_sha256}</span></p>
          <ul className="ui-small">
            <li>It runs in a separate worker process with a timeout, on copies of the case's items.</li>
            <li>Enabling, each run and each test are written to the audit log with this SHA-256.</li>
            <li>Any change to the code disables the plugin again until it is re-confirmed.</li>
          </ul>
          <Checkbox checked={ok} onChange={setOk} label={ack} />
        </div>
      )}
    </Dialog>
  );
}

function ImportDialog({ open, onClose, onImport }: { open: boolean; onClose: () => void; onImport: (text: string, scope: Scope, overwrite: boolean) => void }) {
  const [text, setText] = useState('');
  const [name, setName] = useState('');
  const [scope, setScope] = useState<Scope>('case');
  const [over, setOver] = useState(false);
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) { setText(''); setName(''); setOver(false); } }, [open]);
  return (
    <Dialog open={open} onClose={onClose} title="Import definitions" size="md"
      description="A definition file (.json) exported from Case Analyser — one definition or a bundle. SHA-256 values in the file are verified; imported definitions are never enabled automatically."
      footer={<><Button size="sm" variant="ghost" onClick={onClose}>Cancel</Button><Button size="sm" variant="primary" disabled={!text} onClick={() => onImport(text, scope, over)}>Import</Button></>}>
      <div className="ca-impdlg">
        <input ref={ref} type="file" accept=".json,application/json" className="ca-hidden" aria-label="Definition file"
          onChange={async (e) => { const f = e.target.files?.[0]; if (f) { setName(f.name); setText(await f.text()); } }} />
        <div className="ca-upload"><Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => ref.current?.click()}>Choose file</Button><span className="ui-small ui-muted">{name || 'or paste JSON below'}</span></div>
        <textarea className="xa-input ui-mono ca-area" rows={6} value={text} onChange={(e) => setText(e.target.value)} aria-label="Definition JSON to import" spellCheck={false} />
        <PillTabs size="sm" aria-label="Import into" value={scope} onChange={(v) => setScope(v as Scope)} items={[{ id: 'case', label: 'Into this case' }, { id: 'library', label: 'Into the shared library' }]} />
        <Checkbox checked={over} onChange={setOver} label="Replace a definition with the same id (saved as a new version)" />
      </div>
    </Dialog>
  );
}
