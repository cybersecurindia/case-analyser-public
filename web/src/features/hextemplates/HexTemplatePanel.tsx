// Template view for the hex viewer: decode the bytes at an offset into named fields (JSON templates, read-only).
import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Badge, Button, Dialog, cx } from '../../ui';
import { useToast } from '../../components/ui';
import { hexTplApi, type HexTemplateField } from './api';
import './hextemplates.css';

export interface HexHighlight { start: number; len: number }

const hex = (n: number, w = 8) => n.toString(16).padStart(w, '0');

/** Hex + ASCII of one 16-byte row with the bytes inside ``hl`` marked (used by the hex viewer while a template
 * field is selected). ``base`` = absolute offset of the row's first byte. */
export function HexRowBytes({ bytes, base, hl }: { bytes: number[]; base: number; hl: HexHighlight }) {
  const inHl = (i: number) => base + i >= hl.start && base + i < hl.start + hl.len;
  return (
    <>
      <span>
        {Array.from({ length: 16 }, (_, i) => {
          const b = bytes[i];
          const sep = i === 15 ? '' : i === 7 ? '  ' : ' ';
          if (b === undefined) return <span key={i}>{'  ' + sep}</span>;
          return <span key={i}><span className={cx(inHl(i) && 'hxt-hl')}>{b.toString(16).padStart(2, '0')}</span>{sep}</span>;
        })}
      </span>
      <span className="ax-hexrow__asc">
        {bytes.map((b, i) => <span key={i} className={cx(inHl(i) && 'hxt-hl')}>{b >= 32 && b < 127 ? String.fromCharCode(b) : '.'}</span>)}
      </span>
    </>
  );
}

export function HexTemplatePanel({ cid, itemId, defaultOffset, onHighlight, onClose }: {
  cid: string; itemId: number; defaultOffset: number;
  onHighlight: (hl: HexHighlight | null) => void; onClose: () => void;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ['hex-templates'], queryFn: hexTplApi.list, staleTime: 60_000 });
  const [tid, setTid] = useState<string>(() => { try { return localStorage.getItem('ca.hexTemplate') || 'ntfs_file_record'; } catch { return 'ntfs_file_record'; } });
  const [offText, setOffText] = useState(`0x${defaultOffset.toString(16)}`);
  const [applied, setApplied] = useState<{ tid: string; offset: number } | null>(null);
  const [sel, setSel] = useState<number | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  useEffect(() => { setOffText(`0x${defaultOffset.toString(16)}`); }, [defaultOffset]);
  useEffect(() => { setApplied(null); setSel(null); onHighlight(null); }, [itemId]); // eslint-disable-line react-hooks/exhaustive-deps

  const parseOff = (s: string): number | null => {
    const t = s.trim().toLowerCase();
    const n = t.startsWith('0x') ? parseInt(t.slice(2), 16) : /^[0-9]+$/.test(t) ? parseInt(t, 10) : NaN;
    return Number.isFinite(n) && n >= 0 ? n : null;
  };
  const res = useQuery({
    queryKey: ['hex-template', cid, itemId, applied?.tid, applied?.offset],
    queryFn: () => hexTplApi.decode(cid, itemId, applied!.tid, applied!.offset),
    enabled: !!applied, retry: false,
  });
  const sugg = useQuery({
    queryKey: ['hex-template-suggest', cid, itemId, parseOff(offText)],
    queryFn: () => hexTplApi.suggest(cid, itemId, parseOff(offText) ?? 0),
    enabled: false, retry: false,
  });
  const groups = useMemo(() => {
    const m = new Map<string, { id: string; name: string; source?: string }[]>();
    for (const t of list.data?.templates || []) {
      const k = t.category || 'Other';
      if (!m.has(k)) m.set(k, []);
      m.get(k)!.push(t);
    }
    return [...m.entries()];
  }, [list.data]);
  const current = list.data?.templates.find((t) => t.id === tid);

  const apply = (id = tid) => {
    const off = parseOff(offText);
    if (off == null) { toast('error', 'Offset must be a decimal number or 0x-prefixed hex'); return; }
    setTid(id);
    try { localStorage.setItem('ca.hexTemplate', id); } catch { /* ignore */ }
    setSel(null); onHighlight(null);
    setApplied({ tid: id, offset: off });
  };
  const pick = (f: HexTemplateField, i: number) => {
    setSel(i);
    onHighlight(f.size > 0 ? { start: f.offset, len: f.size } : null);
  };

  return (
    <section className="hxt" aria-label="Data-structure template">
      <div className="hxt-bar">
        <label className="hxt-lab">Template
          <select className="hxt-input" value={tid} onChange={(e) => setTid(e.target.value)} aria-label="Template">
            {groups.map(([cat, ts]) => (
              <optgroup key={cat} label={cat}>
                {ts.map((t) => <option key={t.id} value={t.id}>{t.name}{t.source === 'user' ? ' (user)' : ''}</option>)}
              </optgroup>
            ))}
          </select>
        </label>
        <label className="hxt-lab">at offset
          <input className="hxt-input hxt-off ui-tnum" value={offText} onChange={(e) => setOffText(e.target.value)} aria-label="Template offset"
            onKeyDown={(e) => { if (e.key === 'Enter') apply(); }} />
        </label>
        <Button size="sm" variant="primary" onClick={() => apply()}>Apply</Button>
        <Button size="sm" variant="ghost" onClick={() => sugg.refetch()}>Suggest</Button>
        <span className="ax-push" />
        <Button size="sm" variant="ghost" onClick={() => setAddOpen(true)}>Add template…</Button>
        <Button size="sm" variant="ghost" onClick={() => { onHighlight(null); onClose(); }}>Close</Button>
      </div>
      {current?.description && <div className="hxt-desc">{current.description}{current.applies_at ? ` Apply at: ${current.applies_at}.` : ''}</div>}
      {sugg.data && (
        <div className="hxt-sugg" role="status">
          {sugg.data.suggestions.length === 0 ? <span className="ax-muted">No template signature matches at this offset.</span> : (
            <>
              <span className="ax-muted">Signatures match:</span>
              {sugg.data.suggestions.map((s) => <button key={s.id} type="button" className="hxt-chip" onClick={() => apply(s.id)}>{s.name}</button>)}
            </>
          )}
        </div>
      )}
      {res.error && <div className="hxt-err" role="alert">{(res.error as Error).message}</div>}
      {res.data && (
        <>
          <div className={cx('hxt-status', res.data.matches ? 'is-ok' : 'is-warn')} role="status">
            {res.data.matches
              ? <>Expected values (signatures) match at 0x{hex(res.data.base)}.</>
              : <>Does not look like a {res.data.template.name} at 0x{hex(res.data.base)}: {res.data.mismatches.join(', ') || 'no expected values'} differ.</>}
            <span className="hxt-notice">{res.data.notice}</span>
          </div>
          <div className="hxt-table" role="table" aria-label="Decoded fields">
            <div className="hxt-row hxt-head" role="row">
              <span role="columnheader">Offset</span><span role="columnheader">Size</span><span role="columnheader">Field</span><span role="columnheader">Value</span>
            </div>
            {res.data.fields.map((f, i) => (
              <div key={i} role="row" tabIndex={0} aria-selected={sel === i}
                className={cx('hxt-row', f.group && 'is-group', sel === i && 'is-sel', f.ok === false && 'is-bad', f.error && 'is-err')}
                onClick={() => pick(f, i)} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(f, i); } }}
                title={[f.type, f.raw ? `bytes: ${f.raw}` : '', f.note || ''].filter(Boolean).join('\n')}>
                <span className="ui-tnum hxt-mono">0x{hex(f.offset)}</span>
                <span className="ui-tnum">{f.size || ''}</span>
                <span style={{ paddingLeft: f.depth * 14 }}>{f.name}</span>
                <span className="hxt-val">
                  {f.error ? <em>{f.error}</em> : f.display}
                  {f.ok === false && <Badge tone="warn" size="sm">≠ expected</Badge>}
                  {f.ok === true && <Badge tone="success" size="sm">ok</Badge>}
                </span>
              </div>
            ))}
          </div>
          {res.data.errors.length > 0 && <div className="hxt-err">{res.data.errors.join('; ')}</div>}
        </>
      )}
      {!applied && !res.data && <div className="hxt-desc ax-muted">Pick a structure and an offset (defaults to the selected row), then Apply. Click a field to highlight its bytes.</div>}
      <AddTemplateDialog open={addOpen} onClose={() => setAddOpen(false)} userDir={list.data?.user_dir || null}
        onSaved={(id) => { qc.invalidateQueries({ queryKey: ['hex-templates'] }); setTid(id); toast('success', `Template ${id} saved`); }} />
    </section>
  );
}

