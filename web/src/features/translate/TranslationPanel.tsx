// Detail-pane "Translation" tab: side-by-side, sentence-aligned machine translation of an item's text, or of its
// chat messages (translation under each bubble). Always labelled "Machine translation — not a certified translation".
import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Download, Languages, RefreshCw, X } from 'lucide-react';
import { Badge, Button, EmptyState, ProgressLine, Skeleton, SkeletonGroup, Toggle, cx } from '../../ui';
import { qk } from '../../lib/hooks';
import { DISCLAIMER, langName, trapi, type RunTranslation, type TrCapabilities, type TrMessage, type Translation } from './api';
import './translate.css';

const ACTIVE = new Set(['queued', 'running']);

/** Start a translation job, poll its progress, cancel it; refreshes translation queries when it ends. */
export function useTranslateJob(caseId: string) {
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const job = useQuery({
    queryKey: qk.sub(caseId, 'tr-job', jobId),
    queryFn: () => trapi.job(caseId, jobId!),
    enabled: jobId != null,
    refetchInterval: (q) => (q.state.data && !ACTIVE.has(q.state.data.status) ? false : 700),
    meta: { silent: true },
  });
  const status = job.data?.status;
  const running = jobId != null && (!status || ACTIVE.has(status));
  useEffect(() => {
    if (jobId != null && status && !ACTIVE.has(status)) {
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === caseId && String(q.queryKey[2]).startsWith('tr-') && q.queryKey[2] !== 'tr-job' });
      if (status === 'failed') setError(job.data?.message || 'Translation failed');
    }
  }, [status, jobId, qc, caseId, job.data?.message]);
  const start = async (b: RunTranslation) => {
    setError(null);
    try {
      const r = await trapi.run(caseId, b);
      setJobId(r.job_id);
    } catch (e) { setError((e as Error).message); }
  };
  const cancel = () => { if (jobId != null) trapi.cancel(caseId, jobId).catch(() => undefined); };
  return { start, cancel, running, job: job.data, error, finished: jobId != null && !!status && !ACTIVE.has(status) };
}

export function useTranslationCapabilities() {
  return useQuery({ queryKey: ['translate-capabilities'], queryFn: trapi.capabilities, staleTime: 30_000, meta: { silent: true } });
}

export function Disclaimer({ compact, children }: { compact?: boolean; children?: React.ReactNode }) {
  return (
    <div className={cx('tr-disclaimer', compact && 'is-compact')} role="note">
      <AlertTriangle size={compact ? 13 : 15} aria-hidden />
      <span><strong>{DISCLAIMER}.</strong>{!compact && <> Automatic offline translation for reading only — the original text is authoritative.</>}{children}</span>
    </div>
  );
}

export function LangBadge({ lang }: { lang: string | null | undefined }) {
  return <Badge tone={lang === 'en' ? 'neutral' : 'lavender'} variant="soft" size="sm" className="tr-lang" title={langName(lang)}>{lang ? lang.toUpperCase().replace('-LATN', ' (Latin)') : '?'}</Badge>;
}

function JobBar({ tj }: { tj: ReturnType<typeof useTranslateJob> }) {
  if (tj.error) return <div className="tr-error" role="alert">{tj.error}</div>;
  if (!tj.running && !(tj.finished && tj.job?.message)) return null;
  if (!tj.running) return <div className="tr-jobmsg ui-small ui-muted">{tj.job?.message}</div>;
  const j = tj.job;
  return (
    <div className="tr-jobbar">
      <ProgressLine label="Translating…" value={j?.done ?? 0} max={Math.max(1, j?.total ?? 1)} valueText={j?.total ? `${j.done} / ${j.total}` : null} tone="lavender" />
      <Button size="sm" variant="ghost" leadingIcon={<X size={14} />} onClick={tj.cancel}>Cancel</Button>
    </div>
  );
}

