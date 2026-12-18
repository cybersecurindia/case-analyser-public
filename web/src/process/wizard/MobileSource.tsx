// Mobile extractions as evidence (analyser/ingest/file_evidence.py, docs/MOBILE.md): probe API, file-picker filter,
// the row chips and the detail panel of a mobile source in the Add-evidence wizard.
import { useEffect, useState } from 'react';
import { CheckCircle2, KeyRound, LoaderCircle, Lock, Smartphone, TriangleAlert } from 'lucide-react';
import { fmtBytes, fmtNum } from '../../lib/format';
import { Badge, Button, Chip } from '../../ui';
import { Field, Note, TextInput } from '../bits';
import { papi } from '../api';

export interface MobileFile { rel: string | null; ref?: string; role?: string; size?: number; missing?: boolean; outside?: boolean; md5?: string; sha1?: string; sha256?: string }

export interface MobileProbe {
  path: string;
  kind: 'file' | 'folder';
  container: string | null;
  label: string;
  mobile: boolean;
  supported: boolean;
  platform?: string | null;
  size?: number | null;
  members?: number | null;
  members_partial?: boolean;
  encrypted?: boolean;
  password_needed?: boolean;
  password_ok?: boolean | null;
  device?: Record<string, unknown>;
  extraction?: Record<string, unknown>;
  files?: MobileFile[];
  message?: string;
  warning?: string;
  steps?: string[];
  vendor?: { vendor?: string; format?: string; supported?: boolean; guidance?: string; steps?: string[] };
}

/** Supported mobile extraction files (content decides; the extension only pre-filters the dialog). The pywebview
 * filter syntax allows only "Words (*.ext;*.ext)". */
export const MOBILE_FILTER = 'Mobile extractions (*.ufdr;*.clbx;*.ufd;*.ufdx;*.ab;*.ofb;*.ofbx;*.ofbr;*.zip;*.tar;*.tgz;*.tar.gz;*.tar.xz;*.tar.bz2;*.bak;*.plist)';
/** Typed paths that are probed as mobile extractions before falling back to a folder pre-scan. */
export const MOBILE_EXT = /\.(ufdr|clbx|ufdx?|ab|ofbx?|ofbr|zip|tar|tgz|gz|xz|bz2|bak|xry|xrep|xrycase|bec|belk|mfdb|plist|xml|\d{3})$/i;

export interface EvidenceSource { evidence_id: number; kind: string | null; container?: string; mobile?: boolean; probe?: MobileProbe; files?: MobileFile[]; hashed_at?: number | null }

const str = (v: unknown) => (v === null || v === undefined || v === '' ? '' : Array.isArray(v) ? v.join(', ') : String(v));

export function deviceLine(p?: MobileProbe | null): string {
  if (!p) return '';
  const d = p.device || {};
  const os = [str(d.os), str(d.os_version)].filter(Boolean).join(' ');
  return [str(d.make), str(d.model) || str(d.device_name)].filter(Boolean).join(' ') + (os ? ` · ${os}` : '');
}

export const isFolderish = (p: MobileProbe) => p.kind === 'folder';

/** Short metrics for the source row. */
export function mobileMetrics(p?: MobileProbe | null): string[] | undefined {
  if (!p) return undefined;
  const m: string[] = [];
  if (p.size) m.push(fmtBytes(p.size));
  if (p.members) m.push(`${fmtNum(p.members)}${p.members_partial ? '+' : ''} members`);
  return m.length ? m : undefined;
}

export function MobileChips({ p }: { p: MobileProbe }) {
  const dl = deviceLine(p);
  const tool = str(p.extraction?.tool);
  const et = str(p.extraction?.extraction_type);
  return (
    <span className="pp-chips">
      <Chip tone="neutral" size="sm">{p.label}</Chip>
      {dl && <Chip tone="neutral" size="sm" icon={<Smartphone size={11} />}>{dl}</Chip>}
      {et && <Chip tone="lavender" size="sm">{et}</Chip>}
      {tool && !p.label.toLowerCase().includes(tool.toLowerCase()) && !tool.toLowerCase().includes(p.label.toLowerCase()) && <Chip tone="neutral" size="sm">{tool}</Chip>}
      {p.encrypted && <Chip tone={p.password_needed ? 'orange' : 'lime'} size="sm" icon={<Lock size={11} />}>{p.password_needed ? 'Encrypted' : 'Encrypted · password OK'}</Chip>}
    </span>
  );
}

/** Problem shown on the row / blocking the wizard. */
export function mobileProblem(p?: MobileProbe | null): string | null {
  if (!p) return null;
  if (!p.supported) return p.message || 'This file is not supported.';
  return null;
}

export function mobileWarning(p?: MobileProbe | null, password?: string): string | null {
  if (!p) return null;
  if (p.encrypted && p.password_needed && !password?.trim()) return 'Encrypted — enter the password or it is recorded as encrypted (not decoded).';
  if (p.encrypted && p.password_ok === false) return 'The password did not open this extraction.';
  if (p.warning) return p.warning;
  return null;
}

