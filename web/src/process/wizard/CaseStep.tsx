import { useEffect, useState } from 'react';
import { CircleCheck, FolderOpen, FolderPlus, TriangleAlert } from 'lucide-react';
import { joinPath, useDesktop } from '../../lib/desktop';
import { useDebounced } from '../bits';
import { papi, type FolderCheck } from '../api';

export interface CaseForm {
  name: string; case_number: string; examiner: string; agency: string; unit: string; description: string; location: string;
}

const slug = (s: string) => s.trim().replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 60) || 'case';

export default function CaseStep({ form, setForm, onLocationChecked }: {
  form: CaseForm; setForm: (f: CaseForm) => void; onLocationChecked: (ok: boolean | null) => void;
}) {
  const desk = useDesktop();
  const set = (k: keyof CaseForm) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setForm({ ...form, [k]: e.target.value });
  const loc = useDebounced(form.location.trim(), 350);
  const [check, setCheck] = useState<FolderCheck | null>(null);
  const [checkErr, setCheckErr] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    if (!loc) { setCheck(null); setCheckErr(null); onLocationChecked(null); return; }
    let cancelled = false;
    papi.checkFolder(loc).then((r) => {
      if (cancelled) return;
      setCheck(r); setCheckErr(null);
      onLocationChecked(r.is_dir && r.writable);
    }).catch((e) => { if (!cancelled) { setCheck(null); setCheckErr((e as Error).message); onLocationChecked(false); } });
    return () => { cancelled = true; };
  }, [loc, onLocationChecked]);

  const browse = async () => {
    if (!desk.api) return;
    const p = await desk.api.pick_folder('Choose where to create the case folder', form.location || undefined);
    if (p) setForm({ ...form, location: p });
  };
  const create = async () => {
    setCreating(true);
    try {
      const r = await papi.checkFolder(form.location.trim(), true);
      setCheck(r); setCheckErr(null); onLocationChecked(r.is_dir && r.writable);
    } catch (e) { setCheckErr((e as Error).message); } finally { setCreating(false); }
  };

  return (
    <div className="col" style={{ gap: 16 }}>
      <div className="pp-step-h">
        <h2>Case details</h2>
        <p className="muted">These details are stored in the case and printed on processing and examination reports.</p>
      </div>
      <div className="card pp-form">
        <div className="pp-grid2">
          <label className="field span2">Case name <span className="req">*</span>
            <input className="input lg" autoFocus value={form.name} onChange={set('name')} placeholder="e.g. Operation Silver Harbour" maxLength={200} />
          </label>
          <label className="field">Case number / reference
            <input className="input" value={form.case_number} onChange={set('case_number')} placeholder="e.g. CR-2024-00412" />
          </label>
          <label className="field">Examiner
            <input className="input" value={form.examiner} onChange={set('examiner')} placeholder="Name / badge number" />
          </label>
          <label className="field">Agency
            <input className="input" value={form.agency} onChange={set('agency')} placeholder="e.g. Metropolitan Police" />
          </label>
          <label className="field">Unit
            <input className="input" value={form.unit} onChange={set('unit')} placeholder="e.g. Digital Forensics Unit" />
          </label>
          <label className="field span2">Description
            <textarea className="textarea pp-plain" rows={3} value={form.description} onChange={set('description')} placeholder="Offence, scope of the examination, authority…" />
          </label>
        </div>
      </div>
      <div className="card pp-form">
        <div className="pp-sec-h" style={{ padding: 0, marginBottom: 10 }}><span className="t">Case location</span><span className="sub">a new <span className="mono">.case</span> folder is created inside this folder</span></div>
        <div className="row">
          <input className="input mono grow" value={form.location} onChange={set('location')} placeholder={desk.api ? 'C:\\Users\\…\\Documents\\Cases' : 'Folder on the processing machine'} />
          {desk.api && <button className="btn" onClick={browse}><FolderOpen size={14} /> Browse…</button>}
        </div>
        <div className="pp-locinfo">
          {checkErr ? <span className="bad"><TriangleAlert size={14} /> {checkErr}</span>
            : check && !check.exists ? <span className="warn"><TriangleAlert size={14} /> Folder does not exist.
              <button className="btn sm" onClick={create} disabled={creating}><FolderPlus size={13} /> {creating ? 'Creating…' : 'Create folder'}</button></span>
            : check && !check.is_dir ? <span className="bad"><TriangleAlert size={14} /> This is a file, not a folder.</span>
            : check && !check.writable ? <span className="bad"><TriangleAlert size={14} /> Folder is not writable.</span>
            : check ? <span className="good"><CircleCheck size={14} /> Case folder: <span className="mono">{joinPath(check.path, `${slug(form.name || 'case')}.case`)}</span>{check.created && ' (folder created)'}</span>
            : <span className="faint">Choose a folder on a drive with enough free space — natives are copied into the case.</span>}
        </div>
        {!desk.api && <div className="faint small" style={{ marginTop: 6 }}>Running in a browser: paths refer to the machine running the processing service.</div>}
      </div>
    </div>
  );
}
