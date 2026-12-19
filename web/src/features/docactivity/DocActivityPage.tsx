// Route /cases/:caseId/doc-activity — Documents activity (analyser/features/doc_activity.py): recent / opened documents
// across applications (Office MRU, LNK / Jump Lists, Acrobat, Foxit, WordPad, LibreOffice, Notepad++), unsaved buffers
// and recovered documents (Notepad, Notepad++, Office AutoRecover / UnsavedFiles), Sticky Notes / Apple Notes, Office
// owner files and Google Docs / Drive documents — one list, each row linked to the record it came from.
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useInfiniteQuery } from '@tanstack/react-query';
import { FileClock, FileSearch } from 'lucide-react';
import { Badge, Button, Card, EmptyState, IconButton, PillTabs, SearchField, Skeleton, Switch } from '../../ui';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { Hint, PageHeader, fmtDate, tzSuffix, useTz } from '../extra/shared';
import { docActivity, type DocRow } from './api';
import '../extra/extra.css';
import '../windows/windows.css';

const PAGE = 200;

function When({ iso, basis }: { iso: string | null | undefined; basis?: string | null }) {
  if (!iso) return <span className="ui-muted">—</span>;
  const t = <span className="ui-tnum">{fmtDate(iso, { seconds: true })}</span>;
  return basis ? <Hint content={basis}>{t}</Hint> : t;
}

function Row({ x }: { x: DocRow }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const local = x.local_times ? Object.entries(x.local_times).map(([k, v]) => `${k.replace(/_local$/, '').replace(/_/g, ' ')} ${v}`).join(', ') : '';
  return (
    <tr>
      <td className="ui-small"><When iso={x.ts} basis={x.ts_basis} />{local ? <div className="ui-muted">{local} (local, as recorded)</div> : null}</td>
      <td className="ui-small">{x.app || '—'}</td>
      <td>
        <Badge tone={x.unsaved ? 'warn' : x.source === 'Notes' ? 'info' : 'neutral'} variant="soft" size="sm">{x.label ?? x.source}</Badge>
        {x.deleted ? <Badge tone="alert" variant="soft" size="sm" className="win-ml">deleted</Badge> : null}
      </td>
      <td className="win-pathcell">
        <span className="ui-mono ui-small win-path">{x.path || x.title}</span>
        {x.preview ? <div className="ui-small ui-muted win-strings">{x.preview}</div> : null}
      </td>
      <td className="ui-small">{x.user ?? '—'}</td>
      <td className="ui-small ui-muted"><span className="win-ellipsis" title={x.vpath}>{x.item_name}</span></td>
      <td>
        <span className="win-actions">
          <IconButton size="sm" variant="ghost" label="Open source item" icon={<FileSearch size={15} />} onClick={() => nav(analyseHref(cid, { item: x.item_id }))} />
          <BookmarkButton caseId={cid} compact target={{ kind: 'artifact', artifact_id: x.artifact_id }} defaultTitle={x.title} />
        </span>
      </td>
    </tr>
  );
}

export function DocActivityPage() {
  useTz();
  const cid = useCaseId();
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [source, setSource] = useState('');
  const [unsaved, setUnsaved] = useState(false);
  const params = { q: query, source: unsaved ? '' : source, unsaved };
  const r = useInfiniteQuery({
    queryKey: qk.sub(cid, 'doc-activity', params),
    queryFn: ({ pageParam, signal }) => docActivity(cid, { ...params, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.rows.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => r.data?.pages.flatMap((p) => p.rows) ?? [], [r.data]);
  const first = r.data?.pages[0];
  const facets = first?.facets.source ?? [];
  return (
    <div className="xa-page win-page ui-scroll">
      <PageHeader eyebrow="Documents" title="Documents activity"
        subtitle="Recent and opened documents across applications, unsaved buffers, recovered documents, notes and cloud documents — each row links to the record it came from" />
      <Card padding="none" className="win-table-card">
        <div className="win-table-card__head">
          <div><h3 className="ui-title">Activity</h3><div className="ui-small ui-muted">Times in {tzSuffix()}; hover a time for what it means</div></div>
          <div className="win-toolbar">
            <SearchField size="sm" variant="soft" label="Filter documents" placeholder="Path, title, text or app" value={text} onChange={setText} onSubmit={setQuery} />
            <Switch label="Unsaved / recovered only" checked={unsaved} onChange={setUnsaved} />
          </div>
        </div>
        {!unsaved && facets.length ? (
          <div className="win-pad">
            <PillTabs aria-label="Source" size="sm" variant="outline" value={source || 'all'} onChange={(v) => setSource(v === 'all' ? '' : v)}
              items={[{ id: 'all', label: 'All' }, ...facets.map((f) => ({ id: f.value, label: f.value, count: fmtNum(f.count) }))]} />
          </div>
        ) : null}
        {r.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : r.isError ? (
          <EmptyState title="Could not load" description={(r.error as Error)?.message} actions={<Button size="sm" onClick={() => r.refetch()}>Retry</Button>} />
        ) : !rows.length ? (
          <EmptyState icon={<FileClock size={22} />} title="No document activity"
            description="Process evidence with registry hives, LNK / Jump Lists, Sticky Notes, Notepad / Notepad++ state, Office AutoRecover or LibreOffice / Acrobat settings to fill this view." />
        ) : (
          <>
            <div className="xa-tablewrap">
              <table className="xa-table win-table">
                <thead><tr><th>Time</th><th>Application</th><th>Source</th><th>Document / text</th><th>User</th><th>From item</th><th aria-label="Actions" /></tr></thead>
                <tbody>{rows.map((x) => <Row key={x.artifact_id} x={x} />)}</tbody>
              </table>
            </div>
            <div className="win-more ui-small ui-muted">
              {fmtNum(rows.length)} of {fmtNum(first?.total ?? 0)}
              {r.hasNextPage ? <Button size="sm" variant="secondary" onClick={() => r.fetchNextPage()} disabled={r.isFetchingNextPage}>{r.isFetchingNextPage ? 'Loading…' : 'Load more'}</Button> : null}
            </div>
          </>
        )}
      </Card>
      {first?.note ? <p className="ui-small ui-muted">{first.note}</p> : null}
    </div>
  );
}
