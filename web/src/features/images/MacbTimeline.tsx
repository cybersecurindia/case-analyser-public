// MACB timeline for an item and its siblings (same folder): every distinct timestamp is one row with the
// classic "m.cb" flags (M modified, A accessed, C entry changed, B born/created). The selected item is highlighted.
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';
import { fmtDate, fmtNum, tzLabel } from '../../lib/format';
import { Button, Skeleton, cx } from '../../ui';
import type { FsInfo } from './api';
import { timePairs, type FsItem } from './FileSystemTab';
import './images.css';

type Flag = 'M' | 'A' | 'C' | 'B';
interface Ev { t: number; iso: string; id: number; name: string; flags: Set<Flag>; self: boolean }

const FLAG_OF: Record<string, Flag> = { modified: 'M', accessed: 'A', changed: 'C', created: 'B' };
const macb = (s: Set<Flag>) => (['M', 'A', 'C', 'B'] as Flag[]).map((f) => (s.has(f) ? f : '.')).join('');

export function MacbTimeline({ cid, item, fs, onSelect, limit = 40 }: {
  cid: string; item: FsItem; fs?: FsInfo | null; onSelect?: (id: number) => void; limit?: number;
}) {
  const [all, setAll] = useState(false);
  const sib = useQuery({
    queryKey: ['case', cid, 'children', item.parent_id, 'macb'],
    queryFn: () => api.children(cid, item.parent_id!, 1, 1000),
    enabled: item.parent_id != null, staleTime: 60_000, meta: { silent: true },
  });
  const createdIsCtime = !fs || ['ntfs', 'fat', 'exfat', 'hfs', 'apfs'].includes(String(fs.fs_type));

  const events = useMemo(() => {
    const map = new Map<string, Ev>();
    const add = (id: number, name: string, iso: string | null | undefined, f: Flag, self: boolean) => {
      if (!iso) return;
      const t = Date.parse(iso);
      if (Number.isNaN(t)) return;
      const k = `${id}@${Math.floor(t / 1000)}`;
      const e = map.get(k) || { t, iso, id, name, flags: new Set<Flag>(), self };
      e.flags.add(f);
      map.set(k, e);
    };
    if (fs) for (const p of timePairs(fs, item)) add(item.id, item.name, p.si, FLAG_OF[p.key], true);
    else { add(item.id, item.name, item.mtime, 'M', true); add(item.id, item.name, item.atime, 'A', true); add(item.id, item.name, item.ctime, createdIsCtime ? 'B' : 'C', true); }
    for (const s of sib.data?.items || []) {
      if (s.id === item.id) continue;
      add(s.id, s.name, s.mtime, 'M', false);
      add(s.id, s.name, s.ctime, createdIsCtime ? 'B' : 'C', false);
      const at = (s as { atime?: string | null }).atime;
      if (at) add(s.id, s.name, at, 'A', false);
    }
    return [...map.values()].sort((a, b) => a.t - b.t || Number(b.self) - Number(a.self));
  }, [fs, item, sib.data, createdIsCtime]);

  // window: the item's own events ± neighbours, unless "show all"
  const shown = useMemo(() => {
    if (all || events.length <= limit) return events;
    const idx = events.map((e, i) => (e.self ? i : -1)).filter((i) => i >= 0);
    if (!idx.length) return events.slice(0, limit);
    const span = Math.max(4, Math.floor((limit - idx.length) / 2));
    const lo = Math.max(0, idx[0] - span), hi = Math.min(events.length, idx[idx.length - 1] + span + 1);
    return events.slice(lo, hi);
  }, [events, all, limit]);

  if (sib.isLoading) return <Skeleton lines={5} />;
  if (!events.length) return <div className="ui-small ui-muted">No timestamps recorded.</div>;
  const t0 = events[0].t, t1 = events[events.length - 1].t;
  const pos = (t: number) => (t1 === t0 ? 50 : ((t - t0) / (t1 - t0)) * 100);
  const sibCount = new Set(events.filter((e) => !e.self).map((e) => e.id)).size;

  return (
    <div className="img-macb" data-testid="macb">
      <div className="img-macb__strip" aria-hidden="true">
        {events.map((e, i) => <i key={i} className={cx(e.self && 'is-self')} style={{ left: `${pos(e.t)}%` }} />)}
      </div>
      <div className="img-macb__axis ui-small ui-muted ui-tnum"><span>{fmtDate(events[0].iso, { seconds: false })}</span><span>{fmtDate(events[events.length - 1].iso, { seconds: false })}</span></div>
      <table className="img-table img-table--dense">
        <caption className="ui-sr-only">MACB timeline</caption>
        <thead><tr><th>Time ({tzLabel()})</th><th>MACB</th><th>Name</th></tr></thead>
        <tbody>
          {shown.map((e, i) => (
            <tr key={i} className={cx(e.self && 'is-self')}>
              <td className="ui-tnum">{fmtDate(e.iso, { zone: false })}</td>
              <td><code className="img-macb__flags" aria-label={[...e.flags].join(', ')}>{macb(e.flags)}</code></td>
              <td className="img-macb__name">
                {onSelect && !e.self ? <button type="button" className="img-link" onClick={() => onSelect(e.id)}>{e.name}</button> : <span>{e.name}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="img-macb__foot ui-small ui-muted">
        <span>{fmtNum(events.length)} timestamps · selected item + {fmtNum(sibCount)} sibling{sibCount === 1 ? '' : 's'}. Sibling times come from the item list (modified, {createdIsCtime ? 'created' : 'changed'}{sib.data?.items.some((s) => (s as { atime?: string }).atime) ? ', accessed' : ''}).</span>
        {events.length > limit && <Button size="sm" variant="ghost" onClick={() => setAll((v) => !v)}>{all ? 'Show around this item' : `Show all ${fmtNum(events.length)}`}</Button>}
      </div>
    </div>
  );
}
