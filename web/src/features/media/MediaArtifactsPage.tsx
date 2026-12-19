// Route /cases/:caseId/media-artifacts — Media artifacts (analyser/features/media_artifacts.py): thumbnail caches
// (thumbcache / Thumbs.db / Quick Look) with the case-level source match (deleted-source marking), Live Photos and
// Motion Photos, media-player history, browser-cache media and grouped web-video fragments.
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { Clapperboard, FileSearch, ImageOff } from 'lucide-react';
import { Badge, Button, Card, EmptyState, IconButton, PillTabs, SearchField, Skeleton, StatNumber } from '../../ui';
import { api } from '../../api/client';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtBytes, fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { Hint, PageHeader, fmtDate, tzSuffix, useTz } from '../extra/shared';
import { mediaApi, type ArtRow, type CacheRow, type ItemRef, type ThumbRow } from './api';
import '../extra/extra.css';
import '../windows/windows.css';
import '../pictures/pictures.css';
import './media.css';

const PAGE = 120;
const TABS = [
  { id: 'thumbs', label: 'Thumbnail caches' },
  { id: 'live', label: 'Live & Motion Photos' },
  { id: 'played', label: 'Played media' },
  { id: 'cache', label: 'Cached media' },
  { id: 'video', label: 'Web video fragments' },
] as const;
type TabId = (typeof TABS)[number]['id'];
const STATUS: Record<string, { label: string; tone: 'alert' | 'warn' | 'success' | 'neutral' }> = {
  no_match: { label: 'No matching picture in case', tone: 'alert' },
  source_deleted: { label: 'Source is a deleted file', tone: 'warn' },
  source_present: { label: 'Source present', tone: 'success' },
  pending: { label: 'Not matched yet', tone: 'neutral' },
};
const HOW: Record<string, string> = {
  identical_sha256: 'identical file (SHA-256)', perceptual_hash: 'perceptual-hash lead — verify by eye',
  recorded_name: 'name recorded in Thumbs.db', recorded_path: 'path recorded by Quick Look', none: '',
};
const FORMAT: Record<string, string> = { thumbcache: 'thumbcache', 'thumbs.db': 'Thumbs.db', quicklook: 'Quick Look' };
const s = (v: unknown) => (v == null ? '' : String(v));

function useOpen() {
  const cid = useCaseId();
  const nav = useNavigate();
  return (id: number) => nav(analyseHref(cid, { item: id }));
}

function Img({ src, alt }: { src: string | null; alt: string }) {
  const [failed, setFailed] = useState(false);
  return src && !failed ? <img loading="lazy" draggable={false} src={src} alt={alt} onError={() => setFailed(true)} />
    : <span className="pi-tile__none"><ImageOff size={22} aria-hidden="true" /></span>;
}

function ItemLink({ it, label }: { it: ItemRef | null | undefined; label?: string }) {
  const open = useOpen();
  if (!it) return <span className="ui-muted">—</span>;
  return (
    <button type="button" className="ma-link ui-small" title={it.vpath} onClick={() => open(it.id)}>
      {label ?? it.name}{it.deleted ? <Badge tone="alert" variant="soft" size="sm" className="win-ml">deleted</Badge> : null}
    </button>
  );
}

