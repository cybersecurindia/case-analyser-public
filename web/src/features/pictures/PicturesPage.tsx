// Route /cases/:caseId/pictures — picture gallery by DERIVED kind, look-alike groups, similar-picture search and
// search by an uploaded picture (analyser/features/pictures.py). URL state: ?view=groups ?kind= ?similar=<item id> ...
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Camera, Copy, ImageOff, Images, MapPin, QrCode, RefreshCw, ScanFace, ScanSearch, Sparkles, Upload, X } from 'lucide-react';
import { Badge, Button, Card, Chip, EmptyState, PillSelect, PillTabs, ProgressLine, SearchField, Skeleton, Toggle, Tooltip, cx } from '../../ui';
import { api } from '../../api/client';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtBytes, fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { PageHeader, useNotify } from '../extra/shared';
import { FindSimilarButton } from './FindSimilarButton';
import { KINDS, KIND_LABEL, papi, type ImageSearchResult, type Match, type Picture, type PictureGroup, type PictureKind, type PictureQuery } from './api';
import './pictures.css';

const PAGE = 120;
const DISTANCES = [
  { value: '6', label: 'Strict · 6 bits' },
  { value: '10', label: 'Normal · 10 bits' },
  { value: '14', label: 'Loose · 14 bits' },
];
const SORTS = [
  { value: 'id', label: 'Evidence order' },
  { value: 'taken', label: 'Date taken' },
  { value: 'name', label: 'Name' },
  { value: 'size', label: 'File size' },
  { value: 'pixels', label: 'Pixel size' },
  { value: 'confidence', label: 'Kind confidence' },
];
const KIND_TONE: Record<PictureKind, 'lavender' | 'cyan' | 'lime' | 'orange' | 'neutral'> = {
  photo: 'lime', screenshot: 'cyan', document: 'lavender', graphic: 'orange', meme: 'orange', other: 'neutral',
};
const pct = (v: number | null | undefined) => (v == null ? '' : `${Math.round(v * 100)}%`);

