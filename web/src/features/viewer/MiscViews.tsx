// Pictures, audio/video, container listings, SQLite databases, and the "nothing to render" states.
import { useState } from 'react';
import { useQuery, keepPreviousData } from '@tanstack/react-query';
import { Archive, Database, File, FileWarning, Folder, Lock, Music, Table2 } from 'lucide-react';
import { Badge, EmptyState, IconButton, cx } from '../../ui';
import { api } from '../../api/client';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { Banner, ViewerBar, type ViewerCtx } from './ViewerBar';
import { Pager } from './TextView';
import { Notices } from './DocView';
import { viewerApi } from './api';
import type { ImagePayload, ListingPayload, MediaPayload, NonePayload, SqlitePayload } from './types';

export function ImageView({ p, ctx, cid }: { p: ImagePayload; ctx: ViewerCtx; cid: string }) {
  const [frame, setFrame] = useState(1);
  const [err, setErr] = useState(false);
  const useNative = p.browser_native && frame === 1 && !err;
  const src = useNative ? api.contentUrl(cid, p.item_id) : viewerApi.imageUrl(cid, p.item_id, frame);
  const style = ctx.zoom === 'fit' ? undefined : { width: p.width ? Math.round(p.width * ctx.zoom) : undefined, maxWidth: 'none', maxHeight: 'none' };
  return (
    <div className="nv-col">
      <ViewerBar ctx={ctx}>
        {p.frames > 1 && (
          <span className="nv-pager">
            <IconButton size="sm" variant="ghost" glyph="prev" label="Previous page" disabled={frame <= 1} onClick={() => setFrame(frame - 1)} />
            <span className="ui-tnum">Page {frame} / {p.frames}</span>
            <IconButton size="sm" variant="ghost" glyph="next" label="Next page" disabled={frame >= p.frames} onClick={() => setFrame(frame + 1)} />
          </span>
        )}
        {p.width && <span className="ui-small ui-muted ui-tnum nv-bar__meta">{p.image_format || ''} {p.width} × {p.height}</span>}
      </ViewerBar>
      {!useNative && !p.decode_error && <Banner>{p.image_format || 'This'} image is not displayable by the browser; shown as a lossless PNG conversion{p.frames > 1 ? ' (one page at a time)' : ''}.</Banner>}
      {p.decode_error && err && <Banner tone="warn">The picture could not be decoded: {p.decode_error}</Banner>}
      <div className={cx('nv-image', ctx.zoom === 'fit' && 'is-fit')}>
        <img src={src} alt={p.name} style={style} onError={() => { if (useNative) setErr(true); }} draggable={false} />
      </div>
    </div>
  );
}

export function MediaView({ p, ctx, cid }: { p: MediaPayload; ctx: ViewerCtx; cid: string }) {
  const [err, setErr] = useState(false);
  const meta = Object.entries(p.meta || {}).slice(0, 14);
  return (
    <div className="nv-col">
      <ViewerBar ctx={ctx} zoomable={false} />
      <div className="nv-media">
        {p.playable && !err ? (p.media === 'video'
          ? <video src={api.contentUrl(cid, p.item_id)} controls preload="metadata" onError={() => setErr(true)} />
          : <div className="nv-audio"><Music aria-hidden /><b>{p.name}</b><audio src={api.contentUrl(cid, p.item_id)} controls preload="metadata" onError={() => setErr(true)} /></div>)
          : <EmptyState variant="card" size="sm" icon={<FileWarning />} title="Not playable in the viewer"
            description={`The ${p.media} codec or container (${p.mime || p.ext || 'unknown'}) is not supported by the built-in player. Use Open native to play it in an external player.`} />}
        {meta.length > 0 && (
          <dl className="nv-kv">{meta.map(([k, v]) => <div key={k}><dt>{k}</dt><dd className="ui-tnum">{String(v)}</dd></div>)}</dl>
        )}
      </div>
    </div>
  );
}