// ------------------------------------------------------------------------------------------------ thumbnails
function ThumbTile({ r }: { r: ThumbRow }) {
  const cid = useCaseId();
  const open = useOpen();
  const st = STATUS[r.source_status] ?? STATUS.pending;
  const c = r.cache ?? {};
  const src = r.item?.has_thumb ? api.thumbUrl(cid, r.item.id) : r.derived_id && r.has_thumb ? mediaApi.derivedThumb(cid, r.derived_id) : null;
  const title = s(c.original_name || c.source_path || c.cache_entry_hash || r.item?.name);
  const target = r.item?.id ?? r.source_item_id;
  return (
    <article className="pi-tile" aria-label={title}>
      <button type="button" className="pi-tile__img" onClick={() => target && open(target)} title={r.item ? `Open ${r.item.name}` : 'Open the Quick Look index'}>
        <Img src={src} alt="" />
      </button>
      <div className="pi-tile__cap">
        <span className="pi-tile__name ui-mono" title={title}>{title}</span>
        <span className="pi-tile__meta">{FORMAT[s(r.format)] ?? s(r.format)}{c.cache_file ? ` · ${s(c.cache_file)}` : ''}</span>
        <span className="pi-tile__kinds">
          <Hint content={r.status_note}><span tabIndex={0}><Badge tone={st.tone} variant="soft" size="sm">{st.label}</Badge></span></Hint>
        </span>
        {r.best_item ? <span className="ui-small">{HOW[s(r.method)] ? `${HOW[s(r.method)]}: ` : ''}<ItemLink it={r.best_item} /></span> : null}
        {c.last_hit ? <span className="ui-small ui-muted">last hit {fmtDate(s(c.last_hit))}</span> : null}
        {c.source_modified ? <span className="ui-small ui-muted">source modified {fmtDate(s(c.source_modified))}</span> : null}
      </div>
    </article>
  );
}