// ---------------------------------------------------------------- tile
function KindChip({ p }: { p: Picture }) {
  if (!p.indexed) return <Chip size="sm" tone="outline">Not indexed</Chip>;
  if (!p.kind) return null;
  const tip = (
    <div className="pi-tip">
      <b>Derived: {KIND_LABEL[p.kind]}</b> · rule score {pct(p.confidence)} · {p.method}
      {p.reasons.length > 0 && <ul>{p.reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
      <div className="pi-tip__note">Rule-based suggestion from the pixels — verify by eye.</div>
    </div>
  );
  return (
    <Tooltip content={tip}>
      <span className="pi-kind" tabIndex={0}>
        <Chip size="sm" tone={KIND_TONE[p.kind]}>{KIND_LABEL[p.kind]}</Chip>
        <span className="pi-derived">derived{p.confidence != null ? ` · ${pct(p.confidence)}` : ''}</span>
      </span>
    </Tooltip>
  );
}

function Tile({ cid, p, extra, onGroup }: { cid: string; p: Picture; extra?: ReactNode; onGroup?: (g: number) => void }) {
  const nav = useNavigate();
  const [failed, setFailed] = useState(false);
  const it = p.item;
  const open = () => nav(analyseHref(cid, { item: it.id }));
  const aiTags = (p.ai_tags || []).slice(0, 2);
  return (
    <article className="pi-tile" aria-label={it.name}>
      <button type="button" className="pi-tile__img" onClick={open} title={`Open ${it.name} in Analyse`}>
        {it.has_thumb && !failed
          ? <img loading="lazy" draggable={false} src={api.thumbUrl(cid, it.id)} alt="" onError={() => setFailed(true)} />
          : <span className="pi-tile__none"><ImageOff size={22} aria-hidden="true" /></span>}
        <span className="pi-tile__marks">
          {p.has_gps && <span className="pi-mark" title="EXIF GPS position (recorded in the file)"><MapPin size={13} aria-hidden="true" /></span>}
          {p.has_qr && <span className="pi-mark pi-mark--derived" title="Derived: QR code pattern detected"><QrCode size={13} aria-hidden="true" /></span>}
          {!!p.faces && <span className="pi-mark pi-mark--ai" title={`AI-suggested, verify manually: ${p.faces} face(s) detected`}><ScanFace size={13} aria-hidden="true" />{p.faces}</span>}
        </span>
        {extra && <span className="pi-tile__extra">{extra}</span>}
      </button>
      <div className="pi-tile__cap">
        <span className="pi-tile__name" title={it.vpath}>{it.name}</span>
        <span className="pi-tile__meta">
          {p.width && p.height ? `${p.width}×${p.height}` : '—'} · {fmtBytes(it.size)}
          {p.camera && <><Camera size={12} aria-hidden="true" className="pi-tile__camicon" /><span className="pi-tile__cam" title={`EXIF camera: ${p.camera}`}>{p.camera}</span></>}
        </span>
        <span className="pi-tile__kinds">
          <KindChip p={p} />
          {aiTags.map((t) => (
            <Tooltip key={t.label} content={`AI-suggested, verify manually — small ImageNet model saw “${t.label}” (${pct(t.score)})`}>
              <span className="pi-kind" tabIndex={0}><Badge tone="warn" size="sm"><Sparkles size={11} aria-hidden="true" /> AI: {t.tag}</Badge></span>
            </Tooltip>
          ))}
        </span>
        <span className="pi-tile__actions">
          {p.indexed && <FindSimilarButton caseId={cid} itemId={it.id} compact />}
          <BookmarkButton caseId={cid} target={{ kind: 'item', item_id: it.id }} defaultTitle={it.name} compact />
          {p.group_id != null && p.group_size > 1 && onGroup && (
            <button type="button" className="pi-link" onClick={() => onGroup(p.group_id!)} title="Derived: pictures that look alike (resized, re-encoded or lightly cropped copies)">
              <Copy size={12} aria-hidden="true" /> {p.group_size} alike
            </button>
          )}
        </span>
      </div>
    </article>
  );
}

function MatchBadge({ m }: { m: Match | (Picture & { distance?: number; match?: string }) }) {
  if (m.distance == null) return null;
  const same = m.match === 'identical file';
  return (
    <Badge tone={same ? 'success' : m.distance <= 4 ? 'info' : 'neutral'} size="sm">
      {same ? 'Identical file' : `${m.distance} bit${m.distance === 1 ? '' : 's'}${m.match === 'crop' ? ' · crop' : ''}`}
    </Badge>
  );
}

const TileSkeletons = () => (
  <div className="pi-grid" aria-busy="true">{Array.from({ length: 12 }, (_, i) => <Skeleton key={i} variant="rect" height={210} />)}</div>
);

// ---------------------------------------------------------------- similar / search by picture
function SimilarPanel({ cid, itemId, upload, onClose, onGroup }: { cid: string; itemId: number | null; upload: File | null; onClose: () => void; onGroup: (g: number) => void }) {
  const [dist, setDist] = useState('10');
  const byItem = useQuery({
    queryKey: qk.sub(cid, 'pictures-similar', itemId, dist),
    queryFn: ({ signal }) => papi.similar(cid, itemId!, Number(dist), signal),
    enabled: itemId != null && !upload,
  });
  const byFile = useQuery<ImageSearchResult>({
    queryKey: qk.sub(cid, 'pictures-by-image', upload?.name, upload?.size, upload?.lastModified, dist),
    queryFn: () => papi.searchByImage(cid, upload!, Number(dist)),
    enabled: !!upload, staleTime: Infinity, retry: false,
  });
  const [preview, setPreview] = useState<string | null>(null);
  useEffect(() => {
    if (!upload) { setPreview(null); return undefined; }
    const url = URL.createObjectURL(upload);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [upload]);
  const q = upload ? byFile : byItem;
  const items: Match[] = q.data?.items ?? [];
  const src = byItem.data?.query;
  return (
    <Card as="section" className="pi-similar" aria-label="Similar pictures">
      <header className="pi-similar__head">
        <div className="pi-similar__query">
          {upload && preview ? <img src={preview} alt="" /> : src?.item.has_thumb ? <img src={api.thumbUrl(cid, src.item.id)} alt="" /> : <span className="pi-tile__none"><ImageOff size={20} aria-hidden="true" /></span>}
        </div>
        <div className="pi-similar__titles">
          <div className="ui-micro ui-muted">{upload ? 'Search by picture' : 'Find similar'}</div>
          <h2 className="pi-h2">{upload ? upload.name : src?.item.name ?? `Item ${itemId}`}</h2>
          <div className="ui-small ui-muted">
            {upload && byFile.data && (
              <>Query picture is <b>not stored</b> in the case · SHA-256 <span className="ui-mono">{byFile.data.query.sha256.slice(0, 16)}…</span> recorded in the audit log
                {byFile.data.exact.length > 0 && <> · <b>{byFile.data.exact.length} byte-identical item(s)</b> in the case</>}</>
            )}
            {!upload && src && <span className="ui-mono">{src.item.vpath}</span>}
          </div>
        </div>
        <div className="pi-similar__ctl">
          <PillSelect label="Match tolerance" size="sm" value={dist} onChange={setDist} options={DISTANCES} />
          <Button size="sm" variant="ghost" leadingIcon={<X size={14} />} onClick={onClose}>Close</Button>
        </div>
      </header>
      <p className="pi-note">
        <b>Derived.</b> Matches come from 64-bit perceptual hashes of the pixels (distance in bits: 0–4 re-encoded or resized copy, up to about 10 edited or lightly cropped, about 32 unrelated).
        A match is a lead to verify by eye, not proof that two files show the same scene.
      </p>
      {q.isLoading ? <TileSkeletons /> : q.isError ? (
        <EmptyState icon={<ScanSearch size={22} />} title="The similarity search failed" description={(q.error as Error).message} actions={<Button size="sm" onClick={() => q.refetch()}>Retry</Button>} />
      ) : !items.length ? (
        <EmptyState icon={<ScanSearch size={22} />} title="No similar pictures in this case" description="Try the Loose tolerance. Heavily cropped, rotated or mirrored copies are not found by perceptual hashes." />
      ) : (
        <>
          <div className="ui-small ui-muted pi-count">{fmtNum(q.data!.total)} match{q.data!.total === 1 ? '' : 'es'} within {q.data!.max_distance} bits{q.data!.total > items.length ? ` (best ${items.length} shown)` : ''} · {q.data!.took_ms} ms</div>
          <div className="pi-grid">{items.map((m) => <Tile key={m.item.id} cid={cid} p={m} extra={<MatchBadge m={m} />} onGroup={onGroup} />)}</div>
        </>
      )}
    </Card>
  );
}

// ---------------------------------------------------------------- look-alike groups
function GroupsView({ cid, onGroup }: { cid: string; onGroup: (g: number) => void }) {
  const q = useInfiniteQuery({
    queryKey: qk.sub(cid, 'pictures-groups'),
    queryFn: ({ pageParam, signal }) => papi.groups(cid, pageParam, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.groups.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const groups: PictureGroup[] = q.data?.pages.flatMap((p) => p.groups) ?? [];
  if (q.isLoading) return <TileSkeletons />;
  if (q.isError) return <Card><EmptyState icon={<Copy size={22} />} title="Look-alike groups could not be loaded" description={(q.error as Error).message} /></Card>;
  if (!groups.length) {
    return <Card><EmptyState icon={<Copy size={22} />} title="No look-alike groups" description="No pictures in this case are resized, re-encoded or lightly cropped copies of each other. Byte-identical copies are handled by de-duplication, not here." /></Card>;
  }
  return (
    <div className="pi-groups">
      <p className="pi-note"><b>Derived.</b> A group holds pictures whose perceptual hashes nearly coincide ({q.data!.pages[0].rule}). Distances are relative to the first picture of the group.</p>
      {groups.map((g) => (
        <Card key={g.group_id} as="section" className="pi-group" aria-label={`Look-alike group of ${g.size} pictures`}>
          <header className="pi-group__head">
            <h2 className="pi-h2">{g.size} pictures</h2>
            <span className="ui-small ui-muted">{g.distinct_files} distinct file{g.distinct_files === 1 ? '' : 's'} · {Object.entries(g.kinds).map(([k, n]) => `${n} ${(KIND_LABEL[k as PictureKind] || k).toLowerCase()}`).join(', ')}</span>
            <span className="pi-grow" />
            <Button size="sm" variant="ghost" onClick={() => onGroup(g.group_id)}>Show in gallery</Button>
          </header>
          <div className="pi-grid pi-grid--row">
            {g.members.map((m) => <Tile key={m.item.id} cid={cid} p={m} extra={<MatchBadge m={m} />} />)}
            {g.size > g.members.length && <button type="button" className="pi-more" onClick={() => onGroup(g.group_id)}>+{g.size - g.members.length} more</button>}
          </div>
        </Card>
      ))}
      {q.hasNextPage && <div className="pi-center"><Button onClick={() => q.fetchNextPage()} loading={q.isFetchingNextPage}>More groups</Button></div>}
    </div>
  );
}

// ---------------------------------------------------------------- page
export function PicturesPage() {
  const cid = useCaseId();
  const notify = useNotify();
  const qc = useQueryClient();
  const [sp, setSp] = useSearchParams();
  const set = useCallback((patch: Record<string, string | null>) => {
    setSp((prev) => {
      const n = new URLSearchParams(prev);
      for (const [k, v] of Object.entries(patch)) { if (v == null || v === '') n.delete(k); else n.set(k, v); }
      return n;
    }, { replace: true });
  }, [setSp]);
  const view = sp.get('view') === 'groups' ? 'groups' : 'gallery';
  const kind = sp.get('kind') || 'all';
  const similar = sp.get('similar') ? Number(sp.get('similar')) : null;
  const group = sp.get('group') ? Number(sp.get('group')) : null;
  const camera = sp.get('camera') || '';
  const gps = sp.get('gps') === '1';
  const faces = sp.get('faces') === '1';
  const aiTag = sp.get('ai') || '';
  const minSize = sp.get('min') || '';
  const sort = sp.get('sort') || 'id';
  const name = sp.get('q') || '';
  const [upload, setUpload] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const status = useQuery({
    queryKey: qk.sub(cid, 'pictures-status'),
    queryFn: ({ signal }) => papi.status(cid, signal),
    refetchInterval: (q) => (q.state.data?.job && ['queued', 'running'].includes(q.state.data.job.status) ? 900 : false),
  });
  const st = status.data;
  const running = !!st?.job && ['queued', 'running'].includes(st.job.status);
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) {
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'pictures') });
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'pictures-groups') });
      if (st?.job?.status === 'done') notify('success', 'Picture index finished', st.job.message || undefined);
      else if (st?.job?.status === 'failed') notify('alert', 'Picture index failed', st.job.message || undefined);
    }
    wasRunning.current = running;
  }, [running, st, qc, cid, notify]);

  const index = useMutation({
    mutationFn: (opts: { reindex?: boolean; ai?: boolean }) => papi.index(cid, opts),
    onSuccess: () => { wasRunning.current = true; status.refetch(); },
    onError: (e) => notify('alert', 'Could not start the picture index', (e as Error).message),
  });

  const filters: PictureQuery = {
    category: kind === 'all' ? undefined : kind, camera: camera || undefined, has_gps: gps || undefined, faces: faces || undefined,
    ai_tag: aiTag || undefined, min_size: minSize ? Number(minSize) : undefined, group: group ?? undefined, q: name || undefined,
    sort, dir: sort === 'id' || sort === 'name' ? 'asc' : 'desc',
  };
  const list = useInfiniteQuery({
    queryKey: qk.sub(cid, 'pictures', filters),
    queryFn: ({ pageParam, signal }) => papi.list(cid, { ...filters, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.items.length, 0) < last.total ? all.length + 1 : undefined),
    enabled: view === 'gallery',
  });
  const rows = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const counts = list.data?.pages[0]?.counts;
  const total = list.data?.pages[0]?.total ?? 0;

  const tabs = useMemo(() => {
    const n = (k: string) => (counts ? fmtNum(counts[k as keyof typeof counts] ?? 0) : st && k !== 'all' && k !== 'qr' && k !== 'unindexed' ? fmtNum(st.kinds[k as PictureKind] ?? 0) : undefined);
    const t = [{ id: 'all', label: 'All', count: n('all') }, ...KINDS.map((k) => ({ id: k as string, label: KIND_LABEL[k], count: n(k) }))];
    if ((counts?.qr ?? st?.qr ?? 0) > 0) t.push({ id: 'qr', label: 'QR code', count: n('qr') });
    if ((counts?.unindexed ?? 0) > 0) t.push({ id: 'unindexed', label: 'Not indexed', count: n('unindexed') });
    return t;
  }, [counts, st]);

  const pickFile = (f: File | null | undefined) => {
    if (!f) return;
    if (f.size > 64 * 1024 * 1024) { notify('alert', 'The picture is larger than 64 MB'); return; }
    setUpload(f);
  };
  const onDrop = (e: DragEvent) => { e.preventDefault(); setDragging(false); pickFile(e.dataTransfer.files?.[0]); };
  const onDragOver = (e: DragEvent) => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); setDragging(true); } };
  const closeSimilar = () => { setUpload(null); set({ similar: null }); };
  const showGroup = (g: number) => { setUpload(null); set({ view: null, group: String(g), similar: null, kind: null }); };
  const filtered = !!(camera || gps || faces || aiTag || minSize || name || group != null);
  const clear = () => set({ camera: null, gps: null, faces: null, ai: null, min: null, q: null, group: null });
  const ai = st?.ai;
  const aiReady = !!ai && (ai.tags.available || ai.faces.available);

  return (
    <div className="xa-page ui-scroll pi-page" onDragOver={onDragOver} onDragLeave={(e) => { if (e.currentTarget === e.target) setDragging(false); }} onDrop={onDrop}>
      <PageHeader
        title="Pictures"
        subtitle={
          <>
            {st ? <>{fmtNum(st.pictures)} pictures · {fmtNum(st.groups)} look-alike group{st.groups === 1 ? '' : 's'} · {fmtNum(st.with_gps)} with GPS. </> : null}
            Picture kinds, look-alikes and QR marks are <b>derived</b> from the pixels by fixed rules{st ? ` (${st.method})` : ''} and never change the evidence — verify by eye.
          </>
        }
        actions={
          <>
            <input ref={fileRef} type="file" accept="image/*" hidden onChange={(e) => { pickFile(e.target.files?.[0]); e.target.value = ''; }} aria-label="Picture to search for" />
            <Button variant="primary" leadingIcon={<Upload size={15} />} onClick={() => fileRef.current?.click()}>Search by picture</Button>
            <Button leadingIcon={<RefreshCw size={15} />} loading={running || index.isPending} onClick={() => index.mutate({ reindex: !st?.pending })}
              title={st?.pending ? 'Fingerprint the pictures that have no fingerprint yet' : 'Recompute fingerprints, kinds and groups for every picture'}>
              {st?.pending ? `Index ${fmtNum(st.pending)} pictures` : 'Re-index'}
            </Button>
            {aiReady && <Button leadingIcon={<Sparkles size={15} />} disabled={running} onClick={() => index.mutate({ ai: true })} title="Run the optional offline models (content tags, face detection). Results are AI suggestions.">Run AI tagging</Button>}
          </>
        }
      />

      {st && st.pending > 0 && !running && (
        <Card className="pi-banner" variant="default">
          <div><b>{fmtNum(st.pending)} of {fmtNum(st.pictures)} pictures have no fingerprint yet.</b> This case was processed before picture intelligence existed. Indexing reads the pictures stored in the case and adds derived data only.</div>
          <Button variant="accent" size="sm" onClick={() => index.mutate({})} loading={index.isPending}>Index now</Button>
        </Card>
      )}
      {running && st?.job && (
        <Card className="pi-banner">
          <div className="pi-grow"><ProgressLine label={`Picture index — ${st.job.phase ?? 'starting'}`} value={st.job.done ?? 0} max={st.job.total || 1} tone="lavender" /></div>
        </Card>
      )}

      {(similar != null || upload) && <SimilarPanel cid={cid} itemId={similar} upload={upload} onClose={closeSimilar} onGroup={showGroup} />}

      <div className="pi-toolbar">
        <PillTabs aria-label="View" size="sm" variant="dark" value={view} onChange={(v) => set({ view: v === 'groups' ? 'groups' : null })}
          items={[{ id: 'gallery', label: 'Gallery', icon: <Images size={14} /> }, { id: 'groups', label: 'Look-alike groups', icon: <Copy size={14} />, count: st ? fmtNum(st.groups) : undefined }]} />
        {view === 'gallery' && <PillTabs aria-label="Picture kind (derived)" size="sm" value={kind} onChange={(k) => set({ kind: k === 'all' ? null : k })} items={tabs} />}
      </div>

      {view === 'groups' ? <GroupsView cid={cid} onGroup={showGroup} /> : (
        <>
          <div className="xa-filterbar" role="group" aria-label="Picture filters">
            <SearchField size="sm" variant="filled" label="File name" placeholder="File name" defaultValue={name} onSubmit={(v) => set({ q: v || null })} onChange={(v) => { if (!v && name) set({ q: null }); }} />
            <PillSelect label="Camera" size="sm" value={camera} onChange={(v) => set({ camera: v || null })}
              options={[{ value: '', label: 'Any camera' }, ...(st?.cameras ?? []).map((c) => ({ value: c.name, label: `${c.name} · ${c.count}` }))]} />
            <PillSelect label="Minimum size" size="sm" value={minSize} onChange={(v) => set({ min: v || null })}
              options={[{ value: '', label: 'Any pixel size' }, { value: '200', label: '≥ 200 px' }, { value: '600', label: '≥ 600 px' }, { value: '1000', label: '≥ 1000 px' }, { value: '2000', label: '≥ 2000 px' }]} />
            <PillSelect label="Sort" size="sm" value={sort} onChange={(v) => set({ sort: v === 'id' ? null : v })} options={SORTS} />
            <Toggle size="sm" label="Has GPS" checked={gps} onChange={(v) => set({ gps: v ? '1' : null })} />
            {!!ai?.checked && ai.faces.installed && <Toggle size="sm" label="Faces (AI)" checked={faces} onChange={(v) => set({ faces: v ? '1' : null })} />}
            {!!ai?.tagged && (
              <PillSelect label="AI tag" size="sm" value={aiTag} onChange={(v) => set({ ai: v || null })}
                options={[{ value: '', label: 'Any AI tag' }, ...['vehicle', 'weapon-like', 'device', 'money', 'drugs-related', 'clothing'].map((t) => ({ value: t, label: `AI: ${t}` }))]} />
            )}
            {group != null && <Chip size="sm" tone="dark" onRemove={() => set({ group: null })}>Look-alike group {group}</Chip>}
            {filtered && <Button variant="ghost" size="sm" onClick={clear}>Clear filters</Button>}
            <span className="xa-filterbar__note ui-small ui-muted">{list.data ? `${fmtNum(total)} shown` : ''}</span>
          </div>
          {(aiTag || faces) && <p className="pi-note pi-note--ai"><Sparkles size={13} aria-hidden="true" /> <b>AI-suggested, verify manually.</b> Tags come from a small offline model ({ai?.tags.model}; about 57% top-1 accuracy) and faces from a detector that only counts faces — it does not identify people.</p>}

          {list.isLoading ? <TileSkeletons /> : list.isError ? (
            <Card><EmptyState icon={<Images size={22} />} title="Pictures could not be loaded" description={(list.error as Error).message} actions={<Button size="sm" onClick={() => list.refetch()}>Retry</Button>} /></Card>
          ) : !rows.length ? (
            <Card><EmptyState icon={<Images size={22} />} title={filtered || kind !== 'all' ? 'No pictures match these filters' : 'No pictures in this case'}
              description={filtered || kind !== 'all' ? 'Choose another kind or clear the filters.' : 'Pictures appear here once evidence containing image files has been processed.'}
              actions={filtered ? <Button size="sm" onClick={clear}>Clear filters</Button> : undefined} /></Card>
          ) : (
            <>
              <div className="pi-grid">{rows.map((p) => <Tile key={p.item.id} cid={cid} p={p} onGroup={group == null ? showGroup : undefined} />)}</div>
              {list.hasNextPage && <div className="pi-center"><Button onClick={() => list.fetchNextPage()} loading={list.isFetchingNextPage}>Show more ({fmtNum(total - rows.length)} left)</Button></div>}
            </>
          )}
        </>
      )}

      <p className="xa-footnote">
        Known illegal material is identified with hash sets (Hash sets page), not by image classification: this tool does not attempt nudity or CSAM detection.
        {ai && !aiReady && <> Optional AI tagging and face detection are not installed ({ai.onnxruntime ? 'model files missing' : 'onnxruntime missing'}).</>}
      </p>

      {dragging && (
        <div className={cx('pi-drop')} aria-hidden="true">
          <div className="pi-drop__box"><Upload size={28} /><b>Drop a picture to find it in this case</b><span>The picture is compared in memory and is not added to the case.</span></div>
        </div>
      )}
    </div>
  );
}
