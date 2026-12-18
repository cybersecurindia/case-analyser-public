"""Offline machine translation of evidence text (Indian languages -> English; optional English -> Hindi).

"Machine translation — not a certified translation": every response, report block and export carries DISCLAIMER.
Translations are DERIVED data (schema_translations.sql): stored per item text or per chat message (artifact) with the
source languages (detected per sentence), the models used (name, version, SHA-256, licence), the sentence alignment
(source offsets <-> translation offsets), created_at / created_by and the job. Original item data is never changed;
the English text is additionally indexed so English searches find translated Hindi text:
  * fts_translations (own table, rowid = translations.id) - "matched in translation" + translation-only search;
  * an invisible-delimited block appended to the item's fts_items.meta column (and the message's fts_artifacts.body)
    so the normal search (all fields, or `meta:`) finds it. The block is rebuilt from the translations table at any
    time (sync_fts) - e.g. after a re-process rewrote the item's index row.

Engine / models / licence guard: analyser/extract/translate.py.

API
  GET  /translations/capabilities                    engine, models (allow-list, licences, installed), disclaimer
  POST /translations/models/{id}/install             download (pinned SHA-256) + install in the background
  POST /translations/models/{id}/import {path}       install from a local .argosmodel (offline machines)
  GET  /translations/models/{id}/progress            install progress
  POST /cases/{c}/translations/run                   job: {item_ids?, artifact_ids?, conversation_key?, search?,
                                                     target_lang='en', source_lang='auto', threads?, force?}
                                                     -> {job_id}; progress / cancel via the standard jobs API
  GET  /cases/{c}/items/{id}/translation             current translation of the item text (+ source, alignment)
  GET  /cases/{c}/items/{id}/translations/messages   current translations of the item's chat messages
  GET  /cases/{c}/translations/artifacts?ids=        {artifact_id: translation} (chat bubbles)
  GET  /cases/{c}/conversations/{key}/translations   {artifact_id: translation} for a whole conversation
  POST /cases/{c}/translations/matches {q, item_ids} which items matched the query in their translation (+snippet)
  GET  /cases/{c}/translations?q=&page=              list / search translations
  GET  /cases/{c}/translations/{tid}/export          plain-text export with the disclaimer header

Processing option ``translate`` (default OFF): when an evidence was added with ``translate: true``, the ingest
finalise hook translates its items whose language needs translation (and re-translates stale ones after a re-process),
provided the engine and a model for the language are installed; otherwise it records why nothing was done.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.case import Case
from analyser.extract import translate as T

router = APIRouter()

DISCLAIMER = T.DISCLAIMER
MAX_SOURCE_CHARS = 200_000          # per item text (rest marked truncated)
MAX_TARGETS = 20_000                # per job
MAX_FTS_BLOCK = 1_000_000
FTS_OPEN, FTS_CLOSE = "\n\u2063", "\u2063"    # invisible separators around the translation block in fts meta/body
_BLOCK = re.compile("\n\u2063.*?\u2063", re.S)
TARGETS = ("en", "hi")


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _engine_str() -> str | None:
    e = T.engine_info()
    return f"ctranslate2 {e['version']} / sentencepiece {e['sentencepiece']}" if e else None


# ------------------------------------------------------------------ sources
def item_text(con, iid: int) -> str:
    r = con.execute("SELECT content FROM fts_items WHERE rowid=?", (iid,)).fetchone()
    return (r[0] if r else None) or ""


def message_text(data: dict) -> str:
    return str(data.get("text") or "")


def _chat_artifacts(con, iid: int) -> list[int]:
    return [r[0] for r in con.execute("SELECT id FROM artifacts WHERE item_id=? AND type='chat.message' ORDER BY id",
                                      (iid,))]


# ------------------------------------------------------------------ fts sync
def _strip(s: str | None) -> str:
    return _BLOCK.sub("", s or "")


def sync_item_fts(con, iid: int) -> None:
    """Rebuild the translation block of one item's fts_items.meta from its current translations."""
    r = con.execute("SELECT name, content, meta FROM fts_items WHERE rowid=?", (iid,)).fetchone()
    if r is None:
        return
    texts = [t for (t,) in con.execute("SELECT text FROM translations WHERE item_id=? AND superseded=0 "
                                       "ORDER BY artifact_id IS NOT NULL, artifact_id", (iid,)) if t]
    block = "\n".join(texts)[:MAX_FTS_BLOCK]
    meta = _strip(r[2]) + (FTS_OPEN + block + FTS_CLOSE if block else "")
    if meta != (r[2] or ""):
        con.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                    (iid, r[0], r[1], meta))


