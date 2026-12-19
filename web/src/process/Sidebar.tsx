// ref3 white sidebar: brand, New / Open case, current case (+ evidence with status dots), recent cases, readiness.
import { useMemo } from 'react';
import {
  Activity, Briefcase, Disc3, CircleCheck, FolderOpen, FolderPlus, HardDrive, House, LoaderCircle, Plus, ScrollText, TriangleAlert, Layers,
} from 'lucide-react';
import { BrandTile, NavTree, type NavItem, type NavSection } from '../ui';
import { fmtNum } from '../lib/format';
import { isActive, type ProcStatus } from './api';
import { Dot, jobState, problemCount, runDot } from './bits';
import { useCaseRows, useReadiness } from './hooks';
import { useQueue } from './queue';
import { jobFraction } from './dashboard/run';
import type { Go, View } from './App';

const EXPANDED = ['case'];

interface Props {
  view: View; go: Go; status?: ProcStatus; caseName: string; caseNo?: string;
  onOpenCase: () => void; openPath: (p: string) => void; opening: string | null;
  focusEv: number | null; onFocusEv: (id: number) => void;
}

function Readiness() {
  const rows = useReadiness().filter((r) => r.id !== 'cpu');
  return (
    <div className="pp-side__ready" aria-label="System readiness">
      <div className="pp-side__label">System readiness</div>
      {rows.map((r) => (
        <div key={r.id} className="pp-side__readyrow" title={`${r.label}: ${r.detail}`}>
          {r.ok === undefined ? <LoaderCircle size={14} className="pp-spin pp-faint" aria-hidden="true" />
            : r.ok ? <CircleCheck size={15} className="pp-ok" aria-hidden="true" /> : <TriangleAlert size={15} className="pp-warn" aria-hidden="true" />}
          <span className="pp-side__readylabel">{r.label}</span>
          <span className="pp-side__readyval ui-ellipsis">{r.short}</span>
          <span className="ui-sr-only">{r.ok === undefined ? 'checking' : r.ok ? 'ready' : 'not available'}</span>
        </div>
      ))}
    </div>
  );
}

export default function Sidebar({ view, go, status: s, caseName, caseNo, onOpenCase, openPath, opening, focusEv, onFocusEv }: Props) {
  const { rows: recent } = useCaseRows(8);
  const cid = view.kind === 'case' || view.kind === 'add' || view.kind === 'arrays' ? view.cid : null;
  const q = useQueue(s?.case.path);

  const sections = useMemo<NavSection[]>(() => {
    const out: NavSection[] = [{
      id: 'main',
      items: [
        { id: 'home', label: 'Start', icon: <House /> },
        { id: 'new', label: 'New case', icon: <FolderPlus />, count: <kbd className="pp-kbd">Ctrl N</kbd> },
        { id: 'open', label: 'Open case…', icon: <FolderOpen />, count: <kbd className="pp-kbd">Ctrl O</kbd> },
        { id: 'acquire', label: 'Acquire image…', icon: <Disc3 /> },
      ],
    }];
    if (cid) {
      const problems = s ? problemCount(s.totals.by_status) : 0;
      out.push({
        id: 'case',
        label: caseNo ? <>Current case · {caseNo}</> : 'Current case',
        items: [{
          id: 'case', label: caseName || '…', icon: <Briefcase />,
          children: [
            { id: 'tab:processing', label: 'Processing', icon: <Activity />, count: s?.active ? <Dot color="var(--cyan)" pulse label="Processing" /> : undefined },
            { id: 'tab:evidence', label: 'Evidence & activity', icon: <HardDrive />, count: s ? s.evidence.length : undefined },
            { id: 'tab:issues', label: 'Problem items', icon: <TriangleAlert />, count: problems ? fmtNum(problems) : undefined },
            { id: 'tab:log', label: 'Processing log', icon: <ScrollText /> },
            { id: 'tab:add', label: 'Add evidence', icon: <Plus /> },
            { id: 'arrays', label: 'RAID / multi-disk…', icon: <Layers /> },
          ],
        }],
      });
      const jobs = s?.jobs || [];
      const evItems: NavItem[] = (s?.evidence || []).map((e) => {
        const j = e.job_id != null ? jobs.find((x) => x.id === e.job_id) : undefined;
        const st = j ? jobState(j, jobs) : e.status === 'done' ? 'done' : e.status;
        const running = !!j && isActive(j) && st === 'running';
        return {
          id: `ev:${e.id}`,
          label: e.label,
          icon: <Dot color={runDot(st)} pulse={running} label={String(st)} />,
          count: running ? `${Math.floor(jobFraction(j) * 100)}%` : st === 'waiting' || st === 'starting' ? 'waiting' : fmtNum(e.item_count || e.stats?.items || 0),
        };
      });
      for (const p of q?.pending || []) {
        evItems.push({ id: `q:${p.key}`, label: p.label || p.path, icon: <Dot color={runDot('queued')} label="queued" />, count: q?.paused ? 'paused' : 'queued' });
      }
      if (evItems.length) out.push({ id: 'ev', label: 'Evidence', items: evItems });
    }
    const others = recent.filter((r) => r.id !== cid).slice(0, cid ? 4 : 6);
    if (others.length) {
      out.push({
        id: 'recent',
        label: 'Recent cases',
        items: others.map((r) => ({
          id: `recent:${r.path}`, label: r.name,
          icon: opening === r.path ? <LoaderCircle className="pp-spin" /> : <Briefcase />,
          disabled: !!r.error || (!!opening && opening !== r.path),
        })),
      });
    }
    return out;
  }, [cid, s, caseName, caseNo, recent, opening, q]);

  const value = view.kind === 'arrays' ? 'arrays' : view.kind === 'acquire' ? 'acquire' : view.kind === 'start' ? 'home' : view.kind === 'new' ? 'new' : view.kind === 'add' ? 'tab:add'
    : view.tab === 'evidence' && focusEv != null ? `ev:${focusEv}` : `tab:${view.tab}`;

  const onSelect = (id: string) => {
    if (id === 'home') go({ kind: 'start' });
    else if (id === 'new') go({ kind: 'new' });
    else if (id === 'open') onOpenCase();
    else if (id === 'acquire') go({ kind: 'acquire', cid: cid || undefined });
    else if (id === 'case' && cid) go({ kind: 'case', cid, tab: 'processing' });
    else if (id === 'tab:add' && cid) go({ kind: 'add', cid });
    else if (id === 'arrays' && cid) go({ kind: 'arrays', cid });
    else if (id.startsWith('tab:') && cid) go({ kind: 'case', cid, tab: id.slice(4) as 'processing' });
    else if (id.startsWith('ev:')) onFocusEv(Number(id.slice(3)));
    else if (id.startsWith('q:') && cid) go({ kind: 'case', cid, tab: 'processing' });
    else if (id.startsWith('recent:')) openPath(id.slice(7));
  };

  return (
    <aside className="pp-side">
      <button type="button" className="pp-brand" onClick={() => go({ kind: 'start' })} title="Arcanix MIRA — Multi-source Investigation & Review Analyzer · Start screen">
        <span className="pp-brand__logo" aria-hidden="true"><BrandTile app="process" size={36} /></span>
        <span className="pp-brand__name"><span className="pp-brand__co">Arcanix</span>MIRA Process</span>
      </button>
      <div className="pp-side__nav ui-scroll">
        <NavTree aria-label="MIRA Process navigation" sections={sections} value={value} onSelect={onSelect} collapsible={false} expanded={EXPANDED} onExpandedChange={() => undefined} />
      </div>
      <Readiness />
    </aside>
  );
}
