// Getting files out of the case: native Save dialogs on the desktop, ordinary downloads in a browser.
import { api } from '../api/client';
import { bridge, joinPath } from '../lib/desktop';
import { fmtBytes } from '../lib/format';
import { toast, type ToastAction } from '../components/ui';

function download(url: string, name?: string) {
  const a = document.createElement('a');
  a.href = url;
  if (name) a.download = name;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

const showActions = (dst: string): ToastAction[] => {
  const b = bridge();
  return b ? [{ label: 'Show in folder', onClick: () => { b.reveal(dst).catch(() => toast('error', 'Could not open Explorer')); } }] : [];
};

const fail = (what: string) => (e: unknown) => toast('error', `${what} failed`, (e as Error)?.message || String(e));

/** "Save native as…" — native Save dialog + server-side write (audited), or a browser download. */
export async function saveNativeAs(cid: string, item: { id: number; name: string }): Promise<void> {
  const b = bridge();
  if (!b) { download(api.contentUrl(cid, item.id, true), item.name); return; }
  try {
    const dst = await b.save_file(item.name || `item-${item.id}`);
    if (!dst) return;
    const r = await api.saveNative(cid, item.id, dst);
    toast('success', `Saved ${item.name}`, `${dst} · ${fmtBytes(r.bytes)}${r.verified ? ' · SHA-256 verified' : ''}`, showActions(dst));
  } catch (e) { fail('Save')(e); }
}

/** Save a finished export package (`<case>/exports/<name>`) to a location of the examiner's choice. */
export async function saveExportFile(cid: string, casePath: string | null | undefined, name: string): Promise<void> {
  const b = bridge();
  if (!b || !casePath) { download(api.exportUrl(cid, name), name); return; }
  try {
    const dst = await b.save_file(name, 'ZIP archive (*.zip)');
    if (!dst) return;
    const ok = await b.copy_file(joinPath(casePath, 'exports', name), dst);
    if (!ok) throw new Error('The file could not be copied.');
    toast('success', 'Export saved', dst, showActions(dst));
  } catch (e) { fail('Save export')(e); }
}

/** Generate the HTML case report: Save dialog on the desktop, new tab in a browser. */
export async function saveReport(cid: string, opts: { tag_id?: number; title?: string }, defaultName: string): Promise<void> {
  const b = bridge();
  try {
    if (b) {
      const dst = await b.save_file(defaultName, 'HTML document (*.html)');
      if (!dst) return;
      const r = await api.saveReport(cid, { dst, ...opts });
      toast('success', 'Report saved', `${r.path} · ${fmtBytes(r.bytes)}`, showActions(r.path));
      return;
    }
    const html = await api.report(cid, opts);
    const blob = new Blob([typeof html === 'string' ? html : JSON.stringify(html)], { type: 'text/html' });
    const url = URL.createObjectURL(blob);
    const w = window.open(url, '_blank');
    if (!w) download(url, defaultName);
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  } catch (e) { fail('Report')(e); }
}

export function reportFileName(caseName: string | undefined, suffix = 'report'): string {
  const d = new Date();
  const stamp = `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, '0')}${String(d.getDate()).padStart(2, '0')}`;
  return `${(caseName || 'case').replace(/[^\w.-]+/g, '_')}_${suffix}_${stamp}.html`;
}