export function ListingView({ p, ctx, cid, onOpenItem }: { p: ListingPayload; ctx: ViewerCtx; cid: string; onOpenItem?: (id: number) => void }) {
  const [offset, setOffset] = useState(0);
  const { data } = useQuery({
    queryKey: ['case', cid, 'item', p.item_id, 'render', 'listing', offset],
    queryFn: () => viewerApi.render(cid, p.item_id, { offset, limit: 200 }) as Promise<ListingPayload>,
    enabled: offset > 0, placeholderData: keepPreviousData,
  });
  const d = offset > 0 && data ? data : p;
  return (
    <div className="nv-col">
      <ViewerBar ctx={{ ...ctx, onOpenNative: p.size ? ctx.onOpenNative : undefined }} zoomable={false}>
        <span className="ui-small ui-muted ui-tnum nv-bar__meta">{p.container} · {fmtNum(p.total)} item{p.total === 1 ? '' : 's'}</span>
      </ViewerBar>
      {p.status !== 'ok' && <Banner tone="warn">Container status: {p.status}{p.status_detail ? ` — ${p.status_detail}` : ''}</Banner>}
      <div className="nv-subbar"><span className="ui-small ui-muted">Members extracted into the case at ingest</span><span className="nv-push" /><Pager offset={d.offset} total={d.total} size={200} onPage={setOffset} unit="rows" /></div>
      <div className="nv-scroll">
        {d.total === 0 ? <EmptyState size="sm" icon={<Archive />} title="No members" description="Nothing was extracted from this container." /> : (
          <table className="nv-table">
            <thead><tr><th>Name</th><th className="num">Size</th><th>Modified</th><th>Type</th></tr></thead>
            <tbody>
              {d.children.map((c) => (
                <tr key={c.id} className={onOpenItem ? 'is-link' : undefined} onClick={onOpenItem ? () => onOpenItem(c.id) : undefined}
                  tabIndex={onOpenItem ? 0 : undefined} onKeyDown={(e) => { if (e.key === 'Enter' && onOpenItem) onOpenItem(c.id); }}>
                  <td><span className="nv-table__name">{c.is_dir ? <Folder size={14} /> : c.is_container ? <Archive size={14} /> : <File size={14} />}<span className="ui-ellipsis">{c.name}</span>
                    {c.children > 0 && <span className="ui-small ui-muted ui-tnum">({fmtNum(c.children)})</span>}
                    {c.status !== 'ok' && <Badge tone="warn" variant="soft" size="sm">{c.status}</Badge>}</span></td>
                  <td className="num ui-tnum">{c.is_dir ? '' : fmtBytes(c.size)}</td>
                  <td className="ui-tnum">{c.mtime ? fmtDate(new Date(c.mtime * 1000).toISOString()) : '—'}</td>
                  <td className="ui-muted">{c.category || ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

export function SqliteView({ p, ctx, cid }: { p: SqlitePayload; ctx: ViewerCtx; cid: string }) {
  const tables = p.tables;
  const [table, setTable] = useState(() => (tables.find((t) => t.type === 'table' && (t.rows ?? 0) > 0) || tables[0])?.name || '');
  const [offset, setOffset] = useState(0);
  const info = tables.find((t) => t.name === table);
  const { data, error } = useQuery({
    queryKey: ['case', cid, 'item', p.item_id, 'render', 'table', table, offset],
    queryFn: () => viewerApi.table(cid, p.item_id, table, offset, 200), enabled: !!table, placeholderData: keepPreviousData,
  });
  return (
    <div className="nv-col">
      <ViewerBar ctx={ctx} zoomable={false}>
        <span className="ui-small ui-muted ui-tnum nv-bar__meta">SQLite · {tables.length} table{tables.length === 1 ? '' : 's'}</span>
      </ViewerBar>
      <Notices items={p.notes} />
      <div className="nv-db">
        <nav className="nv-db__tables" aria-label="Tables">
          {tables.map((t) => (
            <button key={t.name} type="button" className={cx('nv-db__t', t.name === table && 'is-cur')} onClick={() => { setTable(t.name); setOffset(0); }} title={t.sql}>
              {t.type === 'view' ? <Database size={13} /> : <Table2 size={13} />}<span className="ui-ellipsis">{t.name}</span><span className="ui-tnum ui-muted">{t.rows ?? '?'}</span>
            </button>
          ))}
        </nav>
        <div className="nv-db__main">
          <div className="nv-subbar"><b className="ui-small">{table}</b><span className="nv-push" /><Pager offset={offset} total={info?.rows ?? 0} size={200} onPage={setOffset} unit="rows" /></div>
          {error ? <Banner tone="warn">{(error as Error).message}</Banner> : (
            <div className="nv-scroll">
              <table className="nv-table nv-table--grid">
                <thead><tr><th className="num">#</th>{data?.columns.map((c, i) => <th key={c} title={data.types[i] || ''}>{c}</th>)}</tr></thead>
                <tbody>
                  {data?.rows.map((r, i) => (
                    <tr key={i}><td className="num ui-tnum ui-muted">{offset + i + 1}</td>{r.map((v, j) => (
                      <td key={j} className={typeof v === 'number' ? 'num ui-tnum' : undefined}>
                        {v === null ? <span className="ui-faint">NULL</span> : typeof v === 'object' ? <span className="ui-mono ui-muted" title={`${v.blob} bytes`}>BLOB {fmtBytes(v.blob)} · {v.hex}…</span> : String(v)}
                      </td>))}</tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export function NoneView({ p, ctx }: { p: NonePayload; ctx: ViewerCtx }) {
  return (
    <div className="nv-col">
      <ViewerBar ctx={ctx} zoomable={false} />
      <EmptyState variant="card" size="sm" icon={p.reason === 'encrypted' ? <Lock /> : <FileWarning />}
        title={p.reason === 'encrypted' ? 'Encrypted — cannot be rendered' : p.reason === 'too_large' ? 'Too large to render' : 'No rendered view'} description={p.message} />
    </div>
  );
}
