// Live test: run the CURRENT (unsaved) definition on a case item or an uploaded sample (never stored in the case).
import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { CircleAlert, CircleCheck, FileUp, FlaskConical, ListPlus, TriangleAlert } from 'lucide-react';
import { Badge, Button, Card, Checkbox, EmptyState, PillTabs, SearchField, Skeleton, cx } from '../../ui';
import { fmtNum } from '../../lib/format';
import { caApi, type Definition, type FieldDef, type TestOutput, type TestResult } from './api';

type Source = 'case' | 'upload';

export function LiveTest({ cid, def, onUseFields }: { cid: string; def: Definition; onUseFields: (outIdx: number, fields: FieldDef[]) => void }) {
  const [src, setSrc] = useState<Source>('case');
  const [q, setQ] = useState('');
  const [itemId, setItemId] = useState<number | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<TestResult | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const plugin = def.kind === 'python';
  const matchKey = JSON.stringify([def.kind, def.match]);

  const cands = useQuery({
    queryKey: ['case', cid, 'custom-artifacts', 'candidates', matchKey, q],
    queryFn: ({ signal }) => caApi.candidates(cid, def, q || undefined, signal),
    enabled: src === 'case',
    retry: false,
  });
  useEffect(() => {
    const items = cands.data?.items ?? [];
    if (items.length && (itemId == null || !items.some((i) => i.item_id === itemId))) setItemId(items[0].item_id);
  }, [cands.data]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async () => {
    setBusy(true);
    setErr(null);
    try {
      const r = src === 'upload' && file ? await caApi.testUpload(cid, def, file, confirm) : await caApi.test(cid, def, itemId!, confirm);
      setRes(r);
    } catch (e) {
      setRes(null);
      const ce = e as { message: string; issues?: { path: string; message: string }[] };
      setErr(ce.issues?.length ? `${ce.message}: ${ce.issues[0].path} — ${ce.issues[0].message}` : ce.message);
    } finally { setBusy(false); }
  };
  const canRun = (src === 'case' ? itemId != null : !!file) && (!plugin || confirm) && !busy;

  return (
    <div className="ca-test">
      <Card padding="md" headingLevel={3} title="Sample" subtitle="The test runs the definition as currently edited (unsaved changes included). Nothing is written to the case.">
        <div className="ca-test__src">
          <PillTabs size="sm" aria-label="Sample source" value={src} onChange={(v) => setSrc(v as Source)}
            items={[{ id: 'case', label: 'Item from this case' }, { id: 'upload', label: 'Upload a sample file' }]} />
          {src === 'case' ? (
            <SearchField size="sm" value={q} onChange={setQ} placeholder="Filter by name or path" label="Filter sample items" clearable />
          ) : (
            <div className="ca-upload">
              <input ref={fileRef} type="file" className="ca-hidden" onChange={(e) => setFile(e.target.files?.[0] ?? null)} aria-label="Sample file" />
              <Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => fileRef.current?.click()}>{file ? 'Change file' : 'Choose file'}</Button>
              <span className="ui-small">{file ? <><span className="ca-strong">{file.name}</span> · {fmtNum(file.size)} bytes</> : <span className="ui-muted">Parsed in a temporary folder and deleted — the sample is NOT added to the case (the test is audited with its SHA-256).</span>}</span>
            </div>
          )}
        </div>
        {src === 'case' && (
          <div className="ca-cands" role="listbox" aria-label="Sample items">
            {cands.isLoading ? <Skeleton lines={3} /> : cands.isError ? (
              <p className="ca-field__issue">{(cands.error as Error).message}</p>
            ) : !(cands.data?.items.length) ? (
              <p className="ui-small ui-muted ca-pad">No item in this case matches the name / path / type rules{q ? ` and “${q}”` : ''}. Search by name to test any item, or upload a sample.</p>
            ) : cands.data.items.map((it) => (
              <button type="button" role="option" aria-selected={itemId === it.item_id} key={it.item_id} className={cx('ca-cand', itemId === it.item_id && 'is-selected')} onClick={() => setItemId(it.item_id)}>
                <span className="ca-cand__name">{it.name}</span>
                <span className="ca-cand__path ui-mono">{it.vpath}</span>
                <span className="ui-small ui-muted">{fmtNum(it.size)} B</span>
                {!it.matches_rules && <Badge size="sm" tone="warn" variant="soft">outside rules</Badge>}
              </button>
            ))}
          </div>
        )}
        <div className="ca-test__run">
          {plugin && (
            <Checkbox checked={confirm} onChange={setConfirm}
              label={<span className="ca-danger"><TriangleAlert size={14} /> Run this plugin&apos;s Python code for the test (audited with its SHA-256)</span>} />
          )}
          <Button variant="primary" size="sm" leadingIcon={<FlaskConical size={14} />} loading={busy} disabled={!canRun} onClick={run}>Run test</Button>
        </div>
      </Card>

      {err && <Card padding="md"><p className="ca-field__issue" role="alert"><CircleAlert size={14} /> {err}</p></Card>}
      {res && <TestResults res={res} onUseFields={onUseFields} kind={def.kind} />}
      {!res && !err && (
        <Card padding="lg"><EmptyState icon={<FlaskConical size={22} />} title="Preview parsed records" description="Pick a sample and run the test: you see every output's rows, the field types, the converted times and the errors per row before anything is saved or run on the case." /></Card>
      )}
    </div>
  );
}

