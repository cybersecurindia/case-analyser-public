// Native item viewer ("Preview" tab): renders the item the way it looks in its own application, from the case store,
// as a DERIVED reading aid. The Text and Hex tabs stay the authoritative views of the extracted text / original bytes.
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { X } from 'lucide-react';
import { EmptyState, Skeleton, SkeletonGroup } from '../../ui';
import type { ItemDetail } from '../../api/types';
import { saveNativeAs } from '../../lib/files';
import { viewerApi } from './api';
import type { RenderPayload } from './types';
import type { ViewerCtx, Zoom } from './ViewerBar';
import { SheetView } from './SheetView';
import { DocumentView, EmailView, HtmlView } from './DocView';
import { SlidesView } from './SlidesView';
import { PdfView } from './PdfView';
import { TextView } from './TextView';
import { ImageView, ListingView, MediaView, NoneView, SqliteView } from './MiscViews';
import './viewer.css';

export interface NativeViewerProps {
  caseId: string;
  item: ItemDetail;
  /** Current search query — highlighted in text views and pre-filled in PDF find. */
  q?: string;
  /** Open another item (e-mail attachment, archive member). */
  onOpenItem?: (id: number) => void;
}

const FIT_KINDS = new Set(['pdf', 'image', 'slides']);

export function NativeViewer({ caseId, item, q, onOpenItem }: NativeViewerProps) {
  const { data, error, isLoading } = useQuery({
    queryKey: ['case', caseId, 'item', item.id, 'render', 'main', item.sha256],
    queryFn: ({ signal }) => viewerApi.render(caseId, item.id, {}, signal),
    retry: false, staleTime: 5 * 60_000,
  });
  const [zoom, setZoom] = useState<Zoom>(1);
  useEffect(() => { setZoom(data && FIT_KINDS.has(data.kind) ? 'fit' : 1); }, [item.id, data?.kind]); // eslint-disable-line react-hooks/exhaustive-deps

  if (isLoading) {
    return <div className="nv"><SkeletonGroup className="nv-skel">{Array.from({ length: 9 }, (_, i) => <Skeleton key={i} width={`${50 + ((i * 29) % 45)}%`} />)}</SkeletonGroup></div>;
  }
  if (error || !data) {
    return <div className="nv"><EmptyState size="sm" icon={<X />} title="Could not render this item" description={(error as Error)?.message || 'Unknown error'} /></div>;
  }
  const ctx: ViewerCtx = {
    notice: data.notice, zoom, setZoom,
    onOpenNative: item.is_dir ? undefined : () => { void saveNativeAs(caseId, item); },
  };
  return <div className="nv" data-kind={data.kind}>{body(data, ctx, caseId, q, onOpenItem)}</div>;
}

function body(p: RenderPayload, ctx: ViewerCtx, cid: string, q?: string, onOpenItem?: (id: number) => void) {
  switch (p.kind) {
    case 'sheet': return <SheetView key={p.item_id} p0={p} ctx={ctx} cid={cid} />;
    case 'document': return <DocumentView p={p} ctx={ctx} />;
    case 'slides': return <SlidesView p={p} ctx={ctx} />;
    case 'pdf': return <PdfView key={p.item_id} p={p} ctx={ctx} cid={cid} q={q} />;
    case 'email': return <EmailView p={p} ctx={ctx} onOpenItem={onOpenItem} />;
    case 'html': return <HtmlView p={p} ctx={ctx} cid={cid} />;
    case 'text': return <TextView key={p.item_id} p0={p} ctx={ctx} cid={cid} q={q} />;
    case 'image': return <ImageView key={p.item_id} p={p} ctx={ctx} cid={cid} />;
    case 'media': return <MediaView p={p} ctx={ctx} cid={cid} />;
    case 'listing': return <ListingView key={p.item_id} p={p} ctx={ctx} cid={cid} onOpenItem={onOpenItem} />;
    case 'sqlite': return <SqliteView key={p.item_id} p={p} ctx={ctx} cid={cid} />;
    default: return <NoneView p={p} ctx={ctx} />;
  }
}
