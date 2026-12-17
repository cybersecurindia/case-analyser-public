// Detail-pane content for chat items / chat artifacts: compact chat view around the selected message.
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { MessagesSquare } from 'lucide-react';
import { EmptyState, PillSelect, Skeleton, SkeletonGroup } from '../../ui';
import { qk } from '../../lib/hooks';
import { xapi } from './api';
import { ChatView } from './ChatView';
import { conversationHref, decodeKey } from './Conversations';

export function ConversationPanel({ caseId, itemId, artifactId }: { caseId: string; itemId: number; artifactId?: number }) {
  const nav = useNavigate();
  const byArtifact = useQuery({
    queryKey: qk.sub(caseId, 'x-artifact-conversation', artifactId),
    queryFn: () => xapi.artifactConversation(caseId, artifactId!),
    enabled: artifactId != null,
    retry: false,
    meta: { silent: true },
  });
  const list = useQuery({
    queryKey: qk.sub(caseId, 'x-conversations', 'all'),
    queryFn: () => xapi.conversations(caseId, { page_size: 1000 }),
    meta: { silent: true },
  });
  const forItem = useMemo(() => (list.data?.items ?? []).filter((c) => c.source_item_id === itemId), [list.data, itemId]);
  const [pick, setPick] = useState<string>('');
  useEffect(() => setPick(''), [itemId, artifactId]);

  const key = artifactId != null && byArtifact.data ? decodeKey(byArtifact.data.key) : pick || (forItem[0] ? decodeKey(forItem[0].key) : '');
  const conv = useMemo(() => (list.data?.items ?? []).find((c) => decodeKey(c.key) === key), [list.data, key]);

  if ((artifactId != null && byArtifact.isLoading) || (artifactId == null && list.isLoading)) {
    return (
      <SkeletonGroup label="Loading conversation" className="xa-convpanel xa-convpanel--loading">
        <Skeleton variant="rect" height={40} />
        {[60, 40, 70].map((w, i) => <Skeleton key={i} variant="rect" width={`${w}%`} height={40} style={{ alignSelf: i % 2 ? 'flex-end' : 'flex-start' }} />)}
      </SkeletonGroup>
    );
  }
  if (!key) {
    return (
      <EmptyState
        size="sm"
        icon={<MessagesSquare size={20} />}
        title="No conversation for this item"
        description={artifactId != null && byArtifact.isError ? (byArtifact.error as Error).message : 'No chat messages were parsed from this item.'}
      />
    );
  }
  return (
    <div className="xa-convpanel">
      {artifactId == null && forItem.length > 1 && (
        <div className="xa-convpanel__pick">
          <span className="ui-small ui-muted">{forItem.length} chats in this item</span>
          <PillSelect
            label="Chat"
            size="sm"
            value={key}
            onChange={setPick}
            options={forItem.map((c) => ({ value: decodeKey(c.key), label: `${(c as { display_name?: string }).display_name || c.chat} · ${c.message_count}` }))}
          />
        </div>
      )}
      <ChatView
        cid={caseId}
        convKey={key}
        conv={conv}
        around={artifactId ?? null}
        compact
        onOpenFull={(aid) => nav(conversationHref(caseId, key, aid ?? artifactId ?? null))}
      />
    </div>
  );
}
