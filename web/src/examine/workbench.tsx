// Case-level UI state shared by the menu bar, accelerators, status bar and the views:
// current selection, result/filter counts, and the case dialogs (Export…, Generate report…, Tag…).
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { FileOutput, FileText, LoaderCircle, Save, Download, FolderOpen } from 'lucide-react';
import { api } from '../api/client';
import type { CaseDetail, ExportRequest, SearchRequest } from '../api/types';
import { qk, useTrackJob } from '../lib/hooks';
import { fmtBytes, fmtNum, pct } from '../lib/format';
import { saveExportFile, saveReport, reportFileName } from '../lib/files';
import { bridge, joinPath, useDesktop } from '../lib/desktop';
import { TagDialog } from '../components/TagPicker';
import { Modal, Progress, useToast } from '../components/ui';

export interface Selection { ids: number[]; focus: number | null }
export interface ViewStats { results: number | null; filters: number; search?: SearchRequest; label?: string }
export type ExportScopeKind = 'selected' | 'results' | 'tag' | 'focus';
type CaseDialog = { kind: 'export'; scope?: ExportScopeKind } | { kind: 'report'; tagId?: number } | { kind: 'tag'; ids: number[] } | null;

interface Workbench {
  cid: string;
  caseInfo: CaseDetail | undefined;
  selection: Selection;
  setSelection: (s: Selection) => void;
  stats: ViewStats;
  setStats: (s: ViewStats) => void;
  /** checked items, else the focused item */
  targetIds: () => number[];
  openExport: (scope?: ExportScopeKind) => void;
  openReport: (tagId?: number) => void;
  openTag: (ids?: number[]) => void;
}

const Ctx = createContext<Workbench | null>(null);
export const useWorkbench = () => useContext(Ctx);

const EMPTY_SEL: Selection = { ids: [], focus: null };
const EMPTY_STATS: ViewStats = { results: null, filters: 0 };

export function WorkbenchProvider({ cid, caseInfo, children }: { cid: string; caseInfo: CaseDetail | undefined; children: ReactNode }) {
  const [selection, setSel] = useState<Selection>(EMPTY_SEL);
  const [stats, setSt] = useState<ViewStats>(EMPTY_STATS);
  const [dialog, setDialog] = useState<CaseDialog>(null);
  const toast = useToast();
  const selRef = useRef(selection);
  selRef.current = selection;

  const setSelection = useCallback((s: Selection) => {
    setSel((cur) => (cur.focus === s.focus && cur.ids.length === s.ids.length && cur.ids.every((x, i) => x === s.ids[i]) ? cur : s));
  }, []);
  const setStats = useCallback((s: ViewStats) => {
    setSt((cur) => (cur.results === s.results && cur.filters === s.filters && cur.label === s.label && JSON.stringify(cur.search) === JSON.stringify(s.search) ? cur : s));
  }, []);
  const targetIds = useCallback(() => {
    const s = selRef.current;
    return s.ids.length ? s.ids : s.focus != null ? [s.focus] : [];
  }, []);
  const openTag = useCallback((ids?: number[]) => {
    const t = ids ?? targetIds();
    if (!t.length) { toast('info', 'Nothing selected', 'Check items in the results (Space) or select an item first.'); return; }
    setDialog({ kind: 'tag', ids: t });
  }, [targetIds, toast]);
  const openExport = useCallback((scope?: ExportScopeKind) => setDialog({ kind: 'export', scope }), []);
  const openReport = useCallback((tagId?: number) => setDialog({ kind: 'report', tagId }), []);

  useEffect(() => { setSel(EMPTY_SEL); setSt(EMPTY_STATS); }, [cid]);

  const wb = useMemo<Workbench>(() => ({ cid, caseInfo, selection, setSelection, stats, setStats, targetIds, openExport, openReport, openTag }),
    [cid, caseInfo, selection, setSelection, stats, setStats, targetIds, openExport, openReport, openTag]);

  return (
    <Ctx.Provider value={wb}>
      {children}
      {dialog?.kind === 'tag' && <TagDialog itemIds={dialog.ids} onClose={() => setDialog(null)} />}
      {dialog?.kind === 'export' && <ExportDialog wb={wb} initial={dialog.scope} onClose={() => setDialog(null)} />}
      {dialog?.kind === 'report' && <ReportDialog wb={wb} initialTag={dialog.tagId} onClose={() => setDialog(null)} />}
    </Ctx.Provider>
  );
}