const EXAMPLE = `{
  "id": "my_record",
  "name": "My record",
  "category": "User",
  "endian": "little",
  "fields": [
    {"name": "Magic", "type": "ascii", "size": 4, "expect": "ABCD"},
    {"name": "Length", "type": "u32", "unit": "bytes"},
    {"name": "Created", "type": "filetime"},
    {"name": "Name", "type": "utf16le", "size": "{Length}*2"}
  ]
}`;

function AddTemplateDialog({ open, onClose, onSaved, userDir }: { open: boolean; onClose: () => void; onSaved: (id: string) => void; userDir: string | null }) {
  const [text, setText] = useState(EXAMPLE);
  const [errors, setErrors] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    let t: unknown;
    try { t = JSON.parse(text); } catch (e) { setErrors([`Not valid JSON: ${(e as Error).message}`]); return; }
    setBusy(true);
    try {
      const v = await hexTplApi.validate(t);
      if (v.errors.length) { setErrors(v.errors); return; }
      const r = await hexTplApi.save(t);
      setErrors([]);
      onSaved(r.id);
      onClose();
    } catch (e) {
      setErrors([(e as Error).message]);
    } finally { setBusy(false); }
  };
  return (
    <Dialog open={open} onClose={onClose} title="Add a data-structure template" size="lg"
      description={<>Templates are JSON (field name, type, optional offset/size/expect/enum/flags). They only interpret bytes. Saved to {userDir ? <code>{userDir}</code> : 'the user template folder'}; copy the .json files there to share them.</>}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={busy} onClick={save}>Validate and save</Button></>}>
      <textarea className="hxt-json" value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} aria-label="Template JSON" rows={16} />
      {errors.length > 0 && <ul className="hxt-err">{errors.map((e) => <li key={e}>{e}</li>)}</ul>}
    </Dialog>
  );
}
