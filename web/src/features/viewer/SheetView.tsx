// Spreadsheet grid: sheet tabs, column letters / row numbers, number formats, merges, widths, styles, hidden rows/cols,
// frozen panes, formula bar (cell inspector), paged rows.
import { useMemo, useState, type CSSProperties } from 'react';
import { useQuery, keepPreviousData } from '@tanstack/react-query';
import { EyeOff, FunctionSquare, Sigma } from 'lucide-react';
import { cx } from '../../ui';
import { fmtNum } from '../../lib/format';
import { ViewerBar, zoomNum, type ViewerCtx } from './ViewerBar';
import { Notices } from './DocView';
import { Pager } from './TextView';
import { viewerApi } from './api';
import type { CellStyle, SheetCell, SheetPayload } from './types';

const PAGE = 200;
const ROW_H = 20;
const HDR_W = 46;
const HDR_H = 22;
const HIDDEN_W = 6;

export function colLetter(n: number): string {
  let s = '';
  while (n > 0) { const r = (n - 1) % 26; s = String.fromCharCode(65 + r) + s; n = Math.floor((n - 1) / 26); }
  return s;
}

function cellCss(st: CellStyle | undefined, t: SheetCell[2]): CSSProperties {
  const s: CSSProperties = {};
  if (t === 'n' || t === 'd') s.textAlign = 'right';
  if (t === 'b' || t === 'e') s.textAlign = 'center';
  if (!st) return s;
  if (st.b) s.fontWeight = 700;
  if (st.i) s.fontStyle = 'italic';
  if (st.u || st.x) s.textDecoration = [st.u && 'underline', st.x && 'line-through'].filter(Boolean).join(' ');
  if (st.fc) s.color = st.fc;
  if (st.bg) s.background = st.bg;
  if (st.sz) s.fontSize = `${(st.sz / 11).toFixed(3)}em`;
  if (st.ha) s.textAlign = (st.ha === 'justify' ? 'justify' : st.ha) as CSSProperties['textAlign'];
  if (st.va) s.verticalAlign = st.va === 'center' ? 'middle' : 'top';
  if (st.w) { s.whiteSpace = 'pre-wrap'; s.overflowWrap = 'anywhere'; }
  if (st.bd) {
    const b = '1px solid #5f6670';
    if (st.bd.includes('t')) s.borderTop = b;
    if (st.bd.includes('r')) s.borderRight = b;
    if (st.bd.includes('b')) s.borderBottom = b;
    if (st.bd.includes('l')) s.borderLeft = b;
  }
  return s;
}

const TYPE_LABEL: Record<string, string> = { n: 'Number', s: 'Text', d: 'Date/time', b: 'Boolean', e: 'Error', z: 'Empty', f: 'Formula (no cached value saved in the file)' };

