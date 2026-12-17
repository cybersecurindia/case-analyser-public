// Desktop-style menus: in-window menu bar, right-click context menus with submenus, keyboard accelerators.
import {
  createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode,
} from 'react';
import { Check, ChevronRight } from 'lucide-react';
import { toCss, viewportCss } from '../lib/zoom';

export interface MenuItem {
  id?: string;
  label?: ReactNode;
  icon?: ReactNode;
  shortcut?: string;        // display + accelerator, e.g. "Ctrl+O", "F5", "Ctrl+Plus"
  onClick?: () => void;
  disabled?: boolean;
  checked?: boolean;
  danger?: boolean;
  hint?: string;
  submenu?: MenuItem[] | (() => MenuItem[]);
  separator?: boolean;
  accelOnly?: boolean;      // registered as accelerator but not shown
}

export const SEP: MenuItem = { separator: true };

const resolve = (s: MenuItem['submenu']): MenuItem[] => (typeof s === 'function' ? s() : s || []);
const selectable = (it: MenuItem) => !it.separator && !it.disabled && !it.accelOnly;
export const shortcutLabel = (s?: string) => (s ? s.split('|')[0].replace('Plus', '+').replace('Minus', '−').replace('Left', '←').replace('Right', '→') : '');

// ------------------------------------------------------------------ menu list (dropdown / context / submenu)
interface ListProps {
  items: MenuItem[];
  x: number; y: number;                 // CSS px (already divided by zoom)
  flipX?: number;                       // alternative x when overflowing to the right (submenus)
  onDone: () => void;                   // close the whole menu tree
  onBack?: () => void;                  // ArrowLeft / Escape in a submenu
  onKeyLeft?: () => void;               // menubar: switch menus
  onKeyRight?: () => void;
  focus?: boolean;
  label?: string;
}

function MenuList({ items, x, y, flipX, onDone, onBack, onKeyLeft, onKeyRight, focus = true, label }: ListProps) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ x, y, ready: false });
  const [active, setActive] = useState(-1);
  const [sub, setSub] = useState<{ i: number; x: number; y: number; flip: number; focus: boolean } | null>(null);
  const timer = useRef<number>();
  const visible = items.filter((it) => !it.accelOnly);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const w = toCss(r.width), h = toCss(r.height);
    const vp = viewportCss();
    let nx = x, ny = y;
    if (nx + w > vp.w - 4) nx = flipX !== undefined ? flipX - w : vp.w - w - 4;
    if (ny + h > vp.h - 4) ny = vp.h - h - 4;
    setPos({ x: Math.max(4, nx), y: Math.max(4, ny), ready: true });
  }, [x, y, flipX]);
  useEffect(() => { if (focus && pos.ready) ref.current?.focus({ preventScroll: true }); }, [focus, pos.ready]);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const openSub = (i: number, kbd: boolean) => {
    const el = ref.current?.querySelectorAll<HTMLElement>('[data-mi]')[i];
    if (!el) return;
    const r = el.getBoundingClientRect();
    setSub({ i, x: toCss(r.right) - 3, y: toCss(r.top) - 5, flip: toCss(r.left) + 3, focus: kbd });
  };
  const activate = (i: number, kbd = false) => {
    const it = visible[i];
    if (!it || !selectable(it)) return;
    if (it.submenu) { openSub(i, kbd); return; }
    onDone();
    it.onClick?.();
  };
  const move = (d: 1 | -1) => {
    if (!visible.length) return;
    let i = active;
    for (let n = 0; n < visible.length; n++) {
      i = (i + d + visible.length) % visible.length;
      if (selectable(visible[i])) { setActive(i); return; }
    }
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (sub?.focus) return; // the focused submenu handles its own keys
    const k = e.key;
    if (k === 'ArrowDown') move(1);
    else if (k === 'ArrowUp') move(-1);
    else if (k === 'ArrowRight') { if (active >= 0 && visible[active]?.submenu && selectable(visible[active])) openSub(active, true); else onKeyRight?.(); }
    else if (k === 'ArrowLeft') { if (onBack) onBack(); else onKeyLeft?.(); }
    else if (k === 'Enter' || k === ' ') { if (active >= 0) activate(active, true); }
    else if (k === 'Escape') { if (onBack) onBack(); else onDone(); }
    else if (k === 'Tab') { /* keep focus inside */ }
    else return;
    e.preventDefault();
    e.stopPropagation();
  };

  return (
    <div ref={ref} className="cm" role="menu" aria-label={label} tabIndex={-1} onKeyDown={onKey}
      style={{ left: pos.x, top: pos.y, visibility: pos.ready ? 'visible' : 'hidden' }}
      onMouseDown={(e) => e.preventDefault()} onContextMenu={(e) => e.preventDefault()}>
      {visible.map((it, i) => it.separator ? <div key={`s${i}`} className="cm-sep" role="separator" /> : (
        <div key={it.id ?? i} data-mi role="menuitem" aria-disabled={it.disabled || undefined} title={it.hint}
          className={`cm-item ${active === i ? 'active' : ''} ${it.disabled ? 'disabled' : ''} ${it.danger ? 'danger' : ''}`}
          onMouseEnter={() => {
            setActive(i);
            window.clearTimeout(timer.current);
            if (it.submenu && !it.disabled) timer.current = window.setTimeout(() => openSub(i, false), 120);
            else if (sub) timer.current = window.setTimeout(() => setSub(null), 200);
          }}
          onClick={(e) => { e.stopPropagation(); activate(i); }}>
          <span className="cm-ic">{it.checked ? <Check size={13} /> : it.icon}</span>
          <span className="cm-lb">{it.label}</span>
          <span className="cm-sc">{shortcutLabel(it.shortcut)}</span>
          <span className="cm-ar">{it.submenu ? <ChevronRight size={13} /> : null}</span>
        </div>
      ))}
      {sub && visible[sub.i]?.submenu && (
        <MenuList items={resolve(visible[sub.i].submenu)} x={sub.x} y={sub.y} flipX={sub.flip} focus={sub.focus} onDone={onDone}
          onBack={() => { setSub(null); ref.current?.focus({ preventScroll: true }); }} />
      )}
    </div>
  );
}

