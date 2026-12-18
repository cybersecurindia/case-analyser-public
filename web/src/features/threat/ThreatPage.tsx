// Route /cases/:caseId/threat — threat / IOC analysis (analyser/features/threat.py): YARA and Sigma rule sets and
// IOC lists (workstation library), scans of this case, hits with filters and detail. Hits are investigative leads.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Bug, Download, FileUp, FolderOpen, Play, Plus, ShieldCheck, Trash2 } from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, IconButton, ListRow, PillSelect, PillTabs, RowList, SearchField, Skeleton, SkeletonGroup, Toggle } from '../../ui';
import { fmtDate, fmtNum } from '../../lib/format';
import { qk, useCaseId, useTrackJob } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { bridge } from '../../lib/desktop';
import { PageHeader, saveApiFile, useNotify } from '../extra/shared';
import { watchApi } from '../intel/api';
import {
  KIND_LABEL, SEV_TONE, readRuleFiles, threatApi,
  type Hit, type IocImportRes, type IocList, type RuleKind, type RuleSet, type RunBody, type ScanKind, type ThreatStatus, type Validation,
} from './api';
import '../extra/extra.css';
import './threat.css';

const d = (iso: string | null | undefined) => fmtDate(iso, { seconds: false, zone: false });
const LIB = ['threat', 'lib'] as const;

function useInval(cid: string) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: LIB });
    qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && (q.queryKey[2] === 'threat' || q.queryKey[2] === 'overview') });
  };
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return <label className="xa-field"><span className="xa-field__label">{label}</span>{children}</label>;
}

// ================================================================================================ rule sources
/** Choose rule files: several files, a folder (browser), or a path (desktop folder picker / typed). */
function RuleSourcePicker({ kind, onFiles, onPath, files, path }: { kind: RuleKind; files: Record<string, string>; path: string; onFiles: (f: Record<string, string>) => void; onPath: (p: string) => void }) {
  const fileRef = useRef<HTMLInputElement>(null);
  const dirRef = useRef<HTMLInputElement>(null);
  const b = bridge();
  const n = Object.keys(files).length;
  const accept = kind === 'yara' ? '.yar,.yara,.rule,.rules' : '.yml,.yaml';
  return (
    <div className="th-source">
      <div className="th-row">
        <Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => fileRef.current?.click()}>Choose files…</Button>
        <Button size="sm" variant="secondary" leadingIcon={<FolderOpen size={14} />} onClick={async () => {
          if (b) { const p = await b.pick_folder(`Folder with ${kind === 'yara' ? 'YARA' : 'Sigma'} rules`); if (p) { onPath(p); onFiles({}); } }
          else dirRef.current?.click();
        }}>Choose folder…</Button>
        <input ref={fileRef} type="file" multiple accept={accept} hidden onChange={async (e) => { onFiles(await readRuleFiles(e.target.files, kind)); onPath(''); }} />
        <input ref={dirRef} type="file" hidden onChange={async (e) => { onFiles(await readRuleFiles(e.target.files, kind)); onPath(''); }}
          {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} />
        {n > 0 && <span className="ui-small ui-muted">{n} rule file{n === 1 ? '' : 's'} selected</span>}
      </div>
      <Field label="…or a file / folder path on this computer">
        <input className="xa-input ui-mono" value={path} placeholder={kind === 'yara' ? 'C:\\Rules\\yara' : 'C:\\Rules\\sigma\\rules\\windows'} onChange={(e) => { onPath(e.target.value); if (e.target.value) onFiles({}); }} />
      </Field>
    </div>
  );
}

function ValidationView({ v }: { v: Validation }) {
  return (
    <div className="th-validation" role="status">
      <div><b>{fmtNum(v.rule_count)}</b> valid rule{v.rule_count === 1 ? '' : 's'} in {v.files} file{v.files === 1 ? '' : 's'} · {v.problems.length} problem{v.problems.length === 1 ? '' : 's'} · <span className="ui-mono ui-small">SHA-256 {v.sha256.slice(0, 16)}…</span></div>
      {v.problems.length > 0 && <ul className="th-problems">{v.problems.slice(0, 30).map((p, i) => <li key={i} className="ui-small"><span className="ui-mono">{p.file ?? ''}</span>{p.title ? ` (${p.title})` : ''}: {p.error}</li>)}</ul>}
    </div>
  );
}

