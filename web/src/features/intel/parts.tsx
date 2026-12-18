// Small shared pieces of the intelligence screens: "Seen in N other cases" chip, other-case chip, open-case action.
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ArrowUpRight, Lock, Radar } from 'lucide-react';
import { api } from '../../api/client';
import { fmtDay } from '../../lib/format';
import { qk } from '../../lib/hooks';
import { Badge, Button, Tooltip } from '../../ui';
import { useNotify } from '../extra/shared';
import { intelApi, type OtherCase } from './api';

/** One request per case page (react-query cache shared by every chip). */
export function useIntelSeen(caseId: string) {
  return useQuery({
    queryKey: qk.sub(caseId, 'intel', 'seen'), queryFn: ({ signal }) => intelApi.seen(caseId, signal),
    enabled: !!caseId, staleTime: 60_000, retry: false, meta: { silent: true },
  });
}

/** Entity rows: "Seen in N other cases" (renders nothing when the identifier is not in another case). */
export function IntelSeenChip({ caseId, entityId }: { caseId: string; entityId: number }) {
  const nav = useNavigate();
  const { data } = useIntelSeen(caseId);
  const n = data?.entities[String(entityId)] ?? 0;
  if (!n) return null;
  return (
    <Tooltip content="Cross-case intelligence: the same identifier was extracted in other cases on this workstation. Click to see them.">
      <button type="button" className="in-seenchip" data-testid="intel-seen-chip"
        onClick={(e) => { e.stopPropagation(); nav(`/cases/${encodeURIComponent(caseId)}/intel`); }}>
        <Radar size={12} aria-hidden /> Seen in {n} other case{n === 1 ? '' : 's'}
      </button>
    </Tooltip>
  );
}

export const PRIORITY_TONE = { high: 'alert', medium: 'warn', low: 'neutral' } as const;

/** Open another case only on an explicit click (never automatically). */
export function useOpenOtherCase() {
  const nav = useNavigate();
  const notify = useNotify();
  return async (o: { case_id?: string | null; path?: string; name: string }) => {
    try {
      let id = o.case_id;
      if (!id && o.path) id = (await api.openCase(o.path)).id;
      if (id) nav(`/cases/${encodeURIComponent(id)}/overview`);
    } catch (e) {
      notify('alert', `Cannot open ${o.name}`, (e as Error).message);
    }
  };
}

/** Another case as shown to this examiner: details only when that case can be opened here. */
export function OtherCaseCell({ o, compact }: { o: OtherCase; compact?: boolean }) {
  const open = useOpenOtherCase();
  if (!o.openable) {
    return (
      <span className="in-other is-locked">
        <span className="in-other__main">
        <Tooltip content="This case folder is not reachable from this workstation — only its name and registration date are shown.">
          <span tabIndex={0} className="in-other__name"><Lock size={12} aria-hidden /> {o.name}</span>
        </Tooltip>
        <span className="ui-small ui-muted">Not reachable from this workstation · registered {fmtDay(o.registered_at)}</span>
        </span>
      </span>
    );
  }
  const range = o.first_seen ? (o.last_seen && fmtDay(o.last_seen) !== fmtDay(o.first_seen) ? `${fmtDay(o.first_seen)} – ${fmtDay(o.last_seen)}` : fmtDay(o.first_seen)) : 'undated';
  return (
    <span className="in-other">
      <span className="in-other__main">
        <span className="in-other__name">
          {o.name}{o.this_case ? <Badge tone="lavender" variant="soft" size="sm">this case</Badge> : null}
        </span>
        {!compact && (
          <span className="ui-small ui-muted ui-tnum">
            {o.items ?? 0} item{o.items === 1 ? '' : 's'} · {range}{o.custodians?.length ? ` · ${o.custodians.join(', ')}` : ''}
          </span>
        )}
      </span>
      {!o.this_case && (
        <Button size="sm" variant="ghost" trailingIcon={<ArrowUpRight size={13} />} onClick={() => open({ case_id: o.case_id, path: o.path, name: o.name })}>
          Open
        </Button>
      )}
    </span>
  );
}
