// Route /cases/:caseId/signing — digital signatures with the examiner's Indian DSC (Class 3 USB token via PKCS#11):
// sign exported PDFs (PAdES) and other export files / the case hash manifest (detached .p7s), verify signatures
// offline against imported trust anchors, settings (token driver, optional time-stamp server, legal wording).
import { useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { BadgeCheck, FileSignature, FileX2, KeyRound, ShieldCheck, ShieldQuestion, Trash2, Upload } from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, PillTabs, Skeleton } from '../../ui';
import { toast } from '../../components/ui';
import { useCaseDetail, useCaseId } from '../../lib/hooks';
import { fmtBytes } from '../../lib/format';
import { Field, Page, PageHead, TextArea, TextInput } from '../../pages/screenKit';
import { saveCaseExport } from '../exports/save';
import { signingApi, type CaseFile, type SignatureCheck, type SigningConfig, type VerifyResult } from './api';
import { SignerPicker, emptyChoice, type SignerChoice } from './SignerPicker';
import './signing.css';

const VERDICT: Record<string, { label: string; tone: 'success' | 'warn' | 'alert' | 'neutral' }> = {
  valid: { label: 'Valid', tone: 'success' }, valid_untrusted: { label: 'Valid — signer not trusted', tone: 'warn' },
  invalid: { label: 'INVALID', tone: 'alert' }, error: { label: 'Could not check', tone: 'alert' }, unsigned: { label: 'Not signed', tone: 'neutral' },
};
const fmtT = (t: number) => new Date(t * 1000).toISOString().replace('T', ' ').slice(0, 19) + ' UTC';

