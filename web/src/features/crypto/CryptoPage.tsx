// Route /cases/:caseId/crypto — Encryption & Credentials (analyser/features/crypto_credentials.py).
// Anti-forensics tool card, BitLocker recovery keys found in the evidence, stored credentials / Wi-Fi / browser
// logins / keychain, and the unified encrypted-files list. Secrets are masked unless include_secrets was set.
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { KeyRound, ShieldAlert, LockKeyhole, FileLock2 } from 'lucide-react';
import { Badge, Button, Card, EmptyState, PillTabs, SearchField, Skeleton } from '../../ui';
import { toast } from '../../components/ui';
import { qk, useCaseId } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { PageHeader, Hint } from '../extra/shared';
import { cryptoSummary, cryptoTools, cryptoRecoveryKeys, cryptoCredentials, cryptoEncryptedFiles, useRecoveryKey } from './api';
import '../extra/extra.css';
import '../windows/windows.css';

type Tab = 'tools' | 'recovery' | 'credentials' | 'encrypted';

export function CryptoPage() {
  const cid = useCaseId();
  const [tab, setTab] = useState<Tab>('tools');
  const summary = useQuery({ queryKey: qk.sub(cid, 'crypto', 'summary'), queryFn: () => cryptoSummary(cid) });
  const s = summary.data;
  return (
    <div className="xa-page win-page ui-scroll">
      <PageHeader eyebrow="Encryption & Credentials" title="Encryption & Credentials"
        subtitle="Keys, credentials and anti-forensics tools. Secrets are masked unless the examiner enabled include_secrets; decryption needs a lawfully obtained password." />
      {s ? (
        <div className="win-toolbar win-pad">
          <Badge tone="info" variant="soft" size="sm">{fmtNum(s.counts['crypto.recovery_key'] || 0)} recovery keys</Badge>
          <Badge tone="neutral" variant="soft" size="sm">{fmtNum((s.counts['crypto.credential'] || 0) + (s.counts['crypto.browser_login'] || 0) + (s.counts['crypto.wifi'] || 0))} credentials</Badge>
          <Badge tone="warn" variant="soft" size="sm">{fmtNum(s.anti_forensics.total)} anti-forensics tools</Badge>
          <Badge tone="alert" variant="soft" size="sm">{fmtNum(s.encrypted_files.items)} encrypted files</Badge>
        </div>
      ) : <div className="win-pad"><Skeleton lines={1} /></div>}
      <div className="win-pad">
        <PillTabs aria-label="View" size="sm" variant="outline" value={tab} onChange={(v) => setTab(v as Tab)}
          items={[
            { id: 'tools', label: 'Anti-forensics', icon: <ShieldAlert size={14} /> },
            { id: 'recovery', label: 'Recovery keys', icon: <KeyRound size={14} /> },
            { id: 'credentials', label: 'Credentials', icon: <LockKeyhole size={14} /> },
            { id: 'encrypted', label: 'Encrypted files', icon: <FileLock2 size={14} /> },
          ]} />
      </div>
      {tab === 'tools' && <ToolsTab cid={cid} />}
      {tab === 'recovery' && <RecoveryTab cid={cid} />}
      {tab === 'credentials' && <CredentialsTab cid={cid} />}
      {tab === 'encrypted' && <EncryptedTab cid={cid} />}
    </div>
  );
}

