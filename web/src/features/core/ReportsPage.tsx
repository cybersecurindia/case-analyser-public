// Report builder (route /cases/:caseId/reports): findings folders → court report in HTML, PDF and Word.
// Generated files live in <case>/exports/ with a SHA-256 recorded at generation (re-verified on download).
import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, Download, ExternalLink, FileCheck2, FileText, FolderOpen, Inbox, Save } from 'lucide-react';
import {
  Badge, Button, Card, Checkbox, EmptyState, IconButton, PillSelect, Skeleton, StripedProgress, Toggle, cx,
} from '../../ui';
import { api } from '../../api/client';
import { useCaseDetail, useCaseId, useExaminerName } from '../../lib/hooks';
import { bridge, joinPath, useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { coreApi, findingsHref, fk, type ReportFile, type ReportInclude, type ReportRecord } from './api';
import { orderFolders } from './BookmarkDialog';
import { HashValue } from './parts';
import { ExceptionReportDialog } from './ReportsPageExceptions';
import { PluginReportsCard } from '../plugins/PluginReportsCard';
import { TextArea, TextInput } from './fields';
import { errMsg, useNotify } from './notify';
import './core.css';

type Fmt = 'html' | 'pdf' | 'docx';
const FMT_LABEL: Record<string, string> = { html: 'HTML', pdf: 'PDF', docx: 'Word' };
const FMT_FILTER: Record<string, string> = { html: 'HTML document (*.html)', pdf: 'PDF document (*.pdf)', docx: 'Word document (*.docx)' };

/** Include options; `exceptions` = annex "Exceptions and reconciliation" (analyser/features/exceptions.py). */
type Include = ReportInclude & { exceptions?: boolean; chronology?: boolean; qa_review?: boolean | null; diary?: boolean; tags?: boolean | number[]; tagged_messages?: boolean | number[]; key_evidence?: boolean; supertimeline?: boolean; remote_access?: boolean; connections?: number[] | false; exhibit?: boolean };

const SECTIONS: { key: keyof Include; label: string; desc: string }[] = [
  { key: 'cover', label: 'Cover page', desc: 'Case, examiner, date, tool and version' },
  { key: 'toc', label: 'Table of contents', desc: '' },
  { key: 'case_summary', label: 'Case summary', desc: 'Item, e-mail, entity and duplicate counts' },
  { key: 'evidence', label: 'Evidence sources', desc: 'Label, custodian, source path, manifest SHA-256' },
  { key: 'methodology', label: 'Methodology', desc: 'Processing options, OCR engine, hashing, time-zone statement' },
  { key: 'findings', label: 'Findings', desc: 'By folder, with examiner comments and provenance tables' },
  { key: 'excerpts', label: 'Excerpts', desc: 'Quoted text, chat messages and hex with their hashes' },
  { key: 'thumbnails', label: 'Thumbnails', desc: 'Pictures that are findings' },
  { key: 'linked_data', label: 'Linked data', desc: 'Only links you kept included' },
  { key: 'hash_hits', label: 'Hash-set hits', desc: 'Appendix of known-bad / alert matches' },
  { key: 'audit_summary', label: 'Audit summary', desc: 'Appendix of examiner actions' },
  { key: 'exceptions', label: 'Include exceptions annex', desc: 'Items not fully processed and the reconciliation of every source file' },
  { key: 'exhibit', label: 'Include technical details of exhibits', desc: 'Per evidence: device identity, image segments and hashes, volume layout (sectors and bytes), how encrypted volumes were unlocked, processing summary — each value with its source' },
  { key: 'chronology', label: 'Include fact chronology annex', desc: 'Dated facts with status, people and their source findings (Chronology page)' },
  { key: 'qa_review', label: 'Include peer review (QA) annex', desc: 'Checklist, per-finding verdicts and sign-off of each QA review (on by default when the case has a review)' },
  { key: 'diary', label: 'Include case diary annex', desc: 'The contemporaneous examination record with its hash-chain head' },
  { key: 'tags', label: 'Include tag summary annex', desc: 'Items per tag (with families), per custodian / evidence, and the tagged items with path, SHA-256 and document date' },
  { key: 'tagged_messages', label: 'Include tagged messages annex', desc: 'Chat messages, calls, locations and other records tagged individually, grouped by tag, with source item and locator' },
  { key: 'key_evidence', label: 'Include key evidence annex', desc: 'Starred items and records in your rank order, with snapshot hashes, verification, notes, thumbnails and message text' },
  { key: 'supertimeline', label: 'Include super timeline annex', desc: 'Every timestamped event in time order (first 2,000; export the full list from the Super timeline page) with source and time-basis notes' },
  { key: 'remote_access', label: 'Include remote access annex', desc: 'Remote-control sessions (AnyDesk, TeamViewer, RDP …), files transferred and where they are in the case (rule + confidence), files not found, and fraud indicators labelled as investigative leads' },
];

const MARKINGS = ['CONFIDENTIAL — LAW ENFORCEMENT SENSITIVE', 'OFFICIAL-SENSITIVE', 'RESTRICTED', 'SECRET', 'NOT PROTECTIVELY MARKED'];

interface FolderRow { id: number | null; name: string; count: number; depth: number; on: boolean }

export function ReportsPage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const notify = useNotify();
  const examinerName = useExaminerName();
  // "Exception report…" dialog: Examiner Tools menu opens this page with ?exceptions=1
  const [sp, setSp] = useSearchParams();
  const excOpen = sp.get('exceptions') === '1';
  const setExcOpen = (v: boolean) => setSp((p) => { const n = new URLSearchParams(p); if (v) n.set('exceptions', '1'); else n.delete('exceptions'); return n; }, { replace: true });
  const cs = useCaseDetail(cid).data;
  const folders = useQuery({ queryKey: fk.folders(cid), queryFn: () => coreApi.folders(cid) });
  const all = useQuery({ queryKey: fk.list(cid, 'all'), queryFn: () => coreApi.findings(cid, {}) });
  const lists = useQuery({ queryKey: ['case', cid, 'keyword-lists'], queryFn: () => api.keywordLists(cid), meta: { silent: true } });
  const reports = useQuery({ queryKey: fk.reports(cid), queryFn: () => coreApi.reports(cid) });

  // ------------------------------------------------ builder state
  const [title, setTitle] = useState('');
  const [rows, setRows] = useState<FolderRow[] | null>(null);
  const [inc, setInc] = useState<Include>({
    cover: true, toc: true, case_summary: true, evidence: true, methodology: true, findings: true, linked_data: true,
    excerpts: true, thumbnails: true, search_terms: null, hash_hits: true, audit_summary: true, exceptions: true, chronology: false, diary: false, exhibit: true,
  });
  // File provenance annex (features/connections): item ids queued from the File provenance page ("Add to report")
  const [provIds, setProvIds] = useState(() => { try { return (JSON.parse(localStorage.getItem(`ca.report.provenance.${cid}`) || '[]') as number[]).join(', '); } catch { return ''; } });
  const [notes, setNotes] = useState('');
  const [formats, setFormats] = useState<Fmt[]>(['html', 'pdf', 'docx']);
  const [examiner, setExaminer] = useState('');
  const [marking, setMarking] = useState(MARKINGS[0]);
  const [customMarking, setCustomMarking] = useState('');
  useEffect(() => { if (!examiner) setExaminer(examinerName || cs?.examiner || ''); }, [examinerName, cs?.examiner]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!title && cs?.name) setTitle(`${cs.name} — Forensic examination report`); }, [cs?.name]); // eslint-disable-line react-hooks/exhaustive-deps

  // folder rows follow the board order; keep the examiner's on/off + order when folders change
  const unfiled = (all.data?.items || []).filter((f) => f.folder_id == null).length;
  useEffect(() => {
    if (!folders.data) return;
    const fresh: FolderRow[] = orderFolders(folders.data).map(({ f, depth }) => ({ id: f.id, name: f.name, count: f.count, depth, on: true }));
    if (unfiled) fresh.push({ id: null, name: 'Unfiled', count: unfiled, depth: 0, on: false });
    setRows((prev) => {
      if (!prev) return fresh;
      const known = new Map(prev.map((r) => [r.id, r]));
      const kept = prev.filter((r) => fresh.some((x) => x.id === r.id)).map((r) => ({ ...fresh.find((x) => x.id === r.id)!, on: r.on }));
      return [...kept, ...fresh.filter((x) => !known.has(x.id))];
    });
  }, [folders.data, unfiled]);
  const move = (i: number, d: number) => setRows((rs) => {
    if (!rs) return rs;
    const j = i + d;
    if (j < 0 || j >= rs.length) return rs;
    const n = rs.slice(); [n[i], n[j]] = [n[j], n[i]]; return n;
  });
  const chosen = (rows || []).filter((r) => r.on);
  const nFindings = chosen.reduce((s, r) => s + r.count, 0);

  // ------------------------------------------------ generate → job
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useQuery({
    queryKey: ['case', cid, 'job', jobId],
    queryFn: () => api.job(cid, jobId!),
    enabled: jobId != null,
    refetchInterval: (q) => (q.state.data && !['queued', 'running'].includes(q.state.data.status) ? false : 700),
    staleTime: 0,
  });
  const [lastReport, setLastReport] = useState<number | null>(null);
  useEffect(() => {
    const j = job.data;
    if (!j || ['queued', 'running'].includes(j.status)) return;
    qc.invalidateQueries({ queryKey: fk.reports(cid) });
    if (j.status === 'done') {
      const rid = (j.result as { report_id?: number } | null)?.report_id ?? null;
      setLastReport(rid);
      const files = ((j.result as { files?: ReportFile[] } | null)?.files || []).map((f) => FMT_LABEL[f.format] ?? f.format);
      notify({ title: 'Report generated', description: `${files.join(', ')} — hashes recorded in the audit log`, tone: 'success' });
    } else notify({ title: j.status === 'cancelled' ? 'Report cancelled' : 'Report failed', description: j.message || undefined, tone: 'alert' });
    setJobId(null);
  }, [job.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const running = jobId != null;

  const generate = useMutation({
    mutationFn: () => coreApi.createReport(cid, {
      title: title.trim() || 'Forensic examination report',
      folders: chosen.map((r) => r.id),
      include: { ...({ ...inc, connections: provIds.split(/[\s,;]+/).map(Number).filter((n) => Number.isInteger(n) && n > 0) } as Include), notes: notes.trim() || undefined },
      formats,
      examiner: examiner.trim() || undefined,
      confidentiality: marking === '__custom__' ? customMarking.trim() : marking,
    }),
    onSuccess: (r) => setJobId(r.job_id),
    onError: (e) => notify({ title: 'Could not start the report', description: errMsg(e), tone: 'alert' }),
  });
  const canGo = !running && !generate.isPending && formats.length > 0 && chosen.length > 0 && !(marking === '__custom__' && !customMarking.trim());

  const total = all.data?.total ?? 0;
  const pct = job.data && job.data.total ? (job.data.done / job.data.total) * 100 : undefined;

  return (
    <div className="fx-page fx-reports ui-app">
      <header className="fx-head">
        <div className="fx-head__title">
          <h1 className="ui-display-l">Reports</h1>
          <div className="ui-muted fx-head__sub">Findings → a court report. Every format has the same content; each file's SHA-256 is recorded in the audit log.</div>
        </div>
        <span className="fx-grow" />
        <Button variant="secondary" leadingIcon={<FileCheck2 size={15} />} onClick={() => setExcOpen(true)}
          title="Every item not fully processed and the reconciliation of every source file">Exception report…</Button>
      </header>
      <ExceptionReportDialog cid={cid} open={excOpen} onClose={() => setExcOpen(false)} />

      <div className="fx-rep__cols">
        <div className="fx-rep__builder ui-scroll">
          {total === 0 && !all.isLoading && (
            <Card variant="note" title="No findings yet">
              <div>The report is built from your findings. Bookmark items in Analyse (Ctrl+B) and file them into folders first.</div>
              <div><Button size="sm" variant="secondary" onClick={() => nav(findingsHref(cid))}>Open Findings</Button></div>
            </Card>
          )}
          <Card title="Report" subtitle="Title, examiner and protective marking appear on the cover and every page.">
            <TextInput label="Title" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} />
            <div className="fx-grid2">
              <TextInput label="Examiner" value={examiner} onChange={(e) => setExaminer(e.target.value)} placeholder="Name, rank, number" maxLength={120} />
              <div className="fx-field">
                <span className="fx-field__label ui-micro">Confidentiality marking</span>
                <PillSelect label="Confidentiality marking" value={marking} onChange={setMarking}
                  options={[...MARKINGS.map((m) => ({ value: m, label: m })), { value: '__custom__', label: 'Custom…' }]} />
                {marking === '__custom__' && <TextInput value={customMarking} onChange={(e) => setCustomMarking(e.target.value)} placeholder="Marking text" aria-label="Custom marking" maxLength={160} />}
              </div>
            </div>
          </Card>

          <Card title="Chapters" subtitle={`Folders in report order · ${fmtNum(chosen.length)} chosen · ${fmtNum(nFindings)} findings`}>
            {!rows ? <Skeleton lines={4} /> : rows.length === 0 ? (
              <div className="ui-small ui-muted">No folders yet — create them on the Findings board.</div>
            ) : (
              <ol className="fx-chapters">
                {rows.map((r, i) => (
                  <li key={r.id ?? 'unfiled'} className={cx('fx-chapter', !r.on && 'is-off')} style={{ paddingLeft: 10 + r.depth * 18 }}>
                    <Checkbox checked={r.on} onChange={(v) => setRows((rs) => rs!.map((x, k) => (k === i ? { ...x, on: v } : x)))}
                      label={<span className="fx-chapter__name">{r.id == null ? <Inbox size={14} aria-hidden="true" /> : null}{r.name}</span>} />
                    <span className="fx-grow" />
                    <span className="ui-small ui-muted ui-tnum">{r.count} finding{r.count === 1 ? '' : 's'}</span>
                    <IconButton size="sm" variant="ghost" label={`Move ${r.name} up`} icon={<ArrowUp size={14} />} disabled={i === 0} onClick={() => move(i, -1)} />
                    <IconButton size="sm" variant="ghost" label={`Move ${r.name} down`} icon={<ArrowDown size={14} />} disabled={i === rows.length - 1} onClick={() => move(i, 1)} />
                  </li>
                ))}
              </ol>
            )}
          </Card>

          <Card title="Contents">
            <div className="fx-sections">
              {SECTIONS.map((s) => (
                <Toggle key={s.key} size="sm" label={s.label} description={s.desc || undefined}
                  checked={s.key === 'qa_review' ? inc.qa_review !== false : !!inc[s.key]} onChange={(v) => setInc((x) => ({ ...x, [s.key]: s.key === 'qa_review' ? (v ? null : false) : v }))} />
              ))}
            </div>
            <div className="fx-grid2">
              <div className="fx-field">
                <span className="fx-field__label ui-micro">Search term report (appendix)</span>
                <PillSelect label="Search term report" value={inc.search_terms == null ? 'none' : String(inc.search_terms)}
                  onChange={(v) => setInc((x) => ({ ...x, search_terms: v === 'none' ? null : Number(v) }))}
                  options={[{ value: 'none', label: 'Not included' }, ...(lists.data || []).map((l) => ({ value: String(l.id), label: `${l.name} (${l.terms.length} terms)` }))]} />
              </div>
              <div className="fx-field">
                <span className="fx-field__label ui-micro">Formats</span>
                <div className="fx-formats">
                  {(['html', 'pdf', 'docx'] as Fmt[]).map((f) => (
                    <Checkbox key={f} checked={formats.includes(f)} label={FMT_LABEL[f]}
                      onChange={(v) => setFormats((xs) => (v ? (['html', 'pdf', 'docx'] as Fmt[]).filter((y) => y === f || xs.includes(y)) : xs.filter((y) => y !== f)))} />
                  ))}
                </div>
              </div>
            </div>
            <TextInput label="File provenance annex — item IDs (optional)" value={provIds} placeholder="e.g. 1234, 5678 — added from the File provenance page"
              onChange={(e) => { setProvIds(e.target.value); try { localStorage.setItem(`ca.report.provenance.${cid}`, JSON.stringify(e.target.value.split(/[\s,;]+/).map(Number).filter((n) => Number.isInteger(n) && n > 0))); } catch { /* storage unavailable */ } }} />
            <TextArea label="Examiner notes (optional)" value={notes} onChange={(e) => setNotes(e.target.value)} rows={3} placeholder="Declaration, scope or limitations — printed in the report." />
          </Card>
          <PluginReportsCard cid={cid} casePath={cs?.path} />

        </div>

        <div className="fx-rep__list ui-scroll">
          <Card variant="dark" className="fx-generate">
            {running ? (
              <div className="fx-generate__run">
                <div className="fx-generate__row"><b>Generating…</b><span className="fx-grow" /><span className="ui-small">{job.data?.phase || 'queued'}</span></div>
                <StripedProgress value={pct} label="Report progress" />
                <div className="ui-small">{job.data?.message || 'Starting'}</div>
              </div>
            ) : (
              <div className="fx-generate__row">
                <div>
                  <div className="fx-generate__big ui-tnum">{fmtNum(nFindings)}</div>
                  <div className="ui-small">findings in {chosen.length} chapter{chosen.length === 1 ? '' : 's'} · {formats.map((f) => FMT_LABEL[f]).join(', ') || 'no format'}</div>
                </div>
                <span className="fx-grow" />
                <Button variant="accent" size="lg" leadingIcon={<FileText size={17} />} disabled={!canGo} loading={generate.isPending} onClick={() => generate.mutate()}>Generate report</Button>
              </div>
            )}
          </Card>
          <div className="fx-rep__listhead"><h2 className="ui-title">Generated reports</h2><span className="ui-small ui-muted">{reports.data?.length ?? 0}</span></div>
          {reports.isLoading ? <Card><Skeleton lines={5} /></Card> : !reports.data?.length ? (
            <Card><EmptyState size="sm" icon={<FileText />} title="No reports yet" description="Generated reports appear here with their file sizes and SHA-256 hashes." /></Card>
          ) : reports.data.map((r) => <ReportCard key={r.id} cid={cid} r={r} casePath={cs?.path} fresh={r.id === lastReport} />)}
        </div>
      </div>
    </div>
  );
}

