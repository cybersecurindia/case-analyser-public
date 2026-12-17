import type { ReactNode } from 'react';
import { cx } from '../lib/cx';
import { AvatarStack } from './Avatar';
import './WeekCalendar.css';

export interface CalendarDay {
  key: string;
  /** "Mon" */
  weekday: string;
  /** 23 */
  day: ReactNode;
  isToday?: boolean;
}

export interface CalendarEvent {
  id: string;
  /** Index into `days`. */
  day: number;
  /** Hour (decimal, 24h) the pill is centred on. */
  start: number;
  title: ReactNode;
  subtitle?: ReactNode;
  /** dark = charcoal pill; light = white pill with hairline; lavender; lime. */
  tone?: 'dark' | 'light' | 'lavender' | 'lime';
  people?: Array<{ name: string; src?: string }>;
  /** Width in day columns (default 1.85, overlapping neighbours like ref1). */
  span?: number;
  'aria-label'?: string;
}

export interface WeekCalendarProps {
  title: ReactNode;
  days: CalendarDay[];
  events: CalendarEvent[];
  startHour: number;
  endHour: number;
  /** Row height per hour (px, default 44). */
  hourHeight?: number;
  prevLabel?: ReactNode;
  nextLabel?: ReactNode;
  onPrev?: () => void;
  onNext?: () => void;
  onEventClick?: (ev: CalendarEvent) => void;
  formatHour?: (h: number) => string;
  className?: string;
}

const defaultHour = (h: number) => {
  const hh = Math.floor(h) % 24;
  const ampm = hh >= 12 ? 'pm' : 'am';
  const h12 = hh % 12 === 0 ? 12 : hh % 12;
  return `${h12}:00 ${ampm}`;
};

/** ref1 week view: month pills ‹ title ›, day header, time rail, dashed day lines, floating event pills. */
export function WeekCalendar({
  title,
  days,
  events,
  startHour,
  endHour,
  hourHeight = 44,
  prevLabel,
  nextLabel,
  onPrev,
  onNext,
  onEventClick,
  formatHour = defaultHour,
  className,
}: WeekCalendarProps) {
  const hours = Array.from({ length: Math.max(1, endHour - startHour + 1) }, (_, i) => startHour + i);
  const n = Math.max(1, days.length);
  const bodyH = hours.length * hourHeight;
  return (
    <div className={cx('ui-weekcal', className)} style={{ ['--_cols' as string]: n }}>
      <div className="ui-weekcal__head">
        {prevLabel != null ? (
          <button type="button" className="ui-weekcal__nav" onClick={onPrev} disabled={!onPrev}>
            {prevLabel}
          </button>
        ) : (
          <span />
        )}
        <div className="ui-weekcal__title">{title}</div>
        {nextLabel != null ? (
          <button type="button" className="ui-weekcal__nav" onClick={onNext} disabled={!onNext}>
            {nextLabel}
          </button>
        ) : (
          <span />
        )}
      </div>
      <div className="ui-weekcal__grid">
        <div className="ui-weekcal__corner" />
        <div className="ui-weekcal__days" role="row">
          {days.map((d) => (
            <div key={d.key} className={cx('ui-weekcal__day', d.isToday && 'is-today')} role="columnheader" aria-current={d.isToday ? 'date' : undefined}>
              <span className="ui-weekcal__wd">{d.weekday}</span>
              <span className="ui-weekcal__dn ui-tnum">{d.day}</span>
            </div>
          ))}
        </div>
        <div className="ui-weekcal__times" style={{ height: bodyH }} aria-hidden="true">
          {hours.map((h, i) => (
            <span key={h} style={{ top: i * hourHeight + hourHeight / 2 }}>
              {formatHour(h)}
            </span>
          ))}
        </div>
        <div className="ui-weekcal__body" style={{ height: bodyH }}>
          {days.map((d, i) => (
            <span key={d.key} className="ui-weekcal__vline" style={{ left: `${((i + 0.5) / n) * 100}%` }} aria-hidden="true" />
          ))}
          {events.map((ev) => {
            const span = ev.span ?? 1.85;
            const centre = ((ev.day + 0.5) / n) * 100;
            const w = (span / n) * 100;
            const left = Math.max(0, Math.min(100 - w, centre - w / 2));
            const top = (ev.start - startHour) * hourHeight + hourHeight / 2;
            const label = ev['aria-label'] ?? `${typeof ev.title === 'string' ? ev.title : 'Event'}, ${days[ev.day]?.weekday ?? ''} ${formatHour(ev.start)}`;
            const content = (
              <>
                <span className="ui-weekcal__evtext">
                  <span className="ui-weekcal__evtitle">{ev.title}</span>
                  {ev.subtitle != null && <span className="ui-weekcal__evsub">{ev.subtitle}</span>}
                </span>
                {ev.people && ev.people.length > 0 && <AvatarStack people={ev.people} size={26} max={3} />}
              </>
            );
            const style = { left: `calc(${left}% + 4px)`, width: `calc(${w}% - 8px)`, top };
            const cls = cx('ui-weekcal__event', `is-${ev.tone ?? 'light'}`, ev.tone === 'dark' && 'ui-surface-dark');
            return onEventClick ? (
              <button key={ev.id} type="button" className={cls} style={style} aria-label={label} onClick={() => onEventClick(ev)}>
                {content}
              </button>
            ) : (
              <div key={ev.id} className={cls} style={style} aria-label={label} role="note">
                {content}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
