// One-click "key evidence" star, placed right beside every Tag control (result rows, thumbnails, detail header,
// chat bubbles, artifact rows). Filled amber when the item / artifact is key evidence. Toggle is optimistic.
import type { MouseEvent, SyntheticEvent } from 'react';
import { Star } from 'lucide-react';
import { cx } from '../../ui';
import { useCaseDetail } from '../../lib/hooks';
import type { KeKind } from './api';
import { useKeyEvidence, useKeyEvidenceChange } from './status';
import './keyevidence.css';

export interface StarButtonProps {
  cid: string;
  kind: KeKind;
  id: number;
  /** sm = row / bubble / tile (icon only); md = header (icon button the height of a sm Button). */
  size?: 'sm' | 'md';
  /** Known status (e.g. from useKeyEvidenceStatus); omitted → looked up through the shared batch. */
  starred?: boolean;
  /** What is being starred, for the accessible name ("Mark “invoice.pdf” as key evidence"). */
  name?: string;
  className?: string;
  /** Roving-focus lists (chat) pass -1 for non-current rows. */
  tabIndex?: number;
}

const stop = (e: SyntheticEvent) => e.stopPropagation();

export function StarButton({ cid, kind, id, size = 'sm', starred, name, className, tabIndex }: StarButtonProps) {
  const q = useKeyEvidence(cid, kind, id);
  const change = useKeyEvidenceChange(cid);
  const ro = !!useCaseDetail(cid).data?.read_only;
  const on = q.data ?? starred ?? false;
  const what = name ? `“${name}”` : kind === 'item' ? 'item' : 'record';
  const aria = on ? `Key evidence: ${what} — remove mark` : `Mark ${what} as key evidence`;
  const tip = ro ? (on ? 'Key evidence (read-only case)' : 'Read-only case — key evidence cannot be changed')
    : on ? 'Key evidence — click to remove' : 'Mark as key evidence';
  const onClick = (e: MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (ro) return;
    change.mutate({ targets: [{ kind, id }], on: !on });
  };
  return (
    <button type="button"
      className={cx('ke-star', `ke-star--${size}`, on && 'is-on', ro && 'is-ro', className)}
      aria-pressed={on} aria-label={aria} aria-disabled={ro || undefined} title={tip}
      data-ke-kind={kind} data-ke-id={id} tabIndex={tabIndex}
      onClick={onClick} onMouseDown={stop} onDoubleClick={stop} onContextMenu={stop}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') e.stopPropagation(); }}>
      <Star size={size === 'md' ? 16 : 14} strokeWidth={1.9} aria-hidden="true" fill={on ? 'currentColor' : 'none'} />
    </button>
  );
}

export default StarButton;
