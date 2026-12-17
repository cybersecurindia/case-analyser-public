// Small helpers shared by the extra feature screens (toasts, platform icons, copy/open/save, time formatting).
import { Fragment, useCallback, useContext, createContext, type ReactNode } from 'react';
import { Check, Copy, ExternalLink, Globe, Mail, MessageCircle, MessagesSquare, Phone, Send, Shield, Smartphone } from 'lucide-react';
import { IconButton, Tooltip, useToast, cx } from '../../ui';
import { toast as legacyToast } from '../../components/ui';
import { bridge } from '../../lib/desktop';
import { copyText } from '../../lib/clipboard';
import { fmtDate, fmtDay, useTzMode } from '../../lib/format';
import { useState } from 'react';

export type NotifyTone = 'success' | 'alert' | 'info' | 'warn';
export type Notify = (tone: NotifyTone, title: string, description?: string) => void;

/** Toasts through the v2 ToastProvider when the shell mounts it, else the legacy toast bus. */
export function useNotify(): Notify {
  let ui: ReturnType<typeof useToast> | null = null;
  try { ui = useToast(); } catch { ui = null; }
  return useCallback<Notify>((tone, title, description) => {
    if (ui) { ui.show({ tone, title, description }); return; }
    legacyToast(tone === 'alert' ? 'error' : tone === 'success' ? 'success' : 'info', title, description);
  }, [ui]);
}

// ----------------------------------------------------------------------------------- time / text formatting
/** Subscribe to the UTC/local display setting so labels re-render when it changes. */
export function useTz() { return useTzMode(); }

const pad = (n: number) => String(n).padStart(2, '0');
function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return isNaN(d.getTime()) ? null : d;
}
function isLocal(): boolean { try { return localStorage.getItem('ca.tz') === 'local'; } catch { return false; } }

/** "14:05" (or with seconds) in the display zone. */
export function fmtTime(iso: string | null | undefined, seconds = false): string {
  const d = parse(iso);
  if (!d) return '—';
  const [h, m, s] = isLocal() ? [d.getHours(), d.getMinutes(), d.getSeconds()] : [d.getUTCHours(), d.getUTCMinutes(), d.getUTCSeconds()];
  return `${pad(h)}:${pad(m)}${seconds ? `:${pad(s)}` : ''}`;
}
const WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MO = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
/** "Tue 21 May 2024" in the display zone. */
export function fmtDayLong(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return 'Undated';
  const loc = isLocal();
  const wd = loc ? d.getDay() : d.getUTCDay();
  const day = loc ? d.getDate() : d.getUTCDate();
  const mo = loc ? d.getMonth() : d.getUTCMonth();
  const y = loc ? d.getFullYear() : d.getUTCFullYear();
  return `${WD[wd]} ${day} ${MO[mo]} ${y}`;
}
/** "21 May 2024" */
export function fmtDayShort(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return '—';
  const loc = isLocal();
  return `${loc ? d.getDate() : d.getUTCDate()} ${MO[loc ? d.getMonth() : d.getUTCMonth()]} ${loc ? d.getFullYear() : d.getUTCFullYear()}`;
}
/** Day key (yyyy-mm-dd) in the display zone, for grouping. */
export const dayKey = (iso: string | null | undefined) => (iso ? fmtDay(iso) : 'undated');
export function fmtRange(a: string | null | undefined, b: string | null | undefined): string {
  if (!a && !b) return 'Undated';
  if (!a || !b || fmtDay(a) === fmtDay(b)) return fmtDayShort(a || b);
  return `${fmtDayShort(a)} – ${fmtDayShort(b)}`;
}
export { fmtDate };
export const tzSuffix = () => (isLocal() ? 'local time' : 'UTC');

export function escapeRe(s: string) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }

/** Wrap case-insensitive occurrences of the query words in <mark>. */
export function Highlight({ text, q }: { text: string; q?: string }) {
  const words = (q || '').trim().split(/\s+/).map((w) => w.replace(/^"|"$/g, '')).filter((w) => w.length > 1);
  if (!words.length || !text) return <>{text}</>;
  const re = new RegExp(`(${words.map(escapeRe).join('|')})`, 'gi');
  const parts = text.split(re);
  return (
    <>
      {parts.map((p, i) => (i % 2 === 1 ? <mark key={i} className="ui-mark">{p}</mark> : <Fragment key={i}>{p}</Fragment>))}
    </>
  );
}

