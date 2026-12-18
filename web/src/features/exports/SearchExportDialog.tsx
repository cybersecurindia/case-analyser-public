// "Export to Excel…" for search results / checked items: pick columns and the time zone of date cells.
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Mail } from 'lucide-react';
import { Checkbox, Dialog, PillSelect } from '../../ui';
import type { SearchRequest } from '../../api/types';
import { fmtNum } from '../../lib/format';
import { useCaseTz } from '../../lib/format';
import { useLocalStorage } from '../../lib/hooks';
import { exportsApi } from './api';
import { ExportJobButton } from './ExportJob';
import './exports.css';

export interface ExportSelection { search?: SearchRequest; item_ids?: number[]; tag_id?: number }

const stripPaging = (s?: SearchRequest): SearchRequest | undefined => (s ? { q: s.q, filters: s.filters, include_dirs: s.include_dirs, ...(s as { fuzzy?: boolean }).fuzzy ? { fuzzy: true } : {} } as SearchRequest : undefined);

export function SearchExportDialog({ open, onClose, cid, selection, count, what = 'results' }: {
  open: boolean; onClose: () => void; cid: string; selection: ExportSelection; count: number; what?: string;
}) {
  const cols = useQuery({ queryKey: ['case', cid, 'xlsx-columns'], queryFn: () => exportsApi.xlsxColumns(cid), enabled: open, staleTime: Infinity });
  const [saved, setSaved] = useLocalStorage<string[] | null>('ca.xlsx.columns', null);
  const [picked, setPicked] = useState<string[]>([]);
  const caseTz = useCaseTz();
  const [zone, setZone] = useState<string>('case');
  useEffect(() => {
    if (cols.data && !picked.length) setPicked(saved ?? cols.data.columns.filter((c) => c.default).map((c) => c.key));
  }, [cols.data, saved, picked.length]);
  const params = { ...(selection.search ? { search: stripPaging(selection.search) } : {}), ...(selection.item_ids ? { item_ids: selection.item_ids } : {}), ...(selection.tag_id != null ? { tag_id: selection.tag_id } : {}) };
  const tz = zone === 'utc' ? 'UTC' : caseTz;
  const toggle = (k: string) => setPicked((p) => (p.includes(k) ? p.filter((x) => x !== k) : [...p, k]));
  const all = cols.data?.columns ?? [];
  const order = (ks: string[]) => all.map((c) => c.key).filter((k) => ks.includes(k));
  return (
    <Dialog open={open} onClose={onClose} size="lg" title={`Export ${fmtNum(count)} ${what} to Excel`}
      description="Every matching item is exported (not only the rows on screen). The workbook gets a “Source & integrity” sheet with the query, the time zone of the date cells, row counts and the audit-chain head; the file’s SHA-256 is written to the audit log."
      footer={<>
        <ExportJobButton cid={cid} label="E-mails as MBOX + EML" icon={<Mail size={14} />} variant="ghost"
          title="E-mails in the selection as an MBOX per custodian + one EML per message (Outlook / Thunderbird import). Not PST — see README in the ZIP."
          start={() => exportsApi.mail(cid, params)} />
        <ExportJobButton cid={cid} variant="primary" label={`Export ${fmtNum(count)} rows`} disabled={!picked.length}
          start={() => { setSaved(order(picked)); return exportsApi.xlsx(cid, { kind: 'search', params, columns: order(picked), timezone: tz }); }} />
      </>}>
      <div className="xe-dialog">
        <div className="xe-row">
          <span className="ui-micro">Dates in</span>
          <PillSelect label="Time zone of date cells" size="sm" value={zone} onChange={setZone}
            options={[{ value: 'case', label: `Case time zone (${caseTz})` }, { value: 'utc', label: 'UTC' }]} />
          <span className="xe-faint">Excel cells hold no zone — the zone is written into every date column header.</span>
        </div>
        <div className="xe-row xe-row--between">
          <span className="ui-micro">Columns ({picked.length})</span>
          <span className="xe-links">
            <button type="button" className="xe-link" onClick={() => setPicked(all.filter((c) => c.default).map((c) => c.key))}>Defaults</button>
            <button type="button" className="xe-link" onClick={() => setPicked(all.map((c) => c.key))}>All</button>
          </span>
        </div>
        <div className="xe-cols" role="group" aria-label="Columns">
          {all.map((c) => <Checkbox key={c.key} checked={picked.includes(c.key)} onChange={() => toggle(c.key)} label={c.label} />)}
        </div>
      </div>
    </Dialog>
  );
}
