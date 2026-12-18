// Item context menu entries for enabled action plugins (right-click items › Plugin actions).
import { useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Puzzle } from 'lucide-react';
import type { MenuItem } from '../../components/Menu';
import { toast } from '../../components/ui';
import { plgApi } from './api';

/** Returns (itemIds) => menu entries; empty when no action plugin is enabled for the case. */
export function usePluginActionMenu(cid: string) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const { data } = useQuery({
    queryKey: ['case', cid, 'plugins', 'actions'], queryFn: ({ signal }) => plgApi.actions(cid, signal),
    enabled: !!cid, staleTime: 60_000, retry: false, meta: { silent: true },
  });
  return useCallback((ids: number[]): MenuItem[] => {
    if (!data?.length || !ids.length) return [];
    return [{
      label: 'Plugin actions', icon: <Puzzle size={14} />,
      submenu: data.map<MenuItem>((a) => ({
        label: ids.length > 1 ? `${a.label} (${ids.length} items)` : a.label,
        hint: `${a.name} ${a.version} — examiner-installed plugin`,
        onClick: async () => {
          try {
            const r = await plgApi.action(cid, a.key, ids);
            qc.invalidateQueries({ queryKey: ['case', cid] });
            const ok = r.status === 'ok';
            toast(ok ? 'success' : 'error', ok ? `${a.label}: done` : `${a.label}: ${r.status}`,
              r.message || r.errors_sample?.[0]?.error || undefined,
              [{ label: 'Run log', onClick: () => nav(`/cases/${encodeURIComponent(cid)}/plugins?plugin=${encodeURIComponent(a.key)}`) }]);
          } catch (e) { toast('error', `${a.label} failed`, (e as Error).message); }
        },
      })),
    }];
  }, [data, cid, nav, qc]);
}