def sync_artifact_fts(con, aid: int) -> None:
    r = con.execute("SELECT title, body FROM fts_artifacts WHERE rowid=?", (aid,)).fetchone()
    if r is None:
        return
    t = con.execute("SELECT text FROM translations WHERE artifact_id=? AND superseded=0 ORDER BY id DESC LIMIT 1",
                    (aid,)).fetchone()
    body = _strip(r[1]) + (FTS_OPEN + t[0] + FTS_CLOSE if t and t[0] else "")
    if body != (r[1] or ""):
        con.execute("INSERT OR REPLACE INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, r[0], body))


def sync_fts(con, missing_only: bool = True) -> int:
    """Re-add translation blocks lost when an index row was rewritten (re-process). Returns rows fixed."""
    n = 0
    sql = ("SELECT DISTINCT t.item_id FROM translations t JOIN fts_items f ON f.rowid = t.item_id "
           "WHERE t.superseded = 0" + (" AND instr(f.meta, char(8291)) = 0" if missing_only else ""))
    for (iid,) in con.execute(sql).fetchall():
        sync_item_fts(con, iid)
        n += 1
    sql = ("SELECT DISTINCT t.artifact_id FROM translations t JOIN fts_artifacts f ON f.rowid = t.artifact_id "
           "WHERE t.superseded = 0" + (" AND instr(f.body, char(8291)) = 0" if missing_only else ""))
    for (aid,) in con.execute(sql).fetchall():
        sync_artifact_fts(con, aid)
        n += 1
    return n


# ------------------------------------------------------------------ store
def store(con, item_id: int, artifact_id: int | None, source: str, tr: T.DocTranslation, target: str,
          actor: str | None, job_id: int | None, truncated: bool) -> int:
    chars: dict[str, int] = {}          # main source language: most characters among non-target sentences
    for sg in tr.segments:
        if sg.lang and sg.status != "copied":
            base = "hi" if sg.lang == "hi-Latn" else sg.lang
            chars[base] = chars.get(base, 0) + (sg.e - sg.s)
    main = max(chars.items(), key=lambda kv: kv[1])[0] if chars else None
    if artifact_id is None:
        old = [r[0] for r in con.execute("SELECT id FROM translations WHERE item_id=? AND artifact_id IS NULL AND "
                                         "target_lang=? AND superseded=0", (item_id, target))]
    else:
        old = [r[0] for r in con.execute("SELECT id FROM translations WHERE artifact_id=? AND target_lang=? AND "
                                         "superseded=0", (artifact_id, target))]
    for o in old:
        con.execute("UPDATE translations SET superseded=1 WHERE id=?", (o,))
        con.execute("DELETE FROM fts_translations WHERE rowid=?", (o,))
    cur = con.execute(
        "INSERT INTO translations(item_id, artifact_id, field, source_langs, source_lang, target_lang, source_sha256, "
        "source_chars, truncated, text, segments, models, engine, status, seconds, job_id, created_at, created_by) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (item_id, artifact_id, "content" if artifact_id is None else "message", json.dumps(tr.source_langs), main,
         target, _sha(source), len(source), int(truncated), tr.text,
         json.dumps([s.as_dict() for s in tr.segments], ensure_ascii=False), json.dumps(tr.models), _engine_str(),
         tr.status, tr.seconds, job_id, time.time(), actor))
    tid = cur.lastrowid
    con.execute("INSERT INTO fts_translations(rowid, text) VALUES (?,?)", (tid, tr.text))
    if artifact_id is not None:
        sync_artifact_fts(con, artifact_id)
    sync_item_fts(con, item_id)
    return tid


