// "Exception report…" (Examiner Tools menu, Reports page): summary of every item that was not fully processed and the
// reconciliation of every source file (analyser/features/exceptions.py), with PDF / Excel / CSV exports. Each export
// is written to <case>/exports/ and its SHA-256 recorded in the audit log (report.exceptions).
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { CircleAlert, CircleCheck, FileSpreadsheet, FileText, Sheet } from 'lucide-react';
import { Badge, Button, Dialog, Skeleton, StatNumber } from '../../ui';
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import { bridge } from '../../lib/desktop';
import { fmtBytes, fmtNum } from '../../lib/format';
import { errMsg, useNotify } from './notify';
import './core.css';
import './ReportsPageExceptions.css';

type ExcFormat = 'pdf' | 'xlsx' | 'csv';
interface ClassCount { count: number; bytes: number }
interface ExcCheck { check: string; expected: unknown; actual: unknown; ok: boolean; note: string }
interface ExcContainer { id: number; vpath: string; declared: number | null; found: number; result: string; source: string }
interface ExcEvidence {
  evidence_id: number; label: string; custodian: string; source_files: number; extracted_items: number; exceptions: number;
  top: Record<string, ClassCount>; nested: Record<string, ClassCount>; checks: ExcCheck[]; balanced: boolean;
  derived?: { key: string; label: string; explain: string; count: number; bytes: number }[];
  containers: { checked: number; matched: number; no_count: number; discrepancies: ExcContainer[] };
}
interface ExcReason { key: string; status: string; title: string; explain: string; action: string; count: number; bytes: number }
export interface ExceptionSummary {
  totals: { items: number; source_files: number; source_bytes: number; extracted_items: number; exceptions: number;
    exception_bytes: number; container_discrepancies: number; failed_checks: number };
  balanced: boolean; reconciliation_balanced: boolean; evidence: ExcEvidence[]; by_reason: ExcReason[];
  by_custodian: { custodian: string; count: number; bytes: number }[]; excluded_note: string;
}
interface ExcFile { name: string; path: string; url: string; sha256: string; bytes: number }

const c = (cid: string) => `${API_BASE}/cases/${encodeURIComponent(cid)}`;
async function call<T>(method: string, url: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const r = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try { const j = await r.json(); if (j?.detail) msg = String(j.detail); } catch { /* not json */ }
    throw new ApiError(r.status, msg);
  }
  return (await r.json()) as T;
}
export const exceptionsApi = {
  summary: (cid: string) => call<ExceptionSummary>('GET', `${c(cid)}/exceptions/summary`),
  report: (cid: string, format: ExcFormat) => call<ExcFile>('POST', `${c(cid)}/exceptions/report`, { format }),
};

const FILTER: Record<ExcFormat, string> = { pdf: 'PDF document (*.pdf)', xlsx: 'Excel workbook (*.xlsx)', csv: 'CSV file (*.csv)' };
const NOT_PROCESSED = ['encrypted', 'corrupt', 'limit', 'unsupported', 'error', 'pending', 'excluded', 'other'];
const sumOf = (e: ExcEvidence, keys: string[]) => keys.reduce((a, k) => a + (e.top[k]?.count || 0) + (e.nested[k]?.count || 0), 0);