function NewRuleSetDialog({ open, onClose, kind, existing, onDone }: { open: boolean; onClose: () => void; kind: RuleKind; existing?: RuleSet; onDone: (uid: string) => void }) {
  const notify = useNotify();
  const [name, setName] = useState('');
  const [tag, setTag] = useState('');
  const [files, setFiles] = useState<Record<string, string>>({});
  const [path, setPath] = useState('');
  const [val, setVal] = useState<Validation | null>(null);
  useEffect(() => { if (open) { setName(''); setTag(''); setFiles({}); setPath(''); setVal(null); } }, [open]);
  const src = () => (path ? { path } : { files });
  const ready = !!path || Object.keys(files).length > 0;
  const validate = useMutation({ mutationFn: () => threatApi.validate({ kind, ...src() }), onSuccess: setVal, onError: (e) => notify('alert', 'Validation failed', (e as Error).message) });
  const save = useMutation({
    mutationFn: () => existing ? threatApi.importRuleset(existing.uid, src()) : threatApi.createRuleset({ kind, name: name || undefined, auto_tag: tag || null, ...src() }),
    onSuccess: (r) => {
      notify(r.import.unchanged ? 'info' : 'success', r.import.unchanged ? 'Rules unchanged — no new version' : `Version ${r.import.version} saved`, `${r.import.rule_count} rules, ${r.import.problems.length} problem(s)`);
      onDone(r.uid); onClose();
    },
    onError: (e) => notify('alert', 'Import failed', (e as Error).message),
  });
  const label = kind === 'yara' ? 'YARA' : 'Sigma';
  return (
    <Dialog open={open} onClose={onClose} size="lg" title={existing ? `Import a new version of ${existing.name}` : `New ${label} rule set`}
      description={kind === 'yara' ? 'YARA rule files (.yar / .yara). Each file is compiled in its own namespace; include directives are not allowed. Every change is stored as a new version with SHA-256.'
        : 'Sigma rules (.yml / .yaml), one rule per file. Rules outside the supported subset (aggregations, correlations, non-Windows log sources) are listed as problems and never run.'}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="secondary" disabled={!ready} loading={validate.isPending} onClick={() => validate.mutate()}>Validate</Button>
        <Button variant="primary" disabled={!ready} loading={save.isPending} onClick={() => save.mutate()}>{existing ? 'Import version' : 'Create'}</Button></>}>
      <div className="xa-form">
        {!existing && <div className="th-row th-row--fields">
          <Field label="Name"><input className="xa-input" value={name} placeholder={`${label} rules — folder name if empty`} onChange={(e) => setName(e.target.value)} /></Field>
          <Field label="Tag matched items (optional)"><input className="xa-input" value={tag} placeholder={`${label} hit`} onChange={(e) => setTag(e.target.value)} /></Field>
        </div>}
        <RuleSourcePicker kind={kind} files={files} path={path} onFiles={(f) => { setFiles(f); setVal(null); }} onPath={(p) => { setPath(p); setVal(null); }} />
        {kind === 'sigma' && <p className="ui-small ui-muted">Public rule collections (for example SigmaHQ, Detection Rule License 1.1) are not bundled: import them yourself and keep their licence and attribution.</p>}
        {val && <ValidationView v={val} />}
      </div>
    </Dialog>
  );
}

