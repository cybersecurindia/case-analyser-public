// Route /cases/:caseId/socials — account data exports of social / messaging platforms (analyser/features/socials.py):
// accounts found (platform, identifiers, export date), then per account: overview (derived identifiers with their
// sources, export details, encrypted sources), messages (-> Conversations), contacts, logins / IPs, posts & searches,
// locations (-> Locations page). Every row opens its source and can be bookmarked.
import { useState, type ReactNode } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { AtSign, FileSearch, Lock, MapPin, MessagesSquare, Paperclip } from 'lucide-react';
import { Badge, Button, Card, EmptyState, IconButton, PillSelect, PillTabs, SearchField, Skeleton, SkeletonGroup, StatNumber } from '../../ui';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { CopyButton, Hint, PageHeader, fmtDate, tzSuffix, useTz } from '../extra/shared';
import { conversationHref } from '../extra/Conversations';
import { soApi, type Account, type Rec } from './api';
import '../extra/extra.css';
import '../phone/phone.css';
import './socials.css';

const TABS = [
  { id: 'overview', label: 'Account' },
  { id: 'messages', label: 'Messages' },
  { id: 'contacts', label: 'Contacts' },
  { id: 'logins', label: 'Logins & IPs' },
  { id: 'posts', label: 'Posts & searches' },
  { id: 'locations', label: 'Locations' },
] as const;
type TabId = (typeof TABS)[number]['id'];
const PAGE = 100;
const s = (v: unknown) => (v == null ? '' : Array.isArray(v) ? v.join(', ') : typeof v === 'object' ? JSON.stringify(v) : String(v));
const TYPE_LABEL: Record<string, string> = {
  'chat.message': 'Message', contact: 'Contact', 'social.connection': 'Connection', 'social.group': 'Group',
  'account.login': 'Login / session', 'account.device': 'Device', 'social.post': 'Post', 'social.comment': 'Comment',
  'social.search': 'Search', 'social.record': 'Record', 'media.gps': 'Location', 'social.account': 'Profile',
};
const ID_LABEL: Record<string, string> = { username: 'Username', name: 'Name', email: 'E-mail', phone: 'Phone', account_id: 'Account ID' };

export function accountLabel(a: Account): string {
  const id = a.identifiers;
  const main = id.username?.[0] ?? id.phone?.[0] ?? id.email?.[0] ?? id.name?.[0] ?? a.root_name;
  return `${a.platform} · ${main}`;
}

