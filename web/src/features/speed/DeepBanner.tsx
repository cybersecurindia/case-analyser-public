// Two-phase processing (analyser/ingest/speed.py): banner while phase 2 ("deep processing") is not complete, and a
// per-item badge for items still waiting for OCR / full text / speech-to-text.
import { useQuery } from '@tanstack/react-query';
import { Hourglass } from 'lucide-react';
import { qk } from '../../lib/hooks';
import { speedApi } from './api';
import './speed.css';

const STATE: Record<string, string> = {
  phase1: 'first pass running', pending: 'queued', running: 'running', failed: 'stopped (failed)',
  cancelled: 'stopped', done: 'complete',
};

export function useDeepStatus(cid?: string) {
  return useQuery({
    queryKey: qk.sub(cid ?? '', 'deep', 'status'),
    queryFn: () => speedApi.deepStatus(cid!),
    enabled: !!cid,
    refetchInterval: (q) => (q.state.data?.incomplete ? 10_000 : 120_000),
    retry: false,
    meta: { silent: true },
  });
}

export function DeepBanner({ cid }: { cid?: string }) {
  const q = useDeepStatus(cid);
  const s = q.data;
  if (!cid || !s?.incomplete) return null;
  const evs = s.evidence.filter((e) => s.active.includes(e.evidence_id));
  return (
    <div className="sp-banner" role="status">
      <Hourglass size={17} />
      <div className="sp-banner__txt">
        <b>Deep processing not complete.</b>{' '}
        OCR, full text of very large documents, speech-to-text and translation are still pending for{' '}
        {s.items_pending.toLocaleString()} item{s.items_pending === 1 ? '' : 's'} — search results and counts can still grow.{' '}
        <span className="ui-muted">{evs.map((e) => `${e.label || `#${e.evidence_id}`}: ${STATE[e.status] || e.status}`).join(' · ')}</span>
      </div>
    </div>
  );
}

export function DeepItemBadge({ cid, iid }: { cid?: string; iid?: number }) {
  const st = useDeepStatus(cid);
  const q = useQuery({
    queryKey: qk.sub(cid ?? '', 'deep', 'item', iid ?? 0),
    queryFn: () => speedApi.deepItem(cid!, iid!),
    enabled: !!cid && !!iid && !!st.data?.incomplete,
    retry: false,
    meta: { silent: true },
  });
  if (!st.data?.incomplete || !q.data?.pending) return null;
  return <span className="sp-itembadge" title="Two-phase processing: this item gets more text in phase 2 (deep processing)"><Hourglass size={11} /> {q.data.text}</span>;
}
