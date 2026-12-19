import { useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Archive, AudioLines, Cpu, FileUp, Fingerprint, Gauge, Layers, ListChecks, Mail, Plus, RotateCcw, Save, ScanText, Smartphone, Trash2,
  TriangleAlert,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, Chip, Dialog, IconButton, PillTabs, Toggle } from '../../ui';
import type { KeywordList } from '../../api/types';
import { papi, type MobileDecoder } from '../api';
import { useNotify } from '../notify';
import { Field, FixedRow, IconTile, NumField, Note, TextArea, TextInput } from '../bits';
import {
  GiB, PRESETS, loadProfiles, optionsSummary, parsePasswords, sameOptions, saveProfiles, setLastProfileId, type ProcOptions, type Profile,
} from '../options';
import { newKey } from '../queue';
import { SpeedOptions } from '../../features/speed';
import { ScopeCard } from '../../features/targeted';
import type { KwDraft, WizardState } from './Wizard';

type Update = <K extends keyof WizardState>(k: K, v: WizardState[K] | ((p: WizardState[K]) => WizardState[K])) => void;

const termCount = (s: string) => s.split(/\r?\n/).map((x) => x.trim()).filter(Boolean).length;

function OptCard({ icon, title, subtitle, action, children, className }: { icon: ReactNode; title: string; subtitle?: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <Card padding="lg" className={`pp-optcard ${className || ''}`} action={action}
      title={<span className="pp-optcard__title"><IconTile size={32}>{icon}</IconTile>{title}</span>} subtitle={subtitle}>
      <div className="pp-optcard__body">{children}</div>
    </Card>
  );
}

function MobileAppsCard({ apps, decoders, loading, onChange }: {
  apps: string[] | null; decoders?: MobileDecoder[]; loading: boolean; onChange: (v: string[] | null) => void;
}) {
  const list = decoders || [];
  const sel = new Set(apps || []);
  const toggle = (n: string, on: boolean) => onChange(list.map((d) => d.name).filter((x) => (x === n ? on : sel.has(x))));
  return (
    <OptCard icon={<Smartphone size={17} />} title="Mobile app decoders" subtitle="Phone extractions: app databases and files decoded into chats, calls, contacts, locations…">
      <PillTabs aria-label="Mobile app decoding" value={apps === null ? 'all' : 'some'}
        onChange={(v) => onChange(v === 'all' ? null : (apps ?? list.map((d) => d.name)))}
        items={[{ id: 'all', label: 'Decode all apps' }, { id: 'some', label: 'Decode only selected apps', disabled: !list.length }]} />
      {apps === null ? (
        <div className="pp-field__hint">{loading ? 'Loading decoders…' : list.length
          ? `All ${list.length} app decoder${list.length === 1 ? '' : 's'} run on every matching database and file.`
          : 'No mobile app decoders are installed in this version.'}</div>
      ) : (
        <div className="pp-sub">
          <div className="pp-inline">
            <Button variant="ghost" size="sm" onClick={() => onChange(list.map((d) => d.name))}>Select all</Button>
            <Button variant="ghost" size="sm" onClick={() => onChange([])}>Clear</Button>
            <span className="ui-small ui-muted">{sel.size} of {list.length} selected</span>
          </div>
          <div className="pp-decoders" role="group" aria-label="App decoders to run">
            {list.map((d) => (
              <Checkbox key={d.name} checked={sel.has(d.name)} onChange={(v) => toggle(d.name, v)}
                label={<span>{d.name} <span className="ui-small ui-muted">{d.platforms.join(' / ')}</span></span>} />
            ))}
          </div>
          {sel.size === 0 && <Note tone="warn" icon={<TriangleAlert size={15} />}>No app is selected: app databases and files are indexed (text, tables) but not decoded.</Note>}
          <div className="pp-field__hint">Files of other apps are still indexed (text, tables, metadata); only their app records are not decoded. The choice is recorded in the audit log and in the processing and exception reports (“Decoders limited to: …”).</div>
        </div>
      )}
    </OptCard>
  );
}

