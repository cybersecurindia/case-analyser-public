// Recent cases: the desktop shell keeps the real list (bridge.recent_cases / add_recent); in a browser we keep
// a small local list so "Open case" still has something to offer.
import { bridge } from '../lib/desktop';

export interface Recent { path: string; name: string; id?: string; opened_at: string }
const KEY = 'cp.recent.v1';

export function localRecent(): Recent[] {
  try { return (JSON.parse(localStorage.getItem(KEY) || '[]') as Recent[]).filter((r) => r && r.path); } catch { return []; }
}

export function rememberRecent(r: { path: string; name: string; id?: string }) {
  const list = [{ ...r, opened_at: new Date().toISOString() }, ...localRecent().filter((x) => x.path !== r.path)].slice(0, 12);
  try { localStorage.setItem(KEY, JSON.stringify(list)); } catch { /* ignore */ }
  void bridge()?.add_recent(r.path)?.catch?.(() => undefined);
}

export async function recentCases(): Promise<Recent[]> {
  const b = bridge();
  if (b) {
    try { return (await b.recent_cases()).map((r) => ({ ...r })); } catch { /* fall back */ }
  }
  return localRecent();
}
