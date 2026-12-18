// Item detail "File system" tab (items from disk images): volume, record ids, attributes, owner, allocation,
// $STANDARD_INFORMATION vs $FILE_NAME timestamps with a mismatch *indicator*, and the MACB timeline.
import { useQuery } from '@tanstack/react-query';
import { TriangleAlert, Info } from 'lucide-react';
import { fmtDate, fmtNum, tzLabel } from '../../lib/format';
import { Badge, EmptyState, Skeleton, SkeletonGroup, cx } from '../../ui';
import { flag, fsLabel, imgApi, toIso, volumeName, type FsInfo } from './api';
import { ImgNote, Kv } from './parts';
import { MacbTimeline } from './MacbTimeline';
import { RecoverySection } from './recovery';
import { CarvedSection } from './carving';
import './images.css';

export const fsKey = (cid: string, itemId: number) => ['case', cid, 'itemfs', itemId] as const;

/** GET /items/{id}/fs — null when the item has no file-system metadata (not from a disk image). */
export function useItemFs(cid: string, itemId: number | null | undefined, enabled = true) {
  return useQuery({
    queryKey: fsKey(cid, itemId ?? -1), queryFn: () => imgApi.fs(cid, itemId!),
    enabled: enabled && itemId != null && !!cid, staleTime: 5 * 60_000, retry: false, meta: { silent: true },
  });
}

/** Minimal item shape the tab needs (ItemDetail satisfies it). */
export interface FsItem {
  id: number; name: string; parent_id: number | null; is_dir: boolean;
  mtime: string | null; ctime: string | null; atime?: string | null; meta?: Record<string, unknown> | null;
}

const ATTR_BITS: [number, string][] = [
  [0x1, 'READONLY'], [0x2, 'HIDDEN'], [0x4, 'SYSTEM'], [0x10, 'DIRECTORY'], [0x20, 'ARCHIVE'], [0x40, 'DEVICE'], [0x80, 'NORMAL'],
  [0x100, 'TEMPORARY'], [0x200, 'SPARSE'], [0x400, 'REPARSE_POINT'], [0x800, 'COMPRESSED'], [0x1000, 'OFFLINE'],
  [0x2000, 'NOT_CONTENT_INDEXED'], [0x4000, 'ENCRYPTED'],
];
export function attrList(a: FsInfo['attributes']): string[] {
  if (a == null || a === '') return [];
  if (Array.isArray(a)) return a.map(String);
  const n = typeof a === 'number' ? a : /^(0x)?[0-9a-f]+$/i.test(a) ? parseInt(a, a.startsWith('0x') ? 16 : 10) : NaN;
  if (Number.isNaN(n)) return String(a).split(/[\s,|]+/).filter(Boolean);
  return ATTR_BITS.filter(([b]) => n & b).map(([, l]) => l);
}

const secs = (v: string | null) => (v ? Date.parse(v) / 1000 : null);

export interface TimePair { key: string; label: string; si: string | null; fn: string | null; differs: boolean }

export function timePairs(fs: FsInfo, item?: FsItem | null): TimePair[] {
  const si = {
    created: toIso(fs.si_created ?? fs.created) ?? (fs.fs_type === 'ntfs' || fs.fs_type === 'fat' || fs.fs_type === 'exfat' ? item?.ctime ?? null : null),
    modified: toIso(fs.si_modified ?? fs.modified) ?? item?.mtime ?? null,
    accessed: toIso(fs.si_accessed ?? fs.accessed) ?? item?.atime ?? null,
    changed: toIso(fs.changed) ?? (fs.fs_type === 'ext' ? item?.ctime ?? null : null),
  };
  const fn = { created: toIso(fs.fn_created), modified: toIso(fs.fn_modified), accessed: toIso(fs.fn_accessed), changed: toIso(fs.fn_changed) };
  const L = { created: 'Created (B)', modified: 'Modified (M)', accessed: 'Accessed (A)', changed: 'Changed (C)' } as const;
  return (Object.keys(L) as (keyof typeof L)[]).map((k) => {
    const a = secs(si[k]), b = secs(fn[k]);
    return { key: k, label: L[k], si: si[k], fn: fn[k], differs: a != null && b != null && Math.abs(a - b) >= 1 };
  });
}

/** Indicator only: $SI created/modified earlier than $FN created (classic back-dating pattern) or $SI created ≠ $FN created. */
export function timestampIndicator(pairs: TimePair[]): { level: 'strong' | 'weak'; text: string } | null {
  const c = pairs.find((p) => p.key === 'created');
  const m = pairs.find((p) => p.key === 'modified');
  const siC = secs(c?.si ?? null), fnC = secs(c?.fn ?? null), siM = secs(m?.si ?? null);
  if (siC != null && fnC != null && siC + 1 <= fnC) return { level: 'strong', text: '$STANDARD_INFORMATION created time is earlier than $FILE_NAME created time.' };
  if (siM != null && fnC != null && siM + 1 <= fnC) return { level: 'strong', text: '$STANDARD_INFORMATION modified time is earlier than $FILE_NAME created time.' };
  if (c?.differs) return { level: 'weak', text: 'Created times in $STANDARD_INFORMATION and $FILE_NAME differ.' };
  return null;
}

const bool = (v: boolean | null, yes: string, no: string) => (v == null ? '—' : v ? yes : no);

