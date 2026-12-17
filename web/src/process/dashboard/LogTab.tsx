import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Copy, FolderOpen, ScrollText } from 'lucide-react';
import { useDesktop, joinPath } from '../../lib/desktop';
import { useToast } from '../../components/ui';
import { fmtDate } from '../../lib/format';
import { isActive, papi, type ProcStatus } from '../api';
import { SectionCard, clock } from '../bits';

export default function LogTab({ cid, status, jobId, setJobId }: { cid: string; status: ProcStatus; jobId: number | null; setJobId: (id: number | null) => void }) {
  const desk = useDesktop();
  const toast = useToast();
  const [level, setLevel] = useState<'all' | 'warn'>('all');
  const [follow, setFollow] = useState(true);
  const effective = jobId ?? status.log.job_id;
  const job = status.jobs.find((j) => j.id === effective);
  const own = effective === status.log.job_id;
  const q = useQuery({
    queryKey: ['plog', cid, effective],
    queryFn: () => papi.status(cid, { log_job: effective ?? undefined }),
    enabled: effective != null && !own,
    refetchInterval: job && isActive(job) ? 1500 : false,
  });
  const lines = (own ? status.log.lines : q.data?.log.lines) || [];
  const shown = level === 'all' ? lines : lines.filter((l) => l.level !== 'info');
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { if (follow && ref.current) ref.current.scrollTop = ref.current.scrollHeight; }, [shown, follow]);
  const copy = async () => {
    const text = shown.map((l) => `${clock(l.t, l.clock)} [${l.level}] ${l.msg}`).join('\n');
    try { await navigator.clipboard.writeText(text); toast('success', 'Log copied'); } catch { toast('error', 'Could not copy'); }
  };
  return (
    <div className="pp-page">
      <div className="pp-page-h">
        <h1>Processing log</h1>
        <span className="faint">Latest {lines.length} lines of the job log (phases, progress, problem items).</span>
      </div>
      <div className="pp-toolbar">
        <label className="row small" style={{ gap: 8 }}>Job
          <select className="select" value={effective ?? ''} onChange={(e) => setJobId(e.target.value ? Number(e.target.value) : null)}>
            {status.jobs.map((j) => {
              const ev = status.evidence.find((x) => x.id === j.evidence_id);
              return <option key={j.id} value={j.id}>#{j.id} · {ev?.label || 'ingest'} · {j.status}</option>;
            })}
          </select>
        </label>
        <div className="seg">
          <button className={level === 'all' ? 'on' : ''} onClick={() => setLevel('all')}>All</button>
          <button className={level === 'warn' ? 'on' : ''} onClick={() => setLevel('warn')}>Warnings & errors</button>
        </div>
        <label className="check small"><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> Follow</label>
        <div className="grow" />
        <button className="btn sm" onClick={copy} disabled={!shown.length}><Copy size={13} /> Copy</button>
        {desk.api && effective != null && <button className="btn sm" onClick={() => desk.api?.reveal(joinPath(status.case.path, 'logs', `ingest-${effective}.log`))}><FolderOpen size={13} /> Show log file</button>}
      </div>
      <SectionCard title={job ? `Job #${job.id}` : 'Log'} icon={<ScrollText size={15} />} sub={job ? `${job.status} · started ${fmtDate(job.started_at)}` : undefined} bodyClass="flush">
        <div className="pp-log full" ref={ref}>
          {shown.length === 0 ? <div className="faint">{effective == null ? 'No processing jobs yet.' : 'No log lines.'}</div> : shown.map((l, i) => (
            <div key={i} className={`ln ${l.level}`}><span className="tm">{clock(l.t, l.clock)}</span><span className="lv">{l.level}</span><span className="msg">{l.msg}</span></div>
          ))}
        </div>
      </SectionCard>
      <div className="faint small" style={{ marginTop: 8 }}>The complete log of every job is kept in the case folder: <span className="mono">{joinPath(status.case.path, 'logs')}</span></div>
    </div>
  );
}
