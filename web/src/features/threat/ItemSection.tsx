// Item detail panel section: threat-scan hits (YARA / Sigma / IOC / entropy) and PE quick facts for one item.
// Renders nothing when the item has no hits and was not entropy-scanned (analyser/features/threat.py).
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Badge } from '../../ui';
import { fmtBytes, fmtDate } from '../../lib/format';
import { qk } from '../../lib/hooks';
import { KIND_LABEL, SEV_TONE, threatApi, type Hit } from './api';
import './threat.css';

function hitLine(h: Hit & { detail: Record<string, unknown> }) {
  const d = h.detail || {};
  if (h.kind === 'yara') {
    const s = (d.strings as { id: string; offset: number; text: string }[] | undefined) ?? [];
    return s.slice(0, 3).map((x) => `${x.id} @ 0x${x.offset.toString(16)}`).join(', ') + (s.length > 3 ? ' …' : '');
  }
  if (h.kind === 'sigma') return `${h.matched ?? ''}${d.time ? ` · ${fmtDate(d.time as string)}` : ''}`;
  if (h.kind === 'ioc') return `${h.where_found ?? ''}: ${h.matched ?? ''}`;
  return h.matched ?? '';
}

export function ThreatItemSection({ cid, itemId }: { cid: string; itemId: number }) {
  const nav = useNavigate();
  const q = useQuery({ queryKey: qk.sub(cid, 'threat', 'item', itemId), queryFn: () => threatApi.item(cid, itemId), retry: false, staleTime: 30_000, meta: { silent: true } });
  const s = q.data;
  if (!s || (!s.hits.length && !s.entropy)) return null;
  const pe = s.entropy?.pe;
  return (
    <section className="ax-sect th-itemsect" data-testid="threat-item-section">
      <header className="ax-sect__h"><span className="ui-micro">Threat scan <span className="ax-sect__sub">· investigative lead</span></span>
        <button type="button" className="th-linkbtn ui-small" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/threat?item=${itemId}`)}>Open in Threat analysis</button>
      </header>
      {s.hits.length > 0 && (
        <ul className="th-itemhits">
          {s.hits.map((h) => (
            <li key={h.id}>
              <Badge tone="lavender" variant="soft" size="sm">{KIND_LABEL[h.kind]}</Badge>
              {h.severity && <Badge tone={SEV_TONE[h.severity]} variant="soft" size="sm">{h.severity}</Badge>}
              <b className="th-break">{h.rule}</b>
              <span className="ui-small ax-muted th-break">{h.source_name}{h.source_version ? ` v${h.source_version}` : ''} · {hitLine(h)}</span>
            </li>
          ))}
        </ul>
      )}
      {s.entropy && (
        <dl className="ax-kv">
          <div><dt>Entropy</dt><dd>{s.entropy.entropy.toFixed(3)} bits/byte {s.entropy.flagged ? <Badge tone="warn" variant="soft" size="sm">high, unrecognised format</Badge> : null}
            <span className="ax-muted"> · {fmtBytes(s.entropy.scanned)} read{s.entropy.sampled ? ' (sampled)' : ''}{s.entropy.reason && !s.entropy.flagged ? ` · ${s.entropy.reason}` : ''}</span></dd></div>
          {pe && pe.pe && !pe.error && <>
            <div><dt>PE</dt><dd>{pe.machine} · {pe.dll ? 'DLL' : 'executable'} · {String(pe.subsystem ?? '')}{pe.dotnet ? ' · .NET' : ''}</dd></div>
            <div><dt>Compile time</dt><dd>{pe.compile_time_iso ? fmtDate(pe.compile_time_iso) : '—'} <span className="ax-muted" title={pe.compile_time_note}>(linker timestamp, can be forged)</span></dd></div>
            <div><dt>Signature</dt><dd>{pe.signature_present ? <Badge tone="info" variant="soft" size="sm">certificate table present</Badge> : <Badge tone="neutral" variant="soft" size="sm">none</Badge>} <span className="ax-muted">not validated</span></dd></div>
            <div><dt>Imphash</dt><dd className="ui-mono">{pe.imphash ?? <span className="ax-muted">{pe.imphash_engine?.startsWith('pefile ') ? 'none (no import table)' : (pe.imphash_engine ?? '—')}</span>}</dd></div>
            {!!pe.sections?.length && <div><dt>Sections</dt><dd className="ui-small">{pe.sections.map((x) => `${x.name} (${x.entropy ?? '—'})`).join(', ')}{pe.packed_hint ? ' · high-entropy section' : ''}</dd></div>}
          </>}
        </dl>
      )}
    </section>
  );
}