// ------------------------------------------------------------------------------------------------ helpers
function RowActions({ itemId, artifactId, title }: { itemId: number; artifactId: number; title: string }) {
  const cid = useCaseId();
  const nav = useNavigate();
  return (
    <span className="ph-actions" onClick={(e) => e.stopPropagation()}>
      <IconButton size="sm" variant="ghost" label="Open source file" icon={<FileSearch size={15} />} onClick={() => nav(analyseHref(cid, { item: itemId }))} />
      <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: artifactId }} defaultTitle={title} />
    </span>
  );
}
function When({ iso, basis }: { iso: string | null | undefined; basis?: string }) {
  if (!iso) return <span className="ui-muted">—</span>;
  const t = <span className="ui-tnum">{fmtDate(iso, { seconds: true })}</span>;
  return basis ? <Hint content={basis}>{t}</Hint> : t;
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
export function SocialsPage() {
  useTz();
  const cid = useCaseId();
  const [sp, setSp] = useSearchParams();
  const tab = (TABS.some((t) => t.id === sp.get('tab')) ? sp.get('tab') : 'overview') as TabId;
  const set = (k: string, v: string | undefined) => {
    const n = new URLSearchParams(sp);
    if (v) n.set(k, v); else n.delete(k);
    if (k === 'account') n.delete('tab');
    setSp(n, { replace: true });
  };
  const q = useQuery({ queryKey: qk.sub(cid, 'socials', 'accounts'), queryFn: ({ signal }) => soApi.accounts(cid, signal) });
  const accs = q.data?.items ?? [];
  const acc = accs.find((a) => a.key === sp.get('account')) ?? accs[0];

  return (
    <div className="xa-page ph-page so-page ui-scroll">
      <PageHeader
        eyebrow="Account data exports"
        title={acc ? accountLabel(acc) : 'Social and messaging accounts'}
        subtitle={acc ? <>{acc.root_name} · {acc.export_date ? `exported ${acc.export_date}` : 'export date not recorded'}{acc.evidence_label ? ` · ${acc.evidence_label}` : ''}</> : 'Facebook, Instagram, WhatsApp, X, Snapchat, Telegram, Apple Messages and Signal exports found in the case'}
        actions={accs.length > 1 ? (
          <PillSelect label="Account" size="sm" value={acc?.key ?? ''} onChange={(v) => set('account', v || undefined)}
            options={accs.map((a) => ({ value: a.key, label: `${accountLabel(a)} (${a.root_name})` }))} />
        ) : undefined}
      />
      {q.isLoading ? <Loading label="Loading accounts" /> : q.isError ? <Failed error={q.error} retry={() => q.refetch()} /> : !acc ? (
        <Card>
          <EmptyState icon={<AtSign size={22} />} title="No account data exports in this case"
            description="Add the folder or ZIP of a platform export — Facebook / Instagram “Download your information” (JSON or HTML), a WhatsApp account report, an X archive, Snapchat “My Data”, a Telegram Desktop export, an Apple Messages chat.db or a Signal backup. They are recognised by their content, whatever the file names." />
        </Card>
      ) : (
        <>
          <AccountsTable accs={accs} current={acc.key} pick={(k) => set('account', k)} note={q.data!.derived_note} />
          <div className="ph-tabs">
            <PillTabs aria-label="Account views" size="sm" value={tab} onChange={(id) => set('tab', id === 'overview' ? undefined : id)}
              items={TABS.map((t) => ({ id: t.id, label: t.id !== 'overview' && acc.counts[t.id] ? `${t.label} · ${fmtNum(acc.counts[t.id])}` : t.label }))} />
            <span className="ui-small ui-muted">Times in {tzSuffix()}</span>
          </div>
          {tab === 'overview' && <Overview key={acc.key} acc={acc} go={(t) => set('tab', t)} />}
          {tab === 'messages' && <MessagesTab key={acc.key} acc={acc} />}
          {tab === 'contacts' && <RecordsTab key={`c${acc.key}`} acc={acc} tab="contacts" title="Contacts, friends, followers and groups" cols={CONTACT_COLS} />}
          {tab === 'logins' && <RecordsTab key={`l${acc.key}`} acc={acc} tab="logins" title="Logins, sessions and IP addresses" cols={LOGIN_COLS} />}
          {tab === 'posts' && <RecordsTab key={`p${acc.key}`} acc={acc} tab="posts" title="Posts, comments and searches" cols={POST_COLS} />}
          {tab === 'locations' && <RecordsTab key={`g${acc.key}`} acc={acc} tab="locations" title="Locations" cols={LOC_COLS}
            extra={<Link className="ph-link ui-small" to={`/cases/${encodeURIComponent(cid)}/locations`}><MapPin size={14} /> Open on the Locations page</Link>} />}
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ accounts table
function AccountsTable({ accs, current, pick, note }: { accs: Account[]; current: string; pick: (k: string) => void; note: string }) {
  return (
    <TableCard title="Accounts found" sub={`${accs.length} account export${accs.length === 1 ? '' : 's'} · ${note}`}>
      <div className="xa-tablewrap so-accounts-wrap">
        <table className="xa-table ph-table so-accounts">
          <thead><tr><th>Platform</th><th>Identifiers</th><th>Export</th><th className="is-num">Records</th><th>First – last record</th></tr></thead>
          <tbody>
            {accs.map((a) => (
              <tr key={a.key} className={a.key === current ? 'is-selected' : undefined} onClick={() => pick(a.key)} aria-selected={a.key === current}>
                <td><button type="button" className="so-linkbtn" onClick={() => pick(a.key)}><b>{a.platform}</b></button>{a.encrypted.length ? <> <Badge size="sm" variant="soft" tone="warn"><Lock size={11} /> {a.encrypted.length} encrypted</Badge></> : null}</td>
                <td className="ui-small">{Object.entries(a.identifiers).flatMap(([k, vs]) => vs.slice(0, 2).map((v) => <span key={k + v} className="so-id"><span className="ui-muted">{ID_LABEL[k] ?? k}</span> {v}</span>))}{!Object.keys(a.identifiers).length ? <span className="ui-muted">not recorded</span> : null}</td>
                <td className="ui-small"><span className="ui-mono">{a.root_name}</span>{a.export_date ? <div><Hint content={a.export_date_basis ?? ''}><span>exported {a.export_date}</span></Hint></div> : null}</td>
                <td className="is-num">{fmtNum(a.records)}</td>
                <td className="ui-small">{a.first ? <><When iso={a.first} /> – <When iso={a.last} /></> : <span className="ui-muted">—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </TableCard>
  );
}

// ------------------------------------------------------------------------------------------------ overview
function Overview({ acc, go }: { acc: Account; go: (t: string) => void }) {
  const cid = useCaseId();
  const p = useQuery({ queryKey: qk.sub(cid, 'socials', 'profile', acc.key), queryFn: ({ signal }) => soApi.profile(cid, acc.key, signal) });
  const tiles = (Object.entries(acc.counts) as [string, number][]).filter(([, n]) => n > 0);
  return (
    <div className="ph-grid">
      <Card title="Identifiers" subtitle="Names, handles, e-mails, phones, IPs and devices recorded for this account" padding="sm">
        {p.isLoading ? <Skeleton lines={4} /> : p.isError || !p.data ? <p className="ui-small ui-muted">Could not load the profile.</p> : !p.data.groups.length ? <p className="ui-small ui-muted">No identifiers recorded in this export.</p> : (
          <>
            <dl className="ph-kv">
              {p.data.groups.map((g) => (
                <div key={g.kind} className="ph-kv__row"><dt className="ui-small ui-muted">{g.label}</dt>
                  <dd className="ui-small">{g.values.slice(0, 12).map((v) => (
                    <span key={v.value} className="ph-mono">
                      <Hint content={`${v.count} record${v.count === 1 ? '' : 's'}${v.first_seen ? ` · first ${fmtDate(v.first_seen)}` : ''}${v.last_seen ? ` · last ${fmtDate(v.last_seen)}` : ''} · from ${v.sources.map((x) => x.label).slice(0, 3).join('; ')}`}>
                        <span className={g.kind === 'ip' || g.kind === 'phone' || g.kind === 'account_id' ? 'ui-mono' : undefined}>{v.value}</span>
                      </Hint>
                      <CopyButton value={v.value} label={`Copy ${g.label}`} />
                    </span>
                  ))}{g.values.length > 12 ? <span className="ui-muted">+{g.values.length - 12} more</span> : null}</dd></div>
              ))}
            </dl>
            <Derived>{p.data.basis}</Derived>
          </>
        )}
      </Card>
      <Card title="Export" subtitle="Where the export sits in the evidence" padding="sm">
        <dl className="ph-kv">
          <div className="ph-kv__row"><dt className="ui-small ui-muted">Platform</dt><dd className="ui-small">{acc.platform}</dd></div>
          <div className="ph-kv__row"><dt className="ui-small ui-muted">Export folder</dt><dd className="ui-small"><span className="ui-mono so-break">{acc.root}</span></dd></div>
          <div className="ph-kv__row"><dt className="ui-small ui-muted">Export date</dt><dd className="ui-small">{acc.export_date ? <Hint content={acc.export_date_basis ?? ''}><span>{acc.export_date} <Badge size="sm" variant="soft" tone="lavender">derived</Badge></span></Hint> : <span className="ui-muted">not recorded</span>}</dd></div>
          <div className="ph-kv__row"><dt className="ui-small ui-muted">Evidence</dt><dd className="ui-small">{acc.evidence_label ?? `#${acc.evidence_id}`}</dd></div>
          <div className="ph-kv__row"><dt className="ui-small ui-muted">Records</dt><dd className="ui-small">{fmtNum(acc.records)} from {fmtNum(acc.items)} file{acc.items === 1 ? '' : 's'}</dd></div>
          <div className="ph-kv__row"><dt className="ui-small ui-muted">Period</dt><dd className="ui-small">{acc.first ? <><When iso={acc.first} /> – <When iso={acc.last} /></> : <span className="ui-muted">—</span>}</dd></div>
        </dl>
      </Card>
      {acc.encrypted.length ? (
        <Card title="Encrypted sources" subtitle="Recognised but not readable without a key or passphrase" padding="sm">
          {acc.encrypted.map((e) => (
            <div key={e.item_id} className="so-enc">
              <Badge size="sm" variant="soft" tone="warn"><Lock size={11} /> Encrypted</Badge>
              <div className="ui-small"><Link className="ph-link" to={analyseHref(cid, { item: e.item_id })}>{e.name ?? `item ${e.item_id}`}</Link>
                {e.detail ? <div className="ui-muted">{e.detail}</div> : null}{e.note ? <div>{e.note}</div> : null}</div>
            </div>
          ))}
        </Card>
      ) : null}
      <Card title="Records" subtitle="Click a tile to open the view" padding="sm">
        {tiles.length ? (
          <div className="ph-tiles">
            {tiles.map(([t, n]) => (
              <button key={t} type="button" className="ph-tile" onClick={() => go(t)}>
                <StatNumber value={fmtNum(n)} size="s" label={TABS.find((x) => x.id === t)?.label ?? t} labelPosition="below" />
              </button>
            ))}
          </div>
        ) : <p className="ui-small ui-muted">No records decoded.</p>}
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ messages
function MessagesTab({ acc }: { acc: Account }) {
  const cid = useCaseId();
  const q = useQuery({ queryKey: qk.sub(cid, 'socials', 'convs', acc.key), queryFn: ({ signal }) => soApi.conversations(cid, acc.key, signal) });
  if (q.isLoading) return <Loading label="Loading chats" />;
  if (q.isError || !q.data) return <Failed error={q.error} retry={() => q.refetch()} />;
  const items = q.data.items;
  return (
    <TableCard title="Chats and message threads" sub={`${items.length} thread${items.length === 1 ? '' : 's'} · opens in Conversations (communication graph included)`}>
      {!items.length ? <p className="ui-small ui-muted ph-pad">No messages in this export.</p> : (
        <div className="xa-tablewrap">
          <table className="xa-table ph-table">
            <thead><tr><th>Chat</th><th>Participants</th><th className="is-num">Messages</th><th>First</th><th>Last</th><th /></tr></thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.key}>
                  <td><b>{c.chat}</b>{c.chat_type === 'group' ? <> <Badge size="sm" variant="soft" tone="neutral">Group</Badge></> : null}{c.with_attachments ? <> <Badge size="sm" variant="soft" tone="neutral"><Paperclip size={11} /> {c.with_attachments}</Badge></> : null}</td>
                  <td className="ui-small">{c.participants.filter(Boolean).slice(0, 4).join(', ')}{c.participants.length > 4 ? ' …' : ''}</td>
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

// ------------------------------------------------------------------------------------------------ record tables
type Col = { label: string; cell: (r: Rec) => ReactNode };
const D = (...ks: string[]) => (r: Rec) => { const v = ks.map((k) => s(r.data[k])).find(Boolean); return v || <span className="ui-muted">—</span>; };
const Mono = (...ks: string[]) => (r: Rec) => { const v = ks.map((k) => s(r.data[k])).find(Boolean); return v ? <span className="ui-mono ui-small">{v}</span> : <span className="ui-muted">—</span>; };
const T = (r: Rec) => <When iso={r.ts} basis={r.data.ts_raw ? `Recorded: ${s(r.data.ts_raw)}${r.data.time_basis ? ` (${s(r.data.time_basis)})` : ''}` : undefined} />;
const Kind = (r: Rec) => <Badge size="sm" variant="soft" tone="neutral">{TYPE_LABEL[r.type] ?? r.type}</Badge>;
const CONTACT_COLS: Col[] = [
  { label: 'Name', cell: (r) => <b>{s(r.data.name) || s(r.data.username) || s(r.data.subject) || '(no name)'}</b> }, { label: 'Kind', cell: Kind },
  { label: 'Phone / handle', cell: Mono('phones', 'username', 'href', 'group_id') }, { label: 'Relation', cell: D('relation', 'role', 'size') }, { label: 'Since', cell: T },
];
const LOGIN_COLS: Col[] = [
  { label: 'Time', cell: T }, { label: 'IP address', cell: (r) => r.data.ip ? <span className="ph-mono"><span className="ui-mono ui-small">{s(r.data.ip)}</span><CopyButton value={s(r.data.ip)} label="Copy IP" /></span> : <span className="ui-muted">—</span> },
  { label: 'Action', cell: D('action', 'status') }, { label: 'Device / user agent', cell: (r) => <span className="ph-ellipsis"><Hint content={s(r.data.user_agent) || s(r.data.device)}><span>{s(r.data.device) || s(r.data.user_agent) || '—'}</span></Hint></span> },
  { label: 'Place', cell: D('place', 'country') },
];
const POST_COLS: Col[] = [
  { label: 'Time', cell: T }, { label: 'Kind', cell: Kind },
  { label: 'Text', cell: (r) => <span className="ph-ellipsis"><Hint content={s(r.data.text) || s(r.data.query) || r.title}><span>{s(r.data.text) || s(r.data.query) || r.title}</span></Hint></span> },
  { label: 'Context', cell: D('context', 'reply_to', 'section') },
];
const LOC_COLS: Col[] = [
  { label: 'Time', cell: T }, { label: 'Latitude, longitude', cell: (r) => <span className="ui-mono ui-small">{Number(r.data.lat).toFixed(5)}, {Number(r.data.lon).toFixed(5)}</span> },
  { label: 'Label', cell: D('label', 'source') }, { label: 'Accuracy', cell: (r) => (r.data.accuracy_m != null ? `± ${s(r.data.accuracy_m)} m` : '—') },
];

function RecordsTab({ acc, tab, title, cols, extra }: { acc: Account; tab: string; title: string; cols: Col[]; extra?: ReactNode }) {
  const cid = useCaseId();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [kind, setKind] = useState('');
  const [page, setPage] = useState(1);
  const params = { account: acc.key, tab, type: kind || undefined, q: query, page, page_size: PAGE };
  const q = useQuery({ queryKey: qk.sub(cid, 'socials', 'records', params), queryFn: ({ signal }) => soApi.records(cid, params, signal) });
  const facets = Object.entries(q.data?.facets ?? {});
  return (
    <TableCard title={title} sub={q.data ? `${fmtNum(q.data.total)} records` : undefined}
      actions={<>
        {extra}
        <SearchField size="sm" variant="soft" label="Filter records" placeholder="Filter" value={text} onChange={setText} onSubmit={(v) => { setQuery(v); setPage(1); }} />
        {facets.length > 1 || kind ? <PillSelect label="Kind" size="sm" value={kind} onChange={(v) => { setKind(v); setPage(1); }}
          options={[{ value: '', label: 'All kinds' }, ...facets.map(([k, n]) => ({ value: k, label: `${TYPE_LABEL[k] ?? k} · ${n}` }))]} /> : null}
      </>}>
      {q.isLoading ? <div className="ph-pad"><Skeleton lines={4} /></div> : q.isError || !q.data ? <Failed error={q.error} retry={() => q.refetch()} /> : !q.data.items.length ? <p className="ui-small ui-muted ph-pad">No records match.</p> : (
        <>
          <div className="xa-tablewrap">
            <table className="xa-table ph-table">
              <thead><tr>{cols.map((c) => <th key={c.label}>{c.label}</th>)}<th aria-label="Files" /><th aria-label="Actions" /></tr></thead>
              <tbody>
                {q.data.items.map((r) => (
                  <tr key={r.artifact_id}>
                    {cols.map((c) => <td key={c.label} className="ui-small">{c.cell(r)}</td>)}
                    <td><Linked items={r.linked_items} /></td>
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
function Linked({ items }: { items?: Rec['linked_items'] }) {
  const cid = useCaseId();
  if (!items?.length) return null;
  return <span className="ph-wrap">{items.map((x) => <Hint key={x.item_id} content={`${x.path} — found by ${x.basis}`}><Link className="ph-link ui-small" to={analyseHref(cid, { item: x.item_id })}><Paperclip size={13} />{x.name}</Link></Hint>)}</span>;
}
