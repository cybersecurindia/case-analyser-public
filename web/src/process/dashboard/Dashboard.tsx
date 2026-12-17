// Processing dashboard: live processing view, case activity, problem items and log for one case.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Activity, ArrowLeft, Briefcase, ExternalLink, FileDown, FolderOpen, HardDrive, ListTree, LoaderCircle, Pause, Play, Plus, ScrollText, TriangleAlert,
} from 'lucide-react';
import { useDesktop } from '../../lib/desktop';
import { Empty, ErrorBox, SkeletonRows, useToast } from '../../components/ui';
import { papi } from '../api';
import { setQueue, useQueueRunner } from '../queue';
import { exportProcessingReport, openInExaminer } from '../report';
import type { Go } from '../App';
import { buildRun, caseRows, summarise } from './run';
import LiveView from './LiveView';
import EvidenceTab from './EvidenceTab';
import IssuesTab from './IssuesTab';
import LogTab from './LogTab';

export type DashTab = 'processing' | 'evidence' | 'issues' | 'log';

export default function Dashboard({ cid, tab, go }: { cid: string; tab: DashTab; go: Go }) {
  const qc = useQueryClient();
  const toast = useToast();
  const desk = useDesktop();
  const [issueFilter, setIssueFilter] = useState<{ status?: string; evidence_id?: number }>({});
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
  const q = useQueueRunner(cid, s?.case.path, s, refetch, onQueueError);

  const queuedWaiting = !!q && q.pending.length > 0 && !q.paused;
  pollFast.current = !!s?.active || queuedWaiting;

  // refresh dependents when a job finishes
  const prevActive = useRef<boolean | null>(null);
  useEffect(() => {
    if (!s) return;
    if (prevActive.current && !s.active) {
      qc.invalidateQueries({ queryKey: ['pissues', cid] });
      qc.invalidateQueries({ queryKey: ['kwlists', cid] });
      qc.invalidateQueries({ queryKey: ['cases'] });
    }
    prevActive.current = s.active;
  }, [s, qc, cid]);

  const rows = useMemo(() => (s ? buildRun(s, q) : []), [s, q]);
  const fallbackRows = useMemo(() => (s && !rows.length ? caseRows(s) : []), [s, rows.length]);
  const sum = useMemo(() => summarise(rows.length ? rows : fallbackRows, s ? Date.parse(s.now) : Date.now()), [rows, fallbackRows, s]);
  const done = !!s && !s.active && !(q?.pending.length);

  const setTab = (t: DashTab) => go({ kind: 'case', cid, tab: t });
  const pickIssues = (f: { status?: string; evidence_id?: number }) => { setIssueFilter(f); setTab('issues'); };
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
      <div className="pp-center">
        <div className="card" style={{ maxWidth: 560 }}>
          <ErrorBox error={status.error} />
          <div className="row" style={{ padding: '0 12px 12px' }}>
            <button className="btn" onClick={() => go({ kind: 'start' })}><ArrowLeft size={14} /> Start screen</button>
            <button className="btn" onClick={() => status.refetch()}>Retry</button>
          </div>
        </div>
      </div>
    );
  }

  const issueCount = s ? Object.entries(s.totals.by_status).reduce((a, [k, v]) => a + (k === 'ok' ? 0 : v), 0) : 0;
  const c = s?.case;
  const nav: { id: DashTab; label: string; icon: JSX.Element; badge?: React.ReactNode }[] = [
    { id: 'processing', label: 'Processing', icon: <Activity size={15} />, badge: s?.active ? <span className="pp-live" title="Processing" /> : null },
    { id: 'evidence', label: 'Evidence & activity', icon: <HardDrive size={15} />, badge: s ? <span className="pp-navn">{s.evidence.length}</span> : null },
    { id: 'issues', label: 'Problem items', icon: <TriangleAlert size={15} />, badge: issueCount ? <span className="pp-navn warn">{issueCount.toLocaleString('en-US')}</span> : null },
    { id: 'log', label: 'Processing log', icon: <ScrollText size={15} /> },
  ];

  return (
    <div className="pp-split">
      <aside className="pp-rail">
        <div className="pp-casecard">
          <div className="row" style={{ gap: 10, alignItems: 'flex-start' }}>
            <span className="caticon" style={{ width: 34, height: 34, background: 'color-mix(in srgb, var(--accent) 15%, transparent)', color: 'var(--accent)' }}><Briefcase size={17} /></span>
            <div className="grow" style={{ minWidth: 0 }}>
              <div className="pp-casename" title={c?.name}>{c?.name || '…'}</div>
              {c?.case_number && <div className="pp-casenum" style={{ marginLeft: 0 }}>{c.case_number}</div>}
            </div>
          </div>
          {c && (
            <div className="pp-casemeta">
              {(c.agency || c.unit) && <div><span>Agency</span>{[c.agency, c.unit].filter(Boolean).join(' / ')}</div>}
              {c.examiner && <div><span>Examiner</span>{c.examiner}</div>}
              <div title={c.path}><span>Folder</span><span className="mono ellipsis">{c.path}</span></div>
            </div>
          )}
          {desk.api && c && <button className="btn ghost sm" style={{ alignSelf: 'flex-start' }} onClick={() => desk.api?.reveal(c.path)}><FolderOpen size={13} /> Show in Explorer</button>}
        </div>
        <nav className="pp-nav">
          {nav.map((n) => (
            <button key={n.id} className={`pp-navi ${tab === n.id ? 'on' : ''}`} onClick={() => setTab(n.id)}>
              {n.icon}<span className="grow">{n.label}</span>{n.badge}
            </button>
          ))}
        </nav>
        {q && (q.pending.length > 0 || q.paused) && (
          <div className={`pp-queuebox ${q.paused ? 'paused' : ''}`}>
            <div className="row"><ListTree size={14} /><b className="grow">{q.paused ? 'Queue paused' : 'Queue'}</b><span className="faint small">{q.pending.length} waiting</span></div>
            <button className="btn sm" onClick={togglePause}>{q.paused ? <><Play size={13} /> Resume queue</> : <><Pause size={13} /> Pause queue</>}</button>
            <div className="faint tiny">{q.paused ? 'No new source is started. The running source (if any) continues.' : 'The next source starts when the current one finishes.'}</div>
          </div>
        )}
        {s && s.background_jobs.length > 0 && (
          <div className="pp-bgjobs small"><LoaderCircle size={13} className="spin" /> {s.background_jobs.map((j) => j.kind).join(', ')} job running</div>
        )}
        <div className="grow" />
        <div className="col" style={{ gap: 8 }}>
          <button className="btn" onClick={() => go({ kind: 'add', cid })}><Plus size={14} /> Add evidence</button>
          <button className="btn" onClick={doExport} disabled={!s || exporting || !s.evidence.length}><FileDown size={14} /> {exporting ? 'Preparing report…' : 'Export processing report'}</button>
          <button className="btn primary" onClick={doExamine} disabled={!done || !s?.evidence.length}
            title={done ? 'Open this case in Case Examiner' : 'Available when processing has finished'}><ExternalLink size={14} /> Open in Case Examiner</button>
        </div>
      </aside>
      <main className="pp-main">
        {!s ? <div style={{ padding: 20 }}><SkeletonRows n={10} h={22} /></div>
          : tab === 'processing' ? (
            rows.length || fallbackRows.length
              ? <LiveView cid={cid} status={s} rows={rows.length ? rows : fallbackRows} isRun={rows.length > 0} sum={sum} queue={q}
                  onIssues={pickIssues} onLog={showLog} onExport={doExport} onExamine={doExamine} exporting={exporting} done={done}
                  onAdd={() => go({ kind: 'add', cid })} />
              : <div className="pp-center"><div className="card" style={{ maxWidth: 560 }}>
                  <Empty icon={<HardDrive size={22} />} title="No evidence in this case yet"
                    action={<button className="btn primary" onClick={() => go({ kind: 'add', cid })}><Plus size={14} /> Add evidence</button>}>
                    Add one or more evidence folders and choose processing options; processing starts right away.
                  </Empty></div></div>
          ) : tab === 'evidence' ? <EvidenceTab status={s} onIssues={pickIssues} onLog={showLog} onAdd={() => go({ kind: 'add', cid })} />
            : tab === 'issues' ? <IssuesTab cid={cid} status={s} filter={issueFilter} setFilter={setIssueFilter} />
              : <LogTab cid={cid} status={s} jobId={logJob} setJobId={setLogJob} />}
      </main>
    </div>
  );
}