def _row(con, r, with_source: bool = True) -> dict:
    d = {"id": r["id"], "item_id": r["item_id"], "artifact_id": r["artifact_id"], "field": r["field"],
         "source_lang": r["source_lang"], "source_langs": jloads(r["source_langs"], []), "target_lang": r["target_lang"],
         "text": r["text"], "segments": jloads(r["segments"], []), "models": jloads(r["models"], []),
         "engine": r["engine"], "status": r["status"], "seconds": r["seconds"], "job_id": r["job_id"],
         "created_at": iso(r["created_at"]), "created_by": r["created_by"], "source_sha256": r["source_sha256"],
         "source_chars": r["source_chars"], "truncated": bool(r["truncated"]), "disclaimer": DISCLAIMER,
         "derived": True}
    if with_source:
        if r["artifact_id"] is None:
            src = item_text(con, r["item_id"])
        else:
            a = con.execute("SELECT data FROM artifacts WHERE id=?", (r["artifact_id"],)).fetchone()
            src = message_text(jloads(a[0], {}) or {}) if a else ""
        if len(src) > MAX_SOURCE_CHARS and r["truncated"]:
            src = src[:MAX_SOURCE_CHARS]
        d["stale"] = _sha(src) != r["source_sha256"]
        d["source"] = src
    return d


def current(con, item_id: int | None = None, artifact_id: int | None = None, target: str | None = None):
    if artifact_id is not None:
        sql, p = "SELECT * FROM translations WHERE artifact_id=? AND superseded=0", [artifact_id]
    else:
        sql, p = "SELECT * FROM translations WHERE item_id=? AND artifact_id IS NULL AND superseded=0", [item_id]
    if target:
        sql += " AND target_lang=?"
        p.append(target)
    return con.execute(sql + " ORDER BY id DESC LIMIT 1", p).fetchone()


# ------------------------------------------------------------------ job
def _targets(con, params: dict) -> list[tuple[int, int | None]]:
    """[(item_id, artifact_id|None)] - items with chat messages are translated message by message."""
    out: list[tuple[int, int | None]] = []
    seen = set()

    def add(t):
        if t not in seen:
            seen.add(t)
            out.append(t)
    arts = [int(a) for a in (params.get("artifact_ids") or [])]
    if params.get("conversation_key"):
        from analyser.features.conversations import _conversation, conversation_ids
        conv = _conversation(con, params["conversation_key"])
        arts += conversation_ids(con, conv)
    for part in chunks(arts):
        for aid, iid in con.execute(f"SELECT id, item_id FROM artifacts WHERE id IN ({qmarks(len(part))})", part):
            add((iid, aid))
    for iid in [int(i) for i in (params.get("item_ids") or [])]:
        msgs = _chat_artifacts(con, iid)
        if msgs:
            for aid in msgs:
                add((iid, aid))
        else:
            add((iid, None))
    return out[:MAX_TARGETS]