const KV_DEVICE: [string, string][] = [
  ['make', 'Make'], ['model', 'Model'], ['device_name', 'Device name'], ['product_type', 'Product type'], ['os', 'OS'],
  ['os_version', 'OS version'], ['build', 'Build'], ['serial', 'Serial number'], ['imei', 'IMEI'], ['phone_numbers', 'Phone number'],
  ['time_zone', 'Time zone'],
];
const KV_EXT: [string, string][] = [
  ['tool', 'Acquisition tool'], ['tool_version', 'Tool version'], ['report_version', 'Report version'], ['extraction_type', 'Extraction type'],
  ['extraction_start', 'Extraction started'], ['extraction_end', 'Extraction ended'], ['backup_date', 'Backup date'],
  ['format_version', 'Format version'], ['backup_version', 'Backup version'], ['encryption', 'Encryption'],
];

function KV({ rows }: { rows: [string, string][] }) {
  if (!rows.length) return null;
  return (
    <dl className="pp-mobkv">
      {rows.map(([k, v]) => <div key={k} className="pp-mobkv__row"><dt className="ui-small ui-muted">{k}</dt><dd className="ui-small">{v}</dd></div>)}
    </dl>
  );
}

export function MobileDetail({ p, probing, error, password, onPassword, onCheck }: {
  p?: MobileProbe | null; probing: boolean; error: string | null; password: string;
  onPassword: (v: string) => void; onCheck: () => void;
}) {
  const [show, setShow] = useState(false);
  if (probing && !p) return <div className="pp-scanning"><LoaderCircle size={16} className="pp-spin" /> Reading the extraction…</div>;
  if (error) return <Note tone="alert" icon={<TriangleAlert size={15} />}>{error}</Note>;
  if (!p) return null;
  const dev = KV_DEVICE.map(([k, l]) => [l, str(p.device?.[k])] as [string, string]).filter(([, v]) => v);
  const ext = KV_EXT.map(([k, l]) => [l, str(p.extraction?.[k])] as [string, string]).filter(([, v]) => v);
  const steps = p.steps || p.vendor?.steps || [];
  return (
    <div className="pp-mobile" data-testid="mobile-detail">
      <div className="pp-mobile__head">
        <Badge tone={p.supported ? 'lavender' : 'alert'} size="sm" icon={<Smartphone size={11} />}>{p.label}</Badge>
        {p.platform && <Chip tone="neutral" size="sm">{p.platform === 'ios' ? 'iOS' : p.platform === 'android' ? 'Android' : p.platform}</Chip>}
        {p.size ? <span className="ui-small ui-muted ui-tnum">{fmtBytes(p.size)}</span> : null}
        {p.members ? <span className="ui-small ui-muted ui-tnum">{fmtNum(p.members)}{p.members_partial ? '+' : ''} members</span> : null}
      </div>
      {!p.supported && (
        <Note tone="alert" icon={<TriangleAlert size={15} />}>
          {p.message}
          {steps.length > 0 && <ol className="pp-mobile__steps">{steps.map((s) => <li key={s}>{s}</li>)}</ol>}
        </Note>
      )}
      {p.supported && p.message && <Note tone="info">{p.message}</Note>}
      {p.warning && <Note tone="warn" icon={<TriangleAlert size={15} />}>{p.warning}</Note>}
      {dev.length > 0 && <><div className="pp-field__label">Device</div><KV rows={dev} /></>}
      {ext.length > 0 && <><div className="pp-field__label">Extraction</div><KV rows={ext} /></>}
      {p.encrypted && (
        <div className="pp-mobile__pw">
          <Field label={p.password_needed ? 'Password (required to decode)' : 'Password'} htmlFor="pp-mob-pw"
            hint="Added to this run's password list only; it is not saved. Without it the extraction is recorded as encrypted.">
            <div className="pp-inline">
              <TextInput id="pp-mob-pw" mono type={show ? 'text' : 'password'} value={password} onChange={(e) => onPassword(e.target.value)} placeholder="Backup / extraction password" autoComplete="off" />
              <Button variant="secondary" size="sm" onClick={() => setShow((x) => !x)}>{show ? 'Hide' : 'Show'}</Button>
              <Button variant="secondary" size="sm" leadingIcon={<KeyRound size={14} />} disabled={!password.trim() || probing} onClick={onCheck}>Check</Button>
            </div>
          </Field>
          {p.password_ok === true && <div className="pp-mobile__ok ui-small"><CheckCircle2 size={14} aria-hidden="true" /> Password opens this extraction.</div>}
          {p.password_ok === false && <Note tone="warn" icon={<TriangleAlert size={15} />}>This password does not open the extraction.</Note>}
        </div>
      )}
      {(p.files?.length || 0) > 0 && (
        <>
          <div className="pp-field__label">Acquisition files <span className="ui-muted">(hashed MD5 · SHA-1 · SHA-256 during processing)</span></div>
          <ul className="pp-mobile__files">
            {p.files!.map((f, i) => (
              <li key={`${f.rel || f.ref}-${i}`}>
                <span className="ui-mono ui-ellipsis" title={f.rel || f.ref}>{f.rel || f.ref}</span>
                <span className="ui-small ui-muted">{f.missing ? <span className="pp-alerttext">not found beside the descriptor</span> : [f.role, f.outside ? 'outside the folder' : '', f.size !== undefined ? fmtBytes(f.size) : ''].filter(Boolean).join(' · ')}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

/** Processed evidence: acquisition files and hashes recorded for a single-file / mobile-backup evidence. */
export function AcquisitionHashes({ files }: { files: MobileFile[] }) {
  if (!files.length) return null;
  return (
    <table className="pp-mobhash">
      <thead><tr><th>File</th><th>Size</th><th>MD5</th><th>SHA-1</th><th>SHA-256</th></tr></thead>
      <tbody>
        {files.map((f, i) => (
          <tr key={`${f.rel || f.ref}-${i}`}>
            <td className="ui-mono">{f.rel || f.ref}</td>
            <td className="ui-tnum">{f.size !== undefined ? fmtBytes(f.size) : '—'}</td>
            <td className="ui-mono">{f.md5 || '—'}</td><td className="ui-mono">{f.sha1 || '—'}</td><td className="ui-mono">{f.sha256 || '—'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Processor dashboard → Evidence: device, extraction and acquisition hashes of a single-file / mobile-backup evidence. */
export function MobileEvidenceInfo({ cid, evidenceId }: { cid: string; evidenceId: number }) {
  const [src, setSrc] = useState<EvidenceSource | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let off = false;
    papi.evidenceSource(cid, evidenceId).then((r) => { if (!off) setSrc(r); }).catch((e) => { if (!off) setErr((e as Error).message); });
    return () => { off = true; };
  }, [cid, evidenceId]);
  if (err) return <Note tone="warn" icon={<TriangleAlert size={15} />}>Source details unavailable: {err}</Note>;
  if (!src || !src.kind) return null;
  const p = src.probe;
  const dev = KV_DEVICE.map(([k, l]) => [l, str(p?.device?.[k])] as [string, string]).filter(([, v]) => v);
  const ext = KV_EXT.map(([k, l]) => [l, str(p?.extraction?.[k])] as [string, string]).filter(([, v]) => v);
  return (
    <div className="pp-mobile pp-mobile--ev" data-testid="mobile-evidence-info">
      <div className="pp-mobile__head">
        <Badge tone="lavender" size="sm" icon={<Smartphone size={11} />}>{p?.label || (src.kind === 'file' ? 'Single-file evidence' : 'Mobile backup folder')}</Badge>
        {deviceLine(p) && <span className="ui-small">{deviceLine(p)}</span>}
      </div>
      {(dev.length > 0 || ext.length > 0) && <KV rows={[...dev, ...ext]} />}
      {/^(oxygen|ofb)/.test(src.container || '') && <OxygenImages cid={cid} evidenceId={evidenceId} />}
      {src.kind === 'file' && (
        <>
          <div className="pp-field__label">Acquisition hashes {src.hashed_at ? <span className="ui-muted">(computed while processing)</span> : <span className="ui-muted">(recorded when processing finishes)</span>}</div>
          <AcquisitionHashes files={src.files || []} />
        </>
      )}
    </div>
  );
}

/** Raw physical images inside an Oxygen backup: copy out (hash-checked, audited) and add as disk-image evidence. */
function OxygenImages({ cid, evidenceId }: { cid: string; evidenceId: number }) {
  const [items, setItems] = useState<{ id: number; name: string; size: number | null; available: boolean; extracted_path: string | null }[] | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    let off = false;
    papi.oxygenImages(cid).then((r) => { if (!off) setItems(r.items.filter((i) => i.vpath.startsWith(`ev${evidenceId}:/`))); }).catch(() => { if (!off) setItems([]); });
    return () => { off = true; };
  }, [cid, evidenceId]);
  if (!items || !items.length) return null;
  const run = (id: number) => {
    setBusy(id);
    setMsg(null);
    papi.oxygenExtract(cid, id)
      .then((r) => setMsg(`Copied out (SHA-256 ${r.sha256.slice(0, 16)}…)${r.evidence_id ? ` and added as disk-image evidence #${r.evidence_id}` : ''}.`))
      .catch((e) => setMsg((e as Error).message))
      .finally(() => setBusy(null));
  };
  return (
    <div className="pp-mobile__pw" data-testid="oxygen-images">
      <div className="pp-field__label">Physical images inside this Oxygen backup</div>
      {items.map((i) => (
        <div key={i.id} className="pp-inline">
          <span className="ui-mono ui-small">{i.name}</span>
          <span className="ui-small ui-muted">{i.size != null ? fmtBytes(i.size) : ''}{i.extracted_path ? ' · already copied out' : ''}</span>
          <Button size="sm" variant="secondary" disabled={!i.available || busy !== null} loading={busy === i.id} onClick={() => run(i.id)}>Extract &amp; add as disk image</Button>
        </div>
      ))}
      {msg && <div className="ui-small">{msg}</div>}
    </div>
  );
}
