import { useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Archive, CircleCheck, Cpu, FileUp, Fingerprint, Layers, ListChecks, Mail, Plus, RotateCcw, Save, ScanText, ShieldCheck, Trash2, TriangleAlert,
} from 'lucide-react';
import { Modal, useToast } from '../../components/ui';
import type { KeywordList } from '../../api/types';
import { papi } from '../api';
import { OptRow, SectionCard } from '../bits';
import {
  GiB, PRESETS, loadProfiles, optionsSummary, parsePasswords, sameOptions, saveProfiles, setLastProfileId, type ProcOptions, type Profile,
} from '../options';
import { newKey } from '../queue';
import type { KwDraft, WizardState } from './Wizard';

type Update = <K extends keyof WizardState>(k: K, v: WizardState[K] | ((p: WizardState[K]) => WizardState[K])) => void;

const termCount = (s: string) => s.split(/\r?\n/).map((x) => x.trim()).filter(Boolean).length;

function NumField({ label, value, onChange, min, max, step = 1, suffix, width = 120 }: {
  label: string; value: number; onChange: (n: number) => void; min?: number; max?: number; step?: number; suffix?: string; width?: number;
}) {
  return (
    <label className="field" style={{ width }}>{label}
      <span className="pp-num">
        <input className="input" type="number" value={value} min={min} max={max} step={step}
          onChange={(e) => { const n = Number(e.target.value); if (!Number.isNaN(n)) onChange(n); }} />
        {suffix && <span className="faint small">{suffix}</span>}
      </span>
    </label>
  );
}

