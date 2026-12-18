// Generic "start a background export job → progress → Save/Download" button used by every export in this bundle.
import { useState, type ReactNode } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Download, FileSpreadsheet, RotateCcw, Save } from 'lucide-react';
import { Button } from '../../ui';
import { useCaseDetail, useTrackJob } from '../../lib/hooks';
import { useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtNum, pct } from '../../lib/format';
import { toast } from '../../components/ui';
import type { ExportResult } from './api';
import { saveCaseExport } from './save';

export interface ExportJobButtonProps {
  cid: string;
  start: () => Promise<{ job_id: number }>;
  label?: ReactNode;
  icon?: ReactNode;
  variant?: 'primary' | 'secondary' | 'ghost';
  size?: 'sm' | 'md';
  disabled?: boolean;
  title?: string;
  startedMessage?: string;
  /** Called once the job finished (e.g. close a dialog). */
  onDone?: (r: ExportResult) => void;
}

/** Hook form: start(), job state, result, reset — for dialogs that render their own controls. */
export function useExportJob(cid: string, start: () => Promise<{ job_id: number }>) {
  const [jobId, setJobId] = useState<number | null>(null);
  const m = useMutation({ mutationFn: start, onSuccess: (r) => setJobId(r.job_id), onError: (e) => toast('error', 'Export failed to start', (e as Error).message) });
  const { data: job } = useTrackJob(jobId);
  const result = job?.status === 'done' ? (job.result as unknown as ExportResult) : null;
  const running = m.isPending || (!!jobId && (!job || job.status === 'queued' || job.status === 'running'));
  const failed = !!jobId && !!job && (job.status === 'failed' || job.status === 'cancelled');
  void cid;
  return { run: () => { setJobId(null); m.mutate(); }, job, result, running, failed, reset: () => setJobId(null), progress: job && job.total ? pct(job.done, job.total) : null };
}

export function ExportJobButton({ cid, start, label = 'Excel', icon, variant = 'secondary', size = 'sm', disabled, title, onDone }: ExportJobButtonProps) {
  const { api: desk } = useDesktop();
  const cs = useCaseDetail(cid).data;
  const j = useExportJob(cid, start);
  if (j.result) {
    const r = j.result;
    return (
      <Button size={size} variant="primary" leadingIcon={desk ? <Save size={14} /> : <Download size={14} />}
        title={`${r.file} · ${fmtBytes(r.bytes)}${r.rows != null ? ` · ${fmtNum(r.rows)} rows` : ''} · SHA-256 ${r.sha256}`}
        onClick={() => { saveCaseExport(cid, cs?.path, r.file, r.sha256, r.bytes).then(() => { j.reset(); onDone?.(r); }); }}>
        {desk ? 'Save' : 'Download'} <span className="xe-fname">{r.file}</span>
      </Button>
    );
  }
  if (j.running) {
    return <Button size={size} variant="secondary" loading>{j.job?.done ? `${fmtNum(j.job.done)} rows…` : j.progress != null ? `${Math.round(j.progress)}%` : 'Exporting…'}</Button>;
  }
  if (j.failed) {
    return <Button size={size} variant="danger" leadingIcon={<RotateCcw size={14} />} title={j.job?.message || ''} onClick={j.run}>Export failed — retry</Button>;
  }
  return <Button size={size} variant={variant} leadingIcon={icon ?? <FileSpreadsheet size={14} />} disabled={disabled} title={title} onClick={j.run}>{label}</Button>;
}
