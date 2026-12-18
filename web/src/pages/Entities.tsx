import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { TextSearch } from 'lucide-react';
import { ArrowUpRight, AtSign, Bitcoin, CreditCard, Fingerprint, Globe, Landmark, Link2, Network, Phone, User, Waypoints } from 'lucide-react';
import { api } from '../api/client';
import type { EntityRow } from '../api/types';
import { displayPath, fmtBytes, fmtDate, fmtNum } from '../lib/format';
import { qk, useCaseId, useDebounced } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import {
  AvatarStack, Badge, Button, EmptyState, IconButton, ListRow, PillSelect, PillTabs, RowList, SearchField, Skeleton, SkeletonGroup,
} from '../ui';
import { BookmarkButton } from '../features';
import { WordStatsDialog, XlsxButton } from '../features/exports';
import { IntelSeenChip } from '../features/intel';
import { CategoryIcon } from '../components/CategoryIcon';
import { statusBadge } from '../components/ResultsTable';
import { useEntityMenu, useItemMenu } from '../examine/itemMenu';
import '../components/DetailPane.css';
import { PII_ENTITY_LABELS } from '../lib/entityLabels';
import './ExaminerLists.css';

export const ENTITY_LABELS: Record<string, string> = {
  person: 'People', email: 'Email addresses', phone: 'Phone numbers', url: 'URLs', domain: 'Domains', ip: 'IP addresses',
  iban: 'IBANs', card: 'Card numbers', btc: 'Bitcoin', eth: 'Ethereum',
  ...PII_ENTITY_LABELS, // features/pii/labels.ts when present (lib/entityLabels.ts)
};
const ENTITY_ICON: Record<string, JSX.Element> = {
  person: <User />, email: <AtSign />, phone: <Phone />, url: <Link2 />, domain: <Globe />, ip: <Network />, iban: <Landmark />, card: <CreditCard />, btc: <Bitcoin />, eth: <Waypoints />,
};
const MONO = new Set(['iban', 'card', 'btc', 'eth', 'ip', 'phone']);
const PAGE = 100;
const custodiansOf = (e: EntityRow): string[] => (Array.isArray(e.custodians) ? e.custodians : e.custodians ? String(e.custodians).split(/,\s*/) : []);

export function connectionsHref(cid: string, q: { entity?: number; item?: number }) {
  return `/cases/${encodeURIComponent(cid)}/connections?${q.entity != null ? `entity=${q.entity}` : `item=${q.item}`}`;
}

