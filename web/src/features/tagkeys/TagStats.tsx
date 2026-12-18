// Tag statistics: Overview card "Tags" and the page /cases/:caseId/tag-stats (counts per tag incl. families, last
// change and who made it, per custodian / evidence breakdown, review progress for a tag set or saved search).
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ArrowUpRight, Tags as TagsIcon } from 'lucide-react';
import { api } from '../../api/client';
import { fmtNum } from '../../lib/format';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { Button, Card, Chip, EmptyState, IconButton, PillSelect, ProgressLine, Skeleton, SkeletonGroup } from '../../ui';
import { Page, PageHead } from '../../pages/screenKit';
import { XlsxButton } from '../exports';
import { tagKeysApi, type TagStat } from './api';
import { cpath, req } from '../exports/api';
import './tagkeys.css';

const fmtWhen = (iso: string | null) => (iso ? iso.replace('T', ' ').replace('Z', ' UTC') : '—');
const statsKey = (cid: string) => qk.sub(cid, 'tag-stats');

function lastLine(t: TagStat) {
  if (!t.last_changed) return 'never changed';
  const what = t.last_action === 'tag.remove' ? 'removed' : t.last_action === 'tag.add' ? 'applied' : (t.last_action || '').replace(/^tag\./, '');
  return `${what} ${fmtWhen(t.last_changed)}${t.last_changed_by ? ` by ${t.last_changed_by}` : ''}`;
}