// ======================================================================== generated report card

function ReportCard({ cid, r, casePath, fresh }: { cid: string; r: ReportRecord; casePath?: string | null; fresh: boolean }) {
  const s = r.settings || {};
  const nFolders = Array.isArray(s.folders) ? s.folders.length : null;
  return (
    <Card className={cx('fx-repcard', fresh && 'is-fresh')} padding="sm" as="article"
      title={r.title}
      eyebrow={<span className="fx-repcard__eyebrow">{r.code ?? `#${r.id}`}{r.status && r.status !== 'ready' && <Badge size="sm" tone={r.status === 'running' ? 'info' : 'warn'}>{r.status}</Badge>}{fresh && <Badge size="sm" tone="success">New</Badge>}</span>}
      subtitle={<>{fmtDate(r.created_at, { seconds: false })}{r.created_by ? ` · ${r.created_by}` : ''}{nFolders != null ? ` · ${nFolders} chapter${nFolders === 1 ? '' : 's'}` : ''}{typeof s.confidentiality === 'string' ? ` · ${s.confidentiality}` : ''}</>}>
      {(r.files || []).length === 0 ? <div className="ui-small ui-muted">{r.status === 'running' ? 'Being generated…' : 'No files were written.'}</div> : (
        <div className="fx-files">
          {(r.files || []).map((f) => <ReportFileRow key={f.format} cid={cid} rid={r.id} f={f} casePath={casePath} />)}
        </div>
      )}
    </Card>
  );
}