// ------------------------------------------------------------------ verification result
export function VerifyView({ r }: { r: VerifyResult }) {
  const v = VERDICT[r.overall] ?? VERDICT.error;
  return (
    <div className="sg-verify">
      <div className="sg-row"><Badge tone={v.tone} variant="soft" dot>{v.label}</Badge>
        <span className="sg-faint ui-mono">{r.file ? `${r.file} · ` : ''}{fmtBytes(r.bytes)} · SHA-256 {r.sha256}</span></div>
      {!r.signatures.length && <p className="sg-faint">The PDF contains no digital signature.</p>}
      {r.signatures.map((s: SignatureCheck, i) => (
        <Card key={i} padding="sm" variant="nested" className="sg-sig">
          <div className="sg-row"><b>{s.field ?? 'Signature'}</b><Badge size="sm" tone={(VERDICT[s.verdict] ?? VERDICT.error).tone} variant="soft">{(VERDICT[s.verdict] ?? VERDICT.error).label}</Badge></div>
          <p>{s.summary}</p>
          {s.signer && <dl className="sg-dl">
            <dt>Signer</dt><dd>{s.signer.subject}</dd>
            <dt>Issued by</dt><dd>{s.signer.issuer}</dd>
            <dt>Serial</dt><dd className="ui-mono">{s.signer.serial}</dd>
            <dt>Valid</dt><dd>{s.signer.not_before.slice(0, 10)} – {s.signer.not_after.slice(0, 10)}{s.signer.expired ? ' (expired now)' : ''}</dd>
            <dt>Signing time</dt><dd>{s.signing_time ?? '—'} <span className="sg-faint">(signer's clock)</span></dd>
            <dt>Time stamp</dt><dd>{s.timestamp ? `${s.timestamp.time} by ${s.timestamp.tsa ?? '?'}${s.timestamp.valid ? '' : ' (not valid)'}` : 'None'}</dd>
            {s.coverage && <><dt>Coverage</dt><dd>{s.covers_whole_file ? 'Whole file' : `Part of the file (${s.modification_level})`}</dd></>}
            {!!s.chain?.length && <><dt>Chain</dt><dd>{s.chain.map((c) => c.subject_cn ?? c.subject).join(' → ')}</dd></>}
          </dl>}
          {s.notes.map((n, j) => <p key={j} className="sg-note">{n}</p>)}
        </Card>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ sign dialog
function SignDialog({ cid, file, manifest, onClose }: { cid: string; file?: CaseFile; manifest?: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const st = useQuery({ queryKey: ['signing', 'status'], queryFn: signingApi.status });
  const [choice, setChoice] = useState<SignerChoice>(emptyChoice());
  const [mode, setMode] = useState<'pades' | 'cms'>(file?.pdf ? 'pades' : 'cms');
  const [reason, setReason] = useState(st.data?.config.reason ?? '');
  const [location, setLocation] = useState(st.data?.config.location ?? '');
  const go = useMutation({
    mutationFn: async () => {
      if (manifest) {
        const r = await signingApi.manifest(cid, { signer: choice.signer, pin: choice.pin, timestamp: choice.timestamp });
        return `${r.manifest_file} + ${r.signature_file} (${r.exports_listed} export files listed)`;
      }
      const r = await signingApi.sign(cid, { file: file!.file, mode, signer: choice.signer, pin: choice.pin, reason: reason || undefined, location: location || undefined, timestamp: choice.timestamp });
      return `${r.output_file} · ${r.level}`;
    },
    onSuccess: (msg) => { setChoice((c) => ({ ...c, pin: '' })); qc.invalidateQueries({ queryKey: ['case', cid, 'signing'] }); toast('success', 'Signed', msg); onClose(); },
    onError: (e) => { setChoice((c) => ({ ...c, pin: '', ready: false })); toast('error', 'Not signed', (e as Error).message); },
  });
  return (
    <Dialog open onClose={onClose} size="lg" title={manifest ? 'Sign the case hash manifest' : `Sign ${file?.file}`}
      description={manifest ? 'Writes a JSON manifest of the evidence hashes, the audit-chain head and every file under exports/ with its SHA-256, and a detached signature (.p7s) over it.'
        : 'The original file is not changed. A PDF gets a PAdES signature in a new file (…signed.pdf); any file can get a detached signature (.p7s).'}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" leadingIcon={<FileSignature size={15} />} loading={go.isPending} disabled={!choice.ready} onClick={() => go.mutate()}>Sign</Button></>}>
      <div className="sg-form">
        {!manifest && (
          <Field label="Signature type">
            <PillTabs aria-label="Signature type" size="sm" value={mode} onChange={(m) => setMode(m as 'pades' | 'cms')}
              items={[{ id: 'pades', label: 'Inside the PDF (PAdES)', disabled: !file?.pdf }, { id: 'cms', label: 'Detached (.p7s)' }]} />
          </Field>
        )}
        {!manifest && mode === 'pades' && (
          <div className="sg-grid">
            <Field label="Reason (optional)"><TextInput value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
            <Field label="Location (optional)"><TextInput value={location} onChange={(e) => setLocation(e.target.value)} /></Field>
          </div>
        )}
        <SignerPicker value={choice} onChange={setChoice} />
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------ tabs
function FilesTab({ cid }: { cid: string }) {
  const detail = useCaseDetail(cid);
  const q = useQuery({ queryKey: ['case', cid, 'signing', 'files'], queryFn: () => signingApi.files(cid) });
  const [sign, setSign] = useState<CaseFile | 'manifest' | null>(null);
  const [res, setRes] = useState<VerifyResult | null>(null);
  const verify = useMutation({ mutationFn: (f: string) => signingApi.verify(cid, f), onSuccess: setRes, onError: (e) => toast('error', 'Could not verify', (e as Error).message) });
  const signable = (q.data?.files ?? []).filter((f) => !f.signature);
  return (
    <div className="sg-stack">
      <Card padding="md" title="Case hash manifest" subtitle="One signed statement of the evidence hashes, the audit-chain head and every export file with its SHA-256."
        action={<Button variant="primary" leadingIcon={<FileSignature size={15} />} onClick={() => setSign('manifest')}>Sign manifest…</Button>} />
      <Card padding="md" title="Export files" subtitle="Reports, certificates, hash lists and other files under the case's exports folder.">
        {q.isLoading ? <Skeleton variant="rect" height={120} /> : !signable.length ? <EmptyState icon={<FileX2 />} title="No export files yet" description="Generate a report or certificate first." /> : (
          <table className="sg-table">
            <thead><tr><th>File</th><th>Size</th><th>Signatures</th><th /></tr></thead>
            <tbody>{signable.map((f) => (
              <tr key={f.file}>
                <td className="ui-mono sg-break">{f.file}{f.signed_output && <Badge size="sm" tone="success" variant="soft" caps={false}> signed copy</Badge>}</td>
                <td className="ui-tnum">{fmtBytes(f.bytes)}</td>
                <td className="ui-tnum">{f.signatures.length || '—'}</td>
                <td className="sg-acts">
                  <Button size="sm" variant="ghost" leadingIcon={<ShieldQuestion size={13} />} onClick={() => verify.mutate(f.file)}>Verify</Button>
                  <Button size="sm" variant="ghost" onClick={() => saveCaseExport(cid, detail.data?.path, f.file)}>Save…</Button>
                  <Button size="sm" variant="secondary" leadingIcon={<FileSignature size={13} />} onClick={() => setSign(f)}>Sign…</Button>
                </td>
              </tr>))}</tbody>
          </table>
        )}
      </Card>
      {!!q.data?.records.length && (
        <Card padding="md" title="Signatures made in this case" subtitle="Each signature is recorded with both file hashes and the signer certificate, and audited.">
          <table className="sg-table">
            <thead><tr><th>Signed</th><th>Level</th><th>Source</th><th>Output</th><th>Signer</th><th>By</th></tr></thead>
            <tbody>{q.data.records.map((r) => (
              <tr key={r.id}><td className="ui-tnum">{fmtT(r.signed_at)}</td><td>{r.level}</td>
                <td className="ui-mono sg-break" title={`SHA-256 ${r.source_sha256}`}>{r.source_file}</td>
                <td className="ui-mono sg-break" title={`SHA-256 ${r.output_sha256}`}>{r.output_file}</td>
                <td className="sg-break" title={r.signer_issuer ?? ''}>{r.signer_subject}{r.source_kind === 'pfx' && <Badge size="sm" tone="warn" variant="soft" caps={false}> test certificate</Badge>}</td>
                <td>{r.signed_by ?? '—'}</td></tr>))}</tbody>
          </table>
        </Card>
      )}
      {sign && <SignDialog cid={cid} file={sign === 'manifest' ? undefined : sign} manifest={sign === 'manifest'} onClose={() => setSign(null)} />}
      <Dialog open={!!res} onClose={() => setRes(null)} size="lg" title="Signature verification">{res && <VerifyView r={res} />}</Dialog>
    </div>
  );
}

function VerifyTab() {
  const [file, setFile] = useState<File | null>(null);
  const [sig, setSig] = useState<File | null>(null);
  const go = useMutation({ mutationFn: () => signingApi.verifyUpload(file!, sig), onError: (e) => toast('error', 'Could not verify', (e as Error).message) });
  return (
    <Card padding="md" title="Verify a signed file" subtitle="Any signed PDF, or any file with its detached .p7s signature — e.g. a document received from another agency. Nothing is stored.">
      <div className="sg-grid">
        <Field label="Signed PDF, or the signed file"><input type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} aria-label="File to verify" /></Field>
        <Field label="Detached signature (.p7s) — not needed for a signed PDF"><input type="file" accept=".p7s,.p7m,.sig,.pem" onChange={(e) => setSig(e.target.files?.[0] ?? null)} aria-label="Signature file" /></Field>
      </div>
      <Button variant="primary" leadingIcon={<ShieldCheck size={15} />} disabled={!file} loading={go.isPending} onClick={() => go.mutate()}>Verify</Button>
      {go.data && <VerifyView r={{ ...go.data, file: file?.name }} />}
    </Card>
  );
}

function TrustTab() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['signing', 'trust'], queryFn: signingApi.trust });
  const input = useRef<HTMLInputElement>(null);
  const [kind, setKind] = useState<'anchors' | 'intermediates'>('anchors');
  const add = useMutation({
    mutationFn: (f: File) => signingApi.addTrust(f, kind),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ['signing'] }); toast('success', `${r.added.length} certificate(s) imported`); },
    onError: (e) => toast('error', 'Import failed', (e as Error).message),
  });
  const del = useMutation({ mutationFn: signingApi.removeTrust, onSuccess: () => qc.invalidateQueries({ queryKey: ['signing'] }) });
  return (
    <Card padding="md" title="Trust anchors" subtitle="Signatures are trusted only if the signer's certificate chains to a root certificate imported here. No root certificates are shipped: download the CCA India root(s) and the licensed CA certificates from their official sites and import them (.cer, .crt, .pem, .der or .p7b).">
      <div className="sg-row">
        <PillTabs aria-label="Certificate kind" size="sm" value={kind} onChange={(k) => setKind(k as 'anchors' | 'intermediates')}
          items={[{ id: 'anchors', label: 'Root (trust anchor)' }, { id: 'intermediates', label: 'Intermediate CA' }]} />
        <input ref={input} type="file" hidden accept=".cer,.crt,.pem,.der,.p7b,.p7c" onChange={(e) => { const f = e.target.files?.[0]; if (f) add.mutate(f); e.target.value = ''; }} />
        <Button leadingIcon={<Upload size={15} />} loading={add.isPending} onClick={() => input.current?.click()}>Import certificate…</Button>
      </div>
      {!q.data?.items.length ? <EmptyState icon={<KeyRound />} title="No trust anchors imported" description="Until a root is imported, verification shows signatures as 'valid — signer not trusted'." /> : (
        <table className="sg-table">
          <thead><tr><th>Kind</th><th>Subject</th><th>Valid to</th><th>SHA-256</th><th /></tr></thead>
          <tbody>{q.data.items.map((c) => (
            <tr key={c.sha256}><td>{c.kind === 'anchors' ? 'Root' : 'Intermediate'}</td><td className="sg-break">{c.subject}</td>
              <td className="ui-tnum">{c.not_after.slice(0, 10)}{c.expired && <Badge size="sm" tone="alert" variant="soft"> expired</Badge>}</td>
              <td className="ui-mono">{c.sha256.slice(0, 16)}…</td>
              <td><Button size="sm" variant="ghost" leadingIcon={<Trash2 size={13} />} aria-label="Remove" onClick={() => del.mutate(c.sha256)} /></td></tr>))}</tbody>
        </table>
      )}
    </Card>
  );
}

function SettingsTab() {
  const qc = useQueryClient();
  const st = useQuery({ queryKey: ['signing', 'status'], queryFn: signingApi.status });
  const texts = useQuery({ queryKey: ['signing', 'texts'], queryFn: signingApi.texts });
  const [cfg, setCfg] = useState<Partial<SigningConfig> | null>(null);
  const [tx, setTx] = useState<Record<string, string> | null>(null);
  const c: Partial<SigningConfig> = cfg ?? st.data?.config ?? {};
  const t: Record<string, string> = useMemo(() => tx ?? Object.fromEntries((texts.data?.items ?? []).map((x) => [x.key, x.text])), [tx, texts.data]);
  const save = useMutation({
    mutationFn: async () => { if (cfg) await signingApi.saveConfig(cfg); if (tx) await signingApi.saveTexts(tx); },
    onSuccess: () => { setCfg(null); setTx(null); qc.invalidateQueries({ queryKey: ['signing'] }); toast('success', 'Settings saved'); },
    onError: (e) => toast('error', 'Not saved', (e as Error).message),
  });
  const lib = st.data?.libraries;
  return (
    <div className="sg-stack">
      <Card padding="md" title="Token driver (PKCS#11 module)" subtitle="The DLL installed with your token's driver. Common locations are listed — those found on this computer are marked.">
        {lib && !lib.can_use_tokens && <p className="sg-warn">USB token signing is not available in this installation (pyHanko {lib.pyhanko ?? 'missing'}, python-pkcs11 {lib.pkcs11 ?? 'missing'}).</p>}
        <Field label="Module path"><TextInput className="ui-mono" value={c.pkcs11_module ?? ''} onChange={(e) => setCfg({ ...c, pkcs11_module: e.target.value })} placeholder="C:\\Windows\\System32\\eps2003csp11.dll" /></Field>
        <ul className="sg-modules">
          {(st.data?.known_modules ?? []).map((m) => m.paths.map((p) => (
            <li key={p.path}><button type="button" className="sg-link" onClick={() => setCfg({ ...c, pkcs11_module: p.path })}>{m.vendor}: <span className="ui-mono">{p.path}</span></button>
              {p.exists && <Badge size="sm" tone="success" variant="soft" caps={false}>found</Badge>}</li>)))}
        </ul>
        <Field label="Software certificate for testing (.pfx), optional"><TextInput className="ui-mono" value={c.pfx_path ?? ''} onChange={(e) => setCfg({ ...c, pfx_path: e.target.value })} /></Field>
      </Card>
      <Card padding="md" title="Time stamping (optional)" subtitle="An RFC 3161 time stamp proves when a signature existed (PAdES-B-T). It needs network access to the time-stamp server, so it is off by default.">
        <Checkbox checked={!!c.tsa_enabled} onChange={(v) => setCfg({ ...c, tsa_enabled: v })} label="Use a time-stamp server when I ask for a time stamp" />
        <Field label="Time-stamp server URL"><TextInput className="ui-mono" value={c.tsa_url ?? ''} onChange={(e) => setCfg({ ...c, tsa_url: e.target.value })} placeholder="https://…" /></Field>
        <div className="sg-grid">
          <Field label="Default reason"><TextInput value={c.reason ?? ''} onChange={(e) => setCfg({ ...c, reason: e.target.value })} /></Field>
          <Field label="Default location"><TextInput value={c.location ?? ''} onChange={(e) => setCfg({ ...c, location: e.target.value })} /></Field>
        </div>
      </Card>
      <Card padding="md" title="Legal wording" subtitle="Statutory or agency wording is not part of this software. Enter your own; until then documents print a clearly marked placeholder.">
        {(texts.data?.items ?? []).map((x) => (
          <Field key={x.key} label={x.title} hint={`Used in: ${x.used_in}`}>
            <TextArea rows={4} value={t[x.key] ?? ''} placeholder={x.placeholder} onChange={(e) => setTx({ ...t, [x.key]: e.target.value })} />
          </Field>
        ))}
      </Card>
      <div><Button variant="primary" disabled={!cfg && !tx} loading={save.isPending} onClick={() => save.mutate()}>Save settings</Button></div>
    </div>
  );
}

export function SigningPage() {
  const cid = useCaseId();
  const [tab, setTab] = useState('files');
  const st = useQuery({ queryKey: ['signing', 'status'], queryFn: signingApi.status });
  return (
    <Page className="sg-page">
      <PageHead title="Digital signatures" subtitle="Sign reports and exports with your DSC token; verify signatures offline. Revocation (CRL/OCSP) is not checked by this tool."
        badge={st.data ? <Badge size="sm" tone={st.data.anchors ? 'success' : 'warn'} variant="soft" icon={<BadgeCheck size={12} />}>{st.data.anchors} trust anchor{st.data.anchors === 1 ? '' : 's'}</Badge> : undefined} />
      <PillTabs aria-label="Signing" value={tab} onChange={setTab} items={[
        { id: 'files', label: 'Sign case files' }, { id: 'verify', label: 'Verify a file' }, { id: 'trust', label: 'Trust anchors' }, { id: 'settings', label: 'Settings' }]} />
      {st.data && !st.data.libraries.can_sign && <Card padding="md"><p className="sg-warn">Signing is not available: the pyHanko library is not installed.</p></Card>}
      {tab === 'files' && <FilesTab cid={cid} />}
      {tab === 'verify' && <VerifyTab />}
      {tab === 'trust' && <TrustTab />}
      {tab === 'settings' && <SettingsTab />}
    </Page>
  );
}
