import { useEffect, useState } from 'react';
import { XlsxButton } from '../features/exports';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowUpRight, Bookmark as BookmarkIcon, Star, Tag as TagIcon, Box, CalendarDays, Contact, Database, Download, Globe, History, MapPin, MessageSquare, ScrollText, Search as SearchIcon,
} from 'lucide-react';
import { api } from '../api/client';
import type { Artifact } from '../api/types';
import { fmtDate, fmtNum, useTzDisplay } from '../lib/format';
import { qk, useCaseId, useDebounced } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { Badge, Button, EmptyState, IconButton, ListRow, NavTree, RowList, SearchField, Skeleton, SkeletonGroup } from '../ui';
import { BookmarkButton } from '../features';
import { ArtifactTagButton, ArtifactTagDialog, RecordTagChips, RecordTagFilter, useStarRecords, type ArtifactQuery, type RecordTag } from '../features/artifacttags';
import { useToast } from '../components/ui';
import { TimeBasisMark } from '../features/tz';
import { StarButton } from '../features/keyevidence';
import { CategoryIcon } from '../components/CategoryIcon';
import { SEP, useContextMenu } from '../components/Menu';
import { copyItem, openItemWindow } from '../examine/itemMenu';
import '../components/DetailPane.css';
import './ExaminerLists.css';

const TYPE_LABEL: Record<string, string> = {
  'web.visit': 'Web visits', 'web.download': 'Downloads', 'web.search': 'Web searches', 'web.bookmark': 'Bookmarks', 'chat.message': 'Chat messages',
  contact: 'Contacts', 'calendar.event': 'Calendar events', 'media.gps': 'GPS locations', 'db.table': 'Database tables', 'log.event': 'Log events',
};
const TYPE_ICON: Record<string, JSX.Element> = {
  'web.visit': <History />, 'web.download': <Download />, 'web.search': <SearchIcon />, 'web.bookmark': <BookmarkIcon />, 'chat.message': <MessageSquare />,
  contact: <Contact />, 'calendar.event': <CalendarDays />, 'media.gps': <MapPin />, 'db.table': <Database />, 'log.event': <ScrollText />,
};
const PAGE = 100;
type TA = Artifact & { tags?: RecordTag[] };
const tagsOf = (a: Artifact) => (a as TA).tags;

/** Conversation key per docs/FEATURES_B1.md §5: "<item_id>:<chat>" (chat URL-encoded). */
export function conversationHref(cid: string, a: Artifact): string | null {
  const chat = a.type === 'chat.message' && a.data && typeof a.data.chat === 'string' ? a.data.chat : null;
  if (chat == null) return null;
  return `/cases/${encodeURIComponent(cid)}/conversations/${a.item_id}:${encodeURIComponent(chat)}?around=${a.id}`;
}

/** One-line summary of the record for the list row. */
function summary(a: Artifact): string {
  const d = (a.data || {}) as Record<string, unknown>;
  const s = (k: string) => (d[k] == null ? '' : String(d[k]));
  switch (a.type) {
    case 'chat.message': return [s('app'), s('chat') && `chat “${s('chat')}”`].filter(Boolean).join(' · ');
    case 'web.visit': case 'web.bookmark': case 'web.download': return s('url') || s('target') || s('path');
    case 'media.gps': return typeof d.lat === 'number' && typeof d.lon === 'number' ? `${(d.lat as number).toFixed(5)}, ${(d.lon as number).toFixed(5)}` : '';
    default: return Object.entries(d).filter(([, v]) => v != null && typeof v !== 'object').slice(0, 3).map(([k, v]) => `${k}: ${v}`).join(' · ');
  }
}