const inMenu = (t: EventTarget | null) => !!(t as HTMLElement | null)?.closest?.('.cm, .menubar');

// ------------------------------------------------------------------ context menus
interface CtxState { x: number; y: number; items: MenuItem[] }
const Ctx = createContext<(e: { clientX: number; clientY: number; preventDefault?: () => void; stopPropagation?: () => void }, items: MenuItem[]) => void>(() => {});
export const useContextMenu = () => useContext(Ctx);

export function ContextMenuProvider({ children }: { children: ReactNode }) {
  const [st, setSt] = useState<CtxState | null>(null);
  const close = useCallback(() => setSt(null), []);
  const open = useCallback((e: { clientX: number; clientY: number; preventDefault?: () => void; stopPropagation?: () => void }, items: MenuItem[]) => {
    e.preventDefault?.();
    e.stopPropagation?.();
    if (!items.some((i) => !i.separator && !i.accelOnly)) return;
    setSt({ x: toCss(e.clientX), y: toCss(e.clientY), items });
  }, []);
  useEffect(() => {
    if (!st) return;
    const down = (e: MouseEvent) => { if (!inMenu(e.target)) close(); };
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    window.addEventListener('mousedown', down, true);
    window.addEventListener('keydown', key);
    window.addEventListener('blur', close);
    window.addEventListener('resize', close);
    window.addEventListener('wheel', close, { passive: true });
    return () => {
      window.removeEventListener('mousedown', down, true);
      window.removeEventListener('keydown', key);
      window.removeEventListener('blur', close);
      window.removeEventListener('resize', close);
      window.removeEventListener('wheel', close);
    };
  }, [st, close]);
  return (
    <Ctx.Provider value={open}>
      {children}
      {st && <MenuList items={st.items} x={st.x} y={st.y} onDone={close} label="Context menu" />}
    </Ctx.Provider>
  );
}

// ------------------------------------------------------------------ menu bar
export interface TopMenu { label: string; items: MenuItem[] | (() => MenuItem[]) }