function ToolsTab({ cid }: { cid: string }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'crypto', 'tools'), queryFn: () => cryptoTools(cid) });
  if (q.isLoading) return <div className="win-pad"><Skeleton lines={4} /></div>;
  const tools = q.data?.tools ?? [];
  if (!tools.length) return <EmptyState icon={<ShieldAlert size={22} />} title="No encryption or anti-forensics tools detected"
    description="Correlated from installed programs, Prefetch, Amcache, ShimCache, BAM, UserAssist, LNK and app lists." />;
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-pad ui-small ui-muted">Investigative aid: presence of a tool is not proof it was used to destroy or hide evidence. Many of these tools have legitimate uses.</div>
      <div className="xa-tablewrap">
        <table className="xa-table win-table">
          <thead><tr><th>Tool</th><th>Category</th><th>Evidence</th><th>Artifacts</th></tr></thead>
          <tbody>
            {tools.map((t) => (
              <tr key={`${t.evidence_id}-${t.tool}`}>
                <td><strong>{t.tool}</strong>{t.note ? <Hint content={t.note}> ⓘ</Hint> : null}</td>
                <td><Badge tone="info" variant="soft" size="sm">{t.category_label || t.category}</Badge></td>
                <td className="ui-small">{t.evidence_of.join(', ')}</td>
                <td className="ui-small">{t.artifact_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function RecoveryTab({ cid }: { cid: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: qk.sub(cid, 'crypto', 'recovery'), queryFn: () => cryptoRecoveryKeys(cid) });
  if (q.isLoading) return <div className="win-pad"><Skeleton lines={4} /></div>;
  const keys = q.data?.recovery_keys ?? [];
  if (!keys.length) return <EmptyState icon={<KeyRound size={22} />} title="No BitLocker recovery keys found in the evidence"
    description="Saved *.TXT key files, keys printed to PDF or pasted into documents, and .BEK startup keys." />;
  const onUse = async (aid: number) => {
    try { const r = await useRecoveryKey(cid, aid); toast('success', r.note); qc.invalidateQueries({ queryKey: qk.sub(cid, 'crypto', 'recovery') }); }
    catch (e) { toast('error', (e as Error).message); }
  };
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-pad ui-small ui-muted">{q.data?.note}</div>
      <div className="xa-tablewrap">
        <table className="xa-table win-table">
          <thead><tr><th>Identifier</th><th>Protector</th><th>Key</th><th>File</th><th aria-label="Actions" /></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.artifact_id}>
                <td className="ui-mono ui-small">{k.key_id || '—'}</td>
                <td className="ui-small">{k.protector}</td>
                <td className="ui-mono ui-small">{k.recovery_key}</td>
                <td className="ui-small">{k.file || '—'}</td>
                <td>{k.in_unlock_store ? <Badge tone="success" variant="soft" size="sm">in unlock store</Badge>
                  : <Button size="sm" variant="ghost" onClick={() => onUse(k.artifact_id)}>Use to unlock…</Button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function CredentialsTab({ cid }: { cid: string }) {
  const [qstr, setQ] = useState('');
  const q = useQuery({ queryKey: qk.sub(cid, 'crypto', 'credentials', qstr), queryFn: () => cryptoCredentials(cid, { q: qstr || undefined }) });
  const rows = q.data?.credentials ?? [];
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-pad"><SearchField size="sm" variant="soft" label="Filter credentials" placeholder="Service, user, origin…" value={qstr} onChange={setQ} /></div>
      {q.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : !rows.length ? <EmptyState title="No stored credentials" /> : (
        <div className="xa-tablewrap">
          <table className="xa-table win-table">
            <thead><tr><th>Type</th><th>Detail</th><th>Encryption</th><th>Secret</th></tr></thead>
            <tbody>
              {rows.map((r) => {
                const d = r.data as Record<string, string>;
                return (
                  <tr key={r.artifact_id}>
                    <td><Badge tone="neutral" variant="soft" size="sm">{d.kind || r.type}</Badge></td>
                    <td className="ui-small">{d.ssid || d.origin || d.target_name || d.description || d.service || r.title}{d.username ? ` — ${d.username}` : ''}</td>
                    <td className="ui-small">{d.encryption || d.password_scheme || d.os_crypt_scheme || '—'}</td>
                    <td className="ui-small ui-muted">{d.decrypted ? 'decrypted' : 'masked'}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function EncryptedTab({ cid }: { cid: string }) {
  const [qstr, setQ] = useState('');
  const q = useQuery({ queryKey: qk.sub(cid, 'crypto', 'encrypted', qstr), queryFn: () => cryptoEncryptedFiles(cid, { q: qstr || undefined }) });
  const rows = q.data?.files ?? [];
  return (
    <Card padding="none" className="win-table-card">
      <div className="win-pad"><SearchField size="sm" variant="soft" label="Filter encrypted files" placeholder="Name or path…" value={qstr} onChange={setQ} /></div>
      {q.isLoading ? <div className="win-pad"><Skeleton lines={4} /></div> : !rows.length ? <EmptyState icon={<FileLock2 size={22} />} title="No encrypted files" /> : (
        <div className="xa-tablewrap">
          <table className="xa-table win-table">
            <thead><tr><th>Name</th><th>Type</th><th>Reason</th><th>How to open</th></tr></thead>
            <tbody>
              {rows.map((f) => (
                <tr key={f.item_id}>
                  <td className="ui-small ui-mono">{f.name}</td>
                  <td className="ui-small">{f.ext || '?'}</td>
                  <td className="ui-small">{f.reason}</td>
                  <td className="ui-small ui-muted">{f.how_to_open}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