// ------------------------------------------------------------------------------------------ platform icons
type PlatformTone = 'lime' | 'cyan' | 'lavender' | 'orange' | 'neutral';
export function platformInfo(p: string | null | undefined): { label: string; tone: PlatformTone; Icon: typeof MessageCircle } {
  const s = (p || '').toLowerCase();
  if (s.includes('whatsapp')) return { label: 'WhatsApp', tone: 'lime', Icon: MessageCircle };
  if (s.includes('telegram')) return { label: 'Telegram', tone: 'cyan', Icon: Send };
  if (s.includes('signal')) return { label: 'Signal', tone: 'lavender', Icon: Shield };
  if (s.includes('sms') || s.includes('mms') || s.includes('imessage') || s.includes('message')) return { label: p || 'SMS', tone: 'orange', Icon: Smartphone };
  if (s.includes('call')) return { label: p || 'Calls', tone: 'orange', Icon: Phone };
  if (s.includes('mail')) return { label: p || 'E-mail', tone: 'neutral', Icon: Mail };
  if (s.includes('web') || s.includes('messenger') || s.includes('skype') || s.includes('teams')) return { label: p || 'Chat', tone: 'neutral', Icon: Globe };
  return { label: p || 'Chat', tone: 'neutral', Icon: MessagesSquare };
}

export function PlatformIcon({ platform, size = 40 }: { platform: string | null | undefined; size?: number }) {
  const { label, tone, Icon } = platformInfo(platform);
  return (
    <span className={cx('xa-platform', `xa-tone-${tone}`)} style={{ width: size, height: size }} title={label} aria-label={label} role="img">
      <Icon size={Math.round(size * 0.45)} strokeWidth={1.9} aria-hidden="true" />
    </span>
  );
}

// ------------------------------------------------------------------------------------- copy / open / save
export function CopyButton({ value, label = 'Copy', size = 'sm' }: { value: string; label?: string; size?: 'sm' | 'md' }) {
  const [done, setDone] = useState(false);
  const notify = useNotify();
  return (
    <IconButton
      label={label}
      size={size}
      variant="ghost"
      icon={done ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
      onClick={async (e) => {
        e.stopPropagation();
        if (await copyText(value)) { setDone(true); window.setTimeout(() => setDone(false), 1200); }
        else notify('alert', 'Copy failed');
      }}
    />
  );
}

/** http(s) link → system browser via the desktop bridge (open_external) when available, else a new tab. */
export async function openExternal(url: string): Promise<void> {
  const b = bridge();
  if (b?.open_external) {
    try { if (await b.open_external(url)) return; } catch { /* fall back */ }
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

export function ExternalLinkButton({ href, children, className }: { href: string; children: ReactNode; className?: string }) {
  return (
    <a
      className={cx('xa-extlink', className)}
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e) => { e.preventDefault(); e.stopPropagation(); void openExternal(href); }}
    >
      {children}
      <ExternalLink size={12} aria-hidden="true" />
    </a>
  );
}

function triggerDownload(url: string, name?: string) {
  const a = document.createElement('a');
  a.href = url;
  if (name) a.download = name;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/**
 * Save a server-generated file (an `/api/...` URL): native Save dialog + bridge copy_file on the desktop,
 * a normal download in a browser. Returns the destination path (desktop) or null.
 */
export async function saveApiFile(url: string, defaultName: string, filter: string, notify: Notify): Promise<string | null> {
  const b = bridge();
  if (!b) { triggerDownload(url, defaultName); return null; }
  try {
    const dst = await b.save_file(defaultName, filter);
    if (!dst) return null;
    const ok = await b.copy_file(url, dst);
    if (!ok) throw new Error('The file could not be written.');
    notify('success', 'Saved', dst);
    return dst;
  } catch (e) {
    notify('alert', 'Save failed', (e as Error)?.message || String(e));
    return null;
  }
}

export function stampedName(base: string, ext: string, caseName?: string) {
  const d = new Date();
  const stamp = `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}`;
  return `${(caseName || 'case').replace(/[^\w.-]+/g, '_')}_${base}_${stamp}.${ext}`;
}

// --------------------------------------------------------------------------------------------- page frame
export function PageHeader({ title, subtitle, actions, eyebrow }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; eyebrow?: ReactNode }) {
  return (
    <header className="xa-pagehead">
      <div className="xa-pagehead__titles">
        {eyebrow != null && <div className="ui-micro ui-muted">{eyebrow}</div>}
        <h1 className="xa-pagehead__title">{title}</h1>
        {subtitle != null && <div className="xa-pagehead__sub">{subtitle}</div>}
      </div>
      {actions != null && <div className="xa-pagehead__actions">{actions}</div>}
    </header>
  );
}

/** Mono value with a copy button (hashes, coordinates, locators). */
export function MonoValue({ value, label, display }: { value: string; label?: string; display?: ReactNode }) {
  return (
    <span className="xa-mono-value">
      <span className="ui-mono">{display ?? value}</span>
      <CopyButton value={value} label={label ?? `Copy ${value}`} />
    </span>
  );
}

/** Tooltip wrapper that also works on non-focusable content (wraps it in a focusable span). */
export function Hint({ content, children }: { content: ReactNode; children: ReactNode }) {
  return (
    <Tooltip content={content}>
      <span tabIndex={0} className="xa-hint">{children}</span>
    </Tooltip>
  );
}

// ------------------------------------------------------------------------------------------- case context
/** Optional case name provider (pages read it from the case detail query when present). */
export const CaseNameCtx = createContext<string | undefined>(undefined);
export const useCaseName = () => useContext(CaseNameCtx);
