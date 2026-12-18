// Case Processor › RAID / multi-disk arrays: group member images (md RAID, LVM spanning several disks, Windows
// dynamic disks) or reconstruct a hardware RAID from parameters, and save an array descriptor (*.caarray) that is
// then added as ONE disk-image evidence. Engine: analyser/image/{mdraid,lvm,ldm,raidmap,arrays}.py;
// docs/validation/volume-systems.md.
import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { FolderOpen, Layers, Search, ShieldAlert, Wand2 } from 'lucide-react';
import { Badge, Button, Card, Chip, PillSelect } from '../../ui';
import { useDesktop } from '../../lib/desktop';
import { fmtBytes } from '../../lib/format';
import { Field, KV, Note, TextArea, TextInput } from '../../process/bits';
import { arraysApi, type ArrayKind, type CreateResult, type MemberSpec, type RaidCandidate, type RaidTest, type ScanGroup, type ScanResult } from './api';
import './volarrays.css';

type PickApi = { pick_file?: (title?: string, initial?: string, filter?: string) => Promise<string | null> };
const KIND_LABEL: Record<string, string> = { md: 'Linux md RAID', lvm: 'LVM volume group', ldm: 'Windows dynamic disks', raid: 'Hardware RAID', auto: 'Automatic' };
const LEVELS = ['0', '1', '5', '6', '10', 'linear'];
const CHUNKS = [4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576];
const LAYOUTS = ['left-symmetric', 'left-asymmetric', 'right-symmetric', 'right-asymmetric', 'parity-first', 'parity-last'];

const parseLines = (t: string) => t.split(/\r?\n/).map((l) => l.trim().replace(/^"|"$/g, '')).filter(Boolean);
const isMissing = (l: string) => l === '-' || l.toLowerCase() === 'missing';

