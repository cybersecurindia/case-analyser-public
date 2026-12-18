// Bulk "Star" for the Analyse bulk bar (checked items) and "Star all N results" (whole search, with a confirm
// dialog showing the count). Sits right beside the Tag controls.
import { useState } from 'react';
import { Star } from 'lucide-react';
import type { SearchRequest } from '../../api/types';
import { Button, Checkbox, Dialog, cx } from '../../ui';
import { fmtNum } from '../../lib/format';
import { useCaseDetail } from '../../lib/hooks';
import { useKeyEvidenceBulk } from './status';
import './keyevidence.css';

export interface StarBulkButtonProps {
  cid: string;
  /** Explicit items (bulk bar: the checked rows). */
  itemIds?: number[];
  /** Whole search ("Star all N results"); needs `total` for the confirm dialog. */
  search?: SearchRequest;
  total?: number;
  label?: string;
  variant?: 'secondary' | 'ghost';
  className?: string;
}

export function StarBulkButton({ cid, itemIds, search, total = 0, label, variant = 'secondary', className }: StarBulkButtonProps) {
  const bulk = useKeyEvidenceBulk(cid);
  const ro = !!useCaseDetail(cid).data?.read_only;
  const [confirm, setConfirm] = useState(false);
  const [family, setFamily] = useState(false);
  const n = search ? total : itemIds?.length ?? 0;
  const text = label ?? (search ? `Star all ${fmtNum(n)} results` : 'Star');
  const run = () => {
    bulk.mutate(search ? { search, include_family: family } : { itemIds, include_family: family }, { onSettled: () => setConfirm(false) });
  };
  return (
    <>
      <Button size="sm" variant={variant} className={cx('ke-bulk', className)} disabled={!n || ro} loading={bulk.isPending && !confirm}
        leadingIcon={<Star size={14} aria-hidden="true" />}
        title={ro ? 'Read-only case — key evidence cannot be changed' : search ? 'Mark every result of this search as key evidence' : 'Mark the checked items as key evidence'}
        onClick={() => (search || n > 50 ? setConfirm(true) : run())}>
        {text}
      </Button>
      {confirm && (
        <Dialog open onClose={() => setConfirm(false)} size="sm"
          title={`Mark ${fmtNum(n)} ${search ? (n === 1 ? 'result' : 'results') : n === 1 ? 'item' : 'items'} as key evidence?`}
          description="Each item is added to the Key evidence module with a snapshot of its path and hashes. Items already marked are left as they are. The change is recorded in the audit log."
          footer={<>
            <Button size="sm" variant="ghost" onClick={() => setConfirm(false)}>Cancel</Button>
            <Button size="sm" variant="primary" loading={bulk.isPending} leadingIcon={<Star size={14} aria-hidden="true" />} onClick={run}>
              Mark {fmtNum(n)} as key evidence
            </Button>
          </>}>
          <Checkbox checked={family} onChange={setFamily} label="Include family (e-mail + attachments)" />
        </Dialog>
      )}
    </>
  );
}

export default StarBulkButton;
