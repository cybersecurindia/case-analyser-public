// Targeted processing (analyser/ingest/targeted.py): "Processing scope" card for the wizard, a one-click per-source
// action ("Analyse remote access only"), the evidence-row chip and the "Process fully" upgrade.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Crosshair, Layers, MonitorSmartphone, TriangleAlert } from 'lucide-react';
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import { Badge, Button, Card, Checkbox, Dialog, PillTabs } from '../../ui';
import { Note } from '../../process/bits';
import { useNotify } from '../../process/notify';

export interface TargetModule {
  id: string; label: string; short: string; description: string; examples: string; version: string;
  patterns: number; platforms: string[]; features: string[]; artifact_types: string[]; needs: string[]; skipped: string[];
}
export interface TargetScope {
  evidence_id: number; label: string; text: string; targeted: boolean; listed: number; history: string | null;
  modules: { id: string; label: string; short: string; version: string }[];
  upgrade?: { status: string; job_id?: number; remaining?: number } | null;
}

async function req<T>(method: string, path: string): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  const res = await fetch(API_BASE + path, { method, headers });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}
const c = (id: string) => `/cases/${encodeURIComponent(id)}`;
export const tgtApi = {
  modules: () => req<{ modules: TargetModule[]; mandatory_steps: string[] }>('GET', '/process/targeted-modules'),
  state: (cid: string) => req<{ evidence: TargetScope[] }>('GET', `${c(cid)}/process/targeted`),
  upgrade: (cid: string, evId: number) => req<{ job_id: number; listed: number; queued: boolean }>('POST', `${c(cid)}/process/targeted/${evId}/upgrade`),
};

/** Short labels known without a request (evidence rows render before the module list loads). */
const SHORT: Record<string, string> = { remote_access: 'Remote access' };
export const targetedLabel = (ids: string[] | null | undefined, mods?: TargetModule[]) =>
  ids && ids.length ? `Targeted: ${ids.map((i) => mods?.find((m) => m.id === i)?.short || SHORT[i] || i).join(', ')}` : null;

function useModules() {
  return useQuery({ queryKey: ['targeted-modules'], queryFn: tgtApi.modules, staleTime: Infinity, meta: { silent: true } });
}

/** Disk images: quick triage (default for remote access: file table read, only matching files become items) or the
 * full file listing (every file an item; slower on large images). Ingest option targeted_listing. */
export function ListingChoice({ value, onChange, compact = false }: { value: 'quick' | 'full' | undefined; onChange: (v: 'quick' | 'full' | undefined) => void; compact?: boolean }) {
  const full = value === 'full';
  return (
    <div className="pp-checkopt" data-testid="targeted-listing">
      <Checkbox checked={full} onChange={(v) => onChange(v ? 'full' : undefined)}
        label={<span><b>Full file listing (slower)</b></span>} />
      <div className="pp-field__hint">
        {full ? 'Disk images: every file becomes a case item (listed with metadata). On images of hundreds of GB this takes much longer.'
          : compact ? 'Disk images (NTFS): quick triage — the file table is read once and only matching files become case items; every other entry is kept in a file-system listing (name, path, size, times).'
            : 'Off (default): quick triage for NTFS disk images — the file table ($MFT) is read once and only the files the module needs become case items. Every other entry is kept in a compact file-system listing (name, path, size, times, deleted flag) that the remote-access correlation uses as metadata. Process fully adds the rest later.'}
      </div>
    </div>
  );
}