def translate_targets(case: Case, targets: list[tuple[int, int | None]], target: str = "en",
                      source_lang: str | None = None, threads: int | None = None, force: bool = False,
                      actor: str | None = None, job_id: int | None = None, progress=None, cancelled=None) -> dict:
    con = case.db
    res = {"targets": len(targets), "translated": 0, "skipped_current": 0, "no_foreign_text": 0, "partial": 0,
           "no_model_langs": [], "chars": 0, "seconds": 0.0, "translation_ids": []}
    missing: set[str] = set()
    t0 = time.perf_counter()
    for k, (iid, aid) in enumerate(targets):
        if cancelled and cancelled():
            raise case_jobs.Cancelled()
        if aid is None:
            src = item_text(con, iid)
            lang = (con.execute("SELECT lang FROM items WHERE id=?", (iid,)).fetchone() or [None])[0]
        else:
            a = con.execute("SELECT data FROM artifacts WHERE id=?", (aid,)).fetchone()
            src = message_text(jloads(a[0], {}) or {}) if a else ""
            lang = None
        truncated = len(src) > MAX_SOURCE_CHARS
        if truncated:
            src = src[:MAX_SOURCE_CHARS]
        if not src.strip():
            res["no_foreign_text"] += 1
        else:
            cur = current(con, iid if aid is None else None, aid, target)
            if cur is not None and not force and cur["source_sha256"] == _sha(src) and cur["status"] == "ok":
                res["skipped_current"] += 1
            else:
                try:
                    tr = T.translate_text(src, target, doc_lang=lang, source_lang=source_lang, threads=threads,
                                          cancelled=cancelled)
                except T.TranslateError as e:
                    if "cancelled" in str(e):
                        raise case_jobs.Cancelled()
                    raise
                missing.update(tr.untranslated_langs)
                if tr.status == "none":
                    res["no_foreign_text"] += 1
                else:
                    tid = store(con, iid, aid, src, tr, target, actor, job_id, truncated)
                    res["translated"] += 1
                    res["chars"] += tr.chars
                    res["partial"] += tr.status == "partial"
                    if len(res["translation_ids"]) < 2000:
                        res["translation_ids"].append(tid)
        if progress and (k % 5 == 4 or k == len(targets) - 1):
            progress(k + 1, len(targets))
            con.commit()
    res["no_model_langs"] = sorted(missing)
    res["seconds"] = round(time.perf_counter() - t0, 2)
    return res


def run_job(case_path: str, job_id: int, actor: str | None, params: dict):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "translate")
        targets = _targets(case.db, params)
        case.job_update(job_id, total=len(targets), done=0, message=f"Translating {len(targets)} text(s)")
        target = params.get("target_lang") or "en"
        res = translate_targets(
            case, targets, target, params.get("source_lang"), params.get("threads"), bool(params.get("force")),
            actor, job_id, progress=lambda d, t: case.job_update(job_id, done=d, total=t, commit=False),
            cancelled=lambda: case_jobs._cancelled(case, job_id))
        detail = {k: v for k, v in res.items() if k != "translation_ids"}
        detail.update(job_id=job_id, target_lang=target, translation_ids=res["translation_ids"][:500],
                      scope={k: params.get(k) for k in ("conversation_key", "search_q") if params.get(k)},
                      disclaimer=DISCLAIMER)
        case.audit("translation.run", actor, None, detail)
        case.db.commit()
        msg = (f"Machine translation: {res['translated']} text(s) translated, {res['skipped_current']} already "
               f"current, {res['no_foreign_text']} without text to translate in {res['seconds']} s")
        if res["no_model_langs"]:
            msg += f"; no model installed for: {', '.join(T.LANG_NAMES.get(x, x) for x in res['no_model_langs'])}"
        case.job_update(job_id, status="done", phase="done", result=detail, finished_at=time.time(), message=msg)
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
            if isinstance(exc, case_jobs.Cancelled):
                case.audit("translation.cancelled", actor, None, {"job_id": job_id})
                case.db.commit()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


# ------------------------------------------------------------------ ingest hook (processing option `translate`)
def on_ingest_finalise(case, actor):
    con = case.db
    fixed = sync_fts(con)
    evs = []
    for ev_id, opts in con.execute("SELECT id, options FROM evidence"):
        o = jloads(opts, {}) or {}
        if o.get("translate"):
            evs.append(ev_id)
    from analyser.ingest.speed import deferred_evidence   # two-phase processing: translation runs in phase 2
    held = deferred_evidence(con)
    evs = [e for e in evs if e not in held]
    if not evs:
        return {"fts_resynced": fixed} if fixed else None
    if not T.engine_info():
        r = {"skipped": "translation engine not installed", "evidence": evs}
        case.audit("translation.auto.skipped", actor, None, r)
        return r
    if not T.installed_models():
        r = {"skipped": "no translation model installed", "evidence": evs}
        case.audit("translation.auto.skipped", actor, None, r)
        return r
    langs = [x for x in T.INDIAN]
    ids = []
    for part in chunks(evs):
        ids += [r[0] for r in con.execute(
            f"SELECT id FROM items WHERE evidence_id IN ({qmarks(len(part))}) AND is_dir=0 AND "
            f"(lang IN ({qmarks(len(langs))}) OR category = 'Chat') ORDER BY id", (*part, *langs))]
    targets = _targets(con, {"item_ids": ids})
    res = translate_targets(case, targets, "en", None, None, False, actor or "processing", None)
    detail = {k: v for k, v in res.items() if k != "translation_ids"}
    detail.update(trigger="ingest", evidence=evs, disclaimer=DISCLAIMER)
    case.audit("translation.run", actor, None, detail)
    return detail


