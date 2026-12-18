// Route /cases/:caseId/takeout — Google Takeout examination (analyser/features/takeout.py): products overview,
// DERIVED person profile, reconstructed journeys, autofill by class, My Activity browser, location visits, logins.
import { Fragment, useMemo, useState, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import {
  Activity, AppWindow, CalendarClock, CreditCard, FileSearch, Fingerprint, Globe, KeyRound, Laptop, Mail, MapPin, MapPinned, Package,
  Phone, Plane, Route as RouteIcon, Search, ShieldAlert, Smartphone, TrainFront, Bus, User, UserRound, Wifi,
} from 'lucide-react';
import {
  Badge, Button, Card, Chip, EmptyState, IconButton, ListRow, PillSelect, PillTabs, RowList, SearchField, Skeleton, SkeletonGroup, StatNumber, Tooltip,
} from '../../ui';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { CopyButton, ExternalLinkButton, Hint, PageHeader, dayKey, fmtDate, fmtDayLong, fmtRange, fmtTime, tzSuffix, useTz } from '../extra/shared';
import { tkApi, type AutofillData, type Journey, type PlaceRow, type ProfileValue, type TkArtifact, type TkEvidence } from './api';
import '../extra/extra.css';
import './takeout.css';

const TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'profile', label: 'Person profile' },
  { id: 'journeys', label: 'Journeys' },
  { id: 'autofill', label: 'Autofill' },
  { id: 'activity', label: 'Activity' },
  { id: 'places', label: 'Places' },
  { id: 'accounts', label: 'Logins & devices' },
] as const;
type TabId = (typeof TABS)[number]['id'];

const CLASS_ORDER = ['identity', 'contact', 'account', 'payment', 'address', 'travel', 'parcel', 'search', 'email_subject', 'credential_hint', 'other'];
const CLASS_LABEL: Record<string, string> = {
  identity: 'Identity', contact: 'Contact', account: 'Username / account', credential_hint: 'Credential hint', payment: 'Payment',
  address: 'Address', travel: 'Travel', parcel: 'Parcel tracking', search: 'Search', email_subject: 'Email subject', other: 'Other',
};
const KIND_ICON: Record<string, ReactNode> = {
  name: <UserRound size={15} />, email: <Mail size={15} />, phone: <Phone size={15} />, username: <KeyRound size={15} />,
  address: <MapPin size={15} />, payment: <CreditCard size={15} />, id_number: <Fingerprint size={15} />, dob: <CalendarClock size={15} />,
  device: <Smartphone size={15} />, ip: <Wifi size={15} />, credential_hint: <ShieldAlert size={15} />,
};
const MODE_ICON: Record<string, ReactNode> = { train: <TrainFront size={16} />, flight: <Plane size={16} />, bus: <Bus size={16} /> };

const PAGE = 200;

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
    <span className="tk-actions" onClick={(e) => e.stopPropagation()}>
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
    <div className="tk-derived" role="note">
      <Badge tone="lavender" variant="soft" size="sm">Derived</Badge>
      <span className="ui-small">{children}</span>
    </div>
  );
}
const s = (v: unknown) => (v == null ? '' : String(v));

