// Route /cases/:caseId/windows — Windows forensic artifacts (analyser/features/windows_artifacts.py): system profile,
// USB devices, program execution (Prefetch/Amcache/UserAssist/BAM/SRUM), file & folder access (LNK/Jump Lists/
// ShellBags/MRU), event logs (curated + every record on demand), installed programs/autoruns, deleted files, network,
// persistence (tasks / WMI), remote access (AnyDesk / TeamViewer / RDP) and activity (Timeline / PowerShell / Defender).
import { Fragment, useMemo, useState, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, FileSearch, Monitor, Usb } from 'lucide-react';
import { Badge, Button, Card, Chip, EmptyState, IconButton, PillSelect, PillTabs, SearchField, Skeleton, SkeletonGroup, StatNumber } from '../../ui';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { CopyButton, Hint, PageHeader, fmtDate, tzSuffix, useTz } from '../extra/shared';
import { winApi, type Data, type FileAccessRow, type Program, type WinArtifact, type WinEvidence } from './api';
import '../extra/extra.css';
import './windows.css';

const TABS = [
  { id: 'overview', label: 'System profile' },
  { id: 'usb', label: 'USB devices' },
  { id: 'execution', label: 'Program execution' },
  { id: 'files', label: 'File/folder access' },
  { id: 'events', label: 'Event logs' },
  { id: 'programs', label: 'Installed & autoruns' },
  { id: 'deleted', label: 'Deleted files' },
  { id: 'network', label: 'Network' },
  { id: 'persistence', label: 'Persistence' },
  { id: 'remote', label: 'Remote access' },
  { id: 'activity', label: 'Activity & Defender' },
] as const;
type TabId = (typeof TABS)[number]['id'];
const FAMILY_TAB: Record<string, TabId> = { usb: 'usb', execution: 'execution', file_access: 'files', events: 'events', programs: 'programs', deleted: 'deleted', network: 'network', persistence: 'persistence', remote_access: 'remote', activity: 'activity' };
const FAMILY_LABEL: Record<string, string> = {
  usb: 'USB & mounts', execution: 'Program execution', file_access: 'File/folder access', events: 'Event log events',
  programs: 'Installed & autoruns', deleted: 'Deleted files', network: 'Network', system: 'System facts',
  persistence: 'Persistence', remote_access: 'Remote access', activity: 'Activity & Defender',
};
const EVENT_CATS: Record<string, string> = {
  logon: 'Logons', logon_failed: 'Failed logons', logoff: 'Logoffs', logon_explicit: 'Explicit credentials', account: 'Account changes',
  rdp: 'Remote Desktop', usb: 'USB / storage', start_stop: 'Start / stop', time_change: 'Time changes', log_cleared: 'Log cleared',
  service_install: 'Service installs', powershell: 'PowerShell', defender: 'Defender', wifi: 'Wi-Fi',
  task: 'Scheduled tasks', wmi: 'WMI', rdp_outgoing: 'Outgoing RDP', process: 'Process creation',
};
const PAGE = 200;
const s = (v: unknown) => (v == null ? '' : String(v));
const WELL_KNOWN: Record<string, string> = { 'S-1-5-18': 'SYSTEM', 'S-1-5-19': 'LOCAL SERVICE', 'S-1-5-20': 'NETWORK SERVICE' };
/** User names stay; long SIDs are shortened to their RID (full SID in the tooltip). */
const shortUser = (u: string) => WELL_KNOWN[u] ?? (/^S-1-5-21-/.test(u) ? `SID …-${u.split('-').pop()}` : u);

