// Processing dashboard: live processing view, case activity, problem items and log for one case.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, CircleAlert, ExternalLink, FileDown, FolderOpen, HardDrive, Plus, RotateCw } from 'lucide-react';
import { useDesktop } from '../../lib/desktop';
import { fmtNum } from '../../lib/format';
import { Button, Card, EmptyState, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { papi } from '../api';
import { setQueue, useQueueRunner } from '../queue';
import { exportProcessingReport, openInExaminer } from '../report';
import { useNotify } from '../notify';
import { problemCount } from '../bits';
import type { Go } from '../App';
import { buildRun, caseRows, summarise } from './run';
import LiveView, { type Scope } from './LiveView';
import type { IssueFilter } from './Panels';
import EvidenceTab from './EvidenceTab';
import IssuesTab from './IssuesTab';
import LogTab from './LogTab';
import { ParsersBanner } from './Reprocess';

export type DashTab = 'processing' | 'evidence' | 'issues' | 'log';

export default function Dashboard({ cid, tab, go, focusEv, onFocusEv }: {
  cid: string; tab: DashTab; go: Go; focusEv: number | null; onFocusEv: (id: number | null) => void;
}) {
  const qc = useQueryClient();
  const toast = useNotify();
  const desk = useDesktop();
  const [issueFilter, setIssueFilter] = useState<IssueFilter>({});
  const [scopePick, setScopePick] = useState<Scope | null>(null);
  const [logJob, setLogJob] = useState<number | null>(null);
  const [exporting, setExporting] = useState(false);
  const pollFast = useRef(true);

  const status = useQuery({
    queryKey: ['pstatus', cid],
    queryFn: () => papi.status(cid),
    refetchInterval: () => (pollFast.current ? 1000 : 4000),
    staleTime: 0,
    retry: (n, e) => n < 2 && (e as { status?: number }).status !== 404,
    meta: { silent: true },
  });
  const s = status.data;
  const refetch = useCallback(() => { void qc.invalidateQueries({ queryKey: ['pstatus', cid] }); }, [qc, cid]);
  const onQueueError = useCallback((m: string) => toast('error', 'Queue paused', m), [toast]);
  const onQueued = useCallback((label: string) => toast('info', `“${label}” is waiting`, 'Another processing job of this case is running — it will start automatically.'), [toast]);
  const q = useQueueRunner(cid, s?.case.path, s, refetch, onQueueError, onQueued);

  const queuedWaiting = !!q && q.pending.length > 0 && !q.paused;
  pollFast.current = !!s?.active || queuedWaiting;

  // refresh dependents when a job finishes
  const prevActive = useRef<boolean | null>(null);
  useEffect(() => {
    if (!s) return;
    if (prevActive.current && !s.active) {
      qc.invalidateQueries({ queryKey: ['pissues', cid] });
      qc.invalidateQueries({ queryKey: ['psummary', cid] });
      qc.invalidateQueries({ queryKey: ['pscope', cid] });
      qc.invalidateQueries({ queryKey: ['punknown', cid] });
      qc.invalidateQueries({ queryKey: ['kwlists', cid] });
      qc.invalidateQueries({ queryKey: ['cases'] });
    }
    prevActive.current = s.active;
  }, [s, qc, cid]);

  const rows = useMemo(() => (s ? buildRun(s, q) : []), [s, q]);
  const fallbackRows = useMemo(() => (s && !rows.length ? caseRows(s) : []), [s, rows.length]);
  const sum = useMemo(() => summarise(rows.length ? rows : fallbackRows, s ? Date.parse(s.now) : Date.now()), [rows, fallbackRows, s]);
  const done = !!s && !s.active && !(q?.pending.length);
  // Scope: "This run" = evidence started from this processor's queue (or running now); "Whole case" = all evidence.
  const runIds = useMemo(() => rows.map((r) => r.evidence?.id).filter((x): x is number => x != null), [rows]);
  const scopeAvail = !!s && runIds.length > 0 && runIds.length < s.evidence.length;
  const scope: Scope = !scopeAvail ? 'case' : scopePick ?? (done ? 'case' : 'run');
  const prevDone = useRef(done);
  useEffect(() => { if (done !== prevDone.current) { prevDone.current = done; setScopePick(null); } }, [done]);

  const setTab = (t: DashTab) => { if (t !== 'evidence') onFocusEv(null); go({ kind: 'case', cid, tab: t }); };
  const pickIssues = (f: IssueFilter) => { setIssueFilter(f); setTab('issues'); };
  const showLog = (jobId: number | null) => { setLogJob(jobId); setTab('log'); };

  const doExport = async () => {
    setExporting(true);
    try { await exportProcessingReport(cid, toast); } catch (e) { toast('error', 'Report failed', (e as Error).message); } finally { setExporting(false); }
  };
  const doExamine = async () => {
    if (!s) return;
    try { await openInExaminer(cid, s.case.path); } catch (e) { toast('error', 'Could not open Case Examiner', (e as Error).message); }
  };
  const togglePause = () => s && setQueue(s.case.path, cid, (x) => ({ ...x, paused: !x.paused, error: x.paused ? null : x.error }));

  if (status.error && !s) {
    return (
      <div className="pp-page pp-center">
        <Card padding="lg" className="pp-errorcard">
          <EmptyState icon={<CircleAlert size={22} />} title="Could not load this case" description={(status.error as Error).message}
            actions={<>
              <Button variant="secondary" leadingIcon={<ArrowLeft size={15} />} onClick={() => go({ kind: 'start' })}>Start screen</Button>
              <Button variant="primary" leadingIcon={<RotateCw size={15} />} onClick={() => status.refetch()}>Retry</Button>
            </>} />
        </Card>
      </div>
    );
  }

  const c = s?.case;
  const issueCount = s ? problemCount(s.totals.by_status) : 0;
  const meta = c ? [
    c.agency || c.unit ? [c.agency, c.unit].filter(Boolean).join(' / ') : null,
    c.examiner ? `Examiner ${c.examiner}` : null,
  ].filter(Boolean) as string[] : [];

  return (
    <div className="pp-page pp-dash">
      <header className="pp-pagehead">
        <div className="pp-pagehead__titles">
          <div className="ui-micro ui-muted">{c?.case_number ? `Case ${c.case_number}` : 'Case'}{s ? ` · ${s.evidence.length} evidence source${s.evidence.length === 1 ? '' : 's'}` : ''}{meta.map((m) => ` · ${m}`).join('')}</div>
          <h1 className="ui-display-l pp-pagehead__title">{c?.name || <Skeleton variant="text" width={320} />}</h1>
          {c && (
            <div className="pp-meta">
              <span className="ui-mono pp-meta__path" title={c.path}>{c.path}</span>
              {desk.api && <Button variant="ghost" size="sm" leadingIcon={<FolderOpen size={14} />} onClick={() => desk.api?.reveal(c.path)}>Show in Explorer</Button>}
            </div>
          )}
        </div>
        <div className="pp-pagehead__actions">
          <Button variant="secondary" leadingIcon={<Plus size={15} />} onClick={() => go({ kind: 'add', cid })}>Add evidence</Button>
          <Button variant="secondary" leadingIcon={<FileDown size={15} />} onClick={doExport} loading={exporting} disabled={!s || !s.evidence.length}>
            {exporting ? 'Preparing report…' : 'Export processing report'}
          </Button>
          <Button variant="primary" leadingIcon={<ExternalLink size={15} />} onClick={doExamine} disabled={!done || !s?.evidence.length}
            title={done ? 'Open this case in Case Examiner' : 'Available when processing has finished'}>Open in Case Examiner</Button>
        </div>
      </header>

      <div className="pp-tabrow">
        <PillTabs aria-label="Dashboard sections" value={tab} onChange={(t) => setTab(t as DashTab)} className="pp-tabs"
          items={[
            { id: 'processing', label: 'Processing' },
            { id: 'evidence', label: 'Evidence & activity', count: s ? s.evidence.length : undefined },
            { id: 'issues', label: 'Problem items', count: issueCount ? fmtNum(issueCount) : undefined },
            { id: 'log', label: 'Processing log' },
          ]} />
        {s && tab === 'processing' && s.evidence.length > 0 && (
          <div className="pp-scope" aria-label="Figures shown for">
            <span className="ui-micro ui-muted">Showing</span>
            {scopeAvail ? (
              <PillTabs aria-label="Scope of the figures" size="sm" value={scope} onChange={(v) => setScopePick(v as Scope)}
                items={[
                  { id: 'run', label: 'This run', count: `${runIds.length} of ${s.evidence.length}` },
                  { id: 'case', label: 'Whole case', count: s.evidence.length },
                ]} />
            ) : (
              <span className="pp-scope__fixed" title="This processor started no separate run: all figures are for the whole case">
                Whole case · {s.evidence.length} evidence source{s.evidence.length === 1 ? '' : 's'}
              </span>
            )}
          </div>
        )}
      </div>

      {s?.parsers && s.evidence.length > 0 && <ParsersBanner cid={cid} parsers={s.parsers} active={s.active} />}

      {!s ? (
        <SkeletonGroup label="Loading case…" className="pp-skelgrid">
          <Skeleton variant="card" height={180} />
          <Skeleton variant="card" height={120} />
          <Skeleton variant="card" height={260} />
        </SkeletonGroup>
      ) : tab === 'processing' ? (
        rows.length || fallbackRows.length
          ? <LiveView cid={cid} status={s} rows={rows.length ? rows : fallbackRows} isRun={rows.length > 0} sum={sum} queue={q}
              scope={scope} runIds={runIds} onOpenEvidence={(id) => onFocusEv(id)}
              onIssues={pickIssues} onLog={showLog} onExport={doExport} onExamine={doExamine} exporting={exporting} done={done}
              onAdd={() => go({ kind: 'add', cid })} onTogglePause={togglePause} />
          : (
            <Card padding="lg">
              <EmptyState icon={<HardDrive size={22} />} title="No evidence in this case yet"
                description="Add one or more evidence folders and choose processing options; processing starts right away."
                actions={<Button variant="primary" leadingIcon={<Plus size={15} />} onClick={() => go({ kind: 'add', cid })}>Add evidence</Button>} />
            </Card>
          )
      ) : tab === 'evidence' ? <EvidenceTab status={s} onIssues={pickIssues} onLog={showLog} onAdd={() => go({ kind: 'add', cid })} focus={focusEv} />
        : tab === 'issues' ? <IssuesTab cid={cid} status={s} filter={issueFilter} setFilter={setIssueFilter} />
          : <LogTab cid={cid} status={s} jobId={logJob} setJobId={setLogJob} />}
    </div>
  );
}