function RuleSets({ kind, status }: { kind: RuleKind; status: ThreatStatus }) {
  const cid = useCaseId();
  const notify = useNotify();
  const inval = useInval(cid);
  const sets = useQuery({ queryKey: [...LIB, 'rulesets', kind], queryFn: () => threatApi.rulesets(kind) });
  const [sel, setSel] = useState<string | null>(null);
  const [dlg, setDlg] = useState<'new' | 'version' | null>(null);
  const [del, setDel] = useState(false);
  const all = sets.data ?? [];
  const cur = all.find((s) => s.uid === sel) ?? all[0];
  const det = useQuery({ queryKey: [...LIB, 'ruleset', cur?.uid], queryFn: () => threatApi.ruleset(cur!.uid), enabled: !!cur });
  const upd = useMutation({ mutationFn: (b: Parameters<typeof threatApi.updateRuleset>[1]) => threatApi.updateRuleset(cur!.uid, b), onSuccess: inval, onError: (e) => notify('alert', 'Not saved', (e as Error).message) });
  const rm = useMutation({ mutationFn: () => threatApi.deleteRuleset(cur!.uid), onSuccess: () => { setDel(false); setSel(null); inval(); notify('success', 'Rule set deleted', 'Case hits keep their snapshot.'); } });
  const [tag, setTag] = useState('');
  useEffect(() => { setTag(cur?.auto_tag ?? ''); }, [cur?.uid, cur?.auto_tag]);
  const label = kind === 'yara' ? 'YARA' : 'Sigma';
  return (
    <>
      <div className="th-bar">
        <span className="ui-small ui-muted">{kind === 'yara' ? status.engines.yara.version : status.engines.sigma.version} · shared by every case on this workstation</span>
        <Button size="sm" variant="primary" leadingIcon={<Plus size={14} />} onClick={() => setDlg('new')}>New {label} rule set</Button>
      </div>
      {sets.isLoading ? <SkeletonGroup label="Loading"><Skeleton lines={4} /></SkeletonGroup> : !all.length ? (
        <EmptyState icon={<ShieldCheck />} title={`No ${label} rule sets`} description={kind === 'yara' ? 'Import your organisation\'s YARA rules (files or a folder).' : 'Import Sigma rules for Windows event logs (files or a folder).'}
          actions={<Button variant="primary" leadingIcon={<Plus size={14} />} onClick={() => setDlg('new')}>New {label} rule set</Button>} />
      ) : (
        <div className="th-split">
          <Card padding="sm" className="th-list">
            <RowList aria-label={`${label} rule sets`}>
              {all.map((s) => (
                <ListRow key={s.uid} dense selected={cur?.uid === s.uid} onClick={() => setSel(s.uid)} title={s.name}
                  badge={s.enabled ? <Badge tone="success" variant="soft" size="sm">on</Badge> : <Badge tone="neutral" variant="soft" size="sm">off</Badge>}
                  secondary={`v${s.current_version ?? '—'} · ${fmtNum(s.rule_count ?? 0)} rules${s.problems ? ` · ${s.problems} problem(s)` : ''}`} />
              ))}
            </RowList>
          </Card>
          {cur && (
            <Card padding="none" className="th-card">
              <div className="th-card__head">
                <div>
                  <h2 className="th-title">{cur.name}</h2>
                  <div className="ui-small ui-muted">Version {cur.current_version} · {fmtNum(cur.rule_count ?? 0)} rules · imported {d(cur.imported_at)} by {cur.imported_by ?? '—'}</div>
                  <div className="ui-mono ui-small ui-muted th-break">SHA-256 {cur.sha256}</div>
                </div>
                <div className="th-row">
                  <Toggle size="sm" label="Enabled" checked={cur.enabled} onChange={(v) => upd.mutate({ enabled: v })} />
                  <Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => setDlg('version')}>Import new version</Button>
                  <IconButton size="sm" variant="ghost" label="Delete rule set" icon={<Trash2 size={14} />} onClick={() => setDel(true)} />
                </div>
              </div>
              <div className="th-pad th-row th-row--fields">
                <Field label="Tag matched items"><input className="xa-input" value={tag} placeholder="(no tag)" onChange={(e) => setTag(e.target.value)} onBlur={() => tag !== (cur.auto_tag ?? '') && upd.mutate({ auto_tag: tag || null })} /></Field>
                {det.data && det.data.versions.length > 1 && (
                  <Field label="Version used by scans">
                    <PillSelect label="Version" size="sm" value={String(cur.current_version)} onChange={(v) => upd.mutate({ current_version: Number(v) })}
                      options={det.data.versions.map((v) => ({ value: String(v.version), label: `v${v.version} · ${d(v.imported_at)}` }))} />
                  </Field>
                )}
              </div>
              {det.data?.problem_list && det.data.problem_list.length > 0 && (
                <div className="th-pad"><ValidationView v={{ kind, rule_count: det.data.rule_count ?? 0, rules: [], problems: det.data.problem_list, engine: null, sha256: det.data.sha256 ?? '', files: det.data.files ?? 0 }} /></div>
              )}
              <div className="xa-tablewrap th-pad--bottom">
                <table className="xa-table th-table" data-testid={`threat-rules-${kind}`}>
                  <thead><tr><th>Rule</th>{kind === 'sigma' && <><th>Level</th><th>ATT&CK</th><th>Log source</th></>}<th>File</th></tr></thead>
                  <tbody>
                    {(det.data?.rules ?? []).slice(0, 500).map((r, i) => (
                      <tr key={i}>
                        <td className="th-break">{r.title}</td>
                        {kind === 'sigma' && <>
                          <td>{r.level ? <Badge tone={SEV_TONE[r.level] ?? 'neutral'} variant="soft" size="sm">{r.level}</Badge> : '—'}</td>
                          <td className="ui-small">{(r.attack ?? []).join(', ') || '—'}</td>
                          <td className="ui-small">{Object.values(r.logsource ?? {}).join(' / ')}</td>
                        </>}
                        <td className="ui-mono ui-small">{r.source ?? (r.title.split(':')[0])}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {det.data && (
                <div className="th-pad th-pad--bottom ui-small ui-muted">
                  Versions: {det.data.versions.map((v) => `v${v.version} (${v.rule_count} rules, ${d(v.imported_at)}, ${v.sha256.slice(0, 12)}…)`).join(' · ')}
                </div>
              )}
            </Card>
          )}
        </div>
      )}
      <NewRuleSetDialog open={dlg !== null} onClose={() => setDlg(null)} kind={kind} existing={dlg === 'version' ? cur : undefined} onDone={(uid) => { inval(); setSel(uid); }} />
      <Dialog open={del} onClose={() => setDel(false)} size="sm" title={`Delete ${cur?.name ?? ''}?`} description="The rule set and all its versions are removed from this workstation. Hits already recorded in cases keep their name, version and SHA-256."
        footer={<><Button variant="ghost" onClick={() => setDel(false)}>Cancel</Button><Button variant="danger" loading={rm.isPending} onClick={() => rm.mutate()}>Delete</Button></>} />
    </>
  );
}

// ================================================================================================ IOC lists
function IocImportDialog({ open, onClose, list, onDone }: { open: boolean; onClose: () => void; list?: IocList; onDone: (uid: string) => void }) {
  const notify = useNotify();
  const [name, setName] = useState('');
  const [source, setSource] = useState('');
  const [text, setText] = useState('');
  const [fname, setFname] = useState<string | undefined>();
  const [fmt, setFmt] = useState('');
  const [res, setRes] = useState<IocImportRes | null>(null);
  const file = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) { setName(''); setSource(''); setText(''); setFname(undefined); setFmt(''); setRes(null); } }, [open]);
  const run = useMutation({
    mutationFn: async () => {
      if (list) return { uid: list.uid, r: await threatApi.importIoc(list.uid, { text, filename: fname, format: fmt || undefined }) };
      const l = await threatApi.createIocList({ name, source: source || undefined, text, filename: fname, format: fmt || undefined });
      return { uid: l.uid, r: l.import! };
    },
    onSuccess: ({ uid, r }) => { setRes(r); onDone(uid); notify(r.invalid ? 'warn' : 'success', `${r.added} indicator(s) imported`, `${r.duplicates} duplicate(s), ${r.invalid} invalid / skipped · format ${r.format}`); },
    onError: (e) => notify('alert', 'Import failed', (e as Error).message),
  });
  return (
    <Dialog open={open} onClose={onClose} size="lg" title={list ? `Import into ${list.name}` : 'New IOC list'}
      description="Plain text (one indicator per line, defanged values accepted), CSV with a value column (type optional), or a STIX 2.1 JSON bundle. Types: IPv4 / IPv6, domain, URL, e-mail, MD5, SHA-1, SHA-256."
      footer={<><Button variant="ghost" onClick={onClose}>Close</Button><Button variant="primary" loading={run.isPending} disabled={!text.trim() || (!list && !name.trim())} onClick={() => run.mutate()}>Import</Button></>}>
      <div className="xa-form">
        {!list && <div className="th-row th-row--fields">
          <Field label="Name"><input className="xa-input" value={name} placeholder="Ransomware campaign IOCs" onChange={(e) => setName(e.target.value)} /></Field>
          <Field label="Source"><input className="xa-input" value={source} placeholder="CERT-In advisory / MISP export" onChange={(e) => setSource(e.target.value)} /></Field>
        </div>}
        <div className="th-row">
          <Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => file.current?.click()}>Choose file…</Button>
          <input ref={file} type="file" accept=".txt,.csv,.json,.stix,text/plain,text/csv,application/json" hidden onChange={async (e) => { const f = e.target.files?.[0]; if (f) { setText(await f.text()); setFname(f.name); } }} />
          <PillSelect label="Format" size="sm" value={fmt} onChange={setFmt} options={[{ value: '', label: 'Detect format' }, { value: 'text', label: 'Text' }, { value: 'csv', label: 'CSV' }, { value: 'stix', label: 'STIX 2.1' }]} />
          {fname && <span className="ui-small ui-muted">{fname}</span>}
        </div>
        <textarea className="xa-input ui-mono th-textarea" rows={9} value={text} onChange={(e) => setText(e.target.value)} aria-label="Indicators"
          placeholder={'# one indicator per line\n203.0.113.66\nhxxps://login[.]evil-example[.]net/a\nbad-domain.example\n44d88612fea8a8f36de82e1278abb02f'} />
        {res && (
          <div className="th-validation" role="status">
            <b>{res.added}</b> added · {res.duplicates} duplicate(s) · {res.invalid} invalid / skipped{res.skipped_patterns ? ` (${res.skipped_patterns} STIX patterns outside the supported subset)` : ''}
            {res.invalid_rows.length > 0 && <ul className="th-problems">{res.invalid_rows.slice(0, 10).map((x, i) => <li key={i} className="ui-small">{String(x.row ?? '')}: {x.value} — {x.error}</li>)}</ul>}
          </div>
        )}
      </div>
    </Dialog>
  );
}

