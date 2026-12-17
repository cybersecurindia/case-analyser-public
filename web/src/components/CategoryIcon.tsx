import {
  Archive, Binary, Calendar, Contact, Database, File, FileQuestion, FileSpreadsheet, FileText, Folder, Globe, History, Image,
  Inbox, Lock, Mail, MessageSquare, Music, Presentation, ScrollText, Sheet, Video, Cpu, FileType, type LucideIcon,
} from 'lucide-react';
import { categoryColor } from '../lib/palette';

const ICONS: Record<string, LucideIcon> = {
  Email: Mail, Chat: MessageSquare, Contacts: Contact, Calendar: Calendar,
  'Word Processing': FileText, Spreadsheet: FileSpreadsheet, Presentation: Presentation, PDF: FileType, Text: ScrollText, 'Web Page': Globe,
  Picture: Image, Video: Video, Audio: Music,
  'Web History': History, Database: Database, 'Data File': Sheet, Log: Binary,
  Archive: Archive, 'Mail Store': Inbox, Folder: Folder,
  Executable: Cpu, Encrypted: Lock, Unknown: FileQuestion,
};
export const iconFor = (cat: string): LucideIcon => ICONS[cat] ?? File;

export function CategoryIcon({ category, size = 14, boxed = true }: { category: string; size?: number; boxed?: boolean }) {
  const I = iconFor(category);
  const color = categoryColor(category);
  if (!boxed) return <I size={size} color={color} aria-hidden />;
  return (
    <span className="caticon" style={{ background: `color-mix(in srgb, ${color} 16%, transparent)`, color }} title={category}>
      <I size={size} aria-hidden />
    </span>
  );
}