function ReportFileRow({ cid, rid, f, casePath }: { cid: string; rid: number; f: ReportFile; casePath?: string | null }) {
  const notify = useNotify();
  const { status } = useDesktop();
  const desktop = status === 'desktop';
  const url = coreApi.reportFileUrl(cid, rid, f.format);
  const local = casePath ? joinPath(casePath, 'exports', f.file) : null;
  const open = async () => {
    const b = bridge();
    if (b?.open_external) {
      try { if (await b.open_external(url, f.file)) return; } catch { /* fall back */ }
    }
    window.open(`${url}?inline=1`, '_blank', 'noopener');
  };
  const saveAs = async () => {
    const b = bridge();
    if (!b) {
      const a = document.createElement('a'); a.href = url; a.download = f.file; document.body.appendChild(a); a.click(); a.remove();
      return;
    }
    try {
      const dst = await b.save_file(f.file, FMT_FILTER[f.format]);
      if (!dst) return;
      if (!(await b.copy_file(url, dst))) throw new Error('The file could not be copied.');
      notify({ title: 'Report saved', description: dst, tone: 'success', action: { label: 'Show in folder', onClick: () => { b.reveal(dst).catch(() => {}); } } });
    } catch (e) { notify({ title: 'Save failed', description: errMsg(e), tone: 'alert' }); }
  };
  return (
    <div className="fx-file">
      <span className={cx('fx-file__fmt', `is-${f.format}`)}>{FMT_LABEL[f.format] ?? f.format}</span>
      <div className="fx-file__txt">
        <span className="ui-small fx-break">{f.file}</span>
        <span className="fx-file__meta ui-small ui-muted"><span className="ui-tnum">{fmtBytes(f.bytes)}</span><HashValue label="SHA-256" value={f.sha256} n={6} /></span>
      </div>
      <span className="fx-file__acts">
        <IconButton size="sm" variant="soft" label={`Open ${FMT_LABEL[f.format]} report`} icon={<ExternalLink size={15} />} onClick={open} />
        <IconButton size="sm" variant="soft" label={desktop ? 'Save as…' : 'Download'} icon={desktop ? <Save size={15} /> : <Download size={15} />} onClick={saveAs} />
        {desktop && local && <IconButton size="sm" variant="soft" label="Show in folder" icon={<FolderOpen size={15} />} onClick={() => { bridge()?.reveal(local).catch(() => notify({ title: 'Could not open the folder', tone: 'alert' })); }} />}
      </span>
    </div>
  );
}
