// "Export data…" button for list screens: opens the wizard with a preset scope (search results, checked items, …).
import { useNavigate } from 'react-router-dom';
import { FolderDown } from 'lucide-react';
import { Button } from '../../ui';
import type { SearchRequest } from '../../api/types';
import { dataExportHref, searchScope, type DxScope } from './api';

export function DataExportButton({ cid, scope, search, label, text = 'Export data…', variant = 'ghost', title }: {
  cid: string; scope?: DxScope; search?: SearchRequest; label?: string; text?: string; variant?: 'primary' | 'secondary' | 'ghost'; title?: string;
}) {
  const nav = useNavigate();
  const sc = scope ?? (search ? searchScope(search) : undefined);
  return (
    <Button size="sm" variant={variant} leadingIcon={<FolderDown size={14} />} data-testid="dx-open"
      title={title ?? 'Copy the files out of the case: original folders, by category, deleted or carved only — with a manifest'}
      onClick={() => nav(dataExportHref(cid, sc, label))}>{text}</Button>
  );
}

/** Human label of an Analyse search for the wizard ("Search “invoice” · 2 filters"). */
export function searchLabel(q: string | undefined, nFilters: number): string {
  const parts = [q?.trim() ? `Search “${q.trim().slice(0, 60)}”` : 'All items'];
  if (nFilters) parts.push(`${nFilters} filter${nFilters === 1 ? '' : 's'}`);
  return parts.join(' · ');
}
