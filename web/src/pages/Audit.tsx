import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ScrollText } from 'lucide-react';
import { API_BASE, ApiError, getExaminer } from '../api/client';
import type { AuditEntry, Paged } from '../api/types';
import { fmtDate, fmtNum, tzLabel, useTzMode } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { Avatar, Badge, Card, EmptyState, ListRow, PillSelect, RowList, Skeleton, SkeletonGroup, type StatusTone } from '../ui';
import { Page, PageHead, Pager } from './screenKit';
import './Audit.css';

const PAGE_SIZE = 50;

/** GET /cases/{c}/audit with the server-side `action` prefix filter (api.audit has no filter argument). */
async function fetchAudit(cid: string, page: number, action: string): Promise<Paged<AuditEntry>> {
  const q = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
  if (action) q.set('action', action);
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  let res: Response;
  try { res = await fetch(`${API_BASE}/cases/${encodeURIComponent(cid)}/audit?${q}`, { headers }); } catch { throw new ApiError(0, 'Cannot reach the analyser service. Is it running?'); }
  if (!res.ok) throw new ApiError(res.status, `${res.status} ${res.statusText}`);
  return res.json();
}

/** Action families written by the service (prefix match on the server). */
const FAMILIES: { value: string; label: string }[] = [
  { value: '', label: 'All actions' },
  { value: 'case', label: 'Case' },
  { value: 'evidence', label: 'Evidence' },
  { value: 'ingest', label: 'Ingest' },
  { value: 'search', label: 'Search' },
  { value: 'item', label: 'Item view / export' },
  { value: 'keywords', label: 'Keyword lists' },
  { value: 'tag', label: 'Tags' },
  { value: 'finding', label: 'Findings' },
  { value: 'hashset', label: 'Hash sets' },
  { value: 'automation', label: 'Automation' },
  { value: 'report', label: 'Reports' },
  { value: 'export', label: 'Exports' },
  { value: 'verify', label: 'Verification' },
  { value: 'job', label: 'Jobs' },
];

function actionTone(a: string): StatusTone {
  if (/delete|remove|fail|cancel/.test(a)) return 'alert';
  if (/export|download|save/.test(a)) return 'warn';
  if (/^(ingest|evidence|case)/.test(a)) return 'success';
  if (/^verify/.test(a)) return 'info';
  if (/^(search|item\.view)/.test(a)) return 'neutral';
  return 'lavender';
}

function summary(d: unknown): string {
  if (d == null) return '';
  if (typeof d !== 'object') return String(d);
  return Object.entries(d as Record<string, unknown>)
    .filter(([, v]) => v !== null && v !== '' && typeof v !== 'object')
    .map(([k, v]) => `${k}: ${String(v)}`)
    .join(' · ');
}

export default function Audit() {
  const cid = useCaseId();
  useTzMode();
  const [page, setPage] = useState(1);
  const [action, setAction] = useState('');
  const [open, setOpen] = useState<number | null>(null);
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'audit', page, action), queryFn: () => fetchAudit(cid, page, action), placeholderData: (p) => p });
  const pager = data && data.total > PAGE_SIZE ? <Pager page={page} pageSize={PAGE_SIZE} total={data.total} onPage={(p) => { setPage(p); setOpen(null); }} /> : null;

  return (
    <Page className="aud-page">
      <PageHead title="Audit log" subtitle="Every examiner action on this case — append-only."
        actions={<PillSelect label="Filter by action" options={FAMILIES} value={action} onChange={(v) => { setAction(v); setPage(1); setOpen(null); }} />} />
      <Card title={action ? FAMILIES.find((f) => f.value === action)?.label : 'All actions'}
        subtitle={<span className="ui-tnum">{data ? `${fmtNum(data.total)} entr${data.total === 1 ? 'y' : 'ies'}, newest first · times in ${tzLabel()}` : '…'}</span>}
        action={pager}>
        {isLoading ? <SkeletonGroup><Skeleton lines={12} /></SkeletonGroup> : !data?.items.length ? (
          <EmptyState icon={<ScrollText />} title="No audit entries" description={action ? 'Nothing recorded for this action yet.' : undefined} />
        ) : (
          <>
            <div className="aud-head ui-micro" aria-hidden="true"><span>Examiner</span><span>Action</span><span>Target</span><span>When</span></div>
            <RowList aria-label="Audit entries" className="aud-list">
              {data.items.map((a) => {
                const expanded = open === a.id;
                const sum = summary(a.detail);
                const hasDetail = a.detail != null && (typeof a.detail !== 'object' || Object.keys(a.detail as object).length > 0);
                return (
                  <ListRow key={a.id} dense selected={expanded} className="aud-row" aria-expanded={hasDetail ? expanded : undefined}
                    onClick={() => setOpen(expanded ? null : a.id)}
                    leading={<Avatar name={a.actor || 'System'} size="sm" />}
                    title={<span className="aud-grid">
                      <span className={a.actor ? 'aud-actor' : 'aud-actor is-system'}>{a.actor || 'system'}</span>
                      <span><Badge size="sm" tone={actionTone(a.action)} variant="soft" caps={false} className="aud-action">{a.action}</Badge></span>
                      <span className="ui-mono aud-target" title={a.target || undefined}>{a.target || '—'}</span>
                      <span className="ui-tnum aud-when">{fmtDate(a.at, { zone: false })}</span>
                    </span>}
                    secondary={sum && !expanded ? <span className="ui-mono aud-sum">{sum}</span> : undefined}
                    tertiary={expanded && hasDetail ? (
                      <pre className="aud-detail ui-scroll" onClick={(e) => e.stopPropagation()}>{typeof a.detail === 'string' ? a.detail : JSON.stringify(a.detail, null, 2)}</pre>
                    ) : undefined} />
                );
              })}
            </RowList>
          </>
        )}
        {pager}
      </Card>
    </Page>
  );
}
