// Route /cases/:caseId/automation — rules (condition → action) that run after ingest and on demand, and their runs.
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Bell, BookmarkPlus, Fingerprint, History, ListChecks, Play, Plus, ScanSearch, Search, Tag as TagIcon, Workflow, Zap } from 'lucide-react';
import {
  Badge, Button, Card, Chip, Dialog, EmptyState, ListRow, MenuButton, PillSelect, PillTabs, RowList, Skeleton, SkeletonGroup, StripedProgress, Toggle, cx,
} from '../../ui';
import { api } from '../../api/client';
import type { KeywordList, Tag } from '../../api/types';
import { qk, useCaseId, useTrackJob } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { HASH_CATEGORY_LABEL, asList, xapi, type AutomationRule, type AutomationRun, type RuleAction, type RuleCondition } from './api';
import { PageHeader, fmtDate, useNotify, useTz } from './shared';

const ENTITY_LABEL: Record<string, string> = {
  card: 'payment card numbers', iban: 'IBANs', btc: 'Bitcoin addresses', eth: 'Ethereum addresses', email: 'e-mail addresses',
  phone: 'phone numbers', url: 'URLs', ip: 'IP addresses', domain: 'domain names', person: 'person names',
};
const SIG_LABEL: Record<string, string> = { key: 'Key', supporting: 'Supporting', review: 'For review' };
const LEVEL_LABEL: Record<string, string> = { info: 'Info', warn: 'Warning', alert: 'Alert' };
const TRIGGER_LABEL: Record<string, string> = { manual: 'Manual', after_ingest: 'After ingest' };

interface Names { lists: KeywordList[]; tags: Tag[] }

function conditionText(c: RuleCondition, n: Names): ReactNode {
  switch (c.type) {
    case 'hash':
      return c.category === 'any' ? <>an item's hash matches <b>any hash set</b></> : <>an item's hash matches a <b>{(HASH_CATEGORY_LABEL[c.category] ?? c.category).toLowerCase()}</b> hash set</>;
    case 'keyword_list': {
      const l = n.lists.find((x) => x.id === c.list_id);
      return <>an item is hit by keyword list <b>{l ? l.name : `#${c.list_id}`}</b></>;
    }
    case 'entity_type': {
      const ts = Array.isArray(c.entity_type) ? c.entity_type : [c.entity_type];
      return <>an item contains <b>{ts.map((t) => ENTITY_LABEL[t] ?? t).join(' or ')}</b></>;
    }
    case 'search': {
      const r = c.request || {};
      const f = Object.entries(r.filters || {}).filter(([, v]) => v !== undefined && !(Array.isArray(v) && !v.length));
      return (
        <>an item matches the search {r.q ? <b className="ui-mono">“{r.q}”</b> : null}
          {f.length ? <>{r.q ? ' with ' : ' '}<b>{f.map(([k, v]) => `${k.replace(/_/g, ' ')}: ${Array.isArray(v) ? v.join(', ') : String(v)}`).join('; ')}</b></> : null}
          {!r.q && !f.length ? <b>(everything)</b> : null}</>
      );
    }
  }
  return <>unknown condition</>;
}

function actionText(a: RuleAction, n: Names): ReactNode {
  switch (a.type) {
    case 'tag': {
      const t = a.tag_id != null ? n.tags.find((x) => x.id === a.tag_id) : undefined;
      return <>tag it <b>{t?.name ?? a.tag_name ?? `#${a.tag_id}`}</b>{a.tag_id == null ? <span className="ui-muted"> (created on first run)</span> : null}</>;
    }
    case 'finding_folder':
      return <>bookmark it in finding folder <b>{a.folder_name}</b> as <b>{SIG_LABEL[a.significance ?? 'review'] ?? a.significance}</b></>;
    case 'alert':
      return <>raise {a.level === 'alert' ? 'an' : 'a'} <b>{(LEVEL_LABEL[a.level] ?? a.level).toLowerCase()}</b> insight: “{a.message}”</>;
  }
  return <>unknown action</>;
}

