// Route /cases/:caseId/plugins — examiner plugins (analyser/features/plugins.py, docs/plugins/README.md):
// install from a .zip / folder (permissions + SHA-256 shown first), enable per case, settings, run, report sections,
// run log. Plugins are code: every screen says so.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Download, FileCode2, FolderOpen, History, Play, Plug, ShieldAlert, ShieldCheck, Trash2, TriangleAlert, Upload, X,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, PillSelect, Skeleton, cx } from '../../ui';
import { useCaseDetail, useCaseId } from '../../lib/hooks';
import { fmtBytes, fmtNum } from '../../lib/format';
import { bridge } from '../../lib/desktop';
import { PageHeader, fmtDate, useNotify, useTz } from '../extra/shared';
import { saveCaseExport } from '../exports/save';
import { plgApi, PluginError, type Inspection, type Kind, type Plugin, type RunRow, type Scope } from './api';
import { SectionView } from './SectionView';
import '../extra/extra.css';
import './plugins.css';

const KIND_LABEL: Record<Kind, string> = { parser: 'Parser', enricher: 'Enricher', report: 'Report section', action: 'Action' };
const KIND_TONE: Record<Kind, 'info' | 'lavender' | 'success' | 'warn'> = { parser: 'info', enricher: 'lavender', report: 'success', action: 'warn' };
const KIND_HINT: Record<Kind, string> = {
  parser: 'Runs on matching items at ingest (new items) and when you press Run: adds records.',
  enricher: 'Runs over the whole case after ingest and when you press Run: adds tags / records.',
  report: 'Produces a report section (HTML, PDF, Word) from the case.',
  action: 'Runs on the items you select: right-click items › Plugin actions.',
};
const errText = (e: unknown) => (e instanceof PluginError && e.errors.length ? `${e.message}: ${e.errors.join('; ')}` : (e as Error)?.message || String(e));

function statusOf(p: Plugin): { label: string; tone: 'success' | 'neutral' | 'warn' | 'alert' } {
  if (p.tampered) return { label: 'Tampered', tone: 'alert' };
  if (!p.valid) return { label: 'Invalid', tone: 'alert' };
  if (p.stale) return { label: 'Changed — re-enable', tone: 'warn' };
  if (p.case_enabled) return { label: 'Enabled', tone: 'success' };
  return { label: 'Not enabled', tone: 'neutral' };
}

