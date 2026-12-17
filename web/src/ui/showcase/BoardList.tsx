import { useState } from 'react';
import {
  ArrowDown, Box, FileSpreadsheet, Fingerprint, FolderTree, HardDrive, LayoutGrid, Lightbulb, ListFilter, NotebookPen,
  ScanSearch, ScrollText, Search, Smartphone, Tag, UsersRound,
} from 'lucide-react';
import {
  Badge, Button, Card, Chip, EmptyState, IconButton, ListRow, NavTree, PillTabs, RowList, SearchField, SignalBars,
} from '../index';
import type { StatusTone } from '../index';
import { LIST_ITEMS } from './data';

const BADGE: Record<string, { tone: StatusTone; text: string; variant: 'solid' | 'soft' }> = {
  ok: { tone: 'success', text: 'OK', variant: 'solid' },
  encrypted: { tone: 'warn', text: 'Encrypted', variant: 'solid' },
  damaged: { tone: 'alert', text: 'Damaged', variant: 'solid' },
  unsupported: { tone: 'neutral', text: 'Unsupported', variant: 'solid' },
};

const signal = (hits: number) => {
  const level = hits >= 5 ? 4 : hits >= 3 ? 3 : hits >= 1 ? 2 : 1;
  return <SignalBars level={level} label={`Relevance ${level} of 4`} />;
};


/** ref3 — clean sidebar with tree + list rows + elevated selection. */
export function BoardList() {
  const [nav, setNav] = useState('overview');
  const [sel, setSel] = useState('r2');
  const [tab, setTab] = useState('meta');
  const item = LIST_ITEMS.find((i) => i.id === sel) ?? LIST_ITEMS[1];

  return (
    <div className="sc-b3">
      <div className="sc-b3__window">
        <aside className="sc-b3__side">
          <div className="sc-b3__brand">
            <span className="sc-b3__logo" aria-hidden="true"><ScanSearch size={20} strokeWidth={2.4} /></span>
            Case Analyser
          </div>
          <SearchField variant="soft" placeholder="Search" label="Search navigation" />
          <NavTree
            aria-label="Case navigation"
            value={nav}
            onSelect={(id) => setNav(id)}
            sections={[
              {
                items: [
                  {
                    id: 'overview', label: 'Overview', icon: <LayoutGrid />,
                    children: [
                      { id: 'summary', label: 'Summary' },
                      { id: 'timeline', label: 'Timeline' },
                      { id: 'comms', label: 'Communications' },
                      { id: 'keywords', label: 'Keywords', count: 24 },
                    ],
                  },
                  { id: 'analyse', label: 'Analyse', icon: <ScanSearch /> },
                  { id: 'files', label: 'File tree', icon: <FolderTree /> },
                  { id: 'entities', label: 'Entities', icon: <Fingerprint />, count: 412 },
                  { id: 'artifacts', label: 'Artifacts', icon: <Box /> },
                  { id: 'insights', label: 'Insights', icon: <Lightbulb />, count: 6 },
                ],
              },
              {
                label: 'Evidence & custodians',
                items: [
                  { id: 'sources', label: 'Evidence sources', icon: <HardDrive />, count: 4 },
                  { id: 'custodians', label: 'Custodians', icon: <UsersRound />, count: 3 },
                  { id: 'devices', label: 'Devices', icon: <Smartphone />, count: 5 },
                  { id: 'tags', label: 'Tags', icon: <Tag />, count: 12 },
                ],
              },
              {
                label: 'Personal',
                items: [
                  { id: 'notes', label: 'Notes', icon: <NotebookPen /> },
                  { id: 'audit', label: 'Audit log', icon: <ScrollText /> },
                ],
              },
            ]}
          />
        </aside>

        <section className="sc-b3__list" aria-label="Items">
          <header className="sc-b3__list-head">
            <button type="button" className="sc-b3__sort">Items <ArrowDown size={15} /></button>
            <span className="ui-muted ui-small">366 · sorted by relevance</span>
            <Button variant="ghost" size="sm" leadingIcon={<ListFilter />} style={{ marginLeft: 'auto' }}>Filters</Button>
            <IconButton label="Search items" icon={<Search size={18} />} variant="ghost" size="sm" />
          </header>
          <RowList aria-label="Items" className="sc-b3__rows">
            {LIST_ITEMS.map((r) => {
              const b = BADGE[r.status];
              const w = 'warning' in r ? r : null;
              return (
                <ListRow
                  key={r.id}
                  title={r.title}
                  badge={<Badge tone={b.tone} variant={b.variant}>{b.text}</Badge>}
                  adornment={signal(r.hits)}
                  metrics={[r.size, <><span className="sc-dot" />{r.hits} hits</>]}
                  secondary={r.path}
                  tertiary={r.who}
                  status={'note' in r ? r.note : undefined}
                  selected={sel === r.id}
                  onClick={() => setSel(r.id)}
                  warning={w ? { text: w.warning, trailing: w.trailing } : undefined}
                />
              );
            })}
          </RowList>
        </section>

        <div className="sc-b3__detail-wrap">
          <Card variant="floating" className="sc-b3__detail" gap={18}>
            <div className="sc-b3__dhead">
              <span className="sc-b3__ficon" aria-hidden="true"><FileSpreadsheet size={22} /></span>
              <div className="sc-b3__dtitle">
                <h2>{item.title}</h2>
                <span className="ui-muted ui-small">{item.path} · {item.who}</span>
              </div>
              <IconButton glyph="more" label="Item actions" variant="soft" size="sm" />
              <IconButton glyph="close" label="Close detail" variant="soft" size="sm" />
            </div>
            <PillTabs
              aria-label="Item detail"
              fill
              value={tab}
              onChange={setTab}
              items={[
                { id: 'preview', label: 'Preview' },
                { id: 'meta', label: 'Metadata' },
                { id: 'entities', label: 'Entities', count: 9 },
                { id: 'hex', label: 'Hex' },
              ]}
            />
            {tab === 'meta' ? (
              <>
                <dl className="sc-b3__kv">
                  {[
                    ['Size', '864 KB (884,736 bytes)'],
                    ['Modified', '02 Nov 2024, 02:14'],
                    ['Signature', 'ZIP container (OOXML)'],
                    ['Extension', '.xlsx — mismatch: encrypted CFB'],
                    ['MD5', '9b1f…c04e'],
                    ['SHA-256', 'e3a7…91d2'],
                  ].map(([k, v]) => (
                    <div key={k}>
                      <dt>{k}</dt>
                      <dd className={k.startsWith('SHA') || k === 'MD5' ? 'ui-mono' : undefined}>{v}</dd>
                    </div>
                  ))}
                </dl>
                <div className="sc-b3__chips">
                  <span className="ui-micro ui-muted">Keyword hits</span>
                  <div>
                    <Chip>Jebel Ali</Chip>
                    <Chip>offshore</Chip>
                    <Chip>invoice 011</Chip>
                    <Chip tone="neutral">+4</Chip>
                  </div>
                </div>
                <EmptyState
                  variant="card"
                  size="sm"
                  icon={<FileSpreadsheet />}
                  title="Preview unavailable"
                  description="The workbook is password-protected. Try the case password list or mark it for manual review."
                  actions={<><Button variant="primary" size="sm">Try password list</Button><Button size="sm">Mark for review</Button></>}
                />
              </>
            ) : (
              <EmptyState size="sm" title={`${tab[0].toUpperCase()}${tab.slice(1)}`} description="Content for this tab." />
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}
