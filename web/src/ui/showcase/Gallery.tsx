import { useState } from 'react';
import type { ReactNode } from 'react';
import { Copy, Download, FolderOpen, Inbox, Plus, Tag, Trash2 } from 'lucide-react';
import {
  Avatar, AvatarStack, Badge, Button, Card, Checkbox, ChecklistItem, Chip, ContextMenu, Dialog, EmptyState, HatchBarPair,
  IconButton, LineChart, ListRow, MenuButton, MiniBars, PillSelect, PillTabs, ProgressLine, RingProgress, RowList,
  SearchField, SegmentBars, SegmentedPillBar, Skeleton, SkeletonGroup, StatNumber, Stepper, StripedProgress, TaskTree,
  Toast, Toggle, Tooltip, useToast,
} from '../index';
import type { StatusTone } from '../index';

function Sec({ title, children, span = 1 }: { title: string; children: ReactNode; span?: 1 | 2 | 3 }) {
  return (
    <Card title={title} headingLevel={3} className={`sc-g__card sc-g__span${span}`} gap={16}>
      {children}
    </Card>
  );
}

const TONES: StatusTone[] = ['success', 'warn', 'alert', 'info', 'lavender', 'neutral', 'dark'];

export function Gallery() {
  const toast = useToast();
  const [dlg, setDlg] = useState(false);
  const [tab, setTab] = useState('all');
  const [sel, setSel] = useState('weekly');
  const [on, setOn] = useState(true);
  const [chk, setChk] = useState(true);
  const [filters, setFilters] = useState(['Ravi Mehta', 'E-mail', 'Has hits']);
  const [step, setStep] = useState(2);
  const [done, setDone] = useState(false);
  const [row, setRow] = useState('b');

  return (
    <div className="sc-g">
      <div className="sc-g__intro">
        <h1 className="ui-display-l">Components</h1>
        <p className="ui-muted">Every primitive in <code className="ui-mono">web/src/ui</code>, live in the current theme.</p>
      </div>
      <div className="sc-g__grid">
        <Sec title="Buttons">
          <div className="sc-g__row">
            <Button variant="primary" leadingIcon={<Plus />}>New case</Button>
            <Button variant="accent">Start processing</Button>
            <Button>Secondary</Button>
            <Button variant="ghost">Ghost</Button>
            <Button variant="danger" leadingIcon={<Trash2 />}>Delete</Button>
            <Button loading>Saving</Button>
          </div>
          <div className="sc-g__row">
            <IconButton label="Open" />
            <IconButton glyph="prev" variant="outline" label="Previous" />
            <IconButton glyph="next" variant="outline" label="Next" />
            <IconButton glyph="more" variant="ghost" label="More" />
            <IconButton glyph="add" variant="solid" label="Add" />
            <IconButton glyph="search" variant="accent" label="Search" />
            <IconButton glyph="filter" variant="card" label="Filter" pressed />
            <Tooltip content="Copies the SHA-256 hash">
              <IconButton icon={<Copy size={17} />} variant="soft" label="Copy hash" title="" />
            </Tooltip>
          </div>
        </Sec>

        <Sec title="Badges & chips">
          <div className="sc-g__row">
            {TONES.map((t) => <Badge key={t} tone={t}>{t}</Badge>)}
          </div>
          <div className="sc-g__row">
            {TONES.map((t) => <Badge key={t} tone={t} variant="soft" dot>{t}</Badge>)}
          </div>
          <div className="sc-g__row">
            <Chip>1h 12m</Chip>
            <Chip tone="cyan" icon={<Download />}>13:00 - 13:45</Chip>
            <Chip tone="dark" dot="lavender">26h active</Chip>
            <Chip tone="outline" dot="orange">10h pause</Chip>
            <Chip tone="lime">Done</Chip>
          </div>
          <div className="sc-g__row">
            {filters.map((f) => (
              <Chip key={f} tone="neutral" size="sm" onRemove={() => setFilters(filters.filter((x) => x !== f))}>{f}</Chip>
            ))}
            <Chip tone="outline" size="sm" selected={false} onClick={() => setFilters(['Ravi Mehta', 'E-mail', 'Has hits'])}>Reset</Chip>
          </div>
        </Sec>

        <Sec title="Avatars">
          <div className="sc-g__row">
            {['Ravi Mehta', 'Laura Finch', 'Sam Okoro', 'Priya Nair', 'Daniel Cho', 'ravi.mehta@harbour-logistics.example', 'Ananya Rao', 'Tomás García'].map((n) => (
              <Avatar key={n} name={n} size="lg" />
            ))}
          </div>
          <div className="sc-g__row">
            <AvatarStack people={[{ name: 'Ravi Mehta' }, { name: 'Laura Finch' }, { name: 'Sam Okoro' }, { name: 'Priya Nair' }, { name: 'Daniel Cho' }, { name: 'Ananya Rao' }]} size="md" />
            <Avatar name="Laura Finch" size="md" status="lime" />
            <Avatar name="Sam Okoro" size="xl" />
          </div>
        </Sec>

        <Sec title="Tabs, select, search, toggles">
          <PillTabs aria-label="Scope" value={tab} onChange={setTab} items={[{ id: 'all', label: 'All', count: 366 }, { id: 'mail', label: 'E-mail', count: 231 }, { id: 'docs', label: 'Documents' }, { id: 'img', label: 'Images' }]} />
          <div className="sc-g__row">
            <PillTabs aria-label="Range" variant="dark" size="sm" defaultValue="w" items={[{ id: 'd', label: 'Day' }, { id: 'w', label: 'Week' }, { id: 'm', label: 'Month' }]} />
            <PillTabs aria-label="Day" variant="outline" size="sm" defaultValue="wed" items={[{ id: 'mon', label: 'Mon' }, { id: 'tue', label: 'Tue' }, { id: 'wed', label: 'Wed' }]} />
            <PillSelect label="Period" value={sel} onChange={setSel} options={[{ value: 'daily', label: 'Daily' }, { value: 'weekly', label: 'Weekly' }, { value: 'monthly', label: 'Monthly' }]} />
          </div>
          <SearchField placeholder="Search items, people, hashes…" shortcut="Ctrl K" />
          <div className="sc-g__row">
            <SearchField variant="soft" size="sm" placeholder="Filter tree" />
            <SearchField variant="filled" size="sm" placeholder="Find in list" />
          </div>
          <Toggle label="OCR scanned images" description="Tesseract, English + Hindi" checked={on} onChange={setOn} />
          <div className="sc-g__row">
            <Checkbox label="Include deleted files" checked={chk} onChange={setChk} />
            <Checkbox label="Partial" indeterminate />
            <Checkbox shape="circle" label="Reviewed" checked={chk} onChange={setChk} />
            <Toggle aria-label="Compact" size="sm" defaultChecked={false} />
          </div>
        </Sec>

        <Sec title="Stepper" span={2}>
          <Stepper
            current={step}
            onStepClick={setStep}
            steps={[
              { id: 'case', label: 'Case details' },
              { id: 'src', label: 'Evidence sources' },
              { id: 'opt', label: 'Options', hint: 'OCR, hashing, carving' },
              { id: 'rev', label: 'Review' },
              { id: 'run', label: 'Process' },
            ]}
          />
          <div className="sc-g__row">
            <Button size="sm" onClick={() => setStep(Math.max(0, step - 1))}>Back</Button>
            <Button size="sm" variant="primary" onClick={() => setStep(Math.min(4, step + 1))}>Continue</Button>
          </div>
        </Sec>

        <Sec title="Stat numbers">
          <div className="sc-g__row sc-g__row--end">
            <StatNumber value="366" label="items" />
            <StatNumber value="70.4" unit="GB" size="l" delta={{ value: '−2.4 GB', caption: 'since Oct 1', tone: 'positive' }} />
            <StatNumber value="146" size="l" weight="regular" delta={{ value: '+14', tone: 'positive' }} />
            <StatNumber value="1,204" size="m" label="duplicates" sparkline={[4, 6, 5, 8, 7, 9, 12]} />
          </div>
        </Sec>

        <Sec title="Distribution & progress" span={2}>
          <SegmentedPillBar aria-label="Processing status" segments={[{ label: 'OK', value: 59 }, { label: 'Encrypted', value: 25 }, { label: 'Damaged', value: 16 }, { label: 'Unsupported', value: 0 }]} onSegmentClick={() => toast.show({ title: 'Filter applied', tone: 'info' })} />
          <div className="sc-g__cols">
            <div className="sc-g__stack">
              <ProgressLine label="Goals reached" value={18} max={24} />
              <ProgressLine label="Training hours" value={14.5} max={18} tone="lavender" valueText="14.5 / 18 h" />
              <ProgressLine label="Messages answered" value={31} max={35} tone="dark" />
            </div>
            <div className="sc-g__stack">
              <StripedProgress value={82} />
              <StripedProgress value={46} tone="lime" />
              <StripedProgress animated label="Indexing" />
            </div>
          </div>
        </Sec>

        <Sec title="Ring">
          <div className="sc-g__row" style={{ justifyContent: 'space-around' }}>
            <RingProgress value={1120} max={1500} size={160}>
              <StatNumber value="1120" size="m" />
              <span className="ui-muted ui-small">items today</span>
            </RingProgress>
            <RingProgress value={34} size={110} thickness={10} tone="lavender" ticks={false} />
          </div>
        </Sec>

        <Sec title="Bars">
          <MiniBars aria-label="Per day" reference={4} data={[{ label: 'S', value: 0, state: 'ghost' }, { label: 'M', value: 6 }, { label: 'T', value: 5 }, { label: 'W', value: 4 }, { label: 'T', value: 6.5 }, { label: 'F', value: 7.2, state: 'highlight', valueLabel: '1h 12m' }, { label: 'S', value: 0, state: 'ghost' }]} onBarClick={(b) => toast.show({ title: `${b.label}: ${b.value}`, tone: 'neutral' })} />
          <HatchBarPair left={{ label: 'Processed', valueText: '300', amount: 300 }} right={{ label: 'Remaining', valueText: '66', amount: 66 }} height={44} />
        </Sec>

        <Card variant="dark" title="Segment bars (dark card)" headingLevel={3} className="sc-g__card">
          <SegmentBars height={150} max={15} yTicks={[0, 5, 10, 15]} data={[{ label: 'Ravi Mehta', value: 14, avatar: { name: 'Ravi Mehta' } }, { label: 'Laura Finch', value: 11, avatar: { name: 'Laura Finch' } }, { label: 'Sam Okoro', value: 6, tone: 'muted', avatar: { name: 'Sam Okoro' } }]} onColumnClick={(c) => toast.show({ title: c.label, description: `${c.value} hits`, tone: 'info' })} />
        </Card>

        <Sec title="Line chart" span={2}>
          <LineChart
            labels={['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']}
            defaultSelectedIndex={3}
            series={[
              { id: 'in', label: 'Inbound', tone: 'lavender', data: [12, 18, 15, 22, 19, 9, 6] },
              { id: 'out', label: 'Outbound', tone: 'cyan', data: [8, 11, 14, 10, 16, 7, 3] },
            ]}
            height={170}
          />
        </Sec>

        <Sec title="List rows" span={2}>
          <RowList aria-label="Example rows">
            <ListRow title="RE: shipment to Jebel Ali.eml" badge={<Badge tone="success">OK</Badge>} metrics={['48 KB', 'Nov 02']} secondary="E-mail › Inbox · 2 attachments" tertiary="Sam Okoro" status="Reviewed" selected={row === 'a'} onClick={() => setRow('a')} />
            <ListRow title="Q3-ledger.xlsx" badge={<Badge tone="warn">Encrypted</Badge>} metrics={['864 KB', <><span className="sc-dot" />7 hits</>]} secondary="Spreadsheets › Finance" tertiary="Laura Finch" selected={row === 'b'} onClick={() => setRow('b')} warning={{ text: 'Encrypted · extension mismatch', trailing: '7 hits' }} />
            <ListRow dense title="backup_2024.zip" badge={<Badge tone="alert" size="sm">Damaged</Badge>} metrics={['210 MB']} secondary="Archives · CRC error in 3 entries" selected={row === 'c'} onClick={() => setRow('c')} warning={{ text: 'Damaged · partial extraction', tone: 'alert' }} />
          </RowList>
        </Sec>

        <Sec title="Checklist & tasks">
          <div className="sc-g__stack" style={{ gap: 0 }}>
            <ChecklistItem title="Verify invoice totals" meta="Nov 26, 11:00" person={{ name: 'Sam Okoro' }} done />
            <ChecklistItem title="Check 92 encrypted items" meta="Nov 26, 13:00" person={{ name: 'Ravi Mehta' }} done={done} onToggle={setDone} />
          </div>
          <TaskTree
            mode="status"
            groups={[{
              id: 'job', title: 'Processing job', iconTone: 'lavender', icon: <FolderOpen />, progress: 0.62, duration: '4h 05m',
              children: [
                { id: 's', title: 'Scan', status: 'done', duration: '12m' },
                { id: 'p', title: 'Process', status: 'active', meta: '41 items/s', duration: '3h 40m' },
                { id: 'f', title: 'Finalise', status: 'pending' },
                { id: 'e', title: 'Carve unallocated', status: 'error', meta: 'Image is truncated' },
              ],
            }]}
          />
        </Sec>

        <Sec title="Empty & loading">
          <EmptyState icon={<Inbox />} title="No items match" description="Try removing a filter or widening the date range." actions={<Button size="sm">Clear filters</Button>} size="sm" />
          <SkeletonGroup>
            <div className="sc-g__row">
              <Skeleton variant="circle" />
              <div style={{ flex: 1 }}><Skeleton lines={2} /></div>
              <Skeleton variant="pill" />
            </div>
          </SkeletonGroup>
        </Sec>

        <Sec title="Overlays">
          <div className="sc-g__row">
            <Button onClick={() => setDlg(true)}>Open dialog</Button>
            <MenuButton
              label="Item actions"
              variant="soft"
              items={[
                { type: 'label', label: 'Item' },
                { id: 'open', label: 'Open', icon: <FolderOpen />, shortcut: 'Enter' },
                { id: 'tag', label: 'Add tag…', icon: <Tag />, shortcut: 'T' },
                { id: 'copy', label: 'Copy hash', icon: <Copy />, shortcut: 'Ctrl+C' },
                { id: 'rev', label: 'Reviewed', checked: true },
                { type: 'separator' },
                { id: 'del', label: 'Remove from case', icon: <Trash2 />, danger: true },
              ]}
              onAction={(id) => toast.show({ title: `Action: ${id}` })}
            />
            <Button variant="ghost" onClick={() => toast.show({ title: 'Export finished', description: 'report.pdf saved to Exports', tone: 'success', action: { label: 'Open', onClick: () => {} } })}>Toast</Button>
            <Button variant="ghost" onClick={() => toast.show({ title: 'Processing failed', description: 'Image E01 segment 3 is missing', tone: 'alert' })}>Alert toast</Button>
          </div>
          <ContextMenu items={[{ id: 'a', label: 'Open in new window' }, { id: 'b', label: 'Copy path' }, { type: 'separator' }, { id: 'c', label: 'Exclude', danger: true }]} onAction={(id) => toast.show({ title: `Context: ${id}` })}>
            <div className="sc-g__ctx" tabIndex={0}>Right-click (or Shift+F10) here</div>
          </ContextMenu>
          <Toast title="Case saved" description="All changes are stored locally" tone="success" onClose={() => {}} />
        </Sec>
      </div>

      <Dialog
        open={dlg}
        onClose={() => setDlg(false)}
        title="Remove evidence source?"
        description="RM-LAPTOP.E01 and its 142 extracted items will be removed from Operation Silver Harbour. The image file on disk is not touched."
        footer={<><Button onClick={() => setDlg(false)}>Cancel</Button><Button variant="danger" onClick={() => setDlg(false)}>Remove source</Button></>}
      >
        <Toggle label="Also remove tags and notes" defaultChecked />
      </Dialog>
    </div>
  );
}
