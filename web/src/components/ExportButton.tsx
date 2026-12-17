import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Download, FileOutput, RotateCcw, Save } from 'lucide-react';
import { api } from '../api/client';
import type { ExportRequest } from '../api/types';
import { qk, useCaseId, useTrackJob } from '../lib/hooks';
import { useDesktop } from '../lib/desktop';
import { fmtBytes, pct } from '../lib/format';
import { saveExportFile } from '../lib/files';
import { Button } from '../ui';
import { useToast } from './ui';

/** Starts an export job; once finished offers Save… (desktop, native dialog) or Download (browser). */
export default function ExportButton({ request, label = 'Export', disabled, variant = 'secondary' }: {
  request: () => ExportRequest; label?: string; disabled?: boolean; variant?: 'secondary' | 'ghost' | 'primary';
}) {
  const cid = useCaseId();
  const toast = useToast();
  const { api: desk } = useDesktop();
  const { data: cs } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid) });
  const [jobId, setJobId] = useState<number | null>(null);
  const m = useMutation({
    mutationFn: () => api.exportItems(cid, request()),
    onSuccess: (r) => { setJobId(r.job_id); toast('info', 'Export started', 'Natives, items.csv, manifest and report are being packaged.'); },
  });
  const { data: job } = useTrackJob(jobId);
  const file = job?.status === 'done' ? (job.result?.file as string | undefined) : undefined;
  if (file) {
    const name = file.split(/[\\/]/).pop()!;
    return (
      <Button size="sm" variant="primary" leadingIcon={desk ? <Save size={14} /> : <Download size={14} />}
        title={`${job?.result?.count ?? ''} items · ${fmtBytes(job?.result?.bytes as number)}`}
        onClick={() => { saveExportFile(cid, cs?.path, name).then(() => setJobId(null)); }}>
        {desk ? 'Save' : 'Download'} <span className="ax-export-name">{name}</span>
      </Button>
    );
  }
  if (jobId && job && (job.status === 'running' || job.status === 'queued')) {
    return <Button size="sm" variant="secondary" loading>Exporting {job.total ? `${Math.round(pct(job.done, job.total))}%` : '…'}</Button>;
  }
  if (jobId && job && job.status !== 'done') {
    return <Button size="sm" variant="danger" leadingIcon={<RotateCcw size={14} />} onClick={() => { setJobId(null); m.mutate(); }} title={job.message || ''}>Export {job.status} — retry</Button>;
  }
  return <Button size="sm" variant={variant} leadingIcon={<FileOutput size={14} />} disabled={disabled} loading={m.isPending} onClick={() => m.mutate()}>{label}</Button>;
}
