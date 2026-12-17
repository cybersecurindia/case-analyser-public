import { useEffect, useState } from 'react';
import { CircleCheck, FolderOpen, FolderPlus, LoaderCircle, TriangleAlert } from 'lucide-react';
import { joinPath, useDesktop } from '../../lib/desktop';
import { Button, Card } from '../../ui';
import { Field, Note, TextArea, TextInput, useDebounced } from '../bits';
import { papi, type FolderCheck } from '../api';

export interface CaseForm {
  name: string; case_number: string; examiner: string; agency: string; unit: string; description: string; location: string;
}

export const caseSlug = (s: string) => s.trim().replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 60) || 'case';

export default function CaseStep({ form, setForm, onLocationChecked }: {
  form: CaseForm; setForm: (f: CaseForm) => void; onLocationChecked: (ok: boolean | null) => void;
}) {
  const desk = useDesktop();
  const set = (k: keyof CaseForm) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setForm({ ...form, [k]: e.target.value });
  const loc = useDebounced(form.location.trim(), 350);
  const [check, setCheck] = useState<FolderCheck | null>(null);
  const [checkErr, setCheckErr] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    if (!loc) { setCheck(null); setCheckErr(null); onLocationChecked(null); return; }
    let cancelled = false;
    setChecking(true);
    papi.checkFolder(loc).then((r) => {
      if (cancelled) return;
      setCheck(r); setCheckErr(null);
      onLocationChecked(r.is_dir && r.writable);
    }).catch((e) => { if (!cancelled) { setCheck(null); setCheckErr((e as Error).message); onLocationChecked(false); } })
      .finally(() => { if (!cancelled) setChecking(false); });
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

  const locState = checkErr ? <Note tone="alert" icon={<TriangleAlert size={15} />}>{checkErr}</Note>
    : check && !check.exists ? (
      <Note tone="warn" icon={<TriangleAlert size={15} />}>
        Folder does not exist.{' '}
        <Button size="sm" variant="secondary" leadingIcon={<FolderPlus size={14} />} onClick={create} loading={creating}>Create folder</Button>
      </Note>
    )
      : check && !check.is_dir ? <Note tone="alert" icon={<TriangleAlert size={15} />}>This is a file, not a folder.</Note>
        : check && !check.writable ? <Note tone="alert" icon={<TriangleAlert size={15} />}>Folder is not writable.</Note>
          : check ? (
            <Note tone="ok" icon={<CircleCheck size={15} />}>
              Case folder: <span className="ui-mono pp-break">{joinPath(check.path, `${caseSlug(form.name || 'case')}.case`)}</span>{check.created && ' (folder created)'}
            </Note>
          )
            : <span className="ui-small ui-muted">Choose a folder on a drive with enough free space — natives are copied into the case.</span>;

  return (
    <div className="pp-stack">
      <Card title="Case" subtitle="Printed on the processing report and every examination report" padding="lg">
        <div className="pp-form">
          <Field label="Case name" required className="pp-span2" htmlFor="pp-case-name">
            <TextInput id="pp-case-name" big autoFocus value={form.name} onChange={set('name')} placeholder="e.g. Operation Silver Harbour" maxLength={200} />
          </Field>
          <Field label="Case number / reference" htmlFor="pp-case-no">
            <TextInput id="pp-case-no" value={form.case_number} onChange={set('case_number')} placeholder="e.g. CR-2024-00412" />
          </Field>
          <Field label="Examiner" htmlFor="pp-case-ex">
            <TextInput id="pp-case-ex" value={form.examiner} onChange={set('examiner')} placeholder="Name / badge number" />
          </Field>
          <Field label="Agency" htmlFor="pp-case-ag">
            <TextInput id="pp-case-ag" value={form.agency} onChange={set('agency')} placeholder="e.g. Metropolitan Police" />
          </Field>
          <Field label="Unit" htmlFor="pp-case-unit">
            <TextInput id="pp-case-unit" value={form.unit} onChange={set('unit')} placeholder="e.g. Digital Forensics Unit" />
          </Field>
          <Field label="Description" className="pp-span2" htmlFor="pp-case-desc">
            <TextArea id="pp-case-desc" rows={3} value={form.description} onChange={set('description')} placeholder="Offence, scope of the examination, authority…" />
          </Field>
        </div>
      </Card>
      <Card title="Case location" subtitle={<>A new <span className="ui-mono">.case</span> folder is created inside this folder</>} padding="lg">
        <Field label="Folder" htmlFor="pp-case-loc"
          hint={!desk.api ? 'Running in a browser: paths refer to the machine running the processing service.' : undefined}>
          <div className="pp-picker">
            <span className="pp-picker__icon" aria-hidden="true">{checking ? <LoaderCircle size={16} className="pp-spin" /> : <FolderOpen size={16} />}</span>
            <TextInput id="pp-case-loc" mono value={form.location} onChange={set('location')} placeholder={desk.api ? 'C:\\Users\\…\\Documents\\Cases' : 'Folder on the processing machine'} />
            {desk.api && <Button variant="secondary" size="sm" onClick={browse}>Browse…</Button>}
          </div>
        </Field>
        <div className="pp-locstate" aria-live="polite">{locState}</div>
      </Card>
    </div>
  );
}