# ------------------------------------------------------------------ model install (app level)
_INSTALL: dict[str, dict] = {}
_ILOCK = threading.Lock()


def _install_worker(mid: str, actor: str | None, path: str | None):
    st = _INSTALL[mid]
    try:
        if path:
            rec = T.install_package(mid, path, actor)
        else:
            rec = T.download_model(mid, progress=lambda d, t: st.update(done=d, total=t), actor=actor)
        st.update(status="done", sha256=rec["sha256"], finished_at=time.time())
    except Exception as e:  # noqa: BLE001
        st.update(status="failed", error=f"{type(e).__name__}: {e}", finished_at=time.time())


def _start_install(mid: str, actor: str | None, path: str | None = None) -> dict:
    try:
        e = T.check_allowed(mid)
    except T.LicenceRefused as ex:
        raise HTTPException(403, str(ex))
    if not path and not e.get("sha256"):
        raise HTTPException(409, f"{mid} has no pinned SHA-256 in this build and cannot be downloaded")
    with _ILOCK:
        st = _INSTALL.get(mid)
        if st and st.get("status") == "running":
            return st
        st = {"id": mid, "status": "running", "done": 0, "total": e.get("size") or 0, "started_at": time.time()}
        _INSTALL[mid] = st
    threading.Thread(target=_install_worker, args=(mid, actor, path), daemon=True, name=f"mt-install-{mid}").start()
    return st


@router.get("/translations/capabilities")
def translation_capabilities():
    cap = T.capabilities()
    for m in cap["models"]:
        st = _INSTALL.get(m["id"])
        if st:
            m["install"] = st
    return cap


@router.post("/translations/models/{mid}/install")
def install_model(mid: str, request: Request):
    return _start_install(mid, actor_of(request))


@router.post("/translations/models/{mid}/import")
def import_model(mid: str, request: Request, body: dict = Body(default={})):
    path = str(body.get("path") or "")
    if not path or not os.path.isfile(path):
        raise HTTPException(400, "path must name a local .argosmodel file")
    return _start_install(mid, actor_of(request), path)


@router.get("/translations/models/{mid}/progress")
def install_progress(mid: str):
    st = _INSTALL.get(mid)
    if st is None:
        if mid not in T.CATALOG:
            raise HTTPException(404, "Unknown model")
        return {"id": mid, "status": "installed" if T.model_status(mid)["installed"] else "idle"}
    return st


