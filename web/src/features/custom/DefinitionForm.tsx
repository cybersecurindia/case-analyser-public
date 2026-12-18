// Form editor for the common definition kinds (the Raw JSON tab covers everything else).
import { useState, type ReactNode } from 'react';
import { Plus, Trash2, TriangleAlert } from 'lucide-react';
import { Badge, Button, Card, Checkbox, IconButton, PillTabs, Switch, cx } from '../../ui';
import type { CommsDef, Definition, FieldDef, Issue, Meta, OutputDef } from './api';

const csv = (v?: string[]) => (v ?? []).join(', ');
const uncsv = (s: string) => s.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);

export function Field({ label, hint, issue, children, wide }: { label: string; hint?: ReactNode; issue?: string; children: ReactNode; wide?: boolean }) {
  return (
    <label className={cx('ca-field', wide && 'ca-field--wide', issue && 'is-invalid')}>
      <span className="ca-field__label">{label}</span>
      {children}
      {issue ? <span className="ca-field__issue" role="alert">{issue}</span> : hint ? <span className="ca-field__hint">{hint}</span> : null}
    </label>
  );
}

function Text({ value, onChange, mono, placeholder, disabled, ariaLabel }: { value?: string; onChange: (v: string) => void; mono?: boolean; placeholder?: string; disabled?: boolean; ariaLabel?: string }) {
  return <input className={cx('xa-input', mono && 'ui-mono')} value={value ?? ''} placeholder={placeholder} disabled={disabled} aria-label={ariaLabel} spellCheck={false} onChange={(e) => onChange(e.target.value)} />;
}
function Area({ value, onChange, rows = 4, mono = true, placeholder, ariaLabel }: { value?: string; onChange: (v: string) => void; rows?: number; mono?: boolean; placeholder?: string; ariaLabel?: string }) {
  return <textarea className={cx('xa-input ca-area', mono && 'ui-mono')} rows={rows} value={value ?? ''} placeholder={placeholder} aria-label={ariaLabel} spellCheck={false} onChange={(e) => onChange(e.target.value)} />;
}
function Select({ value, options, onChange, label }: { value: string; options: { value: string; label: string }[]; onChange: (v: string) => void; label: string }) {
  return (
    <select className="xa-input ca-select" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

type Issues = Record<string, string>;
export function issueMap(list: Issue[] | undefined): Issues {
  const m: Issues = {};
  for (const i of list ?? []) if (!(i.path in m)) m[i.path] = i.message;
  return m;
}

export function DefinitionForm({ def, onChange, meta, issues, isNew }: {
  def: Definition; onChange: (d: Definition) => void; meta: Meta; issues: Issues; isNew: boolean;
}) {
  const set = (patch: Partial<Definition>) => onChange({ ...def, ...patch });
  const setMatch = (patch: Partial<Definition['match']>) => onChange({ ...def, match: { ...def.match, ...patch } });
  const [outIdx, setOutIdx] = useState(0);
  const oi = Math.min(outIdx, Math.max(0, def.outputs.length - 1));
  const setOut = (i: number, o: OutputDef) => onChange({ ...def, outputs: def.outputs.map((x, j) => (j === i ? o : x)) });
  const k = def.kind;
  const colsText = Object.entries(def.match.columns ?? {}).map(([t, cs]) => `${t}: ${cs.join(', ')}`).join('\n');

  return (
    <div className="ca-form">
      <Card padding="md" title="General" headingLevel={3}>
        <div className="ca-grid">
          <Field label="Name" issue={issues.name}><Text value={def.name} onChange={(v) => set({ name: v })} placeholder="e.g. FictChat messages" /></Field>
          <Field label="Id" hint={isNew ? 'Lower-case, stays fixed once saved' : 'Fixed: identifies the definition in provenance'} issue={issues.id}>
            <Text mono value={def.id} disabled={!isNew} onChange={(v) => set({ id: v })} placeholder="fictchat-messages" />
          </Field>
          <Field label="Kind">
            <Select label="Kind" value={k} onChange={(v) => onChange({ ...meta.templates[v as Definition['kind']], id: def.id, name: def.name, description: def.description })}
              options={meta.kinds.map((x) => ({ value: x.id, label: x.label }))} />
          </Field>
          <Field label="Author"><Text value={def.author} onChange={(v) => set({ author: v })} placeholder="Examiner name / lab" /></Field>
          <Field label="Description" wide><Area mono={false} rows={2} value={def.description} onChange={(v) => set({ description: v })} placeholder="What app / version this parses, where the file lives, known limits" /></Field>
        </div>
      </Card>

      <Card padding="md" title="Match" subtitle="Which files this definition reads. All given rules must hold." headingLevel={3}>
        <div className="ca-grid">
          <Field label="File name" hint="Globs, comma separated (case-insensitive): calllog.db, *.sqlite" issue={issues.match}>
            <Text mono value={csv(def.match.name)} onChange={(v) => setMatch({ name: uncsv(v) })} />
          </Field>
          <Field label="Path" hint="Globs on the item path, e.g. */com.fictchat/*"><Text mono value={csv(def.match.path)} onChange={(v) => setMatch({ path: uncsv(v) })} /></Field>
          {k === 'sqlite' && <>
            <Field label="Required tables" issue={issues['match.tables']}><Text mono value={csv(def.match.tables)} onChange={(v) => setMatch({ tables: uncsv(v) })} placeholder="messages, conversations" /></Field>
            <Field label="Required columns" hint="One table per line: messages: body, sent_at" issue={issues['match.columns']}>
              <Area rows={2} value={colsText} onChange={(v) => setMatch({ columns: Object.fromEntries(v.split('\n').map((l) => l.split(':')).filter((p) => p.length > 1 && p[0].trim()).map((p) => [p[0].trim(), uncsv(p.slice(1).join(':'))])) })} />
            </Field>
          </>}
          {k === 'json' && <Field label="Required keys" hint="Paths that must exist: conversations[*].messages" issue={issues['match.keys']}><Text mono value={csv(def.match.keys)} onChange={(v) => setMatch({ keys: uncsv(v) })} /></Field>}
          {k === 'xml' && <Field label="Root element"><Text mono value={def.match.root} onChange={(v) => setMatch({ root: v })} placeholder="smses" /></Field>}
          {k === 'csv' && <Field label="Required columns"><Text mono value={csv(def.match.headers)} onChange={(v) => setMatch({ headers: uncsv(v) })} placeholder="Date, Amount" /></Field>}
          <Field label="Content regex" hint="Searched in the first 64 KiB" issue={issues['match.content']}><Text mono value={def.match.content} onChange={(v) => setMatch({ content: v })} /></Field>
          <Field label="MIME type" hint="Globs: text/*"><Text mono value={csv(def.match.mime)} onChange={(v) => setMatch({ mime: uncsv(v) })} /></Field>
          <Field label="Max size (MB)"><input className="xa-input" type="number" min={1} max={4096} value={def.match.max_size_mb ?? ''} onChange={(e) => setMatch({ max_size_mb: e.target.value ? Number(e.target.value) : undefined })} /></Field>
        </div>
      </Card>

      {k === 'python' && (
        <Card padding="md" title="Plugin code" headingLevel={3} subtitle={<span className="ca-danger"><TriangleAlert size={14} /> Runs examiner-supplied Python code on this computer. Disabled until an examiner confirms; every enable and test is audited with the code's SHA-256.</span>}>
          <Field label="Module source" hint="match(info) -> bool and parse(stream, info) yielding dicts (_ts, _title, _locator optional)" issue={issues.code} wide>
            <Area rows={14} value={def.code} onChange={(v) => set({ code: v })} ariaLabel="Plugin code" />
          </Field>
        </Card>
      )}

      <Card padding="md" headingLevel={3} title="Outputs" subtitle="Each output turns records into artifacts of its own type."
        action={<Button size="sm" variant="secondary" leadingIcon={<Plus size={14} />} onClick={() => { onChange({ ...def, outputs: [...def.outputs, { ...meta.templates[k].outputs[0], name: `output${def.outputs.length + 1}`, artifact_type: `${def.outputs[0]?.artifact_type ?? 'custom.app'}.${def.outputs.length + 1}` }] }); setOutIdx(def.outputs.length); }}>Add output</Button>}>
        {def.outputs.length > 1 && (
          <div className="ca-outtabs">
            <PillTabs size="sm" variant="outline" aria-label="Outputs" value={String(oi)} onChange={(v) => setOutIdx(Number(v))}
              items={def.outputs.map((o, i) => ({ id: String(i), label: o.name || `#${i + 1}`, count: issuesFor(issues, i) || undefined }))} />
          </div>
        )}
        {issues.outputs && <p className="ca-field__issue">{issues.outputs}</p>}
        {def.outputs[oi] && (
          <OutputForm key={oi} kind={k} o={def.outputs[oi]} i={oi} meta={meta} issues={issues}
            onChange={(o) => setOut(oi, o)}
            onRemove={def.outputs.length > 1 ? () => { onChange({ ...def, outputs: def.outputs.filter((_, j) => j !== oi) }); setOutIdx(0); } : undefined} />
        )}
      </Card>
    </div>
  );
}

const issuesFor = (issues: Issues, i: number) => Object.keys(issues).filter((p) => p.startsWith(`outputs[${i}]`)).length;

function OutputForm({ kind, o, i, meta, issues, onChange, onRemove }: {
  kind: Definition['kind']; o: OutputDef; i: number; meta: Meta; issues: Issues; onChange: (o: OutputDef) => void; onRemove?: () => void;
}) {
  const p = `outputs[${i}]`;
  const set = (patch: Partial<OutputDef>) => onChange({ ...o, ...patch });
  const fieldOpts = [{ value: '', label: '—' }, ...o.fields.map((f) => ({ value: f.name, label: f.name }))];
  const tsOpts = [{ value: '', label: '— no time —' }, ...o.fields.filter((f) => f.type === 'timestamp').map((f) => ({ value: f.name, label: f.name }))];
  return (
    <div className="ca-output">
      <div className="ca-grid">
        <Field label="Output name" issue={issues[`${p}.name`]}><Text mono value={o.name} onChange={(v) => set({ name: v })} /></Field>
        <Field label="Artifact type" hint="Shown on the Artifacts page, e.g. custom.fictchat.message" issue={issues[`${p}.artifact_type`]}><Text mono value={o.artifact_type} onChange={(v) => set({ artifact_type: v })} /></Field>
        <Field label="Category" issue={issues[`${p}.category`]}><Select label="Category" value={o.category} onChange={(v) => set({ category: v })} options={meta.categories.map((c) => ({ value: c, label: c }))} /></Field>
        {onRemove && <div className="ca-field ca-field--end"><Button size="sm" variant="ghost" leadingIcon={<Trash2 size={14} />} onClick={onRemove}>Remove output</Button></div>}
      </div>
      {kind === 'sqlite' && (
        <Field label="SQL (one read-only SELECT)" hint="Runs on a temporary copy with PRAGMA query_only, a timeout and a read-only authorizer. Alias a row id as _rowid for the locator." issue={issues[`${p}.sql`]} wide>
          <Area rows={6} value={o.sql} onChange={(v) => set({ sql: v })} ariaLabel="SQL query" />
        </Field>
      )}
      {kind === 'regex' && (
        <div className="ca-grid">
          <Field label="Pattern (named groups become fields)" issue={issues[`${p}.pattern`]} wide><Area rows={3} value={o.pattern} onChange={(v) => set({ pattern: v })} ariaLabel="Regex pattern" /></Field>
          <Field label="Mode"><Select label="Mode" value={o.mode ?? 'line'} onChange={(v) => set({ mode: v as OutputDef['mode'] })} options={[{ value: 'line', label: 'Each line' }, { value: 'multiline', label: 'Whole text (multi-line records)' }]} /></Field>
          <Field label="Flags" hint="i ignore case · m multi-line · s dot-all · x verbose"><Text mono value={o.flags} onChange={(v) => set({ flags: v })} /></Field>
          <Field label="Encoding" hint="auto detects UTF-8/16 and legacy code pages"><Text mono value={o.encoding ?? 'auto'} onChange={(v) => set({ encoding: v })} /></Field>
        </div>
      )}
      {kind === 'json' && (
        <div className="ca-grid">
          <Field label="Records path" hint="conversations[*].messages[*] · fields may use ^.title for the parent" issue={issues[`${p}.records`]}><Text mono value={o.records} onChange={(v) => set({ records: v })} /></Field>
          <div className="ca-field ca-field--end"><Checkbox checked={!!o.jsonl} onChange={(v) => set({ jsonl: v })} label="JSON Lines (one document per line)" /></div>
        </div>
      )}
      {kind === 'csv' && (
        <div className="ca-grid">
          <Field label="Delimiter" hint="Empty = detect; \t for TSV"><Text mono value={o.delimiter === '\t' ? '\\t' : o.delimiter} onChange={(v) => set({ delimiter: v })} /></Field>
          <Field label="Skip rows"><input className="xa-input" type="number" min={0} value={o.skip_rows ?? 0} onChange={(e) => set({ skip_rows: Number(e.target.value) || 0 })} /></Field>
          <div className="ca-field ca-field--end"><Checkbox checked={o.header !== false} onChange={(v) => set({ header: v })} label="First row is a header" /></div>
        </div>
      )}
      {kind === 'xml' && (
        <Field label="Records XPath" hint="ElementTree subset: ./sms, .//message[@type='1']" issue={issues[`${p}.xpath`]}><Text mono value={o.xpath} onChange={(v) => set({ xpath: v })} /></Field>
      )}

      <FieldsTable o={o} p={p} meta={meta} issues={issues} kind={kind} onChange={(fields) => set({ fields })} />

      <div className="ca-grid">
        <Field label="Title template" hint="{field} placeholders" issue={issues[`${p}.title`]} wide><Text value={o.title} onChange={(v) => set({ title: v })} placeholder="{sender}: {body}" /></Field>
        <Field label="Time of the record" hint="Timeline position (a timestamp field)" issue={issues[`${p}.ts_field`]}><Select label="Time field" value={o.ts_field ?? ''} onChange={(v) => set({ ts_field: v })} options={tsOpts} /></Field>
      </div>
      <CommsForm c={o.comms} p={p} issues={issues} fieldOpts={fieldOpts} channels={meta.channels} onChange={(comms) => set({ comms })} />
    </div>
  );
}

function FieldsTable({ o, p, meta, issues, kind, onChange }: { o: OutputDef; p: string; meta: Meta; issues: Issues; kind: string; onChange: (f: FieldDef[]) => void }) {
  const upd = (j: number, patch: Partial<FieldDef>) => onChange(o.fields.map((f, i) => (i === j ? { ...f, ...patch } : f)));
  const srcLabel = kind === 'sqlite' ? 'Column' : kind === 'regex' ? 'Group' : kind === 'xml' ? '@attr / child' : kind === 'csv' ? 'Column / #n' : 'Key / path';
  return (
    <div className="ca-fields">
      <div className="ca-fields__head">
        <span className="ui-small ca-strong">Field mapping</span>
        <span className="ui-small ui-muted">{o.fields.length ? `${o.fields.length} field(s)` : 'none: every column / key is kept as text'}</span>
        <Button size="sm" variant="ghost" leadingIcon={<Plus size={14} />} onClick={() => onChange([...o.fields, { name: '', source: '', type: 'text' }])}>Add field</Button>
      </div>
      {o.fields.length > 0 && (
        <div className="xa-tablewrap">
          <table className="xa-table ca-ftable">
            <thead><tr><th>Field</th><th>{srcLabel}</th><th>Type</th><th>Conversion</th><th>Entities</th><th aria-label="Remove" /></tr></thead>
            <tbody>
              {o.fields.map((f, j) => {
                const fp = `${p}.fields[${j}]`;
                const iss = issues[`${fp}.name`] || issues[`${fp}.type`] || issues[`${fp}.preset`] || issues[`${fp}.tz`] || issues[`${fp}.format`] || issues[`${fp}.source`] || issues[`${fp}.entity`];
                return (
                  <tr key={j} className={iss ? 'is-invalid' : undefined} title={iss}>
                    <td><Text mono value={f.name} ariaLabel={`Field ${j + 1} name`} onChange={(v) => upd(j, { name: v })} /></td>
                    <td><Text mono value={f.source} ariaLabel={`Field ${j + 1} source`} onChange={(v) => upd(j, { source: v })} /></td>
                    <td><Select label={`Field ${j + 1} type`} value={f.type} onChange={(v) => upd(j, { type: v as FieldDef['type'] })} options={meta.field_types.map((t) => ({ value: t, label: t }))} /></td>
                    <td>
                      {f.type === 'timestamp' ? (
                        <div className="ca-conv">
                          <Select label={`Field ${j + 1} preset`} value={f.preset ?? 'auto'} onChange={(v) => upd(j, { preset: v })} options={meta.presets.map((x) => ({ value: x.id, label: x.label }))} />
                          {(f.preset === 'iso' || f.preset === 'format' || f.preset === 'auto') && <Text mono value={f.tz} placeholder="UTC / +05:30" ariaLabel={`Field ${j + 1} timezone`} onChange={(v) => upd(j, { tz: v || undefined })} />}
                          {f.preset === 'format' && <Text mono value={f.format} placeholder="%d/%m/%Y %H:%M" ariaLabel={`Field ${j + 1} format`} onChange={(v) => upd(j, { format: v })} />}
                        </div>
                      ) : <span className="ui-small ui-muted">—</span>}
                    </td>
                    <td><Select label={`Field ${j + 1} entities`} value={f.entity ?? ''} onChange={(v) => upd(j, { entity: v || undefined })} options={[{ value: '', label: 'none' }, { value: 'auto', label: 'auto-detect' }, ...meta.entity_types.map((t) => ({ value: t, label: t }))]} /></td>
                    <td><IconButton size="sm" variant="ghost" label={`Remove field ${f.name || j + 1}`} icon={<Trash2 size={14} />} onClick={() => onChange(o.fields.filter((_, i) => i !== j))} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function CommsForm({ c, p, issues, fieldOpts, channels, onChange }: { c?: CommsDef; p: string; issues: Issues; fieldOpts: { value: string; label: string }[]; channels: string[]; onChange: (c?: CommsDef) => void }) {
  const on = !!c;
  const mode = c?.party !== undefined ? 'party' : 'pair';
  const set = (patch: Partial<CommsDef>) => onChange({ ...(c ?? {}), ...patch });
  const iss = Object.entries(issues).filter(([k]) => k.startsWith(`${p}.comms`)).map(([, v]) => v);
  return (
    <div className="ca-comms">
      <Switch size="sm" checked={on} onChange={(v) => onChange(v ? { channel: 'chat', party: '', direction_field: '', outgoing: [] } : undefined)}
        label="Communications mapping" description="Records become sender → recipient links (Communications, Connections); chat / SMS can also open in Conversations." />
      {on && c && (
        <div className="ca-grid">
          <Field label="Channel"><Select label="Channel" value={c.channel ?? 'chat'} onChange={(v) => set({ channel: v })} options={channels.map((x) => ({ value: x, label: x }))} /></Field>
          <Field label="Parties">
            <Select label="Parties" value={mode} onChange={(v) => onChange(v === 'party' ? { ...c, party: c.party ?? '', sender: undefined, recipient: undefined } : { ...c, party: undefined, direction_field: undefined, sender: c.sender ?? '', recipient: c.recipient ?? '' })}
              options={[{ value: 'party', label: 'Other party + direction (device owner is the other side)' }, { value: 'pair', label: 'Sender and recipient fields' }]} />
          </Field>
          {mode === 'party' ? <>
            <Field label="Other party"><Select label="Other party field" value={c.party ?? ''} onChange={(v) => set({ party: v })} options={fieldOpts} /></Field>
            <Field label="Direction field"><Select label="Direction field" value={c.direction_field ?? ''} onChange={(v) => set({ direction_field: v || undefined })} options={fieldOpts} /></Field>
            <Field label="Outgoing values" hint="Direction values meaning sent by the owner: 2, outgoing"><Text mono value={csv(c.outgoing)} onChange={(v) => set({ outgoing: uncsv(v) })} /></Field>
          </> : <>
            <Field label="Sender"><Select label="Sender field" value={c.sender ?? ''} onChange={(v) => set({ sender: v })} options={fieldOpts} /></Field>
            <Field label="Recipient"><Select label="Recipient field" value={c.recipient ?? ''} onChange={(v) => set({ recipient: v })} options={fieldOpts} /></Field>
          </>}
          <Field label="Message text"><Select label="Text field" value={c.text ?? ''} onChange={(v) => set({ text: v || undefined })} options={fieldOpts} /></Field>
          <Field label="Chat / thread name"><Select label="Chat field" value={c.chat ?? ''} onChange={(v) => set({ chat: v || undefined })} options={fieldOpts} /></Field>
          <div className="ca-field ca-field--end">
            <Checkbox checked={!!c.conversation} onChange={(v) => set({ conversation: v })} disabled={!(c.channel === 'chat' || c.channel === 'sms')}
              label="Show in Conversations (stored as chat.message)" />
          </div>
        </div>
      )}
      {iss.length > 0 && <p className="ca-field__issue" role="alert">{iss[0]}</p>}
      {on && c?.conversation && <p className="ui-small ui-muted ca-note"><Badge size="sm" tone="info" variant="soft">Note</Badge> Messages are stored as <span className="ui-mono">chat.message</span> so they open in Conversations; the definition's type is kept in <span className="ui-mono">data.custom_type</span>.</p>}
    </div>
  );
}
