// Step 5 — the dry-run plan (POST /data-export/plan, nothing written): counts per category and status, bytes,
// free space, warnings, skipped reasons and 20 sample paths of the export.
import { useMemo } from 'react';
import { CircleCheck, RefreshCw, TriangleAlert } from 'lucide-react';
import { Badge, Button, Skeleton, SkeletonGroup } from '../../../ui';
import { fmtBytes, fmtNum } from '../../../lib/format';
import type { DxPlan } from '../api';

export const STATUS_LABEL: Record<string, string> = { export: 'Exported', manifest_only: 'Manifest only', skip: 'Skipped' };

export function ReviewStep({ plan, loading, error, onRefresh, summary }: { plan: DxPlan | undefined; loading: boolean; error: string | null; onRefresh: () => void; summary: { label: string; value: string }[] }) {
  const byCat = useMemo(() => {
    const m = new Map<string, { group: string; category: string; export: number; manifest_only: number; skip: number; bytes: number }>();
    for (const c of plan?.counts ?? []) {
      const k = `${c.group}\u0000${c.category}`;
      const r = m.get(k) ?? { group: c.group, category: c.category || 'Other', export: 0, manifest_only: 0, skip: 0, bytes: 0 };
      const st = c.status === 'manifest_only' || c.status === 'skip' ? c.status : 'export';
      r[st] += c.files;
      if (st === 'export') r.bytes += c.bytes;
      m.set(k, r);
    }
    return [...m.values()].sort((a, b) => a.group.localeCompare(b.group) || b.export - a.export);
  }, [plan]);

  return (
    <div className="dx-step" aria-busy={loading}>
      <div className="dx-row dx-row--between">
        <h2 tabIndex={-1} className="dx-step__title">Review the plan</h2>
        <Button size="sm" variant="ghost" leadingIcon={<RefreshCw size={14} />} onClick={onRefresh} loading={loading}>Recalculate</Button>
      </div>
      <dl className="dx-summary">
        {summary.map((x) => <div key={x.label}><dt>{x.label}</dt><dd title={x.value}>{x.value}</dd></div>)}
      </dl>
      {error && <p className="dx-err" role="alert"><TriangleAlert size={14} aria-hidden /> {error}</p>}
      {loading && !plan && <SkeletonGroup className="dx-skel"><Skeleton height={64} /><Skeleton height={160} /><Skeleton height={120} /></SkeletonGroup>}
      {plan && (
        <>
          <div className="dx-stats" data-testid="dx-plan-stats">
            <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtNum(plan.files)}</span><span className="dx-stat__l">files to export</span></div>
            <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtBytes(plan.bytes)}</span><span className="dx-stat__l">to write</span></div>
            <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtNum(plan.manifest_only)}</span><span className="dx-stat__l">manifest only</span></div>
            <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtNum(plan.skipped_total)}</span><span className="dx-stat__l">skipped</span></div>
            <div className={`dx-stat${plan.free_space_ok === false ? ' is-bad' : ''}`}>
              <span className="dx-stat__v ui-tnum">{plan.free_bytes != null ? fmtBytes(plan.free_bytes) : plan.free_space_ok === false ? 'Too little' : plan.free_space_ok ? 'OK' : '—'}</span>
              <span className="dx-stat__l">{plan.free_space_ok === false ? 'free space — not enough' : 'free at destination'}</span>
            </div>
          </div>
          {plan.free_space_ok === false && <p className="dx-err" role="alert"><TriangleAlert size={14} aria-hidden /> The destination does not have enough free space{plan.required_bytes != null ? ` (needs ${fmtBytes(plan.required_bytes)})` : ''}. Choose another folder or narrow the export.</p>}
          {plan.warnings.length > 0 && (
            <ul className="dx-warn" aria-label="Warnings">{plan.warnings.map((w, i) => <li key={i}><TriangleAlert size={14} aria-hidden /> {w}</li>)}</ul>
          )}
          {!plan.files && !plan.manifest_only && <p className="dx-err" role="alert"><TriangleAlert size={14} aria-hidden /> Nothing matches — go back and widen the scope, categories or filters.</p>}

          {byCat.length > 0 && (
            <div className="dx-tablewrap">
              <table className="dx-table" aria-label="Planned files per category">
                <thead><tr><th scope="col">Group</th><th scope="col">Category</th><th scope="col" className="num">Exported</th><th scope="col" className="num">Manifest only</th><th scope="col" className="num">Skipped</th><th scope="col" className="num">Size</th></tr></thead>
                <tbody>
                  {byCat.map((r) => (
                    <tr key={`${r.group}/${r.category}`}><td>{r.group || '—'}</td><td>{r.category}</td><td className="num ui-tnum">{fmtNum(r.export)}</td><td className="num ui-tnum">{r.manifest_only ? fmtNum(r.manifest_only) : '—'}</td><td className="num ui-tnum">{r.skip ? fmtNum(r.skip) : '—'}</td><td className="num ui-tnum">{fmtBytes(r.bytes)}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {plan.app_data_tables.length > 0 && (
            <div>
              <h3 className="ui-micro dx-h3">App data</h3>
              <ul className="dx-chips">{plan.app_data_tables.map((t, i) => <li key={i}><Badge size="sm" tone="lavender" variant="soft" caps={false}>{t.app}{t.table ? ` · ${t.table}` : ''} · {fmtNum(t.rows)} rows</Badge></li>)}</ul>
            </div>
          )}
          {plan.skipped.length > 0 && (
            <div>
              <h3 className="ui-micro dx-h3">Skipped or manifest only — why</h3>
              <ul className="dx-reasons">{plan.skipped.map((x) => <li key={x.reason}><span className="ui-tnum">{fmtNum(x.count)}</span> {x.reason}{x.examples?.length ? <span className="dx-faint ui-mono"> — e.g. {x.examples[0]}</span> : null}</li>)}</ul>
            </div>
          )}
          {plan.sample.length > 0 && (
            <div>
              <h3 className="ui-micro dx-h3">Sample of the export ({fmtNum(plan.sample.length)} paths)</h3>
              <ol className="dx-sample ui-mono" data-testid="dx-sample">
                {plan.sample.map((x, i) => <li key={i} title={x.original ? `from ${x.original}` : undefined}>{x.path}{x.status && x.status !== 'export' ? <span className="dx-faint"> ({STATUS_LABEL[x.status] ?? x.status})</span> : null}</li>)}
              </ol>
            </div>
          )}
          {plan.free_space_ok !== false && (plan.files > 0 || plan.manifest_only > 0) && <p className="dx-ok"><CircleCheck size={15} aria-hidden /> Ready. Nothing has been written yet.</p>}
        </>
      )}
    </div>
  );
}
