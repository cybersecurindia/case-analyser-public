// The proposed mapping of an App Finder candidate as a form: for each field a column picker, a time-format picker
// with a live decoded example, the values that mean "outgoing", and joins to look-up tables with their display
// columns. Editing only changes the preview until the examiner accepts (the accepted mapping is audited).
import { useMemo } from 'react';
import { Link2, Plus, Trash2 } from 'lucide-react';
import { Button, Chip, IconButton } from '../../ui';
import type { AfColumn, AfDirection, AfJoin, AfKind, AfMapping, AfTableInfo, AfTsField } from './api';
import { colName, colType } from './api';
import { TS_FORMATS, decodeTs, display, fmtIsoUtc } from './decode';

export const FIELD_LABEL: Record<string, string> = {
  ts: 'Time', text: 'Message text', sender: 'Sender', recipient: 'Recipient', direction: 'Direction', conversation: 'Conversation / chat',
  media: 'Attachment / media', lat: 'Latitude', lon: 'Longitude', duration: 'Duration (s)', number: 'Number / address', name: 'Name',
  url: 'URL', title: 'Title', email: 'E-mail', amount: 'Amount', counterparty: 'Counterparty',
};
export const KIND_FIELDS: Record<AfKind, string[]> = {
  chat: ['ts', 'text', 'sender', 'recipient', 'direction', 'conversation', 'media'],
  call: ['ts', 'number', 'name', 'direction', 'duration'],
  contact: ['name', 'number', 'email'],
  location: ['ts', 'lat', 'lon', 'title'],
  web: ['ts', 'url', 'title'],
  transaction: ['ts', 'amount', 'counterparty', 'direction', 'text'],
  other: ['ts', 'text', 'name', 'number', 'url', 'title'],
};

/** Column name of a plain or {column} field value. */
export const fieldCol = (v: unknown): string => (typeof v === 'string' ? v : v && typeof v === 'object' && 'column' in v ? String((v as { column: unknown }).column ?? '') : '');

const colList = (t: AfTableInfo | undefined) => (t?.columns || []).map((c) => (typeof c === 'string' ? c : c.name));

export interface MappingEditorProps {
  kind: AfKind;
  mapping: AfMapping;
  onChange: (m: AfMapping) => void;
  columns: AfColumn[];
  tables?: AfTableInfo[];
  formats?: string[];
}

