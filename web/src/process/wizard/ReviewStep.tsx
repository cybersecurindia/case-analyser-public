import { Briefcase, HardDrive, ListChecks, Pencil, Settings2, Smartphone, TriangleAlert } from 'lucide-react';
import { joinPath } from '../../lib/desktop';
import { fmtBytes, fmtNum } from '../../lib/format';
import { Badge, Button, Card, Chip, ListRow, StatNumber } from '../../ui';
import { IMAGE_PROFILES } from '../../features/images';
import type { KeywordList } from '../../api/types';
import { IconTile, KV, Note, splitUnit } from '../bits';
import { PRESETS, loadProfiles, optionsSummary, parsePasswords } from '../options';
import { caseSlug } from './CaseStep';
import { EstimateCard } from '../../features/speed';
import type { WizardState } from './Wizard';
import { MobileChips, mobileMetrics } from './MobileSource';

export default function ReviewStep({ mode, st, caseName, casePath, existingLists, cpu, error, onEdit }: {
  mode: 'new' | 'add'; st: WizardState; caseName?: string; casePath?: string; existingLists: KeywordList[]; cpu?: number;
  error: string | null; onEdit: (step: string) => void;
}) {
  const f = st.form;
  const prof = [...PRESETS, ...loadProfiles()].find((p) => p.id === st.profileId);
  const lists = st.keywordLists.filter((l) => l.name.trim() && l.terms.trim());
  const totals = st.sources.reduce((a, s) => ({
    files: a.files + (s.scan?.files || 0), bytes: a.bytes + (s.scan?.bytes || s.image?.probe?.size || s.mobile?.size || 0), containers: a.containers + (s.scan?.containers.total || 0),
    mail: a.mail + (s.scan?.containers.mail_stores || 0), partial: a.partial || !!s.scan?.partial,
  }), { files: 0, bytes: 0, containers: 0, mail: 0, partial: false });
  const pw = parsePasswords(st.passwords).length;
  const nImg = st.sources.filter((s) => s.kind === 'image').length;
  const edit = (s: string, what: string) => <Button variant="ghost" size="sm" leadingIcon={<Pencil size={13} />} onClick={() => onEdit(s)} aria-label={`Edit ${what}`}>Edit</Button>;
  const [size, unit] = splitUnit(fmtBytes(totals.bytes));

  return (
    <div className="pp-stack">
      {error && <Note tone="alert" icon={<TriangleAlert size={15} />}><b>Could not start.</b> {error}</Note>}

      <Card variant="floating" padding="lg" className="pp-review"
        eyebrow={mode === 'new' ? 'Ready to create and process' : `Ready to add to ${caseName || 'the case'}`}
        title={mode === 'new' ? f.name : caseName}>
        <div className="pp-review__stats">
          <StatNumber size="xl" value={fmtNum(st.sources.length)} label={`evidence source${st.sources.length === 1 ? '' : 's'}`} />
          {nImg > 0 && nImg === st.sources.length
            ? <StatNumber size="xl" value={fmtNum(nImg)} label={`disk image${nImg === 1 ? '' : 's'} (files counted while processing)`} />
            : <StatNumber size="xl" value={`${fmtNum(totals.files)}${totals.partial ? '+' : ''}`} label={nImg ? `files (pre-scan) + ${nImg} disk image${nImg === 1 ? '' : 's'}` : 'files (pre-scan)'} />}
          <StatNumber size="xl" value={size} unit={unit} label="source data" />
          <StatNumber size="xl" value={fmtNum(totals.containers)} label={`containers${totals.mail ? ` · ${fmtNum(totals.mail)} mail store${totals.mail === 1 ? '' : 's'}` : ''}`} />
        </div>
        <hr className="ui-dashed-rule" />
        <div className="pp-review__grid">
          <section className="pp-review__sec" aria-label="Case">
            <div className="pp-review__h"><IconTile size={30}><Briefcase size={16} /></IconTile><span>Case</span>{mode === 'new' && edit('case', 'case details')}</div>
            {mode === 'new' ? (
              <KV rows={[
                ['Name', <b key="n">{f.name}</b>],
                ['Case number', f.case_number || '—'],
                ['Examiner', f.examiner || '—'],
                ['Agency / unit', [f.agency, f.unit].filter(Boolean).join(' / ') || '—'],
                ...(f.description ? [['Description', <span key="d" className="pp-pre">{f.description}</span>] as [string, JSX.Element]] : []),
                ['Case folder', <span key="p" className="ui-mono pp-break">{joinPath(f.location, `${caseSlug(f.name)}.case`)}</span>],
              ]} />
            ) : (
              <KV rows={[['Case', <b key="n">{caseName}</b>], ['Case folder', <span key="p" className="ui-mono pp-break">{casePath}</span>]]} />
            )}
          </section>
          <section className="pp-review__sec" aria-label="Processing options">
            <div className="pp-review__h"><IconTile size={30}><Settings2 size={16} /></IconTile><span>Processing options</span>{prof && <Chip tone="dark" size="sm">{prof.name}</Chip>}{edit('options', 'processing options')}</div>
            <div className="pp-chips">
              {optionsSummary(st.options).map((x) => <Chip key={x} tone="neutral" size="sm">{x}</Chip>)}
              {pw > 0 && <Chip tone="lavender" size="sm">{pw} password{pw > 1 ? 's' : ''}</Chip>}
              <Chip tone="lime" size="sm">MD5 · SHA-1 · SHA-256</Chip>
            </div>
            {st.options.workers === null && cpu ? <div className="ui-small ui-muted">{cpu} parallel workers.</div> : null}
            <EstimateCard paths={st.sources.filter((s) => s.kind !== 'image' && s.kind !== 'mobile').map((s) => s.path)} nImages={nImg}
              options={{ ...st.options, workers: st.options.workers ?? undefined }} />
            <div className="pp-review__kw">
              <ListChecks size={15} aria-hidden="true" />
              {lists.length || existingLists.length
                ? <span>{[...lists.map((l) => `${l.name.trim()} (${l.terms.split(/\r?\n/).filter((x) => x.trim()).length})`), ...existingLists.map((l) => `${l.name} (existing)`)].join(' · ')}</span>
                : <span className="ui-muted">No keyword lists — they can also be run later in MIRA Examine.</span>}
            </div>
          </section>
        </div>
      </Card>

      <Card padding="md" title={<span className="pp-optcard__title"><IconTile size={32}><HardDrive size={17} /></IconTile>Evidence sources</span>}
        subtitle={`${st.sources.length} — processed in this order`} action={edit('sources', 'evidence sources')}>
        <div className="pp-rows">
          {st.sources.map((s, i) => (
            <ListRow key={s.key}
              leading={<span className="pp-ordinal ui-tnum">{i + 1}</span>}
              title={s.label || (s.kind === 'image' ? '(image name)' : s.kind === 'mobile' ? '(extraction name)' : '(folder name)')}
              badge={s.kind === 'image' ? <Badge tone="lavender" size="sm">Disk image</Badge>
                : s.kind === 'mobile' ? <Badge tone="lavender" size="sm" icon={<Smartphone size={11} />}>{s.mobile?.mobile ? 'Mobile extraction' : 'Single file'}</Badge> : undefined}
              metrics={s.kind === 'mobile' ? [...(mobileMetrics(s.mobile) || ['—']), ...(s.mobile?.encrypted ? [s.mobilePassword?.trim() || !s.mobile.password_needed ? 'password supplied' : 'encrypted, no password'] : [])]
                : s.kind === 'image' && s.image?.probe ? [s.image.probe.format.toUpperCase(), fmtBytes(s.image.probe.size), IMAGE_PROFILES.find((p) => p.id === s.image!.options.image_profile)?.name || '', s.image.options.verify_image ? 'verify' : 'no verify']
                : s.scan ? [`${fmtNum(s.scan.files)}${s.scan.partial ? '+' : ''} files`, fmtBytes(s.scan.bytes), `${fmtNum(s.scan.containers.total)} containers`] : ['—']}
              secondary={<span className="ui-mono pp-path" title={s.path}>{s.path}</span>}
              tertiary={s.targeted?.length ? <span className="pp-chips"><Chip tone="lavender" size="sm">Targeted: Remote access only — other files listed with metadata</Chip></span>
                : s.kind === 'mobile' && s.mobile ? <MobileChips p={s.mobile} /> : s.notes ? <span className="ui-muted" title={s.notes}>{s.notes}</span> : undefined}
              status={s.custodian || 'No custodian'}
            />
          ))}
        </div>
      </Card>
      {!st.options.store_natives && (
        <Note tone="warn" icon={<TriangleAlert size={15} />}>Index-only: keep the source folders available — previews and exports of loose files read from them.</Note>
      )}
    </div>
  );
}
