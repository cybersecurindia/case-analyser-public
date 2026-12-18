// One-click Excel export of a list screen (entities, artifacts, timeline, conversations, findings, …) with the
// screen's current filters. Dates use the case time zone (stated in every date header and on the source sheet).
import type { ReactNode } from 'react';
import { useCaseTz } from '../../lib/format';
import { exportsApi, type XlsxKind } from './api';
import { ExportJobButton } from './ExportJob';
import './exports.css';

export function XlsxButton({ cid, kind, params, label = 'Excel', title, variant = 'ghost', disabled }: {
  cid: string; kind: XlsxKind; params?: Record<string, unknown>; label?: ReactNode; title?: string; variant?: 'primary' | 'secondary' | 'ghost'; disabled?: boolean;
}) {
  const tz = useCaseTz();
  return (
    <ExportJobButton cid={cid} label={label} variant={variant} disabled={disabled}
      title={title ?? 'Export the whole list (all pages, current filters) to an Excel workbook with a source & integrity sheet'}
      start={() => exportsApi.xlsx(cid, { kind, params: Object.fromEntries(Object.entries(params || {}).filter(([, v]) => v !== undefined && v !== '' && v !== null)), timezone: tz })} />
  );
}
