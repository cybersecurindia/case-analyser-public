// Export / statistics entry points added to Analyse (result bar menu + checked-items bar) and other list screens.
import { useState } from 'react';
import { BarChart3, ChevronDown, FileSpreadsheet, Mail, TextSearch } from 'lucide-react';
import { Button, Menu } from '../../ui';
import type { SearchFilters, SearchRequest } from '../../api/types';
import { fmtNum } from '../../lib/format';
import { SearchExportDialog, type ExportSelection } from './SearchExportDialog';
import { WordStatsDialog } from './WordStats';
import { useNavigate } from 'react-router-dom';

/** "Export ▾" menu for the Analyse result bar: Excel (all results), MBOX/EML, term statistics, pivot. */
export function AnalyseExportMenu({ cid, search, total, q, filters }: { cid: string; search: SearchRequest; total: number; q: string; filters: SearchFilters }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const [dlg, setDlg] = useState<'xlsx' | 'terms' | null>(null);
  const nav = useNavigate();
  const sel: ExportSelection = { search };
  return (
    <>
      <Button ref={setAnchor} size="sm" variant="ghost" leadingIcon={<FileSpreadsheet size={14} />} trailingIcon={<ChevronDown size={13} />}
        aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)} data-testid="analyse-export-menu">Excel &amp; stats</Button>
      <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} placement="bottom-end" aria-label="Export and statistics"
        items={[
          { id: 'xlsx', label: `Excel — all ${fmtNum(total)} results…`, icon: <FileSpreadsheet size={14} />, description: 'Choose columns: hashes, paths, dates, custodian, tags, coding, keyword hits', onSelect: () => setDlg('xlsx') },
          { id: 'terms', label: 'Term statistics / word cloud…', icon: <TextSearch size={14} />, description: 'Top words and phrases in these results', onSelect: () => setDlg('terms') },
          { id: 'pivot', label: 'Pivot these results…', icon: <BarChart3 size={14} />, description: 'Dashboards: counts by custodian, month, domain…', onSelect: () => nav(`/cases/${encodeURIComponent(cid)}/dashboards?scope=${encodeURIComponent(JSON.stringify({ q, filters }))}`) },
        ]} />
      <SearchExportDialog open={dlg === 'xlsx'} onClose={() => setDlg(null)} cid={cid} selection={sel} count={total} />
      <WordStatsDialog open={dlg === 'terms'} onClose={() => setDlg(null)} cid={cid} request={{ search: { q: search.q, filters: search.filters } }} baseQ={q} baseFilters={filters}
        title={`Term statistics — ${fmtNum(total)} results`} />
    </>
  );
}

/** Buttons for the checked-items bar: Excel / MBOX+EML (dialog) and term statistics of the checked items. */
export function CheckedExportTools({ cid, ids }: { cid: string; ids: number[] }) {
  const [dlg, setDlg] = useState<'xlsx' | 'terms' | null>(null);
  return (
    <>
      <Button size="sm" variant="secondary" leadingIcon={<FileSpreadsheet size={14} />} onClick={() => setDlg('xlsx')} title="Excel or MBOX + EML of the checked items">Excel / mail</Button>
      <Button size="sm" variant="ghost" leadingIcon={<TextSearch size={14} />} onClick={() => setDlg('terms')}>Terms</Button>
      <SearchExportDialog open={dlg === 'xlsx'} onClose={() => setDlg(null)} cid={cid} selection={{ item_ids: ids }} count={ids.length} what="checked items" />
      <WordStatsDialog open={dlg === 'terms'} onClose={() => setDlg(null)} cid={cid} request={{ item_ids: ids }} title={`Term statistics — ${fmtNum(ids.length)} checked items`} />
    </>
  );
}

export { Mail as MailIcon };
