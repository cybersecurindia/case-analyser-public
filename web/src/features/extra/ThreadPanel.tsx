// Detail-pane tab for an e-mail: its thread as a reply tree (GET /items/{id}/thread, docs/FEATURES_B1.md §5).
import { useMemo, useRef, type KeyboardEvent } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { CircleAlert, Copy, Mail, Paperclip } from 'lucide-react';
import { Avatar, AvatarStack, Badge, EmptyState, Skeleton, SkeletonGroup, Tooltip, cx } from '../../ui';
import { ApiError } from '../../api/client';
import { qk } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { xapi, type ThreadMessage } from './api';
import { fmtDate, fmtDayShort, fmtTime, tzSuffix, useTz } from './shared';

interface Node {
  msg: ThreadMessage;
  copies: ThreadMessage[];
  children: Node[];
  depth: number;
}
interface Flat { node: Node; guides: boolean[]; last: boolean }

const list = (v: string[] | string | null | undefined): string[] => (Array.isArray(v) ? v : v ? [v] : []);
/** "Name <addr>" → "Name"; bare address kept. */
const personName = (s: string) => s.replace(/\s*<[^>]+>\s*$/, '').replace(/^"|"$/g, '').trim() || s;

function buildTree(items: ThreadMessage[]): Node[] {
  const nodes = new Map<number, Node>();
  const ext = items as Array<ThreadMessage & { is_duplicate?: boolean; dup_of?: number | null }>;
  for (const m of ext) if (!(m.is_duplicate && m.dup_of != null)) nodes.set(m.item_id, { msg: m, copies: [], children: [], depth: 0 });
  for (const m of ext) {
    if (m.is_duplicate && m.dup_of != null) {
      const orig = nodes.get(m.dup_of);
      if (orig) orig.copies.push(m);
      else nodes.set(m.item_id, { msg: m, copies: [], children: [], depth: 0 });
    }
  }
  const roots: Node[] = [];
  for (const n of nodes.values()) {
    const p = n.msg.in_reply_to_item != null ? nodes.get(n.msg.in_reply_to_item) : undefined;
    if (p && p !== n) p.children.push(n);
    else roots.push(n);
  }
  const setDepth = (n: Node, d: number) => { n.depth = d; n.children.forEach((c) => setDepth(c, d + 1)); };
  roots.forEach((r) => setDepth(r, 0));
  return roots;
}

function flatten(roots: Node[]): Flat[] {
  const out: Flat[] = [];
  const walk = (ns: Node[], guides: boolean[]) => {
    ns.forEach((n, i) => {
      const last = i === ns.length - 1;
      out.push({ node: n, guides, last });
      walk(n.children, [...guides, !last]);
    });
  };
  walk(roots, []);
  return out;
}

