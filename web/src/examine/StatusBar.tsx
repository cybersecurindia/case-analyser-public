import { useNavigate } from 'react-router-dom';
import { Briefcase, CheckSquare, Filter, Files, LoaderCircle, Lock, TriangleAlert, User, ZoomIn } from 'lucide-react';
import type { CaseDetail, Job } from '../api/types';
import { fmtNum, pct, useTzMode } from '../lib/format';
import { useZoom, zoomReset } from '../lib/zoom';
import { useDesktop, bridge } from '../lib/desktop';
import { useExaminerName } from '../lib/hooks';
import { useContextMenu } from '../components/Menu';
import { copyItem } from './itemMenu';
import { useWorkbench } from './workbench';
import { useShell } from './shell';

function JobStatus({ jobs, cid }: { jobs: Job[]; cid: string }) {
  const nav = useNavigate();
  const running = jobs.filter((j) => j.status === 'running' || j.status === 'queued');
  if (!running.length) return <span className="sb-item" title="No background jobs"><span className="sb-ready" aria-hidden="true" />Ready</span>;
  const j = running[0];
  return (
    <button className="sb-item sb-btn" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/evidence`)} title={`${running.length} background job(s) — click for details`}>
      <LoaderCircle size={12} className="spin" />
      <span style={{ textTransform: 'capitalize' }}>{j.kind}</span>
      <span className="sb-prog"><span style={{ width: `${j.total ? pct(j.done, j.total) : 30}%` }} className={j.total ? '' : 'indet'} /></span>
      <span>{j.total ? `${Math.round(pct(j.done, j.total))}%` : j.phase || 'queued'}{running.length > 1 ? ` +${running.length - 1}` : ''}</span>
    </button>
  );
}

export function StatusBar({ caseInfo, jobs }: { caseInfo?: CaseDetail; jobs?: Job[] }) {
  const wb = useWorkbench();
  const zoom = useZoom();
  const tz = useTzMode();
  const shell = useShell();
  const { status } = useDesktop();
  const ctx = useContextMenu();
  const examiner = useExaminerName();
  const stats = wb?.stats;
  const sel = wb?.selection.ids.length ?? 0;
  return (
    <footer className="statusbar" onContextMenu={(e) => e.preventDefault()}>
      {caseInfo ? (
        <>
          <span className="sb-item sb-case" title={caseInfo.path || caseInfo.id}
            onContextMenu={(e) => ctx(e, [copyItem('Copy case path', () => caseInfo.path), ...(status === 'desktop' && caseInfo.path ? [{ label: 'Show case folder', onClick: () => { bridge()?.reveal(caseInfo.path!); } }] : [])])}>
            <Briefcase size={12} /> <b>{caseInfo.name}</b>
            {caseInfo.path && <span className="mono ellipsis sb-path">{caseInfo.path}</span>}
          </span>
          <span className="sb-item" title="Indexed items in the case"><Files size={12} /> {fmtNum(caseInfo.items)} items</span>
          {stats && stats.results != null && <span className="sb-item" title="Items matching the current view">{fmtNum(stats.results)} shown</span>}
          {stats && <span className={`sb-item ${stats.filters ? 'sb-on' : ''}`} title="Active filters"><Filter size={12} /> {stats.filters} filter{stats.filters === 1 ? '' : 's'}</span>}
          <span className={`sb-item ${sel ? 'sb-on' : ''}`} title="Checked items"><CheckSquare size={12} /> {fmtNum(sel)} selected</span>
          {jobs && <JobStatus jobs={jobs} cid={caseInfo.id} />}
        </>
      ) : <span className="sb-item">No case open</span>}
      <span style={{ flex: 1 }} />
      {caseInfo && (caseInfo.read_only || caseInfo.portable_of) && <span className="sb-item sb-flag sb-flag--portable" title={caseInfo.portable_of ? `Portable copy of “${caseInfo.portable_of}” — examination only, nothing can be changed` : 'This case is read-only'}><Lock size={11} /> Read-only portable case</span>}
      {caseInfo && caseInfo.self_contained === false && <span className="sb-item sb-flag sb-flag--warn" title="Some evidence was indexed without stored originals: the source media is still needed to open or export those files"><TriangleAlert size={11} /> Not self-contained</span>}
      {caseInfo && !(caseInfo.read_only || caseInfo.portable_of) && <span className="sb-item sb-ro" title="Evidence is opened read-only. Tags, notes, keyword lists and exports are stored in the case; source evidence is never modified."><Lock size={11} /> Evidence read-only</span>}
      <button className="sb-item sb-btn" onClick={() => shell.dialog('options')} title="Examiner name (audit log) — click to change"><User size={12} /> {examiner || 'Set examiner…'}</button>
      <button className="sb-item sb-btn" onClick={() => shell.dialog('options')} title="Timestamp display">{tz === 'utc' ? 'UTC' : 'Local time'}</button>
      {zoom !== 1 && <button className="sb-item sb-btn" onClick={zoomReset} title="Zoom — click to reset"><ZoomIn size={12} /> {Math.round(zoom * 100)}%</button>}
    </footer>
  );
}
