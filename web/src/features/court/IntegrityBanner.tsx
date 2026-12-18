// Case-wide banner shown while a case carries an integrity flag (broken audit hash chain, CAS / manifest mismatch).
// The flag is set by the backend (analyser/core/audit_chain.py, features/court.py) and is never cleared automatically.
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ShieldAlert } from 'lucide-react';
import { qk } from '../../lib/hooks';
import { courtApi } from './api';
import './court.css';

export function IntegrityBanner({ cid, link = false }: { cid?: string; link?: boolean }) {
  const nav = useNavigate();
  const q = useQuery({
    queryKey: qk.sub(cid ?? '', 'court', 'status'),
    queryFn: () => courtApi.status(cid!),
    enabled: !!cid,
    refetchInterval: 60_000,
    retry: false,
    meta: { silent: true },
  });
  const flags = Object.entries(q.data?.flags ?? {});
  if (!cid || !flags.length) return null;
  return (
    <div className="ct-banner" role="alert">
      <ShieldAlert size={18} />
      <div className="ct-banner__txt">
        <b>Case integrity problem detected.</b>{' '}
        {flags.map(([k, f]) => <span key={k}>{f.summary}. </span>)}
        <span className="ui-muted">Recorded in the audit log. Establish what happened before relying on this case.</span>
      </div>
      {link && <button type="button" className="ct-banner__btn" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/court`)}>Details</button>}
    </div>
  );
}