function IocLists({ status }: { status: ThreatStatus }) {
  const cid = useCaseId();
  const notify = useNotify();
  const inval = useInval(cid);
  const lists = useQuery({ queryKey: [...LIB, 'ioc'], queryFn: threatApi.iocLists });
  const [sel, setSel] = useState<string | null>(null);
  const [dlg, setDlg] = useState<'new' | 'import' | null>(null);
  const [q, setQ] = useState('');
  const [type, setType] = useState('');
  const [wl, setWl] = useState('');
  const all = lists.data ?? [];
  const cur = all.find((l) => l.uid === sel) ?? all[0];
  const inds = useQuery({ queryKey: [...LIB, 'ioc', cur?.uid, q, type], queryFn: () => threatApi.indicators(cur!.uid, { q: q || undefined, type: type || undefined }), enabled: !!cur, placeholderData: (p) => p });
  const wls = useQuery({ queryKey: ['intel', 'watchlists'], queryFn: watchApi.lists, enabled: !!cur });
  const upd = useMutation({ mutationFn: (b: Parameters<typeof threatApi.updateIocList>[1]) => threatApi.updateIocList(cur!.uid, b), onSuccess: inval });
  const rm = useMutation({ mutationFn: () => threatApi.deleteIocList(cur!.uid), onSuccess: () => { setSel(null); inval(); } });
  const rmInd = useMutation({ mutationFn: (id: number) => threatApi.deleteIndicator(cur!.uid, id), onSuccess: inval });
  const toWl = useMutation({
    mutationFn: () => threatApi.toWatchlist(cur!.uid, wl),
    onSuccess: (r) => notify('success', `${r.added} entr${r.added === 1 ? 'y' : 'ies'} added to the watch list`, `${r.duplicates} already there. Watch lists are matched against every case on this workstation.`),
    onError: (e) => notify('alert', 'Not copied', (e as Error).message),
  });
  return (
    <>
      <div className="th-bar">
        <span className="ui-small ui-muted">{fmtNum(status.counts.indicators)} indicators in {status.counts.ioc_lists} list(s) · shared by every case on this workstation</span>
        <Button size="sm" variant="primary" leadingIcon={<Plus size={14} />} onClick={() => setDlg('new')}>New IOC list</Button>
      </div>
      {lists.isLoading ? <SkeletonGroup label="Loading"><Skeleton lines={4} /></SkeletonGroup> : !all.length ? (
        <EmptyState icon={<ShieldCheck />} title="No IOC lists" description="Import indicators of compromise from a text file, CSV or STIX 2.1 bundle (MISP, CERT advisories, threat-intel feeds)."
          actions={<Button variant="primary" leadingIcon={<Plus size={14} />} onClick={() => setDlg('new')}>New IOC list</Button>} />
      ) : (
        <div className="th-split">
          <Card padding="sm" className="th-list">
            <RowList aria-label="IOC lists">
              {all.map((l) => (
                <ListRow key={l.uid} dense selected={cur?.uid === l.uid} onClick={() => setSel(l.uid)} title={l.name}
                  badge={l.enabled ? <Badge tone="success" variant="soft" size="sm">on</Badge> : <Badge tone="neutral" variant="soft" size="sm">off</Badge>}
                  secondary={`${fmtNum(l.indicators ?? 0)} indicators${l.source ? ` · ${l.source}` : ''}`} />
              ))}
            </RowList>
          </Card>
          {cur && (
            <Card padding="none" className="th-card">
              <div className="th-card__head">
                <div>
                  <h2 className="th-title">{cur.name}</h2>
                  <div className="ui-small ui-muted">{Object.entries(cur.by_type ?? {}).map(([t, n]) => `${n} ${status.ioc_types[t] ?? t}`).join(' · ') || 'No indicators'}</div>
                </div>
                <div className="th-row">
                  <Toggle size="sm" label="Enabled" checked={cur.enabled} onChange={(v) => upd.mutate({ enabled: v })} />
                  <Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => setDlg('import')}>Import</Button>
                  <IconButton size="sm" variant="ghost" label="Delete IOC list" icon={<Trash2 size={14} />} onClick={() => rm.mutate()} />
                </div>
              </div>
              <div className="th-pad th-row th-row--fields">
                <Field label="Tag matched items"><input className="xa-input" defaultValue={cur.auto_tag ?? ''} key={cur.uid} placeholder="(no tag)" onBlur={(e) => e.target.value !== (cur.auto_tag ?? '') && upd.mutate({ auto_tag: e.target.value || null })} /></Field>
                <Field label="Copy IPs, e-mails, domains, URLs to a watch list">
                  <div className="th-row">
                    <PillSelect label="Watch list" size="sm" value={wl} onChange={setWl} options={[{ value: '', label: 'Choose…' }, ...(wls.data?.lists ?? []).map((w) => ({ value: w.uid, label: w.name }))]} />
                    <Button size="sm" variant="secondary" disabled={!wl} loading={toWl.isPending} onClick={() => toWl.mutate()}>Copy</Button>
                  </div>
                </Field>
              </div>
              <div className="th-pad th-row">
                <SearchField variant="soft" size="sm" label="Filter indicators" placeholder="Filter indicators…" value={q} onChange={setQ} />
                <PillSelect label="Type" size="sm" value={type} onChange={setType} options={[{ value: '', label: 'All types' }, ...Object.entries(status.ioc_types).map(([k, v]) => ({ value: k, label: v }))]} />
                <span className="ui-small ui-muted ui-tnum">{fmtNum(inds.data?.total ?? 0)} shown</span>
              </div>
              <div className="xa-tablewrap th-pad--bottom">
                <table className="xa-table th-table" data-testid="threat-indicators">
                  <thead><tr><th>Type</th><th>Value</th><th>Context</th><th>Added</th><th aria-label="Actions" /></tr></thead>
                  <tbody>
                    {(inds.data?.indicators ?? []).map((x) => (
                      <tr key={x.id}>
                        <td><Badge tone="lavender" variant="soft" size="sm">{status.ioc_types[x.type] ?? x.type}</Badge></td>
                        <td className="ui-mono th-break">{x.value}</td>
                        <td className="ui-small">{x.context ?? ''}{x.labels.length ? ` [${x.labels.join(', ')}]` : ''}</td>
                        <td className="ui-small ui-tnum">{d(x.added_at)}</td>
                        <td className="th-actions"><IconButton size="sm" variant="ghost" label="Remove indicator" icon={<Trash2 size={14} />} onClick={() => rmInd.mutate(x.id)} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {!!inds.data?.imports.length && <div className="th-pad th-pad--bottom ui-small ui-muted">Imports: {inds.data.imports.map((i) => `${d(i.at)} ${i.format} +${i.added} (${i.sha256.slice(0, 12)}…)`).join(' · ')}</div>}
            </Card>
          )}
        </div>
      )}
      <IocImportDialog open={dlg !== null} onClose={() => setDlg(null)} list={dlg === 'import' ? cur : undefined} onDone={(uid) => { inval(); setSel(uid); }} />
    </>
  );
}

// ================================================================================================ scans
const SCAN_TEXT: Record<ScanKind, string> = {
  yara: 'Scan item content with the enabled YARA rule sets. Identical content is scanned once; larger items are skipped and counted.',
  sigma: 'Evaluate the enabled Sigma rule sets on every record of every Windows event log (.evtx) in the case.',
  ioc: 'Match the enabled IOC lists against item hashes, extracted identifiers, parsed records (browser history, connections, e-mails, chats) and indexed text.',
  entropy: 'Flag high-entropy content that is not a recognised compressed / encrypted / media format; record PE quick facts for executables.',
};

function ScanCard({ kind, status, onRun }: { kind: ScanKind; status: ThreatStatus; onRun: (b: RunBody) => void }) {
  const [cats, setCats] = useState('');
  const [tag, setTag] = useState('');
  const [autoTag, setAutoTag] = useState(true);
  const [maxMb, setMaxMb] = useState(String(status.settings.yara_max_mb));
  const [thr, setThr] = useState(String(status.settings.entropy_threshold));
  const [etag, setEtag] = useState('');
  const disabled = kind === 'yara' ? !status.engines.yara.available || !status.counts.yara : kind === 'sigma' ? !status.counts.sigma : kind === 'ioc' ? !status.counts.ioc_lists : false;
  const scope = () => ({ ...(cats.trim() ? { categories: cats.split(',').map((s) => s.trim()).filter(Boolean) } : {}), ...(tag.trim() ? { tag: tag.trim() } : {}) });
  return (
    <Card padding="md" className="th-scan">
      <div className="th-scan__head"><Badge tone="lavender" variant="soft" size="sm">{KIND_LABEL[kind]}</Badge><span className="ui-small ui-muted">{SCAN_TEXT[kind]}</span></div>
      {(kind === 'yara' || kind === 'entropy') && (
        <div className="th-row th-row--fields">
          <Field label="Categories (comma-separated, empty = all)"><input className="xa-input" value={cats} placeholder="Executable, Other" onChange={(e) => setCats(e.target.value)} /></Field>
          <Field label="Only items with tag"><input className="xa-input" value={tag} placeholder="(any)" onChange={(e) => setTag(e.target.value)} /></Field>
          {kind === 'yara' && <Field label="Max size (MB)"><input className="xa-input" type="number" min={1} value={maxMb} onChange={(e) => setMaxMb(e.target.value)} /></Field>}
          {kind === 'entropy' && <Field label="Threshold (bits/byte)"><input className="xa-input" type="number" step="0.1" min={1} max={8} value={thr} onChange={(e) => setThr(e.target.value)} /></Field>}
          {kind === 'entropy' && <Field label="Tag flagged items"><input className="xa-input" value={etag} placeholder="(no tag)" onChange={(e) => setEtag(e.target.value)} /></Field>}
        </div>
      )}
      <div className="th-row">
        {kind !== 'entropy' && <Checkbox checked={autoTag} onChange={setAutoTag} label="Apply the tags configured on rule sets / lists" />}
        <span className="th-grow" />
        <Button size="sm" variant="primary" leadingIcon={<Play size={14} />} disabled={disabled}
          onClick={() => onRun({ kind, scope: scope(), auto_tag: autoTag, ...(kind === 'yara' ? { max_mb: Number(maxMb) || undefined } : {}), ...(kind === 'entropy' ? { threshold: Number(thr) || undefined, tag: etag || undefined } : {}) })}>
          Run {KIND_LABEL[kind]} scan</Button>
      </div>
      {disabled && <div className="ui-small ui-muted">{kind === 'yara' && !status.engines.yara.available ? 'YARA engine not installed.' : 'Nothing to run: import rules / indicators first.'}</div>}
    </Card>
  );
}

function Scans({ status }: { status: ThreatStatus }) {
  const cid = useCaseId();
  const notify = useNotify();
  const inval = useInval(cid);
  const [job, setJob] = useState<number | null>(null);
  const tj = useTrackJob(job);
  const runs = useQuery({ queryKey: qk.sub(cid, 'threat', 'runs'), queryFn: () => threatApi.runs(cid) });
  const run = useMutation({ mutationFn: (b: RunBody) => threatApi.run(cid, b), onSuccess: (r) => setJob(r.job_id), onError: (e) => notify('alert', 'Scan not started', (e as Error).message) });
  const st = tj.data?.status;
  useEffect(() => {
    if (st === 'done' || st === 'failed' || st === 'cancelled') {
      inval();
      notify(st === 'done' ? 'success' : 'alert', st === 'done' ? `Scan finished: ${tj.data?.message ?? ''}` : `Scan ${st}`, st === 'done' ? 'Recorded in the case audit log.' : (tj.data?.message ?? ''));
      setJob(null);
    }
  }, [st]); // eslint-disable-line react-hooks/exhaustive-deps
  const kinds: ScanKind[] = status.engines.yara.available ? ['yara', 'sigma', 'ioc', 'entropy'] : ['sigma', 'ioc', 'entropy'];
  return (
    <>
      {job != null && tj.data && <Card padding="sm" className="th-job" role="status">Running {tj.data.kind.replace('threat_', '')} scan… {tj.data.message ?? ''} {tj.data.total ? `(${tj.data.done} / ${tj.data.total})` : ''}</Card>}
      <div className="th-scans">{kinds.map((k) => <ScanCard key={k} kind={k} status={status} onRun={(b) => run.mutate(b)} />)}</div>
      <Card padding="none" className="th-card">
        <div className="th-card__head"><h3 className="ui-title">Runs</h3><span className="ui-small ui-muted">Every run records its rule-set versions / SHA-256, engine versions and parameters</span></div>
        <div className="xa-tablewrap th-pad--bottom">
          <table className="xa-table th-table" data-testid="threat-runs">
            <thead><tr><th>#</th><th>Kind</th><th>Started</th><th>By</th><th>Trigger</th><th>Status</th><th>Sources</th><th className="is-num">Hits</th><th>Details</th></tr></thead>
            <tbody>
              {(runs.data ?? []).map((r) => (
                <tr key={r.id}>
                  <td className="ui-tnum">{r.id}</td><td>{KIND_LABEL[r.kind]}</td><td className="ui-small ui-tnum">{d(r.started_at)}</td><td className="ui-small">{r.actor ?? '—'}</td>
                  <td className="ui-small">{r.trigger}</td><td><Badge tone={r.status === 'done' ? 'success' : r.status === 'running' ? 'info' : 'alert'} variant="soft" size="sm">{r.status}</Badge></td>
                  <td className="ui-small">{r.sources.map((s) => `${s.name}${s.version ? ` v${s.version}` : ''}`).join(', ')}</td>
                  <td className="is-num">{fmtNum(Number(r.stats.hits ?? 0))}</td>
                  <td className="ui-small th-stats">{Object.entries(r.stats).filter(([k, v]) => k !== 'hits' && typeof v !== 'object').map(([k, v]) => `${k.replace(/_/g, ' ')}: ${v}`).join(' · ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}

// ================================================================================================ hits
function DetailBlock({ hit }: { hit: Hit }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const q = useQuery({ queryKey: qk.sub(cid, 'threat', 'hit', hit.id), queryFn: () => threatApi.hit(cid, hit.id) });
  const h = q.data;
  if (!h) return <SkeletonGroup label="Loading"><Skeleton lines={6} /></SkeletonGroup>;
  const dt = h.detail as Record<string, unknown>;
  const strings = (dt.strings as { id: string; offset: number; length: number; hex: string; text: string; truncated: boolean }[] | undefined) ?? [];
  const fields = (dt.fields as Record<string, string> | undefined) ?? null;
  const pe = dt.pe as Record<string, unknown> | undefined;
  return (
    <div className="th-detail" data-testid="threat-hit-detail">
      <div className="th-row"><Badge tone="lavender" variant="soft" size="sm">{KIND_LABEL[h.kind]}</Badge>{h.severity && <Badge tone={SEV_TONE[h.severity]} variant="soft" size="sm">{h.severity}</Badge>}</div>
      <h3 className="th-title th-break">{h.rule}</h3>
      <dl className="th-kv">
        <div><dt>Source</dt><dd>{h.source_name}{h.source_version ? ` · version ${h.source_version}` : ''}</dd></div>
        {h.source_sha256 && <div><dt>Source SHA-256</dt><dd className="ui-mono th-break">{h.source_sha256}</dd></div>}
        <div><dt>Where</dt><dd>{h.where_found}{typeof dt.where_note === 'string' ? <span className="ui-muted"> — {dt.where_note}</span> : null}</dd></div>
        {h.matched && <div><dt>Matched</dt><dd className="ui-mono th-break">{h.matched}</dd></div>}
        {h.tags.length > 0 && <div><dt>Tags</dt><dd>{h.tags.join(', ')}</dd></div>}
        {typeof dt.description === 'string' && <div><dt>Description</dt><dd>{dt.description}</dd></div>}
        {Array.isArray(dt.falsepositives) && dt.falsepositives.length > 0 && <div><dt>False positives</dt><dd>{(dt.falsepositives as string[]).join('; ')}</dd></div>}
        {typeof dt.context === 'string' && <div><dt>Context</dt><dd>{dt.context}</dd></div>}
        {h.ts && <div><dt>Time</dt><dd>{fmtDate(h.ts)}</dd></div>}
        {h.run && <div><dt>Run</dt><dd>#{h.run.id} · {d(h.run.started_at)} · {h.run.actor ?? '—'} · {Object.values(h.run.engine).filter(Boolean).join(', ')}</dd></div>}
      </dl>
      {strings.length > 0 && (
        <div className="xa-tablewrap"><table className="xa-table th-table"><thead><tr><th>String</th><th className="is-num">Offset</th><th className="is-num">Length</th><th>Data</th></tr></thead>
          <tbody>{strings.map((s, i) => <tr key={i}><td className="ui-mono">{s.id}</td><td className="is-num ui-mono">0x{s.offset.toString(16)}</td><td className="is-num">{s.length}</td><td className="ui-mono th-break" title={s.hex}>{s.text}{s.truncated ? '…' : ''}</td></tr>)}</tbody></table>
          {Boolean(dt.strings_truncated) && <div className="ui-small ui-muted">{String(dt.string_matches)} string matches in total; the first {strings.length} are kept.</div>}
        </div>
      )}
      {fields && <dl className="th-kv th-kv--mono">{Object.entries(fields).map(([k, v]) => <div key={k}><dt>{k}</dt><dd className="th-break">{v}</dd></div>)}</dl>}
      {pe && <pre className="th-pre">{JSON.stringify(pe, null, 1)}</pre>}
      <div className="th-items">
        {h.item_list.slice(0, 50).map((x) => (
          <button key={`${x.item_id}-${x.artifact_id}`} type="button" className="th-itembtn" onClick={() => nav(analyseHref(cid, { item: x.item_id }))} title={x.vpath ?? ''}>
            <span className="th-break">{x.name ?? `#${x.item_id}`}</span>{x.artifact_id ? <span className="ui-small ui-muted"> · record #{x.artifact_id}</span> : null}
          </button>
        ))}
        {h.items > 50 && <span className="ui-small ui-muted">{fmtNum(h.items)} items in total</span>}
      </div>
      <p className="ui-small ui-muted">{h.note}</p>
    </div>
  );
}

function Hits() {
  const cid = useCaseId();
  const notify = useNotify();
  const [sp] = useSearchParams();
  const itemFilter = sp.get('item') ? Number(sp.get('item')) : undefined;
  const [kind, setKind] = useState('');
  const [sev, setSev] = useState('');
  const [src, setSrc] = useState('');
  const [q, setQ] = useState('');
  const [page, setPage] = useState(1);
  const [sel, setSel] = useState<Hit | null>(null);
  const p = { kind: kind || undefined, severity: sev || undefined, source_uid: src || undefined, q: q || undefined, item_id: itemFilter, page, page_size: 100 };
  const h = useQuery({ queryKey: qk.sub(cid, 'threat', 'hits', p), queryFn: () => threatApi.hits(cid, p), placeholderData: (x) => x });
  const f = h.data?.facets;
  const pages = h.data ? Math.max(1, Math.ceil(h.data.total / h.data.page_size)) : 1;
  return (
    <>
      <div className="th-filters">
        <PillSelect label="Kind" size="sm" value={kind} onChange={(v) => { setKind(v); setPage(1); }} options={[{ value: '', label: 'All kinds' }, ...Object.entries(f?.kind ?? {}).map(([k, n]) => ({ value: k, label: `${KIND_LABEL[k as ScanKind] ?? k} (${n})` }))]} />
        <PillSelect label="Severity" size="sm" value={sev} onChange={(v) => { setSev(v); setPage(1); }} options={[{ value: '', label: 'Any severity' }, ...Object.entries(f?.severity ?? {}).map(([k, n]) => ({ value: k, label: `${k} (${n})` }))]} />
        <PillSelect label="Rule set / list" size="sm" value={src} onChange={(v) => { setSrc(v); setPage(1); }} options={[{ value: '', label: 'All sources' }, ...(f?.sources ?? []).map((s) => ({ value: s.uid, label: `${s.name} (${s.hits})` }))]} />
        <SearchField variant="soft" size="sm" label="Filter hits" placeholder="Rule, value, tag, item name…" value={q} onChange={(v) => { setQ(v); setPage(1); }} />
        {itemFilter != null && <Badge tone="info" variant="soft" size="sm">item #{itemFilter}</Badge>}
        <span className="th-grow" />
        <Button size="sm" variant="secondary" leadingIcon={<Download size={14} />} onClick={() => saveApiFile(threatApi.xlsxUrl(cid, { kind, severity: sev, source_uid: src, q }), 'threat-hits.xlsx', 'Excel (*.xlsx)', notify)}>Excel</Button>
      </div>
      {h.isLoading ? <SkeletonGroup label="Loading"><Skeleton lines={6} /></SkeletonGroup> : !h.data?.total ? (
        <EmptyState icon={<ShieldCheck />} title="No hits" description="Run a scan (Scans tab). No hit does not mean no malware: it means no enabled rule or indicator matched." />
      ) : (
        <div className="th-split th-split--hits">
          <div className="xa-tablewrap">
            <table className="xa-table th-table th-hits" data-testid="threat-hits">
              <thead><tr><th>Severity</th><th>Kind</th><th>Rule / indicator</th><th>Source</th><th>Item</th><th>Matched</th><th>Time</th></tr></thead>
              <tbody>
                {h.data.hits.map((x) => (
                  <tr key={x.id} className={sel?.id === x.id ? 'is-selected' : undefined} onClick={() => setSel(x)} tabIndex={0} onKeyDown={(e) => { if (e.key === 'Enter') setSel(x); }}>
                    <td>{x.severity ? <Badge tone={SEV_TONE[x.severity]} variant="soft" size="sm">{x.severity}</Badge> : <span className="ui-muted">—</span>}</td>
                    <td>{KIND_LABEL[x.kind]}</td>
                    <td className="th-break"><b>{x.rule}</b>{x.attack && x.attack.length > 0 && <span className="ui-small ui-muted"> {x.attack.join(' ')}</span>}</td>
                    <td className="ui-small">{x.source_name}{x.source_version ? ` v${x.source_version}` : ''}</td>
                    <td className="ui-small th-break">{x.item_name ?? '—'}{x.items > 1 ? ` +${x.items - 1}` : ''}</td>
                    <td className="ui-mono ui-small th-break">{x.matched}</td>
                    <td className="ui-small ui-tnum">{x.ts ? d(x.ts) : ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {pages > 1 && <div className="th-row th-pager"><Button size="sm" variant="ghost" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button><span className="ui-small">Page {page} / {pages}</span><Button size="sm" variant="ghost" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button></div>}
          </div>
          <Card padding="md" className="th-side">{sel ? <DetailBlock key={sel.id} hit={sel} /> : <div className="ui-small ui-muted">Select a hit to see matched strings / offsets, event fields, context and the items concerned.</div>}</Card>
        </div>
      )}
    </>
  );
}

// ================================================================================================ settings
function Settings({ status }: { status: ThreatStatus }) {
  const cid = useCaseId();
  const notify = useNotify();
  const inval = useInval(cid);
  const save = useMutation({ mutationFn: threatApi.saveSettings, onSuccess: () => { inval(); notify('success', 'Settings saved'); }, onError: (e) => notify('alert', 'Not saved', (e as Error).message) });
  const s = status.settings;
  const e = status.engines;
  return (
    <div className="th-settings">
      <Card padding="md">
        <h3 className="ui-title">After processing (ingest finalise)</h3>
        <p className="ui-small ui-muted">Run automatically on every case processed on this workstation, with the enabled rule sets / lists.</p>
        {e.yara.available && <Toggle label="YARA scan" description="Can take long on large cases" checked={s.auto_yara} onChange={(v) => save.mutate({ auto_yara: v })} />}
        <Toggle label="Sigma on Windows event logs" checked={s.auto_sigma} onChange={(v) => save.mutate({ auto_sigma: v })} />
        <Toggle label="IOC lists" checked={s.auto_ioc} onChange={(v) => save.mutate({ auto_ioc: v })} />
        <Toggle label="Entropy / PE scan" checked={s.auto_entropy} onChange={(v) => save.mutate({ auto_entropy: v })} />
      </Card>
      <Card padding="md">
        <h3 className="ui-title">Engines</h3>
        <dl className="th-kv">
          <div><dt>YARA</dt><dd>{e.yara.available ? `${e.yara.version} — ${e.yara.licence}` : 'Not installed (optional package yara-python). YARA is hidden.'}</dd></div>
          <div><dt>Sigma</dt><dd>{e.sigma.version} — native subset evaluator (see docs/validation/threat.md)</dd></div>
          <div><dt>Event logs</dt><dd>{e.evtx.available ? e.evtx.version : 'EVTX reader not installed: stored event records are used (fewer fields)'}</dd></div>
          <div><dt>PE imphash</dt><dd>{e.pefile.available ? e.pefile.version : 'pefile not installed: imphash not computed (other PE facts still are)'}</dd></div>
          <div><dt>Library</dt><dd className="ui-mono th-break">{status.store}</dd></div>
        </dl>
      </Card>
    </div>
  );
}

// ================================================================================================ page
export function ThreatPage() {
  const cid = useCaseId();
  const st = useQuery({ queryKey: [...LIB, 'status'], queryFn: threatApi.status });
  const sum = useQuery({ queryKey: qk.sub(cid, 'threat', 'summary'), queryFn: () => threatApi.summary(cid) });
  const [tab, setTab] = useState('hits');
  const status = st.data;
  const tabs = useMemo(() => [
    { id: 'hits', label: 'Hits', count: fmtNum(sum.data?.hits ?? 0) },
    { id: 'scans', label: 'Scans' },
    ...(status?.engines.yara.available ? [{ id: 'yara', label: 'YARA rules', count: fmtNum(status.counts.yara) }] : []),
    { id: 'sigma', label: 'Sigma rules', count: fmtNum(status?.counts.sigma ?? 0) },
    { id: 'ioc', label: 'IOC lists', count: fmtNum(status?.counts.ioc_lists ?? 0) },
    { id: 'settings', label: 'Settings' },
  ], [status, sum.data]);
  const sev = sum.data?.severity ?? {};
  return (
    <div className="xa-page th-page ui-scroll">
      <PageHeader eyebrow="Malware triage" title={<><Bug size={20} aria-hidden /> Threat analysis</>}
        subtitle="YARA and Sigma rules, IOC lists and an entropy scan. Every hit is an investigative lead: a rule or indicator matched — verify it before relying on it." />
      {sum.data && sum.data.hits > 0 && (
        <div className="th-summary" data-testid="threat-summary">
          <span><b className="ui-tnum">{fmtNum(sum.data.hits)}</b> hits in <b className="ui-tnum">{fmtNum(sum.data.items)}</b> items</span>
          {Object.entries(sum.data.kind).map(([k, n]) => <Badge key={k} tone="lavender" variant="soft" size="sm">{KIND_LABEL[k as ScanKind] ?? k} {fmtNum(n)}</Badge>)}
          {['critical', 'high', 'medium', 'low'].filter((k) => sev[k]).map((k) => <Badge key={k} tone={SEV_TONE[k]} variant="soft" size="sm">{k} {fmtNum(sev[k])}</Badge>)}
        </div>
      )}
      <PillTabs aria-label="Threat analysis views" size="sm" value={tab} onChange={setTab} items={tabs} />
      {!status ? <Card><SkeletonGroup label="Loading"><Skeleton lines={5} /></SkeletonGroup></Card> : (
        <div className="th-body">
          {tab === 'hits' && <Hits />}
          {tab === 'scans' && <Scans status={status} />}
          {tab === 'yara' && <RuleSets kind="yara" status={status} />}
          {tab === 'sigma' && <RuleSets kind="sigma" status={status} />}
          {tab === 'ioc' && <IocLists status={status} />}
          {tab === 'settings' && <Settings status={status} />}
        </div>
      )}
    </div>
  );
}
