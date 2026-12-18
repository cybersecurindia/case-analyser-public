// Start screen: hero "Process new evidence", recent cases (ref3 rows) and system readiness.
import { Briefcase, CircleCheck, Disc3, Cpu, FolderOpen, FolderPlus, HardDrive, Inbox, ListChecks, Archive, ScanText, Settings2, TriangleAlert } from 'lucide-react';
import { Badge, Button, Card, Chip, EmptyState, ListRow, RowList, Skeleton, SkeletonGroup } from '../ui';
import { fmtBytes, fmtDate, fmtNum } from '../lib/format';
import { IconTile } from './bits';
import { useCaseRows, useReadiness, type ReadinessRow } from './hooks';
import type { Go } from './App';

const READY_ICON: Record<ReadinessRow['id'], JSX.Element> = {
  ocr: <ScanText size={18} />, '7z': <Archive size={18} />, pst: <Inbox size={18} />, cpu: <Cpu size={18} />,
};

function Readiness() {
  const rows = useReadiness();
  const ready = rows.filter((r) => r.ok).length;
  const checking = rows.some((r) => r.ok === undefined);
  return (
    <Card title="System readiness" subtitle="Tools on the processing machine"
      action={checking ? undefined : <Badge tone={ready === rows.length ? 'success' : 'warn'} size="md">{ready}/{rows.length} ready</Badge>}>
      <div className="pp-ready">
        {rows.map((r) => (
          <div key={r.id} className="pp-ready__row">
            <IconTile tone={r.ok === false ? 'orange' : 'neutral'}>{READY_ICON[r.id]}</IconTile>
            <div className="pp-ready__text">
              <div className="pp-ready__label">{r.label}</div>
              <div className="pp-ready__detail" title={r.detail}>{r.detail}</div>
              {r.chips && <div className="pp-chips">{r.chips.map((c) => <Chip key={c} tone="neutral" size="sm">{c}</Chip>)}</div>}
            </div>
            {r.ok === undefined ? <Skeleton variant="pill" width={56} height={20} />
              : r.ok ? <Badge tone="success" size="sm" variant="soft">Ready</Badge> : <Badge tone="warn" size="sm">Missing</Badge>}
          </div>
        ))}
      </div>
    </Card>
  );
}

const STEPS: [string, string, JSX.Element][] = [
  ['Case details', 'Name, reference, examiner and where the case folder is created.', <Briefcase key="c" size={16} />],
  ['Evidence sources', 'Pre-extracted logical folders, one per device or custodian — pre-scanned.', <HardDrive key="s" size={16} />],
  ['Options', 'Containers, e-mail stores, OCR, keyword lists, workers.', <Settings2 key="o" size={16} />],
  ['Process', 'Every file and nested item is hashed, indexed and (optionally) copied into the case.', <ListChecks key="p" size={16} />],
];

export default function StartScreen({ go, openPath, onOpenCase, opening }: { go: Go; openPath: (p: string) => void; onOpenCase: () => void; opening: string | null }) {
  const { rows, loading } = useCaseRows(14);
  return (
    <div className="pp-page pp-start">
      <div className="pp-start__grid">
        <div className="pp-stack">
          <Card variant="floating" padding="lg" className="pp-hero">
            <div className="pp-hero__main">
              <div className="ui-micro ui-muted">Case Processor</div>
              <h1 className="ui-display-l pp-hero__title">Process new evidence</h1>
              <p className="pp-hero__lead">Create a case, add evidence folders and process them into a self-contained, searchable case — then examine it in Case Examiner.</p>
              <div className="pp-hero__actions">
                <Button variant="primary" size="lg" leadingIcon={<FolderPlus size={17} />} onClick={() => go({ kind: 'new' })}>New case</Button>
                <Button variant="secondary" size="lg" leadingIcon={<FolderOpen size={17} />} onClick={onOpenCase}>Open case…</Button>
                <Button variant="ghost" size="lg" leadingIcon={<Disc3 size={17} />} onClick={() => go({ kind: 'acquire' })}>Acquire image…</Button>
                <span className="pp-hero__keys ui-small ui-muted"><kbd className="pp-kbd">Ctrl N</kbd> new · <kbd className="pp-kbd">Ctrl O</kbd> open</span>
              </div>
            </div>
            <ol className="pp-hero__steps" aria-label="How processing works">
              {STEPS.map(([t, d, ic], i) => (
                <li key={t} className="pp-hero__step">
                  <span className="pp-hero__num ui-tnum" aria-hidden="true">{i + 1}</span>
                  <div><div className="pp-hero__stept">{ic}{t}</div><div className="pp-hero__stepd">{d}</div></div>
                </li>
              ))}
            </ol>
          </Card>

          <Card title="Recent cases" subtitle={rows.length ? `${rows.length} case${rows.length === 1 ? '' : 's'} — click to open the processing dashboard` : undefined} padding="md">
            {rows.length === 0 ? (
              loading ? (
                <SkeletonGroup label="Loading cases…" className="pp-skel">
                  {[0, 1, 2].map((i) => <Skeleton key={i} variant="text" lines={2} />)}
                </SkeletonGroup>
              ) : (
                <EmptyState icon={<Briefcase size={22} />} title="No cases yet" description="Create your first case to start processing evidence."
                  actions={<Button variant="primary" leadingIcon={<FolderPlus size={15} />} onClick={() => go({ kind: 'new' })}>New case</Button>} />
              )
            ) : (
              <RowList aria-label="Recent cases" className="pp-rows">
                {rows.map((r, i) => (
                  <ListRow key={r.path} tabIndex={i === 0 ? 0 : -1}
                    title={r.name}
                    badge={r.error ? <Badge tone="alert" size="sm" title={r.error}>Unavailable</Badge> : opening === r.path ? <Badge tone="info" size="sm" variant="soft">Opening…</Badge> : undefined}
                    leading={<IconTile tone={r.recent ? 'lavender' : 'neutral'}><Briefcase size={17} /></IconTile>}
                    metrics={r.items !== undefined && !r.error ? [`${fmtNum(r.items)} items`, fmtBytes(r.bytes)] : undefined}
                    secondary={<span className="ui-mono pp-path" title={r.path}>{r.path}</span>}
                    tertiary={r.examiner ? `Examiner ${r.examiner}` : undefined}
                    status={`${r.recent ? 'Opened' : 'Created'} ${fmtDate(r.when, { seconds: false, zone: false })}`}
                    onClick={() => { if (!opening) openPath(r.path); }}
                    aria-disabled={!!opening || undefined}
                  />
                ))}
              </RowList>
            )}
          </Card>
        </div>
        <div className="pp-stack">
          <Readiness />
          <Card variant="nested" padding="md" className="pp-tipcard">
            <div className="pp-tip">
              <CircleCheck size={18} className="pp-ok" aria-hidden="true" />
              <div>
                <div className="pp-tip__t">Hashed and verifiable</div>
                <div className="pp-tip__d">Every file and nested item gets MD5, SHA-1 and SHA-256; each evidence source gets a SHA-256 manifest for later verification.</div>
              </div>
            </div>
            <div className="pp-tip">
              <TriangleAlert size={18} className="pp-warn" aria-hidden="true" />
              <div>
                <div className="pp-tip__t">Nothing is skipped silently</div>
                <div className="pp-tip__d">Encrypted, damaged or unsupported items are recorded in the case and listed under Problem items with the reason.</div>
              </div>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
