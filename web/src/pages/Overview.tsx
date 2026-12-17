import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowRight, Boxes, CopyCheck, Database, Fingerprint, Folder, HardDrive, Layers, Mail, ShieldAlert, Tag, TriangleAlert, Info, Files,
} from 'lucide-react';
import { api } from '../api/client';
import type { Insight } from '../api/types';
import { fmtBytes, fmtNum } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { actionHref } from '../lib/actions';
import { categoryColor, GROUPS, groupColor } from '../lib/palette';
import { BarList, Columns, StackBar } from '../components/charts';
import { CategoryIcon } from '../components/CategoryIcon';
import { Empty, ErrorBox, Skeleton } from '../components/ui';
import { useShell } from '../examine/shell';
import { useEntityMenu } from '../examine/itemMenu';
import { useWorkbench } from '../examine/workbench';

const STATUS_COLOR: Record<string, string> = { ok: 'var(--good)', encrypted: 'var(--warn)', corrupt: 'var(--bad)', error: 'var(--bad)', limit: 'var(--s7)', unsupported: 'var(--text-3)' };
const ENTITY_LABEL: Record<string, string> = { email: 'Email', phone: 'Phone', url: 'URL', domain: 'Domain', ip: 'IP', iban: 'IBAN', card: 'Card', btc: 'BTC', eth: 'ETH', person: 'Person' };

function InsightRow({ ins, cid }: { ins: Insight; cid: string }) {
  const nav = useNavigate();
  const Icon = ins.level === 'alert' ? ShieldAlert : ins.level === 'warn' ? TriangleAlert : Info;
  return (
    <div className={`insight ${ins.level}`}>
      <Icon size={16} className="ic" />
      <div className="grow">
        <div className="t">{ins.title}</div>
        <div className="muted small">{ins.detail}</div>
      </div>
      {ins.action && <button className="btn sm" onClick={() => nav(actionHref(cid, ins.action!))}>Show <ArrowRight size={13} /></button>}
    </div>
  );
}