export function FileSystemTab({ cid, itemId, item, onSelect }: { cid: string; itemId: number; item?: FsItem | null; onSelect?: (id: number) => void }) {
  const q = useItemFs(cid, itemId);
  if (q.isLoading) return <SkeletonGroup><Skeleton lines={8} /></SkeletonGroup>;
  if (q.error) return <EmptyState size="sm" title="Could not load file-system details" description={(q.error as Error).message} />;
  const fs = q.data;
  if (!fs) return <EmptyState size="sm" title="No file-system details" description="Only items read from a disk image carry file-system metadata." />;
  const deleted = flag(fs.deleted);
  const allocated = flag(fs.allocated);
  const isNtfs = fs.fs_type === 'ntfs';
  const pairs = timePairs(fs, item);
  const hasFn = pairs.some((p) => p.fn);
  const ind = isNtfs ? timestampIndicator(pairs) : null;
  const attrs = attrList(fs.attributes);
  const listed = fs.listed_only || fs.processing === 'listed_only' || item?.meta?.processing === 'listed_only';
  const vol = fs.volume ? volumeName({ id: fs.volume.id || fs.volume_id || '?', fs_type: fs.volume.fs_type ?? fs.fs_type, label: fs.volume.label ?? null }) : fs.volume_id;
  return (
    <div className="img-fstab" data-testid="fs-tab">
      <div className="img-fstab__badges">
        {deleted ? <Badge tone="alert" size="sm">Deleted</Badge> : <Badge tone="success" size="sm" variant="soft">Active</Badge>}
        {allocated === false && <Badge tone="warn" size="sm" variant="soft">Unallocated</Badge>}
        {listed && <Badge tone="neutral" size="sm" variant="outline">Listed only</Badge>}
        {flag(fs.resident) && <Badge tone="info" size="sm" variant="soft">Resident</Badge>}
      </div>
      <Kv rows={[
        ['Volume', vol || '—'],
        ['File system', fsLabel(fs.fs_type)],
        ...(isNtfs || fs.mft_entry != null ? [['MFT entry / sequence', <span key="m" className="ui-mono">{fs.mft_entry != null ? fmtNum(fs.mft_entry) : '—'}{fs.mft_sequence != null ? ` / ${fs.mft_sequence}` : ''}</span>] as [string, JSX.Element]] : []),
        ...(fs.inode != null ? [['Inode', <span key="i" className="ui-mono">{fmtNum(fs.inode)}</span>] as [string, JSX.Element]] : []),
        ['Parent reference', <span key="p" className="ui-mono">{fs.parent_ref ?? '—'}</span>],
        ['Attributes', attrs.length ? <span key="a" className="img-attrs">{attrs.map((x) => <code key={x}>{x}</code>)}</span> : '—'],
        ['Owner SID', fs.owner_sid ? <span key="o" className="ui-mono img-break">{fs.owner_sid}</span> : '—'],
        ['Data', bool(flag(fs.resident), 'Resident in the MFT record', 'Non-resident (stored in clusters)')],
        ['Allocation', bool(allocated, 'Allocated', 'Unallocated — entry marked free')],
        ['State', bool(deleted, 'Deleted (recovered from file-system metadata)', 'Active')],
        ...(listed ? [['Processing', `Listed only${fs.listed_reason ? ` — ${fs.listed_reason}` : ''} (content not extracted)`] as [string, string]] : []),
      ]} />

      <CarvedSection meta={item?.meta} />
      <RecoverySection cid={cid} itemId={itemId} />

      <section className="img-sec" aria-label="Timestamps">
        <h4 className="img-sec__title">Timestamps</h4>
        <div className="img-tablewrap">
          <table className="img-table img-table--dense img-times">
            <thead><tr><th>{tzLabel()}</th><th>{isNtfs ? '$STANDARD_INFORMATION' : 'Inode / directory entry'}</th>{hasFn && <th>$FILE_NAME</th>}</tr></thead>
            <tbody>
              {pairs.map((p) => (
                <tr key={p.key} className={cx(p.differs && 'is-diff')}>
                  <th scope="row">{p.label}</th>
                  <td className="ui-tnum">{fmtDate(p.si, { zone: false })}</td>
                  {hasFn && <td className="ui-tnum">{fmtDate(p.fn, { zone: false })}{p.differs && <span className="img-diffmark" title="Differs from $STANDARD_INFORMATION">≠</span>}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {ind && (
          <ImgNote tone={ind.level === 'strong' ? 'warn' : 'info'} icon={<TriangleAlert size={15} />}>
            <b>Indicator, not a conclusion:</b> timestamps differ — possible timestamp manipulation; verify. {ind.text} Renames, moves, copies,
            archive extraction and some software also produce differences, so corroborate with other sources ($UsnJrnl, $LogFile, link files, event logs).
          </ImgNote>
        )}
        {isNtfs && !hasFn && <div className="ui-small ui-muted"><Info size={12} aria-hidden="true" /> No $FILE_NAME times recorded for this entry.</div>}
      </section>

      {item && (
        <section className="img-sec" aria-label="MACB timeline">
          <h4 className="img-sec__title">MACB timeline</h4>
          <MacbTimeline cid={cid} item={item} fs={fs} onSelect={onSelect} />
        </section>
      )}
    </div>
  );
}
