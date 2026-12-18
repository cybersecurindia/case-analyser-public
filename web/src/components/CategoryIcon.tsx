import {
  Archive, Binary, Calendar, Contact, Database, File, FileQuestion, FileSpreadsheet, FileText, Folder, Globe, History, Image,
  Inbox, IndianRupee, Lock, Mail, MessageSquare, Music, Presentation, ScrollText, Sheet, Video, Cpu, FileType, type LucideIcon,
} from 'lucide-react';
import { GROUP_OF } from '../lib/palette';
import './CategoryIcon.css';

const ICONS: Record<string, LucideIcon> = {
  Email: Mail, Chat: MessageSquare, Contacts: Contact, Calendar: Calendar,
  'Word Processing': FileText, Spreadsheet: FileSpreadsheet, Presentation: Presentation, PDF: FileType, Text: ScrollText, 'Web Page': Globe,
  Picture: Image, Video: Video, Audio: Music,
  'Web History': History, Database: Database, 'Data File': Sheet, Log: Binary, Financial: IndianRupee,
  Archive: Archive, 'Mail Store': Inbox, Folder: Folder,
  Executable: Cpu, Encrypted: Lock, Unknown: FileQuestion,
};
export const iconFor = (cat: string): LucideIcon => ICONS[cat] ?? File;

/** Design-system tone per category group (tile = *-soft fill + *-text glyph; works in both themes). */
const GROUP_TONE: Record<string, string> = {
  Communication: 'lavender', Documents: 'cyan', Media: 'orange', 'Web & Data': 'lime', Containers: 'neutral', Other: 'neutral',
};
export const categoryTone = (cat: string): string => (cat === 'Encrypted' ? 'red' : GROUP_TONE[GROUP_OF[cat] ?? 'Other'] ?? 'neutral');
export const groupTone = (group: string): string => GROUP_TONE[group] ?? 'neutral';

/**
 * Category glyph. `boxed` (default) renders the small tinted tile used in dense lists; `boxed={false}` renders the bare
 * glyph in the category tone. Props are a stable contract (also used by the Processor and Overview).
 */
export function CategoryIcon({ category, size = 14, boxed = true }: { category: string; size?: number; boxed?: boolean }) {
  const I = iconFor(category);
  const tone = categoryTone(category);
  if (!boxed) return <I size={size} className={`ax-catglyph ax-tone-${tone}`} aria-hidden />;
  return (
    <span className={`ax-caticon ax-tone-${tone}`} style={{ width: size + 10, height: size + 10 }} title={category}>
      <I size={size} aria-hidden />
    </span>
  );
}

/** Rounded icon tile (ref3 detail header / list leading visual). */
export function CategoryTile({ category, size = 'md', title }: { category: string; size?: 'sm' | 'md' | 'lg'; title?: string }) {
  const I = iconFor(category);
  const px = size === 'lg' ? 22 : size === 'md' ? 18 : 15;
  return (
    <span className={`ax-cattile ax-cattile--${size} ax-tone-${categoryTone(category)}`} title={title ?? category} aria-hidden={title ? undefined : true}>
      <I size={px} strokeWidth={1.9} aria-hidden />
    </span>
  );
}
