import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FileText, Plus, Tags as TagsIcon, Trash2, ArrowRight, FileOutput } from 'lucide-react';
import { api } from '../api/client';
import { fmtNum } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { TAG_COLORS } from '../lib/palette';
import ExportButton from '../components/ExportButton';
import { Empty, SkeletonRows } from '../components/ui';
import { SEP, useContextMenu } from '../components/Menu';
import { useDesktop } from '../lib/desktop';
import { reportFileName, saveReport } from '../lib/files';
import { useWorkbench } from '../examine/workbench';

export default function Tags() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const ctx = useContextMenu();
  const wb = useWorkbench();
  const { api: desk } = useDesktop();
  const { data: tags, isLoading } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const [name, setName] = useState('');
  const [color, setColor] = useState(TAG_COLORS[0]);
  const [title, setTitle] = useState('');
  const refresh = () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && ['tags', 'search', 'item', 'overview'].includes(String(q.queryKey[2])) });
  const create = useMutation({ mutationFn: () => api.createTag(cid, { name: name.trim(), color }), onSuccess: () => { setName(''); refresh(); } });
  const del = useMutation({ mutationFn: (id: number) => api.deleteTag(cid, id), onSuccess: refresh });
  const report = useMutation({
    mutationFn: (tagId?: number) => saveReport(cid, { tag_id: tagId, title: title.trim() || undefined },
      reportFileName(wb?.caseInfo?.name, tagId ? `tag-${tags?.find((t) => t.id === tagId)?.name ?? tagId}` : 'report')),
  });
  return (
    <div className="page">
      <div className="page-h"><h1>Tags, reports & export</h1><span className="sub">Organise findings; produce a report or a verified export package.</span></div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 380px', gap: 14, alignItems: 'start' }}>
        <div className="card" style={{ overflow: 'hidden' }}>
          <form className="row" style={{ padding: 12, borderBottom: '1px solid var(--border)' }} onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
            <input className="input grow" placeholder="New tag name, e.g. Relevant" value={name} onChange={(e) => setName(e.target.value)} />
            <div className="row" style={{ gap: 4 }}>{TAG_COLORS.map((c) => <button type="button" key={c} aria-label={`Colour ${c}`} onClick={() => setColor(c)} style={{ width: 18, height: 18, borderRadius: 9, background: c, border: color === c ? '2px solid var(--text)' : '2px solid transparent', cursor: 'pointer', padding: 0 }} />)}</div>
            <button className="btn primary" type="submit" disabled={!name.trim()}><Plus size={14} /> Add tag</button>
          </form>
          {isLoading ? <SkeletonRows /> : !tags?.length ? <Empty icon={<TagsIcon size={22} />} title="No tags yet">Create tags here or from the Analyse view (select items → Tag).</Empty> : (
            <table className="tbl">
              <thead><tr><th>Tag</th><th className="num">Items</th><th style={{ width: 420 }} /></tr></thead>
              <tbody>{tags.map((t) => (
                <tr key={t.id} onContextMenu={(e) => ctx(e, [
                  { label: 'Review tagged items', icon: <ArrowRight size={14} />, disabled: !t.count, onClick: () => nav(analyseHref(cid, { filters: { tag: [t.id] } })) },
                  { label: 'Generate report…', icon: <FileText size={14} />, disabled: !t.count, onClick: () => report.mutate(t.id) },
                  { label: 'Export…', icon: <FileOutput size={14} />, disabled: !t.count, onClick: () => wb?.openExport('tag') },
                  SEP,
                  { label: 'Delete tag…', icon: <Trash2 size={14} />, danger: true, onClick: () => { if (confirm(`Delete tag “${t.name}”? Items are not deleted.`)) del.mutate(t.id); } },
                ])}>
                  <td><span className="row"><span className="dot" style={{ background: t.color || 'var(--text-3)', width: 10, height: 10 }} /><b>{t.name}</b></span></td>
                  <td className="num">{fmtNum(t.count)}</td>
                  <td>
                    <div className="row" style={{ justifyContent: 'flex-end' }}>
                      <button className="btn sm" onClick={() => nav(analyseHref(cid, { filters: { tag: [t.id] } }))} disabled={!t.count}>Review <ArrowRight size={12} /></button>
                      <button className="btn sm" onClick={() => report.mutate(t.id)} disabled={!t.count || report.isPending}><FileText size={12} /> Report{desk ? '…' : ''}</button>
                      <ExportButton disabled={!t.count} request={() => ({ tag_id: t.id, include_natives: true, include_family: true, format: 'zip' })} />
                      <button className="btn sm icon danger" title="Delete tag" onClick={() => confirm(`Delete tag “${t.name}”? Items are not deleted.`) && del.mutate(t.id)}><Trash2 size={12} /></button>
                    </div>
                  </td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </div>
        <div className="col" style={{ gap: 14 }}>
          <div className="card">
            <div className="card-h"><FileText size={14} /> Case report</div>
            <div className="card-b col">
              <div className="muted small">HTML report with the case summary, evidence manifest hashes and all tagged items (metadata, hashes, paths).</div>
              <label className="field">Report title<input className="input" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="e.g. Interim findings — Operation Nightjar" /></label>
              <button className="btn primary" onClick={() => report.mutate(undefined)} disabled={report.isPending}>{report.isPending ? 'Generating…' : desk ? 'Generate report & save… (all tags)' : 'Generate report (all tags)'}</button>
            </div>
          </div>
          <div className="card">
            <div className="card-h">Export package contents</div>
            <div className="card-b small muted col" style={{ gap: 4 }}>
              <div><span className="mono">natives/</span> — original files, named <span className="mono">&lt;id&gt;_&lt;name&gt;</span></div>
              <div><span className="mono">items.csv</span> — path, category, dates, MD5/SHA-256, custodian, tags</div>
              <div><span className="mono">manifest.json</span> — SHA-256 of every exported file</div>
              <div><span className="mono">report.html</span> — human-readable summary</div>
              <div className="faint" style={{ marginTop: 6 }}>Every export and native download is recorded in the audit log.</div>
              <button className="btn sm" style={{ alignSelf: 'flex-start', marginTop: 8 }} onClick={() => wb?.openExport()}><FileOutput size={13} /> Export… (Ctrl+E)</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
