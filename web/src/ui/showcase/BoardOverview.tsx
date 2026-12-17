import { useState } from 'react';
import {
  Bell, CalendarDays, ChevronDown, ChevronUp, FileText, LayoutGrid, Mail, MessageCircle, ScanSearch, UserRound, Users,
} from 'lucide-react';
import {
  AvatarStack, Card, ChecklistItem, IconButton, IconRail, LineChart, MiniBars, ProgressLine, RingProgress, SearchField,
  SegmentedPillBar, StatNumber, WeekCalendar,
} from '../index';
import { CASE, CUSTODIANS, INSIGHTS, STATUS } from './data';

const RAIL = [
  { id: 'overview', icon: <LayoutGrid />, label: 'Overview' },
  { id: 'custodians', icon: <UserRound />, label: 'Custodians' },
  { id: 'mail', icon: <Mail />, label: 'E-mails', count: 3 },
  { id: 'chat', icon: <MessageCircle />, label: 'Communications' },
  { id: 'alerts', icon: <Bell />, label: 'Alerts', count: 3 },
  { id: 'timeline', icon: <CalendarDays />, label: 'Timeline' },
  { id: 'reports', icon: <FileText />, label: 'Reports' },
  { id: 'team', icon: <Users />, label: 'Team' },
];

/** ref1 — soft dashboard cards, dark rail, floating cards. */
export function BoardOverview() {
  const [rail, setRail] = useState('overview');
  const [insights, setInsights] = useState(INSIGHTS);
  const [openGroup, setOpenGroup] = useState('Laura Finch');
  const done = insights.filter((i) => i.done).length;

  return (
    <div className="sc-b1">
      <div className="sc-b1__stage">
      <div className="sc-b1__frame">
        <IconRail
          className="sc-b1__rail"
          aria-label="Case Examiner"
          items={RAIL}
          value={rail}
          onChange={setRail}
          logo={<ScanSearch size={30} strokeWidth={2.4} />}
        />
        <div className="sc-b1__main">
          <div className="sc-b1__top">
            <div>
              <h1 className="ui-display-xl sc-b1__title">{CASE.name}</h1>
              <p className="sc-b1__sub">{CASE.ref} · 4 evidence sources · last processed Nov 26, 14:02</p>
            </div>
            <SearchField className="sc-b1__search" placeholder="Search" label="Search this case" />
          </div>
          <div className="sc-b1__status">
            <SegmentedPillBar aria-label="Processing status" segments={STATUS} className="sc-b1__pills" />
            <div className="sc-b1__items">
              <div className="sc-b1__items-label">
                <span className="sc-b1__items-ic"><FileText size={17} strokeWidth={1.8} /></span>
                Items
              </div>
              <StatNumber value="366" size="hero" aria-label="366 items" />
            </div>
          </div>

          <div className="sc-b1__grid">
            {/* custodian "photo" card */}
            <Card padding="none" className="sc-b1__person" aria-label="Lead custodian">
              <div className="sc-b1__portrait" aria-hidden="true">RM</div>
              <div className="sc-b1__person-foot ui-surface-dark">
                <div>
                  <div className="sc-b1__person-name">Ravi Mehta</div>
                  <div className="sc-b1__person-role">Primary custodian</div>
                </div>
                <span className="sc-b1__person-chip">142 items</span>
              </div>
            </Card>

            <Card title="E-mails" action={<IconButton label="Open e-mails" />}>
              <StatNumber value="231" size="l" label={<>e-mails sent<br />this week</>} labelPosition="right" />
              <MiniBars
                aria-label="E-mails per day"
                height={104}
                reference={30}
                data={[
                  { label: 'S', title: 'Sunday', value: 0, state: 'ghost' },
                  { label: 'M', title: 'Monday', value: 34 },
                  { label: 'T', title: 'Tuesday', value: 28 },
                  { label: 'W', title: 'Wednesday', value: 22 },
                  { label: 'T', title: 'Thursday', value: 40 },
                  { label: 'F', title: 'Friday', value: 48, state: 'highlight', valueLabel: '48 sent' },
                  { label: 'S', title: 'Saturday', value: 0, state: 'ghost' },
                ]}
              />
            </Card>

            <Card title="Processed" action={<IconButton label="Open processing report" />}>
              <div className="sc-b1__ring">
                <RingProgress value={300} max={366} size={170} label="Items processed">
                  <StatNumber value="300" size="l" />
                  <span className="sc-b1__ring-cap">of 366 items</span>
                </RingProgress>
              </div>
              <div className="sc-b1__legend">
                {[
                  ['Documents', '112', 'var(--lavender)'],
                  ['Images', '131', 'var(--lime)'],
                  ['Other', '57', 'var(--ink)'],
                ].map(([l, v, c]) => (
                  <div key={l}>
                    <span className="sc-b1__legend-l"><i style={{ background: c }} />{l}</span>
                    <span className="sc-b1__legend-v ui-tnum">{v}</span>
                  </div>
                ))}
              </div>
            </Card>

            <Card className="sc-b1__col4" title="Reviewed" subtitle="Mark items as reviewed daily" action={<StatNumber value="34%" size="l" />}>
              <SegmentedPillBar
                aria-label="Review progress"
                labelStyle="tick"
                height={42}
                minPillWidth={42}
                segments={[
                  { label: '34%', value: 34, style: 'lime', inside: 'Reviewed', minWidth: 92 },
                  { label: '9%', value: 9, style: 'dot' },
                  { label: '57%', value: 57, style: 'hatch', inside: '' },
                ]}
              />
              <Card
                variant="dark"
                stacked
                className="sc-b1__followups"
                title="Insights"
                headingLevel={3}
                action={<span className="sc-b1__count ui-tnum">{done}/{insights.length}</span>}
                gap={6}
              >
                {insights.map((it) => (
                  <ChecklistItem
                    key={it.id}
                    title={it.title}
                    meta={it.meta}
                    person={{ name: it.who }}
                    done={it.done}
                    toggleLabel={`Mark “${it.title}” as ${it.done ? 'not reviewed' : 'reviewed'}`}
                    onToggle={(d) => setInsights((xs) => xs.map((x) => (x.id === it.id ? { ...x, done: d } : x)))}
                  />
                ))}
              </Card>
            </Card>

            <Card className="sc-b1__groups" title="Custodians" action={<span className="ui-muted">3 active</span>}>
              <ul className="sc-b1__glist">
                {CUSTODIANS.map((c) => {
                  const open = openGroup === c.name;
                  return (
                    <li key={c.name}>
                      <button type="button" aria-expanded={open} onClick={() => setOpenGroup(open ? '' : c.name)}>
                        <span>{c.name}</span>
                        <span className="ui-muted ui-tnum">{c.items} items</span>
                        {open ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                      </button>
                      {open && (
                        <div className="sc-b1__gopen">
                          <AvatarStack people={[{ name: c.name }, { name: 'Priya Nair' }, { name: 'Daniel Cho' }]} size="md" label="Reviewers" />
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            </Card>

            <Card className="sc-b1__cal" padding="sm">
              <WeekBlock />
            </Card>
          </div>
        </div>
      </div>

      {/* floating cards */}
      <Card variant="floating" className="sc-b1__float-week" title="This case" headingLevel={3}>
        <StatNumber value="24" size="hero" label={<>keyword hits<br /><span style={{ color: 'var(--ink)' }}>3 need review</span></>} labelPosition="right" />
        <div className="sc-b1__plines">
          <ProgressLine label="Hits reviewed" value={18} max={24} tone="lime" />
          <ProgressLine label="Items tagged" value={145} max={180} tone="lavender" />
          <ProgressLine label="Report sections" value={3} max={4} tone="dark" />
        </div>
      </Card>

      <Card
        variant="floating"
        className="sc-b1__float-backlog"
        title="Review backlog"
        headingLevel={3}
        action={<IconButton label="Open backlog" />}
        footer={<><span>Start 72</span><span style={{ marginLeft: 'auto', color: 'var(--ink)' }}>54% to target</span></>}
        footerDivider={false}
        gap={10}
      >
        <div className="sc-b1__backlog-head">
          <StatNumber value="48" unit="items" size="xl" />
          <div className="sc-b1__backlog-delta ui-tnum">
            −24 items<br />
            <span className="ui-muted">since Nov 21</span>
          </div>
        </div>
        <LineChart
          aria-label="Review backlog over time"
          labels={['Nov 19', 'Nov 20', 'Nov 21', 'Nov 22', 'Nov 23', 'Nov 24', 'Nov 25', 'Nov 26']}
          series={[{ id: 'b', label: 'Backlog', tone: 'dark', data: [72, 70, 66, 64, 58, 56, 51, 48] }]}
          curve="linear"
          markers
          xAxis="none"
          yGrid={0}
          height={118}
          min={14}
          max={78}
          goal={{ value: 20, label: 'Target 20' }}
          endLabel="48 items"
        />
      </Card>
      </div>
    </div>
  );
}

function WeekBlock() {
  return (
    <WeekCalendar
      title="November 2026"
      prevLabel="October"
      nextLabel="December"
      onPrev={() => {}}
      onNext={() => {}}
      startHour={9}
      endHour={12}
      hourHeight={44}
      formatHour={(h) => `${h}:00 ${h < 12 ? 'am' : 'pm'}`}
      days={[
        { key: 'mon', weekday: 'Mon', day: 23 },
        { key: 'tue', weekday: 'Tue', day: 24 },
        { key: 'wed', weekday: 'Wed', day: 25 },
        { key: 'thu', weekday: 'Thu', day: 26, isToday: true },
        { key: 'fri', weekday: 'Fri', day: 27 },
        { key: 'sat', weekday: 'Sat', day: 28 },
      ]}
      events={[
        { id: 'e1', day: 1, start: 10, title: 'Seizure', subtitle: '3 officers', tone: 'dark', span: 2.1, people: [{ name: 'Priya Nair' }, { name: 'Daniel Cho' }] },
        { id: 'e2', day: 3, start: 9, title: 'Imaging', subtitle: '45 min', tone: 'light', span: 2, people: [{ name: 'Daniel Cho' }] },
        { id: 'e3', day: 3, start: 10.5, title: 'Interview', subtitle: '60 min', tone: 'light', span: 2, people: [{ name: 'Sam Okoro' }] },
      ]}
    />
  );
}
