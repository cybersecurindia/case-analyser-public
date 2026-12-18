// Saving a finished file from `<case>/exports/`: native Save dialog + copy on the desktop, download in a browser.
import { bridge, joinPath } from '../../lib/desktop';
import { fmtBytes } from '../../lib/format';
import { toast } from '../../components/ui';
import { exportsApi } from './api';

const FILTERS: Record<string, string> = {
  xlsx: 'Excel workbook (*.xlsx)', zip: 'ZIP archive (*.zip)', docx: 'Word document (*.docx)', pdf: 'PDF document (*.pdf)', png: 'PNG image (*.png)',
};

function download(url: string, name: string) {
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** Save `<case>/exports/<name>` where the examiner chooses (desktop) or download it (browser). */
export async function saveCaseExport(cid: string, casePath: string | null | undefined, name: string, sha256?: string, bytes?: number): Promise<void> {
  const b = bridge();
  const ext = name.split('.').pop()?.toLowerCase() || '';
  if (!b || !casePath) { download(exportsApi.fileUrl(cid, name), name); return; }
  try {
    const dst = await b.save_file(name, FILTERS[ext]);
    if (!dst) return;
    const ok = await b.copy_file(joinPath(casePath, 'exports', name), dst);
    if (!ok) throw new Error('The file could not be copied.');
    toast('success', 'Saved', `${dst}${bytes ? ` · ${fmtBytes(bytes)}` : ''}${sha256 ? ` · SHA-256 ${sha256.slice(0, 16)}…` : ''}`,
      [{ label: 'Show in folder', onClick: () => { b.reveal(dst).catch(() => toast('error', 'Could not open Explorer')); } }]);
  } catch (e) { toast('error', 'Save failed', (e as Error)?.message || String(e)); }
}