/** Overview card: items per tag (click → Analyse filtered by the tag). Renders nothing when the case has no tags. */
export function TagsOverviewCard({ cid }: { cid: string }) {
  const nav = useNavigate();
  const q = useQuery({ queryKey: statsKey(cid), queryFn: () => tagKeysApi.stats(cid), meta: { silent: true } });
  const ke = useQuery({ queryKey: qk.sub(cid, 'key-evidence', 'count'), queryFn: () => req<{ total: number }>('GET', `${cpath(cid)}/key-evidence`, undefined, { page_size: 1 }), retry: false, meta: { silent: true } });
  const d = q.data;
  if (!d || !d.tags.length) return null;
  const top = [...d.tags].sort((a, b) => b.items - a.items || a.name.localeCompare(b.name)).slice(0, 8);
  const max = Math.max(1, ...top.map((t) => t.items));
  return (
    <Card title="Tags" subtitle={`${fmtNum(d.tagged_items)} tagged items · ${d.tag_count} tag${d.tag_count === 1 ? '' : 's'}${ke.data ? ` · ${fmtNum(ke.data.total)} key evidence` : ''}`} gap={10} className="tk-ovcard"
      action={<IconButton label="All tag statistics" icon={<ArrowUpRight size={16} />} variant="soft" size="sm" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/tag-stats`)} />}>
      <div className="tk-rows">
        {top.map((t) => (
          <button key={t.id} type="button" className="tk-row" onClick={() => nav(analyseHref(cid, { filters: { tag: [t.id] } }))}
            title={`Show items tagged “${t.name}” in Analyse · with family: ${fmtNum(t.family_items)} · last ${lastLine(t)}`}>
            <span className="tk-row__label"><i className="tk-dot" style={{ background: t.color || 'var(--ink-3)' }} aria-hidden />{t.name}</span>
            <span className="tk-row__track" aria-hidden><span className="tk-row__fill" style={{ width: `${Math.round((t.items / max) * 100)}%`, background: t.color || 'var(--contrast)' }} /></span>
            <span className="tk-row__n ui-tnum">{fmtNum(t.items)}</span>
            <span className="tk-row__fam ui-tnum" title="With family members">+fam {fmtNum(t.family_items)}</span>
            <span className="tk-row__last">{lastLine(t)}</span>
          </button>
        ))}
      </div>
    </Card>
  );
}

function ReviewProgressCard({ cid, tags }: { cid: string; tags: TagStat[] }) {
  const [sel, setSel] = useState<number[]>([]);
  const [pop, setPop] = useState('');
  const saved = useQuery({ queryKey: qk.sub(cid, 'saved-searches'), queryFn: () => api.savedSearches(cid), meta: { silent: true } });
  const ss = pop ? Number(pop) : null;
  const pr = useQuery({ queryKey: qk.sub(cid, 'tag-stats', 'progress', sel.join(','), pop), queryFn: () => tagKeysApi.progress(cid, sel, ss), enabled: sel.length > 0 });
  const toggle = (id: number) => setSel((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id].sort((a, b) => a - b)));
  const d = pr.data;
  return (
    <Card title="Review progress" subtitle="An item counts as reviewed when it carries any tag of the chosen set." gap={12}
      action={<PillSelect size="sm" label="Population" value={pop} onChange={setPop}
        options={[{ value: '', label: 'All documents' }, ...(saved.data || []).map((s) => ({ value: String(s.id), label: `Saved search: ${s.name}` }))]} />}>
      <div className="tk-chips" role="group" aria-label="Tags that mark an item as reviewed">
        {tags.map((t) => (
          <Chip key={t.id} size="sm" tone="outline" selected={sel.includes(t.id)} role="checkbox" aria-checked={sel.includes(t.id)} onClick={() => toggle(t.id)}
            icon={<i className="tk-dot" style={{ background: t.color || 'var(--ink-3)' }} />}>{t.name}</Chip>
        ))}
      </div>
      {!sel.length ? <p className="tk-muted">Choose the tags that mark a decision (for example Relevant, Not relevant, Privileged).</p>
        : pr.isLoading ? <SkeletonGroup label="Computing progress"><Skeleton width="80%" /><Skeleton width="60%" /></SkeletonGroup>
        : pr.error ? <p className="tk-muted">{(pr.error as Error).message}</p>
        : d ? (
          <div className="tk-progress">
            <ProgressLine label={<b>All custodians</b>} value={d.reviewed} max={d.total || 1} thickness={8} tone="lime"
              valueText={`${fmtNum(d.reviewed)} reviewed · ${fmtNum(d.remaining)} remaining · ${d.pct}%`} aria-label="Overall review progress" />
            {d.by_custodian.map((c) => (
              <ProgressLine key={c.custodian} label={c.custodian} value={c.reviewed} max={c.total || 1}
                valueText={`${fmtNum(c.reviewed)} / ${fmtNum(c.total)} · ${c.pct}%`} aria-label={`Review progress ${c.custodian}`} />
            ))}
            <p className="tk-muted">Population: {d.population.name || 'current search'} · {fmtNum(d.total)} items.</p>
          </div>
        ) : null}
    </Card>
  );
}

export function TagStatsPage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const q = useQuery({ queryKey: statsKey(cid), queryFn: () => tagKeysApi.stats(cid) });
  const tags = q.data?.tags || [];
  const ids = useMemo(() => tags.map((t) => t.id), [tags]);
  const bd = useQuery({ queryKey: qk.sub(cid, 'tag-stats', 'breakdown', ids.join(',')), queryFn: () => tagKeysApi.breakdown(cid, ids), enabled: ids.length > 0 });
  const custodians = useMemo(() => [...new Set((bd.data?.by_custodian || []).map((r) => r.custodian))], [bd.data]);
  const cell = (tid: number, c: string) => bd.data?.by_custodian.find((r) => r.tag_id === tid && r.custodian === c)?.items ?? 0;
  return (
    <Page className="tk-page">
      <PageHead title="Tag statistics" subtitle="Items per tag, family-inclusive counts, who changed a tag last, and review progress. Tags record review decisions — they are not evidence in themselves."
        actions={<XlsxButton cid={cid} kind="tags" label="Excel" title="Tag summary, per custodian / evidence and every tagged item (with path, hashes, document date)" />} />
      {q.isLoading ? <SkeletonGroup label="Loading tag statistics"><Skeleton variant="card" height={220} /></SkeletonGroup>
        : !tags.length ? <Card><EmptyState icon={<TagsIcon size={22} />} title="No tags yet" description="Tag items in Analyse (Tag button, Ctrl+T, or keys 1–9 after choosing review keys in the detail pane)." /></Card>
        : (
          <div className="tk-grid">
            <Card title="Tags" subtitle={`${fmtNum(q.data!.tagged_items)} tagged items`} padding="md">
              <table className="tk-table">
                <thead><tr><th scope="col">Tag</th><th scope="col" className="num">Items</th><th scope="col" className="num">With family</th><th scope="col">Last change</th><th scope="col"><span className="ui-sr-only">Open</span></th></tr></thead>
                <tbody>
                  {tags.map((t) => (
                    <tr key={t.id}>
                      <th scope="row"><i className="tk-dot" style={{ background: t.color || 'var(--ink-3)' }} aria-hidden />{t.name}</th>
                      <td className="num ui-tnum">{fmtNum(t.items)}</td>
                      <td className="num ui-tnum">{fmtNum(t.family_items)}</td>
                      <td className="tk-muted">{lastLine(t)}</td>
                      <td><Button size="sm" variant="ghost" onClick={() => nav(analyseHref(cid, { filters: { tag: [t.id] } }))} aria-label={`Show items tagged ${t.name} in Analyse`}>Analyse</Button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
            <ReviewProgressCard cid={cid} tags={tags} />
            {custodians.length > 0 && (
              <Card title="Per custodian" subtitle="Tagged items per tag and custodian" padding="md" className="tk-wide">
                <div className="tk-scroll">
                  <table className="tk-table">
                    <thead><tr><th scope="col">Tag</th>{custodians.map((c) => <th key={c} scope="col" className="num">{c}</th>)}</tr></thead>
                    <tbody>
                      {tags.filter((t) => t.items).map((t) => (
                        <tr key={t.id}><th scope="row">{t.name}</th>{custodians.map((c) => <td key={c} className="num ui-tnum">{fmtNum(cell(t.id, c))}</td>)}</tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>
            )}
            {(bd.data?.by_evidence.length ?? 0) > 0 && (
              <Card title="Per evidence source" padding="md" className="tk-wide">
                <table className="tk-table">
                  <thead><tr><th scope="col">Tag</th><th scope="col">Evidence</th><th scope="col" className="num">Items</th></tr></thead>
                  <tbody>
                    {bd.data!.by_evidence.map((r) => (
                      <tr key={`${r.tag_id}-${r.evidence_id}`}><th scope="row">{tags.find((t) => t.id === r.tag_id)?.name}</th><td>{r.evidence}</td><td className="num ui-tnum">{fmtNum(r.items)}</td></tr>
                    ))}
                  </tbody>
                </table>
              </Card>
            )}
          </div>
        )}
    </Page>
  );
}
