// Data hooks shared by the shell (sidebar) and the start screen.
import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useDesktop } from '../lib/desktop';
import { papi } from './api';
import { recentCases } from './recent';

export interface ReadinessRow {
  id: 'ocr' | '7z' | 'pst' | 'cpu';
  label: string;
  ok: boolean | undefined;
  detail: string;
  /** Short value for compact displays ("Tesseract 5.3.4"). */
  short: string;
  chips?: string[];
}

export function useReadiness(): ReadinessRow[] {
  const sys = useQuery({ queryKey: ['system'], queryFn: papi.system, staleTime: 60_000, meta: { silent: true } });
  const defs = useQuery({ queryKey: ['pdefaults'], queryFn: papi.defaults, staleTime: Infinity, meta: { silent: true } });
  return useMemo(() => {
    const ocr = sys.data?.ocr;
    const ar = (sys.data?.archives || {}) as Record<string, unknown>;
    const tools = (ar.tools || {}) as Record<string, unknown>;
    const z = tools['7z'] as { version?: string; rar_codec?: boolean } | null | undefined;
    const eng = ocr?.engines?.[0];
    const engName = eng ? `${eng.name.charAt(0).toUpperCase()}${eng.name.slice(1)} ${eng.version || ''}`.trim() : '';
    const rar = !!ar.rar;
    return [
      {
        id: 'ocr', label: 'OCR engine', ok: ocr ? ocr.available : undefined,
        short: ocr ? (ocr.available ? engName : 'Not installed') : '…',
        detail: ocr ? (ocr.available ? `${engName} · languages ${ocr.languages.join(', ')}` : (ocr.hint || 'not installed — scanned documents are flagged “needs OCR”')) : 'Checking…',
        chips: ocr?.available ? ocr.languages : undefined,
      },
      {
        id: '7z', label: '7-Zip / RAR', ok: sys.data ? !!z : undefined,
        short: sys.data ? (z ? `7-Zip ${z.version || ''}`.trim() : 'Not found') : '…',
        detail: sys.data ? (z ? `7-Zip ${z.version || '?'}${rar ? ' · RAR, CAB, ISO, WIM and more' : ''}` : 'not found — RAR, CAB, ISO… are recorded as unsupported') : 'Checking…',
      },
      {
        id: 'pst', label: 'Outlook PST / OST', ok: sys.data ? !!ar.pst : undefined,
        short: sys.data ? (ar.pst ? 'Supported' : 'Reader missing') : '…',
        detail: sys.data ? (ar.pst ? 'mailboxes are expanded into messages, attachments and folders' : 'reader not installed — mailboxes are recorded as unsupported') : 'Checking…',
      },
      {
        id: 'cpu', label: 'Processing workers', ok: defs.data ? true : undefined,
        short: defs.data ? `${defs.data.cpu_count} cores` : '…',
        detail: defs.data ? `${defs.data.cpu_count} CPU cores — one worker per core by default` : 'Checking…',
      },
    ];
  }, [sys.data, defs.data]);
}

export interface CaseRow {
  path: string; name: string; id?: string; when: string | null; items?: number; bytes?: number; recent: boolean; error?: string; examiner?: string;
}

/** Recently opened cases (desktop shell list or local list) followed by the other cases of the workspace. */
export function useCaseRows(limit = 14): { rows: CaseRow[]; loading: boolean } {
  const desk = useDesktop();
  const recent = useQuery({ queryKey: ['recent', desk.status], queryFn: recentCases, enabled: desk.status !== 'pending' });
  const cases = useQuery({ queryKey: ['cases'], queryFn: papi.listCases, meta: { silent: true } });
  const rows = useMemo(() => {
    const known = new Map((cases.data || []).filter((c) => c.path).map((c) => [c.path!, c]));
    const seen = new Set<string>();
    const out: CaseRow[] = [];
    for (const r of recent.data || []) {
      if (seen.has(r.path)) continue;
      seen.add(r.path);
      const c = known.get(r.path);
      out.push({ path: r.path, name: c?.name || r.name, id: c?.id || r.id, when: r.opened_at, items: c?.items, bytes: c?.bytes, recent: true, error: c?.error, examiner: c?.examiner ?? undefined });
    }
    for (const c of cases.data || []) {
      if (!c.path || seen.has(c.path)) continue;
      seen.add(c.path);
      out.push({ path: c.path, name: c.name, id: c.id, when: c.created_at, items: c.items, bytes: c.bytes, recent: false, error: c.error, examiner: c.examiner ?? undefined });
    }
    return out.slice(0, limit);
  }, [recent.data, cases.data, limit]);
  return { rows, loading: recent.isLoading || cases.isLoading };
}
