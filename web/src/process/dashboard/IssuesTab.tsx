import { useEffect, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { CircleCheck, Info } from 'lucide-react';
import { Card, Chip, EmptyState, IconButton, ListRow, PillSelect, SearchField, Skeleton, SkeletonGroup } from '../../ui';
import { iconFor } from '../../components/CategoryIcon';
import { displayPath, fmtBytes, fmtNum } from '../../lib/format';
import { papi, type ProcStatus } from '../api';
import { ItemStatusBadge, STATUS_HELP, STATUS_LABEL, STATUS_ORDER, Note, useDebounced } from '../bits';

const PAGE = 100;
const REASON_WORD: Record<string, string> = {
  ratio: 'expansion ratio', depth: 'nesting depth', members: 'too many members', bytes: 'expanded size budget', password: 'password required',
  wrong_password: 'supplied passwords did not work', headers: 'encrypted file list', link: 'link not followed', special: 'special file',
  tool: 'external tool missing', method: 'compression method', crash: 'worker crashed or timed out', folder: 'folder not listed',
  permission: 'access denied', truncated: 'truncated', picture: 'picture not decoded', zip: 'archive structure', pdf: 'PDF structure', other: 'other',
};
function reasonTitle(key: string): string {
  const [st, ...rest] = key.split(':');
  const r = rest.join(':');
  return `${STATUS_LABEL[st] || st} — ${r.startsWith('exc:') ? r.slice(4) : REASON_WORD[r] || r}`;
}

type Filter = { status?: string; evidence_id?: number; reason?: string };

export default function IssuesTab({ cid, status, filter, setFilter }: {
  cid: string; status: ProcStatus; filter: Filter; setFilter: (f: Filter) => void;
}) {
  const [text, setText] = useState('');
  const [page, setPage] = useState(1);
  const qtext = useDebounced(text.trim(), 300);
  useEffect(() => setPage(1), [filter.status, filter.evidence_id, filter.reason, qtext]);
  const q = useQuery({
    queryKey: ['pissues', cid, filter.status, filter.evidence_id, filter.reason, qtext, page],
    queryFn: () => papi.issues(cid, { status: filter.status, evidence_id: filter.evidence_id, reason: filter.reason, q: qtext || undefined, page, page_size: PAGE }),
    placeholderData: keepPreviousData,
    refetchInterval: status.active ? 4000 : false,
  });
  const counts = (q.data?.counts || {}) as Record<string, number>;
  const total = Object.values(counts).reduce((a, b) => a + (b || 0), 0);
  const n = q.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(n / PAGE));
  const evName = (id: number) => status.evidence.find((e) => e.id === id)?.label || `#${id}`;

  return (
    <div className="pp-stack">
      <Card padding="md" className="pp-filterbar">
        <div className="pp-filterbar__row">
          <div className="pp-chips" role="group" aria-label="Filter by status">
            <Chip tone="dark" onClick={() => setFilter({ ...filter, status: undefined })} selected={!filter.status} className={filter.status ? 'pp-chip-off' : ''}>
              All <b className="ui-tnum">{fmtNum(total)}</b>
            </Chip>
            {STATUS_ORDER.filter((s) => s !== 'ok').map((s) => (
              <Chip key={s} tone={filter.status === s ? 'dark' : (counts[s] || 0) ? 'orange' : 'neutral'} title={STATUS_HELP[s]} selected={filter.status === s}
                onClick={() => setFilter({ ...filter, status: filter.status === s ? undefined : s })}>
                {STATUS_LABEL[s]} <b className="ui-tnum">{fmtNum(counts[s] || 0)}</b>
              </Chip>
            ))}
          </div>
          <div className="pp-grow" />
          <PillSelect label="Evidence" value={filter.evidence_id != null ? String(filter.evidence_id) : ''}
            onChange={(v) => setFilter({ ...filter, evidence_id: v ? Number(v) : undefined })}
            options={[{ value: '', label: 'All evidence' }, ...status.evidence.map((e) => ({ value: String(e.id), label: `#${e.id} ${e.label}` }))]} />
          <SearchField variant="soft" label="Filter path or reason" placeholder="Filter path or reason…" value={text} onChange={setText} className="pp-search" />
        </div>
        {filter.reason && (
          <div className="pp-chips">
            <Chip tone="lavender" onRemove={() => setFilter({ ...filter, reason: undefined })} title="Problem reason (from the dashboard's problem summary)">
              Reason: {reasonTitle(filter.reason)}
            </Chip>
          </div>
        )}
        {filter.status && <Note tone="info" icon={<Info size={15} />}><b>{STATUS_LABEL[filter.status]}</b>: {STATUS_HELP[filter.status]}</Note>}
      </Card>

      <Card padding="md" title={`${fmtNum(n)} item${n === 1 ? '' : 's'}`}
        subtitle="Recorded in the case but not fully examined — never skipped silently"
        action={n > PAGE ? (
          <div className="pp-pager ui-tnum">
            <span className="ui-small ui-muted">{(page - 1) * PAGE + 1}–{Math.min(n, page * PAGE)} of {fmtNum(n)}</span>
            <IconButton label="Previous page" glyph="prev" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)} />
            <span className="ui-small">Page {page} / {pages}</span>
            <IconButton label="Next page" glyph="next" variant="outline" size="sm" disabled={page >= pages} onClick={() => setPage(page + 1)} />
          </div>
        ) : undefined}>
        {q.isLoading ? (
          <SkeletonGroup label="Loading problem items…" className="pp-skel">{[0, 1, 2, 3].map((i) => <Skeleton key={i} variant="text" lines={2} />)}</SkeletonGroup>
        ) : !q.data?.items.length ? (
          total
            ? <EmptyState title="No items match the filter" description="Clear the status, evidence or text filter." />
            : <EmptyState icon={<CircleCheck size={22} />} title="No problem items" description="Everything was processed normally." />
        ) : (
          <div className="pp-rows">
            {q.data.items.map((i) => {
              const I = i.category ? iconFor(i.category) : null;
              return (
                <ListRow key={i.id} dense
                  title={i.name}
                  badge={<ItemStatusBadge status={i.status} />}
                  adornment={I ? <I aria-label={i.category || undefined} /> : undefined}
                  metrics={[fmtBytes(i.size), `depth ${i.depth}`]}
                  secondary={<span className="ui-mono pp-path" title={i.vpath}>{displayPath(i.vpath)}</span>}
                  tertiary={<>{evName(i.evidence_id)} <span className="ui-muted ui-tnum">· item #{i.id}{i.category ? ` · ${i.category}` : ''}</span></>}
                  warning={{ text: i.detail || 'No detail recorded', tone: i.status === 'corrupt' || i.status === 'error' ? 'alert' : 'warn' }}
                />
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
