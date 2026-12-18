// Analyse: e-mail sender / recipient multi-select facets, the From/To sort header and address labels for chips.
import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, ChevronDown, Mail } from 'lucide-react';
import { api } from '../api/client';
import type { Facet, SearchFilters, SearchRequest, SortField } from '../api/types';
import { fmtNum } from '../lib/format';
import { qk, useDebounced, useLocalStorage } from '../lib/hooks';
import { Badge, Button, Checkbox, Chip, SearchField, Toggle, cx } from '../ui';
import './EmailParties.css';

export type Role = 'sender' | 'recipient';
export const RECIPIENT_FIELDS = ['to', 'cc', 'bcc'] as const;
type RField = (typeof RECIPIENT_FIELDS)[number];
const RF_LABEL: Record<RField, string> = { to: 'To', cc: 'Cc', bcc: 'Bcc' };

// ---------------------------------------------------------------- address display names (chips, menus)
const LABELS = new Map<string, string>();
export function rememberAddressLabels(list: Facet[] | undefined) {
  list?.forEach((f) => { if (f.label) LABELS.set(f.value, f.label); });
}
export function addressLabel(addr: string): string {
  const n = LABELS.get(addr);
  return n ? `${n} <${addr}>` : addr;
}

/** Filter key the sender / recipient checkboxes write to in the current mode. */
export const addrKey = (role: Role, f: SearchFilters): 'from' | 'to' | 'participant' =>
  f.addr_mode === 'participant' ? 'participant' : role === 'sender' ? 'from' : 'to';

/** True when any e-mail party filter / option is active (keeps the facet visible with an empty result). */
export const hasPartyFilter = (f: SearchFilters) =>
  !!(f.from?.length || f.to?.length || f.participant?.length || f.recipient_fields?.length || f.merge_identities || f.addr_mode);

/** Turn participant mode on/off, moving the current selection along. */
function setMode(f: SearchFilters, participant: boolean): SearchFilters {
  if (participant) {
    const all = [...new Set([...(f.participant || []), ...(f.from || []), ...(f.to || [])])];
    return { ...f, addr_mode: 'participant', participant: all, from: undefined, to: undefined };
  }
  return { ...f, addr_mode: undefined, from: [...new Set([...(f.from || []), ...(f.participant || [])])], participant: undefined };
}

