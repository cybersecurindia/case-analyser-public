// Detail-pane widgets: the "Findings" tab for an item and the small bookmarked marker for rows / headers.
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Bookmark, BookmarkCheck, Network } from 'lucide-react';
import { Button, EmptyState, ListRow, RowList, Skeleton, Tooltip } from '../../ui';
import { fmtDate } from '../../lib/format';
import { coreApi, connectionsHref, findingsHref, fk, linkKindLabel } from './api';
import { BookmarkButton } from './BookmarkDialog';
import { SignificanceBadge } from './parts';
import './core.css';

/** Small marker shown in result rows / detail header when an item is bookmarked (count > 0). */
export function FindingBadge({ count }: { count: number }) {
  if (!count || count <= 0) return null;
  const label = `In ${count} finding${count === 1 ? '' : 's'}`;
  return (
    <Tooltip content={label}>
      <span className="fx-fbadge" role="img" aria-label={label} tabIndex={-1}>
        <BookmarkCheck size={12} strokeWidth={2.2} aria-hidden="true" />
        {count > 1 && <span className="ui-tnum">{count}</span>}
      </span>
    </Tooltip>
  );
}

/** Findings that target or link this item (GET /items/{id}/findings), with quick open + "Bookmark this item". */
export function ItemFindingsPanel({ caseId, itemId }: { caseId: string; itemId: number }) {
  const nav = useNavigate();
  const q = useQuery({ queryKey: fk.item(caseId, itemId), queryFn: () => coreApi.itemFindings(caseId, itemId), meta: { silent: true } });
  const items = q.data || [];
  const targets = items.filter((f) => f.match !== 'link');
  const links = items.filter((f) => f.match === 'link');
  return (
    <div className="fx-itempanel">
      <div className="fx-itempanel__head">
        <div>
          <div className="fx-itempanel__title">{q.isLoading ? 'Findings' : targets.length ? `Bookmarked in ${targets.length} finding${targets.length === 1 ? '' : 's'}` : 'Not bookmarked'}</div>
          <div className="ui-small ui-muted">{links.length ? `Linked data of ${links.length} other finding${links.length === 1 ? '' : 's'}` : 'Findings that bookmark or link this item appear here.'}</div>
        </div>
        <span className="fx-grow" />
        <BookmarkButton caseId={caseId} target={{ kind: 'item', item_id: itemId }} />
      </div>
      {q.isLoading ? <Skeleton lines={4} /> : q.error ? (
        <div className="ui-small ui-muted">Findings are unavailable: {(q.error as Error).message}</div>
      ) : items.length === 0 ? (
        <EmptyState size="sm" icon={<Bookmark />} title="Not in any finding yet"
          description="Bookmark this item (Ctrl+B) to add it to the report, with its provenance and linked data." />
      ) : (
        <RowList aria-label="Findings for this item">
          {items.map((f) => (
            <ListRow
              key={f.id}
              dense
              title={f.title}
              badge={<SignificanceBadge value={f.significance} />}
              secondary={f.match === 'link'
                ? `Linked as ${(f.link_kinds || []).map(linkKindLabel).join(', ').toLowerCase() || 'related'} of this finding`
                : f.target_kind === 'excerpt' ? `Excerpt of this item${f.excerpt?.type ? ` (${f.excerpt.type})` : ''}` : f.target_kind === 'artifact' ? 'A record from this item' : 'This item is the finding'}
              tertiary={f.comment ? <span className="fx-clamp2">{f.comment}</span> : undefined}
              metrics={[fmtDate(f.created_at, { seconds: false, zone: false })]}
              status={f.match === 'link' ? 'LINKED' : 'BOOKMARKED'}
              onClick={() => nav(findingsHref(caseId, f.id))}
            />
          ))}
        </RowList>
      )}
      <div className="fx-itempanel__foot">
        <Button size="sm" variant="ghost" leadingIcon={<Network size={15} />} onClick={() => nav(connectionsHref(caseId, { item: itemId }))}>Show connections</Button>
        {items.length > 0 && <Button size="sm" variant="ghost" onClick={() => nav(findingsHref(caseId))}>Open Findings</Button>}
      </div>
    </div>
  );
}
