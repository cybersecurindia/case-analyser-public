// Transcript tab of the detail pane for audio/video items: player synced with the automatic transcript (click a
// segment to seek, the playing segment is highlighted), confidence shading, language badge, search-hit highlights,
// "Bookmark segment" (a text excerpt of the item's indexed transcript line — hashed and quoted by findings/reports),
// video key-frame strip (click to seek). Everything shown here is DERIVED and labelled as such.
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Bookmark, Captions, Download, Film, Languages, Music, RefreshCw } from 'lucide-react';
import { api } from '../../api/client';
import { useTrackJob } from '../../lib/hooks';
import { Badge, Button, EmptyState, IconButton, PillSelect, ProgressLine, Skeleton, SkeletonGroup, cx } from '../../ui';
import { openBookmarkDialog } from '../core';
import { NOTICE, fmtTs, langName, tk, transcriptsApi, type Keyframe, type TranscriptSegment, type TranscriptStatus } from './api';
import './transcripts.css';

export interface TranscriptPanelProps {
  caseId: string;
  itemId: number;
  /** current search query: matching words are highlighted, matching segments marked */
  q?: string;
  media?: 'audio' | 'video' | null;
  name?: string;
}

const confTone = (c: number | null) => (c == null ? 'unknown' : c >= 0.7 ? 'high' : c >= 0.45 ? 'mid' : 'low');

function highlight(text: string, terms: string[]): ReactNode {
  if (!terms.length) return text;
  const esc = terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
  const parts = text.split(new RegExp(`(${esc})`, 'gi'));
  return parts.map((p, i) => (i % 2 ? <mark key={i}>{p}</mark> : <span key={i}>{p}</span>));
}

/** Horizontal strip of video key frames with their times; click seeks the player. */
export function KeyframeStrip({ caseId, itemId, frames, current, onSeek }: { caseId: string; itemId: number; frames: Keyframe[]; current?: number; onSeek: (t: number) => void }) {
  if (!frames.length) return null;
  let active = -1;
  if (current != null) frames.forEach((f, i) => { if (f.t <= current + 0.01) active = i; });
  return (
    <div className="tr-frames" role="list" aria-label="Video key frames (derived)">
      {frames.map((f, i) => (
        <button key={f.seq} type="button" role="listitem" className={cx('tr-frame', i === active && 'is-active')} onClick={() => onSeek(f.t)}
          title={`Seek to ${fmtTs(f.t)}${f.score != null ? ` · scene change ${Math.round(f.score * 100)}%` : ''}`}>
          <img src={transcriptsApi.keyframeUrl(caseId, itemId, f.seq)} alt={`Frame at ${fmtTs(f.t)}`} loading="lazy" draggable={false} />
          <span className="tr-frame__t ui-tnum">{fmtTs(f.t, false)}</span>
        </button>
      ))}
    </div>
  );
}

function RunControls({ caseId, itemId, status, hasTranscript, media, onJob }: { caseId: string; itemId: number; status?: TranscriptStatus; hasTranscript: boolean; media: 'audio' | 'video' | null; onJob: (id: number) => void }) {
  const installed = (status?.models || []).filter((m) => m.installed);
  const [model, setModel] = useState<string>('');
  const [lang, setLang] = useState<string>('auto');
  const chosen = model || (installed.find((m) => m.default) || installed[0])?.name || status?.default_model || 'small';
  const run = useMutation({
    mutationFn: () => transcriptsApi.run(caseId, { item_ids: [itemId], model: chosen, language: lang, redo: hasTranscript, keyframes: media === 'video' }),
    onSuccess: (r) => onJob(r.job_id),
  });
  const dl = useMutation({ mutationFn: (m: string) => transcriptsApi.download(caseId, m), onSuccess: (r) => onJob(r.job_id) });
  if (!status) return null;
  if (!status.engine || !status.decoder) return <p className="ui-small ui-muted">{status.hint}</p>;
  const def = status.models.find((m) => m.name === status.default_model);
  const langOpts = [
    { value: 'auto', label: 'Hindi / English (detect)' }, { value: 'hi', label: 'Hindi' }, { value: 'en', label: 'English' },
    { value: 'any', label: 'Any language (detect)' },
  ];
  return (
    <div className="tr-run">
      {installed.length === 0 ? (
        <>
          <span className="ui-small ui-muted">No speech model downloaded yet. The model is downloaded once (SHA-256 verified) and then used offline.</span>
          <Button size="sm" variant="primary" leadingIcon={<Download size={14} />} loading={dl.isPending} onClick={() => dl.mutate(status.default_model)}>
            Download {def ? `${def.name} model (${Math.round(def.bytes / 1e6)} MB)` : 'model'}
          </Button>
        </>
      ) : (
        <>
          <PillSelect size="sm" label="Speech model" value={chosen} onChange={setModel}
            options={installed.map((m) => ({ value: m.name, label: `Model: ${m.name}` }))} />
          <PillSelect size="sm" label="Language" value={lang} onChange={setLang} options={langOpts} />
          <Button size="sm" variant={hasTranscript ? 'secondary' : 'primary'} leadingIcon={hasTranscript ? <RefreshCw size={14} /> : <Captions size={14} />}
            loading={run.isPending} onClick={() => run.mutate()}>{hasTranscript ? 'Transcribe again' : 'Transcribe'}</Button>
        </>
      )}
      {(run.error || dl.error) && <span className="ui-small tr-err" role="alert">{String((run.error || dl.error) as Error)}</span>}
    </div>
  );
}