# ------------------------------------------------------------------ case API
@router.post("/cases/{c}/translations/run")
def run_translation(c: str, request: Request, body: dict = Body(default={})):
    target = str(body.get("target_lang") or "en")
    if target not in TARGETS:
        raise HTTPException(400, "target_lang must be 'en' or 'hi'")
    if not T.engine_info():
        raise HTTPException(409, "The translation engine is not installed (pip install ctranslate2 sentencepiece)")
    if not T.installed_models():
        raise HTTPException(409, "No translation model is installed - install one under Settings › Translation")
    src = body.get("source_lang") or "auto"
    if src != "auto" and src not in T.LANG_NAMES:
        raise HTTPException(400, f"Unknown source language: {src}")
    threads = body.get("threads")
    if threads is not None:
        threads = max(1, min(int(threads), os.cpu_count() or 1))
    params = {"item_ids": [int(x) for x in (body.get("item_ids") or [])][:MAX_TARGETS],
              "artifact_ids": [int(x) for x in (body.get("artifact_ids") or [])][:MAX_TARGETS],
              "conversation_key": body.get("conversation_key") or None, "target_lang": target,
              "source_lang": None if src == "auto" else src, "threads": threads, "force": bool(body.get("force")),
              "actor": actor_of(request)}
    st = state_of(request)
    search = body.get("search")
    if search:
        from analyser.api.search import QueryError, matching_ids
        with st.ro(c) as case:
            try:
                params["item_ids"] += matching_ids(case.db, dict(search), limit=MAX_TARGETS)
            except QueryError as e:
                raise HTTPException(400, str(e))
        params["search_q"] = str(search.get("q") or "")[:500]
    if not (params["item_ids"] or params["artifact_ids"] or params["conversation_key"]):
        raise HTTPException(400, "Nothing to translate: give item_ids, artifact_ids, conversation_key or search")
    with st.rw(c) as case:
        if params["conversation_key"]:
            from analyser.features.conversations import _conversation
            _conversation(case.db, params["conversation_key"])     # 404 for an unknown conversation
        job_id = case.job_create("translate", params)
        case.audit("translation.request", params["actor"], None,
                   {"job_id": job_id, "items": len(params["item_ids"]), "artifacts": len(params["artifact_ids"]),
                    "conversation_key": params["conversation_key"], "target_lang": target, "threads": threads})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, params["actor"], params)
    return {"job_id": job_id, "disclaimer": DISCLAIMER}


@router.get("/cases/{c}/items/{iid}/translation")
def item_translation(c: str, iid: int, request: Request, target: str | None = None):
    with state_of(request).ro(c) as case:
        con = case.db
        it = con.execute("SELECT id, lang, category FROM items WHERE id=?", (iid,)).fetchone()
        if it is None:
            raise HTTPException(404, "Item not found")
        r = current(con, iid, None, target)
        n_msgs = con.execute("SELECT COUNT(*) FROM artifacts WHERE item_id=? AND type='chat.message'",
                             (iid,)).fetchone()[0]
        n_tr = con.execute("SELECT COUNT(*) FROM translations WHERE item_id=? AND artifact_id IS NOT NULL AND "
                           "superseded=0", (iid,)).fetchone()[0]
        out = {"item_id": iid, "lang": it["lang"], "lang_name": T.LANG_NAMES.get(it["lang"] or ""),
               "needs_translation": T.needs_translation(it["lang"]), "disclaimer": DISCLAIMER,
               "disclaimer_long": T.DISCLAIMER_LONG, "translation": _row(con, r) if r else None,
               "chat_messages": n_msgs, "messages_translated": n_tr}
        if r is None:
            src = item_text(con, iid)
            out["source"] = src[:MAX_SOURCE_CHARS]
            out["source_truncated"] = len(src) > MAX_SOURCE_CHARS
        return out


def _art_map(con, aids: list[int]) -> dict:
    out = {}
    for part in chunks(aids):
        for r in con.execute(f"SELECT * FROM translations WHERE artifact_id IN ({qmarks(len(part))}) AND "
                             f"superseded=0 ORDER BY id", part):
            out[str(r["artifact_id"])] = _row(con, r)
    return out


@router.get("/cases/{c}/items/{iid}/translations/messages")
def item_message_translations(c: str, iid: int, request: Request, page: int = 1, page_size: int = 200):
    page_size = max(1, min(1000, page_size))
    with state_of(request).ro(c) as case:
        con = case.db
        total = con.execute("SELECT COUNT(*) FROM artifacts WHERE item_id=? AND type='chat.message'",
                            (iid,)).fetchone()[0]
        rows = con.execute("SELECT id, ts, data FROM artifacts WHERE item_id=? AND type='chat.message' "
                           "ORDER BY ts IS NULL, ts, id LIMIT ? OFFSET ?",
                           (iid, page_size, (max(1, page) - 1) * page_size)).fetchall()
        tr = _art_map(con, [r[0] for r in rows])
        msgs = []
        for aid, ts, data in rows:
            d = jloads(data, {}) or {}
            msgs.append({"artifact_id": aid, "ts": iso(ts), "sender": d.get("sender"), "chat": d.get("chat"),
                         "text": message_text(d), "lang": T.segment_lang(message_text(d)) if d.get("text") else None,
                         "translation": tr.get(str(aid))})
        return {"item_id": iid, "total": total, "page": page, "page_size": page_size, "items": msgs,
                "disclaimer": DISCLAIMER}


