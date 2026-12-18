// Small App Finder entry points used elsewhere: the Overview card (only when NEW candidates exist) and the
// DetailPane note on a SQLite item ("N possible app tables detected"). Both are silent when the backend has no
// app-finder endpoint or nothing was detected.
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ArrowRight, FlaskConical } from 'lucide-react';
import { Button, Card } from '../../ui';
import { fmtNum } from '../../lib/format';
import { afApi, afKey, useAppFinderNew } from './api';
import './appfinder.css';

export function AppFinderOverviewCard({ cid }: { cid: string }) {
  const nav = useNavigate();
  const n = useAppFinderNew(cid).data ?? 0;
  if (!n) return null;
  return (
    <Card padding="md" className="af-ovcard" data-testid="af-overview-card">
      <div className="af-ovcard__head"><FlaskConical size={16} aria-hidden /><span className="ui-micro">Possible app data</span></div>
      <p className="af-ovcard__text"><b className="ui-tnum">{fmtNum(n)}</b> {n === 1 ? 'table' : 'tables'} in unrecognised databases look like app records (chats, calls, locations…). Heuristic — review before relying on them.</p>
      <Button size="sm" variant="secondary" trailingIcon={<ArrowRight size={13} />} onClick={() => nav(`/cases/${encodeURIComponent(cid)}/app-finder`)}>Review</Button>
    </Card>
  );
}

const SQLITE_EXT = new Set(['db', 'sqlite', 'sqlite3', 'db3', 'sqlitedb', 'storedata', 'sql']);
export function looksSqlite(d: { ext?: string | null; mime?: string | null; category?: string | null; name?: string | null; meta?: unknown }): boolean {
  const ext = String(d.ext || '').toLowerCase();
  const mime = String(d.mime || '').toLowerCase();
  return SQLITE_EXT.has(ext) || mime.includes('sqlite') || String(d.category || '') === 'Database';
}

export function AppFinderItemNote({ cid, itemId, enabled }: { cid: string; itemId: number; enabled: boolean }) {
  const nav = useNavigate();
  const { data } = useQuery({
    queryKey: afKey(cid, 'item', itemId),
    queryFn: () => afApi.list(cid, { item_id: itemId, page_size: 1 }),
    enabled, retry: false, staleTime: 60_000, meta: { silent: true },
  });
  const n = data?.total ?? 0;
  if (!enabled || !n) return null;
  return (
    <button type="button" className="af-itemnote" data-testid="af-item-note" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/app-finder?status=all&item=${itemId}`)}
      title="Heuristic — tables that look like app records in a database no built-in parser recognised">
      <FlaskConical size={13} aria-hidden /> {fmtNum(n)} possible app {n === 1 ? 'table' : 'tables'} detected <ArrowRight size={12} aria-hidden />
    </button>
  );
}
