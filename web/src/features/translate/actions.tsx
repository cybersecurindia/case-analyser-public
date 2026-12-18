// "Translate" actions usable from other screens (Conversations view, search results, item context menus).
import { useQuery } from '@tanstack/react-query';
import { Languages } from 'lucide-react';
import { Button } from '../../ui';
import type { MenuItem } from '../../ui';
import type { SearchRequest } from '../../api/types';
import { qk } from '../../lib/hooks';
import { DISCLAIMER, trapi } from './api';
import { useTranslateJob, useTranslationCapabilities } from './TranslationPanel';

/** Translations of a whole conversation, keyed by artifact id (for "translation under each bubble"). */
export function useConversationTranslations(caseId: string, convKey: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: qk.sub(caseId, 'tr-conv', convKey),
    queryFn: () => trapi.conversation(caseId, convKey!),
    enabled: !!convKey && enabled,
    meta: { silent: true },
  });
}

/** Button: translate a whole chat conversation (job with progress / cancel). */
export function TranslateConversationButton({ caseId, convKey }: { caseId: string; convKey: string }) {
  const cap = useTranslationCapabilities();
  const tj = useTranslateJob(caseId);
  if (!cap.data?.available) return null;
  return (
    <Button size="sm" variant="secondary" leadingIcon={<Languages size={14} />} loading={tj.running}
      onClick={() => (tj.running ? tj.cancel() : tj.start({ conversation_key: convKey }))}
      title={`${DISCLAIMER}. Translate every message of this chat offline.`}>
      {tj.running ? `Translating ${tj.job?.done ?? 0}/${tj.job?.total ?? '…'}` : 'Translate chat'}
    </Button>
  );
}

/** Button: translate the items of the current search results. */
export function TranslateResultsButton({ caseId, search, total }: { caseId: string; search: SearchRequest; total: number }) {
  const cap = useTranslationCapabilities();
  const tj = useTranslateJob(caseId);
  if (!cap.data?.available || !total) return null;
  return (
    <Button size="sm" variant="ghost" leadingIcon={<Languages size={14} />} loading={tj.running}
      onClick={() => tj.start({ search })} title={`${DISCLAIMER}. Translate the ${total} result(s) offline.`}>
      Translate results
    </Button>
  );
}

/** Context-menu entry "Translate" for item menus (pass to useItemMenu({ extra })). */
export function translateMenuItem(caseId: string, itemIds: number[], onStarted?: (jobId: number) => void): MenuItem {
  return {
    id: 'translate', label: itemIds.length > 1 ? `Translate ${itemIds.length} items` : 'Translate',
    icon: <Languages size={15} />,
    onSelect: () => { trapi.run(caseId, { item_ids: itemIds }).then((r) => onStarted?.(r.job_id)).catch(() => undefined); },
  };
}

/** Menu icon for the detail pane's "Translate (machine)" action. */
export function TranslateTabIcon() {
  return <Languages size={15} />;
}
