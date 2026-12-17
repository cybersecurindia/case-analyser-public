import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ScrollText } from 'lucide-react';
import { api } from '../api/client';
import { fmtDate } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { Empty, Pager, SkeletonRows } from '../components/ui';

export default function Audit() {
  const cid = useCaseId();
  const [page, setPage] = useState(1);
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'audit', page), queryFn: () => api.audit(cid, page), placeholderData: (p) => p });
  const [pageSize, setPageSize] = useState(50);
  useEffect(() => { if (page === 1 && data?.items.length && data.total > data.items.length) setPageSize(data.items.length); }, [page, data]);
  return (
    <div className="page">
      <div className="page-h"><h1>Audit log</h1><span className="sub">Every examiner action on this case — append-only.</span></div>
      <div className="card" style={{ overflow: 'hidden' }}>
        {isLoading ? <SkeletonRows n={14} /> : !data?.items.length ? <Empty icon={<ScrollText size={22} />} title="No audit entries" /> : (
          <table className="tbl">
            <thead><tr><th style={{ width: 200 }}>When (UTC)</th><th style={{ width: 140 }}>Examiner</th><th style={{ width: 160 }}>Action</th><th style={{ width: 160 }}>Target</th><th>Detail</th></tr></thead>
            <tbody>{data.items.map((a) => (
              <tr key={a.id}>
                <td className="mono small">{fmtDate(a.at, { zone: false })}</td>
                <td>{a.actor || <span className="faint">system</span>}</td>
                <td><span className={`badge ${a.action.includes('export') ? 'warn' : a.action.includes('ingest') ? 'good' : ''}`}>{a.action}</span></td>
                <td className="mono small">{a.target || '—'}</td>
                <td className="mono small muted ellipsis" style={{ maxWidth: 520 }}>{a.detail == null ? '' : typeof a.detail === 'string' ? a.detail : JSON.stringify(a.detail)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>
      {data && <Pager page={page} pageSize={pageSize} total={data.total} onPage={setPage} />}
    </div>
  );
}
