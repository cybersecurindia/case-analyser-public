// Route /cases/:caseId/dashboards — pivots: a measure by up to two dimensions as chart + pivot table; click a bar /
// cell to open the items in Analyse; save dashboards per case; export PNG / Excel.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { BarChart3, Image as ImageIcon, Save, Trash2, X } from 'lucide-react';
import { Badge, Button, Card, Chip, Dialog, EmptyState, PillSelect, PillTabs, Skeleton, useMeasure } from '../../ui';
import { useCaseDetail, useCaseId } from '../../lib/hooks';
import { fmtBytes, fmtNum } from '../../lib/format';
import { analyseHref } from '../../lib/searchState';
import { heatLevel } from '../../components/charts';
import { toast } from '../../components/ui';
import { Page, PageHead, TextInput } from '../../pages/screenKit';
import { XlsxButton } from '../exports';
import { saveCaseExport } from '../exports/save';
import { dashApi, type ChartKind, type Measure, type Pivot, type PivotSpec } from './api';
import { PivotChart, svgToPng } from './PivotChart';
import './dashboards.css';

const DEFAULT: PivotSpec = { measure: 'items', rows: 'custodian', cols: null, chart: 'bar', top: 30 };
const CHARTS: { id: ChartKind; label: string }[] = [{ id: 'bar', label: 'Bar' }, { id: 'stacked', label: 'Stacked' }, { id: 'line', label: 'Line' }, { id: 'heat', label: 'Heat matrix' }];

function PivotTable({ p, onCell }: { p: Pivot; onCell: (r: string | null, c: string | null) => void }) {
  const fmt = (v: number) => (p.measure === 'bytes' ? fmtBytes(v) : fmtNum(v));
  const max = Math.max(1, ...p.values.flat());
  const twoD = !!p.col_dim;
  return (
    <div className="db-tablewrap">
      <table className="db-table">
        <thead>
          <tr>
            <th scope="col" className="db-th-row">{p.row_label ?? ''}{twoD && <span className="db-faint"> ╲ {p.col_label}</span>}</th>
            {twoD ? p.cols.map((c) => <th key={c.key} scope="col" className="db-num"><button type="button" className="db-cellbtn" onClick={() => onCell(null, c.key)} title={`Open all ${c.label} in Analyse`}>{c.label}</button></th>)
              : <th scope="col" className="db-num">{p.measure_label}</th>}
            {twoD && <th scope="col" className="db-num">Total</th>}
          </tr>
        </thead>
        <tbody>
          {p.rows.map((r, i) => (
            <tr key={r.key}>
              <th scope="row"><button type="button" className="db-cellbtn db-cellbtn--row" onClick={() => onCell(r.key, null)} title={`Open ${r.label} in Analyse`}>{r.label}</button></th>
              {p.values[i].map((v, j) => (
                <td key={j} className={`db-num ${twoD && v ? `db-heat db-heat--${heatLevel(v, max)}` : ''}`}>
                  {v ? <button type="button" className="db-cellbtn" onClick={() => onCell(r.key, twoD ? p.cols[j].key : null)}>{fmt(v)}</button> : <span className="db-faint">·</span>}
                </td>
              ))}
              {twoD && <td className="db-num db-total">{fmt(r.total)}</td>}
            </tr>
          ))}
        </tbody>
        {p.row_dim && (
          <tfoot>
            <tr><th scope="row">Total</th>{twoD ? p.cols.map((c) => <td key={c.key} className="db-num db-total">{fmt(c.total)}</td>) : <td className="db-num db-total">{fmt(p.grand_total)}</td>}{twoD && <td className="db-num db-total">{fmt(p.grand_total)}</td>}</tr>
          </tfoot>
        )}
      </table>
    </div>
  );
}

