// "Export processing report": the server writes the HTML report into <case>/exports/; the desktop app copies it
// to a location chosen in the native Save dialog, a browser downloads it.
import { bridge } from '../lib/desktop';
import { papi, type ExceptionFormat } from './api';

export async function exportProcessingReport(cid: string, notify: (kind: 'success' | 'error' | 'info', title: string, detail?: string) => void) {
  const r = await papi.report(cid);
  const b = bridge();
  if (b) {
    const dst = await b.save_file(r.name, 'HTML report (*.html)');
    if (!dst) return null;
    const ok = await b.copy_file(r.path, dst);
    if (ok) {
      notify('success', 'Processing report saved', dst);
      try { await b.reveal(dst); } catch { /* optional */ }
    } else notify('error', 'Could not save the report', `A copy is in the case folder: ${r.path}`);
    return ok ? dst : null;
  }
  const a = document.createElement('a');
  a.href = papi.exportUrl(cid, r.name);
  a.download = r.name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  notify('success', 'Processing report downloaded', r.name);
  return r.name;
}

/** Open the case in Case Examiner (desktop: launch/forward to the Examiner app; browser: new tab). */
export async function openInExaminer(cid: string, casePath: string) {
  const b = bridge();
  if (b) {
    await b.open_examiner(casePath);
    return;
  }
  window.open(`/examine/?case=${encodeURIComponent(cid)}`, '_blank', 'noopener');
}

const EXC_FILTER: Record<ExceptionFormat, string> = {
  pdf: 'PDF document (*.pdf)', xlsx: 'Excel workbook (*.xlsx)', csv: 'CSV file (*.csv)', html: 'HTML report (*.html)',
};

/** "Exception report": every item not fully processed + the source reconciliation. The server writes the file into
 * <case>/exports/ and audits its SHA-256 (report.exceptions); desktop copies it to a chosen place, a browser downloads. */
export async function exportExceptionReport(cid: string, format: ExceptionFormat,
  notify: (kind: 'success' | 'error' | 'info', title: string, detail?: string) => void) {
  const r = await papi.exceptionReport(cid, format);
  const b = bridge();
  if (b) {
    const dst = await b.save_file(r.name, EXC_FILTER[format]);
    if (!dst) return null;
    const ok = await b.copy_file(r.path, dst);
    if (ok) notify('success', 'Exception report saved', `${dst}\nSHA-256 ${r.sha256}`);
    else notify('error', 'Could not save the exception report', `A copy is in the case folder: ${r.path}`);
    return ok ? dst : null;
  }
  const a = document.createElement('a');
  a.href = papi.exportUrl(cid, r.name);
  a.download = r.name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  notify('success', 'Exception report downloaded', `${r.name} · SHA-256 ${r.sha256.slice(0, 16)}…`);
  return r.name;
}