function ModelSetup({ cap }: { cap: TrCapabilities }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const install = async (id: string) => {
    setBusy(id); setErr(null);
    try { await trapi.install(id); } catch (e) { setErr((e as Error).message); }
    const t = window.setInterval(() => qc.invalidateQueries({ queryKey: ['translate-capabilities'] }), 1500);
    window.setTimeout(() => { window.clearInterval(t); setBusy(null); }, 120_000);
  };
  return (
    <div className="tr-setup">
      <p className="ui-small">{cap.engine ? 'No translation model is installed yet. Models are downloaded once, checked against a pinned SHA-256 and kept on this computer; nothing is sent anywhere when translating.' : cap.hint}</p>
      {cap.engine && (
        <ul className="tr-models">
          {cap.models.map((m) => (
            <li key={m.id}>
              <span className="tr-models__name">{m.name} <span className="ui-muted">{m.version}</span></span>
              <Badge tone="neutral" variant="outline" size="sm">{m.licence}</Badge>
              {m.installed ? <Badge tone="success" variant="soft" size="sm">Installed</Badge>
                : m.install?.status === 'failed' ? <span className="tr-error ui-small" title={m.install.error}>Failed</span>
                : <Button size="sm" variant="secondary" loading={busy === m.id || m.install?.status === 'running'} disabled={!m.downloadable} onClick={() => install(m.id)} title={m.downloadable ? `Download from ${m.url}` : 'Not available in this build'}>Install</Button>}
            </li>
          ))}
        </ul>
      )}
      {err && <div className="tr-error">{err}</div>}
    </div>
  );
}

function Meta({ tr }: { tr: Translation }) {
  return (
    <div className="tr-meta ui-small">
      <span className="tr-meta__langs">{tr.source_langs.map((l) => <LangBadge key={l} lang={l} />)} <span aria-hidden>→</span> <LangBadge lang={tr.target_lang} /></span>
      {tr.models.map((m) => <span key={m.id} className="ui-muted" title={`SHA-256 ${m.sha256 ?? '—'} · ${m.licence}`}>{m.name} {m.version}</span>)}
      <span className="ui-muted">{tr.created_at?.replace('T', ' ').slice(0, 16)}{tr.created_by ? ` · ${tr.created_by}` : ''}</span>
      {tr.status === 'partial' && <Badge tone="warn" variant="soft" size="sm" title="Some sentences are in a language with no installed model">Partial</Badge>}
      {tr.truncated && <Badge tone="warn" variant="soft" size="sm">First {tr.source_chars.toLocaleString()} chars</Badge>}
      {tr.stale && <Badge tone="alert" variant="soft" size="sm" title="The item's text changed after this translation was made">Outdated</Badge>}
    </div>
  );
}

/** Sentence-aligned side-by-side view; hovering one side highlights the pair. */
export function AlignedView({ tr, source }: { tr: Translation; source: string }) {
  const [hover, setHover] = useState<number | null>(null);
  return (
    <div className="tr-aligned" role="table" aria-label="Source and machine translation, sentence by sentence">
      <div className="tr-aligned__head" role="row">
        <span role="columnheader">Source</span><span role="columnheader">Machine translation ({langName(tr.target_lang)})</span>
      </div>
      {tr.segments.map((s, i) => (
        <div key={i} role="row" className={cx('tr-pair', hover === i && 'is-hover', s.status === 'copied' && 'is-copied', s.status === 'no_model' && 'is-missing')}
          onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover((h) => (h === i ? null : h))}>
          <div role="cell" className="tr-pair__src" lang={s.lang ?? undefined}>
            {s.lang && s.lang !== tr.target_lang && s.lang !== tr.source_lang && <LangBadge lang={s.lang} />}
            <span>{source.slice(s.s, s.e)}</span>
            {s.via && <div className="tr-pair__via ui-muted" title="Romanised Hindi transliterated to Devanagari before translation">→ {s.via}</div>}
          </div>
          <div role="cell" className="tr-pair__tgt">
            {s.status === 'no_model' ? <span className="ui-muted">Not translated — no model installed for {langName(s.lang)}</span>
              : s.status === 'copied' ? <span className="ui-muted" title="Already in the target language (copied)">{s.t}</span>
              : s.t}
          </div>
        </div>
      ))}
    </div>
  );
}

function MessagesView({ caseId, itemId, show }: { caseId: string; itemId: number; show: boolean }) {
  const q = useQuery({ queryKey: qk.sub(caseId, 'tr-msgs', itemId), queryFn: () => trapi.messages(caseId, itemId) });
  if (q.isLoading) return <SkeletonGroup label="Loading messages"><Skeleton lines={5} /></SkeletonGroup>;
  const items: TrMessage[] = q.data?.items ?? [];
  return (
    <div className="tr-chat">
      {items.map((m) => (
        <div key={m.artifact_id} className="tr-bubble">
          <div className="tr-bubble__head ui-small"><strong>{m.sender || '—'}</strong>{m.lang && m.lang !== 'en' && <LangBadge lang={m.lang} />}<span className="ui-muted">{m.ts?.replace('T', ' ').slice(0, 16)}</span></div>
          <div className="tr-bubble__text">{m.text}</div>
          {show && m.translation && <BubbleTranslation tr={m.translation} />}
        </div>
      ))}
      {(q.data?.total ?? 0) > items.length && <p className="ui-small ui-muted">Showing the first {items.length} of {q.data!.total} messages.</p>}
    </div>
  );
}