export function DashboardsPage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [sp, setSp] = useSearchParams();
  const scope = useMemo(() => { try { const s = sp.get('scope'); return s ? JSON.parse(s) as PivotSpec['scope'] : null; } catch { return null; } }, [sp]);
  const [spec, setSpecState] = useState<PivotSpec>(() => { try { const s = sp.get('spec'); return s ? { ...DEFAULT, ...JSON.parse(s) } : DEFAULT; } catch { return DEFAULT; } });
  const [savedId, setSavedId] = useState<number | null>(Number(sp.get('d')) || null);
  const setSpec = (patch: Partial<PivotSpec>) => setSpecState((s) => ({ ...s, ...patch }));
  const full: PivotSpec = { ...spec, scope: scope && (scope.q || (scope.filters && Object.keys(scope.filters).length)) ? scope : null };
  useEffect(() => { setSp((p) => { const n = new URLSearchParams(p); n.set('spec', JSON.stringify(spec)); if (savedId) n.set('d', String(savedId)); else n.delete('d'); return n; }, { replace: true }); }, [spec, savedId, setSp]);
  const opts = useQuery({ queryKey: ['case', cid, 'dash-options'], queryFn: () => dashApi.options(cid), staleTime: 60_000 });
  const saved = useQuery({ queryKey: ['case', cid, 'dashboards'], queryFn: () => dashApi.list(cid) });
  const pivot = useQuery({ queryKey: ['case', cid, 'pivot', JSON.stringify(full)], queryFn: () => dashApi.pivot(cid, full), placeholderData: (p) => p });
  const [mref, size] = useMeasure<HTMLDivElement>();
  const svgRef = useRef<SVGSVGElement>(null);
  const cs = useCaseDetail(cid).data;
  const [saveOpen, setSaveOpen] = useState(false);
  const [name, setName] = useState('');
  const current = saved.data?.items.find((d) => d.id === savedId) ?? null;

  const drill = async (row: string | null, col: string | null) => {
    try {
      const d = await dashApi.drill(cid, full, row, col);
      if (d.truncated) toast('info', 'Showing the first 2,000 items', 'Narrow the pivot to see every item of this cell.');
      nav(analyseHref(cid, { q: d.q, filters: d.filters }));
    } catch (e) { toast('error', 'Could not open the cell', (e as Error).message); }
  };
  const save = useMutation({
    mutationFn: () => (current && name === current.name ? dashApi.update(cid, current.id, { spec }) : dashApi.create(cid, name, spec)),
    onSuccess: (d) => { qc.invalidateQueries({ queryKey: ['case', cid, 'dashboards'] }); setSavedId(d.id); setSaveOpen(false); toast('success', `Dashboard “${d.name}” saved`); },
    onError: (e) => toast('error', 'Could not save', (e as Error).message),
  });
  const del = useMutation({
    mutationFn: (id: number) => dashApi.remove(cid, id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['case', cid, 'dashboards'] }); setSavedId(null); },
  });
  const png = async () => {
    if (!svgRef.current || !pivot.data) return;
    try {
      const data = await svgToPng(svgRef.current);
      const r = await dashApi.png(cid, data, current?.name ?? `${pivot.data.measure_label} by ${pivot.data.row_label ?? ''}`, full);
      await saveCaseExport(cid, cs?.path, r.file, r.sha256, r.bytes);
    } catch (e) { toast('error', 'PNG export failed', (e as Error).message); }
  };

  const dims = opts.data?.dimensions ?? [];
  const dimOpts = (none: boolean) => [...(none ? [{ value: '', label: 'None' }] : []), ...dims.map((d) => ({ value: d.key, label: d.label }))];
  const p = pivot.data;
  return (
    <Page className="db-page">
      <PageHead title="Dashboards" subtitle="Pick a measure and up to two dimensions. Click any bar or cell to open exactly those items in Analyse."
        actions={<>
          {saved.data && saved.data.items.length > 0 && (
            <PillSelect label="Saved dashboards" size="md" value={savedId ? String(savedId) : ''}
              onChange={(v) => { const d = saved.data!.items.find((x) => String(x.id) === v); if (d) { setSavedId(d.id); setSpecState({ ...DEFAULT, ...d.spec, scope: undefined }); if (d.spec.scope) setSp((pp) => { const n = new URLSearchParams(pp); n.set('scope', JSON.stringify(d.spec.scope)); return n; }); } else setSavedId(null); }}
              options={[{ value: '', label: 'Saved dashboards…' }, ...saved.data.items.map((d) => ({ value: String(d.id), label: d.name }))]} />
          )}
          {current && <Button variant="ghost" leadingIcon={<Trash2 size={15} />} onClick={() => del.mutate(current.id)} aria-label={`Delete dashboard ${current.name}`} />}
          <Button variant="secondary" leadingIcon={<Save size={15} />} onClick={() => { setName(current?.name ?? ''); setSaveOpen(true); }}>Save</Button>
          <Button variant="secondary" leadingIcon={<ImageIcon size={15} />} onClick={png} disabled={!p?.rows.length}>PNG</Button>
          <XlsxButton cid={cid} kind="pivot" variant="primary" label="Excel" params={{ spec: full }} title="The pivot table with totals and counting notes, plus a source & integrity sheet" />
        </>} />

      <Card padding="md" className="db-controls">
        <div className="db-ctl">
          <span className="ui-micro">Measure</span>
          <PillTabs aria-label="Measure" size="sm" value={spec.measure} onChange={(v) => setSpec({ measure: v as Measure })}
            items={(opts.data?.measures ?? [{ key: 'items', label: 'Items' }]).map((m) => ({ id: m.key, label: m.label }))} />
        </div>
        <div className="db-ctl">
          <span className="ui-micro">Rows</span>
          <PillSelect label="Row dimension" size="sm" value={spec.rows ?? ''} onChange={(v) => setSpec({ rows: v || null, cols: v && v === spec.cols ? null : spec.cols })} options={dimOpts(false)} />
          <span className="ui-micro">Columns</span>
          <PillSelect label="Column dimension" size="sm" value={spec.cols ?? ''} onChange={(v) => setSpec({ cols: v || null, chart: !v && (spec.chart === 'stacked' || spec.chart === 'heat') ? 'bar' : v && spec.chart === 'bar' ? 'stacked' : spec.chart })} options={dimOpts(true).filter((o) => o.value !== spec.rows)} />
          <button type="button" className="db-swap" onClick={() => spec.cols && setSpec({ rows: spec.cols, cols: spec.rows })} disabled={!spec.cols} title="Swap rows and columns">⇄</button>
        </div>
        <div className="db-ctl">
          <span className="ui-micro">Chart</span>
          <PillTabs aria-label="Chart" size="sm" value={spec.chart} onChange={(v) => setSpec({ chart: v as ChartKind })}
            items={CHARTS.filter((c) => spec.cols || (c.id !== 'stacked' && c.id !== 'heat')).map((c) => ({ id: c.id, label: c.label }))} />
          {spec.measure === 'keyword_hits' && opts.data && (
            <PillSelect label="Keyword list" size="sm" value={spec.keyword_list ? String(spec.keyword_list) : ''} onChange={(v) => setSpec({ keyword_list: v ? Number(v) : null })}
              options={[{ value: '', label: 'All keyword lists' }, ...opts.data.keyword_lists.map((l) => ({ value: String(l.id), label: l.name }))]} />
          )}
        </div>
        {full.scope && (
          <div className="db-ctl">
            <span className="ui-micro">Scope</span>
            <Chip tone="lavender" size="sm" onRemove={() => setSp((pp) => { const n = new URLSearchParams(pp); n.delete('scope'); return n; })} removeLabel="Remove scope">
              Search results{full.scope.q ? `: ${full.scope.q}` : ''}{full.scope.filters && Object.keys(full.scope.filters).length ? ` + ${Object.keys(full.scope.filters).length} filter(s)` : ''}
            </Chip>
          </div>
        )}
      </Card>

      {pivot.error ? <Card padding="lg"><EmptyState icon={<X />} title="Could not compute the pivot" description={(pivot.error as Error).message} /></Card> : !p ? <Skeleton variant="rect" height={320} /> : (
        <>
          <div className="db-stats">
            <Card padding="md" variant="dark" className="db-stat">
              <span className="ui-micro">{p.measure_label}{full.scope ? ' in scope' : ''}</span>
              <span className="db-stat__n ui-tnum">{p.measure === 'bytes' ? fmtBytes(p.grand_total) : fmtNum(p.grand_total)}</span>
            </Card>
            <Card padding="md" className="db-stat db-stat--note">
              <span className="db-faint">
                {p.row_label}{p.col_label ? ` × ${p.col_label}` : ''} · {fmtNum(p.rows.length)} rows{p.rows_omitted ? ` (top ${p.rows.length}; ${p.rows_omitted} more not shown)` : ''}{p.col_dim ? ` · ${fmtNum(p.cols.length)} columns${p.cols_omitted ? ` (+${p.cols_omitted} not shown)` : ''}` : ''}.
                {[p.row_dim, p.col_dim].some((d) => d && ['year', 'month', 'week', 'day'].includes(d)) ? ` Time buckets: ${p.time_basis}.` : ''}{p.multi_valued ? ' Items with several tags / coding values are counted under each; totals count each item once.' : ''}
                {pivot.isFetching ? ' Updating…' : ` ${p.took_ms} ms.`}
              </span>
              {p.multi_valued && <Badge size="sm" tone="info" variant="soft">multi-valued</Badge>}
            </Card>
          </div>
          <Card padding="md" className="db-chartcard" title={<span className="db-charttitle"><BarChart3 size={16} aria-hidden /> {p.measure_label} by {p.row_label}{p.col_label ? ` and ${p.col_label}` : ''}</span>}>
            <div ref={mref} className="db-chart">
              {p.rows.length ? <PivotChart ref={svgRef} pivot={p} kind={spec.chart} width={Math.floor(size.width) || 900} onCell={(r, c) => drill(r, c)} /> :
                <EmptyState icon={<BarChart3 />} title="Nothing to count" description="No items match this measure and scope." />}
            </div>
          </Card>
          {p.rows.length > 0 && <Card padding="md" title="Pivot table" subtitle="Click a value, row or column heading to open those items in Analyse."><PivotTable p={p} onCell={drill} /></Card>}
        </>
      )}

      <Dialog open={saveOpen} onClose={() => setSaveOpen(false)} size="sm" title="Save dashboard" description="Saved with this case (measure, dimensions, chart and scope). Saving is audited."
        footer={<><Button variant="ghost" onClick={() => setSaveOpen(false)}>Cancel</Button><Button variant="primary" disabled={!name.trim()} loading={save.isPending} onClick={() => save.mutate()}>{current && name === current.name ? 'Update' : 'Save'}</Button></>}>
        <TextInput value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. E-mails per month by custodian" aria-label="Dashboard name" autoFocus />
      </Dialog>
    </Page>
  );
}
