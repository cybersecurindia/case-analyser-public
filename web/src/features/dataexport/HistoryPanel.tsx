// Past data exports of this case (GET /data-export/history): title, mode, destination, counts, manifest SHA-256,
// examiner and time. A running or interrupted export can be re-opened to watch progress / resume.
import { useQuery } from '@tanstack/react-query';
import { Copy, FolderOpen, History } from 'lucide-react';
import { Badge, Card, EmptyState, IconButton, Skeleton, SkeletonGroup } from '../../ui';
import { qk } from '../../lib/hooks';
import { bridge, useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { copyText } from '../../lib/clipboard';
import { toast } from '../../components/ui';
import { dxApi, MODE_LABEL, type DxMode } from './api';

const tone = (st: string) => (st === 'done' ? 'success' : st === 'failed' ? 'alert' : st === 'cancelled' ? 'warn' : 'info') as 'success' | 'alert' | 'warn' | 'info';

export function HistoryPanel({ cid, onOpen, activeId }: { cid: string; onOpen: (jobId: number | string) => void; activeId: number | string | null }) {
  const { api: desk } = useDesktop();
  const h = useQuery({ queryKey: qk.sub(cid, 'dx-history'), queryFn: () => dxApi.history(cid), retry: false, refetchInterval: (q) => (q.state.data?.some((x) => x.status === 'running' || x.status === 'queued') ? 3000 : false) });
  return (
    <Card className="dx-history" title={<span className="dx-h"><History size={16} aria-hidden /> History</span>} padding="sm">
      {h.isLoading ? <SkeletonGroup><Skeleton height={56} /><Skeleton height={56} /></SkeletonGroup>
        : h.isError ? <p className="dx-faint">History is not available: {(h.error as Error).message}</p>
          : !h.data?.length ? <EmptyState size="sm" icon={<History />} title="No exports yet" description="Finished, cancelled and failed exports of this case are listed here." />
            : (
              <ul className="dx-hist" aria-label="Past exports">
                {h.data.map((x) => {
                  const jid = x.job_id ?? x.id;
                  return (
                    <li key={String(x.id)} className={`dx-hist__row${String(activeId) === String(jid) ? ' is-on' : ''}`}>
                      <button type="button" className="dx-hist__main" onClick={() => onOpen(jid)} aria-label={`Show export ${x.title}`}>
                        <span className="dx-hist__title">{x.title}</span>
                        <span className="dx-hist__meta">
                          <Badge size="sm" tone={tone(x.status)} variant="soft">{x.status}</Badge>
                          <span>{MODE_LABEL[x.mode as DxMode] ?? x.mode}</span>
                        </span>
                        <span className="dx-faint ui-tnum">{fmtNum(x.files)} files{x.bytes ? ` · ${fmtBytes(x.bytes)}` : ''} · {fmtDate(x.at)}{x.by ? ` · ${x.by}` : ''}</span>
                        <span className="dx-faint ui-mono dx-hist__dest" title={x.dest}>{x.dest}</span>
                      </button>
                      <span className="dx-hist__acts">
                        {x.manifest_sha256 && <IconButton size="sm" variant="ghost" icon={<Copy size={14} />} label={`Copy manifest SHA-256 of ${x.title}`} onClick={async () => { if (await copyText(x.manifest_sha256!)) toast('info', 'Manifest SHA-256 copied', x.manifest_sha256!); }} />}
                        {desk && x.dest && <IconButton size="sm" variant="ghost" icon={<FolderOpen size={14} />} label={`Open folder of ${x.title}`} onClick={() => { bridge()?.reveal(x.dest).catch(() => toast('error', 'Could not open the folder')); }} />}
                      </span>
                    </li>
                  );
                })}
              </ul>
            )}
    </Card>
  );
}