function Thumbnails() {
  const cid = useCaseId();
  const [status, setStatus] = useState('');
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'media-thumbs', status),
    queryFn: ({ pageParam, signal }) => mediaApi.thumbnails(cid, { status, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.rows.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => r.data?.pages.flatMap((p) => p.rows) ?? [], [r.data]);
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-table-card__head">
        <div><h3 className="ui-title">Thumbnails</h3>
          <div className="ui-small ui-muted">Thumbnails outlive their pictures. “No matching picture” means none was found in this case — the source may have been deleted, moved or not acquired.</div></div>
        <PillTabs aria-label="Source status" size="sm" variant="outline" value={status || 'all'} onChange={(v) => setStatus(v === 'all' ? '' : v)}
          items={[{ id: 'all', label: 'All' }, ...['no_match', 'source_deleted', 'source_present'].map((k) => ({ id: k, label: STATUS[k].label }))]} />
      </div>
      {r.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : !rows.length ? (
        <EmptyState icon={<ImageOff size={22} />} title="No thumbnail caches" description="Process evidence with thumbcache_*.db, Thumbs.db or a macOS Quick Look thumbnail cache." />
      ) : (
        <div className="win-pad">
          <div className="pi-grid">{rows.map((x) => <ThumbTile key={x.key} r={x} />)}</div>
          <div className="win-more ui-small ui-muted">
            {fmtNum(rows.length)} of {fmtNum(r.data?.pages[0]?.total ?? 0)}
            {r.hasNextPage ? <Button size="sm" variant="secondary" onClick={() => r.fetchNextPage()} disabled={r.isFetchingNextPage}>Load more</Button> : null}
          </div>
        </div>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ live / motion
function Live() {
  const cid = useCaseId();
  const r = useQuery({ queryKey: qk.sub(cid, 'media-live'), queryFn: ({ signal }) => mediaApi.live(cid, signal) });
  if (r.isLoading) return <Card><Skeleton lines={4} /></Card>;
  const pairs = r.data?.pairs ?? [];
  const motion = r.data?.motion_photos ?? [];
  if (!pairs.length && !motion.length) return <Card><EmptyState title="No Live or Motion Photos" description="Apple Live Photos are paired by the content identifier in both files (or Photos.sqlite); Motion Photos are JPEGs with an embedded video." /></Card>;
  const thumb = (it: ItemRef | null | undefined) => (it?.has_thumb ? api.thumbUrl(cid, it.id) : null);
  return (
    <Card padding="none" className="win-table-card">
      <div className="xa-tablewrap">
        <table className="xa-table win-table">
          <thead><tr><th>Kind</th><th>Still</th><th>Movie / embedded video</th><th>How linked</th><th aria-label="Actions" /></tr></thead>
          <tbody>
            {pairs.map((p) => (
              <tr key={`p${p.id}`}>
                <td><Badge tone="info" variant="soft" size="sm">Live Photo</Badge></td>
                <td><span className="ma-pair"><span className="ma-mini"><Img src={thumb(p.still)} alt="" /></span><ItemLink it={p.still} /></span></td>
                <td>{p.movie ? <ItemLink it={p.movie} /> : <span className="ui-muted ui-small">movie not found in the case</span>}</td>
                <td className="ui-small">{p.method.replace(/_/g, ' ').replace('+', ' + ')}{p.content_id ? <div className="ui-mono ui-muted">{p.content_id}</div> : null}</td>
                <td>{p.artifact_id ? <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: p.artifact_id }} defaultTitle={`Live Photo ${p.still?.name ?? ''}`} /> : null}</td>
              </tr>
            ))}
            {motion.map((m) => (
              <tr key={`m${m.video_item_id}`}>
                <td><Badge tone="lavender" variant="soft" size="sm">Motion Photo</Badge></td>
                <td><span className="ma-pair"><span className="ma-mini"><Img src={thumb(m.still)} alt="" /></span><ItemLink it={m.still} /></span></td>
                <td><ItemLink it={m.video} /> <span className="ui-small ui-muted">{fmtBytes(Number(m.motion_photo.length ?? 0))}</span></td>
                <td className="ui-small">{s(m.motion_photo.method)} (derived child item)</td>
                <td />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ played
function Played() {
  const cid = useCaseId();
  const open = useOpen();
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'media-played', q),
    queryFn: ({ pageParam, signal }) => mediaApi.played(cid, { q, page: pageParam, page_size: 200 }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.rows.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows: ArtRow[] = useMemo(() => r.data?.pages.flatMap((p) => p.rows) ?? [], [r.data]);
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-table-card__head">
        <div><h3 className="ui-title">Media-player history</h3><div className="ui-small ui-muted">VLC, Windows Media Player, MPC-HC / MPC-BE, PotPlayer, RealPlayer · times in {tzSuffix()}</div></div>
        <SearchField size="sm" variant="soft" label="Filter played media" placeholder="Path, URL or player" value={text} onChange={setText} onSubmit={setQ} />
      </div>
      {r.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : !rows.length ? (
        <EmptyState icon={<Clapperboard size={22} />} title="No media-player history" description="Process user profiles (NTUSER.DAT, vlc-qt-interface.ini, MPC / PotPlayer settings, VLC media library databases)." />
      ) : (
        <div className="xa-tablewrap">
          <table className="xa-table win-table">
            <thead><tr><th>Time</th><th>Player</th><th>Media</th><th>Detail</th><th>From item</th><th aria-label="Actions" /></tr></thead>
            <tbody>{rows.map((x) => (
              <tr key={x.id}>
                <td className="ui-small">{x.ts ? <Hint content={s(x.data.time_basis) || 'time recorded by the player'}><span className="ui-tnum" tabIndex={0}>{fmtDate(x.ts, { seconds: true })}</span></Hint> : <span className="ui-muted">no time recorded</span>}</td>
                <td className="ui-small">{s(x.data.player)}</td>
                <td className="win-pathcell"><span className="ui-mono ui-small win-path">{s(x.data.target)}</span></td>
                <td className="ui-small ui-muted">{[x.data.mru_position ? `MRU #${s(x.data.mru_position)}` : '', x.data.play_count ? `played ${s(x.data.play_count)}×` : '', x.data.resume_position_s ? `resume at ${s(x.data.resume_position_s)} s` : '', x.data.support ? s(x.data.support) : ''].filter(Boolean).join(' · ')}</td>
                <td className="ui-small ui-muted"><span className="win-ellipsis" title={x.source?.vpath}>{x.source?.name}</span></td>
                <td><span className="win-actions">
                  <IconButton size="sm" variant="ghost" label="Open source item" icon={<FileSearch size={15} />} onClick={() => open(x.item_id)} />
                  <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: x.id }} defaultTitle={x.title} />
                </span></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {r.data?.pages[0]?.note ? <p className="win-pad ui-small ui-muted">{r.data.pages[0].note}</p> : null}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ cache
const KINDS = ['picture', 'video', 'video_segment', 'audio', 'document', 'playlist', 'all'];
function Cached() {
  const cid = useCaseId();
  const open = useOpen();
  const [kind, setKind] = useState('picture');
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'media-cache', kind, q),
    queryFn: ({ pageParam, signal }) => mediaApi.cache(cid, { kind, q, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.rows.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows: CacheRow[] = useMemo(() => r.data?.pages.flatMap((p) => p.rows) ?? [], [r.data]);
  const src = (x: CacheRow) => (x.body?.has_thumb ? api.thumbUrl(cid, x.body.id) : x.derived_id && x.derived?.has_thumb ? mediaApi.derivedThumb(cid, x.derived_id) : null);
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-table-card__head">
        <div><h3 className="ui-title">Browser-cache media</h3><div className="ui-small ui-muted">{r.data?.pages[0]?.presence ?? 'Present in cache — not proof that anything was viewed.'}</div></div>
        <div className="win-toolbar">
          <SearchField size="sm" variant="soft" label="Filter cached objects" placeholder="URL" value={text} onChange={setText} onSubmit={setQ} />
        </div>
      </div>
      <div className="win-pad">
        <PillTabs aria-label="Kind" size="sm" variant="outline" value={kind} onChange={setKind} items={KINDS.map((k) => ({ id: k, label: k === 'all' ? 'All' : k.replace('_', ' ') }))} />
      </div>
      {r.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : !rows.length ? (
        <EmptyState title="Nothing of this kind in browser caches" description="Chromium (Simple / blockfile), Firefox cache2 and Safari / WebKit Cache.db are read." />
      ) : (
        <div className="xa-tablewrap">
          <table className="xa-table win-table">
            <thead><tr><th aria-label="Preview" /><th>Cache time</th><th>URL</th><th>Type</th><th>Cache</th><th>Object</th></tr></thead>
            <tbody>{rows.map((x) => (
              <tr key={x.id}>
                <td><span className="ma-mini">{kind === 'picture' || x.data.media_kind === 'picture' ? <Img src={src(x)} alt="" /> : null}</span></td>
                <td className="ui-small">{x.ts ? <Hint content={s(x.data.time_basis) || 'cache time'}><span className="ui-tnum" tabIndex={0}>{fmtDate(x.ts, { seconds: true })}</span></Hint> : '—'}</td>
                <td className="win-pathcell"><span className="ui-mono ui-small win-path">{s(x.data.url)}</span></td>
                <td className="ui-small">{s(x.data.content_type) || '—'}{x.data.content_range ? <div className="ui-muted">range {s(x.data.content_range)}</div> : null}</td>
                <td className="ui-small ui-muted">{s(x.data.cache_format).replace('_', ' ')}<div><button type="button" className="ma-link" onClick={() => open(x.item_id)}>{x.source?.name}</button></div></td>
                <td className="ui-small">{x.body ? <ItemLink it={x.body} /> : x.derived_id && x.derived?.has_content ? <a className="ma-link" href={mediaApi.derivedContent(cid, x.derived_id)} target="_blank" rel="noreferrer">derived object ({fmtBytes(x.derived.size)})</a> : <span className="ui-muted">body not stored</span>}</td>
              </tr>
            ))}</tbody>
          </table>
          <div className="win-more ui-small ui-muted">
            {fmtNum(rows.length)} of {fmtNum(r.data?.pages[0]?.total ?? 0)}
            {r.hasNextPage ? <Button size="sm" variant="secondary" onClick={() => r.fetchNextPage()} disabled={r.isFetchingNextPage}>Load more</Button> : null}
          </div>
        </div>
      )}
    </Card>
  );
}

function Video() {
  const cid = useCaseId();
  const r = useQuery({ queryKey: qk.sub(cid, 'media-video'), queryFn: ({ signal }) => mediaApi.video(cid, signal) });
  if (r.isLoading) return <Card><Skeleton lines={4} /></Card>;
  const groups = r.data?.groups ?? [];
  if (!groups.length) return <Card><EmptyState icon={<Clapperboard size={22} />} title="No web-video fragments" description="Cached video pieces (byte ranges, DASH / HLS segments) of one media resource are grouped here." /></Card>;
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-table-card__head"><div><h3 className="ui-title">Web video fragments</h3><div className="ui-small ui-muted">{r.data?.note}</div></div></div>
      <div className="xa-tablewrap">
        <table className="xa-table win-table">
          <thead><tr><th>Media resource</th><th>Order by</th><th>Pieces</th><th>Assembled runs (derived)</th><th>Gaps</th></tr></thead>
          <tbody>{groups.map((g) => (
            <tr key={g.id}>
              <td className="win-pathcell"><span className="ui-mono ui-small win-path">{g.group_key}</span></td>
              <td className="ui-small">{g.mode === 'bytes' ? 'byte offset' : g.mode === 'numbered' ? 'segment number' : '—'}</td>
              <td className="ui-small ui-tnum">{fmtNum(g.pieces.length)}</td>
              <td className="ui-small">{g.runs.map((x, i) => (
                <div key={i}>{x.derived_id ? <a className="ma-link" href={mediaApi.derivedContent(cid, x.derived_id)} target="_blank" rel="noreferrer">run {i + 1}</a> : `run ${i + 1}`}: {fmtNum(x.pieces ?? 1)} piece(s), {fmtBytes(x.size ?? 0)}</div>
              ))}</td>
              <td className="ui-small ui-muted">{g.gaps?.length ? JSON.stringify(g.gaps) : 'none'}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ page
export function MediaArtifactsPage() {
  useTz();
  const cid = useCaseId();
  const [tab, setTab] = useState<TabId>('thumbs');
  const sum = useQuery({ queryKey: qk.sub(cid, 'media-summary'), queryFn: ({ signal }) => mediaApi.summary(cid, signal) });
  const d = sum.data;
  const ac = d?.artifact_counts ?? {};
  return (
    <div className="xa-page win-page ui-scroll">
      <PageHeader eyebrow="Media" title="Media artifacts"
        subtitle="Thumbnail caches (incl. thumbnails of deleted pictures), Live and Motion Photos, media-player history and browser-cache media — every object linked to the cache it came from" />
      <Card>
        <div className="ma-stats">
          <StatNumber size="m" value={fmtNum(d?.thumbnails.total ?? 0)} label="thumbnails" labelPosition="below" />
          <StatNumber size="m" value={fmtNum(d?.thumbnails.by_status.no_match ?? 0)} label="with no matching picture" labelPosition="below" />
          <StatNumber size="m" value={fmtNum(ac['media.live_photo'] ?? 0)} label="Live Photos" labelPosition="below" />
          <StatNumber size="m" value={fmtNum(ac['media.played'] ?? 0)} label="played-media records" labelPosition="below" />
          <StatNumber size="m" value={fmtNum(ac['web.cache_object'] ?? 0)} label="cached objects" labelPosition="below" />
        </div>
      </Card>
      <PillTabs aria-label="Media artifact families" value={tab} onChange={(v) => setTab(v as TabId)} items={TABS.map((t) => ({ id: t.id, label: t.label }))} />
      {tab === 'thumbs' ? <Thumbnails /> : tab === 'live' ? <Live /> : tab === 'played' ? <Played /> : tab === 'cache' ? <Cached /> : <Video />}
      <p className="ui-small ui-muted">Matching a thumbnail to a picture uses an identical SHA-256, the name / path the cache recorded, or a perceptual-hash lead (investigative aid — verify by eye). Assembled video runs are derived concatenations; the cached pieces are the evidence.</p>
    </div>
  );
}
