// Choose the signing certificate: the examiner's DSC USB token (PKCS#11) or, for testing only, a .pfx file.
// The PIN is sent with the one request that signs and is never stored.
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { KeyRound, RefreshCw, Usb } from 'lucide-react';
import { Badge, Button, Checkbox, PillTabs } from '../../ui';
import { Field, TextInput } from '../../pages/screenKit';
import { signingApi, type SignerSpec, type TokenCert } from './api';

export interface SignerChoice { signer: SignerSpec; pin: string; timestamp: boolean; ready: boolean }

const certLine = (c: TokenCert) => `${c.subject_cn ?? c.subject} — issued by ${c.issuer_cn ?? c.issuer}, valid to ${c.not_after.slice(0, 10)}`;

export function SignerPicker({ value, onChange }: { value: SignerChoice; onChange: (v: SignerChoice) => void }) {
  const st = useQuery({ queryKey: ['signing', 'status'], queryFn: signingApi.status, staleTime: 30_000 });
  const [kind, setKind] = useState<'pkcs11' | 'pfx'>(value.signer.kind);
  const toks = useQuery({ queryKey: ['signing', 'tokens'], queryFn: () => signingApi.tokens(), enabled: kind === 'pkcs11' && !!st.data?.module_exists, retry: false, staleTime: 10_000 });
  const [pfx, setPfx] = useState(value.signer.kind === 'pfx' ? value.signer.path ?? '' : st.data?.config.pfx_path ?? '');
  const tsaOn = !!st.data?.config.tsa_enabled && !!st.data?.config.tsa_url;
  const sel = value.signer.kind === 'pkcs11' ? value.signer : null;
  const set = (patch: Partial<SignerChoice>) => {
    const next = { ...value, ...patch };
    const s = next.signer;
    next.ready = !!next.pin && (s.kind === 'pfx' ? !!s.path : !!(s.token_label || s.slot !== undefined));
    onChange(next);
  };
  const pickCert = (label: string, c: TokenCert) => set({ signer: { kind: 'pkcs11', token_label: label, cert_id: c.cert_id } });
  return (
    <div className="sg-picker">
      <PillTabs aria-label="Certificate source" size="sm" value={kind} onChange={(k) => { setKind(k as 'pkcs11' | 'pfx'); set({ signer: k === 'pfx' ? { kind: 'pfx', path: pfx } : { kind: 'pkcs11' } }); }}
        items={[{ id: 'pkcs11', label: 'DSC USB token', icon: <Usb size={14} /> }, { id: 'pfx', label: 'Certificate file (.pfx) — testing', icon: <KeyRound size={14} /> }]} />
      {kind === 'pkcs11' ? (
        !st.data?.module_exists ? (
          <p className="sg-warn">No token driver (PKCS#11 module) is configured or it is missing. Choose it on the Settings tab.</p>
        ) : (
          <div className="sg-tokens">
            <div className="sg-row"><span className="ui-micro sg-faint">Tokens</span>
              <Button size="sm" variant="ghost" leadingIcon={<RefreshCw size={13} />} loading={toks.isFetching} onClick={() => toks.refetch()}>Refresh</Button></div>
            {toks.error && <p className="sg-warn">{(toks.error as Error).message}</p>}
            {toks.data && !toks.data.tokens.length && <p className="sg-faint">No token found. Insert the DSC token and press Refresh.</p>}
            {(toks.data?.tokens ?? []).map((t) => (
              <div key={`${t.slot}-${t.serial}`} className="sg-token">
                <div className="sg-row"><b>{t.label || `Slot ${t.slot}`}</b><span className="sg-faint">{t.manufacturer} {t.model} · S/N {t.serial}</span></div>
                {t.error && <p className="sg-warn">{t.error}</p>}
                {t.certificates.map((c) => (
                  <label key={c.cert_id} className={`sg-cert${sel?.cert_id === c.cert_id && sel?.token_label === t.label ? ' is-on' : ''}`}>
                    <input type="radio" name="sg-cert" checked={sel?.cert_id === c.cert_id && sel?.token_label === t.label} onChange={() => pickCert(t.label, c)} />
                    <span>{certLine(c)}</span>
                    {c.expired && <Badge size="sm" tone="alert" variant="soft">Expired</Badge>}
                    {!c.signing_capable && <Badge size="sm" tone="warn" variant="soft">Not a signing certificate</Badge>}
                    {c.key_usage.includes('non_repudiation') && <Badge size="sm" tone="success" variant="soft" caps={false}>signing</Badge>}
                  </label>
                ))}
              </div>
            ))}
          </div>
        )
      ) : (
        <>
          <p className="sg-faint">{st.data?.notes.pfx}</p>
          <Field label="Path of the .pfx / .p12 file"><TextInput value={pfx} onChange={(e) => { setPfx(e.target.value); set({ signer: { kind: 'pfx', path: e.target.value } }); }} className="ui-mono" /></Field>
        </>
      )}
      <Field label={kind === 'pfx' ? 'Certificate password' : 'Token PIN'} hint="Used for this signature only; never stored. Tokens lock after a few wrong PINs.">
        <TextInput type="password" autoComplete="off" value={value.pin} onChange={(e) => set({ pin: e.target.value })} aria-label="PIN" />
      </Field>
      <Checkbox checked={value.timestamp && tsaOn} disabled={!tsaOn} onChange={() => set({ timestamp: !value.timestamp })}
        label={tsaOn ? `Add a trusted time stamp (${st.data?.config.tsa_url})` : 'Time stamp — off (works offline; enable a time-stamp server in Settings)'} />
    </div>
  );
}

export const emptyChoice = (): SignerChoice => ({ signer: { kind: 'pkcs11' }, pin: '', timestamp: false, ready: false });
