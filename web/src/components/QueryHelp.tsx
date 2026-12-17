import { useRef, useState } from 'react';
import { CircleHelp } from 'lucide-react';
import { Popover } from './ui';

const ROWS: [string, string][] = [
  ['cocaine shipment', 'All words (implicit AND). Bare words also match file names.'],
  ['cash OR transfer', 'Either term. Also AND, NOT and (parentheses).'],
  ['"bank transfer"', 'Exact phrase'],
  ['transf*', 'Prefix match'],
  ['NEAR(cash deposit, 5)', 'Terms within 5 words of each other'],
  ['name:invoice', 'Scope to file name (also content:, meta:)'],
  ['ext:pdf  cat:Email', 'File extension / category (category:"Web History")'],
  ['from:alice@x.test  to:…', 'Email sender / recipient'],
  ['custodian:Bob  tag:Relevant', 'Custodian / tag'],
  ['size>10mb', 'Size comparison (kb, mb, gb)'],
  ['after:2024-01-01  before:2024-06-30', 'Date range (document date)'],
  ['status:encrypted  dup:no', 'Processing status / duplicates (dup:yes|no)'],
  ['in:archive  in:email', 'Only items nested in archives / emails'],
  ['has:attachment  has:tagged', 'Also has:text'],
  ['has:ocr  is:scanned', 'Text recognised by OCR / scanned documents (is:needs_ocr = no OCR engine)'],
  ['lang:hi', 'Detected language'],
];

export function QueryHelpTable() {
  return (
    <table><tbody>{ROWS.map(([a, b]) => <tr key={a}><td>{a}</td><td className="muted">{b}</td></tr>)}</tbody></table>
  );
}

export default function QueryHelp({ onInsert }: { onInsert?: (s: string) => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  return (
    <>
      <button ref={ref} type="button" className="btn ghost sm icon" title="Query syntax" aria-label="Query syntax help" onClick={() => setOpen((o) => !o)}>
        <CircleHelp size={15} />
      </button>
      <Popover anchor={ref} open={open} onClose={() => setOpen(false)} align="right">
        <div className="help-pop">
          <div className="row" style={{ marginBottom: 8 }}>
            <b>Search syntax</b>
            <span className="faint small" style={{ marginLeft: 'auto' }}>Press <span className="kbd">/</span> to focus search</span>
          </div>
          <table><tbody>{ROWS.map(([a, b]) => (
            <tr key={a} style={{ cursor: onInsert ? 'pointer' : undefined }} onClick={() => { if (onInsert) { onInsert(a.split('  ')[0]); setOpen(false); } }}>
              <td>{a}</td><td className="muted">{b}</td>
            </tr>
          ))}</tbody></table>
          <div className="faint small" style={{ marginTop: 8 }}>Invalid syntax is reported under the search bar — it never breaks the results view.</div>
        </div>
      </Popover>
    </>
  );
}
