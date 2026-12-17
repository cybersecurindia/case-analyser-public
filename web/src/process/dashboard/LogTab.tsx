import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Copy, FolderOpen } from 'lucide-react';
import { useDesktop, joinPath } from '../../lib/desktop';
import { fmtDate } from '../../lib/format';
import { Button, Card, PillSelect, PillTabs, Toggle } from '../../ui';
import { isActive, papi, type ProcStatus } from '../api';
import { useNotify } from '../notify';
import { clock } from '../bits';

export default function LogTab({ cid, status, jobId, setJobId }: { cid: string; status: ProcStatus; jobId: number | null; setJobId: (id: number | null) => void }) {
  const desk = useDesktop();
  const toast = useNotify();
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
    <div className="pp-stack">
      <Card padding="md" className="pp-filterbar">
        <div className="pp-filterbar__row">
          {status.jobs.length > 0 && (
            <PillSelect label="Job" value={effective != null ? String(effective) : ''} onChange={(v) => setJobId(v ? Number(v) : null)}
              options={status.jobs.map((j) => {
                const ev = status.evidence.find((x) => x.id === j.evidence_id);
                return { value: String(j.id), label: `#${j.id} · ${ev?.label || 'ingest'} · ${j.status}` };
              })} />
          )}
          <PillTabs aria-label="Log level" size="sm" value={level} onChange={(v) => setLevel(v as 'all' | 'warn')}
            items={[{ id: 'all', label: 'All' }, { id: 'warn', label: 'Warnings & errors' }]} />
          <Toggle size="sm" label="Follow" checked={follow} onChange={setFollow} switchFirst />
          <div className="pp-grow" />
          <Button size="sm" variant="secondary" leadingIcon={<Copy size={14} />} onClick={copy} disabled={!shown.length}>Copy</Button>
          {desk.api && effective != null && (
            <Button size="sm" variant="secondary" leadingIcon={<FolderOpen size={14} />}
              onClick={() => desk.api?.reveal(joinPath(status.case.path, 'logs', `ingest-${effective}.log`))}>Show log file</Button>
          )}
        </div>
      </Card>
      <Card padding="md" title={job ? `Job #${job.id}` : 'Log'}
        subtitle={job ? `${job.status} · started ${fmtDate(job.started_at)} · latest ${lines.length} lines (phases, progress, problem items)` : undefined}>
        <div className="pp-log is-full ui-scroll" ref={ref} role="log">
          {shown.length === 0 ? <div className="ui-muted">{effective == null ? 'No processing jobs yet.' : 'No log lines.'}</div> : shown.map((l, i) => (
            <div key={i} className={`pp-log__ln is-${l.level}`}>
              <span className="pp-log__tm">{clock(l.t, l.clock)}</span><span className="pp-log__lv">{l.level}</span><span className="pp-log__msg">{l.msg}</span>
            </div>
          ))}
        </div>
        <div className="ui-small ui-muted">The complete log of every job is kept in the case folder: <span className="ui-mono pp-break">{joinPath(status.case.path, 'logs')}</span></div>
      </Card>
    </div>
  );
}
