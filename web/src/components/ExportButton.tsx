import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Download, FileOutput, LoaderCircle } from 'lucide-react';
import { api } from '../api/client';
import type { ExportRequest } from '../api/types';
import { useCaseId, useTrackJob } from '../lib/hooks';
import { fmtBytes, pct } from '../lib/format';
import { useToast } from './ui';

/** Starts an export job and turns into a download link once the job finishes. */
export default function ExportButton({ request, label = 'Export', disabled }: { request: () => ExportRequest; label?: string; disabled?: boolean }) {
  const cid = useCaseId();
  const toast = useToast();
  const [jobId, setJobId] = useState<number | null>(null);
  const m = useMutation({
    mutationFn: () => api.exportItems(cid, request()),
    onSuccess: (r) => { setJobId(r.job_id); toast('info', 'Export started', 'Natives, items.csv, manifest and report are being packaged.'); },
  });
  const { data: job } = useTrackJob(jobId);
  const file = job?.status === 'done' ? (job.result?.file as string | undefined) : undefined;
  if (file) {
    return (
      <a className="btn sm primary" href={api.exportUrl(cid, file.split(/[\\/]/).pop()!)} onClick={() => setTimeout(() => setJobId(null), 500)}
        title={`${job?.result?.count ?? ''} items · ${fmtBytes(job?.result?.bytes as number)}`}>
        <Download size={13} /> Download {file.split(/[\\/]/).pop()}
      </a>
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
