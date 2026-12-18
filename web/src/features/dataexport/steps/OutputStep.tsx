// Step 4 — where to write: a folder chosen with the desktop folder picker (or a server path typed in a browser),
// plain folder or ZIP (split, optional AES-256 password), and the export title.
import { useState } from 'react';
import { Eye, EyeOff, FolderOpen, TriangleAlert } from 'lucide-react';
import { Button, Checkbox, IconButton, PillSelect } from '../../../ui';
import { useCaseDetail } from '../../../lib/hooks';
import { useDesktop } from '../../../lib/desktop';
import { Field, TextInput } from '../../../pages/screenKit';
import { toast } from '../../../components/ui';
import { destProblem, type WizState } from '../state';

export function OutputStep({ cid, s, set, confirm, setConfirm, touched }: {
  cid: string; s: WizState; set: (p: Partial<WizState>) => void; confirm: string; setConfirm: (v: string) => void; touched: boolean;
}) {
  const { api: desk } = useDesktop();
  const cs = useCaseDetail(cid).data;
  const out = s.output;
  const setOut = (p: Partial<typeof out>) => set({ output: { ...out, ...p } });
  const [show, setShow] = useState(false);
  const prob = destProblem(out.dest, cs?.path);
  const usePwd = out.password !== null;
  const pwdProblem = outputProblem(s, confirm);
  const pick = async () => {
    try {
      const p = await desk?.pick_folder('Choose the folder to export into', out.dest || undefined);
      if (p) setOut({ dest: p });
    } catch (e) { toast('error', 'Could not open the folder picker', (e as Error).message); }
  };
  return (
    <div className="dx-step">
      <h2 tabIndex={-1} className="dx-step__title">Where should the export go?</h2>
      <div className="dx-dest">
        <Field label="Destination folder" hint={desk
          ? 'Use an empty folder on an external or evidence drive. A new sub-folder named after the export title is created inside it (“<title> (2)” if that name exists). Not inside the case or an evidence folder.'
          : 'Path on the computer running the analyser service. A new sub-folder named after the export title is created inside it (“<title> (2)” if that name exists). Not inside the case or an evidence folder.'}>
          <span className="dx-dest__row">
            <TextInput value={out.dest} onChange={(e) => setOut({ dest: e.target.value })} placeholder={desk ? 'Choose a folder…' : 'D:\\Exports  or  /mnt/exports'}
              aria-invalid={touched && !!prob} aria-describedby="dx-dest-err" className="ui-mono" spellCheck={false} data-testid="dx-dest" />
            {desk && <Button variant="secondary" leadingIcon={<FolderOpen size={15} />} onClick={pick}>Choose folder…</Button>}
          </span>
        </Field>
        {(touched || out.dest) && prob && <p className="dx-err" id="dx-dest-err" role="alert"><TriangleAlert size={14} aria-hidden /> {prob}</p>}
      </div>

      <div className="dx-grid2">
        <div className="xs-field" role="group" aria-label="Output format">
          <span className="xs-field__label" aria-hidden>Output</span>
          <PillSelect label="Output format" size="sm" value={out.kind} onChange={(v) => setOut({ kind: v as 'folder' | 'zip' })}
            options={[{ value: 'folder', label: 'Folder (files as they are)' }, { value: 'zip', label: 'ZIP archive' }]} />
        </div>
        {out.kind === 'zip' && (
          <div className="xs-field" role="group" aria-label="Split the ZIP">
            <span className="xs-field__label" aria-hidden>Split</span>
            <PillSelect label="Split the ZIP" size="sm" value={String(out.split_gb ?? 0)} onChange={(v) => setOut({ split_gb: Number(v) || null })}
              options={[{ value: '4', label: '4 GB parts (FAT32 / DVD-DL safe)' }, { value: '0', label: 'One file, no split' }]} />
            {out.split_gb ? <span className="xs-field__hint">Each part is an independent, self-contained ZIP (.part001.zip, .part002.zip …) that opens on its own.</span> : null}
          </div>
        )}
      </div>
      {out.kind === 'zip' && (
        <div className="dx-pwd">
          <Checkbox checked={usePwd} onChange={(v) => { setOut({ password: v ? '' : null }); setConfirm(''); }} label="Protect the ZIP with a password (AES-256)" />
          {usePwd && (
            <div className="dx-grid2">
              <Field label="Password" hint="At least 8 characters. It is not stored anywhere — send it to the recipient separately.">
                <span className="dx-dest__row">
                  <TextInput type={show ? 'text' : 'password'} value={out.password ?? ''} autoComplete="new-password" onChange={(e) => setOut({ password: e.target.value })} data-testid="dx-pwd" />
                  <IconButton size="sm" variant="ghost" icon={show ? <EyeOff size={15} /> : <Eye size={15} />} label={show ? 'Hide password' : 'Show password'} onClick={() => setShow((x) => !x)} />
                </span>
              </Field>
              <Field label="Repeat password">
                <TextInput type={show ? 'text' : 'password'} value={confirm} autoComplete="new-password" onChange={(e) => setConfirm(e.target.value)} aria-invalid={!!pwdProblem && !!confirm} data-testid="dx-pwd2" />
              </Field>
            </div>
          )}
          {usePwd && pwdProblem && (touched || confirm) && <p className="dx-err" role="alert"><TriangleAlert size={14} aria-hidden /> {pwdProblem}</p>}
        </div>
      )}
      <Field label="Export title" hint="Names the export folder and heads the manifest and the summary PDF.">
        <TextInput value={s.title} onChange={(e) => set({ title: e.target.value, titleEdited: true })} maxLength={120} data-testid="dx-title" />
      </Field>
    </div>
  );
}

export function outputProblem(s: WizState, confirm: string): string | null {
  if (s.output.kind === 'zip' && s.output.password !== null) {
    if ((s.output.password ?? '').length < 8) return 'The password needs at least 8 characters.';
    if (s.output.password !== confirm) return 'The two passwords differ.';
  }
  return null;
}