const CondIcon = ({ c }: { c: RuleCondition }) => {
  const I = c.type === 'hash' ? Fingerprint : c.type === 'keyword_list' ? ListChecks : c.type === 'entity_type' ? ScanSearch : Search;
  return <I size={16} aria-hidden="true" />;
};
const ActIcon = ({ a }: { a: RuleAction }) => {
  const I = a.type === 'tag' ? TagIcon : a.type === 'finding_folder' ? BookmarkPlus : Bell;
  return <I size={16} aria-hidden="true" />;
};

function runSummary(r: AutomationRun): string {
  const res = r.detail?.result;
  if (!res) return '';
  if (res.error) return 'Failed';
  if (r.detail?.action === 'tag') return `${fmtNum(res.tagged ?? 0)} tagged${res.already_tagged ? ` · ${fmtNum(res.already_tagged)} already` : ''}`;
  if (r.detail?.action === 'finding_folder') return `${fmtNum(res.created ?? 0)} findings created${res.skipped_existing ? ` · ${fmtNum(res.skipped_existing)} already bookmarked` : ''}${res.not_created_limit ? ` · ${fmtNum(res.not_created_limit)} over the 500 limit` : ''}`;
  if (r.detail?.action === 'alert') return `${LEVEL_LABEL[res.level ?? ''] ?? 'Alert'} insight`;
  return '';
}

// ------------------------------------------------------------------------------------------- editor
type CondType = RuleCondition['type'];
type ActType = RuleAction['type'];