function EntityDrawer({ id, onClose }: { id: number; onClose: () => void }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'entity', id), queryFn: () => api.entity(cid, id) });
  const itemMenu = useItemMenu({ onOpen: (iid) => nav(analyseHref(cid, { filters: { entity: [id] }, item: iid })) });
  const e = data?.entity;
  const [terms, setTerms] = useState(false);
  return (
    <aside className="ax-drawer" aria-label="Entity detail">
      <header className="ax-drawer__head">
        <div className="ax-drawer__top">
          <span className="ax-rowlead" aria-hidden>{ENTITY_ICON[e?.type ?? ''] ?? <Fingerprint />}</span>
          <div className="ax-drawer__titles">
            <Badge tone="lavender" variant="soft" size="sm">{e ? ENTITY_LABELS[e.type] ?? e.type : '…'}</Badge>
            <h2 className={e && MONO.has(e.type) ? 'ax-ent-value' : undefined}>{e?.display ?? <Skeleton width={180} />}</h2>
          </div>
          <IconButton glyph="close" label="Close" variant="soft" size="sm" onClick={onClose} />
        </div>
        <div className="ax-stats">
          <div className="ax-stat"><b className="ui-tnum">{fmtNum(e?.items ?? 0)}</b><span>items</span></div>
          <div className="ax-stat"><b className="ui-tnum">{fmtNum(e?.hits ?? 0)}</b><span>occurrences</span></div>
          {e && custodiansOf(e).length > 0 && <div className="ax-stat"><AvatarStack people={custodiansOf(e).map((n) => ({ name: n }))} size="sm" label="Custodians" /><span>{custodiansOf(e).join(', ')}</span></div>}
        </div>
        <div className="ax-drawer__actions">
          <Button size="sm" variant="primary" trailingIcon={<ArrowUpRight size={14} />} onClick={() => nav(analyseHref(cid, { filters: { entity: [id] } }))}>Open in Analyse</Button>
          <Button size="sm" variant="secondary" leadingIcon={<Network size={14} />} onClick={() => nav(connectionsHref(cid, { entity: id }))}>Show connections</Button>
          <BookmarkButton caseId={cid} target={{ kind: 'entity', entity_id: id }} defaultTitle={e?.display} />
          <Button size="sm" variant="ghost" leadingIcon={<TextSearch size={14} />} onClick={() => setTerms(true)}>Terms</Button>
        </div>
        <WordStatsDialog open={terms} onClose={() => setTerms(false)} cid={cid} request={{ entity_id: id }} title={`Term statistics — items containing ${e?.display ?? 'this entity'}`} />
      </header>
      <div className="ax-drawer__body">
        <div className="ui-micro ax-faint" style={{ marginBottom: 8 }}>Items containing this</div>
        {isLoading ? <SkeletonGroup>{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} width={`${60 + i * 5}%`} />)}</SkeletonGroup> : (
          <div className="ax-mini" role="list">
            {(data?.items || []).map((it) => (
              <button type="button" role="listitem" key={it.id} className="ax-mini__row" title={displayPath(it.vpath)}
                onClick={() => nav(analyseHref(cid, { filters: { entity: [id] }, item: it.id }))} onContextMenu={(ev) => itemMenu(ev, it)}>
                <CategoryIcon category={it.category} size={13} />
                <span className="ax-mini__text"><span className="ax-mini__name">{it.email?.subject || it.name}</span><span className="ax-mini__path">{displayPath(it.vpath)}</span></span>
                {statusBadge(it.status)}
                <span className="ax-mini__size ui-tnum" style={{ textAlign: 'right' }}>{fmtDate(it.doc_time || it.mtime, { seconds: false, zone: false })}<br />{fmtBytes(it.size)}</span>
              </button>
            ))}
          </div>
        )}
      </div>
    </aside>
  );
}

