import { Briefcase, HardDrive, ListChecks, Pencil, Settings2, TriangleAlert } from 'lucide-react';
import { joinPath } from '../../lib/desktop';
import { fmtBytes, fmtNum } from '../../lib/format';
import type { KeywordList } from '../../api/types';
import { SectionCard } from '../bits';
import { PRESETS, loadProfiles, optionsSummary, parsePasswords } from '../options';
import type { WizardState } from './Wizard';

const slug = (s: string) => s.trim().replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 60) || 'case';

export default function ReviewStep({ mode, st, caseName, casePath, existingLists, cpu, error, onEdit }: {
  mode: 'new' | 'add'; st: WizardState; caseName?: string; casePath?: string; existingLists: KeywordList[]; cpu?: number;
  error: string | null; onEdit: (step: string) => void;
}) {
  const f = st.form;
  const prof = [...PRESETS, ...loadProfiles()].find((p) => p.id === st.profileId);
  const lists = st.keywordLists.filter((l) => l.name.trim() && l.terms.trim());
  const totals = st.sources.reduce((a, s) => ({
    files: a.files + (s.scan?.files || 0), bytes: a.bytes + (s.scan?.bytes || 0), containers: a.containers + (s.scan?.containers.total || 0),
    partial: a.partial || !!s.scan?.partial,
  }), { files: 0, bytes: 0, containers: 0, partial: false });
  const pw = parsePasswords(st.passwords).length;
  const edit = (s: string) => <button className="btn ghost sm" onClick={() => onEdit(s)}><Pencil size={12} /> Edit</button>;

  return (
    <div className="col" style={{ gap: 16 }}>
      <div className="pp-step-h">
        <h2>Review & start</h2>
        <p className="muted">Processing runs in the background — you can close this window; it continues and the dashboard picks it up again when you reopen the case.</p>
      </div>
      {error && <div className="qerror" style={{ margin: 0 }}><b>Could not start.</b> {error}</div>}

      <div className="pp-review-grid">
        <SectionCard title="Case" icon={<Briefcase size={15} />} right={mode === 'new' ? edit('case') : null}>
          {mode === 'new' ? (
            <div className="pp-kv">
              <div>Name</div><div><b>{f.name}</b></div>
              <div>Case number</div><div>{f.case_number || '—'}</div>
              <div>Examiner</div><div>{f.examiner || '—'}</div>
              <div>Agency / unit</div><div>{[f.agency, f.unit].filter(Boolean).join(' / ') || '—'}</div>
              {f.description && <><div>Description</div><div className="pre">{f.description}</div></>}
              <div>Case folder</div><div className="mono small">{joinPath(f.location, `${slug(f.name)}.case`)}</div>
            </div>
          ) : (
            <div className="pp-kv">
              <div>Case</div><div><b>{caseName}</b></div>
              <div>Case folder</div><div className="mono small">{casePath}</div>
            </div>
          )}
        </SectionCard>

        <SectionCard title="Processing options" icon={<Settings2 size={15} />} sub={prof ? `profile: ${prof.name}` : undefined} right={edit('options')}>
          <div className="pp-chipset">
            {optionsSummary(st.options).map((x) => <span key={x} className="pp-extchip">{x}</span>)}
            {pw > 0 && <span className="pp-extchip">{pw} password{pw > 1 ? 's' : ''}</span>}
            <span className="pp-extchip">MD5 · SHA-1 · SHA-256</span>
          </div>
          {st.options.workers === null && cpu ? <div className="faint small" style={{ marginTop: 8 }}>{cpu} parallel workers.</div> : null}
          <div className="pp-sep" />
          <div className="row small" style={{ gap: 8 }}><ListChecks size={14} className="faint" />
            {lists.length || existingLists.length
              ? <span>{[...lists.map((l) => `${l.name.trim()} (${l.terms.split(/\r?\n/).filter((x) => x.trim()).length})`), ...existingLists.map((l) => `${l.name} (existing)`)].join(' · ')}</span>
              : <span className="faint">No keyword lists — they can also be run later in Case Examiner.</span>}
          </div>
        </SectionCard>
      </div>

      <SectionCard title="Evidence sources" icon={<HardDrive size={15} />} sub={`${st.sources.length} — processed in this order`} right={edit('sources')} bodyClass="flush">
        <table className="tbl">
          <thead><tr><th style={{ width: 32 }}>#</th><th>Label</th><th>Custodian</th><th>Folder</th><th className="num">Files</th><th className="num">Size</th><th className="num">Containers</th></tr></thead>
          <tbody>
            {st.sources.map((s, i) => (
              <tr key={s.key}>
                <td className="faint">{i + 1}</td>
                <td><b>{s.label || '(folder name)'}</b>{s.notes && <div className="faint small ellipsis" style={{ maxWidth: 260 }} title={s.notes}>{s.notes}</div>}</td>
                <td>{s.custodian || <span className="faint">—</span>}</td>
                <td className="mono small ellipsis" style={{ maxWidth: 420 }} title={s.path}>{s.path}</td>
                <td className="num">{s.scan ? fmtNum(s.scan.files) + (s.scan.partial ? '+' : '') : '—'}</td>
                <td className="num">{s.scan ? fmtBytes(s.scan.bytes) : '—'}</td>
                <td className="num">{s.scan ? fmtNum(s.scan.containers.total) : '—'}</td>
              </tr>
            ))}
          </tbody>
          <tfoot><tr className="pp-tfoot"><td /><td colSpan={3}><b>Total</b></td><td className="num"><b>{fmtNum(totals.files)}{totals.partial ? '+' : ''}</b></td><td className="num"><b>{fmtBytes(totals.bytes)}</b></td><td className="num"><b>{fmtNum(totals.containers)}</b></td></tr></tfoot>
        </table>
      </SectionCard>
      {!st.options.store_natives && (
        <div className="pp-warnline"><TriangleAlert size={13} /> Index-only: keep the source folders available — previews and exports of loose files read from them.</div>
      )}
    </div>
  );
}
