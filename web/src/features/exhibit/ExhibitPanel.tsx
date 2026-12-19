// Exhibit details: technical details of one evidence source (device identity, image, volume layout, processing),
// built by the server from data the case already holds (analyser/features/exhibit.py). Every block names its
// source; "not recorded" is shown for values the case does not hold. Export: PDF / Word / HTML, audited.
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, ClipboardList, FileCode, FileText, FileType } from 'lucide-react';
import { Button, Dialog, Skeleton, cx } from '../../ui';
import { bridge } from '../../lib/desktop';
import { errMsg, useNotify } from '../core/notify';
import { exhibitApi, exhibitKey, type Exhibit, type ExhibitFormat, type ExPart } from './api';
import './exhibit.css';

const NR = 'not recorded';
const FILTER: Record<ExhibitFormat, string> = { pdf: 'PDF document (*.pdf)', docx: 'Word document (*.docx)', html: 'HTML document (*.html)' };

function Val({ v, mono }: { v: string | null; mono?: boolean }) {
  if (v == null) return <span className="exh-nr">{NR}</span>;
  return <span className={cx(mono && 'ui-mono exh-break')}>{v}</span>;
}

function Part({ p }: { p: ExPart }) {
  if (p.type === 'note') return <div className={cx('exh-note', p.tone === 'warn' && 'is-warn')}>{p.text}</div>;
  return (
    <div className="exh-part">
      {p.title && <div className="exh-part__title">{p.title}</div>}
      {p.type === 'kv' ? (
        <dl className="exh-kv">
          {p.rows.map((r, i) => <div key={i} className="exh-kv__row"><dt>{r.k}</dt><dd><Val v={r.v} mono={r.mono} /></dd></div>)}
        </dl>
      ) : (
        <div className="exh-tablewrap">
          <table className="exh-table">
            <thead><tr>{p.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
            <tbody>
              {p.rows.length === 0
                ? <tr><td colSpan={p.columns.length} className="exh-nr">{p.empty || 'None recorded.'}</td></tr>
                : p.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}><Val v={c} mono={(p.mono || []).includes(j)} /></td>)}</tr>)}
            </tbody>
          </table>
        </div>
      )}
      <div className="exh-source">Source: {p.source}</div>
    </div>
  );
}

/** The exhibit sections (read-only). */
export function ExhibitView({ ex }: { ex: Exhibit }) {
  return (
    <div className="exh" data-testid="exhibit-view">
      {ex.sections.map((s) => (
        <section key={s.key} className="exh-sec">
          <h4 className="exh-sec__title ui-micro">{s.title}</h4>
          {s.parts.map((p, i) => <Part key={i} p={p} />)}
        </section>
      ))}
    </div>
  );
}

function useExport(cid: string) {
  const notify = useNotify();
  const [busy, setBusy] = useState<ExhibitFormat | null>(null);
  const run = async (fmt: ExhibitFormat, evidenceId: number | null) => {
    setBusy(fmt);
    try {
      const b = bridge();
      if (b) {
        const f = await exhibitApi.exportFile(cid, fmt, evidenceId);
        const dst = await b.save_file(f.name, FILTER[fmt]);
        if (!dst) return;
        if (!(await b.copy_file(f.path, dst))) throw new Error(`The file could not be copied. A copy is in the case folder: ${f.path}`);
        notify({ title: 'Technical details saved', description: `${dst} · SHA-256 ${f.sha256.slice(0, 16)}…`, tone: 'success',
          action: { label: 'Show in folder', onClick: () => { b.reveal(dst).catch(() => {}); } } });
      } else {
        const a = document.createElement('a');
        a.href = exhibitApi.downloadUrl(cid, fmt, evidenceId);
        a.style.display = 'none';
        document.body.appendChild(a); a.click(); a.remove();
        notify({ title: 'Technical details downloaded', description: 'The SHA-256 of the file is recorded in the audit log.', tone: 'success' });
      }
    } catch (e) {
      notify({ title: 'Export failed', description: errMsg(e), tone: 'alert' });
    } finally { setBusy(null); }
  };
  return { busy, run };
}

