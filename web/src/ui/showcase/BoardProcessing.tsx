import { useState } from 'react';
import { Clock, Cloud, FileText, HardDrive, Hourglass, Mail, MessageCircle, Pause, Smartphone } from 'lucide-react';
import {
  AvatarStack, Card, Checkbox, Chip, HatchBarPair, IconButton, LineChart, MenuButton, PagerDots, PillSelect,
  SegmentBars, StatNumber, StripedProgress, TaskTree,
} from '../index';
import type { TaskGroup } from '../index';

const INTAKE = [
  { m: 'Nov', d: 23, title: 'Image RM laptop (E01)', time: '13:00 - 13:45', icon: <HardDrive />, tone: 'cyan' },
  { m: 'Nov', d: 24, title: 'Extract LF iPhone 13', time: '12:00 - 12:45', icon: <Smartphone />, tone: 'lavender' },
  { m: 'Nov', d: 25, title: 'Export finance mailbox', time: '10:00 - 12:00', icon: <Mail />, tone: 'orange' },
  { m: 'Nov', d: 25, title: 'Pull SO cloud drive', time: '15:00 - 16:45', icon: <Cloud />, tone: 'lime' },
];

const PERIODS = [
  { value: 'daily', label: 'Daily' },
  { value: 'weekly', label: 'Weekly' },
  { value: 'monthly', label: 'Monthly' },
];

const WAVE = [6, 10, 14, 9, 18, 22, 12, 26, 30, 16, 24, 28, 12, 20, 9, 14, 22, 18, 10, 26, 16, 22, 12, 18, 8, 14, 20, 12, 16, 9, 12, 7];

