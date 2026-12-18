"""Offline AI assistant (OPTIONAL investigative aid; docs/validation/assistant.md).

AI-GENERATED — NOT EVIDENCE. A local language model (analyser/extract/llm.py) drafts a summary or an answer from
passages of the case that are retrieved and numbered [S1], [S2] ...; the model must end every sentence with the
labels it relies on. Afterwards every sentence is checked here (``verify``):

  * it must cite at least one label that was actually given to the model, and the cited items / artifacts must exist;
  * text it puts in quotation marks must occur in a cited passage (normalised case / whitespace);
  * numbers it states (amounts, phone numbers, dates written with digits) must occur in a cited passage;
  * most of its content words must occur in the cited passages (lexical support score).

Sentences failing a check are FLAGGED with the reason and are not part of the "checked answer"; the UI shows them
struck through. The check is lexical: it catches invented citations, numbers and quotes, but cannot prove that a
paraphrase is a fair reading - the examiner must read the cited items. Nothing here tags items, creates findings or
changes item data; the examiner can save a checked answer as a note labelled "AI-generated summary".

Every run is stored with the exact prompt, the raw model output, the model id + SHA-256 and every generation
parameter (temperature 0, top_k 1, fixed seed, context size, threads, engine version) and audited
(assistant.request / assistant.run / assistant.note.* / assistant.export).

Retrieval for questions: SQLite FTS5 (bm25) over item text, names, metadata (incl. machine translations, so an English
question finds translated Hindi text) and artifacts (chat messages ...), terms of the question in English or Hindi;
exact duplicates and near-duplicates (items.is_duplicate / near_dup_group, the case's similarity grouping) are
collapsed so the context is not filled with copies.

API
  GET  /assistant/capabilities                          engine, models (allow-list, licences), disclaimer
  POST /assistant/models/{id}/install                   download (pinned SHA-256 per file) in the background
  POST /assistant/models/{id}/import {paths: [...]}     install from local .gguf files (offline machines)
  GET  /assistant/models/{id}/progress
  GET  /cases/{c}/assistant/retrieve?q=                 preview of the passages a question would retrieve
  POST /cases/{c}/assistant/ask {question, lang?, model?, max_sources?, threads?}  -> {run_id, job_id}
  POST /cases/{c}/assistant/summarise {target: conversation|items|person, conversation_key? | item_ids? |
                                       identifier? | person_id?, focus?, lang?, model?} -> {run_id, job_id}
                                                        (person_id = a person profile of features/persons.py, when
                                                        that feature is installed; otherwise an identifier)
  GET  /cases/{c}/assistant/runs                        history;  GET /cases/{c}/assistant/runs/{id}
  GET  /cases/{c}/assistant/runs/{id}/export            plain text with disclaimer, model and parameters
  GET  /cases/{c}/assistant/notes;  POST /cases/{c}/assistant/notes {run_id, title?, comment?}
  DELETE /cases/{c}/assistant/notes/{id}
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import unicodedata

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case
from analyser.extract import llm as L

router = APIRouter()

DISCLAIMER = L.DISCLAIMER
NOTE_LABEL = "AI-generated summary"
MAX_QUESTION = 2000
MAX_SOURCES = 16
CONTEXT_CHARS = 9000          # passages given to the model (well inside n_ctx 8192 tokens)
PASSAGE_CHARS = 700
MAX_ANSWER_TOKENS = 700
MAX_SUMMARY_ITEMS = 200
NO_ANSWER_EN = "The sources do not answer this."
NO_ANSWER_HI = "स्रोतों में इसका उत्तर नहीं है।"
SUPPORT_OK = 0.6
SUPPORT_WEAK = 0.35
VERIFY_VERSION = 1

_WORD = re.compile(r"[\w\u0900-\u0DFF\u200c\u200d]+", re.U)
_DEVA = re.compile(r"[\u0900-\u097F]")
_CITE_BLOCK = re.compile(r"[\[\(【]\s*((?:S|स्रोत|source)?\s*\d+(?:\s*(?:,|;|and|&|\]\s*\[)\s*(?:S|source)?\s*\d+)*)\s*[\]\)】]",
                         re.I)
_CITE_NUM = re.compile(r"\d+")
_QUOTE = re.compile(r"[\"“”„«»](.{4,300}?)[\"“”„«»]|‘(.{4,300}?)’")
_NUM = re.compile(r"(?<![\w.])(?:\+?\d[\d,.\-/: ]*\d|\d)(?![\w])")
_NO_ANSWER = re.compile(r"(?:the )?sources? (?:do|does|did) not (?:mention|answer|contain|say)|"
                        r"no (?:information|mention) (?:about|of|on) .{0,60}in the sources|"
                        r"स्रोतों में .{0,40}(?:नहीं है|उल्लेख नहीं)")
_SENT_SPLIT = re.compile(r"(?<=[.!?।॥])[\"'”’)\]]*\s+|\n+")

STOP_EN = set("""a an the and or but if then else of to in on at by for with from as is are was were be been being
this that these those it its he she they them his her their we our you your i me my mine who whom whose which what
when where why how not no nor do does did done have has had having can could would should may might must shall will
there here than so such very just also only about into over under after before between during while any all some
each other more most much many few own same both either neither per via upon out up down off again further once
said says say tell told did does what's who's sources source answer question please give list show find""".split())
STOP_HI = set("""का की के को में से पर और या है हैं था थी थे हो होना होता होती ने भी तो ही यह वह ये वो इस उस इन उन
कि जो क्या कौन कब कहाँ कहां क्यों कैसे एक नहीं न तक लिए साथ बाद पहले अपने अपना अपनी आप हम मैं मुझे तुम
उसने उसका उसकी उसके इसका इसकी इसके किया करें करना कर गया गई गए रहा रही रहे बताओ बताइए बताएं""".split())


def _sha(s: str) -> str:
    return hashlib.sha256((s or "").encode("utf-8")).hexdigest()


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return " ".join(s.split())


def is_hindi(s: str) -> bool:
    return bool(_DEVA.search(s or ""))


def terms(text: str, limit: int = 24) -> list[str]:
    """Content words of a question / sentence (English + Hindi stop words removed), order kept, unique."""
    out, seen = [], set()
    for w in _WORD.findall(_norm(text)):
        w = w.strip("_")
        if not w or w in seen or w in STOP_EN or w in STOP_HI:
            continue
        if w.isdigit():
            if len(w) < 2:
                continue
        elif _DEVA.search(w):
            if len(w) < 2:
                continue
        elif len(w) < 3:
            continue
        seen.add(w)
        out.append(w)
        if len(out) >= limit:
            break
    return out


# ================================================================================================ retrieval
def _strip_tr(meta: str | None) -> tuple[str, str]:
    """(meta without machine-translation block, translation block text) - see features/translations.py."""
    m = re.search("\n\u2063(.*?)\u2063", meta or "", re.S)
    if not m:
        return meta or "", ""
    return (meta[:m.start()] + meta[m.end():]), m.group(1)


def best_window(text: str, words: list[str], size: int = PASSAGE_CHARS) -> tuple[int, int]:
    """Span of `text` (length <= size) containing the most distinct query words (first such window)."""
    if len(text) <= size:
        return 0, len(text)
    low = text.casefold()
    pos = []
    for w in words:
        start = 0
        while True:
            i = low.find(w, start)
            if i < 0 or len(pos) > 4000:
                break
            pos.append((i, w))
            start = i + 1
    if not pos:
        return 0, size
    pos.sort()
    best, best_s = -1, 0
    j = 0
    for i, (p, _w) in enumerate(pos):
        while pos[j][0] < p - size // 3:
            j += 1
        s0 = max(0, pos[j][0] - 60)
        inside = {w for q, w in pos[j:] if s0 <= q < s0 + size}
        if len(inside) > best:
            best, best_s = len(inside), s0
    s = best_s
    while s > 0 and s > best_s - 40 and not text[s - 1].isspace():
        s -= 1
    return s, min(len(text), s + size)


def _fts_query(words: list[str]) -> str:
    return " OR ".join('"' + w.replace('"', '""') + '"' for w in words)


def _item_info(con, ids: list[int]) -> dict[int, dict]:
    out = {}
    for part in chunks(ids):
        for r in con.execute(f"SELECT id, name, vpath, category, sha256, is_duplicate, near_dup_group, is_dir, "
                             f"COALESCE(doc_time, mtime) FROM items WHERE id IN ({qmarks(len(part))})", part):
            out[r[0]] = {"id": r[0], "name": r[1], "vpath": r[2], "category": r[3], "sha256": r[4],
                         "is_duplicate": r[5], "near_dup_group": r[6], "is_dir": r[7], "date": r[8]}
    return out


def _ts(ts) -> str:
    v = iso(ts)
    return f"{v[:10]} {v[11:16]} UTC" if v and len(v) >= 16 else (v or "")


def _art_text(d: dict, title: str | None, body: str | None, ts) -> str:
    if d.get("text") is not None or d.get("sender"):
        head = " ".join(x for x in (_ts(ts), str(d.get("sender") or "")) if x)
        return (head + ": " if head else "") + str(d.get("text") or "")
    return " ".join(x for x in (title or "", body or "") if x)


def retrieve(con, question: str, max_sources: int = MAX_SOURCES, budget: int = CONTEXT_CHARS) -> dict:
    """Passages for a question: FTS5 bm25 over items and artifacts, duplicates / near-duplicates collapsed."""
    words = terms(question)
    if not words:
        return {"terms": [], "sources": [], "note": "No searchable words in the question."}
    q = _fts_query(words)
    hits: list[tuple[float, str, int]] = []
    try:
        for rid, rank in con.execute("SELECT rowid, bm25(fts_items) r FROM fts_items WHERE fts_items MATCH ? "
                                     "ORDER BY r LIMIT 80", (q,)):
            hits.append((rank, "item", rid))
    except Exception:  # noqa: BLE001 - FTS syntax: fall back to nothing
        pass
    try:
        for rid, rank in con.execute("SELECT rowid, bm25(fts_artifacts) r FROM fts_artifacts WHERE fts_artifacts "
                                     "MATCH ? ORDER BY r LIMIT 80", (q,)):
            hits.append((rank, "artifact", rid))
    except Exception:  # noqa: BLE001
        pass
    hits.sort(key=lambda h: (h[0], h[1], h[2]))          # bm25: lower = better; ties deterministic
    item_ids = [h[2] for h in hits if h[1] == "item"]
    art_rows = {}
    aids = [h[2] for h in hits if h[1] == "artifact"]
    for part in chunks(aids):
        for r in con.execute(f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, f.body FROM artifacts a "
                             f"LEFT JOIN fts_artifacts f ON f.rowid = a.id WHERE a.id IN ({qmarks(len(part))})", part):
            art_rows[r[0]] = r
    info = _item_info(con, list(set(item_ids) | {r[1] for r in art_rows.values()}))
    sources, used, seen_groups, seen_sha = [], 0, set(), set()
    collapsed = 0
    for _rank, kind, rid in hits:
        if len(sources) >= max_sources or used >= budget:
            break
        if kind == "item":
            it = info.get(rid)
            if not it or it["is_dir"]:
                continue
            key_g = it["near_dup_group"]
            if it["is_duplicate"] or (it["sha256"] and it["sha256"] in seen_sha) or (key_g and key_g in seen_groups):
                collapsed += 1
                continue
            r = con.execute("SELECT content, meta FROM fts_items WHERE rowid=?", (rid,)).fetchone()
            content = (r[0] if r else "") or ""
            _meta, tr = _strip_tr(r[1] if r else "")
            low = content.casefold()
            text, origin = content, "text"
            if not any(w in low for w in words) and tr and any(w in tr.casefold() for w in words):
                text, origin = tr, "machine translation"
            if not text.strip():
                text, origin = it["name"], "file name"
            s, e = best_window(text, words, min(PASSAGE_CHARS, max(200, budget - used)))
            passage = text[s:e].strip()
            if not passage:
                continue
            if it["sha256"]:
                seen_sha.add(it["sha256"])
            if key_g:
                seen_groups.add(key_g)
            sources.append({"item_id": rid, "artifact_ids": [], "kind": it["category"] or "item",
                            "origin": origin, "title": it["name"], "vpath": it["vpath"], "date": iso(it["date"]),
                            "text": passage, "offset": s, "truncated": s > 0 or e < len(text)})
            used += len(passage)
        else:
            a = art_rows.get(rid)
            if not a:
                continue
            d = jloads(a[5], {}) or {}
            text = _art_text(d, a[4], a[6], a[3])
            s, e = best_window(text, words, min(PASSAGE_CHARS, max(200, budget - used)))
            passage = text[s:e].strip()
            if not passage:
                continue
            it = info.get(a[1]) or {}
            sources.append({"item_id": a[1], "artifact_ids": [rid], "kind": a[2], "origin": "record",
                            "title": a[4] or it.get("name"), "vpath": it.get("vpath"), "date": iso(a[3]),
                            "text": passage, "offset": s, "truncated": s > 0 or e < len(text)})
            used += len(passage)
    for i, s in enumerate(sources):
        s["label"] = f"S{i + 1}"
    note = None
    if collapsed:
        note = f"{collapsed} duplicate / near-duplicate hit(s) collapsed"
    return {"terms": words, "query": q, "sources": sources, "note": note, "hits": len(hits)}


# ================================================================================================ summary sources
def conversation_sources(con, key: str, budget: int = CONTEXT_CHARS) -> tuple[list[dict], str | None, dict]:
    from analyser.features.conversations import _conversation, conversation_ids
    conv = _conversation(con, key)
    ordered = conversation_ids(con, conv)
    msgs = []
    for part in chunks(ordered):
        rows = {r[0]: r for r in con.execute(f"SELECT id, ts, data FROM artifacts WHERE id IN ({qmarks(len(part))})",
                                             part)}
        for aid in part:
            r = rows.get(aid)
            if r:
                d = jloads(r[2], {}) or {}
                line = f"{_ts(r[1]) or '(no time)'} {d.get('sender') or '?'}: {str(d.get('text') or '').strip()}"
                msgs.append((aid, line[:600]))
    srcs, note = _group_lines(msgs, conv["item_id"], budget, "chat.message", conv.get("name") or conv["chat"],
                              per_source=1)
    return srcs, note, {"conversation": conv.get("name") or conv["chat"], "messages": len(msgs)}


def _group_lines(lines: list[tuple[int, str]], item_id: int, budget: int, kind: str, title: str,
                 per_source: int = 1, run: int = 8) -> tuple[list[dict], str | None]:
    """Messages -> sources (one label per `per_source` messages, so a summary sentence cites exact messages).
    Over budget: evenly spaced runs of `run` consecutive messages are kept and the note says so."""
    total = sum(len(t) + 1 for _a, t in lines)
    note = None
    if total > budget and lines:
        # keep evenly spaced runs of messages across the whole conversation (beginning, middle, end)
        keep_n = max(1, int(len(lines) * budget / total))
        runs = max(1, keep_n // run)
        step = len(lines) / runs
        kept = []
        for r in range(runs):
            s = int(r * step)
            kept.extend(range(s, min(len(lines), s + run)))
        kept = sorted(set(kept))
        note = (f"{len(kept)} of {len(lines)} messages given to the model (context limit): evenly spaced runs of "
                f"{run} consecutive messages; the summary does not cover the rest.")
        lines = [lines[i] for i in kept]
    out, cur = [], []
    for aid, t in lines:
        cur.append((aid, t))
        if len(cur) >= per_source:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    srcs = []
    for i, grp in enumerate(out):
        srcs.append({"label": f"S{i + 1}", "item_id": item_id, "artifact_ids": [a for a, _t in grp], "kind": kind,
                     "origin": "record", "title": title, "text": "\n".join(t for _a, t in grp)})
    return srcs, note


def items_sources(con, item_ids: list[int], budget: int = CONTEXT_CHARS) -> tuple[list[dict], str | None]:
    ids = [i for i in dict.fromkeys(int(x) for x in item_ids)][:MAX_SUMMARY_ITEMS]
    info = _item_info(con, ids)
    missing = [i for i in ids if i not in info]
    if missing:
        raise HTTPException(404, f"Item(s) not found: {', '.join(map(str, missing[:10]))}")
    per = max(300, budget // max(1, len(ids)))
    srcs, used, left_out = [], 0, 0
    for iid in ids:
        if used >= budget:
            left_out += 1
            continue
        r = con.execute("SELECT content FROM fts_items WHERE rowid=?", (iid,)).fetchone()
        text = ((r[0] if r else "") or "").strip()
        it = info[iid]
        origin = "text"
        if not text:
            arts = con.execute("SELECT id, ts, title, data FROM artifacts WHERE item_id=? ORDER BY ts, id LIMIT 40",
                               (iid,)).fetchall()
            text = "\n".join(_art_text(jloads(a[3], {}) or {}, a[2], None, a[1]) for a in arts).strip()
            origin = "records"
        if not text:
            text, origin = it["name"], "file name"
        piece = text[:per]
        srcs.append({"label": f"S{len(srcs) + 1}", "item_id": iid, "artifact_ids": [], "kind": it["category"],
                     "origin": origin, "title": it["name"], "vpath": it["vpath"], "date": iso(it["date"]),
                     "text": piece, "truncated": len(text) > per})
        used += len(piece)
    note = None
    trunc = sum(1 for s in srcs if s.get("truncated"))
    if trunc or left_out:
        note = (f"Context limit: {trunc} item text(s) shortened to their first {per} characters"
                + (f", {left_out} item(s) left out" if left_out else "") + ".")
    return srcs, note


def persons_feature(con) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='person_identifiers'").fetchone())


def _person_members(con, person_id: int) -> tuple[list[str], str]:
    """Communication identifiers of an examiner-defined person profile (features/persons.py), matched on the
    normalised identity key (phones on their last 9 digits, e-mail lower-case, names normalised)."""
    from analyser.api.identity import identities, key_of
    if not persons_feature(con):
        raise HTTPException(400, "Person profiles are not available in this installation; give an identifier")
    p = con.execute("SELECT name FROM persons WHERE id=? AND status='active'", (person_id,)).fetchone()
    if p is None:
        raise HTTPException(404, f"Person {person_id} not found")
    vals = []
    for kind, value, display in con.execute("SELECT kind, value, display FROM person_identifiers WHERE person_id=?",
                                            (person_id,)):
        if kind in ("device", "custodian"):
            continue
        vals += [v for v in (value, display) if v]
    idt = identities(con)
    keys = {key_of(v) for v in vals} - {None}
    for v in vals:
        keys |= {key_of(m) for m in idt.raw_members(v)} - {None}
    members = sorted({x for (x,) in con.execute("SELECT sender FROM comms UNION SELECT recipient FROM comms")
                      if x and key_of(x) in keys})
    return members, p[0]


def person_sources(con, identifier: str | None = None, budget: int = CONTEXT_CHARS,
                   person_id: int | None = None) -> tuple[list[dict], str | None, dict]:
    from analyser.api.identity import identities
    pname = None
    if person_id is not None:
        members, pname = _person_members(con, int(person_id))
        identifier = pname
        if not members:
            raise HTTPException(404, f"No communications found for person {person_id} ({pname})")
    else:
        idt = identities(con)
        members = idt.raw_members(identifier) or [identifier]
    rows = []
    for part in chunks(members, 400):
        rows += con.execute(
            f"SELECT c.id, c.item_id, c.artifact_id, c.channel, c.sender, c.recipient, c.ts FROM comms c WHERE "
            f"c.sender IN ({qmarks(len(part))}) OR c.recipient IN ({qmarks(len(part))})", part + part).fetchall()
    rows = sorted({r[0]: r for r in rows}.values(), key=lambda r: (r[6] or 0, r[0]))
    if not rows:
        raise HTTPException(404, f"No communications found for {identifier!r}")
    lines: list[tuple[int, str, int]] = []
    seen = set()
    for r in rows:
        k = (r[1], r[2])
        if k in seen:
            continue
        seen.add(k)
        text = ""
        if r[2]:
            a = con.execute("SELECT ts, title, data FROM artifacts WHERE id=?", (r[2],)).fetchone()
            if a:
                d = jloads(a[2], {}) or {}
                text = str(d.get("text") or a[1] or "")
        else:
            e = con.execute("SELECT subject FROM emails WHERE item_id=?", (r[1],)).fetchone()
            body = con.execute("SELECT content FROM fts_items WHERE rowid=?", (r[1],)).fetchone()
            text = ((e[0] if e else "") or "") + " — " + ((body[0] if body else "") or "")[:300]
        line = f"{_ts(r[6]) or '(no time)'} {r[3]} {r[4]} → {r[5]}: {' '.join(text.split())}"[:500]
        lines.append((r[2] or 0, line, r[1]))
    # group by item (sources must point at one item each)
    total = sum(len(t) + 1 for _a, t, _i in lines)
    note = None
    if total > budget:
        keep = max(1, int(len(lines) * budget / total))
        step = len(lines) / keep
        idx = sorted({int(i * step) for i in range(keep)})
        note = (f"{len(idx)} of {len(lines)} communications given to the model (context limit), evenly spaced in "
                f"time; the summary does not cover the rest.")
        lines = [lines[i] for i in idx]
    srcs: list[dict] = []
    cur: list = []
    for aid, t, iid in lines:
        if cur:
            srcs.append(cur)
            cur = []
        cur.append((aid, t, iid))
    if cur:
        srcs.append(cur)
    out = []
    info = _item_info(con, list({g[0][2] for g in srcs}))
    for i, g in enumerate(srcs):
        it = info.get(g[0][2]) or {}
        out.append({"label": f"S{i + 1}", "item_id": g[0][2], "artifact_ids": [a for a, _t, _i in g if a],
                    "kind": "communication", "origin": "record", "title": it.get("name"), "vpath": it.get("vpath"),
                    "text": "\n".join(t for _a, t, _i in g)})
    meta = {"identifier": identifier, "identifiers": members[:50], "communications": len(rows)}
    if person_id is not None:
        meta["person"] = {"id": int(person_id), "name": pname}
    return out, note, meta


# ================================================================================================ prompts
def _lang_name(lang: str) -> str:
    return "Hindi (Devanagari script)" if lang == "hi" else "English"


SYSTEM_PROMPT = ("You help a police digital-forensics examiner. You answer only from the numbered sources the user "
                 "gives you, without outside knowledge or guesses.")


def build_prompt(kind: str, sources: list[dict], question: str | None, lang: str, extra: dict | None = None) -> list[dict]:
    # Rules go AFTER the sources: small models follow instructions next to the question much better. A hard
    # "if not answerable reply only X" rule made Qwen2.5-1.5B refuse answerable questions (measured), so the model is
    # only asked to say when the sources do not mention something; the sentence check catches unsupported text.
    rules = (f"Answer in {_lang_name(lang)} using only the sources above. End every sentence with the label of the "
             f"source it comes from in square brackets, for example [S1] or [S1][S3]. Copy names, phone numbers, "
             f"amounts, dates and places exactly as written. Put the label right after each sentence, not only at the end. Do not invent labels. Be brief and factual (at most 8 "
             f"sentences). If the sources say nothing about it, say that the sources do not mention it.")
    blocks = []
    for s in sources:
        # one short header per source; no ids or quotes (small models copy headers into the answer)
        bits = [str(s["title"])[:60]] if s.get("title") and s.get("kind") != "chat.message" else []
        if s.get("kind") == "chat.message":
            bits.append("chat messages" if len(s.get("artifact_ids") or []) > 1 else "chat message")
        if s.get("date"):
            bits.append(str(s["date"])[:10])
        if s.get("origin") == "machine translation":
            bits.append("machine translation")
        blocks.append(f"[{s['label']}] " + (f"({', '.join(bits)}) " if bits else "") + s["text"])
    src_txt = "SOURCES:\n\n" + "\n\n".join(blocks)
    if kind == "ask":
        task = f"QUESTION: {question}"
    elif kind == "summary_conversation":
        task = ("TASK: Summarise this conversation: who is talking, what is discussed, any plans, payments, places, "
                "dates or identifiers mentioned.")
    elif kind == "summary_person":
        task = (f"TASK: Summarise what these communications show about {extra.get('identifier') if extra else 'the person'}: "
                "with whom they communicate, about what, and any payments, places, dates or identifiers mentioned.")
    else:
        task = "TASK: Summarise these items: what each is about and how they relate."
    if question and kind != "ask":
        task += f" Focus: {question}"
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": src_txt + "\n\n" + task + "\n\n" + rules}]


def prompt_text(messages: list[dict]) -> str:
    return "\n\n".join(f"<{m['role']}>\n{m['content']}" for m in messages)


# ================================================================================================ verification
def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENT_SPLIT.split(text or "") if p and p.strip()]
    out: list[str] = []
    for p in parts:
        p = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", p)        # list bullets
        m = re.match(r"^((?:\s*" + _CITE_BLOCK.pattern + r")+)\s*(.*)$", p, re.I | re.S)
        if m and out:                                            # citations that belong to the previous sentence
            out[-1] = out[-1] + " " + m.group(1).strip()
            p = m.group(m.lastindex).strip() if m.lastindex else ""
            p = p if p and not _CITE_BLOCK.fullmatch(p) else ""
        if p:
            out.append(p)
    return out


def citations_of(sentence: str) -> tuple[list[str], str]:
    labels = []
    for m in _CITE_BLOCK.finditer(sentence):
        for n in _CITE_NUM.findall(m.group(1)):
            lab = f"S{int(n)}"
            if lab not in labels:
                labels.append(lab)
    bare = _CITE_BLOCK.sub("", sentence)
    return labels, " ".join(bare.split())


_MONTHS = {m: i + 1 for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                            "september", "october", "november", "december"))}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE_MDY = re.compile(_MON + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I)
_DATE_DMY = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"\.?,?\s+(\d{4})", re.I)


def _month(name: str) -> int:
    n = name.lower()[:3]
    return next(v for k, v in _MONTHS.items() if k.startswith(n))


def normalise_dates(s: str) -> str:
    """'March 9, 2024' / '9 March 2024' -> '2024-03-09' so the number check compares dates, not their spelling."""
    s = _DATE_MDY.sub(lambda m: f"{m.group(3)}-{_month(m.group(1)):02d}-{int(m.group(2)):02d}", s)
    return _DATE_DMY.sub(lambda m: f"{m.group(3)}-{_month(m.group(2)):02d}-{int(m.group(1)):02d}", s)


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _stem(w: str) -> str:
    return w[:6] if not _DEVA.search(w) else w[:4]


def verify(con, answer: str, sources: list[dict], lang: str = "en") -> dict:
    by_label = {s["label"]: s for s in sources}
    # existence of every source target in the case
    item_ids = sorted({s["item_id"] for s in sources})
    have_items = set()
    for part in chunks(item_ids):
        have_items |= {r[0] for r in con.execute(f"SELECT id FROM items WHERE id IN ({qmarks(len(part))})", part)}
    art_ids = sorted({a for s in sources for a in s.get("artifact_ids") or []})
    have_arts = set()
    for part in chunks(art_ids):
        have_arts |= {r[0] for r in con.execute(f"SELECT id FROM artifacts WHERE id IN ({qmarks(len(part))})", part)}
    norm_src = {k: _norm(s["text"]) for k, s in by_label.items()}
    dig_src = {k: _digits(s["text"]) for k, s in by_label.items()}
    tok_src = {k: {_stem(w) for w in _WORD.findall(v)} for k, v in norm_src.items()}
    sentences = []
    for raw in split_sentences(answer):
        labels, bare = citations_of(raw)
        problems: list[str] = []
        status = "supported"
        if not bare:
            continue
        if _NO_ANSWER.search(_norm(bare)) and len(bare) < 160:
            sentences.append({"text": bare, "citations": [], "status": "no_answer", "problems": [], "support": None})
            continue
        valid = [lab for lab in labels if lab in by_label]
        invented = [lab for lab in labels if lab not in by_label]
        if invented:
            problems.append(f"cites source(s) that were not provided: {', '.join(invented)}")
            status = "weak"
        if not valid:
            if not labels:
                problems.append("no source cited")
            status = "unsupported"
        cites = []
        for lab in valid:
            s = by_label[lab]
            ok = s["item_id"] in have_items and all(a in have_arts for a in s.get("artifact_ids") or [])
            if not ok:
                problems.append(f"{lab}: cited item / record no longer exists in the case")
                status = "unsupported"
            cites.append({"label": lab, "item_id": s["item_id"], "artifact_ids": s.get("artifact_ids") or []})
        support = None
        if valid:
            ctext = " ".join(norm_src[lab] for lab in valid)
            cdig = " ".join(dig_src[lab] for lab in valid)
            ctok = set().union(*(tok_src[lab] for lab in valid))
            for m in _QUOTE.finditer(bare):
                qt = _norm(m.group(1) or m.group(2) or "")
                if qt and qt not in ctext:
                    problems.append(f"quoted text not found in the cited source(s): \"{(m.group(1) or m.group(2))[:80]}\"")
                    status = "unsupported"
            for m in _NUM.finditer(normalise_dates(bare)):
                d = _digits(m.group(0))
                if len(d) >= 2 and d not in cdig:
                    problems.append(f"number {m.group(0).strip()} not found in the cited source(s)")
                    status = "unsupported"
            words = terms(bare, limit=200)
            words = [w for w in words if not w.isdigit()]
            if words:
                hit = sum(1 for w in words if _stem(w) in ctok)
                support = round(hit / len(words), 2)
                if support < SUPPORT_WEAK:
                    problems.append(f"most words do not occur in the cited source(s) (support {support:.0%})")
                    status = "unsupported"
                elif support < SUPPORT_OK and status in ("supported", "weak"):
                    status = "weak"
                    problems.append(f"partly supported by the cited source(s) (support {support:.0%})")
            else:
                support = 1.0
        sentences.append({"text": bare, "citations": cites, "status": status, "problems": problems,
                          "support": support})
    ok = [s for s in sentences if s["status"] in ("supported", "weak", "no_answer")]
    flagged = [s for s in sentences if s["status"] == "unsupported"]
    return {"sentences": sentences, "supported": len(ok), "flagged": len(flagged),
            "checked_text": " ".join(s["text"] + "".join(f" [#{c['item_id']}]" for c in s["citations"])
                                     for s in ok),
            "method": f"lexical-v{VERIFY_VERSION}", "thresholds": {"support_ok": SUPPORT_OK,
                                                                   "support_weak": SUPPORT_WEAK}}


# ================================================================================================ runs
def _public_sources(sources: list[dict]) -> list[dict]:
    return [{k: s.get(k) for k in ("label", "item_id", "artifact_ids", "kind", "origin", "title", "vpath", "date",
                                   "truncated")} | {"chars": len(s["text"]), "sha256": _sha(s["text"]),
                                                    "text": s["text"]} for s in sources]


def _create_run(case, kind: str, question: str | None, scope: dict, lang: str, actor: str | None) -> int:
    cur = case.db.execute("INSERT INTO assistant_runs(kind, question, scope, lang, status, created_at, created_by) "
                          "VALUES (?,?,?,?,?,?,?)", (kind, question, json.dumps(scope, ensure_ascii=False), lang,
                                                     "queued", time.time(), actor))
    return cur.lastrowid


def execute(case: Case, run_id: int, actor: str | None, job_id: int | None = None, cancelled=None) -> dict:
    """Build sources + prompt, run the model, verify, store and audit. Returns the stored run."""
    con = case.db
    r = con.execute("SELECT kind, question, scope, lang FROM assistant_runs WHERE id=?", (run_id,)).fetchone()
    kind, question, scope, lang = r[0], r[1], jloads(r[2], {}) or {}, r[3] or "en"
    con.execute("UPDATE assistant_runs SET status='running' WHERE id=?", (run_id,))
    con.commit()
    extra: dict = {}
    note = None
    if kind == "ask":
        ret = retrieve(con, question or "", int(scope.get("max_sources") or MAX_SOURCES))
        sources, note = ret["sources"], ret.get("note")
        extra = {"terms": ret["terms"], "fts_query": ret.get("query")}
    elif kind == "summary_conversation":
        sources, note, extra = conversation_sources(con, scope["conversation_key"])
    elif kind == "summary_items":
        sources, note = items_sources(con, scope["item_ids"])
    elif kind == "summary_person":
        sources, note, extra = person_sources(con, scope.get("identifier"), person_id=scope.get("person_id"))
    else:
        raise ValueError(kind)
    con.execute("UPDATE assistant_runs SET sources=?, sources_note=? WHERE id=?",
                (json.dumps(_public_sources(sources), ensure_ascii=False), note, run_id))
    con.commit()
    if cancelled and cancelled():
        raise case_jobs.Cancelled()
    if not sources:
        raw = NO_ANSWER_HI if lang == "hi" else NO_ANSWER_EN
        msgs = build_prompt(kind, sources, question, lang, extra)
        gen = {"text": raw, "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0}
        info = {"model_id": None, "model_name": "(not run: nothing retrieved)", "model_sha256": None}
    else:
        be = L.backend(scope.get("model"), scope.get("threads"))
        info = dict(be.info)
        msgs = build_prompt(kind, sources, question, lang, extra)
        # keep the prompt inside the context window: drop the last sources until it fits
        count = getattr(be, "count_tokens", None)
        n_ctx = int(info.get("n_ctx") or 8192)
        while count and len(sources) > 1 and count(prompt_text(msgs)) + MAX_ANSWER_TOKENS + 64 > n_ctx:
            sources = sources[:-1]
            note = ((note + "; ") if note else "") + "sources trimmed to fit the context window"
            msgs = build_prompt(kind, sources, question, lang, extra)
        gen = be.chat(msgs, MAX_ANSWER_TOKENS)
        raw = gen["text"]
    ver = verify(con, raw, sources, lang)
    ptxt = prompt_text(msgs)
    params = {k: info.get(k) for k in ("temperature", "top_k", "top_p", "repeat_penalty", "seed", "n_ctx", "threads",
                                       "gpu_layers")} | {"max_tokens": MAX_ANSWER_TOKENS, "context_chars": CONTEXT_CHARS,
                                                         "verify": ver["method"], "thresholds": ver["thresholds"],
                                                         "tool": f"{TOOL_NAME} {TOOL_VERSION}"}
    ct = gen.get("completion_tokens") or 0
    tps = round(ct / gen["seconds"], 2) if gen.get("seconds") else None
    result = ver | {"extra": extra}
    con.execute(
        "UPDATE assistant_runs SET status='done', job_id=?, sources=?, sources_note=?, prompt=?, prompt_sha256=?, "
        "answer_raw=?, answer_sha256=?, result=?, supported=?, flagged=?, model_id=?, model_name=?, model_sha256=?, "
        "params=?, engine=?, prompt_tokens=?, completion_tokens=?, seconds=?, tokens_per_s=?, finished_at=? WHERE id=?",
        (job_id, json.dumps(_public_sources(sources), ensure_ascii=False), note, ptxt, _sha(ptxt), raw, _sha(raw),
         json.dumps(result, ensure_ascii=False), ver["supported"], ver["flagged"], info.get("model_id"),
         info.get("model_name"), info.get("model_sha256"), json.dumps(params), info.get("engine"),
         gen.get("prompt_tokens"), ct, gen.get("seconds"), tps, time.time(), run_id))
    case.audit("assistant.run", actor, str(run_id), {
        "kind": kind, "job_id": job_id, "model_id": info.get("model_id"), "model_sha256": info.get("model_sha256"),
        "params": params, "prompt_sha256": _sha(ptxt), "answer_sha256": _sha(raw),
        "sources": [{"label": s["label"], "item_id": s["item_id"], "artifact_ids": s.get("artifact_ids")[:20]}
                    for s in sources], "supported": ver["supported"], "flagged": ver["flagged"],
        "prompt_tokens": gen.get("prompt_tokens"), "completion_tokens": ct, "seconds": gen.get("seconds"),
        "disclaimer": DISCLAIMER})
    con.commit()
    return run_row(con, run_id)


def run_job(case_path: str, job_id: int, run_id: int, actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "assistant")
        case.job_update(job_id, message="Retrieving passages and generating (AI-generated text, being checked)")
        r = execute(case, run_id, actor, job_id, cancelled=lambda: case_jobs._cancelled(case, job_id))
        case.job_update(job_id, status="done", phase="done", done=1, total=1, finished_at=time.time(),
                        result={"run_id": run_id, "supported": r["supported"], "flagged": r["flagged"]},
                        message=f"AI answer: {r['supported']} sentence(s) checked, {r['flagged']} flagged")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
            st = "cancelled" if isinstance(exc, case_jobs.Cancelled) else "failed"
            case.db.execute("UPDATE assistant_runs SET status=?, error=?, finished_at=? WHERE id=?",
                            (st, f"{type(exc).__name__}: {exc}"[:2000], time.time(), run_id))
            case.audit(f"assistant.{st}", actor, str(run_id), {"job_id": job_id, "error": str(exc)[:500]})
            case.db.commit()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


def run_row(con, run_id: int, full: bool = True) -> dict:
    cur = con.execute("SELECT * FROM assistant_runs WHERE id=?", (run_id,))
    r = cur.fetchone()
    if r is None:
        raise HTTPException(404, "Run not found")
    d = dict(zip([x[0] for x in cur.description], tuple(r)))
    out = {"id": d["id"], "kind": d["kind"], "question": d["question"], "scope": jloads(d["scope"], {}),
           "lang": d["lang"], "status": d["status"], "job_id": d["job_id"], "supported": d["supported"],
           "flagged": d["flagged"], "model_id": d["model_id"], "model_name": d["model_name"],
           "model_sha256": d["model_sha256"], "engine": d["engine"], "params": jloads(d["params"], {}),
           "prompt_tokens": d["prompt_tokens"], "completion_tokens": d["completion_tokens"], "seconds": d["seconds"],
           "tokens_per_s": d["tokens_per_s"], "error": d["error"], "created_at": iso(d["created_at"]),
           "created_by": d["created_by"], "finished_at": iso(d["finished_at"]), "sources_note": d["sources_note"],
           "disclaimer": DISCLAIMER, "ai_generated": True}
    if full:
        res = jloads(d["result"], {}) or {}
        out.update(sources=jloads(d["sources"], []) or [], sentences=res.get("sentences") or [],
                   checked_text=res.get("checked_text"), verify_method=res.get("method"),
                   extra=res.get("extra"), answer_raw=d["answer_raw"], answer_sha256=d["answer_sha256"],
                   prompt=d["prompt"], prompt_sha256=d["prompt_sha256"])
    return out


# ================================================================================================ model install (app)
_INSTALL: dict[str, dict] = {}
_ILOCK = threading.Lock()


def _install_worker(mid: str, actor: str | None, paths: list[str] | None):
    st = _INSTALL[mid]
    try:
        if paths:
            rec = L.install_files(mid, {os.path.basename(p): p for p in paths}, actor)
        else:
            rec = L.download_model(mid, progress=lambda d, t: st.update(done=d, total=t), actor=actor)
        st.update(status="done", sha256=rec["model_sha256"], finished_at=time.time())
    except Exception as e:  # noqa: BLE001
        st.update(status="failed", error=f"{type(e).__name__}: {e}", finished_at=time.time())


def _start_install(mid: str, actor: str | None, paths: list[str] | None = None) -> dict:
    try:
        e = L.check_allowed(mid)
    except L.LicenceRefused as ex:
        raise HTTPException(403, str(ex))
    with _ILOCK:
        st = _INSTALL.get(mid)
        if st and st.get("status") == "running":
            return st
        st = {"id": mid, "status": "running", "done": 0, "total": sum(f["size"] for f in e["files"]),
              "started_at": time.time()}
        _INSTALL[mid] = st
    threading.Thread(target=_install_worker, args=(mid, actor, paths), daemon=True, name=f"llm-install-{mid}").start()
    return st


@router.get("/assistant/capabilities")
def capabilities():
    cap = L.capabilities()
    for m in cap["models"]:
        if m["id"] in _INSTALL:
            m["install"] = _INSTALL[m["id"]]
    cap["available"] = L.available()
    return cap


@router.post("/assistant/models/{mid}/install")
def install_model(mid: str, request: Request):
    return _start_install(mid, actor_of(request))


@router.post("/assistant/models/{mid}/import")
def import_model(mid: str, request: Request, body: dict = Body(default={})):
    paths = [str(p) for p in (body.get("paths") or [])]
    if not paths or not all(os.path.isfile(p) for p in paths):
        raise HTTPException(400, "paths must list the local .gguf file(s) of the model")
    return _start_install(mid, actor_of(request), paths)


@router.get("/assistant/models/{mid}/progress")
def install_progress(mid: str):
    st = _INSTALL.get(mid)
    if st is None:
        if mid not in L.CATALOG:
            raise HTTPException(404, "Unknown model")
        return {"id": mid, "status": "installed" if L.model_status(mid)["installed"] else "idle"}
    return st


# ================================================================================================ case API
def _need_model(model: str | None):
    if not L.available():
        cap = L.capabilities()
        raise HTTPException(409, "The offline assistant is not available: " + (cap.get("hint") or "no model"))
    if model:
        try:
            L.check_allowed(model)
        except L.LicenceRefused as e:
            raise HTTPException(403, str(e))


def _threads(body: dict) -> int | None:
    t = body.get("threads")
    if t in (None, ""):
        return None
    try:
        return max(1, min(int(t), os.cpu_count() or 1))
    except (TypeError, ValueError):
        raise HTTPException(400, "threads must be a number")


def _lang(body: dict, text: str | None) -> str:
    lg = str(body.get("lang") or "auto")
    if lg not in ("auto", "en", "hi"):
        raise HTTPException(400, "lang must be auto, en or hi")
    return ("hi" if is_hindi(text or "") else "en") if lg == "auto" else lg


def _start(request: Request, c: str, kind: str, question: str | None, scope: dict, lang: str) -> dict:
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        run_id = _create_run(case, kind, question, scope, lang, actor)
        job_id = case.job_create("assistant", {"run_id": run_id, "kind": kind})
        case.db.execute("UPDATE assistant_runs SET job_id=? WHERE id=?", (job_id, run_id))
        case.audit("assistant.request", actor, str(run_id), {"kind": kind, "question": question, "scope": scope,
                                                             "lang": lang, "job_id": job_id})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, run_id, actor)
    return {"run_id": run_id, "job_id": job_id, "disclaimer": DISCLAIMER}


@router.get("/cases/{c}/assistant/retrieve")
def retrieve_preview(c: str, request: Request, q: str = ""):
    with state_of(request).ro(c) as case:
        res = retrieve(case.db, q[:MAX_QUESTION])
    return res


@router.post("/cases/{c}/assistant/ask")
def ask(c: str, request: Request, body: dict = Body(default={})):
    q = " ".join(str(body.get("question") or "").split())[:MAX_QUESTION]
    if not q:
        raise HTTPException(400, "question is required")
    model = body.get("model") or None
    _need_model(model)
    scope = {"model": model, "max_sources": max(1, min(MAX_SOURCES, int(body.get("max_sources") or MAX_SOURCES))),
             "threads": _threads(body)}
    return _start(request, c, "ask", q, scope, _lang(body, q))


@router.post("/cases/{c}/assistant/summarise")
def summarise(c: str, request: Request, body: dict = Body(default={})):
    target = str(body.get("target") or "")
    model = body.get("model") or None
    focus = " ".join(str(body.get("focus") or "").split())[:MAX_QUESTION] or None
    scope: dict = {"model": model, "threads": _threads(body)}
    with state_of(request).ro(c) as case:          # validate the target before queueing
        con = case.db
        if target == "conversation":
            key = str(body.get("conversation_key") or "")
            if not key:
                raise HTTPException(400, "conversation_key is required")
            from analyser.features.conversations import _conversation
            _conversation(con, key)
            scope["conversation_key"] = key
        elif target == "items":
            ids = [int(x) for x in (body.get("item_ids") or [])][:MAX_SUMMARY_ITEMS]
            if not ids:
                raise HTTPException(400, "item_ids is required")
            items_sources(con, ids, 1)              # 404 on unknown ids
            scope["item_ids"] = ids
        elif target == "person":
            ident = str(body.get("identifier") or "").strip()
            pid = body.get("person_id")
            if pid is not None:
                person_sources(con, None, 1, person_id=int(pid))
                scope["person_id"] = int(pid)
            elif ident:
                person_sources(con, ident, 1)
                scope["identifier"] = ident
            else:
                raise HTTPException(400, "identifier or person_id is required")
        else:
            raise HTTPException(400, "target must be conversation, items or person")
    _need_model(model)
    return _start(request, c, f"summary_{target}", focus, scope, _lang(body, focus))


@router.get("/cases/{c}/assistant/runs")
def list_runs(c: str, request: Request, page: int = 1, page_size: int = 50):
    page, page_size = max(1, page), max(1, min(200, page_size))
    with state_of(request).ro(c) as case:
        con = case.db
        total = con.execute("SELECT COUNT(*) FROM assistant_runs").fetchone()[0]
        ids = [r[0] for r in con.execute("SELECT id FROM assistant_runs ORDER BY id DESC LIMIT ? OFFSET ?",
                                         (page_size, (page - 1) * page_size))]
        items = [run_row(con, i, full=False) for i in ids]
    return {"total": total, "page": page, "page_size": page_size, "items": items, "disclaimer": DISCLAIMER}


@router.get("/cases/{c}/assistant/runs/{rid}")
def get_run(c: str, rid: int, request: Request):
    with state_of(request).ro(c) as case:
        return run_row(case.db, rid)


def export_text(run: dict) -> str:
    lines = [f"{DISCLAIMER.upper()}", L.DISCLAIMER_LONG, "",
             f"Run #{run['id']} · {run['kind']} · created {run['created_at']} by {run['created_by'] or '(not recorded)'}",
             f"Model: {run['model_name']} ({run['model_id']}) SHA-256 {run['model_sha256']}",
             f"Engine: {run['engine']} · parameters: {json.dumps(run['params'], sort_keys=True)}",
             f"Prompt SHA-256: {run['prompt_sha256']} · raw answer SHA-256: {run['answer_sha256']}", ""]
    if run.get("question"):
        lines += [f"Question / focus: {run['question']}", ""]
    lines.append("CHECKED SENTENCES (each cites the items it is based on):")
    for s in run["sentences"]:
        if s["status"] != "unsupported":
            cites = ", ".join(f"item {c['item_id']}" + (f" record {c['artifact_ids'][0]}" if c["artifact_ids"] else "")
                              for c in s["citations"])
            lines.append(f"- {s['text']}" + (f"  [{cites}]" if cites else "") +
                         (" (partly supported)" if s["status"] == "weak" else ""))
    fl = [s for s in run["sentences"] if s["status"] == "unsupported"]
    if fl:
        lines += ["", "FLAGGED - NOT SUPPORTED BY THE CITED SOURCES (do not rely on these):"]
        for s in fl:
            lines.append(f"- {s['text']}  -- {'; '.join(s['problems'])}")
    lines += ["", "SOURCES GIVEN TO THE MODEL:"]
    for s in run["sources"]:
        lines.append(f"[{s['label']}] item {s['item_id']} {s.get('vpath') or ''} (text SHA-256 {s['sha256']})")
    if run.get("sources_note"):
        lines.append(f"Note: {run['sources_note']}")
    return "\n".join(lines) + "\n"


@router.get("/cases/{c}/assistant/runs/{rid}/export")
def export_run(c: str, rid: int, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        run = run_row(case.db, rid)
        path = case.path
    txt = export_text(run)
    st.audit(path, "assistant.export", actor_of(request), str(rid), {"sha256": _sha(txt), "disclaimer": DISCLAIMER})
    return Response(txt, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="ai-answer-{rid}.txt"'})


def _note(r) -> dict:
    return {"id": r[0], "run_id": r[1], "label": r[2], "title": r[3], "text": r[4], "sentences": jloads(r[5], []),
            "excluded": jloads(r[6], []), "cited_items": jloads(r[7], []), "comment": r[8], "created_at": iso(r[9]),
            "created_by": r[10], "ai_generated": True, "disclaimer": DISCLAIMER}


_NOTE_COLS = "id, run_id, label, title, text, sentences, excluded, cited_items, comment, created_at, created_by"


@router.get("/cases/{c}/assistant/notes")
def list_notes(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return {"items": [_note(r) for r in case.db.execute(f"SELECT {_NOTE_COLS} FROM assistant_notes ORDER BY id DESC")],
                "label": NOTE_LABEL, "disclaimer": DISCLAIMER}


@router.post("/cases/{c}/assistant/notes")
def create_note(c: str, request: Request, body: dict = Body(default={})):
    rid = int(body.get("run_id") or 0)
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        run = run_row(case.db, rid)
        if run["status"] != "done":
            raise HTTPException(409, "Only a finished run can be saved")
        ok = [s for s in run["sentences"] if s["status"] in ("supported", "weak", "no_answer")]
        bad = [s for s in run["sentences"] if s["status"] == "unsupported"]
        if not ok:
            raise HTTPException(409, "No sentence of this answer passed the source check; nothing to save")
        text = " ".join(s["text"] + "".join(f" [#{c_['item_id']}]" for c_ in s["citations"]) for s in ok)
        cited = sorted({c_["item_id"] for s in ok for c_ in s["citations"]})
        title = " ".join(str(body.get("title") or "").split())[:200] or (
            (run["question"] or run["kind"].replace("_", " "))[:200])
        comment = str(body.get("comment") or "")[:4000] or None
        cur = case.db.execute(
            f"INSERT INTO assistant_notes(run_id, label, title, text, sentences, excluded, cited_items, comment, "
            f"created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (rid, NOTE_LABEL, title, text, json.dumps(ok, ensure_ascii=False), json.dumps(bad, ensure_ascii=False),
             json.dumps(cited), comment, time.time(), actor))
        nid = cur.lastrowid
        case.audit("assistant.note.create", actor, str(nid), {"run_id": rid, "label": NOTE_LABEL, "title": title,
                                                              "text_sha256": _sha(text), "cited_items": cited[:200],
                                                              "excluded_sentences": len(bad)})
        r = case.db.execute(f"SELECT {_NOTE_COLS} FROM assistant_notes WHERE id=?", (nid,)).fetchone()
        return _note(r)


@router.delete("/cases/{c}/assistant/notes/{nid}")
def delete_note(c: str, nid: int, request: Request):
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        r = case.db.execute("SELECT run_id, title, text FROM assistant_notes WHERE id=?", (nid,)).fetchone()
        if r is None:
            raise HTTPException(404, "Note not found")
        case.db.execute("DELETE FROM assistant_notes WHERE id=?", (nid,))
        case.audit("assistant.note.delete", actor, str(nid), {"run_id": r[0], "title": r[1],
                                                              "text_sha256": _sha(r[2])})
    return {"deleted": nid}
