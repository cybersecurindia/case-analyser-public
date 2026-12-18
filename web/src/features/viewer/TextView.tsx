// Plain text / code / logs / JSON / XML with line numbers, paging, wrap and pretty-print toggles.
import { useMemo, useState, type ReactNode } from 'react';
import { useQuery, keepPreviousData } from '@tanstack/react-query';
import { WrapText } from 'lucide-react';
import { IconButton } from '../../ui';
import { fmtNum } from '../../lib/format';
import { Banner, ViewerBar, zoomNum, type ViewerCtx } from './ViewerBar';
import { viewerApi } from './api';
import type { LinesPayload, TextPayload } from './types';

const PAGE = 2000;

function highlight(line: string, re: RegExp | null): ReactNode {
  if (!re || !line) return line || '\u200b';
  const out: ReactNode[] = [];
  let last = 0;
  line.replace(re, (m, ...args) => {
    const i = args[args.length - 2] as number;
    if (i > last) out.push(line.slice(last, i));
    out.push(<mark key={i}>{m}</mark>);
    last = i + m.length;
    return m;
  });
  if (last < line.length) out.push(line.slice(last));
  return out.length ? out : line;
}

export function Pager({ offset, total, size, onPage, unit }: { offset: number; total: number; size: number; onPage: (o: number) => void; unit: string }) {
  if (total <= size) return null;
  const pages = Math.ceil(total / size);
  const page = Math.floor(offset / size) + 1;
  return (
    <span className="nv-pager">
      <IconButton size="sm" variant="ghost" glyph="prev" label={`Previous ${size} ${unit}`} disabled={page <= 1} onClick={() => onPage(Math.max(0, offset - size))} />
      <span className="ui-tnum">{unit === 'rows' ? 'Rows' : 'Lines'} {fmtNum(offset + 1)}–{fmtNum(Math.min(total, offset + size))} of {fmtNum(total)}</span>
      <IconButton size="sm" variant="ghost" glyph="next" label={`Next ${size} ${unit}`} disabled={page >= pages} onClick={() => onPage(offset + size)} />
    </span>
  );
}

export function LinesView({ p, onPage, q, wrap: wrap0 = false, fontScale = 1, bar }: {
  p: LinesPayload; onPage: (o: number) => void; q?: string; wrap?: boolean; fontScale?: number; bar?: ReactNode;
}) {
  const [wrap, setWrap] = useState(wrap0);
  const re = useMemo(() => {
    const t = (q || '').trim().replace(/^"|"$/g, '');
    if (t.length < 2 || /[:()]/.test(t)) return null;
    const words = t.split(/\s+/).filter((w) => w.length > 1 && !/^(AND|OR|NOT)$/.test(w)).map((w) => w.replace(/[*]/g, '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    return words.length ? new RegExp(`(${words.join('|')})`, 'gi') : null;
  }, [q]);
  const digits = String(p.offset + p.lines.length).length;
  return (
    <>
      <div className="nv-subbar">
        {bar}
        <span className="ui-small ui-muted ui-tnum">{fmtNum(p.total_lines)} lines · {p.encoding}{p.syntax ? ` · ${p.syntax.toUpperCase()}` : ''}</span>
        <span className="nv-push" />
        <Pager offset={p.offset} total={p.total_lines} size={p.limit} onPage={onPage} unit="lines" />
        <IconButton size="sm" variant="ghost" label={wrap ? 'Do not wrap long lines' : 'Wrap long lines'} icon={<WrapText size={15} />} pressed={wrap} onClick={() => setWrap(!wrap)} />
      </div>
      <div className={`nv-lines${wrap ? ' is-wrap' : ''}`} style={{ fontSize: `calc(12.5px * ${fontScale})`, ['--nv-gutter' as string]: `${digits + 1}ch` }}>
        {p.lines.map((l, i) => (
          <div key={i} className="nv-line"><span className="nv-line__n" aria-hidden>{p.offset + i + 1}</span><span className="nv-line__t">{highlight(l, re)}</span></div>
        ))}
        {p.lines.length === 0 && <div className="nv-line"><span className="nv-line__n">1</span><span className="nv-line__t ui-muted">(empty)</span></div>}
      </div>
    </>
  );
}

export function TextView({ p0, ctx, cid, q }: { p0: TextPayload; ctx: ViewerCtx; cid: string; q?: string }) {
  const [offset, setOffset] = useState(0);
  const [pretty, setPretty] = useState(false);
  const first = offset === 0 && !pretty;
  const { data } = useQuery({
    queryKey: ['case', cid, 'item', p0.item_id, 'render', 'text', offset, pretty],
    queryFn: () => viewerApi.render(cid, p0.item_id, { offset, limit: PAGE, pretty: pretty ? 1 : 0 }) as Promise<TextPayload>,
    enabled: !first, placeholderData: keepPreviousData,
  });
  const p = first ? p0 : data || p0;
  return (
    <div className="nv-col">
      <ViewerBar ctx={{ ...ctx, canFit: false }}>
        {p0.pretty_available && (
          <span className="nv-seg" role="group" aria-label="Formatting">
            <button type="button" aria-pressed={!pretty} onClick={() => { setPretty(false); setOffset(0); }}>Original</button>
            <button type="button" aria-pressed={pretty} onClick={() => { setPretty(true); setOffset(0); }}>Pretty {p0.syntax?.toUpperCase()}</button>
          </span>
        )}
      </ViewerBar>
      {p.pretty_error && <Banner tone="warn">{p.pretty_error}</Banner>}
      {pretty && !p.pretty_error && <Banner>Pretty-printed (re-indented) for reading — line numbers refer to the formatted text, not the original file.</Banner>}
      {p.truncated && <Banner tone="warn">Large file: only the first 16 MiB are shown here. Use the Hex tab for the rest.</Banner>}
      <div className="nv-scroll">
        <LinesView p={p} onPage={setOffset} q={q} fontScale={zoomNum(ctx.zoom, 1)} />
      </div>
    </div>
  );
}