export function ExhibitExportButtons({ cid, evidenceId, size = 'md' }: { cid: string; evidenceId: number | null; size?: 'sm' | 'md' }) {
  const { busy, run } = useExport(cid);
  return (
    <span className="exh-actions">
      <Button size={size} variant="secondary" leadingIcon={<FileCode size={14} />} loading={busy === 'html'} disabled={!!busy} onClick={() => run('html', evidenceId)}>HTML</Button>
      <Button size={size} variant="secondary" leadingIcon={<FileType size={14} />} loading={busy === 'docx'} disabled={!!busy} onClick={() => run('docx', evidenceId)}>Word</Button>
      <Button size={size} variant="primary" leadingIcon={<FileText size={14} />} loading={busy === 'pdf'} disabled={!!busy} onClick={() => run('pdf', evidenceId)}>PDF</Button>
    </span>
  );
}

function useExhibit(cid: string, evidenceId: number | null, enabled: boolean) {
  return useQuery({ queryKey: exhibitKey(cid, evidenceId ?? -1), queryFn: () => exhibitApi.one(cid, evidenceId!),
    enabled: enabled && evidenceId != null && !!cid, staleTime: 60_000, retry: false, meta: { silent: true } });
}

/** "Technical details…" dialog (Examiner Evidence page). `evidence` lists the sources to choose from. */
export function ExhibitDialog({ cid, open, onClose, evidence, initial }: {
  cid: string; open: boolean; onClose: () => void; evidence: { id: number; label: string }[]; initial?: number | null;
}) {
  const [cur, setSel] = useState<number | null>(initial ?? evidence[0]?.id ?? null);
  const first = evidence[0]?.id ?? null;
  useEffect(() => { if (open) setSel(initial ?? first); }, [open, initial, first]);
  const q = useExhibit(cid, cur, open);
  return (
    <Dialog open={open} onClose={onClose} size="lg" title="Technical details of the exhibit"
      description="Device identity, image, volume layout and processing summary, from the data the case holds. Every block names its source; nothing is estimated."
      footer={<>
        <Button variant="ghost" onClick={onClose}>Close</Button>
        <ExhibitExportButtons cid={cid} evidenceId={cur} />
      </>}>
      {evidence.length > 1 && (
        <label className="exh-pick ui-small">Evidence{' '}
          <select value={cur ?? ''} onChange={(e) => setSel(Number(e.target.value))} aria-label="Evidence source">
            {evidence.map((e) => <option key={e.id} value={e.id}>#{e.id} {e.label}</option>)}
          </select>
        </label>
      )}
      {q.isLoading ? <Skeleton lines={8} /> : q.error ? <div className="exh-note is-warn">{errMsg(q.error)}</div>
        : q.data ? <ExhibitView ex={q.data} /> : null}
    </Dialog>
  );
}

/** Collapsible "Exhibit details" panel (Processor Evidence & activity tab). Loads on first open. */
export function ExhibitDisclosure({ cid, evidenceId }: { cid: string; evidenceId: number }) {
  const [open, setOpen] = useState(false);
  const q = useExhibit(cid, evidenceId, open);
  return (
    <div className="exh-disclosure">
      <div className="exh-disclosure__head">
        <Button size="sm" variant="ghost" leadingIcon={open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          onClick={(e) => { e.stopPropagation(); setOpen((o) => !o); }} aria-expanded={open}>
          <ClipboardList size={14} aria-hidden="true" /> Exhibit details
        </Button>
        {open && <ExhibitExportButtons cid={cid} evidenceId={evidenceId} size="sm" />}
      </div>
      {open && (q.isLoading ? <Skeleton lines={6} /> : q.error ? <div className="exh-note is-warn">{errMsg(q.error)}</div>
        : q.data ? <ExhibitView ex={q.data} /> : null)}
    </div>
  );
}
