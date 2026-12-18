"""Speech-to-text transcripts of audio/video items and video key frames (DERIVED: "Automatic transcript - verify
against the audio"). Engine and models: analyser/extract/transcribe.py; frames: analyser/extract/video_frames.py.

  GET  /api/cases/{c}/transcripts/status                 engine/decoder/models, counts, latest job
  POST /api/cases/{c}/transcripts/models/{name}/download job (kind 'model_download'): fetch + SHA-256-verify a model
  POST /api/cases/{c}/transcripts/run                    job (kind 'transcribe'):
       {item_ids?: [..] | filter?: {q, filters}, model='small', language='auto'|'any'|'hi'|'en'..,
        candidates=['hi','en'], threads=<= cores, transcribe=true, keyframes=true, keyframe_method='scene'|'uniform',
        interval=10, max_frames=60, redo=false, download=false}
       progress in jobs.done/total (items) + message; cancel with POST /cases/{c}/jobs/{id}/cancel (checked between
       segments); one transcription job runs at a time per server (CPU cap = threads).
  GET  /api/cases/{c}/items/{id}/transcript?q=           transcript + segments (+ search-hit segments) + keyframes
  GET  /api/cases/{c}/items/{id}/keyframes/{seq}         JPEG of a key frame (derived)

Storage: tables in analyser/core/schema_transcripts.sql; items.meta.transcript / items.meta.keyframes flags; the
transcript text is appended to the item's indexed text (fts_items.content) between marker lines, one line per segment
("[auto-transcript 00:12.0-00:15.5] words") so search, keyword lists, fuzzy search and text excerpts (findings,
reports) cover the spoken words and always carry the "auto-transcript" label. A re-processed item loses that block
(re-analysis rewrites the text): on_ingest_finalise() puts it back from the tables when the item's SHA-256 is
unchanged. Ingest option `transcribe` (default False) transcribes the evidence's audio/video in the finalise step.
Every write is audited ('transcript.create', 'keyframes.create', 'transcript.run', 'transcript.model_download').
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.core.case import Case
from analyser.extract import transcribe as T

router = APIRouter()

HEAD = f"=== {T.NOTICE} ==="
END = "=== End of automatic transcript ==="
LINE_TAG = "auto-transcript"
MAX_NATIVE = 8 * 1024 ** 3
_RUN_LOCK = threading.Lock()          # one transcription job at a time in this process (CPU cap)
_MEDIA_SQL = ("(i.category IN ('Audio','Video') OR i.mime LIKE 'audio/%' OR i.mime LIKE 'video/%' OR i.ext IN ({}))"
              .format(",".join(f"'{e}'" for e in sorted(T.AUDIO_EXT | T.VIDEO_EXT))))


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _jl(v, default=None):
    try:
        return json.loads(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def strip_block(content: str) -> str:
    """Item text without a previously appended transcript block."""
    i = (content or "").find(HEAD)
    if i < 0:
        return content or ""
    j = content.find(END, i)
    tail = content[j + len(END):] if j >= 0 else ""
    return (content[:i].rstrip("\n") + tail).rstrip("\n") if tail.strip() else content[:i].rstrip("\n")


def build_block(base: str, res: dict, segments: list[dict]) -> tuple[str, int, int]:
    """New content = base + block; sets text_start/text_end (UTF-16) on each segment. Returns (content, start, end)."""
    pre = base + ("\n\n" if base else "")
    start = _u16(pre)
    lang = res.get("language") or "?"
    info = (f"[{res.get('model')} ({res.get('engine')} {res.get('engine_version')}), language {lang}"
            f"{' (%.2f)' % res['language_probability'] if res.get('language_probability') is not None else ''}, "
            f"derived - not evidence text]")
    out = [pre, HEAD, "\n", info, "\n"]
    pos = start + _u16(HEAD + "\n" + info + "\n")
    for s in segments:
        line = f"[{LINE_TAG} {T.fmt_ts(s['start'])}-{T.fmt_ts(s['end'])}] {s['text']}"
        s["text_start"], s["text_end"] = pos, pos + _u16(line)
        out += [line, "\n"]
        pos += _u16(line) + 1
    out.append(END)
    content = "".join(out)
    return content, start, _u16(content)


# ====================================================================== storage
def _item_row(con, iid: int):
    r = con.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    if r is None:
        raise HTTPException(404, f"Item not found: {iid}")
    return r


def _set_meta(con, iid: int, key: str, value) -> None:
    r = con.execute("SELECT meta FROM items WHERE id=?", (iid,)).fetchone()
    meta = _jl(r[0], {}) if r else {}
    if not isinstance(meta, dict):
        meta = {}
    if value is None:
        meta.pop(key, None)
    else:
        meta[key] = value
    con.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False, default=str), iid))


def _write_text(con, iid: int, name: str, res: dict, segments: list[dict]) -> tuple[int, int]:
    r = con.execute("SELECT content, meta FROM fts_items WHERE rowid=?", (iid,)).fetchone()
    base = strip_block(r[0] if r else "")
    content, start, end = build_block(base, res, segments)
    if r:
        con.execute("UPDATE fts_items SET content=? WHERE rowid=?", (content, iid))
    else:
        con.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (iid, name, content, ""))
    con.execute("UPDATE items SET text_len=? WHERE id=?", (len(content), iid))
    return start, end


def store_transcript(case: Case, row, res: dict, actor: str | None) -> dict:
    con = case.db
    iid = row["id"]
    segs = [dict(s) for s in res.get("segments") or []]
    start, end = _write_text(con, iid, row["name"], res, segs)
    detail = {k: res.get(k) for k in ("decoder", "audio_codec", "threads", "beam_size", "vad", "compute_type",
                                       "ctranslate2", "scripts", "language_detection", "truncated", "speed",
                                       "model_repo", "device")}
    now = time.time()
    con.execute("DELETE FROM transcript_segments WHERE item_id=?", (iid,))
    con.execute("INSERT OR REPLACE INTO transcripts(item_id, item_sha256, engine, engine_version, model, model_revision, "
                "model_sha256, language, language_probability, language_requested, duration, secs, segments, "
                "avg_confidence, text_start, text_end, detail, created_at, created_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (iid, row["sha256"], res["engine"], res.get("engine_version"), res["model"], res.get("model_revision"),
                 res.get("model_sha256"), res.get("language"), res.get("language_probability"),
                 res.get("language_requested"), res.get("duration"), res.get("secs"), len(segs),
                 res.get("avg_confidence"), start, end, json.dumps(detail, default=str), now, actor))
    con.executemany('INSERT INTO transcript_segments(item_id, seq, start, "end", text, avg_logprob, no_speech_prob, '
                    "confidence, script, flag, text_start, text_end) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(iid, s["seq"], s["start"], s["end"], s["text"], s.get("avg_logprob"), s.get("no_speech_prob"),
                      s.get("confidence"), s.get("script"), s.get("flag"), s["text_start"], s["text_end"])
                     for s in segs])
    flag = {"model": res["model"], "model_sha256": res.get("model_sha256"), "language": res.get("language"),
            "segments": len(segs), "duration": res.get("duration"), "avg_confidence": res.get("avg_confidence"),
            "at": now, "derived": True, "notice": T.NOTICE}
    _set_meta(con, iid, "transcript", flag)
    try:
        from analyser.ingest.reprocess import rescan_keywords
        rescan_keywords(con, [iid])
    except Exception:  # noqa: BLE001 - keyword hits are refreshed by the next keyword run anyway
        pass
    case.audit("transcript.create", actor=actor, target=str(iid),
               detail={"item_id": iid, "vpath": row["vpath"], "sha256": row["sha256"], "model": res["model"],
                       "model_revision": res.get("model_revision"), "model_sha256": res.get("model_sha256"),
                       "engine": f"{res['engine']} {res.get('engine_version')}", "language": res.get("language"),
                       "language_requested": res.get("language_requested"), "segments": len(segs),
                       "duration": res.get("duration"), "secs": res.get("secs"), "derived": True})
    return flag


def store_keyframes(case: Case, row, kf: dict, actor: str | None) -> dict:
    con = case.db
    iid = row["id"]
    now = time.time()
    con.execute("DELETE FROM video_keyframes WHERE item_id=?", (iid,))
    rows = []
    for i, f in enumerate(kf["frames"]):
        sha = case.cas.put_bytes(f["jpeg"], ext="jpg")
        rows.append((iid, i, f["t"], sha, f.get("width"), f.get("height"), f.get("score"), kf["method"], now))
    con.executemany("INSERT INTO video_keyframes(item_id, seq, t, sha256, width, height, score, method, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)", rows)
    flag = {"count": len(rows), "method": kf["method"], "backend": kf.get("backend"), "interval": kf.get("interval"),
            "duration": (kf.get("info") or {}).get("duration"), "at": now, "derived": True}
    _set_meta(con, iid, "keyframes", flag)
    case.audit("keyframes.create", actor=actor, target=str(iid),
               detail={"item_id": iid, "vpath": row["vpath"], "sha256": row["sha256"], "frames": len(rows),
                       "method": kf["method"], "backend": kf.get("backend"),
                       "frame_sha256": [r[3] for r in rows][:240], "derived": True})
    return flag


def restore_blocks(case: Case) -> int:
    """Re-append transcript blocks that a re-analysis removed (item SHA-256 unchanged). Returns items restored."""
    con = case.db
    try:
        rows = con.execute("SELECT t.item_id, t.item_sha256, i.sha256, i.name, f.content FROM transcripts t "
                           "JOIN items i ON i.id=t.item_id LEFT JOIN fts_items f ON f.rowid=t.item_id").fetchall()
    except Exception:  # noqa: BLE001 - table missing on a very old case
        return 0
    n = 0
    for iid, tsha, isha, name, content in rows:
        if content and HEAD in content:
            continue
        if tsha and isha and tsha != isha:
            continue
        t = con.execute("SELECT * FROM transcripts WHERE item_id=?", (iid,)).fetchone()
        segs = [{"seq": r[0], "start": r[1], "end": r[2], "text": r[3]} for r in con.execute(
            'SELECT seq, start, "end", text FROM transcript_segments WHERE item_id=? ORDER BY seq', (iid,))]
        res = {"model": t["model"], "engine": t["engine"], "engine_version": t["engine_version"],
               "language": t["language"], "language_probability": t["language_probability"]}
        start, end = _write_text(con, iid, name, res, segs)
        con.executemany("UPDATE transcript_segments SET text_start=?, text_end=? WHERE item_id=? AND seq=?",
                        [(s["text_start"], s["text_end"], iid, s["seq"]) for s in segs])
        con.execute("UPDATE transcripts SET text_start=?, text_end=? WHERE item_id=?", (start, end, iid))
        _set_meta(con, iid, "transcript", {"model": t["model"], "model_sha256": t["model_sha256"],
                                           "language": t["language"], "segments": len(segs),
                                           "duration": t["duration"], "avg_confidence": t["avg_confidence"],
                                           "at": t["created_at"], "derived": True, "notice": T.NOTICE})
        n += 1
    if n:
        try:
            from analyser.ingest.reprocess import rescan_keywords
            rescan_keywords(con, [r[0] for r in rows])
        except Exception:  # noqa: BLE001
            pass
        case.audit("transcript.restore", detail={"items": n})
    return n


# ====================================================================== natives
def _native_to_tmp(case: Case, row, tmpdir: str) -> str:
    from analyser.api import content as cm
    src = cm.locate(case, row)
    if src is None:
        raise FileNotFoundError("native content is not available (not stored in the case and the source is not "
                                "reachable)")
    if src[2] > MAX_NATIVE:
        raise ValueError(f"native too large ({src[2]} bytes)")
    ext = re.sub(r"[^a-z0-9]", "", (row["ext"] or "bin").lower())[:8] or "bin"
    path = os.path.join(tmpdir, f"n{row['id']}.{ext}")
    h = hashlib.sha256()
    with open(path, "wb") as f:
        for b in cm.iter_range(case.path, src, 0, src[2]):
            h.update(b)
            f.write(b)
    if row["sha256"] and h.hexdigest() != row["sha256"]:
        os.remove(path)
        raise ValueError("native content does not match the recorded SHA-256; not used")
    return path


def _media_rows(con, ids: list[int] | None):
    sql = (f"SELECT i.* FROM items i WHERE i.is_dir=0 AND i.status NOT IN ('encrypted') AND {_MEDIA_SQL}")
    if ids is None:
        return con.execute(sql + " ORDER BY i.id").fetchall()
    out = []
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        out += con.execute(sql + f" AND i.id IN ({','.join('?' * len(part))}) ORDER BY i.id", part).fetchall()
    return out


# ====================================================================== jobs
def _opts(body: dict) -> dict:
    model = str(body.get("model") or T.DEFAULT_MODEL).lower()
    if model not in T.MODELS:
        raise HTTPException(400, f"Unknown model {model!r}; one of {', '.join(T.MODELS)}")
    lang = str(body.get("language") or "auto").lower()
    if lang not in ("auto", "any") and not re.fullmatch(r"[a-z]{2,3}", lang):
        raise HTTPException(400, f"Bad language {lang!r}")
    cands = body.get("candidates")
    cands = [str(c).lower() for c in cands] if isinstance(cands, list) and cands else ["hi", "en"]
    cpu = os.cpu_count() or 1
    try:
        threads = max(1, min(cpu, int(body.get("threads") or T.default_threads())))
    except (TypeError, ValueError):
        threads = T.default_threads()
    method = body.get("keyframe_method") if body.get("keyframe_method") in ("scene", "uniform") else "scene"
    return {"model": model, "language": lang, "candidates": cands, "threads": threads,
            "transcribe": body.get("transcribe", True) is not False, "keyframes": body.get("keyframes", True) is not False,
            "keyframe_method": method, "interval": float(body.get("interval") or 10),
            "max_frames": int(body.get("max_frames") or 60), "redo": bool(body.get("redo")),
            "download": bool(body.get("download"))}


def process_items(case: Case, rows, o: dict, actor: str | None, progress=None, cancelled=None) -> dict:
    """Transcribe / extract key frames for these media rows (caller holds the write connection)."""
    from analyser.extract import video_frames as VF
    stats = {"items": len(rows), "transcribed": 0, "keyframed": 0, "skipped": 0, "no_audio": 0, "failed": 0,
             "audio_seconds": 0.0, "secs": 0.0, "errors": []}
    have_t = {r[0]: r[1] for r in case.db.execute("SELECT item_id, model FROM transcripts")}
    have_k = {r[0] for r in case.db.execute("SELECT DISTINCT item_id FROM video_keyframes")}
    tmpdir = tempfile.mkdtemp(prefix="ca-stt-")
    t0 = time.monotonic()
    try:
        for n, row in enumerate(rows):
            if cancelled and cancelled():
                raise case_jobs.Cancelled()
            iid = row["id"]
            kind = T.is_media(row["ext"], row["mime"], row["category"])
            do_t = o["transcribe"] and (o["redo"] or have_t.get(iid) != f"whisper-{o['model']}")
            do_k = o["keyframes"] and kind == "video" and (o["redo"] or iid not in have_k)
            if not do_t and not do_k:
                stats["skipped"] += 1
                continue
            if progress:
                progress(n, len(rows), f"{row['name']}: reading")
            try:
                path = _native_to_tmp(case, row, tmpdir)
            except Exception as e:  # noqa: BLE001
                stats["failed"] += 1
                stats["errors"].append({"item_id": iid, "error": f"{type(e).__name__}: {e}"[:300]})
                continue
            try:
                if do_k:
                    try:
                        if progress:
                            progress(n, len(rows), f"{row['name']}: key frames")
                        kf = VF.extract_keyframes(path, o["keyframe_method"], o["interval"], o["max_frames"], cancelled)
                        if kf["frames"]:
                            store_keyframes(case, row, kf, actor)
                            stats["keyframed"] += 1
                        case.db.commit()
                    except case_jobs.Cancelled:
                        raise
                    except Exception as e:  # noqa: BLE001
                        stats["errors"].append({"item_id": iid, "stage": "keyframes",
                                                "error": f"{type(e).__name__}: {e}"[:300]})
                if do_t:
                    def seg_progress(at, dur, _n=n, _name=row["name"]):
                        if progress:
                            progress(_n, len(rows), f"{_name}: transcribing {T.fmt_ts(at)} / {T.fmt_ts(dur)}")
                    try:
                        audio, ainfo = T.decode_audio(path)
                    except ValueError as e:
                        stats["no_audio"] += 1
                        stats["errors"].append({"item_id": iid, "stage": "decode", "error": str(e)[:300]})
                        continue
                    try:
                        res = T.transcribe_audio(audio, o["model"], o["language"], o["threads"],
                                                 progress=seg_progress, cancelled=cancelled,
                                                 duration=ainfo["duration"], candidates=o["candidates"])
                    except T.Cancelled:
                        raise case_jobs.Cancelled()
                    res.update(decoder=ainfo["decoder"], audio_codec=ainfo.get("codec"),
                               truncated=bool(ainfo.get("truncated")))
                    store_transcript(case, row, res, actor)
                    case.db.commit()
                    stats["transcribed"] += 1
                    stats["audio_seconds"] += res.get("duration") or 0
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    stats["secs"] = round(time.monotonic() - t0, 2)
    stats["audio_seconds"] = round(stats["audio_seconds"], 1)
    stats["errors"] = stats["errors"][:200]
    return stats


def run_job(case_path: str, job_id: int, item_ids: list[int] | None, o: dict, actor: str | None):
    with _RUN_LOCK:
        case = Case(case_path)
        try:
            if case_jobs._cancelled(case, job_id):
                return
            case_jobs._start(case, job_id, "prepare")
            cancelled = lambda: case_jobs._cancelled(case, job_id)  # noqa: E731
            if o["transcribe"] and not T.find_model(o["model"]):
                if not o["download"]:
                    raise T.TranscribeUnavailable(f"Speech model whisper-{o['model']} is not downloaded; download it "
                                                  "first (Transcripts > Download model)")
                case.job_update(job_id, phase="download", message=f"downloading whisper-{o['model']}")
                _download(case, job_id, o["model"], actor, cancelled)
            if o["transcribe"] and not T.engine_info():
                raise T.TranscribeUnavailable("faster-whisper is not installed")
            rows = _media_rows(case.db, item_ids)
            case.job_update(job_id, phase="transcribe", done=0, total=len(rows),
                            message=f"{len(rows)} audio/video item(s)")
            last = [0.0]

            def progress(done, total, msg):
                if time.time() - last[0] > 0.7:
                    last[0] = time.time()
                    case.job_update(job_id, done=done, total=total, message=msg[:300])

            stats = process_items(case, rows, o, actor, progress, cancelled)
            msg = (f"{stats['transcribed']} transcribed, {stats['keyframed']} video(s) with key frames, "
                   f"{stats['skipped']} already done" + (f", {stats['failed'] + stats['no_audio']} not readable / no "
                                                          "audio" if stats['failed'] + stats['no_audio'] else ""))
            case.audit("transcript.run", actor=actor, detail={"job_id": job_id, **{k: v for k, v in o.items()},
                                                              **{k: v for k, v in stats.items() if k != "errors"},
                                                              "errors": len(stats["errors"])})
            case.job_update(job_id, status="done", phase="done", done=len(rows), total=len(rows), result=stats,
                            finished_at=time.time(), message=msg)
        except BaseException as exc:  # noqa: BLE001
            try:
                case.db.rollback()
            except Exception:  # noqa: BLE001
                pass
            case_jobs._fail(case_path, job_id, exc)
        finally:
            case.close()


def _download(case: Case, job_id: int, name: str, actor, cancelled):
    last = [0.0]

    def prog(done, total):
        if time.time() - last[0] > 0.7:
            last[0] = time.time()
            case.job_update(job_id, done=done, total=total, message=f"downloading whisper-{name}: "
                                                                     f"{done / 1e6:.0f} / {total / 1e6:.0f} MB")
    try:
        d = T.download_model(name, prog, cancelled)
    except T.Cancelled:
        raise case_jobs.Cancelled()
    case.audit("transcript.model_download", actor=actor,
               detail={"model": f"whisper-{name}", "repo": T.MODELS[name]["repo"],
                       "revision": T.MODELS[name]["revision"], "sha256": T.MODELS[name]["files"][0][2], "path": d})
    return d


def run_download_job(case_path: str, job_id: int, name: str, actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "download")
        d = _download(case, job_id, name, actor, lambda: case_jobs._cancelled(case, job_id))
        case.job_update(job_id, status="done", phase="done", result={"model": name, "path": d},
                        finished_at=time.time(), message=f"whisper-{name} downloaded and verified")
    except BaseException as exc:  # noqa: BLE001
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


# ====================================================================== ingest hook
def on_ingest_finalise(case, actor):
    """Restore transcript blocks removed by a re-analysis; with ingest option transcribe=true, transcribe the audio
    and video of the evidence being ingested (slow: off by default)."""
    out = {}
    n = restore_blocks(case)
    if n:
        out["restored"] = n
    r = case.db.execute("SELECT id, params FROM jobs WHERE kind='ingest' AND status='running' "
                        "ORDER BY id DESC LIMIT 1").fetchone()
    params = (_jl(r[1], {}) if r else {}) or {}
    ev = params.get("evidence_id")
    e = case.db.execute("SELECT options FROM evidence WHERE id=?", (ev,)).fetchone() if ev is not None else None
    opts = (_jl(e[0], {}) if e else {}) or {}
    if not opts.get("transcribe") or params.get("reprocess") or params.get("reparse"):
        return out or None
    from analyser.ingest.speed import is_deferred   # two-phase processing: transcription runs in phase 2
    if is_deferred(case.db, ev):
        out["deferred"] = "phase 2 (deep processing)"
        return out
    o = _opts({"model": opts.get("transcribe_model"), "language": opts.get("transcribe_language"),
               "threads": opts.get("transcribe_threads"), "keyframes": opts.get("keyframes", True)})
    if not T.find_model(o["model"]) or not T.engine_info() or not T.decoder_name():
        out["skipped"] = T.capabilities().get("hint") or "speech-to-text unavailable"
        return out
    ids = [x[0] for x in case.db.execute("SELECT id FROM items WHERE evidence_id=?", (ev,))] if ev else None
    rows = _media_rows(case.db, ids)
    with _RUN_LOCK:
        out.update(process_items(case, rows, o, actor))
    return out


# ====================================================================== API
@router.get("/cases/{c}/transcripts/status")
def status(c: str, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        con = case.db
        media = con.execute(f"SELECT COUNT(*), SUM(CASE WHEN i.category='Video' OR i.mime LIKE 'video/%' THEN 1 ELSE 0 "
                            f"END) FROM items i WHERE i.is_dir=0 AND {_MEDIA_SQL}").fetchone()
        done = con.execute("SELECT COUNT(*), COALESCE(SUM(duration),0) FROM transcripts").fetchone()
        kf = con.execute("SELECT COUNT(DISTINCT item_id) FROM video_keyframes").fetchone()[0]
        job = con.execute("SELECT id, status, phase, done, total, message FROM jobs WHERE kind='transcribe' "
                          "ORDER BY id DESC LIMIT 1").fetchone()
    return {**T.capabilities(), "media_items": media[0] or 0, "video_items": media[1] or 0,
            "transcribed": done[0], "audio_seconds": round(done[1] or 0, 1), "keyframed": kf,
            "job": ({"id": job[0], "status": job[1], "phase": job[2], "done": job[3], "total": job[4],
                     "message": job[5]} if job else None)}


def _guard(case: Case) -> None:
    if case.db.execute("SELECT 1 FROM jobs WHERE kind='ingest' AND status IN ('queued','running')").fetchone():
        raise HTTPException(409, "Processing is running in this case; start transcription when it has finished")


@router.post("/cases/{c}/transcripts/models/{name}/download")
def download(c: str, name: str, request: Request):
    if name not in T.MODELS:
        raise HTTPException(404, f"Unknown model {name!r}")
    st = state_of(request)
    with st.rw(c) as case:
        job_id = case.job_create("model_download", {"model": name})
        path = case.path
    st.start_job_thread(path, job_id, run_download_job, path, job_id, name, actor_of(request))
    return {"job_id": job_id}


@router.post("/cases/{c}/transcripts/run")
def run(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    o = _opts(body)
    st = state_of(request)
    ids = None
    with st.rw(c) as case:
        _guard(case)
        if isinstance(body.get("item_ids"), list):
            try:
                ids = sorted({int(x) for x in body["item_ids"]})
            except (TypeError, ValueError):
                raise HTTPException(400, "item_ids must be integers")
        elif isinstance(body.get("filter"), dict):
            from analyser.api.search import matching_ids
            try:
                ids = matching_ids(case.db, body["filter"])
            except Exception as e:  # noqa: BLE001 - QueryError
                raise HTTPException(400, f"Bad filter: {e}")
        rows = _media_rows(case.db, ids)
        if not rows:
            raise HTTPException(400, "No audio or video items in the selection")
        if o["transcribe"] and not o["download"] and not T.find_model(o["model"]):
            raise HTTPException(409, f"Speech model whisper-{o['model']} is not downloaded yet")
        running = case.db.execute("SELECT id FROM jobs WHERE kind='transcribe' AND status IN ('queued','running') "
                                  "ORDER BY id DESC LIMIT 1").fetchone()
        path = case.path
        if running and (path, running[0]) in st.live_jobs:
            raise HTTPException(409, f"A transcription job is already running (job {running[0]})")
        sel = [r["id"] for r in rows]
        job_id = case.job_create("transcribe", {**o, "items": len(sel), "item_ids": sel[:5000]})
        case.audit("transcript.run.start", actor=actor_of(request), detail={"job_id": job_id, "items": len(sel), **o})
    st.start_job_thread(path, job_id, run_job, path, job_id, sel, o, actor_of(request))
    return {"job_id": job_id, "items": len(sel)}


def _terms(q: str | None) -> list[str]:
    if not q:
        return []
    q = re.sub(r"\b(AND|OR|NOT|NEAR)\b", " ", q)
    q = re.sub(r"\w+:\S+", " ", q)                 # field filters (has:, ext:, ...)
    out = []
    for t in re.findall(r"[^\s\"()*~^+\-]+", q):
        t = t.strip().lower()
        if len(t) >= 2 and t not in out:
            out.append(t)
    return out[:20]


@router.get("/cases/{c}/items/{iid}/transcript")
def get_transcript(c: str, iid: int, request: Request, q: str | None = None):
    st = state_of(request)
    with st.ro(c) as case:
        con = case.db
        row = _item_row(con, iid)
        kind = T.is_media(row["ext"], row["mime"], row["category"])
        t = con.execute("SELECT * FROM transcripts WHERE item_id=?", (iid,)).fetchone()
        segs = [dict(r) for r in con.execute(
            'SELECT seq, start, "end" AS "end", text, avg_logprob, no_speech_prob, confidence, script, flag, '
            "text_start, text_end FROM transcript_segments WHERE item_id=? ORDER BY seq", (iid,))]
        kfs = [{"seq": r[0], "t": r[1], "width": r[2], "height": r[3], "score": r[4], "method": r[5]}
               for r in con.execute("SELECT seq, t, width, height, score, method FROM video_keyframes WHERE item_id=? "
                                    "ORDER BY seq", (iid,))]
        indexed = None
        if t is not None:
            f = con.execute("SELECT content FROM fts_items WHERE rowid=?", (iid,)).fetchone()
            indexed = bool(f and f[0] and HEAD in f[0])
    terms = _terms(q)
    hits = [s["seq"] for s in segs if terms and any(x in s["text"].lower() for x in terms)]
    tr = None
    if t is not None:
        tr = {k: t[k] for k in t.keys() if k not in ("detail",)}
        tr["detail"] = _jl(t["detail"], {})
        tr["stale"] = bool(t["item_sha256"] and row["sha256"] and t["item_sha256"] != row["sha256"])
        tr["indexed"] = indexed
    return {"item_id": iid, "media": kind, "notice": T.NOTICE, "derived": True, "transcript": tr, "segments": segs,
            "keyframes": kfs, "terms": terms, "hits": hits}


@router.get("/cases/{c}/items/{iid}/keyframes/{seq}")
def keyframe(c: str, iid: int, seq: int, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        r = case.db.execute("SELECT sha256 FROM video_keyframes WHERE item_id=? AND seq=?", (iid, seq)).fetchone()
        if r is None or not case.cas.has(r[0]):
            raise HTTPException(404, "No such key frame")
        data = case.cas.read(r[0])
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400",
                                                            "X-Derived": "video-keyframe"})