export default function Entities() {
  const cid = useCaseId();
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const type = params.get('type') || '';
  const [q, setQ] = useState(params.get('q') || '');
  const dq = useDebounced(q, 250);
  const [page, setPage] = useState(1);
  const [sort, setSort] = useState<'items' | 'value'>('items');
  const [open, setOpen] = useState<number | null>(null);
  const emenu = useEntityMenu();
  const { data, isLoading, isFetching } = useQuery({
    queryKey: qk.sub(cid, 'entities', type, dq, page, sort),
    queryFn: () => api.entities(cid, { type: type || undefined, q: dq || undefined, page, page_size: PAGE, sort }),
    placeholderData: (p) => p,
  });
  useEffect(() => { setPage(1); }, [type, dq, sort]);
  const totalAll = (data?.types || []).reduce((s, t) => s + t.count, 0);
  const total = data?.total ?? 0;
  const toAnalyse = (id: number) => nav(analyseHref(cid, { filters: { entity: [id] } }));
  return (
    <div className="ax-page">
      <header className="ax-page__head">
        <div className="ax-page__titles">
          <h1 className="ax-page__title">Entities</h1>
          <span className="ax-page__sub">Identifiers extracted from text — people, emails, phones, accounts, crypto wallets. Click a row for its items; ↗ opens them in Analyse.</span>
        </div>
      </header>
      <div className="ax-typetabs">
        <PillTabs aria-label="Entity type" size="sm" value={type || 'all'} onChange={(t) => { setParams(t === 'all' ? {} : { type: t }); setOpen(null); }}
          items={[{ id: 'all', label: 'All', count: fmtNum(totalAll) }, ...(data?.types || []).map((t) => ({ id: t.value, label: ENTITY_LABELS[t.value] ?? t.label ?? t.value, icon: ENTITY_ICON[t.value], count: fmtNum(t.count) }))]} />
      </div>
      <div className="ax-page__body" style={{ ['--ax-right' as string]: '440px' }}>
        <section className="ax-main" aria-label="Entities">
          <div className="ax-listhead">
            <SearchField variant="soft" size="sm" placeholder="Filter values…" label="Filter entity values" value={q} onChange={setQ} />
            <span className="ax-resbar__meta ui-tnum"><b>{fmtNum(total)}</b> {type ? (ENTITY_LABELS[type] ?? type).toLowerCase() : 'entities'}{isFetching && <span className="ax-faint"> · loading…</span>}</span>
            <span className="ax-resbar__tools">
              <PillSelect label="Sort" size="sm" value={sort} onChange={(v) => setSort(v as 'items' | 'value')} options={[{ value: 'items', label: 'Most items' }, { value: 'value', label: 'A–Z' }]} />
              <XlsxButton cid={cid} kind="entities" params={{ type: type ? [type] : undefined, q: dq || undefined }} title="All entities matching the current type / filter to Excel (items, hits, custodians, first / last seen)" />
            </span>
          </div>
          <div className="ax-scroll">
            {isLoading ? <SkeletonGroup className="ax-listskel">{Array.from({ length: 8 }, (_, i) => <div key={i} className="ax-skelrow"><Skeleton variant="rect" width={30} height={30} /><div className="ax-skelrow__lines"><Skeleton width="45%" /><Skeleton width="25%" /></div></div>)}</SkeletonGroup>
              : !data?.items.length ? <EmptyState icon={<Fingerprint />} title="No entities" description={dq ? 'Nothing matches that filter.' : 'No identifiers were extracted yet.'} /> : (
                <RowList aria-label="Entities" className="ent-list">
                  {data.items.map((e) => {
                    const cust = custodiansOf(e);
                    return (
                      <ListRow key={e.id} dense selected={open === e.id} className={`ent-row ax-erow ${MONO.has(e.type) ? 'is-mono' : ''}`}
                        leading={<span className="ax-rowlead" aria-hidden>{ENTITY_ICON[e.type] ?? <Fingerprint />}</span>}
                        title={<span title={e.display}>{e.display}</span>}
                        badge={<Badge tone="lavender" variant="soft" size="sm">{e.type}</Badge>}
                        adornment={<IntelSeenChip caseId={cid} entityId={e.id} />}
                        metrics={[<span title="Items containing this"><b>{fmtNum(e.items)}</b> items</span>, <span className="ax-faint" title="Occurrences">{fmtNum(e.hits)}×</span>,
                          <IconButton size="sm" variant="ghost" label="Show items in Analyse" glyph="arrow" onClick={(ev) => { ev.stopPropagation(); toAnalyse(e.id); }} />]}
                        secondary={ENTITY_LABELS[e.type] ?? e.type}
                        tertiary={cust.length ? <span className="ax-cust"><AvatarStack people={cust.map((n) => ({ name: n }))} size={20} max={4} label="Custodians" /><span>{cust.join(', ')}</span></span> : <span className="ax-faint">No custodian</span>}
                        onClick={() => setOpen(e.id)} onDoubleClick={() => toAnalyse(e.id)}
                        onContextMenu={(ev) => { setOpen(e.id); emenu(ev, e); }} />
                    );
                  })}
                </RowList>
              )}
          </div>
          {total > PAGE && (
            <div className="ax-pager">
              <span className="ui-tnum">{fmtNum((page - 1) * PAGE + 1)}–{fmtNum(Math.min(total, page * PAGE))} of {fmtNum(total)}</span>
              <IconButton glyph="prev" size="sm" variant="outline" label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)} />
              <IconButton glyph="next" size="sm" variant="outline" label="Next page" disabled={page * PAGE >= total} onClick={() => setPage(page + 1)} />
            </div>
          )}
        </section>
        {open != null ? <EntityDrawer id={open} onClose={() => setOpen(null)} /> : (
          <div className="ax-drawer is-empty"><EmptyState icon={<Fingerprint />} title="Select an entity" description="See every item that contains it, who holds it, and jump to Analyse or the connections graph." /></div>
        )}
      </div>
    </div>
  );
}
