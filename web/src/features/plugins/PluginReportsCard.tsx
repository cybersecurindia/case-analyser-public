// Reports page panel: enabled report plugins of this case -> generate their section as PDF / Word / HTML.
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Puzzle } from 'lucide-react';
import { Button, Card, PillSelect } from '../../ui';
import { saveCaseExport } from '../exports/save';
import { useNotify } from '../extra/shared';
import { plgApi, PluginError } from './api';

export function PluginReportsCard({ cid, casePath }: { cid: string; casePath?: string | null }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const notify = useNotify();
  const list = useQuery({ queryKey: ['case', cid, 'plugins'], queryFn: ({ signal }) => plgApi.list(cid, signal), retry: false, meta: { silent: true } });
  const [fmt, setFmt] = useState<'pdf' | 'docx' | 'html'>('pdf');
  const [busy, setBusy] = useState<string | null>(null);
  const reports = (list.data?.plugins ?? []).filter((p) => p.kind === 'report' && p.runnable);
  if (!list.data || !(list.data.plugins ?? []).some((p) => p.kind === 'report')) return null;
  return (
    <Card title="Plugin report sections" subtitle="Sections produced by examiner-installed report plugins, as separate documents with the plugin's provenance annex."
      action={<PillSelect size="sm" label="Plugin report format" value={fmt} onChange={(v) => setFmt(v as typeof fmt)}
        options={[{ value: 'pdf', label: 'PDF' }, { value: 'docx', label: 'Word' }, { value: 'html', label: 'HTML' }]} />}>
      {!reports.length ? (
        <p className="ui-small ui-muted">Report plugins are installed but none is enabled for this case. <Button size="sm" variant="ghost" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/plugins`)}>Open Plugins</Button></p>
      ) : (
        <ul className="plg-replist">
          {reports.map((p) => (
            <li key={p.key}>
              <Puzzle size={14} aria-hidden="true" />
              <span className="plg-replist__name">{p.name} <span className="ui-small ui-muted">{p.version} · {p.author}</span></span>
              <Button size="sm" variant="secondary" leadingIcon={<Download size={14} />} loading={busy === p.key} onClick={async () => {
                setBusy(p.key);
                try {
                  const r = await plgApi.report(cid, p.key, fmt);
                  qc.invalidateQueries({ queryKey: ['case', cid, 'plugins'] });
                  if (r.file) await saveCaseExport(cid, casePath, r.file.name, r.file.sha256, r.file.bytes);
                } catch (e) {
                  notify('alert', 'Plugin report failed', e instanceof PluginError ? e.message : String(e));
                } finally { setBusy(null); }
              }}>Generate</Button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