export default function ArraysTool({ caseId, onAddEvidence }: { caseId: string; onAddEvidence?: (path: string) => void }) {
  const desk = useDesktop();
  const qc = useQueryClient();
  const [text, setText] = useState('');
  const [scan, setScan] = useState<ScanResult | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [created, setCreated] = useState<CreateResult | null>(null);
  const [name, setName] = useState('');
  const [level, setLevel] = useState('5');
  const [chunk, setChunk] = useState('65536');
  const [layout, setLayout] = useState('left-symmetric');
  const [offset, setOffset] = useState('0');
  const [test, setTest] = useState<RaidTest | null>(null);
  const list = useQuery({ queryKey: ['volarrays', caseId], queryFn: () => arraysApi.list(caseId) });
  const lines = useMemo(() => parseLines(text), [text]);
  const images = lines.filter((l) => !isMissing(l));

  const run = async <T,>(what: string, fn: () => Promise<T>): Promise<T | null> => {
    setBusy(what); setErr(null);
    try { return await fn(); } catch (e) { setErr(e instanceof Error ? e.message : String(e)); return null; } finally { setBusy(null); }
  };
  const browse = async () => {
    const pick = (desk.api as unknown as PickApi | null)?.pick_file;
    if (!pick) return;
    const p = await pick('Member disk image', '', 'Disk images (*.E01;*.Ex01;*.dd;*.raw;*.img;*.001;*.vmdk;*.vhd;*.vhdx;*.qcow2)');
    if (p) setText((t) => (t.trim() ? `${t.trim()}\n${p}` : p));
  };
  const doScan = async () => { const r = await run('scan', () => arraysApi.scan(images)); if (r) setScan(r); };
  const hwMembers = (): (MemberSpec | null)[] => lines.map((l) => (isMissing(l) ? null : { image: l, offset: Number(offset) || 0 }));
  const doTest = async () => {
    const r = await run('test', () => arraysApi.testRaid(lines.map((l) => (isMissing(l) ? null : { image: l })),
      { offsets: [...new Set([0, Number(offset) || 0])] }));
    if (r) setTest(r);
  };
  const create = async (kind: ArrayKind, members: (MemberSpec | null)[], nm: string, raid?: boolean) => {
    const r = await run('create', () => arraysApi.create(caseId, {
      name: nm || name || 'array', kind, members,
      raid: raid ? { level, chunk: Number(chunk), layout, start_offset: Number(offset) || 0 } : undefined,
    }));
    if (r) { setCreated(r); void qc.invalidateQueries({ queryKey: ['volarrays', caseId] }); }
  };
  const apply = (c: RaidCandidate) => {
    setLevel(c.level); setChunk(String(c.chunk)); if (c.layout) setLayout(c.layout); setOffset(String(c.start_offset));
    const ordered = c.order.map((i) => lines[i]);
    setText(ordered.join('\n'));
    setTest(null);
  };

  return (
    <div className="pp-stack va">
      <Card title="RAID / multi-disk arrays" eyebrow="Process tools"
        subtitle="Several disk images that form one volume (software RAID, LVM across disks, Windows dynamic disks, hardware RAID) are added as ONE evidence. The member images are only read; a small array description file is saved in the case folder.">
        <Field label="Member images" hint="One image path per line (first segment for E01 / split raw). For hardware RAID, the line order is the member order; write - for a missing member.">
          <TextArea mono rows={5} value={text} onChange={(e) => setText(e.target.value)} placeholder={'D:\\Evidence\\server-disk1.E01\nD:\\Evidence\\server-disk2.E01\nD:\\Evidence\\server-disk3.E01'} aria-label="Member image paths" />
        </Field>
        <div className="va-row">
          {(desk.api as unknown as PickApi | null)?.pick_file && <Button variant="ghost" leadingIcon={<FolderOpen size={16} />} onClick={browse}>Browse…</Button>}
          <Button variant="primary" leadingIcon={<Search size={16} />} loading={busy === 'scan'} disabled={!images.length || !!busy} onClick={doScan}>Find RAID / LVM / dynamic-disk metadata</Button>
        </div>
        {err && <Note tone="alert" icon={<ShieldAlert size={16} />}>{err}</Note>}
      </Card>

      {scan && (
        <Card title="Suggested arrays" subtitle={scan.note}>
          {scan.images.filter((i) => i.error).map((i) => <Note key={i.path} tone="alert">{i.path}: {i.error}</Note>)}
          {!scan.groups.length && <Note tone="info">No md RAID, LVM or Windows dynamic-disk metadata was found on these images. If they are members of a hardware RAID, use the parameter section below.</Note>}
          <div className="va-groups">
            {scan.groups.map((g) => <GroupCard key={`${g.kind}:${g.id}`} g={g} busy={!!busy} onCreate={() => void create(g.kind, g.suggested_descriptor.members, g.name)} />)}
          </div>
        </Card>
      )}

      <Card title="Hardware RAID (parameters)" subtitle="Controller RAID stores no metadata that this tool can read. Enter the parameters, or let the tool test candidate parameter sets: it ranks them by file-system structures found at the expected places (investigative aid - confirm by browsing the result).">
        <div className="va-grid">
          <Field label="Name"><TextInput value={name} onChange={(e) => setName(e.target.value)} placeholder="Server RAID-5" /></Field>
          <Field label="RAID level"><PillSelect label="RAID level" value={level} onChange={setLevel} options={LEVELS.map((l) => ({ value: l, label: l === 'linear' ? 'JBOD / span' : `RAID-${l}` }))} /></Field>
          <Field label="Stripe (chunk) size"><PillSelect label="Stripe size" value={chunk} onChange={setChunk} options={CHUNKS.map((c) => ({ value: String(c), label: fmtBytes(c) }))} /></Field>
          {(level === '5' || level === '6') && <Field label="Parity rotation"><PillSelect label="Parity rotation" value={layout} onChange={setLayout} options={LAYOUTS.map((l) => ({ value: l, label: l }))} /></Field>}
          <Field label="Start offset (bytes)" hint="Data start on each member"><TextInput mono value={offset} onChange={(e) => setOffset(e.target.value.replace(/[^0-9]/g, ''))} /></Field>
        </div>
        <div className="va-row">
          <Button variant="secondary" leadingIcon={<Wand2 size={16} />} loading={busy === 'test'} disabled={lines.length < 2 || !!busy} onClick={doTest}>Test parameters</Button>
          <Button variant="accent" leadingIcon={<Layers size={16} />} loading={busy === 'create'} disabled={lines.length < 2 || !!busy} onClick={() => void create('raid', hwMembers(), name, true)}>Create array evidence</Button>
        </div>
        {test && (
          <div className="va-test">
            <Note tone={test.unique ? 'ok' : 'warn'}>
              {test.tried} parameter sets tested{test.capped ? ' (capped)' : ''}. {test.unique ? 'One candidate scores highest.' : `${test.top_score_ties} candidates share the best score - the parameters are not uniquely determined.`} {test.note}
            </Note>
            <table className="va-table">
              <thead><tr><th>Score</th><th>Level</th><th>Stripe</th><th>Rotation</th><th>Member order</th><th>Offset</th><th>Evidence</th><th /></tr></thead>
              <tbody>
                {test.candidates.map((c, i) => (
                  <tr key={i}>
                    <td className="ui-tnum">{c.score}</td><td>RAID-{c.level}</td><td>{fmtBytes(c.chunk)}</td><td>{c.layout || '-'}</td>
                    <td className="ui-tnum">{c.order.map((k) => k + 1).join(' > ')}</td><td className="ui-tnum">{c.start_offset}</td>
                    <td className="va-ev">{c.evidence.slice(0, 3).join('; ')}{c.evidence.length > 3 ? ` (+${c.evidence.length - 3})` : ''}</td>
                    <td><Button size="sm" variant="ghost" onClick={() => apply(c)}>Use</Button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {created && (
        <Card title="Array evidence saved" variant="nested">
          <KV rows={[['Descriptor', <code key="p">{created.path}</code>], ['Opens as', created.probe.error ? <span key="e" className="va-err">{created.probe.error}</span> : `${created.probe.format} · ${fmtBytes(created.probe.size || 0)}`]]} />
          {!!created.probe.volumes?.length && (
            <ul className="va-vols">{created.probe.volumes.map((v) => <li key={v.id}>{v.display || v.id}{v.error ? <span className="va-err"> - {v.error}</span> : null}</li>)}</ul>
          )}
          <Note tone="info">Add this file as a disk image (Add evidence › type the path › Add as disk image). Each member image should also be verified against its own acquisition hashes.</Note>
          {onAddEvidence && <Button variant="primary" onClick={() => onAddEvidence(created.path)}>Add evidence…</Button>}
        </Card>
      )}

      <Card title="Saved arrays in this case">
        {list.isLoading && <p className="va-muted">Loading…</p>}
        {list.data && !list.data.arrays.length && <p className="va-muted">None yet.</p>}
        <ul className="va-saved">
          {list.data?.arrays.map((a) => (
            <li key={a.path}><Badge tone="neutral" variant="outline" size="sm" caps={false}>{KIND_LABEL[a.kind || 'auto'] || a.kind}</Badge> <strong>{a.name}</strong> <code>{a.path}</code> {a.error && <span className="va-err">{a.error}</span>}</li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

function GroupCard({ g, onCreate, busy }: { g: ScanGroup; onCreate: () => void; busy: boolean }) {
  return (
    <div className="va-group">
      <div className="va-group__head">
        <Badge tone="neutral" variant="outline" size="sm" caps={false}>{KIND_LABEL[g.kind]}</Badge>
        <strong>{g.name}</strong>
        <Chip size="sm" tone={g.complete ? 'lime' : 'orange'}>{g.complete ? 'complete' : 'members missing'}</Chip>
      </div>
      {g.note && <div className="va-muted">{g.note}</div>}
      <ul className="va-members">
        {g.members.map((m, i) => (
          <li key={i}><code>{m.image}</code>{m.volume ? ` · ${m.volume}` : ' · whole disk'}{m.role != null ? ` · role ${m.role}` : ''}{m.level ? ` · RAID-${m.level}` : ''}{m.state && m.state !== 'active' ? ` · ${m.state}` : ''}</li>
        ))}
      </ul>
      <Button size="sm" variant="accent" leadingIcon={<Layers size={15} />} disabled={busy} onClick={onCreate}>Create array evidence</Button>
    </div>
  );
}