// ------------------------------------------------------------------------------------------------ helpers
function useOpen() {
  const cid = useCaseId();
  const nav = useNavigate();
  return (itemId: number) => nav(analyseHref(cid, { item: itemId }));
}
/** Open the source item + bookmark the artifact (every row). */
function RowActions({ itemId, artifactId, title }: { itemId: number; artifactId: number; title: string }) {
  const cid = useCaseId();
  const open = useOpen();
  return (
    <span className="win-actions" onClick={(e) => e.stopPropagation()}>
      <IconButton size="sm" variant="ghost" label="Open source item" icon={<FileSearch size={15} />} onClick={() => open(itemId)} />
      <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: artifactId }} defaultTitle={title} />
    </span>
  );
}
function Loading({ label }: { label: string }) {
  return (
    <Card>
      <SkeletonGroup label={label}>
        {Array.from({ length: 4 }, (_, i) => <div key={i} className="xa-skelrow"><Skeleton variant="rect" width={36} height={36} /><Skeleton lines={2} /></div>)}
      </SkeletonGroup>
    </Card>
  );
}
function Failed({ error, retry }: { error: unknown; retry: () => void }) {
  return <Card><EmptyState title="Could not load" description={(error as Error)?.message} actions={<Button size="sm" onClick={retry}>Retry</Button>} /></Card>;
}
function Derived({ children }: { children: ReactNode }) {
  return (
    <div className="win-derived" role="note">
      <Badge tone="lavender" variant="soft" size="sm">Derived</Badge>
      <span className="ui-small">{children}</span>
    </div>
  );
}
function When({ iso, basis, short }: { iso: string | null | undefined; basis?: string | null; short?: boolean }) {
  if (!iso) return <span className="ui-muted">—</span>;
  const t = <span className="ui-tnum">{fmtDate(iso, { seconds: !short })}</span>;
  return basis ? <Hint content={basis}>{t}</Hint> : t;
}
function Mono({ v, copy }: { v: unknown; copy?: string }) {
  const t = s(v);
  if (!t) return <span className="ui-muted">—</span>;
  return <span className="win-mono"><span className="ui-mono">{t}</span>{copy ? <CopyButton value={t} label={copy} /> : null}</span>;
}
function TableCard({ title, sub, actions, children }: { title: ReactNode; sub?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-table-card__head">
        <div><h3 className="ui-title">{title}</h3>{sub ? <div className="ui-small ui-muted">{sub}</div> : null}</div>
        {actions ? <div className="win-toolbar">{actions}</div> : null}
      </div>
      {children}
    </Card>
  );
}
function More({ shown, total, more, loading }: { shown: number; total: number; more?: () => void; loading?: boolean }) {
  return (
    <div className="win-more ui-small ui-muted">
      {fmtNum(shown)} of {fmtNum(total)}
      {more && shown < total ? <Button size="sm" variant="secondary" onClick={more} disabled={loading}>{loading ? 'Loading…' : 'Load more'}</Button> : null}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ page
export function WindowsArtifactsPage() {
  useTz();
  const cid = useCaseId();
  const [sp, setSp] = useSearchParams();
  const tab = (TABS.some((t) => t.id === sp.get('tab')) ? sp.get('tab') : 'overview') as TabId;
  const evParam = sp.get('ev');
  const ev = evParam ? Number(evParam) : undefined;
  const set = (k: string, v: string | undefined) => {
    const n = new URLSearchParams(sp);
    if (v) n.set(k, v); else n.delete(k);
    setSp(n, { replace: true });
  };
  const sum = useQuery({ queryKey: qk.sub(cid, 'windows', 'summary'), queryFn: ({ signal }) => winApi.summary(cid, undefined, signal) });
  const evs = sum.data?.evidences ?? [];
  const shown = ev ? evs.filter((e) => e.evidence_id === ev) : evs;
  const total = shown.reduce((n, e) => n + e.artifacts, 0);
  const names = [...new Set(shown.map((e) => e.profile.computer_name?.value).filter(Boolean))] as string[];

  return (
    <div className="xa-page win-page ui-scroll">
      <PageHeader
        eyebrow="Windows artifacts"
        title={names.length ? names.join(', ') : 'Windows'}
        subtitle={sum.data ? <>{fmtNum(total)} artifact records from {fmtNum(shown.reduce((n, e) => n + e.sources.length, 0))} files · registry, event logs, Prefetch, LNK, Jump Lists, SRUM, Recycle Bin, USN</> : 'Registry, event logs and file-system artifacts from disk images or exported folders'}
        actions={evs.length > 1 ? (
          <PillSelect label="Evidence" size="sm" value={evParam ?? ''} onChange={(v) => set('ev', v || undefined)}
            options={[{ value: '', label: `All evidence (${evs.length})` }, ...evs.map((e) => ({ value: String(e.evidence_id), label: `${e.label ?? `Evidence ${e.evidence_id}`}${e.profile.computer_name ? ` · ${e.profile.computer_name.value}` : ''}` }))]} />
        ) : undefined}
      />
      <div className="win-tabs">
        <PillTabs aria-label="Windows artifact views" items={TABS.map((t) => ({ id: t.id, label: t.label }))} value={tab} onChange={(id) => set('tab', id === 'overview' ? undefined : id)} size="sm" />
        <span className="ui-small ui-muted">Times in {tzSuffix()}</span>
      </div>
      {sum.isLoading ? <Loading label="Loading Windows artifacts" /> : sum.isError ? <Failed error={sum.error} retry={() => sum.refetch()} /> : !evs.length ? (
        <Card>
          <EmptyState icon={<Monitor size={22} />} title="No Windows artifacts in this case"
            description="Add a disk image or a folder exported from one (registry hives, *.evtx, Prefetch, LNK / Jump Lists, SRUDB.dat, $I files, $J). Files are recognised by content, so renamed exports work too." />
        </Card>
      ) : (
        <div className="win-body">
          {tab === 'overview' && shown.map((e) => <Overview key={e.evidence_id} ev={e} labels={sum.data!.type_labels} many={evs.length > 1} go={(t) => set('tab', t)} />)}
          {tab === 'usb' && <UsbTab ev={ev} />}
          {tab === 'execution' && <ExecutionTab ev={ev} />}
          {tab === 'files' && <FileAccessTab ev={ev} />}
          {tab === 'events' && <EventsTab ev={ev} evs={shown} />}
          {tab === 'programs' && <GenericTab ev={ev} family="programs" title="Installed programs and autorun entries" />}
          {tab === 'deleted' && <GenericTab ev={ev} family="deleted" title="Deleted files (Recycle Bin, USN journal)" />}
          {tab === 'network' && <GenericTab ev={ev} family="network" title="Network interfaces, Wi-Fi profiles and per-app network usage" />}
          {tab === 'persistence' && <GenericTab ev={ev} family="persistence" title="Persistence: autoruns, scheduled tasks (XML, .job, TaskCache), WMI event consumers (best effort)" />}
          {tab === 'remote' && <GenericTab ev={ev} family="remote_access" title="Remote access: AnyDesk, TeamViewer, RDP client (MRU, .rdp files, bitmap cache) — vendor log times marked when assumed UTC" />}
          {tab === 'activity' && <GenericTab ev={ev} family="activity" title="Windows Timeline, PowerShell console history and Microsoft Defender logs" />}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ overview
function Overview({ ev, labels, many, go }: { ev: WinEvidence; labels: Record<string, string>; many: boolean; go: (t: string) => void }) {
  const p = ev.profile;
  const os = p.os?.value ?? {};
  const tz = p.timezone?.value;
  const facts: [string, ReactNode, { item_id: number; artifact_id: number; title: string } | null][] = [
    ['Computer name', p.computer_name ? <Mono v={p.computer_name.value} copy="Copy computer name" /> : null, p.computer_name ? { ...p.computer_name, title: `Computer name ${p.computer_name.value}` } : null],
    ['Operating system', p.os ? <span>{[os.product_name, os.display_version].filter(Boolean).join(' ')}{os.build ? <span className="ui-muted"> · build {os.build}</span> : null}{os.product_name_note ? <Hint content={os.product_name_note}><Badge className="win-ml" tone="info" variant="soft" size="sm">Windows 11</Badge></Hint> : null}</span> : null, p.os ? { ...p.os, title: 'Operating system' } : null],
    ['Installed', p.install_date ? <When iso={p.install_date.value} /> : null, p.install_date ? { ...p.install_date, title: 'Windows install date' } : null],
    ['Registered owner', p.registered_owner ? <span>{p.registered_owner.value}{os.registered_organization ? <span className="ui-muted"> · {os.registered_organization}</span> : null}</span> : null, p.registered_owner ? { ...p.registered_owner, title: `Registered owner ${p.registered_owner.value}` } : null],
    ['Time zone', tz ? <span><b>{tz.key_name || tz.standard_name}</b> <span className="ui-muted">{tz.utc_offset} standard{tz.active_bias_minutes != null && tz.active_bias_minutes !== tz.bias_minutes ? ' · DST was active at last write' : ''}{tz.iana_guess ? ` · ${tz.iana_guess}` : ''}</span></span> : null, p.timezone ? { ...p.timezone, title: 'System time zone' } : null],
    ['Last clean shutdown', p.last_shutdown ? <When iso={p.last_shutdown.value} /> : null, p.last_shutdown ? { ...p.last_shutdown, title: 'Last shutdown' } : null],
    ['IP addresses', p.ip_addresses.length ? <span className="win-wrap">{p.ip_addresses.slice(0, 4).map((x) => <Chip key={x.artifact_id} size="sm" tone="neutral">{x.ip}{x.interface ? ` · ${x.interface}` : ''}</Chip>)}</span> : null, null],
  ];
  const fam = Object.entries(ev.families).filter(([k, n]) => n > 0 && k !== 'system');
  return (
    <div className="win-ev">
      {many ? <h2 className="ui-title win-ev__title">{ev.label ?? `Evidence ${ev.evidence_id}`}{ev.custodian ? <span className="ui-muted"> · {ev.custodian}</span> : null}</h2> : null}
      <div className="win-grid2">
        <Card title="System profile" subtitle={<>From SYSTEM / SOFTWARE / SAM hives · {fmtNum(ev.artifacts)} records{ev.first ? <> · {fmtDate(ev.first)} – {fmtDate(ev.last)}</> : null}</>} padding="sm">
          <dl className="win-kv">
            {facts.map(([k, v, src]) => (
              <div key={k} className="win-kv__row">
                <dt className="ui-small ui-muted">{k}</dt>
                <dd className="ui-small">{v ?? <span className="ui-muted">not recorded</span>}</dd>
                <dd className="win-kv__act">{src ? <RowActions itemId={src.item_id} artifactId={src.artifact_id} title={src.title} /> : null}</dd>
              </div>
            ))}
          </dl>
          {tz ? <p className="ui-small ui-muted win-note">Windows records some times in local time (Wi-Fi profiles, shell-item dates). Those are converted with this zone and labelled derived; everything else is UTC as recorded.</p> : null}
        </Card>
        <Card title="Artifact families" subtitle="Click a tile to open the view" padding="sm">
          <div className="win-tiles">
            {fam.map(([k, n]) => (
              <button key={k} type="button" className="win-tile" onClick={() => FAMILY_TAB[k] && go(FAMILY_TAB[k])}>
                <StatNumber value={fmtNum(n)} size="s" label={FAMILY_LABEL[k] ?? k} labelPosition="below" />
              </button>
            ))}
          </div>
          <details className="win-sources">
            <summary className="ui-small">{ev.sources.length} source files</summary>
            <ul>
              {ev.sources.map((x) => (
                <li key={x.item_id} className="ui-small"><Badge tone="neutral" variant="soft" size="sm">{x.hive_type ?? x.kind ?? 'file'}</Badge> <span className="ui-mono win-path">{x.vpath}</span> <span className="ui-muted">{fmtNum(x.artifacts)}</span></li>
              ))}
            </ul>
          </details>
          <div className="win-typecounts ui-small ui-muted">{Object.entries(ev.counts).sort((a, b) => b[1] - a[1]).map(([t, n]) => `${labels[t] ?? t} ${fmtNum(n)}`).join(' · ')}</div>
        </Card>
      </div>
      <TableCard title="User accounts" sub="SAM (local accounts) merged with SOFTWARE ProfileList by user name">
        {!p.users.length ? <p className="ui-small ui-muted win-pad">No user accounts recorded (SAM / SOFTWARE hive not present).</p> : (
          <div className="xa-tablewrap">
            <table className="xa-table win-table">
              <thead><tr><th>User</th><th>RID / SID</th><th className="is-num">Logons</th><th>Last logon</th><th>Password set</th><th>Created</th><th>Profile</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {p.users.map((u) => (
                  <tr key={u.username}>
                    <td><b>{u.username}</b>{u.full_name ? <span className="ui-muted"> · {u.full_name}</span> : null}{u.disabled ? <> <Badge tone="neutral" variant="soft" size="sm">Disabled</Badge></> : null}</td>
                    <td className="ui-small ui-mono">{u.rid ?? ''}{u.sid ? <Hint content={u.sid}><span className="ui-muted"> {u.sid.length > 22 ? `…${u.sid.slice(-12)}` : u.sid}</span></Hint> : null}</td>
                    <td className="is-num">{u.login_count ?? '—'}</td>
                    <td className="ui-small"><When iso={u.last_login} /></td>
                    <td className="ui-small"><When iso={u.password_last_set} /></td>
                    <td className="ui-small"><When iso={u.account_created} basis="SAM Names key last written" /></td>
                    <td className="ui-small ui-mono win-path">{u.profile_path ?? '—'}</td>
                    <td>{u.sources[0] ? <RowActions itemId={u.sources[0].item_id} artifactId={u.sources[0].artifact_id} title={`User account ${u.username}`} /> : null}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </TableCard>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ USB
function UsbTab({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const q = useQuery({ queryKey: qk.sub(cid, 'windows', 'usb', ev), queryFn: ({ signal }) => winApi.usb(cid, ev, signal) });
  if (q.isLoading) return <Loading label="Loading USB devices" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const devs = q.data.devices;
  return (
    <>
      <Derived>{q.data.basis}</Derived>
      <TableCard title="USB devices" sub={`${devs.length} devices · SYSTEM Enum\\USBSTOR + USB, MountedDevices, user MountPoints2, portable-device names, event logs`}>
        {!devs.length ? <p className="ui-small ui-muted win-pad">No USB devices recorded (SYSTEM hive not present or no devices).</p> : (
          <div className="xa-tablewrap">
            <table className="xa-table win-table">
              <thead><tr><th>Device</th><th>Serial</th><th>First connected</th><th>Last connected</th><th>Last removed</th><th>Drive</th><th>User</th><th className="is-num">Events</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {devs.map((d) => (
                  <tr key={`${d.evidence_id}:${d.serial}`}>
                    <td>
                      <div className="win-cell-title"><Usb size={14} /> <b>{d.name}</b></div>
                      <div className="ui-small ui-muted">{[d.vendor, d.product, d.revision ? `rev ${d.revision}` : '', d.vid ? `VID ${d.vid} PID ${d.pid}` : '', d.bus].filter(Boolean).join(' · ')}</div>
                    </td>
                    <td><Mono v={d.serial} copy="Copy serial" /></td>
                    <td className="ui-small"><When iso={d.first_connected} basis="Properties 0064 (first install) or install time" /></td>
                    <td className="ui-small"><When iso={d.last_connected} basis="Properties 0066 (last arrival) or key last written" /></td>
                    <td className="ui-small"><When iso={d.last_removal} basis="Properties 0067 (last removal)" /></td>
                    <td className="ui-small">{d.drive_letters.join(', ') || '—'}{d.volume_names.length ? <div className="ui-muted">{d.volume_names.join(', ')}</div> : null}</td>
                    <td className="ui-small">{d.users.length ? d.users.map((u) => <div key={u.artifact_id}>{u.user ?? '?'} <span className="ui-muted">{fmtDate(u.last_mounted ?? null)}</span></div>) : <span className="ui-muted">—</span>}</td>
                    <td className="is-num">{d.event_count || '—'}</td>
                    <td>{d.sources[0] ? <RowActions itemId={d.sources[0].item_id} artifactId={d.sources[0].artifact_id} title={`USB device ${d.name} (${d.serial})`} /> : null}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </TableCard>
    </>
  );
}

// ------------------------------------------------------------------------------------------------ program execution
function ExecutionTab({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [source, setSource] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const q = useQuery({ queryKey: qk.sub(cid, 'windows', 'execution', ev, query, source), queryFn: ({ signal }) => winApi.execution(cid, { q: query, source, evidence_id: ev }, signal) });
  const srcOpts = [{ value: '', label: 'All sources' }, ...['Prefetch', 'Amcache', 'UserAssist', 'BAM', 'SRUM', 'ShimCache'].map((x) => ({ value: x, label: `${x}${q.data ? ` · ${q.data.facets.source.find((f) => f.value === x)?.count ?? 0}` : ''}` }))];
  return (
    <>
      <Derived>{q.data?.basis ?? 'Executions grouped by file name across Prefetch, Amcache, UserAssist, BAM and SRUM.'} Amcache times are first-seen/inventory times, not proof of a run. ShimCache shows the file was present (from Windows 8 on, not proof of execution); its time is the file's last-modified time and is not used for first/last seen.</Derived>
      <TableCard title="Program execution" sub={q.data ? `${fmtNum(q.data.total)} programs` : undefined}
        actions={<>
          <SearchField size="sm" variant="soft" label="Filter programs" placeholder="Program, path or hash" value={text} onChange={setText} onSubmit={setQuery} />
          <PillSelect label="Source" size="sm" value={source} onChange={setSource} options={srcOpts} />
        </>}>
        {q.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : q.isError || !q.data ? <Failed error={q.error} retry={() => q.refetch()} /> : !q.data.programs.length ? <p className="ui-small ui-muted win-pad">No program-execution records match.</p> : (
          <div className="xa-tablewrap">
            <table className="xa-table win-table">
              <thead><tr><th aria-label="Expand" /><th>Program</th><th>Evidence of execution</th><th className="is-num">Runs</th><th>First seen</th><th>Last seen</th><th>SHA-1</th><th>User</th></tr></thead>
              <tbody>
                {q.data.programs.map((g) => <ProgramRow key={`${g.evidence_id}:${g.key}`} g={g} open={open === `${g.evidence_id}:${g.key}`} toggle={() => setOpen(open === `${g.evidence_id}:${g.key}` ? null : `${g.evidence_id}:${g.key}`)} />)}
              </tbody>
            </table>
          </div>
        )}
      </TableCard>
    </>
  );
}
function ProgramRow({ g, open, toggle }: { g: Program; open: boolean; toggle: () => void }) {
  return (
    <Fragment>
      <tr className="win-click" onClick={toggle} aria-expanded={open}>
        <td className="win-chev">{open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</td>
        <td className="win-progcell"><b>{g.name}</b>{g.paths[0] ? <div className="win-ellipsis"><Hint content={g.paths.join('\n')}><span className="ui-small ui-muted ui-mono">{g.paths[0]}</span></Hint></div> : null}</td>
        <td><span className="win-wrap">{g.sources.map((x) => <Badge key={x.source} size="sm" variant="soft" tone={x.source === 'Amcache' || x.source === 'SRUM' ? 'neutral' : 'success'}>{x.source}{x.count > 1 ? ` ${fmtNum(x.count)}` : ''}</Badge>)}</span></td>
        <td className="is-num">{g.run_count ?? '—'}</td>
        <td className="ui-small"><When iso={g.first} short /></td>
        <td className="ui-small"><When iso={g.last} short /></td>
        <td onClick={(e) => e.stopPropagation()}>{g.sha1 ? <span className="win-mono win-nowrap"><Hint content={g.sha1}><span className="ui-mono ui-small">{g.sha1.slice(0, 10)}…</span></Hint><CopyButton value={g.sha1} label="Copy SHA-1" /></span> : <span className="ui-muted">—</span>}</td>
        <td className="ui-small">{g.users.length ? <Hint content={g.users.join('\n')}><span>{g.users.slice(0, 2).map(shortUser).join(', ')}{g.users.length > 2 ? ` +${g.users.length - 2}` : ''}</span></Hint> : '—'}</td>
      </tr>
      {open ? g.artifacts.map((a) => (
        <tr key={a.artifact_id} className="win-subrow">
          <td />
          <td colSpan={2} className="ui-small"><Badge tone="neutral" variant="soft" size="sm">{a.source}</Badge> {a.title}</td>
          <td />
          <td colSpan={2} className="ui-small"><When iso={a.ts} basis={a.ts_basis} /></td>
          <td className="ui-small ui-muted">{a.item_name}</td>
          <td><RowActions itemId={a.item_id} artifactId={a.artifact_id} title={a.title} /></td>
        </tr>
      )) : null}
      {open && g.artifact_count > g.artifacts.length ? <tr className="win-subrow"><td /><td colSpan={7} className="ui-small ui-muted">{fmtNum(g.artifact_count - g.artifacts.length)} more records (SRUM hourly roll-ups are summarised) — see the Network tab or search.</td></tr> : null}
    </Fragment>
  );
}

// ------------------------------------------------------------------------------------------------ file / folder access
function FileAccessTab({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [source, setSource] = useState('');
  const params = { q: query, source, evidence_id: ev };
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'windows', 'files', params),
    queryFn: ({ pageParam, signal }) => winApi.fileAccess(cid, { ...params, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.rows.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => r.data?.pages.flatMap((p) => p.rows) ?? [], [r.data]);
  const first = r.data?.pages[0];
  return (
    <TableCard title="File and folder access" sub="LNK shortcuts, Jump Lists, ShellBags, RecentDocs / Open-Save / Run MRU, Explorer searches"
      actions={<>
        <SearchField size="sm" variant="soft" label="Filter paths" placeholder="Path, file or volume" value={text} onChange={setText} onSubmit={setQuery} />
        <PillTabs aria-label="Source" size="sm" variant="outline" value={source || 'all'} onChange={(v) => setSource(v === 'all' ? '' : v)}
          items={[{ id: 'all', label: 'All' }, ...(first?.facets.source ?? []).map((f) => ({ id: f.value, label: f.value, count: fmtNum(f.count) }))]} />
      </>}>
      {r.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : r.isError ? <Failed error={r.error} retry={() => r.refetch()} /> : !rows.length ? <p className="ui-small ui-muted win-pad">No file/folder access records match.</p> : (
        <>
          <div className="xa-tablewrap">
            <table className="xa-table win-table">
              <thead><tr><th>Time</th><th>Source</th><th>Path</th><th>User</th><th>Details</th><th aria-label="Actions" /></tr></thead>
              <tbody>{rows.map((x) => <FileRow key={x.artifact_id} x={x} />)}</tbody>
            </table>
          </div>
          <More shown={rows.length} total={first?.total ?? 0} more={r.hasNextPage ? () => r.fetchNextPage() : undefined} loading={r.isFetchingNextPage} />
        </>
      )}
    </TableCard>
  );
}
function FileRow({ x }: { x: FileAccessRow }) {
  const local = x.local_times ? Object.entries(x.local_times).map(([k, v]) => `${k.replace('_local', '')} ${v}`).join(', ') : '';
  return (
    <tr>
      <td className="ui-small"><When iso={x.ts} basis={x.ts_basis} /></td>
      <td><Badge tone={x.source === 'ShellBag' ? 'info' : x.source === 'MRU' ? 'neutral' : 'success'} variant="soft" size="sm">{x.source}{x.kind && x.source === 'MRU' ? ` · ${x.kind}` : ''}</Badge></td>
      <td className="win-pathcell"><span className="ui-mono ui-small win-path">{x.path || '—'}</span></td>
      <td className="ui-small">{x.user ?? '—'}</td>
      <td className="ui-small ui-muted">{x.detail}{local ? <div>shell item times (local, as recorded): {local}</div> : null}</td>
      <td><RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} /></td>
    </tr>
  );
}

// ------------------------------------------------------------------------------------------------ event logs
function EventsTab({ ev, evs }: { ev?: number; evs: WinEvidence[] }) {
  const logs = evs.flatMap((e) => e.sources.filter((x) => x.kind === 'evtx'));
  const [mode, setMode] = useState<'curated' | 'all'>('curated');
  const [logId, setLogId] = useState<string>('');
  return (
    <>
      <div className="win-toolbar">
        <PillTabs aria-label="Event view" size="sm" value={mode} onChange={(v) => setMode(v as 'curated' | 'all')}
          items={[{ id: 'curated', label: 'High-value events' }, { id: 'all', label: 'All events of a log', disabled: !logs.length }]} />
        {mode === 'all' ? (
          <PillSelect label="Event log" size="sm" value={logId || String(logs[0]?.item_id ?? '')} onChange={setLogId}
            options={logs.map((l) => ({ value: String(l.item_id), label: `${l.name}` }))} />
        ) : null}
      </div>
      {mode === 'curated' ? <CuratedEvents ev={ev} /> : logs.length ? <AllEvents itemId={Number(logId || logs[0].item_id)} /> : null}
    </>
  );
}
function CuratedEvents({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [cat, setCat] = useState('');
  const [eid, setEid] = useState('');
  const params = { q: query, category: cat, event_id: eid ? Number(eid) : undefined, evidence_id: ev };
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'windows', 'events', params),
    queryFn: ({ pageParam, signal }) => winApi.events(cid, { ...params, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.rows.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => r.data?.pages.flatMap((p) => p.rows) ?? [], [r.data]);
  const f = r.data?.pages[0]?.facets;
  return (
    <TableCard title="High-value events" sub="Logons, account changes, RDP, USB, start/stop, time changes, log clearing, services, PowerShell, Defender, Wi-Fi"
      actions={<>
        <SearchField size="sm" variant="soft" label="Filter events" placeholder="User, IP, service…" value={text} onChange={setText} onSubmit={setQuery} />
        <PillSelect label="Category" size="sm" value={cat} onChange={setCat} options={[{ value: '', label: 'All categories' }, ...(f?.category ?? []).map((x) => ({ value: x.value, label: `${EVENT_CATS[x.value] ?? x.value} · ${fmtNum(x.count)}` }))]} />
        <PillSelect label="Event ID" size="sm" value={eid} onChange={setEid} options={[{ value: '', label: 'All IDs' }, ...(f?.event_id ?? []).map((x) => ({ value: String(x.value), label: `${x.value} · ${fmtNum(x.count)}` }))]} />
      </>}>
      {r.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : r.isError ? <Failed error={r.error} retry={() => r.refetch()} /> : !rows.length ? <p className="ui-small ui-muted win-pad">No curated events match.</p> : (
        <>
          <div className="xa-tablewrap">
            <table className="xa-table win-table">
              <thead><tr><th>Time</th><th className="is-num">ID</th><th>Event</th><th>Category</th><th>Log · computer</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {rows.map((x) => (
                  <tr key={x.artifact_id}>
                    <td className="ui-small"><When iso={x.ts} /></td>
                    <td className="is-num ui-mono">{s(x.data.event_id)}</td>
                    <td className="ui-small">{x.title}{x.data.recovered ? <> <Badge tone="warn" variant="soft" size="sm">Recovered</Badge></> : null}</td>
                    <td><Chip size="sm" tone={x.data.category === 'logon_failed' || x.data.category === 'log_cleared' || x.data.category === 'defender' ? 'orange' : 'neutral'}>{EVENT_CATS[s(x.data.category)] ?? s(x.data.category)}</Chip></td>
                    <td className="ui-small ui-muted">{s(x.data.channel)}{x.data.computer ? ` · ${s(x.data.computer)}` : ''}</td>
                    <td><RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <More shown={rows.length} total={r.data?.pages[0]?.total ?? 0} more={r.hasNextPage ? () => r.fetchNextPage() : undefined} loading={r.isFetchingNextPage} />
        </>
      )}
    </TableCard>
  );
}
function AllEvents({ itemId }: { itemId: number }) {
  const cid = useCaseId();
  const open = useOpen();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [eid, setEid] = useState('');
  const [prov, setProv] = useState('');
  const [lvl, setLvl] = useState('');
  const params = { q: query, event_id: eid ? Number(eid) : undefined, provider: prov, level: lvl };
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'windows', 'evtx', itemId, params),
    queryFn: ({ pageParam, signal }) => winApi.evtx(cid, itemId, { ...params, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.rows.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => r.data?.pages.flatMap((p) => p.rows) ?? [], [r.data]);
  const first = r.data?.pages[0];
  return (
    <TableCard title={first ? `${first.channel ?? 'Event log'}${first.computer ? ` · ${first.computer}` : ''}` : 'Event log'}
      sub={first ? `${fmtNum(first.total_records)} records · ${first.basis}` : undefined}
      actions={<>
        <SearchField size="sm" variant="soft" label="Filter records" placeholder="Text in event data" value={text} onChange={setText} onSubmit={setQuery} />
        <PillSelect label="Event ID" size="sm" value={eid} onChange={setEid} options={[{ value: '', label: 'All IDs' }, ...(first?.facets.event_id ?? []).map((x) => ({ value: String(x.value), label: `${x.value} · ${fmtNum(x.count)}` }))]} />
        <PillSelect label="Provider" size="sm" value={prov} onChange={setProv} options={[{ value: '', label: 'All providers' }, ...(first?.facets.provider ?? []).map((x) => ({ value: x.value, label: `${x.value} · ${fmtNum(x.count)}` }))]} />
        <PillSelect label="Level" size="sm" value={lvl} onChange={setLvl} options={[{ value: '', label: 'All levels' }, ...(first?.facets.level ?? []).map((x) => ({ value: x.value, label: `${x.value} · ${fmtNum(x.count)}` }))]} />
        <IconButton size="sm" variant="ghost" label="Open event log item" icon={<FileSearch size={15} />} onClick={() => open(itemId)} />
      </>}>
      {r.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : r.isError ? <Failed error={r.error} retry={() => r.refetch()} /> : !rows.length ? <p className="ui-small ui-muted win-pad">No records match.</p> : (
        <>
          <div className="xa-tablewrap">
            <table className="xa-table win-table">
              <thead><tr><th>Time</th><th className="is-num">Record</th><th className="is-num">ID</th><th>Provider</th><th>Level</th><th>Event data</th></tr></thead>
              <tbody>
                {rows.map((x) => (
                  <tr key={`${x.record_id}:${x.recovered}`}>
                    <td className="ui-small"><When iso={x.ts} /></td>
                    <td className="is-num ui-small ui-muted">{x.record_id}</td>
                    <td className="is-num ui-mono">{x.event_id}</td>
                    <td className="ui-small">{x.provider}</td>
                    <td className="ui-small">{x.level_name}{x.recovered ? <> <Badge tone="warn" variant="soft" size="sm">Recovered</Badge></> : null}</td>
                    <td className="ui-small win-strings">{x.strings.filter((t) => t && t !== '-').join(' · ')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <More shown={rows.length} total={first?.total ?? 0} more={r.hasNextPage ? () => r.fetchNextPage() : undefined} loading={r.isFetchingNextPage} />
        </>
      )}
    </TableCard>
  );
}

// ------------------------------------------------------------------------------------------------ generic family table
const DETAIL_KEYS: Record<string, string[]> = {
  'win.program.installed': ['version', 'publisher', 'install_location'],
  'win.autorun': ['command', 'run_key'],
  'win.recycle': ['original_path', 'size', 'content_file'],
  'win.usn': ['file_name', 'action', 'old_name', 'mft_entry'],
  'win.network.interface': ['ip_address', 'gateway', 'dhcp_server', 'domain'],
  'win.network.profile': ['profile_name', 'network_type', 'gateway_mac', 'first_connected', 'last_connected', 'first_connected_local', 'last_connected_local'],
  'win.srum.network': ['app', 'bytes_sent', 'bytes_received', 'user_sid'],
};
function details(x: WinArtifact): string {
  const d = x.data as Data;
  return (DETAIL_KEYS[x.type] ?? []).filter((k) => d[k] != null && d[k] !== '').map((k) => `${k.replace(/_/g, ' ')}: ${s(d[k])}`).join(' · ');
}
function GenericTab({ ev, family, title }: { ev?: number; family: string; title: string }) {
  const cid = useCaseId();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [type, setType] = useState('');
  const params = { family, type, q: query, evidence_id: ev, sort: '-ts' };
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'windows', 'artifacts', params),
    queryFn: ({ pageParam, signal }) => winApi.artifacts(cid, { ...params, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.rows.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => r.data?.pages.flatMap((p) => p.rows) ?? [], [r.data]);
  const first = r.data?.pages[0];
  return (
    <TableCard title={title}
      actions={<>
        <SearchField size="sm" variant="soft" label="Filter records" placeholder="Filter" value={text} onChange={setText} onSubmit={setQuery} />
        <PillTabs aria-label="Record type" size="sm" variant="outline" value={type || 'all'} onChange={(v) => setType(v === 'all' ? '' : v)}
          items={[{ id: 'all', label: 'All' }, ...(first?.facets.type ?? []).map((f) => ({ id: f.value, label: f.label ?? f.value, count: fmtNum(f.count) }))]} />
      </>}>
      {r.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : r.isError ? <Failed error={r.error} retry={() => r.refetch()} /> : !rows.length ? <p className="ui-small ui-muted win-pad">No records.</p> : (
        <>
          <div className="xa-tablewrap">
            <table className="xa-table win-table">
              <thead><tr><th>Time</th><th>Record</th><th>Details</th><th>Source file</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {rows.map((x) => (
                  <tr key={x.artifact_id}>
                    <td className="ui-small"><When iso={x.ts} basis={s(x.data.ts_basis) || s(x.data.time_conversion) || undefined} /></td>
                    <td className="ui-small">{x.title}{x.data.time_conversion ? <> <Badge tone="lavender" variant="soft" size="sm">Derived time</Badge></> : null}</td>
                    <td className="ui-small ui-muted win-strings">{details(x)}</td>
                    <td className="ui-small ui-muted">{x.item_name}{x.user ? ` · ${x.user}` : ''}</td>
                    <td><RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <More shown={rows.length} total={first?.total ?? 0} more={r.hasNextPage ? () => r.fetchNextPage() : undefined} loading={r.isFetchingNextPage} />
        </>
      )}
    </TableCard>
  );
}