// ------------------------------------------------------------------------------------------------ page
export function TakeoutPage() {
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

  const sum = useQuery({ queryKey: qk.sub(cid, 'takeout', 'summary'), queryFn: ({ signal }) => tkApi.summary(cid, undefined, signal) });
  const evs = sum.data?.evidences ?? [];
  const shown = ev ? evs.filter((e) => e.evidence_id === ev) : evs;
  const accounts = [...new Set(shown.flatMap((e) => e.accounts))];
  const total = shown.reduce((n, e) => n + e.artifacts, 0);

  return (
    <div className="xa-page tk-page ui-scroll">
      <PageHeader
        eyebrow="Google Takeout"
        title="Takeout"
        subtitle={
          sum.data ? (
            <>
              {fmtNum(total)} records from {shown.reduce((n, e) => n + e.products.length, 0)} products
              {accounts.length ? <> · account {accounts.slice(0, 2).join(', ')}{accounts.length > 2 ? ` +${accounts.length - 2}` : ''}</> : null}
            </>
          ) : 'Google account data export'
        }
        actions={evs.length > 1 ? (
          <PillSelect
            label="Takeout evidence"
            size="sm"
            value={evParam ?? ''}
            onChange={(v) => set('ev', v || undefined)}
            options={[{ value: '', label: `All Takeouts (${evs.length})` }, ...evs.map((e) => ({ value: String(e.evidence_id), label: `${e.label ?? `Evidence ${e.evidence_id}`}${e.accounts[0] ? ` · ${e.accounts[0]}` : ''}` }))]}
          />
        ) : undefined}
      />
      <div className="tk-tabs">
        <PillTabs aria-label="Takeout views" items={TABS.map((t) => ({ id: t.id, label: t.label }))} value={tab} onChange={(id) => set('tab', id === 'overview' ? undefined : id)} size="sm" />
        <span className="ui-small ui-muted">Times in {tzSuffix()}</span>
      </div>
      {sum.isLoading ? <Loading label="Loading Takeout summary" /> : sum.isError ? <Failed error={sum.error} retry={() => sum.refetch()} /> : !evs.length ? (
        <Card>
          <EmptyState
            icon={<Package size={22} />}
            title="No Google Takeout data in this case"
            description="Add a Takeout export (the extracted folder or the .zip/.tgz archives) as evidence. Products are recognised by file structure, so localised folder names work too."
          />
        </Card>
      ) : (
        <div className="tk-body">
          {tab === 'overview' && <Overview evs={shown} onTab={(t) => set('tab', t)} ev={ev} />}
          {tab === 'profile' && <Profile ev={ev} />}
          {tab === 'journeys' && <Journeys ev={ev} />}
          {tab === 'autofill' && <Autofill ev={ev} />}
          {tab === 'activity' && <ActivityTab ev={ev} />}
          {tab === 'places' && <Places ev={ev} />}
          {tab === 'accounts' && <Accounts ev={ev} />}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ overview
const PRODUCT_ICON: Record<string, ReactNode> = {
  Chrome: <AppWindow size={16} />, 'Location History': <MapPin size={16} />, YouTube: <Activity size={16} />, Search: <Search size={16} />,
  Maps: <MapPinned size={16} />, 'Google Pay': <CreditCard size={16} />, 'Google Account': <User size={16} />, Keep: <Package size={16} />,
};
const TYPE_LABEL: Record<string, string> = {
  'chrome.autofill': 'autofill', 'chrome.autofill.use': 'autofill re-use', 'chrome.autofill.profile': 'profiles', 'travel.journey': 'journeys',
  'web.visit': 'visits', 'web.search': 'searches', 'web.bookmark': 'bookmarks', 'activity.event': 'activity', 'location.point': 'fixes',
  'location.visit': 'visits', 'location.trip': 'trips', 'payment.transaction': 'payments', 'account.login': 'logins', 'account.device': 'devices',
  'account.info': 'account', 'note': 'notes', 'maps.place': 'saved places', 'chat.message': 'messages', 'photos.metadata': 'photo sidecars',
  'drive.metadata': 'file sidecars', 'youtube.comment': 'comments', 'youtube.subscription': 'subscriptions', 'chrome.extension': 'extensions',
  'chrome.setting': 'settings', 'fit.daily': 'days', 'takeout.archive': 'index', 'media.gps': 'GPS from sidecar',
};

function Overview({ evs, onTab, ev }: { evs: TkEvidence[]; onTab: (t: TabId) => void; ev?: number }) {
  const cid = useCaseId();
  const open = useOpen();
  const jr = useQuery({ queryKey: qk.sub(cid, 'takeout', 'journeys', ev), queryFn: ({ signal }) => tkApi.journeys(cid, ev, signal) });
  const pr = useQuery({ queryKey: qk.sub(cid, 'takeout', 'profile', ev), queryFn: ({ signal }) => tkApi.profile(cid, ev, signal) });
  return (
    <>
      {evs.map((e) => (
        <section key={e.evidence_id} className="tk-ev" aria-label={`Takeout ${e.label ?? e.evidence_id}`}>
          <div className="tk-ev__head">
            <h2 className="ui-title">{e.label ?? `Evidence ${e.evidence_id}`}</h2>
            {e.custodian && <Badge tone="neutral" variant="soft" caps={false}>{e.custodian}</Badge>}
            {e.accounts.map((a) => <Chip key={a} size="sm" tone="lavender" icon={<Mail size={12} />}>{a}</Chip>)}
            <span className="ui-small ui-muted tk-ev__range">{fmtRange(e.first, e.last)}</span>
            {e.roots[0]?.index_item_id && <Button size="sm" variant="ghost" onClick={() => open(e.roots[0].index_item_id!)}>archive_browser.html</Button>}
          </div>
          <div className="tk-products">
            {e.products.map((p) => (
              <Card key={p.product} padding="sm" className="tk-product">
                <div className="tk-product__head">
                  <span className="tk-product__icon" aria-hidden="true">{PRODUCT_ICON[p.product] ?? <Globe size={16} />}</span>
                  <span className="tk-product__name ui-ellipsis" title={p.product}>{p.product}</span>
                </div>
                <StatNumber value={fmtNum(p.artifacts)} label="records" labelPosition="right" size="s" />
                <div className="tk-product__types ui-small ui-muted">
                  {Object.entries(p.by_type).sort((a, b) => b[1] - a[1]).slice(0, 3).map(([t, n]) => `${fmtNum(n)} ${TYPE_LABEL[t] ?? t}`).join(' · ')}
                </div>
                <div className="tk-product__range ui-micro ui-muted ui-tnum">{fmtRange(p.first, p.last)}</div>
              </Card>
            ))}
          </div>
          {e.folders.length > 0 && (
            <details className="tk-folders">
              <summary className="ui-small">Export folders ({e.folders.length}) — names as exported (may be localised)</summary>
              <div className="tk-folders__list">
                {e.folders.map((f) => <Chip key={f.item_id} size="sm" tone="outline">{f.name} · {fmtNum(f.files)}</Chip>)}
              </div>
            </details>
          )}
        </section>
      ))}
      <div className="tk-grid2">
        <Card title="Person profile" subtitle="Derived from what the account holder typed and used" action={<Button size="sm" variant="ghost" onClick={() => onTab('profile')}>Open</Button>} padding="sm">
          {pr.data ? (
            <div className="tk-mini-profile">
              {pr.data.groups.slice(0, 6).map((g) => (
                <div key={g.kind} className="tk-mini-profile__row">
                  <span className="tk-kind-icon" aria-hidden="true">{KIND_ICON[g.kind]}</span>
                  <span className="ui-small ui-muted tk-mini-profile__label">{g.label}</span>
                  <span className="ui-small ui-ellipsis">{g.values.slice(0, 3).map((v) => v.value).join(' · ')}</span>
                  <Badge tone="neutral" variant="soft" size="sm">{g.values.length}</Badge>
                </div>
              ))}
            </div>
          ) : <Skeleton lines={4} />}
        </Card>
        <Card title="Journeys" subtitle="Reconstructed from travel autofill" action={<Button size="sm" variant="ghost" onClick={() => onTab('journeys')}>Open</Button>} padding="sm">
          {jr.data ? (jr.data.items.length ? (
            <RowList aria-label="Journeys preview">
              {jr.data.items.slice(0, 4).map((j) => (
                <ListRow key={j.artifact_id} dense leading={<span className="tk-kind-icon">{MODE_ICON[j.data.mode ?? ''] ?? <RouteIcon size={16} />}</span>}
                  title={`${j.data.from ?? '?'} → ${j.data.to ?? '?'}`} secondary={j.data.travel_date ?? j.data.travel_date_text ?? 'date unknown'}
                  onClick={() => onTab('journeys')} />
              ))}
            </RowList>
          ) : <p className="ui-small ui-muted">No travel bookings found in autofill.</p>) : <Skeleton lines={3} />}
        </Card>
      </div>
    </>
  );
}

// ------------------------------------------------------------------------------------------------ profile
function Profile({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const open = useOpen();
  const q = useQuery({ queryKey: qk.sub(cid, 'takeout', 'profile', ev), queryFn: ({ signal }) => tkApi.profile(cid, ev, signal) });
  const [filter, setFilter] = useState('');
  if (q.isLoading) return <Loading label="Loading person profile" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const f = filter.trim().toLowerCase();
  return (
    <>
      <Derived>{q.data.basis}</Derived>
      <div className="tk-toolbar">
        <SearchField size="sm" label="Filter values" value={filter} onChange={setFilter} clearable />
        <span className="ui-small ui-muted">{fmtNum(q.data.total_values)} distinct values</span>
      </div>
      {!q.data.groups.length && <Card><EmptyState icon={<User size={22} />} title="No personal values found" description="The Takeout has no autofill, account or login records." /></Card>}
      <div className="tk-profile">
        {q.data.groups.map((g) => {
          const vals = g.values.filter((v) => !f || v.value.toLowerCase().includes(f));
          if (!vals.length) return null;
          return (
            <Card key={g.kind} padding="none" className="tk-profile__group" as="section" aria-label={g.label}>
              <header className="tk-group-head">
                <span className="tk-kind-icon" aria-hidden="true">{KIND_ICON[g.kind]}</span>
                <h3 className="tk-group-head__title">{g.label}</h3>
                <Badge tone="neutral" variant="soft" size="sm">{vals.length}</Badge>
              </header>
              <div className="tk-pv-list">
                {vals.map((v) => <ProfileRow key={v.value} v={v} onOpen={open} />)}
              </div>
            </Card>
          );
        })}
      </div>
    </>
  );
}

function ProfileRow({ v, onOpen }: { v: ProfileValue; onOpen: (id: number) => void }) {
  const cid = useCaseId();
  const [more, setMore] = useState(false);
  const first = v.sources[0];
  return (
    <div className="tk-pv">
      <div className="tk-pv__main">
        <span className="tk-pv__value ui-mono">{v.value}</span>
        <CopyButton value={v.value} label={`Copy ${v.value}`} />
        {v.subtypes.filter(Boolean).slice(0, 3).map((st) => <Chip key={st} size="sm" tone="neutral">{st.replace(/_/g, ' ')}</Chip>)}
      </div>
      <div className="tk-pv__meta ui-small ui-muted ui-tnum">
        <span>{v.first_seen ? fmtRange(v.first_seen, v.last_seen) : 'time not recorded'}</span>
        <button type="button" className="tk-link" onClick={() => setMore((m) => !m)} aria-expanded={more}>
          {v.source_count} {v.source_count === 1 ? 'source' : 'sources'} · {v.products.join(', ')}
        </button>
        {first && <RowActions itemId={first.item_id} artifactId={first.artifact_id} title={`${v.kind}: ${v.value}`} />}
      </div>
      {more && (
        <ul className="tk-sources">
          {v.sources.map((s2) => (
            <li key={s2.artifact_id} className="ui-small">
              <button type="button" className="tk-link" onClick={() => onOpen(s2.item_id)}>{s2.item_name ?? `item ${s2.item_id}`}</button>
              <span className="ui-muted"> · {s2.label ?? s2.type} · artifact #{s2.artifact_id}</span>
              <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: s2.artifact_id }} defaultTitle={`${v.kind}: ${v.value}`} />
            </li>
          ))}
          {v.source_count > v.sources.length && <li className="ui-small ui-muted">… {v.source_count - v.sources.length} more</li>}
        </ul>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ journeys
function Strip({ items }: { items: Journey[] }) {
  const pts = items.flatMap((j) => [
    j.data.booked_at ? { t: Date.parse(j.data.booked_at), kind: 'booked' as const, j } : null,
    j.data.travel_date ? { t: Date.parse(j.data.travel_date + 'T12:00:00Z'), kind: 'travel' as const, j } : null,
  ]).filter((x): x is { t: number; kind: 'booked' | 'travel'; j: Journey } => !!x && !isNaN(x.t));
  if (pts.length < 1) return null;
  const lo = Math.min(...pts.map((p) => p.t)), hi = Math.max(...pts.map((p) => p.t));
  const span = Math.max(hi - lo, 86400000);
  const x = (t: number) => `${3 + ((t - lo) / span) * 94}%`;
  return (
    <Card padding="sm" className="tk-strip" aria-label="Journey timeline">
      <div className="tk-strip__track">
        {items.map((j) => {
          const a = j.data.booked_at ? Date.parse(j.data.booked_at) : NaN;
          const b = j.data.travel_date ? Date.parse(j.data.travel_date + 'T12:00:00Z') : NaN;
          if (isNaN(a) || isNaN(b)) return null;
          return <span key={`l${j.artifact_id}`} className="tk-strip__link" style={{ left: x(Math.min(a, b)), width: `${(Math.abs(b - a) / span) * 94}%` }} />;
        })}
        {pts.map((p, i) => (
          <Tooltip key={i} content={`${p.kind === 'booked' ? 'Booked / searched' : 'Travel date'}: ${p.j.data.from ?? '?'} → ${p.j.data.to ?? '?'} (${p.kind === 'booked' ? fmtDate(p.j.data.booked_at) : p.j.data.travel_date})`}>
            <span tabIndex={0} className={`tk-strip__dot tk-strip__dot--${p.kind}`} style={{ left: x(p.t) }} />
          </Tooltip>
        ))}
      </div>
      <div className="tk-strip__axis ui-micro ui-muted ui-tnum"><span>{fmtDayLong(new Date(lo).toISOString())}</span><span className="tk-strip__legend"><i className="tk-strip__dot tk-strip__dot--booked" /> booked <i className="tk-strip__dot tk-strip__dot--travel" /> travel date</span><span>{fmtDayLong(new Date(hi).toISOString())}</span></div>
    </Card>
  );
}

function Journeys({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const q = useQuery({ queryKey: qk.sub(cid, 'takeout', 'journeys', ev), queryFn: ({ signal }) => tkApi.journeys(cid, ev, signal) });
  const [openId, setOpenId] = useState<number | null>(null);
  if (q.isLoading) return <Loading label="Loading journeys" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const items = q.data.items;
  return (
    <>
      <Derived>{q.data.basis}</Derived>
      {!items.length ? <Card><EmptyState icon={<RouteIcon size={22} />} title="No journeys reconstructed" description="No travel fields (from/to city, departure, PNR …) were found in Chrome autofill." /></Card> : (
        <>
          <Strip items={items} />
          <Card padding="none">
            <div className="xa-tablewrap">
              <table className="xa-table tk-table">
                <thead><tr><th>Mode</th><th>Route</th><th>Travel date</th><th>Booked / searched</th><th>References</th><th>Travellers</th><th aria-label="Actions" /></tr></thead>
                <tbody>
                  {items.map((j) => {
                    const refs = Object.entries(j.data.refs ?? {}).flatMap(([k, vs]) => vs.map((v) => `${k.toUpperCase()} ${v}`));
                    return (
                      <Fragment key={j.artifact_id}>
                        <tr className="tk-click" onClick={() => setOpenId(openId === j.artifact_id ? null : j.artifact_id)} aria-expanded={openId === j.artifact_id}>
                          <td><Hint content={j.data.mode_basis ?? ''}><span className="tk-mode">{MODE_ICON[j.data.mode ?? ''] ?? <RouteIcon size={16} />}{j.data.mode ?? 'unknown'}</span></Hint></td>
                          <td><b>{j.data.from ?? '?'}</b> <span className="ui-muted">→</span> <b>{j.data.to ?? '?'}</b></td>
                          <td className="ui-tnum"><Hint content={`typed: “${j.data.travel_date_text ?? ''}”`}>{j.data.travel_date ?? j.data.travel_date_text ?? '—'}</Hint></td>
                          <td className="ui-tnum">{fmtDate(j.data.booked_at)}</td>
                          <td>{refs.map((r) => <span key={r} className="tk-ref"><span className="ui-mono">{r}</span><CopyButton value={r.split(' ').slice(1).join(' ')} label={`Copy ${r}`} /></span>)}</td>
                          <td className="ui-small">{j.data.travellers ?? '—'}</td>
                          <td><RowActions itemId={j.item_id} artifactId={j.artifact_id} title={j.title} /></td>
                        </tr>
                        {openId === j.artifact_id && (
                          <tr key={`s${j.artifact_id}`} className="tk-subrow">
                            <td colSpan={7}>
                              <div className="ui-micro ui-muted">Source autofill entries (session {fmtTime(j.data.session_start)}–{fmtTime(j.data.session_end)})</div>
                              <ul className="tk-sources">
                                {j.sources.map((s2) => (
                                  <li key={s2.artifact_id} className="ui-small"><span className="ui-tnum ui-muted">{fmtDate(s2.ts)}</span> <span className="ui-mono">{s2.field}</span> = <b>{s2.value}</b> <span className="ui-muted">#{s2.artifact_id}</span></li>
                                ))}
                              </ul>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </Card>
        </>
      )}
    </>
  );
}

// ------------------------------------------------------------------------------------------------ autofill
function Autofill({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const [cls, setCls] = useState('');
  const [q, setQ] = useState('');
  const params = { evidence_id: ev, cls: cls || undefined, q: q || undefined };
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'takeout', 'autofill', params),
    queryFn: ({ pageParam, signal }) => tkApi.autofill(cid, { ...params, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.items.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => r.data?.pages.flatMap((p) => p.items) ?? [], [r.data]);
  const classes = r.data?.pages[0]?.classes ?? {};
  const total = r.data?.pages[0]?.total ?? 0;
  const groups = useMemo(() => {
    const m = new Map<string, TkArtifact<AutofillData>[]>();
    rows.forEach((x) => { const k = x.data.class; if (!m.has(k)) m.set(k, []); m.get(k)!.push(x); });
    return CLASS_ORDER.filter((k) => m.has(k)).map((k) => [k, m.get(k)!] as const);
  }, [rows]);
  return (
    <>
      <div className="tk-toolbar">
        <SearchField size="sm" label="Search field or value" value={q} onChange={setQ} clearable />
        <div className="tk-chips" role="group" aria-label="Autofill classes">
          <Chip size="sm" selected={!cls} onClick={() => setCls('')}>All · {fmtNum(Object.values(classes).reduce((a, b) => a + b, 0))}</Chip>
          {CLASS_ORDER.filter((k) => classes[k]).map((k) => (
            <Chip key={k} size="sm" selected={cls === k} onClick={() => setCls(cls === k ? '' : k)}>{CLASS_LABEL[k]} · {classes[k]}</Chip>
          ))}
        </div>
      </div>
      <p className="ui-small ui-muted tk-note">Values the account holder typed into web forms (Chrome autofill). The class is <b>derived</b> from the field name and a validation of the value — hover a class for the rule.</p>
      {r.isLoading ? <Loading label="Loading autofill" /> : r.isError ? <Failed error={r.error} retry={() => r.refetch()} /> : !rows.length ? (
        <Card><EmptyState icon={<KeyRound size={22} />} title="No autofill entries" description={q || cls ? 'Nothing matches these filters.' : 'This Takeout has no Chrome autofill data.'} /></Card>
      ) : (
        <Card padding="none">
          <div className="xa-tablewrap">
            <table className="xa-table tk-table">
              <thead><tr><th>Field</th><th>Value</th><th>Type</th><th>First used</th><th>Last used</th><th className="is-num">Uses</th><th aria-label="Actions" /></tr></thead>
              {groups.map(([k, list]) => (
                <tbody key={k}>
                  <tr className="tk-grouprow"><th colSpan={7}>{CLASS_LABEL[k]} <span className="ui-muted">· {list.length}{classes[k] > list.length ? ` of ${classes[k]}` : ''}</span></th></tr>
                  {list.map((x) => (
                    <tr key={x.artifact_id}>
                      <td className="ui-mono tk-field ui-ellipsis" title={x.data.field}>{x.data.field}</td>
                      <td className="tk-value"><span className="tk-value__text">{x.data.value}</span><CopyButton value={x.data.value} label="Copy value" /></td>
                      <td><Hint content={x.data.basis}><Badge tone={k === 'payment' || k === 'credential_hint' ? 'warn' : k === 'travel' ? 'info' : 'neutral'} variant="soft" size="sm" caps={false}>{(x.data.subtype ?? CLASS_LABEL[k]).replace(/_/g, ' ')}</Badge></Hint></td>
                      <td className="ui-tnum ui-small">{fmtDate(x.data.first_used)}</td>
                      <td className="ui-tnum ui-small">{x.data.last_used !== x.data.first_used ? fmtDate(x.data.last_used) : <span className="ui-muted">—</span>}</td>
                      <td className="is-num">{x.data.use_count ?? '—'}</td>
                      <td><RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} /></td>
                    </tr>
                  ))}
                </tbody>
              ))}
            </table>
          </div>
          {r.hasNextPage && <div className="xa-center tk-more"><Button size="sm" onClick={() => r.fetchNextPage()} loading={r.isFetchingNextPage}>Load more ({fmtNum(total - rows.length)} remaining)</Button></div>}
        </Card>
      )}
    </>
  );
}

// ------------------------------------------------------------------------------------------------ activity
const ACTION_LABEL: Record<string, string> = { searched: 'Searched', watched: 'Watched', visited: 'Visited', viewed: 'Viewed', used: 'Used', payment: 'Payments', commented: 'Comments' };

function ActivityTab({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const open = useOpen();
  const [product, setProduct] = useState('');
  const [action, setAction] = useState('');
  const [q, setQ] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const params = { evidence_id: ev, product: product || undefined, action: action || undefined, q: q || undefined, date_from: from || undefined, date_to: to || undefined };
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'takeout', 'activity', params),
    queryFn: ({ pageParam, signal }) => tkApi.activity(cid, { ...params, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.items.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => r.data?.pages.flatMap((p) => p.items) ?? [], [r.data]);
  const first = r.data?.pages[0];
  const days = useMemo(() => {
    const out: { key: string; label: string; rows: TkArtifact[] }[] = [];
    rows.forEach((x) => {
      const k = dayKey(x.ts);
      if (!out.length || out[out.length - 1].key !== k) out.push({ key: k, label: fmtDayLong(x.ts), rows: [] });
      out[out.length - 1].rows.push(x);
    });
    return out;
  }, [rows]);
  return (
    <div className="tk-activity">
      <aside className="tk-facets" aria-label="Activity facets">
        <div className="ui-micro ui-muted">Product</div>
        <div className="tk-facet-list">
          <button type="button" className={`tk-facet${!product ? ' is-on' : ''}`} onClick={() => setProduct('')}>All products</button>
          {(first?.products ?? []).map((p) => (
            <button key={p.value} type="button" className={`tk-facet${product === p.value ? ' is-on' : ''}`} onClick={() => setProduct(product === p.value ? '' : p.value)}>
              <span className="ui-ellipsis">{p.value}</span><span className="ui-tnum ui-muted">{fmtNum(p.count)}</span>
            </button>
          ))}
        </div>
        <div className="ui-micro ui-muted">Action</div>
        <div className="tk-facet-list">
          <button type="button" className={`tk-facet${!action ? ' is-on' : ''}`} onClick={() => setAction('')}>All actions</button>
          {(first?.actions ?? []).map((a) => (
            <button key={a.value} type="button" className={`tk-facet${action === a.value ? ' is-on' : ''}`} onClick={() => setAction(action === a.value ? '' : a.value)}>
              <span>{ACTION_LABEL[a.value] ?? a.value}</span><span className="ui-tnum ui-muted">{fmtNum(a.count)}</span>
            </button>
          ))}
        </div>
      </aside>
      <div className="tk-activity__main">
        <div className="tk-toolbar">
          <SearchField size="sm" label="Search activity" value={q} onChange={setQ} clearable />
          <label className="xa-field xa-field--inline"><span className="ui-micro ui-muted">From</span><input className="xa-input xa-input--sm" type="date" value={from} onChange={(e) => setFrom(e.target.value)} aria-label="From date" /></label>
          <label className="xa-field xa-field--inline"><span className="ui-micro ui-muted">To</span><input className="xa-input xa-input--sm" type="date" value={to} onChange={(e) => setTo(e.target.value)} aria-label="To date" /></label>
          <span className="ui-small ui-muted">{fmtNum(first?.total ?? 0)} records</span>
        </div>
        {r.isLoading ? <Loading label="Loading activity" /> : r.isError ? <Failed error={r.error} retry={() => r.refetch()} /> : !rows.length ? (
          <Card><EmptyState icon={<Activity size={22} />} title="No activity" description="Nothing matches these filters." /></Card>
        ) : (
          <>
            {days.map((d) => (
              <Card key={d.key} padding="none" className="tk-day" as="section" aria-label={d.label}>
                <header className="tk-group-head"><h3 className="tk-group-head__title">{d.label}</h3><Badge tone="neutral" variant="soft" size="sm">{d.rows.length}</Badge></header>
                <RowList aria-label={`Activity on ${d.label}`}>
                  {d.rows.map((x) => {
                    const dd = x.data as Record<string, unknown>;
                    const url = s(dd.url);
                    return (
                      <ListRow
                        key={x.artifact_id}
                        dense
                        leading={<span className="tk-time ui-tnum">{fmtTime(x.ts)}</span>}
                        title={x.type === 'web.search' ? <><Search size={13} className="tk-inline-icon" /> {s(dd.query)}</> : s(dd.title) || x.title}
                        badge={<Badge tone={x.type === 'payment.transaction' ? 'warn' : x.type === 'web.search' ? 'info' : 'neutral'} variant="soft" size="sm" caps={false}>{s(dd.product)}</Badge>}
                        secondary={[...(Array.isArray(dd.subtitles) ? (dd.subtitles as string[]) : []), x.type === 'payment.transaction' ? `${s(dd.currency)} ${s(dd.amount)} · ${s(dd.counterparty)}` : '', s(dd.text)].filter(Boolean).join(' · ') || undefined}
                        tertiary={url ? <span onClick={(e) => e.stopPropagation()}><ExternalLinkButton href={url}>{url.length > 90 ? url.slice(0, 90) + '…' : url}</ExternalLinkButton></span> : undefined}
                        status={<RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} />}
                        onClick={() => open(x.item_id)}
                      />
                    );
                  })}
                </RowList>
              </Card>
            ))}
            {r.hasNextPage && <div className="xa-center"><Button size="sm" onClick={() => r.fetchNextPage()} loading={r.isFetchingNextPage}>Load more</Button></div>}
          </>
        )}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ places
function Places({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const open = useOpen();
  const [kind, setKind] = useState('');
  const q = useQuery({ queryKey: qk.sub(cid, 'takeout', 'places', ev, kind), queryFn: ({ signal }) => tkApi.places(cid, { evidence_id: ev, kind: kind || undefined, page_size: 1000 }, signal) });
  const c = q.data?.counts ?? {};
  const placeTxt = (p: PlaceRow['place']) => (p ? `near ${p.name} (${p.distance_km.toFixed(1)} km)${p.country ? `, ${p.country}` : ''}` : '');
  return (
    <>
      <div className="tk-toolbar">
        <PillTabs aria-label="Place kinds" size="sm" variant="outline" value={kind || 'all'} onChange={(v) => setKind(v === 'all' ? '' : v)}
          items={[{ id: 'all', label: 'All' }, { id: 'visit', label: 'Visits', count: c['location.visit'] ?? 0 }, { id: 'trip', label: 'Trips', count: c['location.trip'] ?? 0 }, { id: 'saved', label: 'Saved places', count: c['maps.place'] ?? 0 }]} />
        {q.data && <span className="ui-small ui-muted">{fmtNum(q.data.points.count)} raw location fixes stored{q.data.points.first ? ` (${fmtRange(q.data.points.first, q.data.points.last)})` : ''}</span>}
        <Button size="sm" variant="ghost" leadingIcon={<MapPinned size={15} />} onClick={() => nav(`/cases/${encodeURIComponent(cid)}/locations`)}>Open Locations page</Button>
      </div>
      {q.isLoading ? <Loading label="Loading places" /> : q.isError || !q.data ? <Failed error={q.error} retry={() => q.refetch()} /> : !q.data.items.length ? (
        <Card><EmptyState icon={<MapPin size={22} />} title="No visits or trips" description="No Location History / Timeline or saved places in this Takeout." /></Card>
      ) : (
        <Card padding="none">
          <RowList aria-label="Visits and trips">
            {q.data.items.map((x) => {
              const d = x.data as Record<string, unknown>;
              const isTrip = x.type === 'location.trip';
              const name = s(d.name) || s(d.address) || (x.place ? `Place near ${x.place.name}` : '') || 'Unnamed place';
              return (
                <ListRow
                  key={x.artifact_id}
                  dense
                  leading={<span className="tk-kind-icon">{isTrip ? <RouteIcon size={16} /> : x.type === 'maps.place' ? <MapPinned size={16} /> : <MapPin size={16} />}</span>}
                  title={isTrip ? `${s(d.mode).replace(/_/g, ' ').toLowerCase() || 'moving'} · ${((Number(d.distance_m) || 0) / 1000).toFixed(1)} km` : name}
                  badge={<Badge tone={isTrip ? 'info' : x.type === 'maps.place' ? 'lavender' : 'neutral'} variant="soft" size="sm" caps={false}>{isTrip ? 'Trip' : x.type === 'maps.place' ? 'Saved' : s(d.kind) === 'frequent_place' ? 'Frequent place' : 'Visit'}</Badge>}
                  metrics={[
                    <span key="t" className="ui-tnum">{x.ts ? `${fmtDayLong(x.ts)} ${fmtTime(x.ts)}` : 'no time'}</span>,
                    d.duration_min != null ? <span key="d">{Math.round(Number(d.duration_min))} min</span> : <span key="d" />,
                  ]}
                  secondary={isTrip ? `${placeTxt(x.place) || 'start ?'} → ${placeTxt(x.end_place) || 'end ?'}` : [s(d.address) !== name ? s(d.address) : '', placeTxt(x.place)].filter(Boolean).join(' · ')}
                  tertiary={d.lat != null ? <span className="xa-loc-coords" onClick={(e) => e.stopPropagation()}><span className="ui-mono">{s(d.lat)}, {s(d.lon)}</span><CopyButton value={`${s(d.lat)}, ${s(d.lon)}`} label="Copy coordinates" />{x.maps_url && <ExternalLinkButton href={x.maps_url}>Open in maps</ExternalLinkButton>}</span> : undefined}
                  status={<RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} />}
                  onClick={() => open(x.item_id)}
                />
              );
            })}
          </RowList>
          <p className="xa-footnote tk-pad">{q.data.place_basis}. Coordinates are shown exactly as recorded by Google.</p>
        </Card>
      )}
    </>
  );
}

// ------------------------------------------------------------------------------------------------ accounts
function Accounts({ ev }: { ev?: number }) {
  const cid = useCaseId();
  const q = useQuery({ queryKey: qk.sub(cid, 'takeout', 'accounts', ev), queryFn: ({ signal }) => tkApi.accounts(cid, ev, signal) });
  if (q.isLoading) return <Loading label="Loading logins" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const { logins, devices, info, extensions } = q.data;
  const d = (x: TkArtifact) => x.data as Record<string, unknown>;
  return (
    <>
      {info.map((x) => {
        const f = (d(x).fields ?? {}) as Record<string, string>;
        return (
          <Card key={x.artifact_id} title="Google Account" subtitle={x.item_name} padding="sm" action={<RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} />}>
            <dl className="tk-kv">
              {Object.entries(f).map(([k, v]) => (<div key={k} className="tk-kv__row"><dt className="ui-small ui-muted">{k}</dt><dd className="ui-small"><span className="ui-mono">{v}</span> <CopyButton value={v} label={`Copy ${k}`} /></dd></div>))}
            </dl>
          </Card>
        );
      })}
      <Card padding="none" className="tk-table-card">
        <div className="tk-table-card__head"><h3 className="ui-title">Logins and account access</h3><div className="ui-small ui-muted">{logins.length} records with IP address · place as recorded by Google</div></div>
        {!logins.length ? <p className="ui-small ui-muted tk-pad">No login / access-log records in this Takeout.</p> : (
          <div className="xa-tablewrap">
            <table className="xa-table tk-table">
              <thead><tr><th>Time</th><th>IP address</th><th>Device</th><th>Place (as recorded)</th><th>Service</th><th>Activity</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {logins.map((x) => (
                  <tr key={x.artifact_id}>
                    <td className="ui-tnum ui-small">{fmtDate(x.ts)}</td>
                    <td><span className="ui-mono">{s(d(x).ip)}</span> <CopyButton value={s(d(x).ip)} label="Copy IP" /></td>
                    <td className="ui-small"><Hint content={s(d(x).user_agent) || 'no user agent'}>{s(d(x).device) || '—'}</Hint></td>
                    <td className="ui-small">{[d(x).city, d(x).region, d(x).country].filter(Boolean).map(String).join(', ') || '—'}</td>
                    <td className="ui-small">{s(d(x).service) || '—'}</td>
                    <td className="ui-small">{s(d(x).activity_type) || '—'}</td>
                    <td><RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      <div className="tk-grid2">
        <Card padding="none" className="tk-table-card">
          <div className="tk-table-card__head"><h3 className="ui-title">Devices</h3><div className="ui-small ui-muted">Chrome sync devices</div></div>
          {!devices.length ? <p className="ui-small ui-muted tk-pad">None recorded.</p> : (
            <RowList aria-label="Devices">
              {devices.map((x) => (
                <ListRow key={x.artifact_id} dense leading={<span className="tk-kind-icon">{/phone|android|ios/i.test(s(d(x).device_type) + s(d(x).os)) ? <Smartphone size={16} /> : <Laptop size={16} />}</span>}
                  title={s(d(x).client_name) || s(d(x).device)} secondary={[d(x).manufacturer, d(x).model, d(x).os, d(x).chrome_version ? `Chrome ${d(x).chrome_version}` : ''].filter(Boolean).map(String).join(' · ')}
                  metrics={[<span key="t" className="ui-tnum">last updated {fmtDate(x.ts)}</span>]} status={<RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} />} />
              ))}
            </RowList>
          )}
        </Card>
        <Card padding="none" className="tk-table-card">
          <div className="tk-table-card__head"><h3 className="ui-title">Browser extensions</h3><div className="ui-small ui-muted">Installed in synced Chrome</div></div>
          {!extensions.length ? <p className="ui-small ui-muted tk-pad">None recorded.</p> : (
            <RowList aria-label="Extensions">
              {extensions.map((x) => (
                <ListRow key={x.artifact_id} dense title={s(d(x).name)} secondary={`id ${s(d(x).id)} · v${s(d(x).version)}${d(x).incognito_enabled ? ' · allowed in incognito' : ''}`}
                  badge={<Badge tone={d(x).enabled ? 'success' : 'neutral'} variant="soft" size="sm">{d(x).enabled ? 'Enabled' : 'Disabled'}</Badge>}
                  status={<RowActions itemId={x.item_id} artifactId={x.artifact_id} title={x.title} />} />
              ))}
            </RowList>
          )}
        </Card>
      </div>
    </>
  );
}

export default TakeoutPage;
