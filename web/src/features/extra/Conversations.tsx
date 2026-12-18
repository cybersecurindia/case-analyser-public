// Route /cases/:caseId/conversations[/:key][?around=<artifactId>] — chat conversations list + phone-style chat view.
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { MessagesSquare } from 'lucide-react';
import { AvatarStack, Card, EmptyState, ListRow, PillSelect, RowList, SearchField, Skeleton, SkeletonGroup } from '../../ui';
import { qk, useCaseId, useDebounced } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { xapi, type Conversation } from './api';
import { ChatView } from './ChatView';
import { PageHeader, PlatformIcon, fmtRange, platformInfo, useTz } from './shared';
import { XlsxButton } from '../exports';
import { RecordTagFilter } from '../artifacttags';
import { Tag as TagIcon } from 'lucide-react';

/** Conversation keys arrive percent-encoded from the server ("421%3ADoc"); the app works with the decoded form. */
export function decodeKey(k: string | undefined | null): string {
  if (!k) return '';
  let s = k;
  for (let i = 0; i < 2 && /%[0-9a-f]{2}/i.test(s); i++) {
    try { s = decodeURIComponent(s); } catch { break; }
  }
  return s;
}
export const conversationHref = (cid: string, key: string, around?: number | null) =>
  `/cases/${encodeURIComponent(cid)}/conversations/${encodeURIComponent(decodeKey(key))}${around ? `?around=${around}` : ''}`;