export default function OptionsStep({ st, update, existingLists }: { st: WizardState; update: Update; existingLists: KeywordList[] }) {
  const toast = useToast();
  const sys = useQuery({ queryKey: ['system'], queryFn: papi.system, staleTime: 60_000 });
  const defs = useQuery({ queryKey: ['pdefaults'], queryFn: papi.defaults, staleTime: Infinity });
  const [userProfiles, setUserProfiles] = useState<Profile[]>(loadProfiles);
  const [saving, setSaving] = useState(false);
  const [profName, setProfName] = useState('');
  const [showLimits, setShowLimits] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const o = st.options;
  const set = <K extends keyof ProcOptions>(k: K, v: ProcOptions[K]) => update('options', (p) => ({ ...p, [k]: v }));
  const profiles = [...PRESETS, ...userProfiles];
  const current = profiles.find((p) => p.id === st.profileId);
  const modified = !!current && !sameOptions(current.options, o);

  const applyProfile = (id: string) => {
    const p = profiles.find((x) => x.id === id);
    if (!p) return;
    update('profileId', id);
    update('options', { ...p.options });
    setLastProfileId(id);
  };
  const saveAs = () => {
    const name = profName.trim();
    if (!name) return;
    const existing = userProfiles.find((p) => p.name.toLowerCase() === name.toLowerCase());
    const prof: Profile = { id: existing?.id || `u-${newKey()}`, name, description: optionsSummary(o).join(' · '), options: { ...o } };
    const list = existing ? userProfiles.map((p) => (p.id === prof.id ? prof : p)) : [...userProfiles, prof];
    setUserProfiles(list);
    saveProfiles(list);
    update('profileId', prof.id);
    setLastProfileId(prof.id);
    setSaving(false);
    setProfName('');
    toast('success', `Profile “${name}” saved`);
  };
  const deleteProfile = () => {
    if (!current || current.builtin) return;
    const list = userProfiles.filter((p) => p.id !== current.id);
    setUserProfiles(list);
    saveProfiles(list);
    applyProfile('default');
  };

  // ---------- capabilities
  const ocr = sys.data?.ocr;
  const ar = (sys.data?.archives || {}) as Record<string, unknown>;
  const tools = (ar.tools || {}) as Record<string, unknown>;
  const z7 = tools['7z'] as { version?: string; path?: string } | null | undefined;
  const installed = ocr?.languages || [];
  const langs = o.ocr_langs.split('+').map((x) => x.trim()).filter(Boolean);
  const missingLangs = ocr?.available ? langs.filter((l) => !installed.includes(l)) : [];
  const toggleLang = (l: string) => {
    const next = langs.includes(l) ? langs.filter((x) => x !== l) : [...langs, l];
    set('ocr_langs', next.join('+') || 'eng');
  };
  const engines = ocr?.engines || [];
  const cpu = defs.data?.cpu_count || navigator.hardwareConcurrency || 4;
  const pwCount = parsePasswords(st.passwords).length;

  // ---------- keyword lists
  const setLists = (f: (l: KwDraft[]) => KwDraft[]) => update('keywordLists', f);
  const loadFiles = async (files: FileList | null) => {
    if (!files) return;
    const added: KwDraft[] = [];
    for (const f of Array.from(files)) {
      const text = await f.text();
      added.push({ key: newKey(), name: f.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' '), terms: text.replace(/\r\n/g, '\n').trim() });
    }
    setLists((l) => [...l, ...added]);
    if (fileRef.current) fileRef.current.value = '';
    toast('success', `Loaded ${added.length} keyword list${added.length > 1 ? 's' : ''}`, added.map((a) => `${a.name} (${termCount(a.terms)} terms)`).join(', '));
  };
  const listNames = useMemo(() => new Set(existingLists.map((l) => l.name.toLowerCase())), [existingLists]);

  return (
    <div className="col" style={{ gap: 16 }}>
      <div className="pp-step-h">
        <h2>Processing options</h2>
        <p className="muted">Choose what processing extracts. Options apply to every evidence source added in this step.</p>
      </div>

      <div className="card pp-profilebar">
        <ShieldCheck size={16} className="faint" />
        <label className="row" style={{ gap: 8 }}>
          <span className="small muted" style={{ fontWeight: 600 }}>Profile</span>
          <select className="select" value={st.profileId} onChange={(e) => applyProfile(e.target.value)} style={{ minWidth: 200 }}>
            <optgroup label="Presets">{PRESETS.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</optgroup>
            {userProfiles.length > 0 && <optgroup label="Saved profiles">{userProfiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</optgroup>}
          </select>
        </label>
        {modified && <span className="badge warn">modified</span>}
        <span className="faint small ellipsis grow" title={current?.description}>{current?.description}</span>
        {modified && <button className="btn ghost sm" onClick={() => applyProfile(st.profileId)} title="Discard changes"><RotateCcw size={13} /> Reset</button>}
        <button className="btn sm" onClick={() => { setProfName(current && !current.builtin ? current.name : ''); setSaving(true); }}><Save size={13} /> Save as profile…</button>
        {current && !current.builtin && <button className="btn ghost sm icon danger" title="Delete this profile" onClick={deleteProfile}><Trash2 size={13} /></button>}
      </div>

      <div className="pp-optgrid">
        <div className="col" style={{ gap: 14 }}>
          <SectionCard title="Containers & archives" icon={<Archive size={15} />}>
            <OptRow title="Expand archives & containers" checked={o.expand_archives} onChange={(v) => set('expand_archives', v)}
              desc="zip, 7z, rar, tar/gz/bz2/xz, ISO, CAB, e-mail attachments and embedded Office objects — recursively. Every nested item is hashed and indexed.">
              <div className="row" style={{ gap: 12, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                <NumField label="Max nesting depth" value={o.max_depth} min={1} max={64} onChange={(n) => set('max_depth', Math.max(1, Math.min(64, n)))} />
                <button type="button" className="btn ghost sm" onClick={() => setShowLimits(!showLimits)}>{showLimits ? 'Hide' : 'Show'} safety limits</button>
              </div>
              {showLimits && (
                <div className="row" style={{ gap: 12, marginTop: 10, flexWrap: 'wrap' }}>
                  <NumField label="Max members / container" value={o.max_members} min={100} step={1000} width={170} onChange={(n) => set('max_members', Math.max(100, n))} />
                  <NumField label="Max expanded / file" value={Math.round(o.max_expand_bytes / GiB)} min={1} suffix="GB" width={150} onChange={(n) => set('max_expand_bytes', Math.max(1, n) * GiB)} />
                  <NumField label="Max compression ratio" value={o.max_ratio} min={10} suffix=": 1" width={160} onChange={(n) => set('max_ratio', Math.max(10, n))} />
                </div>
              )}
              <label className="field" style={{ marginTop: 10 }}>Passwords to try for encrypted archives & documents (one per line)
                <textarea className="textarea" rows={3} value={st.passwords} onChange={(e) => update('passwords', e.target.value)} placeholder={'infected\nHarbour2024!'} spellCheck={false} />
              </label>
              <div className="faint tiny">{pwCount ? `${pwCount} password${pwCount > 1 ? 's' : ''} — ` : ''}Used for this processing run only; passwords are never saved in profiles. Items that stay locked are listed as “encrypted”.</div>
            </OptRow>
            <OptRow title="Use 7-Zip / external tools" checked={o.use_external_tools} onChange={(v) => set('use_external_tools', v)} disabled={!o.expand_archives}
              badge={sys.data ? (z7 ? <span className="badge good">7-Zip {z7.version || ''}</span> : <span className="badge warn">7-Zip not found</span>) : null}
              desc="RAR (incl. multi-volume), CAB, ISO, WIM, ARJ, LZH… Without a tool those containers are recorded as “unsupported” with a hint." />
          </SectionCard>

          <SectionCard title="E-mail" icon={<Mail size={15} />}>
            {!o.expand_archives && <div className="pp-warnline"><TriangleAlert size={13} /> Mail stores and attachments are only opened when container expansion is on.</div>}
            <OptRow fixed title="Outlook PST / OST" disabled={!o.expand_archives}
              badge={sys.data ? (ar.pst ? <span className="badge good">supported</span> : <span className="badge warn">reader missing</span>) : null}
              desc="Every message, attachment and folder of the mailbox becomes an item; folder structure is kept." />
            <OptRow fixed title="mbox / Thunderbird / mboxrd" disabled={!o.expand_archives} desc="Unix mailboxes incl. Thunderbird profiles (files without extension next to a .msf index)." />
            <OptRow fixed title="EML / MSG with attachments" disabled={!o.expand_archives} desc="Attachments are expanded; families (e-mail + attachments) are kept together." />
            <OptRow fixed title="Threading & de-duplication" desc="Conversations are threaded; the same message in different formats is detected as a duplicate." />
          </SectionCard>

          <SectionCard title="Hashing & integrity" icon={<Fingerprint size={15} />} sub="always on">
            <OptRow fixed title="MD5, SHA-1 and SHA-256" desc="Computed for every file and every nested item." />
            <OptRow fixed title="Case-wide duplicate detection" desc="Exact duplicates by SHA-256 across all evidence sources." />
            <OptRow fixed title="Evidence manifest" desc="SHA-256 manifest over every source file (path, size, hash) for later verification." />
          </SectionCard>
        </div>

        <div className="col" style={{ gap: 14 }}>
          <SectionCard title="OCR" icon={<ScanText size={15} />}
            right={sys.data ? (ocr?.available ? <span className="badge good"><CircleCheck size={11} /> {engines[0]?.name} {engines[0]?.version}</span> : <span className="badge warn"><TriangleAlert size={11} /> no engine</span>) : null}>
            {ocr && !ocr.available && (o.ocr || o.ocr_images) && (
              <div className="pp-warnline"><TriangleAlert size={13} /> {ocr.hint || 'No OCR engine is installed.'} Scanned documents will be flagged “needs OCR” and their text will not be searchable.</div>
            )}
            <OptRow title="OCR scanned PDFs & TIFF scans" checked={o.ocr} onChange={(v) => set('ocr', v)}
              desc="Pages without a text layer, image-only PDFs, multipage / fax TIFFs." />
            <OptRow title="OCR pictures" checked={o.ocr_images} onChange={(v) => set('ocr_images', v)}
              desc="Screenshots and photographed documents. Slower; photos without text are skipped quickly." />
            {(o.ocr || o.ocr_images) && (
              <div className="pp-opt-sub" style={{ marginLeft: 46 }}>
                <div className="field">Languages
                  <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
                    {(installed.length ? installed : ['eng', 'hin']).map((l) => (
                      <button key={l} type="button" className={`pp-chip ${langs.includes(l) ? 'on' : ''}`} onClick={() => toggleLang(l)}>{l}</button>
                    ))}
                    <input className="input mono" style={{ width: 150, height: 26 }} value={o.ocr_langs} onChange={(e) => set('ocr_langs', e.target.value)} title="Tesseract language packs joined with +, e.g. eng+hin+urd" />
                  </div>
                </div>
                {missingLangs.length > 0 && <div className="pp-warnline"><TriangleAlert size={13} /> Not installed (will be skipped): {missingLangs.join(', ')}</div>}
                <div className="row" style={{ gap: 12, marginTop: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <label className="field" style={{ width: 160 }}>Engine
                    <select className="select" value={o.ocr_engine} onChange={(e) => set('ocr_engine', e.target.value as ProcOptions['ocr_engine'])}>
                      <option value="auto">Automatic</option>
                      <option value="tesseract" disabled={!!sys.data && !engines.some((e) => e.name === 'tesseract')}>Tesseract</option>
                      <option value="rapidocr" disabled={!!sys.data && !engines.some((e) => e.name === 'rapidocr')}>RapidOCR</option>
                    </select>
                  </label>
                  <NumField label="Max pages / document" value={o.ocr_max_pages} min={1} width={150} onChange={(n) => set('ocr_max_pages', Math.max(1, n))} />
                  <NumField label="Timeout / page" value={o.ocr_timeout} min={5} suffix="s" width={120} onChange={(n) => set('ocr_timeout', Math.max(5, n))} />
                </div>
              </div>
            )}
          </SectionCard>

          <SectionCard title="Content & storage" icon={<Layers size={15} />}>
            <div className="pp-opt">
              <div className="pp-opt-ctl"><span className="pp-fixed"><ShieldCheck size={13} /></span></div>
              <div className="grow">
                <div className="pp-opt-t">Case storage</div>
                <div className="seg" style={{ margin: '6px 0 4px' }}>
                  <button type="button" className={o.store_natives ? 'on' : ''} onClick={() => set('store_natives', true)}>Self-contained (copy natives)</button>
                  <button type="button" className={!o.store_natives ? 'on' : ''} onClick={() => set('store_natives', false)}>Index only</button>
                </div>
                <div className="pp-opt-d">{o.store_natives
                  ? 'Every native file is copied into the case store (hash-verified). The case keeps working when the source drive is disconnected.'
                  : 'Only text, metadata and hashes are stored. Previews and exports of loose files need the source folder to stay available.'}</div>
              </div>
            </div>
            <OptRow title="Extract entities" checked={o.extract_entities} onChange={(v) => set('extract_entities', v)}
              desc="E-mail addresses, phone numbers, URLs, IP addresses, IBANs, card numbers, crypto wallets, names." />
            <OptRow title="Generate thumbnails" checked={o.thumbnails} onChange={(v) => set('thumbnails', v)} desc="Picture and document previews for the gallery view." />
            <OptRow fixed title="Full-text index & artifacts" desc="Extracted text and metadata; chats, browser history, contacts, calendars and logs are parsed into records." />
          </SectionCard>

          <SectionCard title="Performance" icon={<Cpu size={15} />}>
            <div className="pp-workers">
              <label className="check"><input type="radio" name="workers" checked={o.workers === null} onChange={() => set('workers', null)} /> Automatic — all {cpu} CPU cores</label>
              <label className="check"><input type="radio" name="workers" checked={o.workers !== null} onChange={() => set('workers', Math.max(1, Math.floor(cpu / 2)))} /> Limit workers</label>
              {o.workers !== null && (
                <div className="row" style={{ gap: 10, marginLeft: 22 }}>
                  <input type="range" min={1} max={Math.max(cpu, 2) * 2} value={o.workers} onChange={(e) => set('workers', Number(e.target.value))} style={{ width: 220 }} />
                  <b>{o.workers}</b><span className="faint small">worker{o.workers > 1 ? 's' : ''}</span>
                </div>
              )}
              <div className="faint small">Each worker processes one file at a time. Fewer workers keep this computer responsive for other work.</div>
            </div>
          </SectionCard>
        </div>

        <SectionCard className="span2" title="Keyword lists" icon={<ListChecks size={15} />} sub="searched during processing; hits appear in Case Examiner → Keywords"
          right={<>
            <input ref={fileRef} type="file" accept=".txt,.csv,text/plain" multiple style={{ display: 'none' }} onChange={(e) => loadFiles(e.target.files)} />
            <button className="btn sm" onClick={() => fileRef.current?.click()}><FileUp size={13} /> Load from .txt…</button>
            <button className="btn sm" onClick={() => setLists((l) => [...l, { key: newKey(), name: `Keywords ${l.length + 1}`, terms: '' }])}><Plus size={13} /> New list</button>
          </>}>
          {existingLists.length > 0 && (
            <div className="pp-existing small">
              <span className="faint">Already in this case (run automatically):</span>
              {existingLists.map((l) => <span key={l.id} className="pp-extchip">{l.name} <b>{l.terms.length}</b></span>)}
            </div>
          )}
          {st.keywordLists.length === 0 ? (
            <div className="faint small" style={{ padding: '4px 2px' }}>
              No keyword lists. Paste terms into a new list or load a .txt file (one term per line). Syntax: <span className="mono">cocaine</span>,{' '}
              <span className="mono">"bank transfer"</span>, <span className="mono">/\bIBAN\b/</span> (regex), <span className="mono">case:Harbour</span> (case-sensitive).
            </div>
          ) : (
            <div className="pp-kwgrid">
              {st.keywordLists.map((l) => {
                const n = termCount(l.terms);
                const dup = listNames.has(l.name.trim().toLowerCase());
                return (
                  <div key={l.key} className="pp-kw">
                    <div className="row">
                      <input className="input grow" value={l.name} onChange={(e) => setLists((x) => x.map((y) => (y.key === l.key ? { ...y, name: e.target.value } : y)))} placeholder="List name" />
                      <span className="badge">{n} term{n === 1 ? '' : 's'}</span>
                      <button className="btn ghost sm icon danger" title="Remove list" onClick={() => setLists((x) => x.filter((y) => y.key !== l.key))}><Trash2 size={13} /></button>
                    </div>
                    <textarea className="textarea" rows={6} value={l.terms} spellCheck={false} placeholder={'one term per line\n"exact phrase"\n/regex/'}
                      onChange={(e) => setLists((x) => x.map((y) => (y.key === l.key ? { ...y, terms: e.target.value } : y)))} />
                    {dup && <div className="pp-warnline"><TriangleAlert size={12} /> A list with this name already exists in the case — a second list will be created.</div>}
                    {!n && <div className="faint tiny">Empty lists are ignored.</div>}
                  </div>
                );
              })}
            </div>
          )}
        </SectionCard>
      </div>

      {saving && (
        <Modal title="Save processing profile" onClose={() => setSaving(false)}
          footer={<><button className="btn" onClick={() => setSaving(false)}>Cancel</button><button className="btn primary" disabled={!profName.trim()} onClick={saveAs}><Save size={14} /> Save</button></>}>
          <label className="field">Profile name
            <input className="input" autoFocus value={profName} onChange={(e) => setProfName(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && saveAs()} placeholder="e.g. Phones — full OCR" />
          </label>
          <div className="faint small">{optionsSummary(o).join(' · ')}</div>
          <div className="faint small">Profiles are stored on this computer. Passwords and keyword lists are not part of a profile.</div>
        </Modal>
      )}
    </div>
  );
}