export function ThreadPanel({ caseId, itemId }: { caseId: string; itemId: number }) {
  useTz();
  const nav = useNavigate();
  const loc = useLocation();
  const [sp, setSp] = useSearchParams();
  const treeRef = useRef<HTMLDivElement>(null);
  const q = useQuery({
    queryKey: qk.sub(caseId, 'x-item-thread', itemId),
    queryFn: () => xapi.itemThread(caseId, itemId),
    retry: false,
    meta: { silent: true },
  });
  const flat = useMemo(() => (q.data ? flatten(buildTree(q.data.items)) : []), [q.data]);

  const select = (id: number) => {
    if (id === itemId) return;
    if (/\/analyse\/?$/.test(loc.pathname)) {
      const next = new URLSearchParams(sp);
      next.set('item', String(id));
      setSp(next);
    } else nav(analyseHref(caseId, { item: id }));
  };

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const nodes = Array.from(treeRef.current?.querySelectorAll<HTMLElement>('[role="treeitem"]') ?? []);
    const i = nodes.indexOf(document.activeElement as HTMLElement);
    let t = -1;
    if (e.key === 'ArrowDown') t = Math.min(nodes.length - 1, i + 1);
    else if (e.key === 'ArrowUp') t = Math.max(0, i - 1);
    else if (e.key === 'Home') t = 0;
    else if (e.key === 'End') t = nodes.length - 1;
    else return;
    e.preventDefault();
    nodes[t]?.focus();
  };

  if (q.isLoading) {
    return (
      <SkeletonGroup label="Loading thread" className="xa-thread">
        {[0, 1, 2, 1].map((d, i) => <div key={i} style={{ paddingLeft: d * 22 }}><Skeleton variant="rect" height={74} /></div>)}
      </SkeletonGroup>
    );
  }
  if (q.isError || !q.data) {
    const notThread = q.error instanceof ApiError && q.error.status === 404;
    return (
      <EmptyState
        size="sm"
        icon={<Mail size={20} />}
        title={notThread ? 'Not part of a thread' : 'Thread could not be loaded'}
        description={notThread ? 'This item is not an e-mail, or no other message of its conversation is in the case.' : (q.error as Error)?.message}
      />
    );
  }
  const t = q.data;
  const inclusive = flat.filter((f) => f.node.msg.is_inclusive).length;
  const total = (t as { message_count?: number }).message_count ?? t.items.length;
  const currentInTree = flat.some((f) => f.node.msg.item_id === itemId || f.node.copies.some((c) => c.item_id === itemId));

  return (
    <div className="xa-thread">
      <header className="xa-thread__head">
        <div className="xa-thread__subject">{t.subject || '(no subject)'}</div>
        <div className="xa-thread__meta ui-small">
          <span>{total} {total === 1 ? 'message' : 'messages'}</span>
          {flat.length !== t.items.length && <span>{flat.length} unique · {t.items.length - flat.length} mailbox {t.items.length - flat.length === 1 ? 'copy' : 'copies'}</span>}
          <Tooltip content="Inclusive messages are the leaves of the reply tree: no later message in the thread replies to them, so together they contain the whole conversation.">
            <span tabIndex={0} className="xa-hint"><Badge tone="success" variant="soft" size="sm">{inclusive} inclusive</Badge></span>
          </Tooltip>
          <AvatarStack people={t.participants.map((p) => ({ name: personName(p) }))} max={4} size="xs" label="Participants" />
        </div>
      </header>
      <div ref={treeRef} className="xa-tree" role="tree" aria-label={`Thread: ${t.subject || 'no subject'}`} onKeyDown={onKey}>
        {flat.map(({ node, guides, last }) => {
          const m = node.msg;
          const isCurrent = m.item_id === itemId || node.copies.some((c) => c.item_id === itemId);
          const to = list(m.to), cc = list(m.cc);
          const from = m.from_name || m.from || 'Unknown sender';
          const ext = m as ThreadMessage & { parent_missing?: boolean; reply_basis?: string | null };
          return (
            <div
              key={m.item_id}
              role="treeitem"
              aria-level={node.depth + 1}
              aria-selected={isCurrent}
              aria-current={isCurrent ? 'true' : undefined}
              aria-label={`${from}, ${fmtDate(m.sent_at)}${m.is_inclusive ? ', inclusive' : ''}`}
              tabIndex={isCurrent || (!currentInTree && m === flat[0].node.msg) ? 0 : -1}
              className={cx('xa-tnode', isCurrent && 'is-current')}
              onClick={() => select(m.item_id)}
              onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(m.item_id); } }}
            >
              <div className="xa-tnode__guides" aria-hidden="true">
                {guides.map((g, i) => <span key={i} className={cx('xa-guide', g && 'is-line')} />)}
                {node.depth > 0 && <span className={cx('xa-guide', 'is-elbow', !last && 'is-tee')} />}
              </div>
              <div className="xa-tnode__card">
                <div className="xa-tnode__line1">
                  <Avatar name={from} size="xs" />
                  <span className="xa-tnode__from ui-ellipsis">{from}</span>
                  {m.is_inclusive && <Badge tone="success" variant="soft" size="sm">Inclusive</Badge>}
                  <time className="xa-tnode__time ui-tnum" dateTime={m.sent_at || undefined} title={fmtDate(m.sent_at)}>{fmtDayShort(m.sent_at)} {fmtTime(m.sent_at)}</time>
                </div>
                <div className="xa-tnode__to ui-small ui-ellipsis" title={[...to.map((x) => `To: ${x}`), ...cc.map((x) => `Cc: ${x}`)].join('\n')}>
                  to {to.length ? to.join(', ') : '—'}{cc.length ? ` · cc ${cc.join(', ')}` : ''}
                </div>
                {m.snippet && <div className="xa-tnode__snippet ui-small">{m.snippet}</div>}
                {(m.attachment_count > 0 || node.copies.length > 0 || ext.parent_missing) && (
                  <div className="xa-tnode__chips">
                    {m.attachment_count > 0 && <span className="xa-attchip"><Paperclip size={12} aria-hidden="true" />{m.attachment_count} {m.attachment_count === 1 ? 'attachment' : 'attachments'}</span>}
                    {ext.parent_missing && <span className="xa-attchip is-warn" title="The message this replies to is not in the case; attached to the nearest available ancestor."><CircleAlert size={12} aria-hidden="true" />Parent not in case</span>}
                    {[m, ...node.copies].length > 1 && [m, ...node.copies].map((c) => (
                      <button
                        key={c.item_id}
                        type="button"
                        className={cx('xa-copychip', c.item_id === itemId && 'is-current')}
                        title={`Item #${c.item_id}${c.name ? ` · ${c.name}` : ''}`}
                        onClick={(e) => { e.stopPropagation(); select(c.item_id); }}
                      >
                        <Copy size={11} aria-hidden="true" />{c.custodian ? `${c.custodian} · #${c.item_id}` : `#${c.item_id}`}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>
      <p className="xa-footnote">Reply tree from In-Reply-To / References headers. Copies of one message found in several mailboxes are shown on one node (click a copy to open it). Times in {tzSuffix()}.</p>
    </div>
  );
}