export default function Overview() {
  const cid = useCaseId();
  const nav = useNavigate();
  const { data: o, isLoading, error } = useQuery({ queryKey: qk.sub(cid, 'overview'), queryFn: () => api.overview(cid) });
  const [showAll, setShowAll] = useState(false);
  const shell = useShell();
  const wb = useWorkbench();
  const emenu = useEntityMenu();
  const go = (f: Parameters<typeof analyseHref>[1]) => nav(analyseHref(cid, f));

  if (error) return <div className="page"><ErrorBox error={error} /></div>;
  if (isLoading || !o) {
    return (
      <div className="page">
        <div className="tiles">{Array.from({ length: 6 }, (_, i) => <div key={i} className="card tile"><Skeleton h={12} w="50%" /><Skeleton h={26} w="70%" style={{ marginTop: 8 }} /></div>)}</div>
        <div className="ov-grid">{Array.from({ length: 3 }, (_, i) => <div key={i} className="card card-b"><Skeleton h={220} /></div>)}</div>
      </div>
    );
  }
  if (!o.totals.items) {
    return (
      <div className="page"><div className="card" style={{ marginTop: 40 }}>
        <Empty icon={<HardDrive size={22} />} title="This case has no processed evidence yet" action={<button className="btn primary" onClick={() => shell.openProcessor(wb?.caseInfo?.path)}><Boxes size={15} /> Add evidence in Case Processor</button>}>
          Evidence folders are added and processed in Case Processor. When processing finishes, press F5 here to refresh.
        </Empty>
      </div></div>
    );
  }
  const t = o.totals;
  const tiles = [
    { l: 'Items', v: fmtNum(t.items), sub: `${fmtNum(t.files)} files · ${fmtNum(t.folders)} folders`, icon: Files, f: {} },
    { l: 'Data indexed', v: fmtBytes(t.bytes), sub: `${fmtNum(t.containers)} containers expanded`, icon: Database, f: { filters: { in_archive: true } } },
    { l: 'Emails', v: fmtNum(t.emails), sub: 'messages parsed', icon: Mail, f: { filters: { category: ['Email'] } } },
    { l: 'Artifacts', v: fmtNum(t.artifacts), sub: 'chats, web, GPS, events', icon: Layers, href: 'artifacts' },
    { l: 'Entities', v: fmtNum(t.entities), sub: 'emails, phones, IBANs…', icon: Fingerprint, href: 'entities' },
    { l: 'Duplicates', v: fmtNum(t.duplicates), sub: `${fmtNum(t.near_dup_groups)} near-dup groups · ${fmtNum(t.tagged)} tagged`, icon: CopyCheck, f: { q: 'dup:yes' } },
  ];
  // group totals for the category chart (colour = group identity)
  const cats = [...o.by_category].sort((a, b) => b.count - a.count);
  const groupTotals = GROUPS.map(([g]) => ({ g, n: o.by_category.filter((c) => c.group === g).reduce((s, c) => s + c.count, 0) })).filter((x) => x.n);

  return (
    <div className="page">
      <div className="page-h"><h1>Case overview</h1><span className="sub">Everything indexed in this case at a glance — click any figure to drill in.</span></div>
      <div className="tiles">
        {tiles.map((x) => (
          <div key={x.l} className={`card tile ${'href' in x || 'f' in x ? 'clickable' : ''}`} onClick={() => ('href' in x && x.href ? nav(`/cases/${cid}/${x.href}`) : 'f' in x && x.f ? go(x.f) : undefined)}>
            <div className="l"><x.icon size={13} />{x.l}</div>
            <div className="v">{x.v}</div>
            <div className="faint tiny ellipsis">{x.sub}</div>
          </div>
        ))}
      </div>

      <div className="ov-grid">
        <div className="card" style={{ gridRow: 'span 2' }}>
          <div className="card-h">Categories <span className="sub">items per category</span></div>
          <div className="card-b">
            <div className="legend" style={{ marginBottom: 10 }}>
              {groupTotals.map(({ g, n }) => <span key={g} className="li" onClick={() => go({ filters: { group: [g] } })}><span className="sw" style={{ background: groupColor(g) }} />{g} <b style={{ color: 'var(--text)' }}>{fmtNum(n)}</b></span>)}
            </div>
            <BarList labelWidth={150}
              data={cats.map((c) => ({ key: c.category, title: `${c.category} (${c.group})`, label: <><CategoryIcon category={c.category} size={12} boxed={false} />{c.category}</>, value: c.count, color: categoryColor(c.category), extra: fmtBytes(c.bytes) }))}
              onClick={(d) => go({ filters: { category: [d.key] } })} />
          </div>
        </div>

        <div className="card span-2">
          <div className="card-h">Insights <span className="sub">auto-generated leads</span></div>
          <div className="card-b">
            {o.insights.length ? (showAll ? o.insights : o.insights.slice(0, 6)).map((ins, i) => <InsightRow key={i} ins={ins} cid={cid} />) : <div className="faint">No notable findings yet.</div>}
            {o.insights.length > 6 && <button className="btn ghost sm" style={{ marginTop: 8 }} onClick={() => setShowAll(!showAll)}>{showAll ? 'Show fewer' : `Show all ${o.insights.length} insights`}</button>}
          </div>
        </div>

        <div className="card">
          <div className="card-h">Activity by year <span className="sub">document date, else modified</span></div>
          <div className="card-b">
            <Columns data={o.by_year.map((y) => ({ key: String(y.year), label: String(y.year), value: y.count }))}
              onClick={(k) => go({ filters: { date_from: `${k}-01-01`, date_to: `${k}-12-31` } })} />
          </div>
        </div>
        <div className="card">
          <div className="card-h">Processing status</div>
          <div className="card-b">
            <StackBar data={o.by_status.map((s) => ({ key: s.value, label: s.label ?? s.value, value: s.count, color: STATUS_COLOR[s.value] ?? 'var(--text-3)' }))}
              onClick={(k) => go({ filters: { status: [k] } })} />
            <div className="section-title" style={{ margin: '18px 0 8px' }}>Custodians</div>
            <BarList data={o.by_custodian.map((c) => ({ key: c.value, label: c.label ?? (c.value || '(none)'), value: c.count, color: 'var(--s1)' }))}
              onClick={(d) => go({ filters: { custodian: [d.key] } })} />
          </div>
        </div>

        <div className="card">
          <div className="card-h"><Mail size={14} /> Top email senders</div>
          <div className="card-b">
            {o.top_senders.length ? <BarList labelWidth={170} data={o.top_senders.map((s) => ({ key: s.address, title: s.address, label: <span title={s.address}>{s.name || s.address}</span>, value: s.count, color: 'var(--s1)' }))}
              onClick={(d) => go({ filters: { category: ['Email'], from: [d.key] } })} /> : <div className="faint">No email in this case.</div>}
          </div>
        </div>
        <div className="card">
          <div className="card-h"><Fingerprint size={14} /> Top entities <span className="sub">by distinct items</span></div>
          <div className="card-b">
            <div onContextMenu={(ev) => {
              const row = (ev.target as HTMLElement).closest('[data-key]') as HTMLElement | null;
              const e = row && o.top_entities.find((x) => `${x.type}:${x.value}` === row.dataset.key);
              if (e) emenu(ev, e);
            }}>
            <BarList labelWidth={190} data={o.top_entities.map((e) => ({ key: `${e.type}:${e.value}`, title: `${ENTITY_LABEL[e.type] ?? e.type}: ${e.display}`, label: <><span className="badge" style={{ height: 16, fontSize: 10 }}>{ENTITY_LABEL[e.type] ?? e.type}</span><span className="ellipsis">{e.display}</span></>, value: e.items, color: 'var(--s1)' }))}
              onClick={(d) => { const e = o.top_entities.find((x) => `${x.type}:${x.value}` === d.key); if (e?.id) go({ filters: { entity: [e.id] } }); else nav(`/cases/${cid}/entities?type=${e?.type}&q=${encodeURIComponent(e?.value || '')}`); }} />
            </div>
          </div>
        </div>
        <div className="card">
          <div className="card-h"><Boxes size={14} /> File types <span className="sub">top extensions</span></div>
          <div className="card-b">
            <BarList data={o.top_ext.map((e) => ({ key: e.value, label: <span className="mono">.{e.value || '(none)'}</span>, value: e.count, color: 'var(--s1)' }))}
              onClick={(d) => go({ filters: { ext: [d.key] } })} />
          </div>
        </div>
        <div className="card" style={{ display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
          <div className="card-b col">
            <div className="row"><Tag size={14} /> <b>{fmtNum(t.tagged)}</b> tagged items</div>
            <div className="row"><Folder size={14} /> <b>{fmtNum(t.containers)}</b> containers (archives, mailboxes, emails with attachments)</div>
            <div className="row" style={{ marginTop: 6, gap: 8 }}>
              <button className="btn sm" onClick={() => nav(`/cases/${cid}/tags`)}>Tags & export</button>
              <button className="btn sm" onClick={() => nav(`/cases/${cid}/keywords`)}>Keyword lists</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