@router.get("/cases/{c}/translations/artifacts")
def artifact_translations(c: str, request: Request, ids: str = ""):
    aids = [int(x) for x in re.findall(r"\d+", ids)][:5000]
    with state_of(request).ro(c) as case:
        return {"disclaimer": DISCLAIMER, "items": _art_map(case.db, aids)}


@router.get("/cases/{c}/conversations/{key:path}/translations")
def conversation_translations(c: str, key: str, request: Request):
    from analyser.features.conversations import _conversation, conversation_ids
    with state_of(request).ro(c) as case:
        conv = _conversation(case.db, key)
        aids = conversation_ids(case.db, conv)
        m = _art_map(case.db, aids)
        return {"key": key, "messages": len(aids), "translated": len(m), "disclaimer": DISCLAIMER, "items": m}


def translation_matches(con, q: str, item_ids: list[int]) -> dict:
    """{item_id: snippet} for items whose CURRENT translation matches the search query (fts_translations)."""
    from analyser.api.search import QueryError, parse_query
    try:
        pq = parse_query(q or "")
    except QueryError:
        return {}
    expr = re.sub(r"\b(name|content|meta)\s*:\s*", "", pq.fts or "")
    if not expr or not item_ids:
        return {}
    out: dict = {}
    for part in chunks(item_ids):
        try:
            rows = con.execute(
                f"SELECT t.item_id, snippet(fts_translations, 0, '\x02', '\x03', '…', 20) FROM fts_translations f "
                f"JOIN translations t ON t.id = f.rowid WHERE fts_translations MATCH ? AND t.superseded = 0 "
                f"AND t.item_id IN ({qmarks(len(part))})", (expr, *part)).fetchall()
        except sqlite3.OperationalError:
            return out
        for iid, snip in rows:
            out.setdefault(iid, snip)
    return out


@router.post("/cases/{c}/translations/matches")
def matches(c: str, request: Request, body: dict = Body(default={})):
    ids = [int(x) for x in (body.get("item_ids") or [])][:2000]
    with state_of(request).ro(c) as case:
        m = translation_matches(case.db, str(body.get("q") or ""), ids)
    from analyser.api.search import snippet_html
    return {"disclaimer": DISCLAIMER, "matched_in": "translation",
            "items": {str(k): snippet_html(v) for k, v in m.items()}}


@router.get("/cases/{c}/translations")
def list_translations(c: str, request: Request, q: str | None = None, page: int = 1, page_size: int = 50,
                      item_id: int | None = None):
    page_size = max(1, min(500, page_size))
    w, p = ["t.superseded = 0"], []
    with state_of(request).ro(c) as case:
        con = case.db
        if item_id is not None:
            w.append("t.item_id = ?")
            p.append(item_id)
        src = "translations t"
        if q and q.strip():
            src = "fts_translations f JOIN translations t ON t.id = f.rowid"
            w.append("fts_translations MATCH ?")
            p.append(q.strip())
        try:
            total = con.execute(f"SELECT COUNT(*) FROM {src} WHERE {' AND '.join(w)}", p).fetchone()[0]
            rows = con.execute(f"SELECT t.*, i.name AS item_name FROM {src} JOIN items i ON i.id = t.item_id "
                               f"WHERE {' AND '.join(w)} ORDER BY t.id DESC LIMIT ? OFFSET ?",
                               (*p, page_size, (max(1, page) - 1) * page_size)).fetchall()
        except sqlite3.OperationalError as e:
            raise HTTPException(400, f"Invalid query: {e}")
        items = []
        for r in rows:
            d = _row(con, r, with_source=False)
            d.pop("segments", None)
            d["item_name"] = r["item_name"]
            d["text"] = (r["text"] or "")[:400]
            items.append(d)
        return {"total": total, "page": page, "page_size": page_size, "items": items, "disclaimer": DISCLAIMER}