// ---------------------------------------------------------------- one address list (Sender / Recipient)
function AddressList({ cid, role, facets, total, filters, within, onChange }: {
  cid: string; role: Role; facets: Facet[]; total?: number; filters: SearchFilters; within: SearchRequest; onChange: (f: SearchFilters) => void;
}) {
  const [open, setOpen] = useLocalStorage(`ca.facet.${role}`, true);
  const [q, setQ] = useState('');
  const dq = useDebounced(q.trim(), 250);
  const [more, setMore] = useState(false);
  const key = addrKey(role, filters);
  const selected = (filters[key] as string[] | undefined) || [];
  const participant = key === 'participant';
  const rf = filters.recipient_fields;
  // participant mode: the search's own participant[] would hide every other address -> list from the endpoint
  const needList = !!dq || (participant && selected.length > 0);
  const withinFor = useMemo(() => ({ ...within, filters: { ...within.filters, participant: participant ? undefined : within.filters?.participant } }), [within, participant]);
  const remote = useQuery({
    queryKey: qk.sub(cid, 'email-addresses', role, dq, JSON.stringify(withinFor)),
    queryFn: ({ signal }) => api.emailAddresses(cid, { role, q: dq, limit: 50, within: withinFor, recipient_fields: rf }, signal),
    enabled: needList,
    staleTime: 30_000,
  });
  useEffect(() => rememberAddressLabels(remote.data?.items), [remote.data]);
  const list = needList ? remote.data?.items ?? [] : facets;
  const listTotal = needList ? remote.data?.total ?? 0 : total ?? facets.length;
  const pinned: Facet[] = dq ? [] : selected.filter((a) => !list.some((f) => f.value === a)).map((a) => ({ value: a, label: LABELS.get(a), count: -1 }));
  const shown = more || dq ? list : list.slice(0, 10);
  const set = (vals: string[]) => onChange({ ...filters, [key]: vals.length ? vals : undefined });
  const toggle = (v: string) => set(selected.includes(v) ? selected.filter((x) => x !== v) : [...selected, v]);
  const title = role === 'sender' ? 'Sender' : 'Recipient';
  const ownActive = selected.filter((a) => list.some((f) => f.value === a) || pinned.some((p) => p.value === a)).length;

  return (
    <section className="facet ax-facet ep-facet" data-role={role}>
      <button type="button" className="ax-facet__h" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="ui-micro">{title}</span>
        {ownActive > 0 && !participant && <Badge tone="dark" variant="solid" size="sm" shape="pill" caps={false}>{ownActive}</Badge>}
        <span className="ax-facet__n ui-tnum" title={`${fmtNum(listTotal)} distinct addresses`}>{fmtNum(listTotal)}</span>
        <ChevronDown size={15} className={cx('ax-facet__chev', open && 'is-open')} aria-hidden />
      </button>
      {open && (
        <div className="ep-body">
          {role === 'recipient' && (
            <div className="ep-rf" role="group" aria-label="Recipient fields">
              {RECIPIENT_FIELDS.map((k) => {
                const on = !rf?.length || rf.includes(k);
                const cur: RField[] = rf?.length ? rf : [...RECIPIENT_FIELDS];
                const next = on ? cur.filter((x) => x !== k) : [...cur, k];
                return (
                  <Chip key={k} tone="outline" size="sm" selected={on} role="checkbox" aria-checked={on} disabled={on && cur.length === 1}
                    title={on && cur.length === 1 ? 'At least one recipient field is needed' : `${on ? 'Ignore' : 'Include'} ${RF_LABEL[k]} recipients`}
                    onClick={() => onChange({ ...filters, recipient_fields: next.length === 3 ? undefined : RECIPIENT_FIELDS.filter((x) => next.includes(x)) })}>
                    {RF_LABEL[k]}
                  </Chip>
                );
              })}
            </div>
          )}
          <SearchField size="sm" variant="soft" value={q} onChange={setQ} label={`Search ${title.toLowerCase()}s`} placeholder={`Find ${title.toLowerCase()} name or address`}
            className="ep-search" onKeyDown={(e) => { if (e.key === 'Escape' && q) { e.stopPropagation(); setQ(''); } }} />
          <div className="ep-list" role="group" aria-label={`${title} addresses`}>
            {[...pinned, ...shown].map((f) => {
              const on = selected.includes(f.value);
              return (
                <Checkbox key={f.value} className={cx('ep-row', on && 'is-on')} checked={on} onChange={() => toggle(f.value)}
                  title={`${f.label ? `${f.label} <${f.value}>` : f.value}${f.count >= 0 ? ` · ${fmtNum(f.count)} e-mails` : ''}`}
                  label={<><span className="ep-who">
                    <span className="ep-name">{f.label || f.value}</span>
                    {f.label && <span className="ep-addr">{f.value}</span>}
                  </span>{f.count >= 0 && <span className="ep-n ui-tnum">{fmtNum(f.count)}</span>}</>}
                  data-addr={f.value}
                  aria-label={`${f.label ? `${f.label} ` : ''}${f.value}`} />
              );
            })}
            {needList && remote.isFetching && !list.length && <div className="ep-hint">Searching…</div>}
            {!pinned.length && !shown.length && !(needList && remote.isFetching) && <div className="ep-hint">{dq ? `No ${title.toLowerCase()} matches “${dq}”` : 'No addresses'}</div>}
          </div>
          <div className="ep-actions">
            <Button size="sm" variant="ghost" disabled={!shown.length} onClick={() => set([...new Set([...selected, ...shown.map((f) => f.value)])])}>Select all shown</Button>
            <Button size="sm" variant="ghost" disabled={!selected.length} onClick={() => set([])}>Clear</Button>
            {!dq && list.length > 10 && <Button size="sm" variant="ghost" onClick={() => setMore(!more)}>{more ? 'Show less' : `Show ${list.length}`}</Button>}
          </div>
          {!dq && listTotal > list.length && <div className="ep-hint">Top {fmtNum(list.length)} of {fmtNum(listTotal)} — search to find others</div>}
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- the e-mail parties group
export function EmailPartyFacets({ cid, facets, totals, filters, within, aliases, onChange }: {
  cid: string; facets: { sender?: Facet[]; recipient?: Facet[] }; totals?: { sender?: number; recipient?: number };
  filters: SearchFilters; within: SearchRequest; aliases?: Record<string, string[]>; onChange: (f: SearchFilters) => void;
}) {
  useEffect(() => { rememberAddressLabels(facets.sender); rememberAddressLabels(facets.recipient); }, [facets.sender, facets.recipient]);
  const participant = filters.addr_mode === 'participant';
  const nAliases = aliases ? Object.values(aliases).reduce((s, a) => s + a.length, 0) : 0;
  return (
    <div className="ep-group" aria-label="E-mail parties">
      <div className="ax-side__label ui-micro ep-label"><Mail size={13} aria-hidden /> E-mail parties</div>
      <div className="ep-opts">
        <Toggle size="sm" checked={participant} onChange={(on) => onChange(setMode(filters, on))}
          label="Either side (participant)" description={participant ? 'Address as sender or any recipient' : undefined} />
        <Toggle size="sm" checked={!!filters.merge_identities} onChange={(on) => onChange({ ...filters, merge_identities: on || undefined })}
          label="Include same person's other addresses"
          description={filters.merge_identities && nAliases ? `+${nAliases} linked address${nAliases === 1 ? '' : 'es'}` : undefined} />
      </div>
      <AddressList cid={cid} role="sender" facets={facets.sender || []} total={totals?.sender} filters={filters} within={within} onChange={onChange} />
      <AddressList cid={cid} role="recipient" facets={facets.recipient || []} total={totals?.recipient} filters={filters} within={within} onChange={onChange} />
    </div>
  );
}

// ---------------------------------------------------------------- From / To / Date column header (sortable)
export function EmailSortHeader({ sort, onSort }: { sort: { field: SortField; dir: 'asc' | 'desc' } | null; onSort: (field: SortField, dir: 'asc' | 'desc') => void }) {
  const cols: { field: SortField; label: string; first: 'asc' | 'desc' }[] = [
    { field: 'from', label: 'From', first: 'asc' }, { field: 'to', label: 'To', first: 'asc' }, { field: 'name', label: 'Subject / name', first: 'asc' }, { field: 'doc_time', label: 'Date', first: 'desc' },
  ];
  return (
    <div className="ep-colhead" role="row" aria-label="Sort e-mails">
      {cols.map((c) => {
        const on = sort?.field === c.field;
        const dir = on ? sort!.dir : undefined;
        return (
          <button key={c.field} type="button" role="columnheader" className={cx('ep-col', on && 'is-on')} data-sort={c.field}
            aria-sort={on ? (dir === 'asc' ? 'ascending' : 'descending') : 'none'}
            title={`Sort by ${c.label.toLowerCase()}${on ? ` (${dir === 'asc' ? 'A→Z' : 'Z→A'})` : ''}`}
            onClick={() => onSort(c.field, on ? (dir === 'asc' ? 'desc' : 'asc') : c.first)}>
            {c.label}{on && (dir === 'asc' ? <ArrowUp size={13} aria-hidden /> : <ArrowDown size={13} aria-hidden />)}
          </button>
        );
      })}
    </div>
  );
}