export function SheetView({ p0, ctx, cid }: { p0: SheetPayload; ctx: ViewerCtx; cid: string }) {
  const [sheet, setSheet] = useState(p0.sheet);
  const [offset, setOffset] = useState(0);
  const [sel, setSel] = useState<{ r: number; c: number } | null>(null);
  const first = sheet === p0.sheet && offset === 0;
  const { data, isFetching } = useQuery({
    queryKey: ['case', cid, 'item', p0.item_id, 'render', 'sheet', sheet, offset],
    queryFn: () => viewerApi.render(cid, p0.item_id, { sheet, offset, limit: PAGE }) as Promise<SheetPayload>,
    enabled: !first, placeholderData: keepPreviousData,
  });
  const p = first ? p0 : data || p0;
  const zoom = zoomNum(ctx.zoom, 1);

  const model = useMemo(() => {
    const byRow = new Map(p.data.map((r) => [r.r, r]));
    const cells = new Map<string, SheetCell>();
    for (const r of p.data) for (const c of r.c) cells.set(`${r.r}:${c[0]}`, c);
    const pageEnd = Math.min(p.rows, p.offset + p.limit);
    const anchors = new Map<string, { rs: number; cs: number }>();
    const covered = new Set<string>();
    for (const m of p.merges) {
      const r1 = Math.max(m.r1, p.offset + 1);
      const r2 = Math.min(m.r2, pageEnd);
      if (r2 < r1) continue;
      anchors.set(`${r1}:${m.c1}`, { rs: r2 - r1 + 1, cs: m.c2 - m.c1 + 1 });
      for (let r = r1; r <= r2; r++) for (let c = m.c1; c <= m.c2; c++) if (r !== r1 || c !== m.c1) covered.add(`${r}:${c}`);
    }
    const rows: number[] = [];
    for (let r = p.offset + 1; r <= pageEnd; r++) rows.push(r);
    const widths = p.col_widths.map((w, i) => (p.col_hidden[i] ? HIDDEN_W : w));
    const frozenRows = p.frozen && p.offset === 0 ? p.frozen.rows : 0;
    const frozenCols = p.frozen ? p.frozen.cols : 0;
    const top: number[] = [];
    let acc = HDR_H;
    for (let i = 0; i < frozenRows; i++) { top.push(acc); const rr = byRow.get(i + 1); acc += rr?.hidden ? HIDDEN_W : rr?.h || ROW_H; }
    const left: number[] = [];
    let la = HDR_W;
    for (let i = 0; i < frozenCols; i++) { left.push(la); la += widths[i] ?? 64; }
    return { byRow, cells, anchors, covered, rows, widths, frozenRows, frozenCols, top, left };
  }, [p]);

  const selCell = sel ? model.cells.get(`${sel.r}:${sel.c}`) : undefined;
  const styleCss = useMemo(() => p.styles, [p.styles]);
  const info = p.sheets[p.sheet];
  const totalW = HDR_W + model.widths.reduce((a, b) => a + b, 0);

  return (
    <div className="nv-col">
      <ViewerBar ctx={{ ...ctx, canFit: false }}>
        <span className="ui-small ui-muted ui-tnum nv-bar__meta" title={`${p.sheets.length} sheet(s)`}>
          {p.format.toUpperCase()} · {p.sheets.length} sheet{p.sheets.length === 1 ? '' : 's'}{info?.dims ? ` · ${info.dims}` : ''}
        </span>
      </ViewerBar>
      <Notices items={p.notes} />
      <div className="nv-fbar" aria-live="polite">
        <span className="nv-fbar__ref ui-mono">{sel ? `${colLetter(sel.c)}${sel.r}` : '—'}</span>
        <span className="nv-fbar__fx" aria-hidden>{selCell?.[5] ? <FunctionSquare size={14} /> : <Sigma size={14} />}</span>
        <span className={cx('nv-fbar__val', selCell && 'ui-mono')} title={selCell?.[5] || (selCell ? String(selCell[4] ?? selCell[1]) : '')}>
          {selCell ? (selCell[5] || String(selCell[4] ?? selCell[1])) : <span className="ui-muted">Click a cell to inspect its value and formula</span>}
        </span>
        {selCell && (
          <span className="nv-fbar__meta ui-small ui-muted">
            {TYPE_LABEL[selCell[2]]}{selCell[5] && selCell[2] !== 'f' ? ` · cached value: ${selCell[1]}` : selCell[2] !== 'f' && selCell[4] != null && String(selCell[4]) !== selCell[1] ? ` · shown as: ${selCell[1]}` : ''}
          </span>
        )}
      </div>
      <div className={cx('nv-sheet', isFetching && 'is-busy')} role="region" aria-label={`Sheet ${p.sheet_name}`} tabIndex={0}>
        <table className={cx('nv-grid', !p.gridlines && 'no-grid')} style={{ width: totalW, zoom }}>
          <colgroup>
            <col style={{ width: HDR_W }} />
            {model.widths.map((w, i) => <col key={i} style={{ width: w }} />)}
          </colgroup>
          <thead>
            <tr style={{ height: HDR_H }}>
              <th className="nv-grid__corner" />
              {model.widths.map((_, i) => (
                <th key={i} scope="col" className={cx('nv-grid__ch', p.col_hidden[i] && 'is-hidden', sel?.c === i + 1 && 'is-sel', i < model.frozenCols && 'is-frozen')}
                  style={i < model.frozenCols ? { left: model.left[i], zIndex: 4 } : undefined}
                  title={p.col_hidden[i] ? `Column ${colLetter(i + 1)} is hidden in the workbook` : undefined}>
                  {p.col_hidden[i] ? '' : colLetter(i + 1)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {model.rows.map((r) => {
              const row = model.byRow.get(r);
              const hidden = !!row?.hidden;
              const frozenR = r <= model.frozenRows;
              const h = hidden ? HIDDEN_W : row?.h || ROW_H;
              return (
                <tr key={r} className={cx(hidden && 'is-hidden', frozenR && 'is-frozen-row')} style={{ height: h }}>
                  <th scope="row" className={cx('nv-grid__rh ui-tnum', sel?.r === r && 'is-sel', hidden && 'is-hidden')}
                    style={frozenR ? { top: model.top[r - 1], zIndex: 5 } : undefined}
                    title={hidden ? `Row ${r} is hidden in the workbook` : undefined}>{hidden ? '' : r}</th>
                  {model.widths.map((_, ci) => {
                    const c = ci + 1;
                    const k = `${r}:${c}`;
                    if (model.covered.has(k)) return null;
                    const cell = model.cells.get(k);
                    const span = model.anchors.get(k);
                    const fc = ci < model.frozenCols;
                    const sticky: CSSProperties = {};
                    if (fc) { sticky.left = model.left[ci]; sticky.position = 'sticky'; sticky.zIndex = 2; }
                    if (frozenR) { sticky.top = model.top[r - 1]; sticky.position = 'sticky'; sticky.zIndex = fc ? 3 : 2; }
                    const css = cell ? { ...cellCss(styleCss[cell[3]], cell[2]), ...sticky } : sticky;
                    return (
                      <td key={c} rowSpan={span?.rs} colSpan={span?.cs} style={css}
                        className={cx(sel && sel.r === r && sel.c === c && 'is-sel', cell?.[5] && 'has-f', (hidden || p.col_hidden[ci]) && 'is-hidden', cell?.[2] === 'e' && 'is-err', cell?.[2] === 'f' && 'is-nocache')}
                        onClick={() => setSel({ r, c })}>
                        {hidden || p.col_hidden[ci] ? null : cell?.[1]}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
        {p.rows === 0 && <div className="nv-empty ui-muted">This sheet is empty.</div>}
      </div>
      <div className="nv-tabs">
        <div className="nv-tabs__list" role="tablist" aria-label="Sheets">
          {p.sheets.map((s) => (
            <button key={s.index} type="button" role="tab" aria-selected={s.index === p.sheet}
              className={cx('nv-tab', s.state !== 'visible' && 'is-hiddensheet')} onClick={() => { setSheet(s.index); setOffset(0); setSel(null); }}
              title={`${s.name}${s.dims ? ` · ${s.dims}` : ''}${s.state !== 'visible' ? ` · ${s.state} in the workbook` : ''}`}>
              {s.state !== 'visible' && <EyeOff size={11} aria-hidden />}{s.name}
            </button>
          ))}
        </div>
        <span className="nv-push" />
        <span className="ui-small ui-muted ui-tnum">{fmtNum(p.rows)} × {fmtNum(p.cols)}{p.truncated_cols ? ` (+${fmtNum(p.truncated_cols)} columns not shown)` : ''}</span>
        <Pager offset={p.offset} total={p.rows} size={PAGE} onPage={(o) => { setOffset(o); setSel(null); }} unit="rows" />
      </div>
    </div>
  );
}