/** Views publish their checked/focused items so menus, accelerators and the status bar can act on them. */
export function usePublishSelection(ids: number[], focus: number | null) {
  const wb = useWorkbench();
  const key = `${ids.join(',')}|${focus}`;
  const set = wb?.setSelection;
  useEffect(() => { set?.({ ids, focus }); }, [key, set]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => set?.(EMPTY_SEL), [set]);
}
export function usePublishStats(s: ViewStats) {
  const wb = useWorkbench();
  const key = JSON.stringify(s);
  const set = wb?.setStats;
  useEffect(() => { set?.(s); }, [key, set]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => set?.(EMPTY_STATS), [set]);
}

// ------------------------------------------------------------------ Export… dialog
function ExportDialog({ wb, initial, onClose }: { wb: Workbench; initial?: ExportScopeKind; onClose: () => void }) {
  const { cid, selection, stats } = wb;
  const { api: desk } = useDesktop();
  const { data: tags } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const avail: Record<ExportScopeKind, boolean> = {
    selected: selection.ids.length > 0,
    focus: selection.focus != null,
    results: !!stats.search && (stats.results ?? 0) > 0,
    tag: !!tags?.some((t) => t.count > 0),
  };
  const firstAvail = (['selected', 'results', 'focus', 'tag'] as ExportScopeKind[]).find((k) => avail[k]) ?? 'tag';
  const [scope, setScope] = useState<ExportScopeKind>(initial && avail[initial] ? initial : firstAvail);
  const [tagId, setTagId] = useState<number | null>(null);
  const tagSel = tagId ?? tags?.find((t) => t.count > 0)?.id ?? null;
  const [natives, setNatives] = useState(true);
  const [family, setFamily] = useState(scope === 'tag');
  const [jobId, setJobId] = useState<number | null>(null);
  const { data: job } = useTrackJob(jobId);

  const req = (): ExportRequest => {
    const base = { include_natives: natives, include_family: family, format: 'zip' as const };
    if (scope === 'selected') return { ...base, item_ids: selection.ids };
    if (scope === 'focus') return { ...base, item_ids: selection.focus != null ? [selection.focus] : [] };
    if (scope === 'results') return { ...base, search: { ...stats.search, page: 1, page_size: 1000, facets: false } };
    return { ...base, tag_id: tagSel ?? undefined };
  };
  const start = useMutation({ mutationFn: () => api.exportItems(cid, req()), onSuccess: (r) => setJobId(r.job_id) });
  const active = job && (job.status === 'running' || job.status === 'queued');
  const file = job?.status === 'done' ? String(job.result?.file || '').split(/[\\/]/).pop() : '';
  const count = scope === 'selected' ? selection.ids.length : scope === 'focus' ? 1 : scope === 'results' ? stats.results ?? 0 : tags?.find((t) => t.id === tagSel)?.count ?? 0;

  const opt = (k: ExportScopeKind, children: ReactNode) => (
    <label key={k} className={`check radio-row ${avail[k] ? '' : 'disabled'}`}>
      <input type="radio" name="scope" disabled={!avail[k] || !!jobId} checked={scope === k} onChange={() => { setScope(k); setFamily(k === 'tag'); }} />
      <span>{children}</span>
    </label>
  );
  return (
    <Modal title={<span className="row"><FileOutput size={16} /> Export items</span>} onClose={onClose} width={560}
      footer={file ? (
        <>
          {desk && wb.caseInfo?.path && <button className="btn" onClick={() => bridge()?.reveal(joinPath(wb.caseInfo!.path!, 'exports', file))}><FolderOpen size={14} /> Show in case folder</button>}
          <span style={{ flex: 1 }} />
          <button className="btn" onClick={onClose}>Close</button>
          <button className="btn primary" onClick={() => saveExportFile(cid, wb.caseInfo?.path, file).then(onClose)}>{desk ? <><Save size={14} /> Save as…</> : <><Download size={14} /> Download</>}</button>
        </>
      ) : (
        <>
          <button className="btn" onClick={onClose}>{active ? 'Run in background' : 'Cancel'}</button>
          <button className="btn primary" disabled={!!jobId || start.isPending || !count} onClick={() => start.mutate()}>{active ? 'Exporting…' : `Export ${fmtNum(count)} item${count === 1 ? '' : 's'}`}</button>
        </>
      )}>
      <div className="col" style={{ gap: 6 }}>
        <div className="section-title">Items</div>
        {opt('selected', <>Checked items <span className="faint">({fmtNum(selection.ids.length)})</span></>)}
        {opt('results', <>All current results <span className="faint">({fmtNum(stats.results ?? 0)}{stats.filters ? ` · ${stats.filters} filter${stats.filters === 1 ? '' : 's'}` : ''})</span></>)}
        {opt('focus', 'Current item only')}
        <div className="row" style={{ gap: 8 }}>
          {opt('tag', 'Items tagged')}
          <select className="select" style={{ height: 26 }} disabled={scope !== 'tag' || !!jobId} value={tagSel ?? ''} onChange={(e) => setTagId(Number(e.target.value))}>
            {(tags || []).map((t) => <option key={t.id} value={t.id} disabled={!t.count}>{t.name} ({t.count})</option>)}
          </select>
        </div>
      </div>
      <div className="col" style={{ gap: 6 }}>
        <div className="section-title">Package</div>
        <label className="check"><input type="checkbox" checked={natives} disabled={!!jobId} onChange={(e) => setNatives(e.target.checked)} /> Include native files <span className="faint small">(hash-verified copies)</span></label>
        <label className="check"><input type="checkbox" checked={family} disabled={!!jobId} onChange={(e) => setFamily(e.target.checked)} /> Include family <span className="faint small">(parent email and attachments)</span></label>
        <div className="faint small">The ZIP contains <span className="mono">natives/</span>, <span className="mono">items.csv</span>, <span className="mono">manifest.json</span> (SHA-256 of every file) and <span className="mono">report.html</span>. The export is recorded in the audit log.</div>
      </div>
      {job && (
        <div className="card" style={{ padding: 12 }}>
          <div className="row small">
            {active ? <LoaderCircle size={14} className="spin" color="var(--accent)" /> : null}
            <b>{job.status === 'done' ? 'Export ready' : job.status === 'failed' ? 'Export failed' : 'Packaging…'}</b>
            <span className="muted ellipsis grow">{job.status === 'done' ? `${file} · ${fmtNum(Number(job.result?.count ?? 0))} items · ${fmtBytes(Number(job.result?.bytes ?? 0))}` : job.message}</span>
          </div>
          {active && <div style={{ marginTop: 8 }}><Progress value={pct(job.done, job.total)} indeterminate={!job.total} /></div>}
        </div>
      )}
    </Modal>
  );
}