/** ref2 — widget grid on a dotted canvas (Processor dashboard). */
export function BoardProcessing() {
  const [period, setPeriod] = useState('weekly');
  const [period2, setPeriod2] = useState('weekly');
  const [day, setDay] = useState(2);
  const [note, setNote] = useState([true, false]);
  const [phases, setPhases] = useState<TaskGroup[]>([
    {
      id: 'g', title: 'Silver Harbour', icon: <FileText />, iconTone: 'orange', progress: 0.82, duration: '9h 40m',
      children: [
        { id: 'scan', title: 'Scan & pre-count', duration: '2h 15m', done: true },
        { id: 'extract', title: 'Extract & index', duration: '6h 45m', done: true },
        { id: 'report', title: 'Finalise report', duration: '40m', done: false },
      ],
    },
  ]);

  return (
    <div className="sc-b2 ui-dots">
      <div className="sc-b2__col">
        <Card
          className="sc-b2__intake"
          eyebrow="Evidence intake"
          title="Imaging schedule"
          action={<MenuButton label="Schedule options" variant="ghost" items={[{ id: 'add', label: 'Add source' }, { id: 'export', label: 'Export schedule' }, { type: 'separator' }, { id: 'clear', label: 'Clear finished', danger: true }]} />}
          gap={14}
        >
          {INTAKE.map((r) => (
            <Card key={r.title} variant="raised" padding="sm" as="div" className="sc-b2__meet">
              <div className="sc-b2__date ui-tnum" aria-label={`${r.m} ${r.d}`}>
                <span>{r.m}</span>
                <b>{r.d}</b>
              </div>
              <div className="sc-b2__meet-text">
                <div className="sc-b2__meet-title">{r.title}</div>
                <Chip tone="cyan" icon={<Clock />}>{r.time}</Chip>
              </div>
              <span className={`sc-b2__src sc-tone-${r.tone}`} aria-hidden="true">{r.icon}</span>
            </Card>
          ))}
        </Card>

        <Card title="Processing time analysis" action={<PillSelect label="Period" options={PERIODS} value={period} onChange={setPeriod} />} gap={12}>
          <StatNumber value="36h 15m" size="hero" weight="medium" />
          <LineChart
            framed
            aria-label="Active and pause time per day"
            labels={['Mon', 'Tue', 'Wed', 'Thu', 'Fri']}
            selectedIndex={day}
            onSelect={(i) => setDay(i < 0 ? day : i)}
            height={196}
            formatValue={(v) => `${v.toFixed(1)} h`}
            series={[
              { id: 'active', label: 'Active', legend: '26h active time', tone: 'lavender', data: [5.2, 4.4, 5.6, 4.9, 5.4, 6.6, 5.2, 4.5, 5.1, 6.4, 5.0, 4.6, 5.3] },
              { id: 'pause', label: 'Pause', legend: '10h 15m pause time', tone: 'orange', data: [2.0, 1.6, 1.8, 1.3, 1.9, 2.0, 1.9, 2.7, 2.5, 2.8, 2.6, 3.0, 2.8] },
            ]}
          />
          <PagerDots count={3} index={2} label="Chart pages" />
        </Card>
      </div>

      <div className="sc-b2__right">
        <div className="sc-b2__col">
          <Card title="Daily processing hours" action={<><IconButton glyph="prev" variant="outline" label="Previous day" /><IconButton glyph="next" variant="outline" label="Next day" /></>} gap={22}>
            <StatNumber value="8 h 27m" size="xl" weight="regular" icon={<Hourglass />} />
            <hr className="ui-dashed-rule" />
            <HatchBarPair left={{ label: 'Active time', valueText: '6h 17m', amount: 377 }} right={{ label: 'Pause time', valueText: '2h 10m', amount: 130 }} />
          </Card>

          <Card
            variant="note"
            title="Examiner note"
            action={<><IconButton glyph="edit" label="Edit note" variant="soft" size="md" /><IconButton glyph="more-vertical" label="Note options" variant="soft" size="md" /></>}
            footer={<span style={{ marginLeft: 'auto' }}>Today, 2:35 PM</span>}
            footerDivider={false}
            gap={20}
          >
            <p className="sc-b2__note-text">
              Start the disclosure bundle for Silver Harbour. Keep it clean, chronological and easy to navigate. Remember to include:
            </p>
            <div className="sc-b2__voice">
              <div className="sc-b2__voice-pill">
                <IconButton label="Pause voice memo" variant="solid" size="lg" icon={<Pause size={18} fill="currentColor" />} />
                <span className="sc-b2__wave" aria-hidden="true">
                  {WAVE.map((h, i) => (
                    <i key={i} style={{ height: h, opacity: i < 14 ? 1 : 0.35 }} />
                  ))}
                </span>
                <span className="ui-tnum">6:12</span>
              </div>
              <button type="button" className="sc-b2__speed" aria-label="Playback speed 1x">1x</button>
            </div>
            <div className="sc-b2__note-list">
              <Checkbox shape="circle" checked={note[0]} onChange={(v) => setNote([v, note[1]])} label="Chain-of-custody forms" />
              <Checkbox shape="circle" checked={note[1]} onChange={(v) => setNote([note[0], v])} label="Hash report with MD5, SHA-1, SHA-256 values" />
            </div>
          </Card>
        </div>

        <div className="sc-b2__col">
          <Card variant="dark" className="sc-b2__dark" title="Hits per custodian" action={<PillSelect label="Period" variant="dark" options={PERIODS} value={period2} onChange={setPeriod2} />} gap={16}>
            <StatNumber value="146" size="hero" weight="regular" delta={{ value: '+14', tone: 'positive' }} />
            <SegmentBars
              aria-label="Keyword hits per custodian"
              max={15}
              yTicks={[0, 5, 10, 15]}
              height={196}
              data={[
                { label: 'Ravi Mehta', value: 15, avatar: { name: 'Ravi Mehta' } },
                { label: 'Laura Finch', value: 12, avatar: { name: 'Laura Finch' } },
                { label: 'Sam Okoro', value: 9.5, avatar: { name: 'Sam Okoro' } },
                { label: 'Priya Nair', value: 7, tone: 'muted', avatar: { name: 'Priya Nair' } },
                { label: 'Daniel Cho', value: 5, tone: 'muted', avatar: { name: 'Daniel Cho' } },
              ]}
            />
            <PagerDots count={3} index={1} label="Custodian pages" />
          </Card>

          <Card
            title="Phases"
            action={<><IconButton glyph="prev" variant="outline" label="Previous job" /><IconButton glyph="next" variant="outline" label="Next job" /></>}
            footer={
              <>
                <span className="sc-b2__foot-item"><Clock size={17} /> Nov 24 – Dec 15</span>
                <span className="sc-b2__foot-item"><MessageCircle size={17} /> 8</span>
                <AvatarStack people={[{ name: 'Priya Nair' }, { name: 'Daniel Cho' }]} size="md" style={{ marginLeft: 'auto' }} label="Examiners" />
              </>
            }
          >
            <TaskTree
              groups={phases}
              onToggle={(gid, tid, d) =>
                setPhases((gs) => gs.map((g) => (g.id !== gid ? g : { ...g, children: g.children.map((c) => (c.id === tid ? { ...c, done: d } : c)) })))
              }
            />
          </Card>
        </div>

        <Card className="sc-b2__monthly" title="Overall progress" action={<><IconButton glyph="prev" variant="outline" label="Previous case" /><IconButton glyph="next" variant="outline" label="Next case" /></>}>
          <StripedProgress value={82} label="Overall processing progress" />
        </Card>
      </div>
    </div>
  );
}