export function PluginsPage() {
  useTz();
  const cid = useCaseId();
  const qc = useQueryClient();
  const notify = useNotify();
  const cs = useCaseDetail(cid).data;
  const [sp, setSp] = useSearchParams();
  const sel = sp.get('plugin') ?? '';
  const setSel = (k: string) => { const n = new URLSearchParams(sp); if (k) n.set('plugin', k); else n.delete('plugin'); setSp(n, { replace: true }); };
  const [jobId, setJobId] = useState<number | null>(null);
  const list = useQuery({ queryKey: ['case', cid, 'plugins'], queryFn: ({ signal }) => plgApi.list(cid, signal), refetchInterval: jobId ? 1500 : false });
  const job = useQuery({
    queryKey: ['case', cid, 'plugins', 'job', jobId], enabled: jobId != null, refetchInterval: 1000,
    queryFn: ({ signal }) => plgApi.job(cid, jobId!, signal),
  });
  useEffect(() => {
    const st = job.data?.status;
    if (jobId != null && st && st !== 'queued' && st !== 'running') {
      setJobId(null);
      qc.invalidateQueries({ queryKey: ['case', cid] });
      notify(st === 'done' ? 'success' : 'alert', st === 'done' ? 'Plugin run finished' : `Plugin run ${st}`, job.data?.message || undefined);
    }
  }, [job.data, jobId, cid, qc, notify]);
  useEffect(() => { if (list.data?.job && ['queued', 'running'].includes(list.data.job.status)) setJobId(list.data.job.id); }, [list.data?.job]);

  const plugins = list.data?.plugins ?? [];
  const current = plugins.find((p) => p.key === sel) ?? null;
  useEffect(() => { if (!sel && plugins.length) setSel(plugins[0].key); }, [sel, plugins.length]); // eslint-disable-line react-hooks/exhaustive-deps
  const [installOpen, setInstallOpen] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: ['case', cid, 'plugins'] });

  return (
    <div className="xa-page xa-page--fill plg-page">
      <PageHeader title="Plugins" eyebrow="Tools"
        subtitle="Parsers, enrichers, report sections and actions written by examiners — added without changing the product."
        actions={<Button variant="primary" leadingIcon={<Upload size={15} />} onClick={() => setInstallOpen(true)}>Install plugin…</Button>} />
      <div className="plg-warn" role="note">
        <ShieldAlert size={16} aria-hidden="true" />
        <span className="ui-small">{list.data?.warning ?? 'Plugins are program code: install only plugins from people you trust.'}</span>
      </div>
      {jobId != null && job.data && (
        <Card padding="sm" className="plg-jobbar" aria-live="polite">
          <span className="ui-small"><b>Running plugins…</b> {fmtNum(job.data.done)} / {fmtNum(job.data.total)}{job.data.message ? ` · ${job.data.message}` : ''}</span>
          <progress max={Math.max(1, job.data.total)} value={job.data.done} aria-label="Plugin run progress" />
        </Card>
      )}
      <div className="plg-layout">
        <aside className="plg-side ui-scroll" aria-label="Installed plugins">
          {list.isLoading ? <Card><Skeleton lines={6} /></Card> : !plugins.length ? (
            <Card><EmptyState size="sm" icon={<Plug />} title="No plugins installed"
              description="Install a plugin package (.zip or folder with plugin.json). Three examples ship in docs/plugins/examples."
              actions={<Button size="sm" variant="secondary" onClick={() => setInstallOpen(true)}>Install plugin…</Button>} /></Card>
          ) : (
            <Card padding="none">
              <ul className="plg-list" aria-label="Plugins">
                {plugins.map((p) => {
                  const s = statusOf(p);
                  return (
                    <li key={p.key}>
                      <button type="button" className={cx('plg-row', sel === p.key && 'is-selected')} aria-current={sel === p.key ? 'true' : undefined} onClick={() => setSel(p.key)}>
                        <span className="plg-row__name">{p.name || p.id}</span>
                        <span className="plg-row__sub ui-small">
                          <Badge size="sm" variant="soft" tone={KIND_TONE[p.kind] ?? 'neutral'}>{KIND_LABEL[p.kind] ?? p.kind ?? '?'}</Badge>
                          <span className="ui-muted">{p.version} · {p.scope === 'global' ? 'all cases' : 'this case'}</span>
                          <Badge size="sm" variant="outline" tone={s.tone}>{s.label}</Badge>
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </Card>
          )}
          <p className="ui-small ui-muted plg-dirs">Plugin API {list.data?.api_version ?? '…'} · global folder <span className="ui-mono">{list.data?.global_dir}</span></p>
        </aside>
        <section className="plg-main ui-scroll" aria-label="Plugin details">
          {current ? <PluginDetail cid={cid} p={current} ackText={list.data?.ack_text ?? ''} casePath={cs?.path} running={jobId != null}
            onJob={setJobId} onChanged={refresh} onRemoved={() => { setSel(''); refresh(); }} /> : plugins.length ? null : (
            <Card title="How plugins work">
              <ul className="plg-help ui-small">
                {(Object.keys(KIND_HINT) as Kind[]).map((k) => <li key={k}><b>{KIND_LABEL[k]}:</b> {KIND_HINT[k]}</li>)}
                <li>Every run is recorded with the plugin's id, version and package SHA-256 in the run log and the case audit trail.</li>
                <li>The SDK and API reference: <span className="ui-mono">docs/plugins/README.md</span>.</li>
              </ul>
            </Card>
          )}
        </section>
      </div>
      <InstallDialog cid={cid} open={installOpen} onClose={() => setInstallOpen(false)}
        onInstalled={(p) => { setInstallOpen(false); refresh(); setSel(p.key); notify('success', `Installed ${p.name} ${p.version}`, `SHA-256 ${p.sha256}`); }} />
    </div>
  );
}

// --------------------------------------------------------------------------------------------- detail
function PluginDetail({ cid, p, ackText, casePath, running, onJob, onChanged, onRemoved }: {
  cid: string; p: Plugin; ackText: string; casePath?: string | null; running: boolean;
  onJob: (id: number) => void; onChanged: () => void; onRemoved: () => void;
}) {
  const notify = useNotify();
  const [enableOpen, setEnableOpen] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [preview, setPreview] = useState<import('./api').Section | null>(null);
  const [fmt, setFmt] = useState<'html' | 'pdf' | 'docx'>('pdf');
  const [settings, setSettings] = useState<Record<string, unknown>>(p.params ?? {});
  useEffect(() => setSettings(p.params ?? {}), [p.key, p.params]);
  const s = statusOf(p);
  const dirty = JSON.stringify(settings) !== JSON.stringify(p.params ?? {});
  const act = async (what: string, fn: () => Promise<unknown>) => {
    setBusy(what);
    try { await fn(); } catch (e) { notify('alert', `${what} failed`, errText(e)); } finally { setBusy(null); }
  };

  return (
    <>
      <Card padding="md" className="plg-head">
        <div className="plg-head__badges">
          <Badge size="sm" variant="soft" tone={KIND_TONE[p.kind] ?? 'neutral'}>{KIND_LABEL[p.kind] ?? p.kind}</Badge>
          <Badge size="sm" variant="outline" tone={s.tone}>{s.label}</Badge>
          <Badge size="sm" variant="outline" tone="neutral">{p.scope === 'global' ? 'Installed for all cases' : 'Installed in this case'}</Badge>
        </div>
        <h2 className="plg-head__title">{p.name || p.id} <span className="ui-muted">{p.version}</span></h2>
        <div className="ui-small ui-muted plg-head__meta">
          <span>by <b>{p.author || 'unknown'}</b></span><span className="ui-mono">{p.key}</span><span>API {p.api_version}</span>
          {p.installed_at && <span>installed {fmtDate(p.installed_at)}{p.installed_by ? ` by ${p.installed_by}` : ''}</span>}
        </div>
        {p.description && <p className="plg-desc">{p.description}</p>}
        {p.error && <p className="plg-error ui-small"><TriangleAlert size={14} aria-hidden="true" /> {p.error}</p>}
        {!p.error && p.reason && p.case_enabled && <p className="plg-error ui-small"><TriangleAlert size={14} aria-hidden="true" /> {p.reason}</p>}
        <div className="plg-hash ui-small"><span className="ui-muted">Package SHA-256</span> <span className="ui-mono">{p.sha256 ?? '—'}</span></div>
        <div className="plg-bar">
          {p.case_enabled
            ? <Button size="sm" variant="secondary" leadingIcon={<X size={14} />} loading={busy === 'Disable'}
                onClick={() => act('Disable', async () => { await plgApi.enable(cid, p, false); onChanged(); })}>Disable for this case</Button>
            : null}
          {(!p.case_enabled || p.stale) && <Button size="sm" variant="primary" leadingIcon={<ShieldCheck size={14} />} disabled={!p.valid}
            onClick={() => setEnableOpen(true)}>{p.stale ? 'Review & re-enable…' : 'Enable for this case…'}</Button>}
          {(p.kind === 'parser' || p.kind === 'enricher') && (
            <Button size="sm" variant="accent" leadingIcon={<Play size={14} />} disabled={!p.runnable || running} loading={busy === 'Run'}
              onClick={() => act('Run', async () => { const r = await plgApi.run(cid, [p.key]); onJob(r.job_id); })}>Run now</Button>
          )}
          {p.kind === 'report' && (
            <>
              <Button size="sm" variant="secondary" disabled={!p.runnable} loading={busy === 'Preview'}
                onClick={() => act('Preview', async () => { const r = await plgApi.report(cid, p.key, 'json'); setPreview(r.section); onChanged(); })}>Preview section</Button>
              <PillSelect size="sm" label="Format" value={fmt} onChange={(v) => setFmt(v as typeof fmt)}
                options={[{ value: 'pdf', label: 'PDF' }, { value: 'docx', label: 'Word' }, { value: 'html', label: 'HTML' }]} />
              <Button size="sm" variant="accent" leadingIcon={<Download size={14} />} disabled={!p.runnable} loading={busy === 'Generate'}
                onClick={() => act('Generate', async () => {
                  const r = await plgApi.report(cid, p.key, fmt);
                  setPreview(r.section);
                  onChanged();
                  if (r.file) await saveCaseExport(cid, casePath, r.file.name, r.file.sha256, r.file.bytes);
                })}>Generate</Button>
            </>
          )}
          <span className="plg-spacer" />
          {(p.artifacts || p.tags) ? <Button size="sm" variant="ghost" loading={busy === 'Clear'} disabled={running}
            onClick={() => act('Clear', async () => {
              if (!window.confirm(`Remove the ${fmtNum(p.artifacts ?? 0)} record(s) and ${fmtNum(p.tags ?? 0)} tag(s) this plugin wrote to the case? Bookmarked records are kept and marked superseded.`)) return;
              await plgApi.clear(cid, p.key); onChanged();
            })}>Clear results</Button> : null}
          <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={14} />} loading={busy === 'Uninstall'}
            onClick={() => act('Uninstall', async () => {
              if (!window.confirm(`Uninstall ${p.name}${p.scope === 'global' ? ' for ALL cases on this computer' : ''}? Records it already wrote stay in the case.`)) return;
              await plgApi.uninstall(cid, p.key); onRemoved();
            })}>Uninstall</Button>
        </div>
      </Card>

      <div className="plg-grid">
        <Card title="Permissions" subtitle="What this plugin may do through the plugin API. Network access is never allowed.">
          {p.permissions.length ? (
            <ul className="plg-perms">{p.permissions.map((k, i) => <li key={k}><ShieldCheck size={14} aria-hidden="true" /><span><b className="ui-mono">{k}</b> — {p.permission_text[i] ?? ''}</span></li>)}</ul>
          ) : <p className="ui-small ui-muted">No permissions (it can only use its settings).</p>}
          <p className="ui-small ui-muted">Runs in a separate process · time limit {p.limits?.timeout_s ?? '?'} s{p.kind === 'parser' ? ' per item' : ''} · memory {p.limits?.memory_mb ?? '?'} MB (where the OS allows) · {p.run_on_ingest ? 'runs at ingest' : 'manual only'}</p>
        </Card>
        <Card title="Results in this case" subtitle={KIND_HINT[p.kind]}>
          <div className="plg-stats">
            <div><span className="plg-stat ui-tnum">{fmtNum(p.artifacts ?? 0)}</span><span className="ui-small ui-muted">records</span></div>
            <div><span className="plg-stat ui-tnum">{fmtNum(p.tags ?? 0)}</span><span className="ui-small ui-muted">tags</span></div>
            <div><span className="plg-stat">{p.last_run ? <Badge size="sm" tone={p.last_run.status === 'ok' ? 'success' : p.last_run.status === 'partial' ? 'warn' : 'alert'}>{p.last_run.status}</Badge> : '—'}</span>
              <span className="ui-small ui-muted">{p.last_run ? `last run ${fmtDate(p.last_run.at)} (${p.last_run.trigger})` : 'never run'}</span></div>
          </div>
          {p.match && <p className="ui-small ui-muted">Matches: {(['ext', 'name', 'path', 'mime'] as const).filter((k) => p.match?.[k]?.length).map((k) => `${k} ${p.match![k]!.join(', ')}`).join(' · ')}{p.match.magic?.length ? ` · signature ${p.match.magic.map((m) => `${m.hex}@${m.offset}`).join(', ')}` : ''}</p>}
        </Card>
      </div>

      {Object.keys(p.settings || {}).length > 0 && (
        <Card title="Settings for this case" subtitle="Defaults come from plugin.json; changes are recorded in the audit trail and in each run.">
          <div className="plg-settings">
            {Object.entries(p.settings).map(([k, def]) => (
              <label key={k} className="plg-field">
                <span className="plg-field__label ui-small">{k} <span className="ui-muted">(default {String(def)})</span></span>
                {typeof def === 'boolean'
                  ? <Checkbox checked={!!settings[k]} onChange={(v) => setSettings((x) => ({ ...x, [k]: v }))} label="On" />
                  : <input className="xa-input" value={String(settings[k] ?? '')} inputMode={typeof def === 'number' ? 'decimal' : undefined}
                      onChange={(e) => setSettings((x) => ({ ...x, [k]: typeof def === 'number' ? (e.target.value === '' ? null : Number(e.target.value)) : e.target.value }))} />}
              </label>
            ))}
          </div>
          <div className="plg-bar">
            <Button size="sm" variant="primary" disabled={!dirty} loading={busy === 'Save settings'}
              onClick={() => act('Save settings', async () => { await plgApi.settings(cid, p.key, settings); onChanged(); notify('success', 'Settings saved'); })}>Save settings</Button>
            <Button size="sm" variant="ghost" disabled={!dirty} onClick={() => setSettings(p.params ?? {})}>Revert</Button>
          </div>
        </Card>
      )}

      {preview && <Card title={`Preview: ${preview.title}`} subtitle="As produced by the plugin — validate before relying on it."
        action={<Button size="sm" variant="ghost" onClick={() => setPreview(null)}>Close</Button>}><SectionView section={preview} /></Card>}

      <RunLog cid={cid} pkey={p.key} />

      <Card title="Package files" subtitle="SHA-256 of each file at installation; the package hash is computed over this list.">
        <table className="plg-table ui-small">
          <thead><tr><th>File</th><th className="is-num">Size</th><th>SHA-256</th></tr></thead>
          <tbody>{p.files.map((f) => <tr key={f.path}><td className="ui-mono"><FileCode2 size={12} aria-hidden="true" /> {f.path}</td><td className="is-num ui-tnum">{fmtBytes(f.size)}</td><td className="ui-mono plg-sha">{f.sha256}</td></tr>)}</tbody>
        </table>
      </Card>
      <EnableDialog cid={cid} p={p} ackText={ackText} open={enableOpen} onClose={() => setEnableOpen(false)}
        onDone={() => { setEnableOpen(false); onChanged(); notify('success', `${p.name} enabled for this case`); }} />
    </>
  );
}

function RunLog({ cid, pkey }: { cid: string; pkey: string }) {
  const runs = useQuery({ queryKey: ['case', cid, 'plugins', 'runs', pkey], queryFn: ({ signal }) => plgApi.runs(cid, pkey, 20, signal) });
  const [open, setOpen] = useState<number | null>(null);
  return (
    <Card title={<span className="plg-iconline"><History size={16} aria-hidden="true" /> Run log</span>} subtitle="Every run of this plugin in this case: version and package hash used, counts, errors and the plugin's own log lines.">
      {runs.isLoading ? <Skeleton lines={3} /> : !runs.data?.length ? <p className="ui-small ui-muted">Not run in this case yet.</p> : (
        <table className="plg-table ui-small">
          <thead><tr><th>#</th><th>When</th><th>Trigger</th><th>By</th><th>Status</th><th className="is-num">Items</th><th className="is-num">Records</th><th className="is-num">Tags</th><th className="is-num">Problems</th><th /></tr></thead>
          <tbody>
            {runs.data.map((r: RunRow) => (
              <RunRowView key={r.id} r={r} open={open === r.id} onToggle={() => setOpen(open === r.id ? null : r.id)} />
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

function RunRowView({ r, open, onToggle }: { r: RunRow; open: boolean; onToggle: () => void }) {
  const problems = r.errors + r.timeouts + r.crashes;
  return (
    <>
      <tr>
        <td className="ui-tnum">{r.id}</td><td>{fmtDate(r.finished_at || r.started_at)}</td><td>{r.trigger}</td><td>{r.actor || '—'}</td>
        <td><Badge size="sm" tone={r.status === 'ok' ? 'success' : r.status === 'partial' ? 'warn' : r.status === 'running' ? 'info' : 'alert'}>{r.status}</Badge></td>
        <td className="is-num ui-tnum">{fmtNum(r.items_matched)} / {fmtNum(r.items_scanned)}</td><td className="is-num ui-tnum">{fmtNum(r.artifacts)}</td>
        <td className="is-num ui-tnum">{fmtNum(r.tags)}</td>
        <td className="is-num ui-tnum">{problems ? `${r.errors} err · ${r.timeouts} time-out · ${r.crashes} crash` : '—'}</td>
        <td><Button size="sm" variant="ghost" onClick={onToggle} aria-expanded={open}>{open ? 'Hide' : 'Details'}</Button></td>
      </tr>
      {open && (
        <tr className="plg-runmore"><td colSpan={10}>
          <div className="ui-small"><span className="ui-muted">Version</span> {r.version} · <span className="ui-muted">package SHA-256</span> <span className="ui-mono">{r.sha256}</span></div>
          {r.params && <div className="ui-small"><span className="ui-muted">Settings</span> <span className="ui-mono">{JSON.stringify(r.params)}</span></div>}
          {r.message && <div className="ui-small"><span className="ui-muted">Message</span> {r.message}</div>}
          {!!r.errors_sample?.length && <ul className="plg-errs">{r.errors_sample.map((e, i) => <li key={i}><b>{e.status}</b>{e.item_id != null ? ` (item ${e.item_id})` : ''}: {e.error}{e.traceback ? <pre>{e.traceback}</pre> : null}</li>)}</ul>}
          {!!r.log?.length && <pre className="plg-log">{r.log.join('\n')}</pre>}
        </td></tr>
      )}
    </>
  );
}

// --------------------------------------------------------------------------------------------- dialogs
function PermissionList({ perms, texts }: { perms: string[]; texts: string[] }) {
  return perms.length ? (
    <ul className="plg-perms">{perms.map((k, i) => <li key={k}><ShieldCheck size={14} aria-hidden="true" /><span><b className="ui-mono">{k}</b> — {texts[i] ?? ''}</span></li>)}</ul>
  ) : <p className="ui-small ui-muted">No permissions requested.</p>;
}

function EnableDialog({ cid, p, ackText, open, onClose, onDone }: { cid: string; p: Plugin; ackText: string; open: boolean; onClose: () => void; onDone: () => void }) {
  const [ok, setOk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (open) { setOk(false); setErr(null); } }, [open]);
  return (
    <Dialog open={open} onClose={onClose} title={`Enable ${p.name} for this case?`} size="md"
      description="Plugins are program code. Review what it may do before enabling it."
      footer={<>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!ok} loading={busy} onClick={async () => {
          setBusy(true); setErr(null);
          try { await plgApi.enable(cid, p, true); onDone(); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
        }}>Enable</Button>
      </>}>
      <div className="plg-dialog">
        <div className="ui-small"><b>{p.name}</b> {p.version} by <b>{p.author}</b> · {KIND_LABEL[p.kind]}</div>
        <div className="ui-small"><span className="ui-muted">Package SHA-256</span> <span className="ui-mono plg-sha">{p.sha256}</span></div>
        <PermissionList perms={p.permissions} texts={p.permission_text} />
        <p className="ui-small ui-muted">{KIND_HINT[p.kind]} Each run is recorded with this hash. If the package changes later it will not run until it is enabled again.</p>
        <Checkbox checked={ok} onChange={setOk} label={ackText || 'I trust this plugin and accept the permissions shown.'} />
        {err && <p className="plg-error ui-small"><TriangleAlert size={14} aria-hidden="true" /> {err}</p>}
      </div>
    </Dialog>
  );
}

function InstallDialog({ cid, open, onClose, onInstalled }: { cid: string; open: boolean; onClose: () => void; onInstalled: (p: Plugin) => void }) {
  const [scope, setScope] = useState<Scope>('global');
  const [file, setFile] = useState<File | null>(null);
  const [path, setPath] = useState<string>('');
  const [insp, setInsp] = useState<Inspection | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [ok, setOk] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) { setFile(null); setPath(''); setInsp(null); setErr(null); setOk(false); } }, [open]);
  const desktop = !!bridge();
  const inspect = async (f: File | null, pth: string) => {
    setBusy(true); setErr(null); setInsp(null); setOk(false);
    try { setInsp(f ? await plgApi.inspectUpload(f) : await plgApi.inspectPath(pth)); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  const valid = !!insp && insp.errors.length === 0;
  const m = insp?.manifest;
  const perms = useMemo(() => (m?.permissions ?? []) as string[], [m]);
  return (
    <Dialog open={open} onClose={onClose} title="Install a plugin" size="lg"
      description="A plugin package is a .zip (or folder) with plugin.json and Python modules. Nothing runs during installation."
      footer={<>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!valid || !ok} loading={busy} onClick={async () => {
          setBusy(true); setErr(null);
          try { onInstalled(file ? await plgApi.installUpload(cid, scope, file, insp!.sha256) : await plgApi.installPath(cid, scope, path, insp!.sha256)); }
          catch (e) { setErr(errText(e)); } finally { setBusy(false); }
        }}>Install</Button>
      </>}>
      <div className="plg-dialog">
        <div className="plg-install-src">
          <input ref={input} type="file" accept=".zip" className="plg-hidden" aria-label="Plugin package (.zip)"
            onChange={(e) => { const f = e.target.files?.[0] ?? null; setFile(f); setPath(''); if (f) inspect(f, ''); }} />
          <Button variant="secondary" leadingIcon={<Upload size={15} />} onClick={() => input.current?.click()}>Choose .zip…</Button>
          {desktop && <Button variant="secondary" leadingIcon={<FolderOpen size={15} />} onClick={async () => {
            const d = await bridge()!.pick_folder('Plugin folder (with plugin.json)');
            if (d) { setPath(d); setFile(null); inspect(null, d); }
          }}>Choose folder…</Button>}
          <span className="ui-small ui-muted plg-ellipsis">{file?.name || path || 'No package chosen'}</span>
        </div>
        <div className="plg-field">
          <span className="plg-field__label ui-small">Install for</span>
          <PillSelect size="sm" label="Install for" value={scope} onChange={(v) => setScope(v as Scope)}
            options={[{ value: 'global', label: 'All cases on this computer (enable per case)' }, { value: 'case', label: 'This case only (stored in the case folder)' }]} />
        </div>
        {busy && !insp && <Skeleton lines={3} />}
        {err && <p className="plg-error ui-small"><TriangleAlert size={14} aria-hidden="true" /> {err}</p>}
        {insp && (
          <div className="plg-inspect">
            <div><b>{m?.name || '(no name)'}</b> {m?.version} by <b>{m?.author || '?'}</b> · {m?.kind ? KIND_LABEL[m.kind as Kind] : '?'} · API {m?.api_version}</div>
            {m?.description && <p className="ui-small">{m.description}</p>}
            <div className="ui-small"><span className="ui-muted">Package SHA-256</span> <span className="ui-mono plg-sha">{insp.sha256}</span> · {insp.files.length} file(s)</div>
            {insp.errors.length > 0 && <ul className="plg-errs">{insp.errors.map((e, i) => <li key={i} className="plg-error ui-small"><TriangleAlert size={13} aria-hidden="true" /> {e}</li>)}</ul>}
            {insp.warnings.length > 0 && <ul className="plg-errs">{insp.warnings.map((e, i) => <li key={i} className="ui-small ui-muted">{e}</li>)}</ul>}
            <div className="ui-small plg-field__label">Requested permissions</div>
            <PermissionList perms={perms} texts={insp.permission_text} />
            {valid && <Checkbox checked={ok} onChange={setOk} label="I have checked where this plugin comes from. I understand it is program code that will run on this computer when enabled." />}
          </div>
        )}
      </div>
    </Dialog>
  );
}
