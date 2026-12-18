import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowRight, BookMarked, Download, FileOutput, FileText, Plus, Save, Tags as TagsIcon, Trash2 } from 'lucide-react';
import { api } from '../api/client';
import type { ExportRequest, Tag } from '../api/types';
import { fmtBytes, fmtNum, pct } from '../lib/format';
import { qk, useCaseId, useTrackJob } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { TAG_COLORS } from '../lib/palette';
import { useToast } from '../components/ui';
import { SEP, useContextMenu } from '../components/Menu';
import { useDesktop } from '../lib/desktop';
import { reportFileName, saveExportFile, saveReport } from '../lib/files';
import { useWorkbench } from '../examine/workbench';
import { Button, Card, EmptyState, IconButton, Skeleton, SkeletonGroup, StatNumber, cx } from '../ui';
import { Field, Page, PageHead, TextInput } from './screenKit';
import { TaggedRecordsLink } from '../features/artifacttags';
import { TagGroupsCard, TagManagerTools } from '../features/bulktag';
import { FolderDown } from 'lucide-react';
import { DataExportButton, dataExportHref } from '../features/dataexport';
import './Tags.css';

/** Starts an export job for a request; once finished offers Save… (desktop) or Download (browser). */
function ExportAction({ request, disabled }: { request: () => ExportRequest; disabled?: boolean }) {
  const cid = useCaseId();
  const toast = useToast();
  const { api: desk } = useDesktop();
  const { data: cs } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid) });
  const [jobId, setJobId] = useState<number | null>(null);
  const m = useMutation({
    mutationFn: () => api.exportItems(cid, request()),
    onSuccess: (r) => { setJobId(r.job_id); toast('info', 'Export started', 'Natives, items.csv, manifest and report are being packaged.'); },
  });
  const { data: job } = useTrackJob(jobId);
  const file = job?.status === 'done' ? (job.result?.file as string | undefined) : undefined;
  if (file) {
    const name = file.split(/[\\/]/).pop()!;
    return (
      <Button size="sm" variant="accent" leadingIcon={desk ? <Save /> : <Download />}
        title={`${name} · ${job?.result?.count ?? ''} items · ${fmtBytes(job?.result?.bytes as number)}`}
        onClick={() => { saveExportFile(cid, cs?.path, name).then(() => setJobId(null)); }}>
        {desk ? 'Save export…' : 'Download export'}
      </Button>
    );
  }
  if (jobId && job && (job.status === 'running' || job.status === 'queued')) {
    return <Button size="sm" variant="secondary" loading disabled>Exporting {job.total ? `${Math.round(pct(job.done, job.total))}%` : '…'}</Button>;
  }
  if (jobId && job && job.status !== 'done') {
    return <Button size="sm" variant="danger" title={job.message || ''} onClick={() => { setJobId(null); m.mutate(); }}>Export {job.status} — retry</Button>;
  }
  return <Button size="sm" variant="secondary" leadingIcon={<FileOutput />} disabled={disabled || m.isPending} onClick={() => m.mutate()}>Export</Button>;
}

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
  const review = (t: Tag) => nav(analyseHref(cid, { filters: { tag: [t.id] } }));
  const confirmDelete = (t: Tag) => { if (confirm(`Delete tag “${t.name}”? It is used on ${fmtNum(t.count)} item${t.count === 1 ? '' : 's'} and ${fmtNum(t.records ?? 0)} message${(t.records ?? 0) === 1 ? '' : 's'}/record${(t.records ?? 0) === 1 ? '' : 's'}. The items and records themselves are not deleted.`)) del.mutate(t.id); };

  return (
    <Page className="tags-page">
      <PageHead title="Tags, reports & export" subtitle="Organise findings; produce a report or a verified export package." />

      <div className="tags-layout">
        <div className="xs-stack">
          <Card padding="sm" className="tags-new">
            <form className="tags-new__form" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
              <TextInput placeholder="New tag name, e.g. Relevant" value={name} onChange={(e) => setName(e.target.value)} aria-label="New tag name" />
              <div className="tags-swatches" role="radiogroup" aria-label="Tag colour">
                {TAG_COLORS.map((c) => (
                  <button type="button" key={c} role="radio" aria-checked={color === c} aria-label={`Colour ${c}`} title={c}
                    className={cx('tags-swatch', color === c && 'is-on')} style={{ ['--_c' as string]: c }} onClick={() => setColor(c)} />
                ))}
              </div>
              <Button type="submit" variant="primary" leadingIcon={<Plus />} disabled={!name.trim() || create.isPending}>Add tag</Button>
            </form>
          </Card>
          <div className="tags-bulktools"><TagManagerTools cid={cid} /></div>
          <TagGroupsCard cid={cid} />

          {isLoading ? <SkeletonGroup className="tags-grid"><Skeleton variant="card" height={190} /><Skeleton variant="card" height={190} /></SkeletonGroup>
            : !tags?.length ? <Card><EmptyState icon={<TagsIcon />} title="No tags yet" description="Create tags here or from the Analyse view (select items → Tag)." /></Card> : (
              <div className="tags-grid">
                {tags.map((t) => (
                  <Card key={t.id} className="tags-card" style={{ ['--_c' as string]: t.color || 'var(--ink-3)' }}
                    onContextMenu={(e) => ctx(e, [
                      { label: 'Review tagged items', icon: <ArrowRight size={14} />, disabled: !t.count, onClick: () => review(t) },
                      { label: 'Generate report…', icon: <FileText size={14} />, disabled: !t.count, onClick: () => report.mutate(t.id) },
                      { label: 'Export…', icon: <FileOutput size={14} />, disabled: !t.count, onClick: () => wb?.openExport('tag') },
                      { label: 'Export data…', icon: <FolderDown size={14} />, disabled: !t.count, onClick: () => nav(dataExportHref(cid, { tag_ids: [t.id] }, `Tag ${t.name}`)) },
                      SEP,
                      { label: 'Delete tag…', icon: <Trash2 size={14} />, danger: true, onClick: () => confirmDelete(t) },
                    ])}
                    title={<span className="tags-card__title"><span className="tags-dot" aria-hidden="true" />{t.name}</span>}
                    action={<IconButton size="sm" variant="ghost" label={`Delete tag ${t.name}`} className="tags-del"
                      icon={<Trash2 size={15} strokeWidth={1.75} />} onClick={() => confirmDelete(t)} />}>
                    <div className="tags-card__stat">
                      <StatNumber size="xl" value={fmtNum(t.count)} label={<>item{t.count === 1 ? '' : 's'}<br />tagged</>} labelPosition="right" />
                    </div>
                    <TaggedRecordsLink cid={cid} tagId={t.id} />
                    <div className="tags-card__actions">
                      <Button size="sm" variant="secondary" trailingIcon={<ArrowRight />} disabled={!t.count} onClick={() => review(t)}>Review</Button>
                      <Button size="sm" variant="secondary" leadingIcon={<FileText />} disabled={!t.count || report.isPending} onClick={() => report.mutate(t.id)}>Report{desk ? '…' : ''}</Button>
                      <ExportAction disabled={!t.count} request={() => ({ tag_id: t.id, include_natives: true, include_family: true, format: 'zip' })} />
                      {t.count > 0 && <DataExportButton cid={cid} scope={{ tag_ids: [t.id] }} label={`Tag ${t.name}`} text="Data…" title={`Export data of tag ${t.name}: original folders, by category, deleted or carved — with a manifest`} />}
                    </div>
                  </Card>
                ))}
              </div>
            )}
        </div>

        <div className="xs-stack">
          <Card variant="dark" className="tags-findings" title={<span className="tags-card__title"><BookMarked size={20} aria-hidden="true" />Findings report</span>} subtitle="Court-ready report from bookmarked findings: provenance tables, excerpts, linked data and file hashes (HTML, PDF, DOCX).">
            <Button variant="accent" trailingIcon={<ArrowRight />} onClick={() => nav(`/cases/${encodeURIComponent(cid)}/reports`)}>Build a findings report</Button>
          </Card>
          <Card title="Case report" subtitle="HTML report with the case summary, evidence manifest hashes and all tagged items (metadata, hashes, paths).">
            <Field label="Report title"><TextInput value={title} onChange={(e) => setTitle(e.target.value)} placeholder="e.g. Interim findings — Operation Nightjar" /></Field>
            <Button variant="primary" leadingIcon={<FileText />} loading={report.isPending} disabled={report.isPending} onClick={() => report.mutate(undefined)}>
              {report.isPending ? 'Generating…' : desk ? 'Generate report & save… (all tags)' : 'Generate report (all tags)'}
            </Button>
          </Card>
          <Card title="Export package" subtitle="Every export and native download is recorded in the audit log."
            footer={<Button size="sm" variant="secondary" leadingIcon={<FileOutput />} onClick={() => wb?.openExport()}>Export… (Ctrl+E)</Button>}>
            <dl className="tags-pkg">
              <dt className="ui-mono">natives/</dt><dd>original files, named <span className="ui-mono">&lt;id&gt;_&lt;name&gt;</span></dd>
              <dt className="ui-mono">items.csv</dt><dd>path, category, dates, MD5/SHA-256, custodian, tags</dd>
              <dt className="ui-mono">manifest.json</dt><dd>SHA-256 of every exported file</dd>
              <dt className="ui-mono">report.html</dt><dd>human-readable summary</dd>
            </dl>
          </Card>
        </div>
      </div>
    </Page>
  );
}
