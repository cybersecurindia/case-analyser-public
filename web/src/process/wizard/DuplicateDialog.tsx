// "This looks like evidence #2 'Takeout May' already in this case" — cancel / add anyway / add new items only.
import { CopyCheck, FilePlus, X } from 'lucide-react';
import { fmtBytes, fmtNum } from '../../lib/format';
import { Button, Dialog } from '../../ui';
import type { DupCheck, DupMatch } from '../api';
import type { SourceDraft } from './Wizard';

export function dupSummary(m: DupMatch): string {
  const head = `This looks like evidence #${m.evidence_id} “${m.label}” already in this case`;
  if (m.match === 'overlap') return `${head} — ${m.text}.`;
  if (m.match === 'same_path') return `${head} — ${m.text}.`;
  return `${head} (${m.text}).`;
}

export default function DuplicateDialog({ source, check, onCancel, onAll, onNewOnly }: {
  source: SourceDraft; check: DupCheck; onCancel: () => void; onAll: () => void; onNewOnly: () => void;
}) {
  const m = check.matches[0];
  const fp = check.fingerprint;
  return (
    <Dialog open onClose={onCancel} dismissible={false} size="md" title="This source may already be in the case"
      description={dupSummary(m)}
      footer={<>
        <Button variant="ghost" leadingIcon={<X size={15} />} onClick={onCancel}>Cancel — don't add</Button>
        <Button variant="secondary" leadingIcon={<CopyCheck size={15} />} onClick={onAll}>Add anyway</Button>
        <Button variant="primary" leadingIcon={<FilePlus size={15} />} onClick={onNewOnly}>Add new items only</Button>
      </>}>
      <div className="pp-dup">
        <dl className="pp-kv">
          <div className="pp-kv__row"><dt>Source</dt><dd className="ui-mono pp-break">{source.path}</dd></div>
          {fp.files != null && <div className="pp-kv__row"><dt>Files</dt><dd className="ui-tnum">{fmtNum(fp.files)}{fp.partial ? '+' : ''} · {fmtBytes(fp.bytes || 0)}</dd></div>}
          {check.matches.map((x) => (
            <div key={`${x.evidence_id}-${x.match}`} className="pp-kv__row">
              <dt>Evidence #{x.evidence_id}</dt>
              <dd><b>{x.label}</b> <span className="ui-muted">· {x.text}{x.files != null ? ` · ${fmtNum(x.files)} files in case` : ''}</span>
                <div className="ui-small ui-mono ui-muted pp-break">{x.source_root}</div></dd>
            </div>
          ))}
        </dl>
        <p className="ui-small ui-muted">
          <b>Add new items only</b> adds just the files whose content (SHA-256) is not yet in the case — useful for an
          incremental export. Files already present are counted and listed in the processing and exception reports
          (found = new + already present), not added as items.
        </p>
      </div>
    </Dialog>
  );
}