export default function OptionsStep({ st, update, existingLists }: { st: WizardState; update: Update; existingLists: KeywordList[] }) {
  const toast = useNotify();
  const sys = useQuery({ queryKey: ['system'], queryFn: papi.system, staleTime: 60_000 });
  const defs = useQuery({ queryKey: ['pdefaults'], queryFn: papi.defaults, staleTime: Infinity });
  const mdec = useQuery({ queryKey: ['mobile-decoders'], queryFn: papi.mobileDecoders, staleTime: Infinity });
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
  const hasMobile = st.sources.some((x) => x.kind === 'mobile' && !!x.mobile?.mobile);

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
    <div className="pp-stack">
      {hasMobile && (
        <div className="pp-stack pp-mobileopts" data-testid="mobile-options">
          <Note tone="info" icon={<Smartphone size={15} />}>
            A mobile extraction is among the sources: it is expanded with its device paths and the app decoders below turn app
            databases into chats, calls, contacts and locations. The other defaults need no change for phone data.
          </Note>
          <MobileAppsCard apps={o.mobile_apps} decoders={mdec.data?.decoders} loading={mdec.isLoading} onChange={(v) => set('mobile_apps', v)} />
        </div>
      )}
      <ScopeCard value={o.targeted_modules ?? null} onChange={(v) => set('targeted_modules', v)} perSource={st.sources.filter((x) => x.targeted?.length).length} listing={o.targeted_listing} onListing={(v) => set('targeted_listing', v)} />
      <Card padding="md" className="pp-profiles">
        <div className="pp-profiles__row">
          <span className="ui-micro ui-muted">Profile</span>
          <PillTabs aria-label="Processing profile" variant="dark" value={st.profileId} onChange={applyProfile}
            items={profiles.map((p) => ({ id: p.id, label: p.name }))} />
          <div className="pp-grow" />
          {modified && <Badge tone="warn" size="sm">Modified</Badge>}
          {modified && <Button variant="ghost" size="sm" leadingIcon={<RotateCcw size={14} />} onClick={() => applyProfile(st.profileId)}>Reset</Button>}
          <Button variant="secondary" size="sm" leadingIcon={<Save size={14} />} onClick={() => { setProfName(current && !current.builtin ? current.name : ''); setSaving(true); }}>Save as profile…</Button>
          {current && !current.builtin && <IconButton label="Delete this profile" size="sm" variant="soft" icon={<Trash2 size={15} />} onClick={deleteProfile} />}
        </div>
        <div className="pp-profiles__desc ui-small ui-muted">{current?.description}</div>
      </Card>

      <div className="pp-optgrid">
        <div className="pp-stack">
          <OptCard icon={<Archive size={17} />} title="Containers & archives" subtitle="Recursive expansion; every nested item is hashed and indexed">
            <Toggle label="Expand archives & containers" checked={o.expand_archives} onChange={(v) => set('expand_archives', v)}
              description="zip, 7z, rar, tar/gz/bz2/xz, ISO, CAB, e-mail attachments and embedded Office objects." />
            {o.expand_archives && (
              <div className="pp-sub">
                <div className="pp-inline">
                  <NumField label="Max nesting depth" value={o.max_depth} min={1} max={64} onChange={(n) => set('max_depth', Math.max(1, Math.min(64, n)))} />
                  <Button variant="ghost" size="sm" onClick={() => setShowLimits(!showLimits)} aria-expanded={showLimits}>{showLimits ? 'Hide' : 'Show'} safety limits</Button>
                </div>
                {showLimits && (
                  <div className="pp-inline">
                    <NumField label="Max members / container" value={o.max_members} min={100} step={1000} width={180} onChange={(n) => set('max_members', Math.max(100, n))} />
                    <NumField label="Max expanded / file" value={Math.round(o.max_expand_bytes / GiB)} min={1} suffix="GB" width={150} onChange={(n) => set('max_expand_bytes', Math.max(1, n) * GiB)} />
                    <NumField label="Max compression ratio" value={o.max_ratio} min={10} suffix=": 1" width={170} onChange={(n) => set('max_ratio', Math.max(10, n))} />
                  </div>
                )}
                <Field label="Passwords to try for encrypted archives & documents (one per line)" htmlFor="pp-pw"
                  hint={<>{pwCount ? `${pwCount} password${pwCount > 1 ? 's' : ''} — ` : ''}Used for this processing run only; passwords are never saved in profiles. Items that stay locked are listed as “encrypted”.</>}>
                  <TextArea id="pp-pw" mono rows={3} value={st.passwords} onChange={(e) => update('passwords', e.target.value)} placeholder={'infected\nHarbour2024!'} spellCheck={false} />
                </Field>
              </div>
            )}
            <Toggle checked={o.use_external_tools} onChange={(v) => set('use_external_tools', v)} disabled={!o.expand_archives}
              label={<span className="pp-labelrow">Use 7-Zip / external tools {sys.data ? (z7 ? <Badge tone="success" size="sm" variant="soft">7-Zip {z7.version || ''}</Badge> : <Badge tone="warn" size="sm">7-Zip not found</Badge>) : null}</span>}
              description="RAR (incl. multi-volume), CAB, ISO, WIM, ARJ, LZH… Without a tool those containers are recorded as “unsupported” with a hint." />
          </OptCard>

          <OptCard icon={<Mail size={17} />} title="E-mail" subtitle="Mail stores are opened as containers">
            {!o.expand_archives && <Note tone="warn" icon={<TriangleAlert size={15} />}>Mail stores and attachments are only opened when container expansion is on.</Note>}
            <FixedRow muted={!o.expand_archives} title="Outlook PST / OST"
              badge={sys.data ? (ar.pst ? <Badge tone="success" size="sm" variant="soft">Supported</Badge> : <Badge tone="warn" size="sm">Reader missing</Badge>) : null}
              desc="Every message, attachment and folder of the mailbox becomes an item; folder structure is kept." />
            <FixedRow muted={!o.expand_archives} title="mbox / Thunderbird / mboxrd" desc="Unix mailboxes incl. Thunderbird profiles (files without extension next to a .msf index)." />
            <FixedRow muted={!o.expand_archives} title="EML / MSG with attachments" desc="Attachments are expanded; families (e-mail + attachments) are kept together." />
            <FixedRow title="Threading & de-duplication" desc="Conversations are threaded; the same message in different formats is detected as a duplicate." />
          </OptCard>

          <OptCard icon={<Fingerprint size={17} />} title="Hashing & integrity" action={<Badge tone="success" size="sm" variant="soft">Always on</Badge>}>
            <FixedRow title="MD5, SHA-1 and SHA-256" desc="Computed for every file and every nested item." />
            <FixedRow title="Case-wide duplicate detection" desc="Exact duplicates by SHA-256 across all evidence sources." />
            <FixedRow title="Evidence manifest" desc="SHA-256 manifest over every source file (path, size, hash) for later verification." />
          </OptCard>

          <OptCard icon={<AudioLines size={17} />} title="Speech & translation" subtitle="Offline models, run after processing">
            <div className="pp-checkopt">
              <Checkbox label="Transcribe audio & video (speech-to-text)" checked={o.transcribe} onChange={(v) => set('transcribe', v)} />
              <div className="pp-field__hint">Slow (roughly real-time per CPU core). Needs the speech model downloaded first (MIRA Examine → an audio/video item → Transcript tab); without it the step is skipped. Transcripts are labelled “automatic — verify against the audio”.</div>
            </div>
            <div className="pp-checkopt">
              <Checkbox label="Translate foreign-language text to English" checked={o.translate} onChange={(v) => set('translate', v)} />
              <div className="pp-field__hint">Slow. Needs the translation engine and a language model downloaded first (MIRA Examine → an item → Translation tab); without them the step is skipped. Machine translations are labelled and kept next to the original text.</div>
            </div>
          </OptCard>

          <OptCard icon={<Smartphone size={17} />} title="Keychain secrets" subtitle="GrayKey / Elcomsoft keychain files from phone extractions">
            <div className="pp-checkopt">
              <Checkbox label="Store keychain secret values (passwords, tokens) in the case" checked={o.include_secrets} onChange={(v) => set('include_secrets', v)} />
              <div className="pp-field__hint">Off by default: each secret is stored masked, with its SHA-256 and length, so it can be matched without being readable. Turn on only when the secrets themselves are needed and the case is stored securely — anyone who can open the case can then read them. The choice is recorded in the audit log.</div>
            </div>
          </OptCard>
          <OptCard icon={<Gauge size={17} />} title="Speed" subtitle="First results fast; GPU when present">
            <SpeedOptions twoPhase={!!o.two_phase} onTwoPhase={(v) => set('two_phase', v)} />
          </OptCard>
        </div>

        <div className="pp-stack">
          <OptCard icon={<ScanText size={17} />} title="OCR" subtitle="Makes scanned pages searchable"
            action={sys.data ? (ocr?.available ? <Badge tone="success" size="sm" variant="soft">{engines[0]?.name} {engines[0]?.version}</Badge> : <Badge tone="warn" size="sm">No engine</Badge>) : null}>
            {ocr && !ocr.available && (o.ocr || o.ocr_images) && (
              <Note tone="warn" icon={<TriangleAlert size={15} />}>{ocr.hint || 'No OCR engine is installed.'} Scanned documents will be flagged “needs OCR” and their text will not be searchable.</Note>
            )}
            <Toggle label="OCR scanned PDFs & TIFF scans" checked={o.ocr} onChange={(v) => set('ocr', v)}
              description="Pages without a text layer, image-only PDFs, multipage / fax TIFFs." />
            <Toggle label="OCR pictures" checked={o.ocr_images} onChange={(v) => set('ocr_images', v)}
              description="Screenshots and photographed documents. Slower; photos without text are skipped quickly." />
            {(o.ocr || o.ocr_images) && (
              <div className="pp-sub">
                <Field label="Languages" hint="Tesseract language packs joined with +, e.g. eng+hin+urd">
                  <div className="pp-chips">
                    {(installed.length ? installed : ['eng', 'hin']).map((l) => (
                      <Chip key={l} tone="neutral" size="md" onClick={() => toggleLang(l)} selected={langs.includes(l)}>{l}</Chip>
                    ))}
                    <TextInput mono className="pp-langinput" aria-label="OCR languages" value={o.ocr_langs} onChange={(e) => set('ocr_langs', e.target.value)} />
                  </div>
                </Field>
                {missingLangs.length > 0 && <Note tone="warn" icon={<TriangleAlert size={15} />}>Not installed (will be skipped): {missingLangs.join(', ')}</Note>}
                <Field label="Engine">
                  <PillTabs aria-label="OCR engine" size="sm" value={o.ocr_engine} onChange={(v) => set('ocr_engine', v as ProcOptions['ocr_engine'])}
                    items={[
                      { id: 'auto', label: 'Automatic' },
                      { id: 'tesseract', label: 'Tesseract', disabled: !!sys.data && !engines.some((e) => e.name === 'tesseract') },
                      { id: 'rapidocr', label: 'RapidOCR', disabled: !!sys.data && !engines.some((e) => e.name === 'rapidocr') },
                    ]} />
                </Field>
                <div className="pp-inline">
                  <NumField label="Max pages / document" value={o.ocr_max_pages} min={1} width={160} onChange={(n) => set('ocr_max_pages', Math.max(1, n))} />
                  <NumField label="Timeout / page" value={o.ocr_timeout} min={5} suffix="s" width={130} onChange={(n) => set('ocr_timeout', Math.max(5, n))} />
                </div>
              </div>
            )}
          </OptCard>

          <OptCard icon={<Layers size={17} />} title="Content & storage">
            <Field label="Case storage">
              <PillTabs aria-label="Case storage" value={o.store_natives ? 'self' : 'index'} onChange={(v) => set('store_natives', v === 'self')}
                items={[{ id: 'self', label: 'Self-contained (copy natives)' }, { id: 'index', label: 'Index only' }]} />
              <div className="pp-field__hint">{o.store_natives
                ? 'Every native file is copied into the case store (hash-verified). The case keeps working when the source drive is disconnected.'
                : 'Only text, metadata and hashes are stored. Previews and exports of loose files need the source folder to stay available.'}</div>
            </Field>
            <Toggle label="Extract entities" checked={o.extract_entities} onChange={(v) => set('extract_entities', v)}
              description="E-mail addresses, phone numbers, URLs, IP addresses, IBANs, card numbers, crypto wallets, names." />
            <Toggle label="Generate thumbnails" checked={o.thumbnails} onChange={(v) => set('thumbnails', v)} description="Picture and document previews for the gallery view." />
            <FixedRow title="Full-text index & artifacts" desc="Extracted text and metadata; chats, browser history, contacts, calendars and logs are parsed into records." />
          </OptCard>

          {!hasMobile && <MobileAppsCard apps={o.mobile_apps} decoders={mdec.data?.decoders} loading={mdec.isLoading} onChange={(v) => set('mobile_apps', v)} />}

          <OptCard icon={<Cpu size={17} />} title="Performance">
            <PillTabs aria-label="Workers" value={o.workers === null ? 'auto' : 'limit'}
              onChange={(v) => set('workers', v === 'auto' ? null : Math.max(1, Math.floor(cpu / 2)))}
              items={[{ id: 'auto', label: `Automatic — all ${cpu} CPU cores` }, { id: 'limit', label: 'Limit workers' }]} />
            {o.workers !== null && (
              <div className="pp-range">
                <input type="range" aria-label="Number of workers" min={1} max={Math.max(cpu, 2) * 2} value={o.workers} onChange={(e) => set('workers', Number(e.target.value))} />
                <span className="pp-range__val ui-tnum">{o.workers}</span><span className="ui-small ui-muted">worker{o.workers > 1 ? 's' : ''}</span>
              </div>
            )}
            <div className="pp-field__hint">Each worker processes one file at a time. Fewer workers keep this computer responsive for other work.</div>
          </OptCard>
        </div>

        <OptCard className="pp-span2" icon={<ListChecks size={17} />} title="Keyword lists" subtitle="Searched during processing; hits appear in MIRA Examine → Keywords"
          action={<>
            <input ref={fileRef} type="file" accept=".txt,.csv,text/plain" multiple hidden onChange={(e) => loadFiles(e.target.files)} />
            <Button variant="secondary" size="sm" leadingIcon={<FileUp size={14} />} onClick={() => fileRef.current?.click()}>Load from .txt…</Button>
            <Button variant="primary" size="sm" leadingIcon={<Plus size={14} />} onClick={() => setLists((l) => [...l, { key: newKey(), name: `Keywords ${l.length + 1}`, terms: '' }])}>New list</Button>
          </>}>
          {existingLists.length > 0 && (
            <div className="pp-chips">
              <span className="ui-small ui-muted">Already in this case (run automatically):</span>
              {existingLists.map((l) => <Chip key={l.id} tone="neutral" size="sm">{l.name} <b className="ui-tnum">{l.terms.length}</b></Chip>)}
            </div>
          )}
          {st.keywordLists.length === 0 ? (
            <div className="ui-small ui-muted">
              No keyword lists. Paste terms into a new list or load a .txt file (one term per line). Syntax: <span className="ui-mono">cocaine</span>,{' '}
              <span className="ui-mono">"bank transfer"</span>, <span className="ui-mono">/\bIBAN\b/</span> (regex), <span className="ui-mono">case:Harbour</span> (case-sensitive).
            </div>
          ) : (
            <div className="pp-kwgrid">
              {st.keywordLists.map((l) => {
                const n = termCount(l.terms);
                const dup = listNames.has(l.name.trim().toLowerCase());
                return (
                  <Card key={l.key} variant="nested" padding="sm" className="pp-kw">
                    <div className="pp-inline">
                      <TextInput className="pp-grow" aria-label="List name" value={l.name} onChange={(e) => setLists((x) => x.map((y) => (y.key === l.key ? { ...y, name: e.target.value } : y)))} placeholder="List name" />
                      <Badge tone={n ? 'lavender' : 'neutral'} size="sm" variant="soft">{n} term{n === 1 ? '' : 's'}</Badge>
                      <IconButton label="Remove list" size="sm" variant="ghost" icon={<Trash2 size={15} />} onClick={() => setLists((x) => x.filter((y) => y.key !== l.key))} />
                    </div>
                    <TextArea mono rows={6} aria-label={`Terms of ${l.name || 'list'}`} value={l.terms} spellCheck={false} placeholder={'one term per line\n"exact phrase"\n/regex/'}
                      onChange={(e) => setLists((x) => x.map((y) => (y.key === l.key ? { ...y, terms: e.target.value } : y)))} />
                    {dup && <Note tone="warn" icon={<TriangleAlert size={14} />}>A list with this name already exists in the case — a second list will be created.</Note>}
                    {!n && <div className="ui-small ui-muted">Empty lists are ignored.</div>}
                  </Card>
                );
              })}
            </div>
          )}
        </OptCard>
      </div>

      <Dialog open={saving} onClose={() => setSaving(false)} title="Save processing profile" size="sm"
        description="Profiles are stored on this computer. Passwords and keyword lists are not part of a profile."
        footer={<><Button variant="ghost" onClick={() => setSaving(false)}>Cancel</Button><Button variant="primary" disabled={!profName.trim()} leadingIcon={<Save size={15} />} onClick={saveAs}>Save</Button></>}>
        <Field label="Profile name" htmlFor="pp-prof-name" hint={optionsSummary(o).join(' · ')}>
          <TextInput id="pp-prof-name" autoFocus value={profName} onChange={(e) => setProfName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') saveAs(); }} placeholder="e.g. Phones — full OCR" />
        </Field>
      </Dialog>
    </div>
  );
}