export function ExceptionReportDialog({ cid, open, onClose }: { cid: string; open: boolean; onClose: () => void }) {
  const notify = useNotify();
  const q = useQuery({ queryKey: ['case', cid, 'exceptions-summary'], queryFn: () => exceptionsApi.summary(cid), enabled: open });
  const [busy, setBusy] = useState<ExcFormat | null>(null);
  const s = q.data;

  const save = async (fmt: ExcFormat) => {
    setBusy(fmt);
    try {
      const f = await exceptionsApi.report(cid, fmt);
      const b = bridge();
      if (b) {
        const dst = await b.save_file(f.name, FILTER[fmt]);
        if (!dst) return;
        if (!(await b.copy_file(f.path, dst))) throw new Error(`The file could not be copied. A copy is in the case folder: ${f.path}`);
        notify({ title: 'Exception report saved', description: `${dst} · SHA-256 ${f.sha256.slice(0, 16)}…`, tone: 'success',
          action: { label: 'Show in folder', onClick: () => { b.reveal(dst).catch(() => {}); } } });
      } else {
        const a = document.createElement('a');
        a.href = `${c(cid)}/exports/${encodeURIComponent(f.name)}`;
        a.download = f.name;
        document.body.appendChild(a); a.click(); a.remove();
        notify({ title: 'Exception report downloaded', description: `${f.name} · SHA-256 ${f.sha256.slice(0, 16)}…`, tone: 'success' });
      }
    } catch (e) {
      notify({ title: 'Exception report failed', description: errMsg(e), tone: 'alert' });
    } finally { setBusy(null); }
  };

  return (
    <Dialog open={open} onClose={onClose} size="lg" title="Processing exception report"
      description="Every item that was not fully processed, and a reconciliation showing that every source file is accounted for. Exports are saved with their SHA-256 in the audit log."
      footer={<>
        <Button variant="ghost" onClick={onClose}>Close</Button>
        <Button variant="secondary" leadingIcon={<Sheet size={15} />} loading={busy === 'csv'} disabled={!s || !!busy} onClick={() => save('csv')}>CSV</Button>
        <Button variant="secondary" leadingIcon={<FileSpreadsheet size={15} />} loading={busy === 'xlsx'} disabled={!s || !!busy} onClick={() => save('xlsx')}>Excel</Button>
        <Button variant="primary" leadingIcon={<FileText size={15} />} loading={busy === 'pdf'} disabled={!s || !!busy} onClick={() => save('pdf')}>PDF report</Button>
      </>}>
      {q.isLoading ? <Skeleton lines={6} /> : q.error ? (
        <div className="fx-exc__note is-alert"><CircleAlert size={16} /><span>{errMsg(q.error)}</span></div>
      ) : s ? (
        <div className="fx-exc" data-testid="exception-dialog">
          <div className="fx-exc__stats">
            <StatNumber size="m" value={fmtNum(s.totals.source_files)} label="Source files" labelPosition="below" />
            <StatNumber size="m" value={fmtNum(s.totals.extracted_items)} label="Extracted items" labelPosition="below" />
            <StatNumber size="m" value={fmtNum(s.totals.exceptions)} label={`Exceptions · ${fmtBytes(s.totals.exception_bytes)}`} labelPosition="below" />
            <StatNumber size="m" value={fmtNum(s.totals.failed_checks)} label="Checks that differ" labelPosition="below" />
          </div>
          <div className={`fx-exc__note ${s.reconciliation_balanced ? 'is-ok' : 'is-alert'}`}>
            {s.reconciliation_balanced ? <CircleCheck size={16} /> : <CircleAlert size={16} />}
            <span>{s.reconciliation_balanced
              ? `All ${fmtNum(s.totals.source_files)} source files and ${fmtNum(s.totals.extracted_items)} extracted items are accounted for; every independent check agrees.`
              : `${fmtNum(s.totals.failed_checks)} reconciliation check(s) differ — see the evidence rows below and the PDF report.`}
            {s.totals.container_discrepancies > 0 && ` ${fmtNum(s.totals.container_discrepancies)} container(s) hold fewer or more members than their own index declares.`}</span>
          </div>

          <div className="fx-exc__h ui-micro">Reconciliation by evidence source</div>
          <table className="fx-exc__table">
            <thead><tr><th>Evidence</th><th className="num">Source files</th><th className="num">Extracted</th><th className="num">Complete</th><th className="num">With exceptions</th><th className="num">Not processed</th><th>Result</th></tr></thead>
            <tbody>
              {s.evidence.map((e) => {
                const bad = e.checks.filter((x) => !x.ok);
                return (
                  <tr key={e.evidence_id}>
                    <td><span className="fx-exc__ev">#{e.evidence_id} {e.label}</span>{e.custodian && <span className="ui-small ui-muted"> · {e.custodian}</span>}</td>
                    <td className="num">{fmtNum(e.source_files)}</td>
                    <td className="num">{fmtNum(e.extracted_items)}</td>
                    <td className="num">{fmtNum(sumOf(e, ['ok']))}</td>
                    <td className="num">{fmtNum(sumOf(e, ['exceptions']))}</td>
                    <td className="num">{fmtNum(sumOf(e, NOT_PROCESSED))}</td>
                    <td className="fx-exc__res" title={bad.map((x) => `${x.check}: expected ${String(x.expected)}, actual ${String(x.actual)}`).join('\n') || undefined}>
                      <span>{bad.length ? <Badge tone="alert" variant="soft" size="sm">{bad.length} check{bad.length === 1 ? '' : 's'} differ</Badge>
                        : <Badge tone="success" variant="soft" size="sm">Balanced</Badge>}
                      {e.containers.discrepancies.length > 0 && <Badge tone="warn" variant="soft" size="sm">{e.containers.discrepancies.length} container{e.containers.discrepancies.length === 1 ? '' : 's'}</Badge>}</span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {s.evidence.some((e) => e.derived?.length) && (
            <div className="ui-small ui-muted">
              Derived items (disk images: not files of the live file system, reconciled on their own lines, not counted as source files):{' '}
              {s.evidence.flatMap((e) => (e.derived || []).map((d) => ({ e, d }))).map(({ e, d }, i) => (
                <span key={`${e.evidence_id}-${d.key}`} title={d.explain}>{i > 0 ? '; ' : ''}#{e.evidence_id} {d.label}: {fmtNum(d.count)} · {fmtBytes(d.bytes)}</span>
              ))}
            </div>
          )}

          <div className="fx-exc__h ui-micro">Exceptions by reason</div>
          {s.by_reason.length === 0 ? <div className="ui-small ui-muted">No exceptions are recorded.</div> : (
            <ul className="fx-exc__reasons">
              {s.by_reason.map((g) => (
                <li key={g.key} title={g.explain}>
                  <span className="fx-exc__rtitle">{g.title}</span>
                  <span className="ui-tnum">{fmtNum(g.count)}<span className="ui-muted ui-small">{g.bytes ? ` · ${fmtBytes(g.bytes)}` : ''}</span></span>
                  <span className="ui-small ui-muted fx-exc__ract">{g.action}</span>
                </li>
              ))}
            </ul>
          )}
          <div className="ui-small ui-muted">{s.excluded_note}</div>
        </div>
      ) : null}
    </Dialog>
  );
}