export function MappingEditor({ kind, mapping, onChange, columns, tables = [], formats }: MappingEditorProps) {
  const names = useMemo(() => columns.map(colName).filter(Boolean), [columns]);
  const byName = useMemo(() => new Map(columns.map((c) => [colName(c), c])), [columns]);
  const fields = mapping.fields || {};
  const joins = mapping.joins || [];
  const shown = useMemo(() => {
    const base = KIND_FIELDS[kind] || KIND_FIELDS.other;
    const extra = Object.keys(fields).filter((k) => !base.includes(k) && fields[k] != null);
    return [...base, ...extra];
  }, [kind, fields]);
  const fmtOptions = useMemo(() => {
    const ids = new Set(TS_FORMATS.map((f) => f.id));
    return [...TS_FORMATS, ...(formats || []).filter((f) => !ids.has(f)).map((f) => ({ id: f, label: f }))];
  }, [formats]);

  const setField = (k: string, v: unknown) => {
    const nf = { ...fields } as Record<string, unknown>;
    if (v == null || v === '') delete nf[k]; else nf[k] = v;
    onChange({ ...mapping, fields: nf as AfMapping['fields'] });
  };
  const setJoins = (js: AfJoin[]) => onChange({ ...mapping, joins: js });
  const examples = (c: string) => (byName.get(c)?.examples || []).slice(0, 5);

  const colPicker = ({ id, value, onPick, label }: { id: string; value: string; onPick: (c: string) => void; label: string }) => (
    <select id={id} className="xs-input af-select" value={value} aria-label={label} onChange={(e) => onPick(e.target.value)}>
      <option value="">— not mapped —</option>
      {names.map((n) => <option key={n} value={n}>{n}{colType(byName.get(n)!) ? ` · ${colType(byName.get(n)!)}` : ''}</option>)}
      {value && !names.includes(value) && <option value={value}>{value}</option>}
    </select>
  );

  const renderField = (k: string) => {
    const label = FIELD_LABEL[k] || k;
    const id = `af-f-${k}`;
    if (k === 'ts') {
      const ts = (fields.ts || null) as AfTsField | null;
      const col = ts?.column || '';
      const format = ts?.format || 'unix_ms';
      const ex = col ? examples(col) : [];
      return (
        <div className="af-field" key={k} data-field={k}>
          <label className="af-field__label" htmlFor={id}>{label}</label>
          <div className="af-field__ctl af-field__ctl--ts">
            {colPicker({ id, value: col, label: `${label} column`, onPick: (c) => setField('ts', c ? { column: c, format, tz: ts?.tz || 'UTC' } : null) })}
            <select className="xs-input af-select" value={format} aria-label="Time format" disabled={!col}
              onChange={(e) => setField('ts', { ...ts, column: col, format: e.target.value, tz: ts?.tz || 'UTC' })}>
              {fmtOptions.map((f) => <option key={f.id} value={f.id}>{f.label}</option>)}
              {!fmtOptions.some((f) => f.id === format) && <option value={format}>{format}</option>}
            </select>
          </div>
          {col && (
            <div className="af-tsex" data-testid="ts-example" aria-live="polite">
              {ex.length ? ex.slice(0, 3).map((raw, i) => {
                const d = decodeTs(raw, format);
                return (
                  <span key={i} className={d ? 'af-tsex__row' : 'af-tsex__row is-bad'}>
                    <span className="ui-mono">{display(raw)}</span> → <span className="ui-tnum">{d ? fmtIsoUtc(d) : 'not a plausible date in this format'}</span>
                  </span>
                );
              }) : <span className="af-faint">No example values for this column</span>}
            </div>
          )}
        </div>
      );
    }
    if (k === 'direction') {
      const dir = (fields.direction || null) as AfDirection | null;
      const col = dir?.column || '';
      const out = (dir?.outgoing || []).map(String);
      const vals = Array.from(new Set(examples(col).map(display).concat(out))).slice(0, 10);
      const toggle = (v: string) => {
        const next = out.includes(v) ? out.filter((x) => x !== v) : [...out, v];
        setField('direction', { ...dir, column: col, outgoing: next });
      };
      return (
        <div className="af-field" key={k} data-field={k}>
          <label className="af-field__label" htmlFor={id}>{label}</label>
          <div className="af-field__ctl">
            {colPicker({ id, value: col, label: `${label} column`, onPick: (c) => setField('direction', c ? { column: c, outgoing: c === col ? out : [] } : null) })}
          </div>
          {col && (
            <div className="af-dir">
              {!!dir?.missed?.length && <span className="af-faint">Missed-call values: {dir.missed.map(String).join(', ')} (kept from the proposal)</span>}
              <span className="af-faint">Values that mean <b>outgoing</b> (sent by the device owner); everything else is incoming:</span>
              <div className="af-chips">
                {vals.map((v) => <Chip key={v} size="sm" tone="outline" selected={out.includes(v)} onClick={() => toggle(v)} aria-pressed={out.includes(v)}>{v === '' ? '(empty)' : v}</Chip>)}
                <input className="xs-input af-dir__input" aria-label="Outgoing values (comma separated)" placeholder="other values, comma separated"
                  defaultValue="" onKeyDown={(e) => {
                    if (e.key !== 'Enter') return;
                    e.preventDefault();
                    const add = e.currentTarget.value.split(',').map((x) => x.trim()).filter(Boolean);
                    if (add.length) setField('direction', { ...dir, column: col, outgoing: Array.from(new Set([...out, ...add])) });
                    e.currentTarget.value = '';
                  }} />
              </div>
            </div>
          )}
        </div>
      );
    }
    const col = fieldCol(fields[k]);
    const j = joins.find((x) => x.column === col);
    const ex = col ? examples(col).slice(0, 3).map(display) : [];
    return (
      <div className="af-field" key={k} data-field={k}>
        <label className="af-field__label" htmlFor={id}>{label}</label>
        <div className="af-field__ctl">
          {colPicker({ id, value: col, label: `${label} column`, onPick: (c) => setField(k, c || null) })}
        </div>
        {col && (ex.length > 0 || j) && (
          <div className="af-faint af-field__ex">
            {j ? <span className="af-joinhint"><Link2 size={12} aria-hidden /> shown as {j.ref_table}.{(j.display || []).join(' + ') || j.ref_key}</span> : null}
            {ex.length > 0 && <span className="ui-mono">e.g. {ex.map((x) => (x.length > 40 ? `${x.slice(0, 40)}…` : x)).join(' · ')}</span>}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="af-mapping">
      <div className="af-fields" role="group" aria-label="Field mapping">{shown.map(renderField)}</div>
      <div className="af-joins" role="group" aria-label="Joins">
        <div className="af-joins__head">
          <span className="ui-micro">Joins (look-up tables)</span>
          <Button size="sm" variant="ghost" leadingIcon={<Plus size={13} />} disabled={!tables.length && !names.length}
            onClick={() => setJoins([...joins, { column: names[0] || '', ref_table: tables.find((t) => t.name !== mapping.table)?.name || '', ref_key: '', display: [] }])}>Add join</Button>
        </div>
        {!joins.length && <p className="af-faint">None. Add one when a column holds an id that is resolved in another table (e.g. a sender id → contacts.name).</p>}
        {joins.map((jn, i) => {
          const rt = tables.find((t) => t.name === jn.ref_table);
          const rcols = colList(rt);
          const upd = (p: Partial<AfJoin>) => setJoins(joins.map((x, k) => (k === i ? { ...x, ...p } : x)));
          return (
            <div key={i} className="af-join" data-testid="join-row">
              {jn.from != null && <span className="af-faint" title="Chained join: the column belongs to the table of an earlier join">via {joins[jn.from]?.ref_table || `join ${jn.from + 1}`}:</span>}
              <select className="xs-input af-select" aria-label="Join column" value={jn.column} onChange={(e) => upd({ column: e.target.value })}>
                {names.map((n) => <option key={n} value={n}>{n}</option>)}
                {!names.includes(jn.column) && <option value={jn.column}>{jn.column}</option>}
              </select>
              <span className="af-faint">→</span>
              <select className="xs-input af-select" aria-label="Look-up table" value={jn.ref_table} onChange={(e) => upd({ ref_table: e.target.value, ref_key: '', display: [] })}>
                <option value="">table…</option>
                {tables.filter((t) => t.name !== mapping.table).map((t) => <option key={t.name} value={t.name}>{t.name}</option>)}
                {jn.ref_table && !rt && <option value={jn.ref_table}>{jn.ref_table}</option>}
              </select>
              <span className="af-faint">.</span>
              <select className="xs-input af-select" aria-label="Look-up key" value={jn.ref_key} onChange={(e) => upd({ ref_key: e.target.value })}>
                <option value="">key…</option>
                {rcols.map((c) => <option key={c} value={c}>{c}</option>)}
                {jn.ref_key && !rcols.includes(jn.ref_key) && <option value={jn.ref_key}>{jn.ref_key}</option>}
              </select>
              <span className="af-faint">show</span>
              <span className="af-chips">
                {(rcols.length ? rcols : jn.display || []).map((c) => (
                  <Chip key={c} size="sm" tone="outline" selected={(jn.display || []).includes(c)} aria-pressed={(jn.display || []).includes(c)}
                    onClick={() => upd({ display: (jn.display || []).includes(c) ? jn.display.filter((x) => x !== c) : [...(jn.display || []), c] })}>{c}</Chip>
                ))}
              </span>
              <IconButton size="sm" variant="ghost" label="Remove join" icon={<Trash2 size={13} />} onClick={() => setJoins(joins.filter((_, k) => k !== i))} />
            </div>
          );
        })}
      </div>
    </div>
  );
}