export function ConversationsPage() {
  useTz();
  const cid = useCaseId();
  const nav = useNavigate();
  const params = useParams();
  const [sp] = useSearchParams();
  const key = decodeKey(params.key);
  const around = Number(sp.get('around')) || null;
  const [q, setQ] = useState('');
  const dq = useDebounced(q.trim(), 250);
  const [custodian, setCustodian] = useState('');
  const [platform, setPlatform] = useState('');
  const [tagged, setTagged] = useState('');   // artifact tags: '' | 'any' | tag id (features/artifacttags)

  const list = useQuery({
    queryKey: qk.sub(cid, 'x-conversations', dq, custodian, tagged),
    queryFn: ({ signal }) => xapi.conversations(cid, { q: dq || undefined, custodian: custodian || undefined, tag: tagged || undefined, page_size: 500 }, signal),
    placeholderData: (prev) => prev,
  });
  const all = useMemo(() => list.data?.items ?? [], [list.data]);
  const platforms = useMemo(() => [...new Set(all.map((c) => platformInfo(c.platform).label))].sort(), [all]);
  const items = useMemo(() => (platform ? all.filter((c) => platformInfo(c.platform).label === platform) : all), [all, platform]);
  const custodians = useQuery({
    queryKey: qk.sub(cid, 'x-conversations', 'custodians'),
    queryFn: () => xapi.conversations(cid, { page_size: 1000 }),
    select: (d) => [...new Set(d.items.map((c) => c.custodian).filter((x): x is string => !!x))].sort(),
  });
  const totalMsgs = useMemo(() => all.reduce((n, c) => n + c.message_count, 0), [all]);

  // ?around=<artifact> without a key → resolve the message's conversation
  useEffect(() => {
    if (key || !around) return;
    let live = true;
    xapi.artifactConversation(cid, around)
      .then((r) => { if (live && r?.key) nav(conversationHref(cid, r.key, around), { replace: true }); })
      .catch(() => {});
    return () => { live = false; };
  }, [cid, key, around, nav]);

  // no selection → open the first conversation
  useEffect(() => {
    if (!key && !around && items.length) nav(conversationHref(cid, items[0].key), { replace: true });
  }, [key, around, items, cid, nav]);

  const current: Conversation | undefined = useMemo(() => all.find((c) => decodeKey(c.key) === key), [all, key]);
  const [known, setKnown] = useState<Conversation | undefined>(undefined);
  useEffect(() => { if (current) setKnown(current); }, [current]);
  const conv = current ?? (known && decodeKey(known.key) === key ? known : undefined);

  return (
    <div className="xa-page xa-page--fill">
      <PageHeader
        title="Conversations"
        subtitle={list.data ? `${fmtNum(totalMsgs)} chat messages in ${fmtNum(list.data.total)} ${list.data.total === 1 ? 'conversation' : 'conversations'}${dq ? ` matching “${dq}”` : ''} · parsed from chat exports and phone databases` : 'Chat messages grouped by source and chat'}
        actions={<>
          {conv && <XlsxButton cid={cid} kind="conversations" variant="ghost" label="This chat to Excel" params={{ keys: [conv.key] }} title="Every message of this conversation to Excel (time, sender, direction, text, attachments, artifact ID, locator)" />}
          <XlsxButton cid={cid} kind="conversations" variant="secondary" label={dq || custodian || platform || tagged ? `Excel (${fmtNum(items.length)} shown)` : 'Excel — all chats'} disabled={!items.length}
            params={dq || custodian || platform || tagged ? { keys: items.map((c) => c.key) } : {}} title="One sheet per conversation plus an index sheet with participants, counts and source SHA-256" />
        </>}
      />
      <div className="xa-conv">
        <Card padding="none" className="xa-conv__list" aria-label="Conversation list">
          <div className="xa-conv__tools">
            <SearchField value={q} onChange={setQ} placeholder="Search chats, people or messages" label="Search conversations" size="sm" />
            <div className="xa-conv__filters">
              <PillSelect
                label="Custodian"
                size="sm"
                value={custodian}
                onChange={setCustodian}
                options={[{ value: '', label: 'All custodians' }, ...(custodians.data ?? []).map((c) => ({ value: c, label: c }))]}
              />
              <RecordTagFilter cid={cid} value={tagged} onChange={setTagged} types={['chat.message']} label="Tagged messages" allLabel="Tags: all chats" />
              {platforms.length > 1 && (
                <PillSelect
                  label="App"
                  size="sm"
                  value={platform}
                  onChange={setPlatform}
                  options={[{ value: '', label: 'All apps' }, ...platforms.map((p) => ({ value: p, label: p }))]}
                />
              )}
            </div>
          </div>
          <div className="xa-conv__rows ui-scroll">
            {list.isLoading ? (
              <SkeletonGroup label="Loading conversations">
                {Array.from({ length: 6 }, (_, i) => <div key={i} className="xa-skelrow"><Skeleton variant="circle" width={40} height={40} /><Skeleton lines={2} /></div>)}
              </SkeletonGroup>
            ) : list.isError ? (
              <EmptyState size="sm" icon={<MessagesSquare size={20} />} title="Could not load conversations" description={(list.error as Error).message} />
            ) : !items.length ? (
              <EmptyState size="sm" icon={<MessagesSquare size={20} />} title={dq || custodian || platform || tagged ? 'No conversations match' : 'No chat conversations'} description={dq || custodian || platform || tagged ? 'Try a different search or filter.' : 'Chat messages are parsed from WhatsApp/Telegram exports and phone databases.'} />
            ) : (
              <RowList aria-label="Conversations">
                {items.map((c) => {
                  const name = (c as Conversation & { display_name?: string }).display_name || c.chat;
                  return (
                    <ListRow
                      key={c.key}
                      dense
                      selected={decodeKey(c.key) === key}
                      leading={<PlatformIcon platform={c.platform} size={38} />}
                      title={name}
                      metrics={[
                        ...(c.tagged ? [<span key="t" className="xa-conv__tagged" title={`${c.tagged} tagged ${c.tagged === 1 ? 'message' : 'messages'}`}><TagIcon size={11} aria-hidden="true" />{fmtNum(c.tagged)}</span>] : []),
                        <span key="n" title={`${c.message_count} messages`}>{fmtNum(c.message_count)}</span>]}
                      secondary={<span className="ui-ellipsis">{platformInfo(c.platform).label} · {fmtRange(c.first_ts, c.last_ts)}</span>}
                      tertiary={
                        <span className="xa-conv__people">
                          <AvatarStack people={c.participants.map((n) => ({ name: n }))} max={3} size="xs" label="Participants" />
                          <span className="ui-ellipsis">{c.participants.join(', ')}</span>
                        </span>
                      }
                      onClick={() => nav(conversationHref(cid, c.key))}
                    />
                  );
                })}
              </RowList>
            )}
          </div>
        </Card>

        <Card padding="none" className="xa-conv__chat">
          {key ? (
            <ChatView cid={cid} convKey={key} conv={conv} around={around} />
          ) : (
            <EmptyState icon={<MessagesSquare size={22} />} title={around ? 'Opening conversation…' : 'Select a conversation'} description="Messages appear here as a phone-style chat." />
          )}
        </Card>
      </div>
    </div>
  );
}
