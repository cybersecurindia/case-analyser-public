// Step 2 — how the export is laid out: four cards, each with a small picture of the resulting folder layout.
import { useRef } from 'react';
import { FolderTree, LayoutGrid, Puzzle, Trash2 } from 'lucide-react';
import { rovingKeyDown } from '../../../ui';
import type { DxMode } from '../api';
import type { WizState } from '../state';

interface ModeDef { id: DxMode; icon: JSX.Element; label: string; desc: string; tree: string[] }

/** Folder pictures follow the contract layout (dataexport-contract.md); "▸" = folder, "·" = file. */
export const MODES: ModeDef[] = [
  { id: 'tree', icon: <FolderTree size={18} />, label: 'Everything, as it was on the device',
    desc: 'Original file & folder structure per evidence and partition. Deleted, recovered and carved files go into marked folders next to the live ones.',
    tree: ['▸ Laptop-HDD (E01)', '  ▸ Partition 2 (NTFS)', '    ▸ Users/ravi/Documents', '      · invoice_0425.pdf', '    ▸ [Deleted]', '    ▸ [Carved files]', '  ▸ archive.zip [expanded]', '· manifest.csv / .xlsx / .json'] },
  { id: 'category', icon: <LayoutGrid size={18} />, label: 'By category',
    desc: 'Pictures, Documents, Videos, E-mail… in one folder per category. App data (chats, calls, contacts) as CSV / Excel / HTML per app and conversation.',
    tree: ['▸ Pictures', '  ▸ JPEG', '    · IMG_2041.jpg', '    · IMG_2041 (2).jpg', '▸ Documents', '  ▸ PDF', '▸ Chats', '  ▸ WhatsApp', '    · chat_+9198….html / .csv / .xlsx', '▸ Calls  ▸ Contacts', '· manifest.csv / .xlsx / .json'] },
  { id: 'deleted', icon: <Trash2 size={18} />, label: 'Deleted data, by category',
    desc: 'Deleted and recovered files only, by category, plus deleted database records (chats, calls…) per app. Overwritten files are listed in the manifest only.',
    tree: ['▸ Deleted', '  ▸ Pictures', '    ▸ JPEG', '      · holiday.jpg', '  ▸ Documents', '  ▸ Database records', '    ▸ WhatsApp', '      · messages.csv / .xlsx', '· manifest.csv / .xlsx / .json'] },
  { id: 'carved', icon: <Puzzle size={18} />, label: 'Carved data, by category',
    desc: 'Files carved from unallocated space and slack, named by their location on the disk. Partial files can be kept apart.',
    tree: ['▸ Carved', '  ▸ Media', '    ▸ Picture', '      ▸ JPEG', '        · Carved_20480.jpg', '        · Carved_20480_512.jpg', '  ▸ [File slack]', '  ▸ [Partial]', '· manifest.csv / .xlsx / .json'] },
];

export function ModeStep({ s, set }: { s: WizState; set: (p: Partial<WizState>) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  return (
    <div className="dx-step">
      <h2 tabIndex={-1} className="dx-step__title" id="dx-mode-h">How should the export be organised?</h2>
      <div className="dx-modes" role="radiogroup" aria-labelledby="dx-mode-h" ref={ref} onKeyDown={(e) => { if (rovingKeyDown(e, ref.current, '[role="radio"]', 'both')) (document.activeElement as HTMLElement | null)?.click(); }}>
        {MODES.map((m) => (
          <button key={m.id} type="button" role="radio" aria-checked={s.mode === m.id} tabIndex={s.mode === m.id ? 0 : -1}
            className={`dx-mode${s.mode === m.id ? ' is-on' : ''}`} data-mode={m.id} onClick={() => set({ mode: m.id })}
            aria-describedby={`dx-mode-desc-${m.id}`}>
            <span className="dx-mode__head"><span className="dx-choice__icon" aria-hidden>{m.icon}</span>{m.label}</span>
            <span className="dx-mode__desc" id={`dx-mode-desc-${m.id}`}>{m.desc}</span>
            <span className="dx-mode__tree ui-mono" aria-hidden>
              {m.tree.map((l, i) => <span key={i} className={l.trim().startsWith('▸') ? 'is-dir' : 'is-file'}>{l}</span>)}
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}
