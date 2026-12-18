// Route /cases/:caseId/phone — phone extractions imported from Cellebrite UFDR reports (analyser/features/phone.py):
// device card (identifiers, acquisition details, integrity of the extracted files), activity timeline strip, and tabs
// for messages (-> Conversations), calls (+ per-contact counts), contacts, apps, accounts, Wi-Fi, locations
// (-> Locations page), other records and the file table. Every row opens its source and can be bookmarked.
import { useMemo, useState, type ReactNode } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { FileSearch, MapPin, MessagesSquare, Smartphone, Paperclip } from 'lucide-react';
import { Badge, Button, Card, EmptyState, IconButton, MiniBars, PillSelect, PillTabs, SearchField, Skeleton, SkeletonGroup, StatNumber } from '../../ui';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { CopyButton, Hint, PageHeader, fmtDate, tzSuffix, useTz } from '../extra/shared';
import { conversationHref } from '../extra/Conversations';
import { phoneApi, type Data, type Device, type FileRow, type Rec } from './api';
import '../extra/extra.css';
import './phone.css';

const TABS = [
  { id: 'overview', label: 'Device' },
  { id: 'messages', label: 'Messages' },
  { id: 'calls', label: 'Calls' },
  { id: 'contacts', label: 'Contacts' },
  { id: 'apps', label: 'Apps' },
  { id: 'accounts', label: 'Accounts' },
  { id: 'wifi', label: 'Wi-Fi' },
  { id: 'locations', label: 'Locations' },
  { id: 'other', label: 'Web & other' },
  { id: 'files', label: 'Files' },
] as const;
type TabId = (typeof TABS)[number]['id'];
const TYPE_TAB: Record<string, TabId> = {
  'chat.message': 'messages', 'phone.call': 'calls', contact: 'contacts', 'phone.app': 'apps', 'phone.account': 'accounts',
  'phone.wifi': 'wifi', 'media.gps': 'locations',
};
const OTHER_TYPES = 'web.visit,web.bookmark,web.search,phone.cookie,phone.email,calendar.event,note,phone.event,phone.record';
const PAGE = 100;
const s = (v: unknown) => (v == null ? '' : Array.isArray(v) ? v.join(', ') : String(v));
const dur = (sec: number | null | undefined) => {
  if (sec == null) return '—';
  const t = Math.round(sec);
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), x = t % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(x).padStart(2, '0')}` : `${m}:${String(x).padStart(2, '0')}`;
};

// ------------------------------------------------------------------------------------------------ helpers
function RowActions({ itemId, artifactId, title }: { itemId: number; artifactId: number; title: string }) {
  const cid = useCaseId();
  const nav = useNavigate();
  return (
    <span className="ph-actions" onClick={(e) => e.stopPropagation()}>
      <IconButton size="sm" variant="ghost" label="Open source (report.xml)" icon={<FileSearch size={15} />} onClick={() => nav(analyseHref(cid, { item: itemId }))} />
      <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: artifactId }} defaultTitle={title} />
    </span>
  );
}
function When({ iso, basis }: { iso: string | null | undefined; basis?: string }) {
  if (!iso) return <span className="ui-muted">—</span>;
  const t = <span className="ui-tnum">{fmtDate(iso, { seconds: true })}</span>;
  return basis ? <Hint content={basis}>{t}</Hint> : t;
}
function Deleted({ r }: { r: Rec }) {
  if (!r.deleted) return null;
  return <Hint content={s(r.data.recovered_note) || 'Recovered by the extraction tool'}><Badge tone="alert" variant="soft" size="sm">Deleted (tool-recovered)</Badge></Hint>;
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
function Pager({ page, total, set }: { page: number; total: number; set: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / PAGE));
  if (pages <= 1) return <div className="ph-more ui-small ui-muted">{fmtNum(total)} records</div>;
  return (
    <div className="ph-more ui-small ui-muted">
      {fmtNum((page - 1) * PAGE + 1)}–{fmtNum(Math.min(total, page * PAGE))} of {fmtNum(total)}
      <span className="ph-toolbar">
        <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => set(page - 1)}>Previous</Button>
        <Button size="sm" variant="secondary" disabled={page >= pages} onClick={() => set(page + 1)}>Next</Button>
      </span>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ page
export function PhonePage() {
  useTz();
  const cid = useCaseId();
  const [sp, setSp] = useSearchParams();
  const tab = (TABS.some((t) => t.id === sp.get('tab')) ? sp.get('tab') : 'overview') as TabId;
  const set = (k: string, v: string | undefined) => {
    const n = new URLSearchParams(sp);
    if (v) n.set(k, v); else n.delete(k);
    setSp(n, { replace: true });
  };
  const q = useQuery({ queryKey: qk.sub(cid, 'phone', 'devices'), queryFn: ({ signal }) => phoneApi.devices(cid, signal) });
  const devs = q.data?.items ?? [];
  const devParam = Number(sp.get('device') || 0);
  const dev = devs.find((d) => d.report_item_id === devParam) ?? devs[0];
  const di = dev?.device ?? {};
  const title = dev ? [di.make, di.model].filter(Boolean).join(' ') || dev.label : 'Phone extractions';

  return (
    <div className="xa-page ph-page ui-scroll">
      <PageHeader
        eyebrow="Phone extraction"
        title={title}
        subtitle={dev ? <>{s(di.extraction_types) || 'Extraction'} · {dev.extraction_start ? fmtDate(dev.extraction_start) : 'date not recorded'} · {di.tool_version ? `UFED / PA ${di.tool_version}` : 'Cellebrite'} · {dev.container_name ?? dev.report_vpath}</> : 'Cellebrite UFDR reports: device, messages, calls, contacts, apps, accounts, Wi-Fi and locations'}
        actions={devs.length > 1 ? (
          <PillSelect label="Device" size="sm" value={String(dev?.report_item_id ?? '')} onChange={(v) => set('device', v || undefined)}
            options={devs.map((d) => ({ value: String(d.report_item_id), label: `${d.label}${d.evidence_label ? ` · ${d.evidence_label}` : ''}` }))} />
        ) : undefined}
      />
      {q.isLoading ? <Loading label="Loading phone extractions" /> : q.isError ? <Failed error={q.error} retry={() => q.refetch()} /> : !dev ? (
        <Card>
          <EmptyState icon={<Smartphone size={22} />} title="No phone extractions in this case"
            description="Add a Cellebrite UFDR file (.ufdr) or an extracted report folder (report.xml with its files). The report's decoded data — messages, calls, contacts, apps, accounts, Wi-Fi networks and locations — appears here." />
        </Card>
      ) : (
        <>
          <div className="ph-tabs">
            <PillTabs aria-label="Phone extraction views" size="sm" value={tab} onChange={(id) => set('tab', id === 'overview' ? undefined : id)}
              items={TABS.map((t) => ({ id: t.id, label: t.label }))} />
            <span className="ui-small ui-muted">Times in {tzSuffix()}</span>
          </div>
          <TimelineStrip dev={dev} />
          {tab === 'overview' && <Overview dev={dev} labels={q.data!.type_labels} note={q.data!.derived_note} go={(t) => set('tab', t)} />}
          {tab === 'messages' && <MessagesTab dev={dev} />}
          {tab === 'calls' && <CallsTab dev={dev} />}
          {tab === 'contacts' && <RecordsTab key="contacts" dev={dev} tab="contacts" title="Contacts" cols={CONTACT_COLS} />}
          {tab === 'apps' && <RecordsTab key="apps" dev={dev} tab="apps" title="Installed applications" cols={APP_COLS} />}
          {tab === 'accounts' && <RecordsTab key="accounts" dev={dev} tab="accounts" title="User accounts" cols={ACCOUNT_COLS} />}
          {tab === 'wifi' && <RecordsTab key="wifi" dev={dev} tab="wifi" title="Wireless networks" cols={WIFI_COLS} />}
          {tab === 'locations' && <RecordsTab key="locations" dev={dev} tab="locations" title="Locations" cols={LOC_COLS}
            extra={<Link className="ph-link ui-small" to={`/cases/${encodeURIComponent(cid)}/locations`}><MapPin size={14} /> Open on the Locations page</Link>} />}
          {tab === 'other' && <RecordsTab key="other" dev={dev} type={OTHER_TYPES} title="Web history, e-mails, calendar, notes, events and other records" cols={OTHER_COLS} typeFacet />}
          {tab === 'files' && <FilesTab dev={dev} />}
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ timeline strip
function TimelineStrip({ dev }: { dev: Device }) {
  const bars = useMemo(() => {
    const t = dev.timeline;
    if (!t.length) return [];
    const byMonth = t.length > 45;
    const m = new Map<string, number>();
    for (const x of t) { const k = byMonth ? x.day.slice(0, 7) : x.day; m.set(k, (m.get(k) ?? 0) + x.count); }
    const arr = [...m.entries()].slice(-60);
    const max = Math.max(...arr.map(([, n]) => n));
    return arr.map(([k, n]) => ({ label: byMonth ? k : k.slice(5), title: `${k}: ${n} records`, value: n, state: n === max ? 'highlight' as const : 'normal' as const, valueLabel: n === max ? undefined : '' }));
  }, [dev]);
  if (!bars.length) return null;
  const first = dev.timeline[0]?.day, last = dev.timeline[dev.timeline.length - 1]?.day;
  return (
    <Card padding="sm" className="ph-strip">
      <div className="ph-strip__head ui-small"><b>Activity</b><span className="ui-muted">{first} – {last} · records per {dev.timeline.length > 45 ? 'month' : 'day'} (all decoded record types)</span></div>
      <MiniBars data={bars} height={28} barWidth={bars.length > 30 ? 6 : 10} dots={false} aria-label="Records per day" />
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ overview
function Overview({ dev, labels, note, go }: { dev: Device; labels: Record<string, string>; note: string; go: (t: string) => void }) {
  const d = dev.device;
  const ci = d.case_information ?? {};
  const ids: [string, unknown, boolean?][] = [
    ['Make / model', [d.make, d.model].filter(Boolean).join(' ')], ['Operating system', [d.os, d.os_version].filter(Boolean).join(' ')],
    ['IMEI', d.imei, true], ['IMSI', d.imsi, true], ['ICCID', d.iccid, true], ['Phone number', d.phone_numbers, true],
    ['Serial / Android ID', [d.serial, d.android_id].filter(Boolean).join(' · '), true], ['Device time zone', d.time_zone],
  ];
  const ext: [string, ReactNode][] = [
    ['Extraction', s(d.extraction_types)], ['Started', <When iso={dev.extraction_start} basis={d.extraction_start_raw ? `Recorded: ${d.extraction_start_raw}` : undefined} />],
    ['Ended', <When iso={dev.extraction_end} />], ['Tool', [d.tool, d.tool_version].filter(Boolean).join(' ')], ['Unit', s(d.tool_unit)],
    ['Examiner', s(d.examiner)], ['Case / exhibit', [ci['Case Number'], ci['Evidence Number']].filter(Boolean).join(' · ')],
    ['Report', `${dev.container_name ?? ''}${dev.container_name ? ' › ' : ''}${dev.report_name ?? ''}${d.report_version ? ` (v${d.report_version})` : ''}`],
  ];
  const tiles = Object.entries(dev.counts).filter(([t]) => t !== 'phone.device').sort((a, b) => b[1] - a[1]);
  const f = dev.files;
  return (
    <div className="ph-grid">
      <Card title="Device" subtitle="Identifiers as recorded in the extraction report" padding="sm" action={<RowActions itemId={dev.report_item_id} artifactId={dev.device_artifact_id} title={`Phone ${dev.label}`} />}>
        <dl className="ph-kv">
          {ids.map(([k, v, mono]) => (
            <div key={k} className="ph-kv__row"><dt className="ui-small ui-muted">{k}</dt>
              <dd className="ui-small">{s(v) ? (mono ? (Array.isArray(v) ? v : [v]).map((x) => <span key={String(x)} className="ph-mono"><span className="ui-mono">{String(x)}</span><CopyButton value={String(x)} label={`Copy ${k}`} /></span>) : s(v)) : <span className="ui-muted">not recorded</span>}</dd></div>
          ))}
        </dl>
      </Card>
      <Card title="Acquisition" subtitle="Recorded by the extraction tool; kept as evidence-level information" padding="sm">
        <dl className="ph-kv">
          {ext.map(([k, v]) => <div key={k} className="ph-kv__row"><dt className="ui-small ui-muted">{k}</dt><dd className="ui-small">{v || <span className="ui-muted">not recorded</span>}</dd></div>)}
        </dl>
      </Card>
      <Card title="Integrity of extracted files" subtitle="Hashes recorded in report.xml compared with the hashes computed at ingest" padding="sm">
        <div className="ph-stats">
          <StatNumber size="s" value={fmtNum(f.hash_match)} label="Hash match" labelPosition="below" />
          <button type="button" className="ph-stat-btn" onClick={() => go('files')}><StatNumber size="s" value={fmtNum(f.hash_mismatch)} label="Mismatch" labelPosition="below" /></button>
          <StatNumber size="s" value={fmtNum(f.hash_not_stored)} label="No hash recorded" labelPosition="below" />
          <StatNumber size="s" value={fmtNum(f.missing)} label="Not in package" labelPosition="below" />
        </div>
        {f.hash_mismatch ? <p className="ui-small ph-alert"><Badge tone="alert" variant="soft" size="sm">Attention</Badge> {fmtNum(f.hash_mismatch)} extracted file{f.hash_mismatch > 1 ? 's do' : ' does'} not match the hash in the report.</p> : null}
        <p className="ui-small ui-muted ph-note">{fmtNum(f.found)} of {fmtNum(f.total)} listed files found · {fmtNum(dev.attachments.linked)} message attachments linked{dev.attachments.unlinked ? `, ${fmtNum(dev.attachments.unlinked)} not found` : ''} · {fmtNum(dev.deleted_records)} deleted records recovered by the extraction tool</p>
      </Card>
      <Card title="Decoded records" subtitle="Click a tile to open the view" padding="sm">
        <div className="ph-tiles">
          {tiles.map(([t, n]) => (
            <button key={t} type="button" className="ph-tile" onClick={() => go(TYPE_TAB[t] ?? 'other')}>
              <StatNumber value={fmtNum(n)} size="s" label={labels[t] ?? t} labelPosition="below" />
            </button>
          ))}
        </div>
        <p className="ui-small ui-muted ph-note">{note}</p>
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ messages
function MessagesTab({ dev }: { dev: Device }) {
  const cid = useCaseId();
  const q = useQuery({ queryKey: qk.sub(cid, 'phone', 'convs', dev.report_item_id), queryFn: ({ signal }) => phoneApi.conversations(cid, dev.report_item_id, signal) });
  if (q.isLoading) return <Loading label="Loading chats" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const items = q.data.items;
  return (
    <TableCard title="Chats and message threads" sub={`${items.length} threads on this device · SMS / MMS and instant messengers · opens in Conversations`}>
      {!items.length ? <p className="ui-small ui-muted ph-pad">No messages decoded from this extraction.</p> : (
        <div className="xa-tablewrap">
          <table className="xa-table ph-table">
            <thead><tr><th>Chat</th><th>App</th><th className="is-num">Messages</th><th>First</th><th>Last</th><th /></tr></thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.key}>
                  <td><b>{c.chat}</b>{c.chat_type === 'group' ? <> <Badge size="sm" variant="soft" tone="neutral">Group</Badge></> : null}{c.deleted ? <> <Badge size="sm" variant="soft" tone="alert">{c.deleted} deleted</Badge></> : null}</td>
                  <td className="ui-small">{c.app ?? '—'}</td>
                  <td className="is-num">{fmtNum(c.message_count)}</td>
                  <td className="ui-small"><When iso={c.first_ts} /></td>
                  <td className="ui-small"><When iso={c.last_ts} /></td>
                  <td><Link className="ph-link ui-small" to={conversationHref(cid, c.key)}><MessagesSquare size={14} /> Open in Conversations</Link></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </TableCard>
  );
}

// ------------------------------------------------------------------------------------------------ calls
function CallsTab({ dev }: { dev: Device }) {
  const cid = useCaseId();
  const [page, setPage] = useState(1);
  const q = useQuery({ queryKey: qk.sub(cid, 'phone', 'calls', dev.report_item_id, page), queryFn: ({ signal }) => phoneApi.calls(cid, dev.report_item_id, { page, page_size: PAGE }, signal) });
  if (q.isLoading) return <Loading label="Loading calls" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const d = q.data;
  return (
    <div className="ph-stack">
      <TableCard title="Call log" sub={`${fmtNum(d.total)} calls · native dialer and VoIP apps`}>
        <div className="xa-tablewrap">
          <table className="xa-table ph-table">
            <thead><tr><th>Time</th><th>Direction</th><th>Number</th><th>Name</th><th className="is-num">Duration</th><th>App</th><th aria-label="Actions" /></tr></thead>
            <tbody>
              {d.items.map((r) => (
                <tr key={r.artifact_id} className={r.deleted ? 'ph-row-deleted' : undefined}>
                  <td className="ui-small"><When iso={r.ts} basis={s(r.data.ts_raw)} /></td>
                  <td><Badge size="sm" variant="soft" tone={r.data.direction === 'missed' ? 'alert' : r.data.direction === 'out' ? 'info' : 'neutral'}>{s(r.data.direction) || s(r.data.direction_raw) || '?'}</Badge>{r.data.video ? <> <Badge size="sm" variant="soft" tone="neutral">Video</Badge></> : null} <Deleted r={r} /></td>
                  <td className="ui-mono ui-small">{s(r.data.number) || '—'}</td>
                  <td className="ui-small">{s(r.data.name) || '—'}</td>
                  <td className="is-num ui-tnum">{dur(r.data.duration_s as number | undefined)}</td>
                  <td className="ui-small">{s(r.data.app)}</td>
                  <td><RowActions itemId={r.item_id} artifactId={r.artifact_id} title={r.title} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <Pager page={page} total={d.total} set={setPage} />
      </TableCard>
      <TableCard title="Per contact" sub="Calls grouped by number (derived)">
        <div className="xa-tablewrap">
          <table className="xa-table ph-table">
            <thead><tr><th>Number / name</th><th className="is-num">Out</th><th className="is-num">In</th><th className="is-num">Missed</th><th className="is-num">Talk time</th></tr></thead>
            <tbody>
              {d.per_contact.map((p) => (
                <tr key={`${p.number}:${p.name}`}>
                  <td><span className="ui-mono ui-small">{p.number ?? '—'}</span>{p.name ? <div className="ui-small ui-muted">{p.name}</div> : null}</td>
                  <td className="is-num">{p.out || '—'}</td><td className="is-num">{p.in || '—'}</td><td className="is-num">{p.missed || '—'}</td>
                  <td className="is-num ui-tnum">{dur(p.duration_s)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </TableCard>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ generic record tables
type Col = { label: string; cell: (r: Rec) => ReactNode; num?: boolean };
const D = (k: string) => (r: Rec) => s(r.data[k]) || <span className="ui-muted">—</span>;
const Mono = (k: string) => (r: Rec) => s(r.data[k]) ? <span className="ui-mono ui-small">{s(r.data[k])}</span> : <span className="ui-muted">—</span>;
const T = (r: Rec) => <When iso={r.ts} basis={s(r.data.ts_raw)} />;
const CONTACT_COLS: Col[] = [{ label: 'Name', cell: (r) => <b>{s(r.data.name) || '(no name)'}</b> }, { label: 'Phone numbers', cell: Mono('phones') },
  { label: 'E-mail', cell: D('emails') }, { label: 'Source', cell: D('app') }, { label: 'Last contacted', cell: T }];
const APP_COLS: Col[] = [{ label: 'Application', cell: (r) => <b>{s(r.data.name) || s(r.data.identifier)}</b> }, { label: 'Package / bundle', cell: Mono('identifier') },
  { label: 'Version', cell: D('version') }, { label: 'Installed', cell: T }];
const ACCOUNT_COLS: Col[] = [{ label: 'User name', cell: (r) => <b>{s(r.data.username) || s(r.data.name)}</b> }, { label: 'Service', cell: (r) => s(r.data.service) || s(r.data.app) || '—' },
  { label: 'Server', cell: D('server') }, { label: 'Created', cell: T }];
const WIFI_COLS: Col[] = [{ label: 'SSID', cell: (r) => <b>{s(r.data.ssid) || '(hidden)'}</b> }, { label: 'BSSID', cell: Mono('bssid') },
  { label: 'Security', cell: D('security') }, { label: 'Last connected', cell: T }];
const LOC_COLS: Col[] = [{ label: 'Time', cell: T }, { label: 'Place', cell: (r) => s(r.data.name) || s(r.data.description) || s(r.data.address) || '—' },
  { label: 'Latitude, longitude', cell: (r) => <span className="ui-mono ui-small">{Number(r.data.lat).toFixed(5)}, {Number(r.data.lon).toFixed(5)}</span> },
  { label: 'Source', cell: D('app') }, { label: 'Type', cell: D('location_type') }];
const OTHER_COLS: Col[] = [{ label: 'Time', cell: T }, { label: 'Kind', cell: (r) => <Badge size="sm" variant="soft" tone="neutral">{String(r.data.ufdr_model ?? r.type)}</Badge> },
  { label: 'Record', cell: (r) => <span className="ph-ellipsis"><Hint content={r.title}><span>{r.title}</span></Hint></span> }, { label: 'Source', cell: D('app') }];

function RecordsTab({ dev, tab, type, title, cols, extra, typeFacet }: { dev: Device; tab?: string; type?: string; title: string; cols: Col[]; extra?: ReactNode; typeFacet?: boolean }) {
  const cid = useCaseId();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [deleted, setDeleted] = useState('');
  const [kind, setKind] = useState('');
  const [page, setPage] = useState(1);
  const params = { tab, type: kind || type, q: query, deleted: deleted === '' ? undefined : deleted === '1', page, page_size: PAGE };
  const q = useQuery({ queryKey: qk.sub(cid, 'phone', 'records', dev.report_item_id, params), queryFn: ({ signal }) => phoneApi.records(cid, dev.report_item_id, params, signal) });
  const kinds = (type ?? '').split(',').filter(Boolean);
  return (
    <TableCard title={title} sub={q.data ? `${fmtNum(q.data.total)} records` : undefined}
      actions={<>
        {extra}
        <SearchField size="sm" variant="soft" label="Filter records" placeholder="Filter" value={text} onChange={setText} onSubmit={(v) => { setQuery(v); setPage(1); }} />
        {typeFacet ? <PillSelect label="Kind" size="sm" value={kind} onChange={(v) => { setKind(v); setPage(1); }} options={[{ value: '', label: 'All kinds' }, ...kinds.map((k) => ({ value: k, label: k }))]} /> : null}
        <PillSelect label="Deleted" size="sm" value={deleted} onChange={(v) => { setDeleted(v); setPage(1); }} options={[{ value: '', label: 'All records' }, { value: '1', label: 'Deleted only' }, { value: '0', label: 'Not deleted' }]} />
      </>}>
      {q.isLoading ? <div className="ph-pad"><Skeleton lines={4} /></div> : q.isError || !q.data ? <Failed error={q.error} retry={() => q.refetch()} /> : !q.data.items.length ? <p className="ui-small ui-muted ph-pad">No records match.</p> : (
        <>
          <div className="xa-tablewrap">
            <table className="xa-table ph-table">
              <thead><tr>{cols.map((c) => <th key={c.label} className={c.num ? 'is-num' : undefined}>{c.label}</th>)}<th aria-label="Flags" /><th aria-label="Actions" /></tr></thead>
              <tbody>
                {q.data.items.map((r) => (
                  <tr key={r.artifact_id} className={r.deleted ? 'ph-row-deleted' : undefined}>
                    {cols.map((c) => <td key={c.label} className={c.num ? 'is-num' : 'ui-small'}>{c.cell(r)}</td>)}
                    <td><Deleted r={r} /><Attachments items={r.linked_items} /></td>
                    <td><RowActions itemId={r.item_id} artifactId={r.artifact_id} title={r.title} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager page={page} total={q.data.total} set={setPage} />
        </>
      )}
    </TableCard>
  );
}
function Attachments({ items }: { items?: Rec['linked_items'] }) {
  const cid = useCaseId();
  if (!items?.length) return null;
  return <span className="ph-wrap">{items.map((x) => <Link key={x.item_id} className="ph-link ui-small" to={analyseHref(cid, { item: x.item_id })}><Paperclip size={13} />{x.name}</Link>)}</span>;
}

// ------------------------------------------------------------------------------------------------ files
const CHECK: Record<string, { label: string; tone: 'success' | 'alert' | 'neutral' | 'warn' }> = {
  match: { label: 'Hash match', tone: 'success' }, mismatch: { label: 'Mismatch', tone: 'alert' }, not_stored: { label: 'No hash recorded', tone: 'neutral' }, missing: { label: 'Not in package', tone: 'warn' },
};
function FilesTab({ dev }: { dev: Device }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const [check, setCheck] = useState('');
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const q = useQuery({ queryKey: qk.sub(cid, 'phone', 'files', dev.report_item_id, check, query, page), queryFn: ({ signal }) => phoneApi.files(cid, dev.report_item_id, { check, q: query, page, page_size: PAGE }, signal) });
  const fac = q.data?.facets ?? {};
  return (
    <>
      <Derived>Each file listed in the report is matched to the item extracted from the package (original device path, else the report's local path, else the recorded hash) and the hashes recorded by the extraction tool are compared with those computed at ingest.</Derived>
      <TableCard title="Extracted files" sub={q.data ? `${fmtNum(q.data.total)} files` : undefined}
        actions={<>
          <SearchField size="sm" variant="soft" label="Filter paths" placeholder="Device path" value={text} onChange={setText} onSubmit={(v) => { setQuery(v); setPage(1); }} />
          <PillSelect label="Hash check" size="sm" value={check} onChange={(v) => { setCheck(v); setPage(1); }}
            options={[{ value: '', label: 'All files' }, ...Object.entries(CHECK).map(([k, v]) => ({ value: k, label: `${v.label} · ${fac[k] ?? 0}` }))]} />
        </>}>
        {q.isLoading ? <div className="ph-pad"><Skeleton lines={4} /></div> : q.isError || !q.data ? <Failed error={q.error} retry={() => q.refetch()} /> : !q.data.items.length ? <p className="ui-small ui-muted ph-pad">No files match.</p> : (
          <>
            <div className="xa-tablewrap">
              <table className="xa-table ph-table">
                <thead><tr><th>Device path</th><th>Check</th><th>Modified</th><th className="is-num">Size</th><th>Recorded SHA-256</th><th aria-label="Open" /></tr></thead>
                <tbody>
                  {q.data.items.map((f: FileRow, i) => (
                    <tr key={`${f.file_id}:${i}`}>
                      <td className="ph-path"><span className="ui-mono ui-small">{f.device_path}</span>{f.deleted && f.deleted.toLowerCase() === 'deleted' ? <> <Badge size="sm" variant="soft" tone="alert">Deleted file</Badge></> : null}</td>
                      <td><Hint content={f.hash_check === 'mismatch' ? `Recorded ${f.recorded_sha256 ?? f.recorded_md5} · computed ${f.computed_sha256 ?? f.computed_md5}` : `Found by ${f.basis ?? '—'}`}><Badge size="sm" variant="soft" tone={CHECK[f.hash_check]?.tone ?? 'neutral'}>{CHECK[f.hash_check]?.label ?? f.hash_check}</Badge></Hint></td>
                      <td className="ui-small"><When iso={f.modified} /></td>
                      <td className="is-num">{f.size != null ? fmtNum(f.size) : '—'}</td>
                      <td>{f.recorded_sha256 ? <span className="ph-mono"><span className="ui-mono ui-small">{f.recorded_sha256.slice(0, 12)}…</span><CopyButton value={f.recorded_sha256} label="Copy SHA-256" /></span> : <span className="ui-muted">—</span>}</td>
                      <td>{f.item_id ? <IconButton size="sm" variant="ghost" label="Open extracted file" icon={<FileSearch size={15} />} onClick={() => nav(analyseHref(cid, { item: f.item_id! }))} /> : null}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager page={page} total={q.data.total} set={setPage} />
          </>
        )}
      </TableCard>
    </>
  );
}

export type { Data };
