import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Download, FileOutput, LoaderCircle, Save } from 'lucide-react';
import { api } from '../api/client';
import type { ExportRequest } from '../api/types';
import { qk, useCaseId, useTrackJob } from '../lib/hooks';
import { useDesktop } from '../lib/desktop';
import { fmtBytes, pct } from '../lib/format';
import { saveExportFile } from '../lib/files';
import { useToast } from './ui';

/** Starts an export job; once finished offers Save… (desktop, native dialog) or Download (browser). */
export default function ExportButton({ request, label = 'Export', disabled }: { request: () => ExportRequest; label?: string; disabled?: boolean }) {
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
      <button className="btn sm primary" title={`${job?.result?.count ?? ''} items · ${fmtBytes(job?.result?.bytes as number)}`}
        onClick={() => { saveExportFile(cid, cs?.path, name).then(() => setJobId(null)); }}>
        {desk ? <Save size={13} /> : <Download size={13} />} {desk ? 'Save' : 'Download'} {name}
      </button>
    );
  }
  if (jobId && job && (job.status === 'running' || job.status === 'queued')) {
    return <button className="btn sm" disabled><LoaderCircle size={13} className="spin" /> Exporting {job.total ? `${Math.round(pct(job.done, job.total))}%` : '…'}</button>;
  }
  if (jobId && job && job.status !== 'done') {
    return <button className="btn sm danger" onClick={() => { setJobId(null); m.mutate(); }} title={job.message || ''}>Export {job.status} — retry</button>;
  }
  return <button className="btn sm" disabled={disabled || m.isPending} onClick={() => m.mutate()}><FileOutput size={13} /> {label}</button>;
}