export function TranscriptPanel({ caseId, itemId, q, media: mediaProp, name }: TranscriptPanelProps) {
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useTrackJob(jobId);
  const status = useQuery({ queryKey: tk.status(caseId), queryFn: () => transcriptsApi.status(caseId), staleTime: 30_000 });
  const tq = useQuery({ queryKey: tk.item(caseId, itemId, q), queryFn: () => transcriptsApi.item(caseId, itemId, q) });
  const playerRef = useRef<HTMLVideoElement & HTMLAudioElement>(null);
  const listRef = useRef<HTMLOListElement>(null);
  const [now, setNow] = useState<number | null>(null);
  const [playErr, setPlayErr] = useState(false);
  const [follow, setFollow] = useState(true);

  const running = job.data && (job.data.status === 'running' || job.data.status === 'queued');
  useEffect(() => {
    if (job.data && !running && jobId != null) {
      qc.invalidateQueries({ queryKey: ['case', caseId, 'item', itemId] });
      qc.invalidateQueries({ queryKey: tk.status(caseId) });
      qc.invalidateQueries({ predicate: (qq) => qq.queryKey[0] === 'case' && qq.queryKey[1] === caseId && ['search', 'item'].includes(String(qq.queryKey[2])) });
    }
  }, [running, job.data, jobId, qc, caseId, itemId]);
  useEffect(() => { setJobId(null); setNow(null); setPlayErr(false); }, [itemId]);

  const d = tq.data;
  const segs = d?.segments || [];
  const media = d?.media ?? mediaProp ?? null;
  const hits = useMemo(() => new Set(d?.hits || []), [d?.hits]);
  const cur = useMemo(() => (now == null ? -1 : segs.findIndex((s) => now >= s.start && now < s.end + 0.05)), [now, segs]);

  useEffect(() => {
    if (!follow || cur < 0) return;
    const el = listRef.current?.querySelector<HTMLElement>(`[data-seq="${segs[cur]?.seq}"]`);
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [cur, follow, segs]);

  const seek = (t: number) => {
    const p = playerRef.current;
    if (!p) return;
    p.currentTime = t;
    setNow(t);
    p.play?.().catch(() => { /* autoplay blocked: position is still set */ });
  };
  const bookmark = (s: TranscriptSegment) => {
    if (s.text_start == null || s.text_end == null) return;
    openBookmarkDialog(caseId, { kind: 'excerpt', item_id: itemId, excerpt: { type: 'text', start: s.text_start, end: s.text_end } },
      `Automatic transcript ${fmtTs(s.start)}–${fmtTs(s.end)}${name ? ` (${name})` : ''}: ${s.text.slice(0, 80)}`);
  };

  if (tq.isLoading) return <div className="tr"><SkeletonGroup><Skeleton height={44} /><Skeleton /><Skeleton /><Skeleton width="70%" /></SkeletonGroup></div>;
  if (tq.error) return <div className="tr"><EmptyState size="sm" icon={<AlertTriangle />} title="Transcript unavailable" description={String(tq.error)} /></div>;
  const t = d?.transcript;
  const src = api.contentUrl(caseId, itemId);
  const detail = (t?.detail || {}) as Record<string, unknown>;

  return (
    <div className="tr" data-testid="transcript-panel">
      <div className="tr-notice" role="note"><AlertTriangle size={15} aria-hidden /><span><b>{NOTICE}.</b> Derived by speech recognition — not evidence text; words, names and numbers can be wrong.</span></div>

      <div className={cx('tr-player', media === 'video' && 'is-video')}>
        {playErr ? (
          <div className="tr-noplay ui-small ui-muted">{media === 'video' ? <Film size={16} aria-hidden /> : <Music size={16} aria-hidden />} The built-in player cannot play this format (e.g. AMR). The transcript was made from the original file; use Open native to listen.</div>
        ) : media === 'video' ? (
          <video ref={playerRef} src={src} controls preload="metadata" onTimeUpdate={(e) => setNow(e.currentTarget.currentTime)} onError={() => setPlayErr(true)} />
        ) : (
          <audio ref={playerRef} src={src} controls preload="metadata" onTimeUpdate={(e) => setNow(e.currentTarget.currentTime)} onError={() => setPlayErr(true)} />
        )}
      </div>
      {media === 'video' && d && <KeyframeStrip caseId={caseId} itemId={itemId} frames={d.keyframes} current={now ?? undefined} onSeek={seek} />}

      {running && job.data && (
        <div className="tr-job">
          <ProgressLine value={job.data.done} max={Math.max(1, job.data.total)} label={job.data.message || job.data.phase || 'Working…'} valueText={null} />
          <Button size="sm" variant="ghost" onClick={() => { api.cancelJob(caseId, job.data!.id).catch(() => undefined); }}>Cancel</Button>
        </div>
      )}
      {job.data && job.data.status === 'failed' && <p className="ui-small tr-err" role="alert">{job.data.message}</p>}

      {t ? (
        <>
          <div className="tr-meta">
            <Badge tone="lavender" variant="soft" size="sm" icon={<Languages size={12} />} title={t.language_requested === 'auto' ? 'Detected among Hindi/English' : `Requested: ${t.language_requested}`}>
              {langName(t.language)}{t.language_probability != null && t.language_requested !== t.language ? ` ${Math.round(t.language_probability * 100)}%` : ''}
            </Badge>
            <Badge tone="neutral" variant="outline" size="sm" title={`model.bin SHA-256 ${t.model_sha256 || '?'} · revision ${t.model_revision || '?'}`}>{t.model}</Badge>
            {t.avg_confidence != null && <span className="ui-small ui-muted ui-tnum" title="Mean model score exp(avg log-prob); not a calibrated probability">score {Math.round(t.avg_confidence * 100)}%</span>}
            <span className="ui-small ui-muted ui-tnum">{t.segments} segment{t.segments === 1 ? '' : 's'} · {fmtTs(t.duration || 0, false)}</span>
            {t.stale && <Badge tone="warn" variant="soft" size="sm">Item changed since transcription</Badge>}
            {detail.truncated ? <Badge tone="warn" variant="soft" size="sm">Only the first 6 h transcribed</Badge> : null}
            <span className="tr-push" />
            <label className="tr-follow ui-small"><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> Follow playback</label>
          </div>
          {segs.length === 0 ? (
            <EmptyState size="sm" icon={<Captions />} title="No speech found" description="The recording was processed but no speech was recognised (silence, music or noise)." />
          ) : (
            <ol ref={listRef} className="tr-segs" aria-label="Transcript segments">
              {segs.map((s, i) => (
                <li key={s.seq} data-seq={s.seq} className={cx('tr-seg', `is-${confTone(s.confidence)}`, i === cur && 'is-current', hits.has(s.seq) && 'is-hit', s.flag && 'is-flagged')}
                  aria-current={i === cur ? 'true' : undefined}>
                  <button type="button" className="tr-seg__time ui-tnum" onClick={() => seek(s.start)} title="Play from here">{fmtTs(s.start)}</button>
                  <div className="tr-seg__body">
                    <p className="tr-seg__text" lang={s.script === 'Devanagari' ? 'hi' : undefined}>{highlight(s.text, d?.terms || [])}</p>
                    <div className="tr-seg__facts ui-small ui-muted ui-tnum">
                      <span title="Segment model score exp(avg log-prob)">{s.confidence != null ? `score ${Math.round(s.confidence * 100)}%` : 'score n/a'}</span>
                      {s.script && s.script !== 'Latin' && <span>{s.script}</span>}
                      {s.flag && <span className="tr-flag">{s.flag}</span>}
                    </div>
                  </div>
                  <IconButton size="sm" variant="ghost" label="Bookmark segment" icon={<Bookmark size={14} />} onClick={() => bookmark(s)}
                    disabled={s.text_start == null} title="Bookmark this segment as a text excerpt (quoted with its time code)" />
                </li>
              ))}
            </ol>
          )}
          <p className="tr-foot ui-small ui-muted">
            {t.engine} {t.engine_version} · {String(detail.decoder || '')} · {t.created_by ? `by ${t.created_by} · ` : ''}{new Date(t.created_at * 1000).toLocaleString()}
          </p>
          <RunControls caseId={caseId} itemId={itemId} status={status.data} hasTranscript media={media} onJob={setJobId} />
        </>
      ) : (
        <div className="tr-empty">
          <EmptyState size="sm" icon={<Captions />} title="Not transcribed"
            description="Speech-to-text runs offline on this computer (Hindi and English, other languages detected). It is slow on long recordings — run it on the items you need, or on a selection from the Analyse view." />
          <RunControls caseId={caseId} itemId={itemId} status={status.data} hasTranscript={false} media={media} onJob={setJobId} />
          {status.data?.hint && status.data.engine && <p className="ui-small ui-muted">{status.data.hint}</p>}
        </div>
      )}
    </div>
  );
}