function Value({ v }: { v: unknown }) {
  if (v === null || v === undefined) return <span className="ax-muted">—</span>;
  if (typeof v === 'string' && /^https?:\/\//.test(v)) return <span className="ui-mono ax-break">{v}</span>;
  if (typeof v === 'object') return <pre className="ui-mono" style={{ margin: 0, whiteSpace: 'pre-wrap', fontSize: 11.5 }}>{JSON.stringify(v, null, 2)}</pre>;
  return <span className="ax-break">{String(v)}</span>;
}

function Drawer({ a, onClose }: { a: Artifact; onClose: () => void }) {
  useTzDisplay();
  const cid = useCaseId();
  const nav = useNavigate();
  const gps = a.type === 'media.gps' && a.data && typeof a.data.lat === 'number' ? a.data as { lat: number; lon: number } : null;
  const conv = conversationHref(cid, a);
  return (
    <aside className="ax-drawer" aria-label="Artifact detail">
      <header className="ax-drawer__head">
        <div className="ax-drawer__top">
          <span className="ax-rowlead" aria-hidden>{TYPE_ICON[a.type] ?? <Box />}</span>
          <div className="ax-drawer__titles">
            <Badge tone="info" variant="soft" size="sm">{TYPE_LABEL[a.type] ?? a.type}</Badge>
            <h2>{a.title || '(untitled)'}</h2>
            <span className="ax-faint ui-small ui-tnum">{fmtDate(a.ts)}<TimeBasisMark info={a.data} /></span>
            <RecordTagChips tags={tagsOf(a)} max={8} />
          </div>
          <IconButton glyph="close" label="Close" variant="soft" size="sm" onClick={onClose} />
        </div>
        <div className="ax-drawer__actions">
          <BookmarkButton caseId={cid} target={{ kind: 'artifact', artifact_id: a.id }} defaultTitle={a.title || undefined} />
          <ArtifactTagButton cid={cid} ids={[a.id]} current={[tagsOf(a)]} />
          <StarButton cid={cid} kind="artifact" id={a.id} size="md" name={a.title || undefined} />
          {conv && <Button size="sm" variant="primary" leadingIcon={<MessageSquare size={14} />} onClick={() => nav(conv)}>Open conversation</Button>}
          <Button size="sm" variant="secondary" trailingIcon={<ArrowUpRight size={14} />} onClick={() => nav(analyseHref(cid, { filters: { ids: [a.item_id] }, item: a.item_id }))}>Source item</Button>
        </div>
      </header>
      <div className="ax-drawer__body">
        <section className="ax-sect">
          <header className="ax-sect__h"><span className="ui-micro">Record</span></header>
          <dl className="ax-kv">
            {Object.entries(a.data || {}).map(([k, v]) => <div key={k}><dt>{k}</dt><dd><Value v={v} /></dd></div>)}
            <div><dt>Locator</dt><dd className="ui-mono ax-break">{a.locator || '—'}</dd></div>
            <div><dt>Artifact ID</dt><dd className="ui-tnum">{a.id}</dd></div>
          </dl>
        </section>
        {gps && <section className="ax-sect"><header className="ax-sect__h"><span className="ui-micro">Coordinates</span></header><span className="ui-mono">{gps.lat.toFixed(5)}, {gps.lon.toFixed(5)}</span></section>}
        <section className="ax-sect">
          <header className="ax-sect__h"><span className="ui-micro">Source item</span></header>
          <button type="button" className="ax-mini__row" onClick={() => nav(analyseHref(cid, { filters: { ids: [a.item_id] }, item: a.item_id }))}>
            <CategoryIcon category={a.category} size={13} /><span className="ax-mini__text"><span className="ax-mini__name">{a.item_name}</span><span className="ax-mini__path">Item #{a.item_id}</span></span><ArrowUpRight size={14} aria-hidden />
          </button>
        </section>
      </div>
    </aside>
  );
}

export default function Artifacts() {
  useTzDisplay();
  const cid = useCaseId();
  const [params, setParams] = useSearchParams();
  const type = params.get('type') || '';
  const locator = params.get('locator') || '';   // locator prefix (Devices & apps -> records of one app)
  const tag = params.get('tag') || '';           // artifact tags: '' | 'any' | tag id (features/artifacttags)
  const setTag = (v: string) => { const n = new URLSearchParams(params); if (v) n.set('tag', v); else n.delete('tag'); setParams(n); setOpen(null); };
  const [picked, setPicked] = useState<Set<number>>(() => new Set());
  const [anchor, setAnchor] = useState<number | null>(null);
  const [tagDlg, setTagDlg] = useState<{ ids: number[]; current: (RecordTag[] | undefined)[] } | null>(null);
  const toast = useToast();
  const [q, setQ] = useState('');
  const dq = useDebounced(q);
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<Artifact | null>(null);
  const ctx = useContextMenu();
  const nav = useNavigate();
  useEffect(() => { setPage(1); setPicked(new Set()); }, [type, dq, locator, tag]);
  const rowMenu = (e: React.MouseEvent, a: Artifact) => {
    setOpen(a);
    const conv = conversationHref(cid, a);
    ctx(e, [
      ...(conv ? [{ label: 'Open conversation', icon: <MessageSquare size={14} />, onClick: () => nav(conv) }] : []),
      { label: picked.size > 1 && picked.has(a.id) ? `Tag ${picked.size} selected records…` : 'Tag record…', icon: <TagIcon size={14} />,
        onClick: () => { const sel = picked.size > 1 && picked.has(a.id) ? rows.filter((x) => picked.has(x.id)) : [a]; setTagDlg({ ids: sel.map((x) => x.id), current: sel.map(tagsOf) }); } },
      { label: 'Open source item', onClick: () => nav(analyseHref(cid, { filters: { ids: [a.item_id] }, item: a.item_id })) },
      { label: 'Open source item in new window', onClick: () => openItemWindow(cid, a.item_id, a.item_name) },
      SEP,
      { label: 'Copy', submenu: [copyItem('Title', () => a.title), copyItem('Timestamp', () => a.ts), copyItem('Record (JSON)', () => JSON.stringify(a.data, null, 2)), copyItem('Locator', () => a.locator)] },
    ]);
  };
  const { data, isLoading } = useQuery({
    queryKey: qk.sub(cid, 'artifacts', type, dq, page, locator, tag),
    queryFn: () => api.artifacts(cid, { type: type || undefined, q: dq || undefined, locator: locator || undefined, tag: tag || undefined, page, page_size: PAGE, sort: 'ts', dir: 'desc' }),
    placeholderData: (p) => p,
  });
  const rows = data?.items ?? [];
  // keep the open record's tags current after tagging (the list query is refreshed by the tag mutation)
  useEffect(() => { if (open) { const f = rows.find((x) => x.id === open.id); if (f && f !== open) setOpen(f); } }, [rows]); // eslint-disable-line react-hooks/exhaustive-deps
  const onRowClick = (e: React.MouseEvent | React.KeyboardEvent, a: Artifact) => {
    const me = e as React.MouseEvent;
    if (me.ctrlKey || me.metaKey) {
      setPicked((p) => { const n = new Set(p); if (n.has(a.id)) n.delete(a.id); else n.add(a.id); return n; });
      setAnchor(a.id);
      return;
    }
    if (me.shiftKey && anchor != null) {
      const i = rows.findIndex((x) => x.id === anchor), j = rows.findIndex((x) => x.id === a.id);
      if (i >= 0 && j >= 0) { setPicked(new Set(rows.slice(Math.min(i, j), Math.max(i, j) + 1).map((x) => x.id))); return; }
    }
    setPicked(new Set());
    setAnchor(a.id);
    setOpen(a);
  };
  const query: ArtifactQuery = { type: type || undefined, q: dq || undefined, locator: locator || undefined, tag: tag || undefined };
  const hasQuery = !!(type || dq || locator || tag);
  const pickedRows = rows.filter((x) => picked.has(x.id));
  const starIt = useStarRecords(cid);
  const starPicked = async () => {
    try {
      const r = await starIt(pickedRows.map((x) => x.id));
      toast('success', `Starred ${r.added} record${r.added === 1 ? '' : 's'} as key evidence`, r.already ? `${r.already} already starred` : undefined);
    } catch (e) { toast('error', 'Could not mark key evidence', (e as Error).message); }
  };
  const all = (data?.types || []).reduce((s, t) => s + t.count, 0);
  const total = data?.total ?? 0;
  return (
    <div className="ax-page">
      <header className="ax-page__head">
        <div className="ax-page__titles">
          <h1 className="ax-page__title">Artifacts</h1>
          <span className="ax-page__sub">Records parsed from inside files — browser history, chats, contacts, calendars, GPS.</span>
        </div>
      </header>
      <div className="ax-page__body ax-page__body--three" style={{ ['--ax-right' as string]: '440px' }}>
        <aside className="ax-side" aria-label="Artifact types">
          <div className="ax-side__scroll">
            <NavTree aria-label="Artifact types" value={type || 'all'} onSelect={(id) => { setParams({ ...(id === 'all' ? {} : { type: id }), ...(locator ? { locator } : {}), ...(tag ? { tag } : {}) }); setOpen(null); }}
              sections={[
                { id: 'all', items: [{ id: 'all', label: 'All artifacts', icon: <Box />, count: fmtNum(all) }] },
                { id: 'types', label: 'Types', items: (data?.types || []).map((t) => ({ id: t.value, label: TYPE_LABEL[t.value] ?? t.label ?? t.value, icon: TYPE_ICON[t.value] ?? <Globe />, count: fmtNum(t.count) })) },
              ]} />
          </div>
        </aside>
        <section className="ax-main" aria-label="Artifacts">
          <div className="ax-listhead">
            <SearchField variant="soft" size="sm" placeholder="Search titles and record fields…" label="Search artifacts" value={q} onChange={setQ} />
            <span className="ax-resbar__meta ui-tnum"><b>{fmtNum(total)}</b> records</span>
            <RecordTagFilter cid={cid} value={tag} onChange={setTag} types={type ? [type] : undefined} />
            {hasQuery && total > 0 && <ArtifactTagButton cid={cid} query={query} count={total} label={`Tag all ${fmtNum(total)}`} variant="ghost" />}
            {locator ? (
              <span className="ax-resbar__meta" data-testid="locator-filter">
                <Badge size="sm" variant="soft" tone="lavender" title="Only records whose locator starts with this prefix (one app of a mobile extraction)">App <span className="ui-mono">{locator}</span></Badge>
                <Button size="sm" variant="ghost" onClick={() => { setParams(type ? { type } : {}); setOpen(null); }}>Clear</Button>
              </span>
            ) : null}
            {locator ? null : <span className="ax-resbar__tools"><XlsxButton cid={cid} kind="artifacts" params={{ type: type ? [type] : undefined, q: dq || undefined, tag: tag || undefined }} title="All records of the current type / search to Excel — one sheet per artifact type, with source path and SHA-256" /></span>}
          </div>
          {picked.size > 0 && (
            <div className="art-selbar" role="toolbar" aria-label="Selected records">
              <span className="art-selbar__count ui-tnum"><b>{picked.size}</b> selected · Ctrl/⌘+click to add, Shift+click for a range</span>
              <ArtifactTagButton cid={cid} ids={pickedRows.map((x) => x.id)} current={pickedRows.map(tagsOf)} variant="ghost" />
              <Button size="sm" variant="ghost" leadingIcon={<Star size={14} />} onClick={() => { void starPicked(); }} title="Mark the selected records as key evidence">Star</Button>
              <IconButton glyph="close" size="sm" variant="ghost" label="Clear selection" onClick={() => setPicked(new Set())} />
            </div>
          )}
          <div className="ax-scroll">
            {isLoading ? <SkeletonGroup className="ax-listskel">{Array.from({ length: 8 }, (_, i) => <div key={i} className="ax-skelrow"><Skeleton variant="rect" width={30} height={30} /><div className="ax-skelrow__lines"><Skeleton width="55%" /><Skeleton width="30%" /></div></div>)}</SkeletonGroup>
              : !data?.items.length ? <EmptyState icon={<Globe />} title="No artifacts" description={dq ? 'Nothing matches.' : 'No parsed records in this case yet.'} /> : (
                <RowList aria-label="Artifacts" className="art-list">
                  {data.items.map((a) => {
                    const conv = conversationHref(cid, a);
                    const sum = summary(a);
                    return (
                      <ListRow key={a.id} dense selected={open?.id === a.id || picked.has(a.id)} className={`art-row ax-erow ke-reveal${picked.has(a.id) ? ' is-picked' : ''}`} aria-selected={picked.has(a.id) || open?.id === a.id}
                        leading={<span className="ax-rowlead" aria-hidden>{TYPE_ICON[a.type] ?? <Box />}</span>}
                        title={<span title={a.title || ''}>{a.title || '(untitled)'}<RecordTagChips tags={tagsOf(a)} /></span>}
                        badge={<Badge tone="info" variant="soft" size="sm">{TYPE_LABEL[a.type] ?? a.type}</Badge>}
                        metrics={[<span className="ui-tnum">{fmtDate(a.ts, { seconds: false, zone: false })}<TimeBasisMark info={a.data} compact /></span>]}
                        secondary={sum ? <span title={sum}>{sum}</span> : undefined}
                        tertiary={<span className="ax-cust"><CategoryIcon category={a.category} size={12} />{a.item_name}</span>}
                        status={<><StarButton cid={cid} kind="artifact" id={a.id} name={a.title || undefined} />{conv ? (
                          <Button size="sm" variant="ghost" leadingIcon={<MessageSquare size={13} />} onClick={(e) => { e.stopPropagation(); nav(conv); }}>Open conversation</Button>
                        ) : undefined}</>}
                        onClick={(e) => onRowClick(e, a)} onContextMenu={(e) => rowMenu(e, a)} />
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
        {tagDlg && <ArtifactTagDialog cid={cid} ids={tagDlg.ids} current={tagDlg.current} onClose={() => setTagDlg(null)} />}
        {open ? <Drawer a={open} onClose={() => setOpen(null)} /> : (
          <div className="ax-drawer is-empty"><EmptyState icon={<Box />} title="Select a record" description="Inspect the parsed fields, the locator inside the source file, and bookmark it as a finding." /></div>
        )}
      </div>
    </div>
  );
}