// ------------------------------------------------------------------ Generate report… dialog
function ReportDialog({ wb, initialTag, onClose }: { wb: Workbench; initialTag?: number; onClose: () => void }) {
  const { cid } = wb;
  const { api: desk } = useDesktop();
  const { data: tags } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const [title, setTitle] = useState('');
  const [tagId, setTagId] = useState<number | ''>(initialTag ?? '');
  const [busy, setBusy] = useState(false);
  const go = async () => {
    setBusy(true);
    const t = tagId === '' ? undefined : tagId;
    await saveReport(cid, { tag_id: t, title: title.trim() || undefined }, reportFileName(wb.caseInfo?.name, t ? `tag-${tags?.find((x) => x.id === t)?.name ?? t}` : 'report'));
    setBusy(false);
    onClose();
  };
  return (
    <Modal title={<span className="row"><FileText size={16} /> Generate report</span>} onClose={onClose} width={500}
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn primary" disabled={busy} onClick={go}>{busy ? 'Generating…' : desk ? 'Generate & save…' : 'Generate'}</button></>}>
      <div className="muted small">HTML report with the case summary, evidence manifest hashes and the tagged items (metadata, hashes, paths).</div>
      <label className="field">Report title<input className="input" autoFocus value={title} onChange={(e) => setTitle(e.target.value)} placeholder={`e.g. Interim findings — ${wb.caseInfo?.name ?? 'case'}`} /></label>
      <label className="field">Items
        <select className="select" value={tagId} onChange={(e) => setTagId(e.target.value === '' ? '' : Number(e.target.value))}>
          <option value="">All tagged items</option>
          {(tags || []).map((t) => <option key={t.id} value={t.id}>Tag: {t.name} ({t.count})</option>)}
        </select>
      </label>
    </Modal>
  );
}