/** Translation shown under a chat bubble (exported for the Conversations view). */
export function BubbleTranslation({ tr }: { tr: Translation }) {
  return (
    <div className="tr-under" title={`${DISCLAIMER} · ${tr.models.map((m) => `${m.name} ${m.version}`).join(', ')}`}>
      <Languages size={12} aria-hidden /><span>{tr.text}</span><span className="tr-under__tag">MT</span>
    </div>
  );
}

export function TranslationPanel({ caseId, itemId, autoStart, onAutoStarted }: { caseId: string; itemId: number; autoStart?: boolean; onAutoStarted?: () => void }) {
  const cap = useTranslationCapabilities();
  const q = useQuery({ queryKey: qk.sub(caseId, 'tr-item', itemId), queryFn: () => trapi.item(caseId, itemId) });
  const tj = useTranslateJob(caseId);
  const [showMsgTr, setShowMsgTr] = useState(true);
  const d = q.data;
  const isChat = (d?.chat_messages ?? 0) > 0;
  const tr = d?.translation ?? null;
  const ready = !!cap.data?.available;
  const run = (force = false) => tj.start({ item_ids: [itemId], force });
  const started = useRef<number | null>(null);
  useEffect(() => {
    if (autoStart && ready && d && started.current !== itemId) { started.current = itemId; run(); onAutoStarted?.(); }
  }, [autoStart, ready, d, itemId]); // eslint-disable-line react-hooks/exhaustive-deps
  const source = useMemo(() => tr?.source ?? d?.source ?? '', [tr, d]);

  if (q.isLoading || cap.isLoading) return <SkeletonGroup label="Loading translation" className="tr-panel"><Skeleton lines={6} /></SkeletonGroup>;
  if (q.error) return <EmptyState size="sm" title="Translation unavailable" description={(q.error as Error).message} />;
  const has = !!tr || (d?.messages_translated ?? 0) > 0;
  return (
    <div className="tr-panel" data-testid="translation-panel">
      <Disclaimer />
      <div className="tr-toolbar">
        <span className="tr-toolbar__lang ui-small">Detected: <LangBadge lang={d?.lang} /> {langName(d?.lang)}</span>
        <span className="tr-toolbar__sp" />
        {isChat && has && <Toggle size="sm" checked={showMsgTr} onChange={setShowMsgTr} label="Show translations" />}
        {tr && <a className="tr-link ui-small" href={trapi.exportUrl(caseId, tr.id)} download><Download size={13} /> Export</a>}
        {ready && (
          <Button size="sm" variant={has ? 'secondary' : 'primary'} leadingIcon={has ? <RefreshCw size={14} /> : <Languages size={14} />} loading={tj.running} disabled={tj.running}
            onClick={() => run(has)} title={has ? 'Translate again with the installed model' : 'Translate offline'}>
            {has ? 'Re-translate' : isChat ? 'Translate chat' : 'Translate'}
          </Button>
        )}
      </div>
      <JobBar tj={tj} />
      {!ready && cap.data && <ModelSetup cap={cap.data} />}
      {tr && <Meta tr={tr} />}
      {isChat ? (
        <>
          <p className="ui-small ui-muted">{d!.messages_translated} of {d!.chat_messages} messages translated.</p>
          <MessagesView caseId={caseId} itemId={itemId} show={showMsgTr} />
        </>
      ) : tr ? (
        <AlignedView tr={tr} source={source} />
      ) : (
        <EmptyState size="sm" icon={<Languages size={20} />} title={d?.needs_translation ? 'Not translated yet' : 'No translation needed?'}
          description={d?.needs_translation
            ? `This item's text is in ${langName(d.lang)}. Translate it to read it side by side with the original.`
            : source.trim() ? 'The text looks like English (or the language could not be detected). You can still translate it — sentences already in English are copied unchanged.' : 'This item has no extracted text.'} />
      )}
    </div>
  );
}