/** Options step: Full processing (default) vs Targeted - selected modules only. */
export function ScopeCard({ value, onChange, perSource = 0, listing, onListing }: { value: string[] | null; onChange: (v: string[] | null) => void; perSource?: number; listing?: 'quick' | 'full'; onListing?: (v: 'quick' | 'full' | undefined) => void }) {
  const q = useModules();
  const mods = q.data?.modules || [];
  const sel = new Set(value || []);
  const toggle = (id: string, on: boolean) => onChange(mods.map((m) => m.id).filter((x) => (x === id ? on : sel.has(x))));
  const skipped = mods.filter((m) => sel.has(m.id))[0]?.skipped || [];
  return (
    <Card padding="lg" className="pp-optcard tgt-scope" data-testid="processing-scope"
      title={<span className="pp-optcard__title"><Crosshair size={18} aria-hidden="true" /> Processing scope</span>}
      subtitle="Process the whole evidence, or only what one question needs — much faster on large disk images and phones">
      <div className="pp-optcard__body">
        <PillTabs aria-label="Processing scope" value={value === null ? 'full' : 'targeted'}
          onChange={(v) => onChange(v === 'full' ? null : (value ?? (mods[0] ? [mods[0].id] : ['remote_access'])))}
          items={[{ id: 'full', label: 'Full processing (default)' }, { id: 'targeted', label: 'Targeted — selected modules only' }]} />
        {perSource > 0 && (
          <Note tone="info" icon={<Crosshair size={15} />}><span>{perSource} source{perSource === 1 ? ' is' : 's are'} set to <b>Analyse remote access only</b> in the
            previous step; that choice applies to {perSource === 1 ? 'it' : 'them'} whatever is chosen here.</span></Note>
        )}
        {value === null ? (
          <div className="pp-field__hint">Every file is hashed, indexed and analysed with the options below.</div>
        ) : (
          <div className="pp-sub">
            <div role="group" aria-label="Targeted modules">
              {mods.map((m) => (
                <div key={m.id} className="pp-checkopt">
                  <Checkbox checked={sel.has(m.id)} onChange={(v) => toggle(m.id, v)}
                    label={<span><b>{m.label}</b>: <span className="ui-muted">{m.examples}</span></span>} />
                  <div className="pp-field__hint">{m.description} <span className="ui-muted">Module v{m.version} · {m.patterns} path patterns.</span></div>
                </div>
              ))}
              {q.isLoading && <div className="pp-field__hint">Loading modules…</div>}
            </div>
            {onListing && sel.size > 0 && <ListingChoice value={listing} onChange={onListing} />}
            {sel.size === 0 ? <Note tone="warn" icon={<TriangleAlert size={15} />}>Select at least one module, or choose full processing.</Note> : (
              <Note tone="info" icon={<Layers size={15} />}>
                <span><b>Skipped in targeted mode:</b> {skipped.join(' · ')}. Every file is still listed with its name, path, size and times,
                and the choice is recorded in the audit log and the processing / exception reports. You can run <b>Process fully</b> later
                without redoing anything.</span>
              </Note>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

/** Sources step: one click for an added image / extraction. */
export function SourceScope({ value, onChange, listing, onListing }: { value: string[] | null | undefined; onChange: (v: string[] | null) => void; listing?: 'quick' | 'full'; onListing?: (v: 'quick' | 'full' | undefined) => void }) {
  const on = !!value && value.length > 0;
  return (
    <div className="pp-srcmode" data-testid="source-scope">
      <span className="pp-field__label">Scope</span>
      <PillTabs aria-label="Processing scope of this source" size="sm" value={on ? 'remote' : 'full'}
        onChange={(v) => onChange(v === 'remote' ? ['remote_access'] : null)}
        items={[{ id: 'full', label: 'Full processing' }, { id: 'remote', label: 'Analyse remote access only' }]} />
      <span className="ui-small ui-muted">
        {on ? 'Only remote-access tools (AnyDesk, TeamViewer, UltraViewer, RDP, RustDesk, AirDroid …), their logs and the files needed to corroborate them are analysed; everything else is listed with metadata. “Process fully” is available afterwards.'
          : 'Every file is processed with the options of the next step.'}
      </span>
      {on && onListing && <ListingChoice value={listing} onChange={onListing} compact />}
    </div>
  );
}

/** Evidence row chip ("Targeted: Remote access"). */
export function TargetedChip({ options }: { options?: Record<string, unknown> | null }) {
  const ids = (options?.targeted_modules as string[] | undefined) || null;
  const label = targetedLabel(ids);
  const up = options?.targeted_upgrade as { status?: string } | undefined;
  if (label) return <Badge tone="lavender" size="sm" icon={<Crosshair size={11} />} data-testid="targeted-chip">{label}</Badge>;
  if (up && up.status && up.status !== 'done') return <Badge tone="warn" size="sm" variant="soft">Process fully: {up.status}</Badge>;
  return null;
}

/** "Process fully" after targeted processing. */
export function ProcessFullyButton({ cid, evidenceId, options, disabled }: { cid: string; evidenceId: number; options?: Record<string, unknown> | null; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const qc = useQueryClient();
  const toast = useNotify();
  const up = options?.targeted_upgrade as { status?: string } | undefined;
  const show = !!(options?.targeted_modules as string[] | undefined)?.length || (up && up.status && up.status !== 'done' && up.status !== 'queued' && up.status !== 'running');
  const m = useMutation({
    mutationFn: () => tgtApi.upgrade(cid, evidenceId),
    onSuccess: (r) => {
      toast('success', 'Full processing queued', `${r.listed.toLocaleString()} listed files will be processed; nothing already processed is redone.`);
      setOpen(false);
      qc.invalidateQueries({ queryKey: ['pstatus', cid] });
    },
    onError: (e) => toast('error', 'Could not start full processing', (e as Error).message),
  });
  if (!show) return null;
  return (
    <>
      <Button size="sm" variant="primary" leadingIcon={<MonitorSmartphone size={14} />} disabled={disabled} onClick={(e) => { e.stopPropagation(); setOpen(true); }} data-testid="process-fully">Process fully…</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title="Process this evidence fully" size="sm"
        description="Targeted processing analysed only the files the selected module needs."
        footer={<><Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button><Button variant="primary" loading={m.isPending} onClick={() => m.mutate()}>Process fully</Button></>}>
        <p className="ui-small">The files that were only listed are now hashed, indexed and analysed with this evidence's processing options. Items already
          processed are kept as they are (same ids, tags, findings and notes); nothing is created twice. The upgrade is recorded in the audit log.</p>
      </Dialog>
    </>
  );
}