function RuleDialog({ open, rule, names, entityTypes, folders, onClose, onSaved }: {
  open: boolean; rule: AutomationRule | null; names: Names; entityTypes: string[]; folders: string[];
  onClose: () => void; onSaved: () => void;
}) {
  const cid = useCaseId();
  const notify = useNotify();
  const [name, setName] = useState('');
  const [nameTouched, setNameTouched] = useState(false);
  const [enabled, setEnabled] = useState(true);
  const [ct, setCt] = useState<CondType>('hash');
  const [hashCat, setHashCat] = useState('known_bad');
  const [listId, setListId] = useState('');
  const [ents, setEnts] = useState<string[]>([]);
  const [query, setQuery] = useState('');
  const [keptFilters, setKeptFilters] = useState<Record<string, unknown>>({});
  const [at, setAt] = useState<ActType>('finding_folder');
  const [tagId, setTagId] = useState('');
  const [newTag, setNewTag] = useState('');
  const [folder, setFolder] = useState('');
  const [sig, setSig] = useState<'key' | 'supporting' | 'review'>('review');
  const [level, setLevel] = useState<'info' | 'warn' | 'alert'>('warn');
  const [message, setMessage] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    setError(null); setBusy(false);
    const r = rule;
    setName(r?.name ?? ''); setNameTouched(!!r); setEnabled(r?.enabled ?? true);
    const c = r?.condition;
    setCt(c?.type ?? 'hash');
    setHashCat(c?.type === 'hash' ? c.category : 'known_bad');
    setListId(c?.type === 'keyword_list' ? String(c.list_id) : names.lists[0] ? String(names.lists[0].id) : '');
    setEnts(c?.type === 'entity_type' ? (Array.isArray(c.entity_type) ? c.entity_type : [c.entity_type]) : []);
    setQuery(c?.type === 'search' ? c.request.q ?? '' : '');
    setKeptFilters(c?.type === 'search' ? ((c.request.filters ?? {}) as Record<string, unknown>) : {});
    const a = r?.action;
    setAt(a?.type ?? 'finding_folder');
    setTagId(a?.type === 'tag' && a.tag_id != null ? String(a.tag_id) : names.tags[0] ? String(names.tags[0].id) : '__new');
    setNewTag(a?.type === 'tag' && a.tag_id == null ? a.tag_name ?? '' : '');
    setFolder(a?.type === 'finding_folder' ? a.folder_name : '');
    setSig(a?.type === 'finding_folder' ? a.significance ?? 'review' : 'review');
    setLevel(a?.type === 'alert' ? a.level : 'warn');
    setMessage(a?.type === 'alert' ? a.message : '');
  }, [open, rule]); // eslint-disable-line react-hooks/exhaustive-deps

  const condition: RuleCondition | null = useMemo(() => {
    if (ct === 'hash') return { type: 'hash', category: hashCat };
    if (ct === 'keyword_list') return listId ? { type: 'keyword_list', list_id: Number(listId) } : null;
    if (ct === 'entity_type') return ents.length ? { type: 'entity_type', entity_type: ents.length === 1 ? ents[0] : ents } : null;
    return query.trim() || Object.keys(keptFilters).length ? { type: 'search', request: { q: query.trim(), filters: keptFilters } } : null;
  }, [ct, hashCat, listId, ents, query, keptFilters]);
  const action: RuleAction | null = useMemo(() => {
    if (at === 'tag') {
      if (tagId === '__new') return newTag.trim() ? { type: 'tag', tag_id: null, tag_name: newTag.trim() } : null;
      return tagId ? { type: 'tag', tag_id: Number(tagId) } : null;
    }
    if (at === 'finding_folder') return folder.trim() ? { type: 'finding_folder', folder_name: folder.trim(), significance: sig } : null;
    return message.trim() ? { type: 'alert', level, message: message.trim() } : null;
  }, [at, tagId, newTag, folder, sig, level, message]);

  const autoName = (() => {
    if (!condition || !action) return '';
    const c = condition.type === 'hash' ? `${HASH_CATEGORY_LABEL[condition.category] ?? 'Any'} hash hits`
      : condition.type === 'keyword_list' ? `Keyword list ${names.lists.find((l) => l.id === condition.list_id)?.name ?? condition.list_id}`
      : condition.type === 'entity_type' ? (Array.isArray(condition.entity_type) ? condition.entity_type : [condition.entity_type]).map((t) => ENTITY_LABEL[t] ?? t).join(' / ').replace(/^./, (x) => x.toUpperCase())
      : `Search “${condition.request.q}”`;
    const a = action.type === 'tag' ? `tag '${action.tag_id != null ? names.tags.find((t) => t.id === action.tag_id)?.name : action.tag_name}'`
      : action.type === 'finding_folder' ? `finding folder '${action.folder_name}' (${action.significance})` : `${action.level} insight`;
    return `${c} → ${a}`;
  })();
  useEffect(() => { if (!nameTouched) setName(autoName); }, [autoName, nameTouched]);

  const save = async () => {
    if (!condition || !action) return;
    setBusy(true); setError(null);
    try {
      const body = { name: name.trim() || autoName, enabled, condition, action };
      if (rule) await xapi.updateRule(cid, rule.id, body);
      else await xapi.createRule(cid, body);
      notify('success', rule ? 'Rule updated' : 'Rule created', body.name);
      onSaved();
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={rule ? 'Edit rule' : 'New automation rule'}
      description="Rules run after ingest finishes and whenever you press Run now. They never modify evidence — they tag, bookmark or raise an insight, and every run is audited."
      size="lg"
      footer={
        <>
          <Toggle label="Enabled" checked={enabled} onChange={setEnabled} size="sm" className="xa-dialog-toggle" />
          <span style={{ flex: 1 }} />
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={save} loading={busy} disabled={!condition || !action}>{rule ? 'Save rule' : 'Create rule'}</Button>
        </>
      }
    >
      <div className="xa-form">
        <section className="xa-rule-sec" aria-label="Condition">
          <div className="xa-rule-sec__head"><span className="xa-rule-step">When</span><span className="ui-small ui-muted">Which items does the rule select?</span></div>
          <PillTabs
            aria-label="Condition type"
            size="sm"
            value={ct}
            onChange={(v) => setCt(v as CondType)}
            items={[{ id: 'hash', label: 'Hash-set match' }, { id: 'keyword_list', label: 'Keyword list' }, { id: 'entity_type', label: 'Entity type' }, { id: 'search', label: 'Search query' }]}
          />
          {ct === 'hash' && (
            <div className="xa-field">
              <span className="xa-field__label">Hash-set category</span>
              <PillSelect label="Hash-set category" value={hashCat} onChange={setHashCat}
                options={[...['known_bad', 'alert', 'custom', 'known_good'].map((c) => ({ value: c, label: HASH_CATEGORY_LABEL[c] })), { value: 'any', label: 'Any hash set' }]} />
            </div>
          )}
          {ct === 'keyword_list' && (
            <div className="xa-field">
              <span className="xa-field__label">Keyword list</span>
              {names.lists.length ? (
                <PillSelect label="Keyword list" value={listId} onChange={setListId} options={names.lists.map((l) => ({ value: String(l.id), label: `${l.name} · ${l.terms.length} terms` }))} />
              ) : <span className="ui-small ui-muted">No keyword lists in this case yet — create one on the Keywords page.</span>}
            </div>
          )}
          {ct === 'entity_type' && (
            <div className="xa-field">
              <span className="xa-field__label">Items containing any of</span>
              <div className="xa-chips">
                {(entityTypes.length ? entityTypes : Object.keys(ENTITY_LABEL)).map((t) => (
                  <Chip key={t} tone="outline" selected={ents.includes(t)} onClick={() => setEnts((x) => (x.includes(t) ? x.filter((y) => y !== t) : [...x, t]))}>{ENTITY_LABEL[t] ?? t}</Chip>
                ))}
              </div>
            </div>
          )}
          {ct === 'search' && (
            <label className="xa-field">
              <span className="xa-field__label">Query</span>
              <input className="xa-input ui-mono" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={'"bank transfer" from:alice ext:pdf'} spellCheck={false} />
              <span className="xa-field__help">Same query language as Analyse.{Object.keys(keptFilters).length ? ` Keeps the rule's filters: ${Object.keys(keptFilters).join(', ')}.` : ''}</span>
            </label>
          )}
        </section>

        <section className="xa-rule-sec" aria-label="Action">
          <div className="xa-rule-sec__head"><span className="xa-rule-step is-then">Then</span><span className="ui-small ui-muted">What happens to each selected item?</span></div>
          <PillTabs
            aria-label="Action type"
            size="sm"
            value={at}
            onChange={(v) => setAt(v as ActType)}
            items={[{ id: 'finding_folder', label: 'Bookmark as finding' }, { id: 'tag', label: 'Tag' }, { id: 'alert', label: 'Raise insight' }]}
          />
          {at === 'tag' && (
            <div className="xa-field-row">
              <div className="xa-field">
                <span className="xa-field__label">Tag</span>
                <PillSelect label="Tag" value={tagId} onChange={setTagId} options={[...names.tags.map((t) => ({ value: String(t.id), label: t.name })), { value: '__new', label: 'New tag…' }]} />
              </div>
              {tagId === '__new' && (
                <label className="xa-field xa-grow">
                  <span className="xa-field__label">New tag name</span>
                  <input className="xa-input" value={newTag} onChange={(e) => setNewTag(e.target.value)} placeholder="Financial" />
                </label>
              )}
            </div>
          )}
          {at === 'finding_folder' && (
            <div className="xa-field-row">
              <label className="xa-field xa-grow">
                <span className="xa-field__label">Finding folder</span>
                <input className="xa-input" list="xa-folder-names" value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="Known-bad hash matches" />
                <datalist id="xa-folder-names">{folders.map((f) => <option key={f} value={f} />)}</datalist>
                <span className="xa-field__help">Created if missing. One finding per item (max 500 per run); items already in the folder are skipped.</span>
              </label>
              <div className="xa-field">
                <span className="xa-field__label">Significance</span>
                <PillTabs aria-label="Significance" size="sm" value={sig} onChange={(v) => setSig(v as typeof sig)} items={[{ id: 'key', label: 'Key' }, { id: 'supporting', label: 'Supporting' }, { id: 'review', label: 'Review' }]} />
              </div>
            </div>
          )}
          {at === 'alert' && (
            <div className="xa-field-row">
              <div className="xa-field">
                <span className="xa-field__label">Level</span>
                <PillTabs aria-label="Level" size="sm" value={level} onChange={(v) => setLevel(v as typeof level)} items={[{ id: 'info', label: 'Info' }, { id: 'warn', label: 'Warning' }, { id: 'alert', label: 'Alert' }]} />
              </div>
              <label className="xa-field xa-grow">
                <span className="xa-field__label">Message</span>
                <input className="xa-input" value={message} onChange={(e) => setMessage(e.target.value)} placeholder="Payment card numbers found" />
              </label>
            </div>
          )}
        </section>

        <label className="xa-field">
          <span className="xa-field__label">Rule name</span>
          <input className="xa-input" value={name} onChange={(e) => { setName(e.target.value); setNameTouched(true); }} placeholder={autoName || 'Rule name'} />
        </label>
        {condition && action && (
          <div className="xa-rule-preview ui-small">
            <Zap size={14} aria-hidden="true" /> <span>When {conditionText(condition, names)}, {actionText(action, names)}.</span>
          </div>
        )}
        {error && <div className="xa-error" role="alert">{error}</div>}
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------- page
export function AutomationPage() {
  useTz();
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const notify = useNotify();
  const [edit, setEdit] = useState<{ rule: AutomationRule | null } | null>(null);
  const [confirmDel, setConfirmDel] = useState<AutomationRule | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const [runningIds, setRunningIds] = useState<number[] | 'all'>([]);

  const rules = useQuery({ queryKey: qk.sub(cid, 'x-automation', 'rules'), queryFn: () => xapi.rules(cid).then(asList) });
  const runs = useQuery({ queryKey: qk.sub(cid, 'x-automation', 'runs'), queryFn: () => xapi.runs(cid, 50).then(asList) });
  const lists = useQuery({ queryKey: qk.sub(cid, 'keywordLists'), queryFn: () => api.keywordLists(cid) });
  const tags = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const ents = useQuery({ queryKey: qk.sub(cid, 'x-entity-types'), queryFn: () => api.entities(cid, { page_size: 1 }), select: (d) => d.types.map((t) => t.value) });
  const folders = useQuery({ queryKey: qk.sub(cid, 'x-finding-folders'), queryFn: () => xapi.findingFolders(cid), retry: false, meta: { silent: true } });
  const names: Names = { lists: lists.data ?? [], tags: tags.data ?? [] };
  const job = useTrackJob(jobId);
  const busy = !!job.data && (job.data.status === 'running' || job.data.status === 'queued');

  const refresh = () => {
    qc.invalidateQueries({ queryKey: qk.sub(cid, 'x-automation') });
    qc.invalidateQueries({ queryKey: qk.sub(cid, 'tags') });
    qc.invalidateQueries({ queryKey: qk.sub(cid, 'x-finding-folders') });
  };
  useEffect(() => {
    const j = job.data;
    if (!j || !jobId) return;
    if (j.status === 'done') {
      notify('success', 'Automation finished', j.message || undefined);
      refresh();
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && q.queryKey[2] !== 'jobs' && q.queryKey[2] !== 'x-automation' });
      setJobId(null); setRunningIds([]);
    } else if (j.status === 'failed' || j.status === 'cancelled') {
      notify('alert', 'Automation failed', j.message || undefined);
      refresh();
      setJobId(null); setRunningIds([]);
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (ids?: number[]) => {
    try {
      const r = await xapi.runRules(cid, ids);
      setJobId(r.job_id);
      setRunningIds(ids ?? 'all');
    } catch (e) { notify('alert', 'Could not start the rules', (e as Error).message); }
  };
  const toggle = async (r: AutomationRule, on: boolean) => {
    qc.setQueryData<AutomationRule[]>(qk.sub(cid, 'x-automation', 'rules'), (xs) => xs?.map((x) => (x.id === r.id ? { ...x, enabled: on } : x)));
    try { await xapi.updateRule(cid, r.id, { enabled: on }); } catch (e) { notify('alert', 'Could not update the rule', (e as Error).message); }
    refresh();
  };
  const remove = async (r: AutomationRule) => {
    try { await xapi.deleteRule(cid, r.id); notify('success', 'Rule deleted', r.name); } catch (e) { notify('alert', 'Delete failed', (e as Error).message); }
    setConfirmDel(null);
    refresh();
  };

  const list = rules.data ?? [];
  const enabledCount = list.filter((r) => r.enabled).length;
  const isRunning = (id: number) => busy && (runningIds === 'all' ? list.find((r) => r.id === id)?.enabled : runningIds.includes(id));

  return (
    <div className="xa-page ui-scroll">
      <PageHeader
        title="Automation"
        subtitle={`${list.length} ${list.length === 1 ? 'rule' : 'rules'} · ${enabledCount} enabled · enabled rules run automatically after ingest; every action is audited and never changes evidence`}
        actions={
          <>
            <Button leadingIcon={<Plus size={15} />} onClick={() => setEdit({ rule: null })}>New rule</Button>
            <Button variant="primary" leadingIcon={<Play size={15} />} onClick={() => run()} loading={busy && runningIds === 'all'} disabled={busy || !enabledCount}>Run enabled rules</Button>
          </>
        }
      />
      {busy && job.data && (
        <Card variant="raised" padding="sm" className="xa-jobcard" aria-live="polite">
          <div className="xa-jobbox__head"><span className="ui-small"><b>Running rules</b>{job.data.message ? ` — ${job.data.message}` : ''}</span>{job.data.total > 0 && <span className="ui-small ui-tnum ui-muted">{job.data.done} / {job.data.total}</span>}</div>
          <StripedProgress value={job.data.total > 0 ? (job.data.done / job.data.total) * 100 : undefined} tone="lime" height={14} label="Automation progress" />
        </Card>
      )}

      {rules.isLoading ? (
        <div className="xa-rules"><SkeletonGroup label="Loading rules">{[0, 1, 2].map((i) => <Card key={i}><Skeleton lines={3} /></Card>)}</SkeletonGroup></div>
      ) : rules.isError ? (
        <Card><EmptyState icon={<Workflow size={22} />} title="Rules could not be loaded" description={(rules.error as Error).message} /></Card>
      ) : !list.length ? (
        <Card><EmptyState icon={<Workflow size={22} />} title="No rules" description="Create a rule to tag, bookmark or flag items automatically." actions={<Button size="sm" variant="primary" onClick={() => setEdit({ rule: null })}>New rule</Button>} /></Card>
      ) : (
        <div className="xa-rules">
          {list.map((r) => (
            <Card
              key={r.id}
              className={cx('xa-rule', !r.enabled && 'is-disabled')}
              title={r.name}
              headingLevel={3}
              action={<Toggle aria-label={`${r.enabled ? 'Disable' : 'Enable'} ${r.name}`} checked={r.enabled} onChange={(on) => toggle(r, on)} />}
              footer={
                <div className="xa-rule__foot">
                  <span className="ui-small ui-muted ui-tnum">
                    {r.last_run ? <>Last run {fmtDate(r.last_run, { seconds: false })} · <b className="xa-ink">{fmtNum(r.last_count ?? 0)}</b> matched</> : 'Never run'}
                  </span>
                  <span className="xa-rule__btns">
                    {!!r.last_count && (
                      <Button size="sm" variant="ghost" onClick={() => {
                        const c = r.condition;
                        nav(analyseHref(cid, c.type === 'search' ? { q: c.request.q, filters: c.request.filters ?? {} }
                          : c.type === 'hash' ? { q: c.category === 'any' ? '' : `hash:${c.category}` }
                          : c.type === 'keyword_list' ? { filters: { keyword_list: [c.list_id] } }
                          : { filters: { entity_type: Array.isArray(c.entity_type) ? c.entity_type : [c.entity_type] } }));
                      }}>Show items</Button>
                    )}
                    <Button size="sm" leadingIcon={<Play size={13} />} onClick={() => run([r.id])} loading={!!isRunning(r.id)} disabled={busy}>Run now</Button>
                    <MenuButton label={`More actions for ${r.name}`} size="sm" variant="ghost" items={[
                      { id: 'edit', label: 'Edit rule…', onSelect: () => setEdit({ rule: r }) },
                      { type: 'separator' },
                      { id: 'del', label: 'Delete rule…', danger: true, onSelect: () => setConfirmDel(r) },
                    ]} />
                  </span>
                </div>
              }
            >
              <div className="xa-rule__flow">
                <div className="xa-rule__line">
                  <span className="xa-rule-step">When</span>
                  <span className="xa-rule__icon"><CondIcon c={r.condition} /></span>
                  <span className="xa-rule__text">{conditionText(r.condition, names)}</span>
                </div>
                <div className="xa-rule__line">
                  <span className="xa-rule-step is-then">Then</span>
                  <span className="xa-rule__icon"><ActIcon a={r.action} /></span>
                  <span className="xa-rule__text">{actionText(r.action, names)}</span>
                </div>
              </div>
              {!r.enabled && <Badge tone="neutral" variant="outline" size="sm" className="xa-rule__off">Disabled</Badge>}
            </Card>
          ))}
        </div>
      )}

      <Card title="Run history" subtitle="Most recent first · each run is recorded in the case audit log" action={<History size={18} aria-hidden="true" className="ui-muted" />}>
        {runs.isLoading ? <Skeleton lines={3} /> : !(runs.data ?? []).length ? (
          <EmptyState size="sm" icon={<History size={20} />} title="No runs yet" description="Rules run after ingest finalise, or press Run now." />
        ) : (
          <RowList aria-label="Automation runs">
            {(runs.data ?? []).map((x) => {
              const err = x.detail?.result?.error;
              return (
                <ListRow
                  key={x.id}
                  dense
                  title={x.rule_name || (x.rule_id ? `Rule #${x.rule_id}` : 'Deleted rule')}
                  badge={<Badge tone={x.trigger === 'after_ingest' ? 'info' : 'neutral'} variant="soft" size="sm">{TRIGGER_LABEL[x.trigger] ?? x.trigger}</Badge>}
                  metrics={[<span key="m"><b>{fmtNum(x.matched ?? 0)}</b> matched</span>, <span key="r">{runSummary(x)}</span>]}
                  secondary={<span className="ui-tnum">{fmtDate(x.at)}{x.detail?.triggered_by ? ` · by ${x.detail.triggered_by}` : ''} · run #{x.id}</span>}
                  warning={err ? { text: err, tone: 'alert' } : undefined}
                />
              );
            })}
          </RowList>
        )}
      </Card>

      <RuleDialog
        open={!!edit}
        rule={edit?.rule ?? null}
        names={names}
        entityTypes={ents.data ?? []}
        folders={(folders.data ?? []).map((f) => f.name)}
        onClose={() => setEdit(null)}
        onSaved={refresh}
      />
      <Dialog
        open={!!confirmDel}
        onClose={() => setConfirmDel(null)}
        title="Delete rule?"
        description={<>“{confirmDel?.name}” and its run history are removed. Tags and findings it created stay in the case. The deletion is audited.</>}
        size="sm"
        footer={<><Button variant="ghost" onClick={() => setConfirmDel(null)}>Cancel</Button><Button variant="danger" onClick={() => confirmDel && remove(confirmDel)}>Delete rule</Button></>}
      />
    </div>
  );
}