def export_text(con, tid: int) -> str:
    r = con.execute("SELECT t.*, i.name AS item_name, i.vpath, i.sha256 FROM translations t JOIN items i "
                    "ON i.id = t.item_id WHERE t.id=?", (tid,)).fetchone()
    if r is None:
        raise LookupError(tid)
    models = jloads(r["models"], [])
    lines = [f"*** {T.DISCLAIMER_LONG} ***", "",
             f"Item: {r['item_name']} (item id {r['item_id']})", f"Path: {r['vpath']}", f"Item SHA-256: {r['sha256']}"]
    if r["artifact_id"]:
        lines.append(f"Message (artifact id): {r['artifact_id']}")
    lines += [f"Source language(s): {', '.join(T.LANG_NAMES.get(x, x) for x in jloads(r['source_langs'], []))}",
              f"Target language: {T.LANG_NAMES.get(r['target_lang'], r['target_lang'])}",
              f"Source text SHA-256: {r['source_sha256']}"]
    for m in models:
        lines.append(f"Model: {m.get('name')} {m.get('version')} ({m.get('licence')}), SHA-256 {m.get('sha256')}")
    lines += [f"Engine: {r['engine']}", f"Created: {iso(r['created_at'])} by {r['created_by'] or '-'}", "", "-" * 72, ""]
    src = item_text(con, r["item_id"]) if r["artifact_id"] is None else None
    if src is None:
        a = con.execute("SELECT data FROM artifacts WHERE id=?", (r["artifact_id"],)).fetchone()
        src = message_text(jloads(a[0], {}) or {}) if a else ""
    for sg in jloads(r["segments"], []):
        lines.append(f"[{sg.get('lang') or '?'}] {src[sg['s']:sg['e']]}")
        lines.append(f"[{r['target_lang']}] {sg.get('t') or '(not translated: ' + str(sg.get('status')) + ')'}")
        lines.append("")
    lines.append(f"*** {T.DISCLAIMER} ***")
    return "\n".join(lines)


@router.get("/cases/{c}/translations/{tid}/export")
def export_translation(c: str, tid: int, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        try:
            txt = export_text(case.db, tid)
        except LookupError:
            raise HTTPException(404, "Translation not found")
        path = case.path
    st.audit(path, "translation.export", actor_of(request), str(tid), {"disclaimer": DISCLAIMER})
    return Response(txt.encode("utf-8"), media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="translation-{tid}.txt"'})


# ------------------------------------------------------------------ reports
def report_blocks(con, item_id: int) -> list[dict]:
    """Report-model blocks (see analyser/features/report_render) for an item's current translation, always headed
    by the disclaimer. Empty list when the item has no translation."""
    r = current(con, item_id, None)
    if r is None:
        return []
    d = _row(con, r)
    models = ", ".join(f"{m.get('name')} {m.get('version')}" for m in d["models"]) or "-"
    blocks = [{"t": "note", "tone": "warn", "text": T.DISCLAIMER_LONG},
              {"t": "excerpt", "text": d["text"], "caption": f"{DISCLAIMER} · {models}",
               "lines": [{"k": "Source language", "v": T.LANG_NAMES.get(d["source_lang"] or "", d["source_lang"] or "-")},
                         {"k": "Model", "v": models},
                         {"k": "Source SHA-256", "v": d["source_sha256"], "mono": True},
                         {"k": "Created", "v": f"{d['created_at']} by {d['created_by'] or '-'}"}]}]
    if d.get("stale"):
        blocks.append({"t": "note", "tone": "warn", "text": "The item's text changed after this translation was made."})
    return blocks
