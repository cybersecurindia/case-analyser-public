// Route /cases/:caseId/devices — Devices & apps (analyser/features/devices.py): one card per mobile device (model, OS,
// identifiers, extraction provenance), then for the selected device (or all): apps decoded from the extraction with
// record counts and recovered records (-> Artifacts filtered to the app), installed apps, app usage over time and
// financial transactions (UPI / bank SMS) with totals per counterparty and CSV export.
import { useMemo, useState, type ReactNode } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { AppWindow, ArrowDownLeft, ArrowUpRight, Download, FileSearch, MessageSquareText, RotateCcw, Smartphone, Wallet } from 'lucide-react';
import { Badge, Button, Card, EmptyState, IconButton, PillSelect, PillTabs, SearchField, Skeleton, SkeletonGroup, StatNumber } from '../../ui';
import { BarList, Columns, StackBar } from '../../components/charts';
import { qk, useCaseDetail, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtDay, fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { CopyButton, Hint, PageHeader, fmtDate, saveApiFile, stampedName, tzSuffix, useNotify, useTz } from '../extra/shared';
import { devApi, type AppRow, type Device, type FinanceQuery, type Txn } from './api';
import '../extra/extra.css';
import '../phone/phone.css';
import './devices.css';

const TABS = [
  { id: 'apps', label: 'Apps', count: 'apps' },
  { id: 'installed', label: 'Installed apps', count: 'installed' },
  { id: 'usage', label: 'Usage', count: 'usage' },
  { id: 'finance', label: 'Financial transactions', count: 'finance' },
] as const;
type TabId = (typeof TABS)[number]['id'];
const PAGE = 60;
const EMPTY_HINT = 'Add a mobile extraction: CLBX, UFDR, iTunes backup, ADB backup, or a full-file-system zip/tar.';
const TYPE_LABEL: Record<string, string> = {
  'chat.message': 'Messages', call: 'Calls', 'phone.call': 'Calls', contact: 'Contacts', 'media.gps': 'Locations',
  'web.visit': 'Web history', 'web.search': 'Searches', 'web.bookmark': 'Bookmarks', 'web.download': 'Downloads',
  'account.info': 'Accounts', 'account.login': 'Logins', 'account.device': 'Devices', 'calendar.event': 'Calendar',
  note: 'Notes', 'app.installed': 'Package list', 'phone.app': 'Cellebrite app list', 'app.usage': 'App usage', 'device.state': 'Device state',
  'finance.transaction': 'Transactions', 'social.group': 'Groups', 'media.file': 'Media', 'db.table': 'Tables',
};
const typeLabel = (t: string) => TYPE_LABEL[t] ?? t;
const platformLabel = (p: string | null | undefined) => (p === 'android' ? 'Android' : p === 'ios' ? 'iOS' : p || 'Unknown');
const s = (v: unknown) => (v == null ? '' : Array.isArray(v) ? v.join(', ') : typeof v === 'object' ? JSON.stringify(v) : String(v));
const artifactsHref = (cid: string, prefix: string, type?: string) =>
  `/cases/${encodeURIComponent(cid)}/artifacts?${new URLSearchParams({ locator: prefix, ...(type ? { type } : {}) }).toString()}`;

export function fmtMoney(v: number | null | undefined, currency = 'INR'): string {
  if (v == null || Number.isNaN(v)) return '—';
  try { return new Intl.NumberFormat('en-IN', { style: 'currency', currency: currency || 'INR', maximumFractionDigits: 2 }).format(v); } catch { return `${currency} ${v.toFixed(2)}`; }
}
function fmtDur(sec: number): string {
  if (!sec) return '—';
  if (sec < 90) return `${Math.round(sec)} s`;
  if (sec < 5400) return `${Math.round(sec / 60)} min`;
  return `${(sec / 3600).toFixed(1)} h`;
}

// ------------------------------------------------------------------------------------------------ helpers
function When({ iso }: { iso: string | null | undefined }) {
  if (!iso) return <span className="ui-muted">—</span>;
  return <span className="ui-tnum">{fmtDate(iso, { seconds: true })}</span>;
}
function Loading({ label }: { label: string }) {
  return <Card><SkeletonGroup label={label}>{Array.from({ length: 4 }, (_, i) => <div key={i} className="xa-skelrow"><Skeleton variant="rect" width={36} height={36} /><Skeleton lines={2} /></div>)}</SkeletonGroup></Card>;
}
function Failed({ error, retry }: { error: unknown; retry: () => void }) {
  return <Card><EmptyState title="Could not load" description={(error as Error)?.message} actions={<Button size="sm" onClick={retry}>Retry</Button>} /></Card>;
}
function Derived({ children }: { children: ReactNode }) {
  return <div className="ph-derived" role="note"><Badge tone="lavender" variant="soft" size="sm">Derived</Badge><span className="ui-small">{children}</span></div>;
}
function TableCard({ title, sub, actions, children }: { title: ReactNode; sub?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <Card padding="none" className="ph-card">
      <div className="ph-card__head">
        <div><h3 className="ui-title">{title}</h3>{sub ? <div className="ui-small ui-muted">{sub}</div> : null}</div>
        {actions ? <div className="ph-toolbar">{actions}</div> : null}
      </div>
      {children}
    </Card>
  );
}
function Pager({ page, total, size, set, unit = 'records' }: { page: number; total: number; size: number; set: (p: number) => void; unit?: string }) {
  const pages = Math.max(1, Math.ceil(total / size));
  if (pages <= 1) return <div className="ph-more ui-small ui-muted">{fmtNum(total)} {unit}</div>;
  return (
    <div className="ph-more ui-small ui-muted">
      {fmtNum((page - 1) * size + 1)}–{fmtNum(Math.min(total, page * size))} of {fmtNum(total)} {unit}
      <span className="ph-toolbar">
        <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => set(page - 1)}>Previous</Button>
        <Button size="sm" variant="secondary" disabled={page >= pages} onClick={() => set(page + 1)}>Next</Button>
      </span>
    </div>
  );
}
function EmptyTab({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return <Card><EmptyState icon={icon} title={title} description={children} /></Card>;
}

// ------------------------------------------------------------------------------------------------ page
export function DevicesPage() {
  useTz();
  const cid = useCaseId();
  const [sp, setSp] = useSearchParams();
  const tab = (TABS.some((t) => t.id === sp.get('tab')) ? sp.get('tab') : 'apps') as TabId;
  const set = (k: string, v: string | undefined) => {
    const n = new URLSearchParams(sp);
    if (v) n.set(k, v); else n.delete(k);
    setSp(n, { replace: true });
  };
  const q = useQuery({ queryKey: qk.sub(cid, 'devices', 'summary'), queryFn: ({ signal }) => devApi.summary(cid, signal) });
  const devs = q.data?.devices ?? [];
  const dev = devs.find((d) => d.key === sp.get('device'));
  const counts = dev?.counts ?? q.data?.totals;
  const ev = dev?.evidence_id;
  const names = useMemo(() => Object.fromEntries(devs.map((d) => [d.evidence_id, [d.make, d.model].filter(Boolean).join(' ') || d.title])) as Record<number, string>, [devs]);

  return (
    <div className="xa-page ph-page dv-page ui-scroll">
      <PageHeader
        eyebrow="Mobile extractions"
        title="Devices & apps"
        subtitle={devs.length ? <>{devs.length} device{devs.length === 1 ? '' : 's'} · {fmtNum(q.data!.totals.records)} decoded app records · {fmtNum(q.data!.totals.recovered)} recovered</> : 'Phones and tablets found in the case, the apps decoded from them, usage and payments'}
        actions={devs.length > 1 ? (
          <PillSelect label="Device" size="sm" value={dev?.key ?? ''} onChange={(v) => set('device', v || undefined)}
            options={[{ value: '', label: 'All devices' }, ...devs.map((d) => ({ value: d.key, label: deviceName(d) }))]} />
        ) : undefined}
      />
      {q.isLoading ? <Loading label="Loading devices" /> : q.isError ? <Failed error={q.error} retry={() => q.refetch()} /> : !devs.length ? (
        <Card>
          <EmptyState icon={<Smartphone size={22} />} title="No mobile extractions in this case"
            description={<>{EMPTY_HINT} Device details, the apps decoded from it (with records recovered from WAL, journals and free pages), installed apps, app usage and UPI / bank transactions then appear here.</>} />
        </Card>
      ) : (
        <>
          <div className="dv-devices" role="list" aria-label="Devices">
            {devs.map((d) => <DeviceCard key={d.key} d={d} selected={dev?.key === d.key} pick={() => set('device', dev?.key === d.key ? undefined : d.key)} />)}
          </div>
          <div className="ph-tabs">
            <PillTabs aria-label="Device views" size="sm" value={tab} onChange={(id) => set('tab', id === 'apps' ? undefined : id)}
              items={TABS.map((t) => ({ id: t.id, label: counts?.[t.count] ? `${t.label} · ${fmtNum(counts[t.count])}` : t.label }))} />
            <span className="ui-small ui-muted">{dev ? <>Showing {deviceName(dev)} · </> : <>All devices · </>}times in {tzSuffix()}</span>
          </div>
          {tab === 'apps' && <AppsTab key={`a${ev}`} ev={ev} names={names} />}
          {tab === 'installed' && <InstalledTab key={`i${ev}`} ev={ev} names={names} />}
          {tab === 'usage' && <UsageTab key={`u${ev}`} ev={ev} />}
          {tab === 'finance' && <FinanceTab key={`f${ev}`} ev={ev} />}
        </>
      )}
    </div>
  );
}

function deviceName(d: Device): string {
  const n = [d.make, d.model].filter(Boolean).join(' ') || d.device_name || d.title;
  return `${n}${d.evidence_label ? ` (${d.evidence_label})` : ''}`;
}

// ------------------------------------------------------------------------------------------------ device card
function DeviceCard({ d, selected, pick }: { d: Device; selected: boolean; pick: () => void }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const ids: [string, ReactNode][] = [];
  const mono = (label: string, vs: (string | null | undefined)[]) => {
    const xs = vs.filter(Boolean) as string[];
    if (xs.length) ids.push([label, <span className="ph-wrap">{xs.map((v) => <span key={v} className="ph-mono"><span className="ui-mono">{v}</span><CopyButton value={v} label={`Copy ${label}`} /></span>)}</span>]);
  };
  if (d.os || d.os_version) ids.push(['OS', [d.os, d.os_version].filter(Boolean).join(' ')]);
  mono('IMEI', d.imei);
  mono('Serial', [d.serial]);
  mono('Phone number', d.phone_numbers);
  if (d.owner) ids.push(['Owner / account', s(d.owner)]);
  const prov: [string, ReactNode][] = [];
  if (d.extraction_type) prov.push(['Extraction', d.extraction_type]);
  if (d.tool || d.tool_version) prov.push(['Tool', [d.tool, d.tool_version].filter(Boolean).join(' ')]);
  if (d.container && d.container !== d.tool) prov.push(['Container', d.container]);
  if (d.extraction_start) prov.push(['Acquired', <><When iso={d.extraction_start} />{d.extraction_end ? <> – <When iso={d.extraction_end} /></> : null}</>]);
  if (d.examiner) prov.push(['Examiner', d.examiner]);
  prov.push(['Evidence', d.evidence_label ?? `#${d.evidence_id}`]);
  const c = d.counts;
  return (
    <Card padding="sm" className={`dv-device${selected ? ' is-selected' : ''}`} role="listitem" aria-current={selected || undefined} data-testid="device-card">
      <button type="button" className="dv-device__head" onClick={pick} aria-pressed={selected} title={selected ? 'Show all devices' : 'Show only this device'}>
        <span className="dv-device__icon" aria-hidden><Smartphone size={20} /></span>
        <span className="dv-device__titles">
          <b className="dv-device__name">{[d.make, d.model].filter(Boolean).join(' ') || d.device_name || d.title}</b>
          <span className="ui-small ui-muted">{d.source === 'phone.device' ? 'From a Cellebrite extraction report' : d.source === 'device.info' ? 'From the extraction container' : 'No device record in the evidence'}</span>
        </span>
        {d.derived ? <Badge size="sm" variant="soft" tone="lavender">Derived</Badge> : <Badge size="sm" variant="soft" tone="neutral">{platformLabel(d.platform)}</Badge>}
      </button>
      {ids.length ? <dl className="ph-kv dv-kv">{ids.map(([k, v]) => <div key={k} className="ph-kv__row"><dt className="ui-small ui-muted">{k}</dt><dd className="ui-small">{v}</dd></div>)}</dl> : null}
      <div className="dv-prov">
        <div className="ui-micro ui-muted">Extraction provenance</div>
        <dl className="ph-kv dv-kv">{prov.map(([k, v]) => <div key={k} className="ph-kv__row"><dt className="ui-small ui-muted">{k}</dt><dd className="ui-small">{v}</dd></div>)}</dl>
        {d.derived ? <Derived>{d.derived_note}</Derived> : d.item_id != null ? (
          <div className="dv-prov__src ui-small">
            <Hint content={d.vpath ?? ''}><span className="ui-muted ph-ellipsis dv-src">{d.item_name}</span></Hint>
            <span className="ph-actions">
              <IconButton size="sm" variant="ghost" label="Open device record source" icon={<FileSearch size={15} />} onClick={() => nav(analyseHref(cid, { item: d.item_id! }))} />
              {d.artifact_id != null ? <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: d.artifact_id }} defaultTitle={d.title} /> : null}
            </span>
          </div>
        ) : null}
      </div>
      {d.source === 'phone.device' ? (
        <Link className="ph-link ui-small" to={`/cases/${encodeURIComponent(cid)}/phone`}>Messages, calls and other report records: Phone extractions <ArrowUpRight size={13} /></Link>
      ) : null}
      <div className="dv-device__stats">
        <StatNumber value={fmtNum(c.apps)} size="s" label="apps" labelPosition="below" />
        <StatNumber value={fmtNum(c.records)} size="s" label="records" labelPosition="below" />
        <StatNumber value={fmtNum(c.recovered)} size="s" label="recovered" labelPosition="below" />
        <StatNumber value={fmtNum(c.finance)} size="s" label="transactions" labelPosition="below" />
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ apps
const SORTS = [
  { value: 'records', label: 'Most records' }, { value: 'name', label: 'Name' },
  { value: 'last', label: 'Latest activity' }, { value: 'recovered', label: 'Most recovered' },
];
function AppsTab({ ev, names }: { ev?: number; names: Record<number, string> }) {
  const cid = useCaseId();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState('records');
  const [page, setPage] = useState(1);
  const params = { evidence_id: ev, q: query, sort, page, page_size: PAGE };
  const q = useQuery({ queryKey: qk.sub(cid, 'devices', 'apps', params), queryFn: ({ signal }) => devApi.apps(cid, params, signal), placeholderData: (p) => p });
  if (q.isLoading) return <Loading label="Loading apps" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const d = q.data;
  if (!d.total && !query) {
    return <EmptyTab icon={<AppWindow size={22} />} title="No app records decoded for this device">
      App decoders read the databases and files inside a full-file-system extraction. {EMPTY_HINT} A logical or UFDR report lists its records on the Phone extractions page.
    </EmptyTab>;
  }
  return (
    <TableCard title="Apps" sub={<>{fmtNum(d.total)} app{d.total === 1 ? '' : 's'} with decoded records · {fmtNum(d.records)} records · {fmtNum(d.recovered)} recovered from WAL / journal / free pages</>}
      actions={<>
        <SearchField size="sm" variant="soft" label="Filter apps" placeholder="Filter apps" value={text} onChange={setText} onSubmit={(v) => { setQuery(v); setPage(1); }} />
        <PillSelect label="Sort apps" size="sm" value={sort} onChange={(v) => { setSort(v); setPage(1); }} options={SORTS} />
      </>}>
      {!d.items.length ? <p className="ui-small ui-muted ph-pad">No apps match.</p> : (
        <div className="dv-apps" role="list" aria-label="Apps">
          {d.items.map((a) => <AppTile key={a.key} a={a} device={ev == null ? names[a.evidence_id] : undefined} />)}
        </div>
      )}
      <Pager page={page} total={d.total} size={PAGE} set={setPage} unit="apps" />
    </TableCard>
  );
}
function AppTile({ a, device }: { a: AppRow; device?: string }) {
  const cid = useCaseId();
  const types = Object.entries(a.by_type).sort((x, y) => y[1] - x[1]);
  const rec = Object.entries(a.recovered_by);
  return (
    <article className="dv-app" role="listitem" data-testid="app-tile" data-app={a.app}>
      <div className="dv-app__head">
        <span className="dv-app__avatar" aria-hidden>{a.app.slice(0, 1).toUpperCase()}</span>
        <span className="dv-app__titles">
          <b className="dv-app__name">{a.app}</b>
          <span className="ui-small ui-muted ui-mono dv-app__id">{a.app_id ?? a.locator_prefix}</span>
        </span>
        <Badge size="sm" variant="soft" tone="neutral">{platformLabel(a.platform)}</Badge>
      </div>
      {device ? <div className="ui-small ui-muted dv-app__dev"><Smartphone size={12} /> {device}</div> : null}
      <div className="dv-app__nums">
        <StatNumber value={fmtNum(a.records)} size="s" label={a.records === 1 ? 'record' : 'records'} labelPosition="right" />
        {a.recovered ? (
          <Hint content={`Recovered from deleted space: ${rec.map(([k, n]) => `${k} ${n}`).join(' · ')}`}>
            <span><Badge size="sm" variant="soft" tone="warn"><RotateCcw size={11} /> {fmtNum(a.recovered)} recovered</Badge></span>
          </Hint>
        ) : null}
      </div>
      <div className="dv-app__types">
        {types.slice(0, 6).map(([t, n]) => (
          <Link key={t} className="dv-chip ui-small" to={artifactsHref(cid, a.locator_prefix, t)} title={`Open ${typeLabel(t)} of ${a.app} in Artifacts`}>
            {typeLabel(t)} <b className="ui-tnum">{fmtNum(n)}</b>
          </Link>
        ))}
        {types.length > 6 ? <span className="ui-small ui-muted">+{types.length - 6} more</span> : null}
      </div>
      <div className="dv-app__foot ui-small">
        <span className="ui-muted ui-tnum">{a.first ? <Hint content={`${fmtDate(a.first, { seconds: true })} – ${fmtDate(a.last ?? a.first, { seconds: true })}`}><span>{fmtDay(a.first)} – {fmtDay(a.last ?? a.first)}</span></Hint> : 'no timestamps'}</span>
        <Link className="ph-link" to={artifactsHref(cid, a.locator_prefix)} data-testid="open-app-artifacts">Open artifacts <ArrowUpRight size={13} /></Link>
      </div>
    </article>
  );
}

// ------------------------------------------------------------------------------------------------ installed apps
function InstalledTab({ ev, names }: { ev?: number; names: Record<number, string> }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const params = { evidence_id: ev, q: query, page, page_size: 100 };
  const q = useQuery({ queryKey: qk.sub(cid, 'devices', 'installed', params), queryFn: ({ signal }) => devApi.installed(cid, params, signal), placeholderData: (p) => p });
  if (q.isLoading) return <Loading label="Loading installed apps" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const d = q.data;
  if (!d.total && !query) {
    return <EmptyTab icon={<AppWindow size={22} />} title="No installed-app list found">
      The installed-app list comes from Android packages.xml / package databases, iOS applicationState.db or a Cellebrite report. {EMPTY_HINT}
    </EmptyTab>;
  }
  return (
    <TableCard title="Installed apps" sub={`${fmtNum(d.total)} app${d.total === 1 ? '' : 's'} listed by the device's package manager`}
      actions={<SearchField size="sm" variant="soft" label="Filter installed apps" placeholder="Name or package" value={text} onChange={setText} onSubmit={(v) => { setQuery(v); setPage(1); }} />}>
      {!d.items.length ? <p className="ui-small ui-muted ph-pad">No apps match.</p> : (
        <div className="xa-tablewrap">
          <table className="xa-table ph-table">
            <thead><tr><th>App</th>{ev == null ? <th>Device</th> : null}<th>Package / bundle id</th><th>Version</th><th>Installed</th><th>Last used</th><th>Status</th><th>Source</th><th aria-label="Actions" /></tr></thead>
            <tbody>
              {d.items.map((r) => (
                <tr key={`${r.evidence_id}|${r.app_id}`}>
                  <td className="ui-small"><b>{r.name || r.app_id}</b></td>
                  {ev == null ? <td className="ui-small">{names[r.evidence_id] ?? `Evidence #${r.evidence_id}`}</td> : null}
                  <td className="ui-small"><span className="ph-mono"><span className="ui-mono">{r.app_id}</span><CopyButton value={r.app_id} label="Copy package id" /></span></td>
                  <td className="ui-small">{r.version || <span className="ui-muted">—</span>}</td>
                  <td className="ui-small"><When iso={r.first} /></td>
                  <td className="ui-small"><When iso={r.last_used} /></td>
                  <td className="ui-small">{r.removed ? <Badge size="sm" variant="soft" tone="warn">Uninstalled</Badge> : <Badge size="sm" variant="soft" tone="neutral">Installed</Badge>}</td>
                  <td className="ui-small ui-muted">{r.types.map(typeLabel).join(', ')}{r.installer ? ` · ${r.installer}` : ''}</td>
                  <td><span className="ph-actions">
                    <IconButton size="sm" variant="ghost" label="Open source file" icon={<FileSearch size={15} />} onClick={() => nav(analyseHref(cid, { item: r.item_id }))} />
                    <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: r.artifact_id }} defaultTitle={`Installed app ${r.name || r.app_id}`} />
                  </span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Pager page={page} total={d.total} size={100} set={setPage} unit="apps" />
    </TableCard>
  );
}

// ------------------------------------------------------------------------------------------------ usage
const SERIES = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)', 'var(--series-4)', 'var(--series-5)', 'var(--series-6)'];
function UsageTab({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const q = useQuery({ queryKey: qk.sub(cid, 'devices', 'usage', ev ?? 'all'), queryFn: ({ signal }) => devApi.usage(cid, ev, signal) });
  const cols = useMemo(() => (q.data?.series ?? []).slice(-90).map((x) => ({ key: x.key, label: q.data!.bucket === 'month' ? x.key : x.key.slice(5), value: x.total })), [q.data]);
  if (q.isLoading) return <Loading label="Loading usage" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const d = q.data;
  if (!d.total) {
    return <EmptyTab icon={<AppWindow size={22} />} title="No app-usage records">
      {d.hint ?? 'No app-usage or device-state records were decoded.'} {EMPTY_HINT}
    </EmptyTab>;
  }
  const hasDur = d.top_apps.some((a) => a.duration_s > 0);
  return (
    <div className="ph-grid">
      <Card title="Usage over time" subtitle={`${fmtNum(d.total)} usage / device-state records per ${d.bucket}${d.series.length > 90 ? ' (latest 90 shown)' : ''} · ${d.first ? fmtDate(d.first) : ''} – ${d.last ? fmtDate(d.last) : ''}`} padding="sm" className="dv-span">
        <div data-testid="usage-chart"><Columns data={cols} height={150} /></div>
        {d.types.length > 1 ? <div className="dv-gap"><StackBar data={d.types.map((t, i) => ({ key: t.type, label: typeLabel(t.type), value: t.count, color: SERIES[i % SERIES.length] }))} /></div> : null}
      </Card>
      <Card title={hasDur ? 'Top apps by foreground time' : 'Top apps by events'} subtitle="As recorded by the usage source; DERIVED sums" padding="sm" className="dv-span">
        <BarList labelWidth={220}
          data={d.top_apps.map((a) => ({ key: a.app, label: <span className="ui-mono ui-small">{a.app}</span>, value: hasDur ? a.duration_s : a.events, title: a.app,
            extra: <>{fmtNum(a.events)} events{a.duration_s ? ` · ${fmtDur(a.duration_s)}` : ''}{a.first ? ` · ${fmtDate(a.first)} – ${fmtDate(a.last ?? a.first)}` : ''}</> }))}
          valueFmt={hasDur ? fmtDur : fmtNum} />
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ finance
const DIRS = [{ value: '', label: 'All directions' }, { value: 'debit', label: 'Debits (money out)' }, { value: 'credit', label: 'Credits (money in)' }, { value: 'unknown', label: 'Direction not stated' }];
function FinanceTab({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const notify = useNotify();
  const { data: cs } = useCaseDetail();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [direction, setDirection] = useState('');
  const [cp, setCp] = useState('');
  const [sort, setSort] = useState<'ts' | 'amount'>('ts');
  const [page, setPage] = useState(1);
  const params: FinanceQuery = { evidence_id: ev, q: query, direction, counterparty: cp, page, page_size: 100, sort, dir: 'desc' };
  const q = useQuery({ queryKey: qk.sub(cid, 'devices', 'finance', params), queryFn: ({ signal }) => devApi.finance(cid, params, signal), placeholderData: (p) => p });
  if (q.isLoading) return <Loading label="Loading transactions" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const d = q.data;
  const filtered = !!(query || direction || cp);
  if (!d.total && !filtered) {
    return <EmptyTab icon={<Wallet size={22} />} title="No financial transactions">
      Transactions are read from bank and UPI SMS (debit / credit alerts with amount, VPA and UPI reference) and payment-app databases. {EMPTY_HINT}
    </EmptyTab>;
  }
  const t = d.totals;
  const exportCsv = () => saveApiFile(devApi.financeCsvUrl(cid, params), stampedName('transactions', 'csv', cs?.name), 'CSV file (*.csv)', notify);
  return (
    <div className="ph-stack">
      <Card padding="sm">
        <div className="ph-stats dv-finstats">
          <StatNumber value={fmtMoney(t.debit)} size="m" label="debited (money out)" labelPosition="below" />
          <StatNumber value={fmtMoney(t.credit)} size="m" label="credited (money in)" labelPosition="below" />
          <StatNumber value={fmtNum(t.count)} size="m" label="transactions" labelPosition="below" />
          <StatNumber value={fmtNum(t.counterparties)} size="m" label="counterparties" labelPosition="below" />
        </div>
        <Derived>{d.basis}</Derived>
      </Card>
      <TableCard title="By counterparty" sub={cp ? <>Filtered to <span className="ui-mono">{cp}</span> · <button type="button" className="dv-linkbtn" onClick={() => { setCp(''); setPage(1); }}>show all</button></> : 'VPA / account · bar = money in + out · click a bar to list its transactions'}>
        <div className="ph-pad" data-testid="counterparty-bars">
          <BarList labelWidth={240} onClick={(b) => { setCp(b.key); setPage(1); }}
            data={d.by_counterparty.slice(0, 12).map((x) => ({ key: x.counterparty, title: x.counterparty, value: x.debit + x.credit,
              label: <span className="ui-small"><span className="ui-mono">{x.counterparty}</span>{x.name ? <span className="ui-muted"> · {x.name}</span> : null}</span>,
              extra: <>{x.count} txn · out {fmtMoney(x.debit)} · in {fmtMoney(x.credit)}</> }))}
            valueFmt={(v) => fmtMoney(v)} />
        </div>
      </TableCard>
      <TableCard title="Transactions" sub={`${fmtNum(d.total)} record${d.total === 1 ? '' : 's'}${filtered ? ' match the filters' : ''}`}
        actions={<>
          <SearchField size="sm" variant="soft" label="Filter transactions" placeholder="VPA, UPI ref, bank, text" value={text} onChange={setText} onSubmit={(v) => { setQuery(v); setPage(1); }} />
          <PillSelect label="Direction" size="sm" value={direction} onChange={(v) => { setDirection(v); setPage(1); }} options={DIRS} />
          <PillSelect label="Sort transactions" size="sm" value={sort} onChange={(v) => { setSort(v as 'ts' | 'amount'); setPage(1); }} options={[{ value: 'ts', label: 'Newest first' }, { value: 'amount', label: 'Largest first' }]} />
          <Button size="sm" variant="secondary" leadingIcon={<Download size={14} />} onClick={exportCsv}>Export CSV</Button>
        </>}>
        {!d.items.length ? <p className="ui-small ui-muted ph-pad">No transactions match.</p> : (
          <div className="xa-tablewrap">
            <table className="xa-table ph-table" data-testid="finance-table">
              <thead><tr><th>Date</th><th>Direction</th><th className="is-num">Amount</th><th>Counterparty (VPA / account)</th><th>UPI ref</th><th>Bank / account</th><th>Source</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {d.items.map((r) => <TxnRow key={r.artifact_id} r={r} open={(iid) => nav(analyseHref(cid, { item: iid }))} />)}
              </tbody>
            </table>
          </div>
        )}
        <Pager page={page} total={d.total} size={100} set={setPage} unit="transactions" />
      </TableCard>
    </div>
  );
}
function TxnRow({ r, open }: { r: Txn; open: (itemId: number) => void }) {
  const cid = useCaseId();
  const src = r.source;
  return (
    <tr>
      <td className="ui-small"><When iso={r.ts} /></td>
      <td className="ui-small">{r.direction === 'debit' ? <Badge size="sm" variant="soft" tone="alert"><ArrowUpRight size={11} /> Debit</Badge>
        : r.direction === 'credit' ? <Badge size="sm" variant="soft" tone="success"><ArrowDownLeft size={11} /> Credit</Badge>
          : <Hint content={`Recorded: ${s(r.direction_raw) || 'not stated'}`}><span><Badge size="sm" variant="soft" tone="neutral">Not stated</Badge></span></Hint>}</td>
      <td className="is-num ui-tnum"><b>{fmtMoney(r.amount, r.currency)}</b></td>
      <td className="ui-small">{r.counterparty ? <span className="ph-mono"><span className="ui-mono">{r.counterparty}</span><CopyButton value={r.counterparty} label="Copy counterparty" /></span> : <span className="ui-muted">—</span>}{r.counterparty_name ? <div className="ui-muted">{r.counterparty_name}</div> : null}</td>
      <td className="ui-small">{r.upi_ref ? <span className="ph-mono"><span className="ui-mono">{r.upi_ref}</span><CopyButton value={r.upi_ref} label="Copy UPI reference" /></span> : <span className="ui-muted">—</span>}</td>
      <td className="ui-small">{r.bank || <span className="ui-muted">—</span>}{r.account ? <div className="ui-muted ui-mono">{r.account}</div> : null}</td>
      <td className="ui-small">
        <Hint content={r.source_text || src?.title || r.title}>
          <button type="button" className="ph-link dv-linkbtn" onClick={() => open(src?.item_id ?? r.item_id)}>
            <MessageSquareText size={13} /> {src ? (src.type === 'chat.message' ? 'Source SMS' : 'Source record') : r.app ? `${r.app} record` : 'Source record'}
          </button>
        </Hint>
      </td>
      <td><span className="ph-actions">
        <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: r.artifact_id }} defaultTitle={r.title || `Transaction ${fmtMoney(r.amount, r.currency)}`} />
      </span></td>
    </tr>
  );
}