export function MenuBar({ menus, right, className = '' }: { menus: TopMenu[]; right?: ReactNode; className?: string }) {
  const [open, setOpen] = useState<number | null>(null);
  const [kbd, setKbd] = useState(false);
  const btns = useRef<(HTMLButtonElement | null)[]>([]);
  const close = useCallback(() => { setOpen(null); setKbd(false); }, []);

  useEffect(() => {
    if (open === null) return;
    const down = (e: MouseEvent) => { if (!inMenu(e.target)) close(); };
    window.addEventListener('mousedown', down, true);
    window.addEventListener('blur', close);
    window.addEventListener('resize', close);
    return () => { window.removeEventListener('mousedown', down, true); window.removeEventListener('blur', close); window.removeEventListener('resize', close); };
  }, [open, close]);

  // Windows conventions: tap Alt to focus the menu bar, Alt+<first letter> opens that menu.
  useEffect(() => {
    let altAlone = false;
    const down = (e: KeyboardEvent) => {
      if (e.key === 'Alt') { altAlone = true; return; }
      altAlone = false;
      if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && /^[a-z]$/i.test(e.key)) {
        const i = menus.findIndex((m) => m.label[0].toLowerCase() === e.key.toLowerCase());
        if (i >= 0) { e.preventDefault(); setKbd(true); setOpen(i); }
      }
    };
    const up = (e: KeyboardEvent) => {
      if (e.key === 'Alt' && altAlone) {
        e.preventDefault();
        setOpen((o) => (o === null ? 0 : null));
        setKbd(true);
      }
      altAlone = false;
    };
    const mouse = () => { altAlone = false; };
    window.addEventListener('keydown', down);
    window.addEventListener('keyup', up);
    window.addEventListener('mousedown', mouse);
    return () => { window.removeEventListener('keydown', down); window.removeEventListener('keyup', up); window.removeEventListener('mousedown', mouse); };
  }, [menus]);

  const anchor = (i: number) => {
    const r = btns.current[i]?.getBoundingClientRect();
    return r ? { x: toCss(r.left), y: toCss(r.bottom) + 1 } : { x: 0, y: 0 };
  };
  const cur = open !== null ? menus[open] : null;
  const a = open !== null ? anchor(open) : null;
  return (
    <div className={`menubar ${kbd ? 'kbd' : ''} ${className}`} role="menubar" onContextMenu={(e) => e.preventDefault()}>
      {menus.map((m, i) => (
        <button key={m.label} ref={(el) => { btns.current[i] = el; }} role="menuitem" aria-haspopup="menu" aria-expanded={open === i}
          className={`mb-item ${open === i ? 'open' : ''}`}
          onMouseDown={(e) => { e.preventDefault(); setKbd(false); setOpen(open === i ? null : i); }}
          onMouseEnter={() => { if (open !== null && open !== i) setOpen(i); }}>
          <span className="mn">{m.label[0]}</span>{m.label.slice(1)}
        </button>
      ))}
      <div className="mb-spacer" style={{ flex: 1 }} />
      {right}
      {cur && a && (
        <MenuList key={open} items={resolve(cur.items)} x={a.x} y={a.y} onDone={close} focus label={cur.label}
          onKeyLeft={() => setOpen((o) => ((o ?? 0) - 1 + menus.length) % menus.length)}
          onKeyRight={() => setOpen((o) => ((o ?? 0) + 1) % menus.length)} />
      )}
    </div>
  );
}

// ------------------------------------------------------------------ accelerators
export function normaliseKey(e: KeyboardEvent): string {
  let k = e.key;
  // Digits by physical key so Ctrl+Shift+1 is "Ctrl+Shift+1" on every keyboard layout (e.key would be "!", "&"…).
  const digit = /^(?:Digit|Numpad)(\d)$/.exec(e.code || '');
  if (digit && (e.ctrlKey || e.metaKey || e.altKey)) k = digit[1];
  else if (k === '+' || k === '=') k = 'Plus';
  else if (k === '-' || k === '_') k = 'Minus';
  else if (k === 'ArrowLeft') k = 'Left';
  else if (k === 'ArrowRight') k = 'Right';
  else if (k === 'ArrowUp') k = 'Up';
  else if (k === 'ArrowDown') k = 'Down';
  else if (k.length === 1) k = k.toUpperCase();
  const parts: string[] = [];
  if (e.ctrlKey || e.metaKey) parts.push('Ctrl');
  if (e.altKey) parts.push('Alt');
  if (e.shiftKey && k !== 'Plus' && !/^[^A-Za-z0-9]$/.test(k)) parts.push('Shift');
  parts.push(k);
  return parts.join('+');
}

function flatten(items: MenuItem[], out: MenuItem[] = []): MenuItem[] {
  for (const it of items) {
    if (it.shortcut && it.onClick) out.push(it);
    if (Array.isArray(it.submenu)) flatten(it.submenu, out);
  }
  return out;
}

/** Register menu shortcuts (and extra accelerators) as global key handlers. Always uses the latest handlers. */
export function useAccelerators(menus: TopMenu[], extra: MenuItem[] = []) {
  const ref = useRef<Map<string, MenuItem>>(new Map());
  const m = new Map<string, MenuItem>();
  for (const it of [...extra, ...menus.flatMap((x) => flatten(typeof x.items === 'function' ? [] : x.items))]) {
    for (const s of (it.shortcut || '').split('|')) if (s && !m.has(s)) m.set(s, it);
  }
  ref.current = m;
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;
      const key = normaliseKey(e);
      const it = ref.current.get(key);
      if (!it) return;
      const t = e.target as HTMLElement;
      const editing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable;
      const plain = !e.ctrlKey && !e.metaKey && !e.altKey && !/^F\d+$/.test(key);
      if (editing && plain) return;
      if (editing && ['Ctrl+A', 'Ctrl+C', 'Ctrl+V', 'Ctrl+X', 'Ctrl+Z', 'Ctrl+Y', 'Alt+Left', 'Alt+Right'].includes(key)) return;
      if ((t.closest?.('.cm') || t.closest?.('.modal')) && !e.ctrlKey && !/^F\d+$/.test(key)) return;
      e.preventDefault();
      if (!it.disabled) it.onClick?.();
    };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  }, []);
}