function TestResults({ res, onUseFields, kind }: { res: TestResult; onUseFields: (outIdx: number, fields: FieldDef[]) => void; kind: string }) {
  const [oi, setOi] = useState(0);
  const o = res.outputs[Math.min(oi, res.outputs.length - 1)];
  const total = res.outputs.reduce((n, x) => n + x.total, 0);
  const errs = res.outputs.reduce((n, x) => n + x.error_count, 0) + res.errors.length;
  return (
    <Card padding="none" headingLevel={3} className="ca-results">
      <div className="ca-results__head">
        {res.matched ? <Badge tone="success" variant="soft" icon={<CircleCheck />}>Matched</Badge> : <Badge tone="alert" variant="soft" icon={<CircleAlert />}>Not matched</Badge>}
        <span className="ui-small"><span className="ca-strong">{fmtNum(total)}</span> record(s)</span>
        <span className={cx('ui-small', errs ? 'ca-danger' : 'ui-muted')}>{fmtNum(errs)} error(s)</span>
        {res.seconds != null && <span className="ui-small ui-muted">{res.seconds.toFixed(2)} s</span>}
        <span className="ui-small ui-muted ca-results__src">
          {res.item ? <>Item #{res.item.item_id} <span className="ui-mono">{res.item.name}</span></> : res.sample ? <>Sample <span className="ui-mono">{res.sample.sample_name}</span> (not stored)</> : null}
          {res.definition && <> · definition v{res.definition.version} <span className="ui-mono">{res.definition.sha256.slice(0, 12)}…</span></>}
        </span>
      </div>
      {(res.reasons.length > 0 || res.errors.length > 0) && (
        <ul className="ca-reasons">
          {res.reasons.map((r, i) => <li key={`r${i}`} className="ui-small ui-muted">{r}</li>)}
          {res.errors.map((r, i) => <li key={`e${i}`} className="ui-small ca-danger">{r}</li>)}
        </ul>
      )}
      {res.outputs.length > 1 && (
        <div className="ca-outtabs ca-pad">
          <PillTabs size="sm" variant="outline" aria-label="Test outputs" value={String(oi)} onChange={(v) => setOi(Number(v))}
            items={res.outputs.map((x, i) => ({ id: String(i), label: x.name, count: fmtNum(x.total) }))} />
        </div>
      )}
      {o && <OutputPreview o={o} onUse={kind !== 'python' && o.fields.some((f) => f.type === 'auto') ? () => onUseFields(Math.min(oi, res.outputs.length - 1), o.fields.map((f) => ({ name: f.name, source: f.name, type: 'text' }))) : undefined} />}
      {res.sample_artifact && (
        <details className="ca-sample">
          <summary className="ui-small">How the first record is stored (artifact JSON with provenance)</summary>
          <pre className="ui-mono ca-pre">{JSON.stringify(res.sample_artifact, null, 2)}</pre>
        </details>
      )}
    </Card>
  );
}

const show = (v: unknown) => (v === null || v === undefined ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v));

function OutputPreview({ o, onUse }: { o: TestOutput; onUse?: () => void }) {
  const cols = o.fields;
  const comm = o.records.some((r) => r.comm);
  return (
    <div className="ca-preview">
      <div className="ca-preview__meta">
        <span className="ui-small">Type <span className="ui-mono ca-strong">{o.conversation ? 'chat.message' : o.artifact_type}</span> · {o.category}</span>
        <span className="ui-small ui-muted">showing {fmtNum(o.records.length)} of {fmtNum(o.total)}{o.truncated ? ' (record limit reached)' : ''}</span>
        {onUse && <Button size="sm" variant="ghost" leadingIcon={<ListPlus size={14} />} onClick={onUse}>Use these columns as fields</Button>}
      </div>
      {o.errors.some((e) => e.record == null) && <p className="ca-field__issue ca-pad">{o.errors.filter((e) => e.record == null).map((e) => e.message).join(' · ')}</p>}
      {o.records.length === 0 ? <p className="ui-small ui-muted ca-pad">No records.</p> : (
        <div className="xa-tablewrap ca-preview__table">
          <table className="xa-table ca-ptable">
            <thead>
              <tr>
                <th className="is-num">#</th>
                <th>Time (UTC)</th>
                {cols.map((c) => <th key={c.name}>{c.name}<span className="ca-type">{c.type}</span></th>)}
                {comm && <th>Comms</th>}
                <th>Locator</th>
              </tr>
            </thead>
            <tbody>
              {o.records.map((r) => (
                <tr key={r.n} className={r.errors.length ? 'is-error' : undefined}>
                  <td className="is-num ui-muted">{r.n}</td>
                  <td className="ca-nowrap" title={r.ts_basis ?? undefined}>{r.ts ? r.ts.replace('T', ' ').replace('Z', '') : <span className="ui-muted">—</span>}</td>
                  {cols.map((c) => <td key={c.name} className={cx('ca-cell', c.type !== 'text' && 'ui-mono')} title={show(r.values[c.name])}>{show(r.values[c.name])}</td>)}
                  {comm && <td className="ca-cell ui-small">{r.comm ? `${r.comm.sender} → ${r.comm.recipient}` : ''}</td>}
                  <td className="ui-mono ui-small ca-nowrap">{r.locator}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {o.errors.some((e) => e.record != null) && (
        <div className="ca-rowerrs">
          <span className="ui-small ca-strong">Row errors</span>
          <ul>{o.errors.filter((e) => e.record != null).slice(0, 30).map((e, i) => <li key={i} className="ui-small"><span className="ui-mono">#{e.record}</span> {e.message}</li>)}</ul>
        </div>
      )}
    </div>
  );
}
