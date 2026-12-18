"""Processing speed: two-phase processing, per-stage profiling, processing-time estimates (docs/validation/speed.md).

Two-phase processing ("first results fast")
  Evidence option ``two_phase`` (default off). Phase 1 is the normal ingest with the slow, content-deepening steps
  held back:
    * OCR of scanned PDF pages, TIFF scans and (option ocr_images) pictures       -> ocr / ocr_images off
    * full text of very large documents: phase 1 indexes the first PHASE1_TEXT_CHARS characters
    * speech-to-text (option transcribe) and machine translation (option translate) finalise hooks
    * carving of disk images with profile full_carve (needs analyser/ingest/carve_ingest.wanted() to honour
      ``ing.defer_carve``; without that hook carving simply stays in phase 1)
  Hashing, signatures, metadata, e-mail, chats/calls/contacts/SMS, app artifacts, browser history, thumbnails and
  picture fingerprints are all done in phase 1. When phase 1 ends a phase-2 job is queued (jobs.kind='ingest',
  params.deep) and runs in the background (analyser/ingest/deep.py): it re-analyses exactly the items phase 1
  recorded in ``deep_items`` with the evidence's full options, then re-runs finalise (dedup, threads, near-dups,
  keyword lists, feature hooks incl. transcription/translation). The final case equals a single-phase run
  (tests/test_speed.py compares both). Phase 2 is resumable: each item leaves ``deep_items`` in the same
  transaction that writes its new results.

Profiling
  ``Profiler`` collects worker CPU seconds per file group, finalise step and feature-hook timings; the summary is
  stored in jobs.result['profile'] and written to the processing log ("slowest stage ...").

Estimates
  ``estimate(counts, options)`` predicts scan / process / finalise / deferred durations from per-group file counts
  and bytes with a simple cost model (seconds per item + seconds per MiB per group, divided by the effective worker
  count). Each finished run updates per-machine calibration in <data_dir>/throughput.json (ratio of actual to
  predicted per stage); the estimate is a range taken from the spread of earlier ratios (wide when uncalibrated).
"""
from __future__ import annotations

import json
import math
import os
import threading
import time

from .options import file_ext

PHASE1_TEXT_CHARS = 1_000_000          # phase 1: first 1M characters of each document are indexed
FULL_TEXT_CHARS = 5_000_000            # AnalyseOptions.max_text_chars default (analyser/extract/model.py)
PENDING_STATES = ("phase1", "pending")  # deferred work not started yet (finalise hooks skip these evidence)
STATS_FILE = "throughput.json"
STATS_VERSION = 1
MAX_RUNS = 50

# ------------------------------------------------------------------ file groups
GROUP_EXT = {
    "archive": {"zip", "7z", "rar", "ofb", "ofbx", "ofbr", "tar", "tgz", "gz", "bz2", "tbz", "tbz2", "xz", "txz", "zst", "zstd", "lz", "cab",
                "iso", "arj", "lzh", "wim", "dmg", "cpio", "rpm", "z", "ad1", "l01", "lx01", "ufdr", "clbx", "ufd",
                "ab", "001"},
    "mail_store": {"pst", "ost", "mbox", "mbx", "mboxrd", "olm", "dbx", "nsf", "edb"},
    "email": {"eml", "msg", "emlx"},
    "pdf": {"pdf"},
    "office": {"doc", "docx", "docm", "xls", "xlsx", "xlsm", "xlsb", "ppt", "pptx", "pptm", "odt", "ods", "odp",
               "rtf", "hwp", "wpd", "pages", "numbers", "key", "epub"},
    "picture": {"jpg", "jpeg", "png", "bmp", "gif", "webp", "heic", "heif", "jfif", "tif", "tiff", "ico", "psd"},
    "video": {"mp4", "m4v", "mov", "3gp", "3g2", "mkv", "webm", "avi", "wmv", "flv", "mpg", "mpeg", "mts"},
    "audio": {"opus", "ogg", "oga", "m4a", "aac", "mp3", "wav", "amr", "awb", "3ga", "flac", "wma", "aif", "aiff"},
    "database": {"sqlite", "db", "sqlite3", "sqlitedb", "realm", "edb", "evtx", "dat", "plist", "esedb"},
    "text": {"txt", "csv", "log", "json", "xml", "html", "htm", "md", "ini", "cfg", "tsv", "vcf", "ics", "yaml", "yml"},
}
EXT_GROUP = {e: g for g, es in GROUP_EXT.items() for e in es}
GROUPS = ("archive", "mail_store", "email", "pdf", "office", "picture", "video", "audio", "database", "text", "other")

# Default cost model (one worker, uncalibrated): seconds per item and per MiB. Measured on the demo corpus
# (docs/validation/speed.md); per-machine calibration corrects the overall level.
DEFAULT_COST = {
    "archive": (0.05, 1.0), "mail_store": (0.02, 0.6), "email": (0.008, 0.3), "pdf": (0.012, 0.3),
    "office": (0.025, 0.05), "picture": (0.04, 0.08), "video": (0.05, 0.02), "audio": (0.03, 0.05),
    "database": (0.03, 0.1), "text": (0.004, 0.8), "other": (0.01, 0.3),
}
SCAN_FILES_PER_SEC = 4000.0
FINALISE_BASE_S = 2.0
FINALISE_PER_ITEM_S = 0.0015
OCR_PAGE_S = 2.5                     # Tesseract, one page/picture, one core
OCR_SCAN_SHARE = 0.03                # share of PDFs assumed to be scans (unknown before processing)
TRANSCRIBE_X_REALTIME = 0.6          # CPU int8 'small' model: seconds per second of audio (GPU: ~0.08)
AUDIO_SECS_PER_MIB = 60.0            # compressed speech ~ 1 MiB per minute
TRANSLATE_S_PER_ITEM = 0.6


def group_of(name: str) -> str:
    return EXT_GROUP.get(file_ext(name or ""), "other")


# ====================================================================== profiler
class Profiler:
    """Per-stage timing of one processing run (parent process; worker seconds come back in each result)."""

    def __init__(self):
        self.groups: dict[str, list] = {}      # group -> [items, worker_secs, bytes, max_secs, max_name]
        self.steps: dict[str, float] = {}      # finalise steps / hooks -> wall seconds
        self.lock = threading.Lock()

    def item(self, name: str, secs, size) -> None:
        if secs is None:
            return
        g = self.groups.setdefault(group_of(name), [0, 0.0, 0, 0.0, None])
        g[0] += 1
        g[1] += float(secs)
        g[2] += int(size or 0)
        if secs > g[3]:
            g[3], g[4] = float(secs), name

    def step(self, name: str, secs: float) -> None:
        self.steps[name] = round(self.steps.get(name, 0.0) + float(secs), 3)

    def summary(self, phase_seconds: dict | None = None, workers: int | None = None) -> dict:
        ph = {k: v for k, v in (phase_seconds or {}).items() if isinstance(v, (int, float))}
        tot_cpu = sum(g[1] for g in self.groups.values()) or 0.0
        groups = []
        for name, (n, secs, b, mx, mxn) in sorted(self.groups.items(), key=lambda kv: -kv[1][1]):
            groups.append({"group": name, "items": n, "worker_secs": round(secs, 2), "bytes": b,
                           "secs_per_item": round(secs / n, 4) if n else None,
                           "share": round(secs / tot_cpu, 3) if tot_cpu else None,
                           "slowest_item_secs": round(mx, 2), "slowest_item": mxn})
        steps = sorted(self.steps.items(), key=lambda kv: -kv[1])
        out = {"phases": ph, "workers": workers, "worker_secs_total": round(tot_cpu, 2), "process_groups": groups,
               "finalise_steps": [{"step": k, "secs": v} for k, v in steps]}
        bott = None
        if ph:
            stage, secs = max(ph.items(), key=lambda kv: kv[1])
            bott = {"stage": stage, "secs": secs}
            if stage == "process" and groups:
                bott["detail"] = f"{groups[0]['group']} files ({groups[0]['share'] or 0:.0%} of worker time)"
            elif stage == "finalise" and steps:
                bott["detail"] = f"{steps[0][0]} ({steps[0][1]:.1f}s)"
        out["bottleneck"] = bott
        return out

    def lines(self, summary: dict) -> list[str]:
        out = []
        ph = summary.get("phases") or {}
        if ph:
            out.append("stage times: " + ", ".join(f"{k} {v:.1f}s" for k, v in ph.items()))
        g = summary.get("process_groups") or []
        if g:
            out.append("worker time by file group: " + ", ".join(
                f"{x['group']} {x['worker_secs']:.1f}s/{x['items']}" for x in g[:6]))
        st = summary.get("finalise_steps") or []
        if st:
            out.append("finalise steps: " + ", ".join(f"{x['step']} {x['secs']:.1f}s" for x in st[:6]))
        b = summary.get("bottleneck")
        if b:
            out.append(f"slowest stage: {b['stage']} ({b['secs']:.1f}s)" + (f" - {b['detail']}" if b.get("detail") else ""))
        return out


def timed_hook_name(hook) -> str:
    return f"hook:{hook.__module__.rsplit('.', 1)[-1]}"


# ====================================================================== two-phase
def _plain_first_run(params: dict) -> bool:
    return not any(params.get(k) for k in ("reprocess", "reparse", "retry", "carve", "deep"))


def phase1_overlay(opts: dict) -> tuple[dict, dict]:
    """Options for phase 1 and the description of what is deferred to phase 2."""
    full_chars = int(opts.get("max_text_chars") or FULL_TEXT_CHARS)
    deferred = {"ocr": bool(opts.get("ocr")), "ocr_images": bool(opts.get("ocr_images")),
                "transcribe": bool(opts.get("transcribe")), "translate": bool(opts.get("translate")),
                "carve": opts.get("image_profile") == "full_carve" and opts.get("kind") == "image",
                "full_text": full_chars > PHASE1_TEXT_CHARS, "phase1_text_chars": PHASE1_TEXT_CHARS,
                "full_text_chars": full_chars}
    o = {**opts, "ocr": False, "ocr_images": False, "max_text_chars": min(full_chars, PHASE1_TEXT_CHARS)}
    return o, deferred


def attach(ing) -> None:
    """Called from Ingestor.__init__ (analyser/ingest/job.py): profiler + phase-1 option overlay."""
    ing.prof = Profiler()
    ing.speed_estimate = None
    ing.deep_deferred = None
    if not ing.opts.get("two_phase") or not _plain_first_run(ing.params or {}):
        return
    raw = {}
    try:
        raw = json.loads(ing.ev["options"] or "{}") or {}
    except (TypeError, ValueError):
        pass
    ing.opts, ing.deep_deferred = phase1_overlay({**ing.opts, "kind": raw.get("kind")})
    ing.opts.pop("kind", None)
    ing.defer_carve = bool(ing.deep_deferred.get("carve"))
    set_state(ing.db, ing.ev_id, "phase1", phase1_job_id=ing.job_id, deferred=ing.deep_deferred)


def set_state(db, ev_id: int, status: str, **fields) -> None:
    cols = {"phase1_job_id": None, "deep_job_id": None, "deferred": None, "items_total": None, "note": None}
    cols.update({k: v for k, v in fields.items() if k in cols})
    if isinstance(cols["deferred"], dict):
        cols["deferred"] = json.dumps(cols["deferred"])
    db.execute("INSERT INTO deep_state(evidence_id, status, updated_at) VALUES (?,?,?) "
               "ON CONFLICT(evidence_id) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at",
               (ev_id, status, time.time()))
    for k, v in cols.items():
        if v is not None:
            db.execute(f"UPDATE deep_state SET {k}=? WHERE evidence_id=?", (v, ev_id))


def deferred_evidence(con) -> set[int]:
    """Evidence whose phase-2 work has not started: finalise hooks (transcription, translation) skip them."""
    try:
        return {r[0] for r in con.execute(
            f"SELECT evidence_id FROM deep_state WHERE status IN ({','.join('?' * len(PENDING_STATES))})",
            PENDING_STATES)}
    except Exception:  # noqa: BLE001 - table absent on cases opened read-only before the schema was applied
        return set()


def is_deferred(con, ev_id) -> bool:
    return ev_id is not None and int(ev_id) in deferred_evidence(con)


def select_deep_items(db, ev_id: int, deferred: dict) -> dict:
    """Record the items phase 2 must re-analyse (or whose finalise work is pending). Returns counts per reason."""
    rows = []
    q = ("SELECT id, ext, meta, text_len, category FROM items WHERE evidence_id=? AND is_dir=0 AND sha256 IS NOT NULL "
         "AND COALESCE(json_extract(meta, '$.processing'), '') <> 'listed_only'")
    cap = int(deferred.get("phase1_text_chars") or PHASE1_TEXT_CHARS)
    for iid, ext, meta, tl, cat in db.execute(q, (ev_id,)):
        ext = (ext or "").lower()
        reason = None
        m = {}
        if meta and ("ocr_skipped" in meta):
            try:
                m = json.loads(meta) or {}
            except (TypeError, ValueError):
                m = {}
        if deferred.get("ocr") and isinstance(m, dict) and m.get("ocr_skipped"):
            reason = "ocr"
        elif deferred.get("ocr") and ext in ("tif", "tiff"):
            reason = "ocr"
        elif deferred.get("ocr_images") and cat == "Picture" and ext not in ("ico", "psd", "gif"):
            reason = "ocr"
        elif deferred.get("full_text") and (tl or 0) >= int(cap * 0.95):
            reason = "full_text"
        if reason:
            rows.append((iid, ev_id, reason))
    if deferred.get("transcribe"):
        rows += [(r[0], ev_id, "transcription") for r in db.execute(
            "SELECT id FROM items WHERE evidence_id=? AND is_dir=0 AND category IN ('Audio','Video')", (ev_id,))]
    seen = set()
    uniq = []
    for r in rows:
        if r[0] not in seen:
            seen.add(r[0])
            uniq.append(r)
    db.execute("DELETE FROM deep_items WHERE evidence_id=?", (ev_id,))
    db.executemany("INSERT OR REPLACE INTO deep_items(item_id, evidence_id, reason) VALUES (?,?,?)", uniq)
    out: dict = {}
    for _, _, r in uniq:
        out[r] = out.get(r, 0) + 1
    return out


def after_phase1(ing) -> int | None:
    """Phase 1 finished: record pending items and queue the phase-2 job. Returns the job id (None: nothing to do)."""
    d = getattr(ing, "deep_deferred", None)
    if not d:
        return None
    db = ing.db
    counts = select_deep_items(db, ing.ev_id, d)
    n = sum(counts.values())
    work = n or d.get("translate") or d.get("carve")
    if not work:
        set_state(db, ing.ev_id, "done", items_total=0, note="nothing deferred")
        db.commit()
        return None
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                     (json.dumps({"evidence_id": ing.ev_id, "actor": ing.actor,
                                  "deep": {"deferred": d, "phase1_job_id": ing.job_id}}),))
    jid = cur.lastrowid
    set_state(db, ing.ev_id, "pending", deep_job_id=jid, items_total=n)
    ing.case.audit("ingest.phase2.queued", actor=ing.actor, target=f"ev{ing.ev_id}",
                   detail={"job_id": jid, "phase1_job_id": ing.job_id, "deferred": d, "items": counts})
    db.commit()
    ing.note(f"ev{ing.ev_id} first results ready - phase 2 (deep processing) queued as job {jid}: "
             + (", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "finalise work only"))
    return jid


def deep_status(con) -> dict:
    """Case-wide phase-2 state for the banner / search note."""
    try:
        evs = [dict(r) if hasattr(r, "keys") else {
            "evidence_id": r[0], "status": r[1], "deep_job_id": r[2], "items_total": r[3], "deferred": r[4],
            "updated_at": r[5]} for r in con.execute(
            "SELECT evidence_id, status, deep_job_id, items_total, deferred, updated_at FROM deep_state "
            "ORDER BY evidence_id")]
        pend = {r[0]: r[1] for r in con.execute(
            "SELECT evidence_id, COUNT(*) FROM deep_items GROUP BY evidence_id")}
    except Exception:  # noqa: BLE001
        return {"incomplete": False, "evidence": [], "items_pending": 0}
    jobs = {}
    try:
        jobs = {r[0]: r[1] for r in con.execute(
            "SELECT j.id, j.status FROM jobs j JOIN deep_state s ON s.deep_job_id=j.id")}
    except Exception:  # noqa: BLE001
        pass
    for e in evs:
        try:
            e["deferred"] = json.loads(e["deferred"]) if e.get("deferred") else None
        except (TypeError, ValueError):
            e["deferred"] = None
        e["items_pending"] = pend.get(e["evidence_id"], 0)
        js = jobs.get(e.get("deep_job_id"))
        if e["status"] in ("pending", "running") and js in ("cancelled", "failed"):
            e["status"] = js           # the phase-2 job was stopped before it could record its own state
    active = [e for e in evs if e["status"] in ("phase1", "pending", "running", "failed", "cancelled")]
    return {"incomplete": bool(active), "evidence": evs, "items_pending": sum(e["items_pending"] for e in active),
            "active": [e["evidence_id"] for e in active]}


def item_pending(con, iid: int) -> str | None:
    try:
        r = con.execute("SELECT d.reason FROM deep_items d JOIN deep_state s ON s.evidence_id=d.evidence_id "
                        "WHERE d.item_id=? AND s.status<>'done'", (iid,)).fetchone()
    except Exception:  # noqa: BLE001
        return None
    return r[0] if r else None


# ====================================================================== estimates
def stats_path() -> str:
    from analyser import runtime
    return os.path.join(runtime.data_dir(), STATS_FILE)


_STATS_LOCK = threading.Lock()


def load_stats() -> dict:
    try:
        with open(stats_path(), encoding="utf-8") as f:
            s = json.load(f)
        if isinstance(s, dict) and s.get("version") == STATS_VERSION:
            return s
    except (OSError, ValueError):
        pass
    return {"version": STATS_VERSION, "ratios": {}, "group_cost": {}, "runs": []}


def save_stats(s: dict) -> None:
    p = stats_path()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1, sort_keys=True)
    os.replace(tmp, p)


def empty_counts() -> dict:
    return {"files": 0, "bytes": 0, "groups": {g: [0, 0] for g in GROUPS}, "tiff": 0, "partial": False}


def count_folder(path: str, max_seconds: float = 10.0) -> dict:
    """Per-group file counts and bytes of an evidence folder (bounded walk; 'partial' when cut short)."""
    from .options import fs_path
    t0 = time.monotonic()
    c = empty_counts()
    stack = [fs_path(os.path.abspath(path))]
    n = 0
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                ents = list(it)
        except OSError:
            continue
        for e in ents:
            n += 1
            if n % 512 == 0 and time.monotonic() - t0 > max_seconds:
                c["partial"] = True
                return c
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                    continue
                if not e.is_file(follow_symlinks=False):
                    continue
                size = e.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            g = c["groups"][group_of(e.name)]
            if file_ext(e.name) in ("tif", "tiff"):
                c["tiff"] += 1
            g[0] += 1
            g[1] += size
            c["files"] += 1
            c["bytes"] += size
    return c


def count_items(db, ev_id: int, top_level_only: bool = True) -> dict:
    """Same counts from the items of an evidence after its scan (folder or disk image)."""
    c = empty_counts()
    q = "SELECT name, size FROM items WHERE evidence_id=? AND is_dir=0"
    if top_level_only:
        q += " AND archive_depth=0 AND COALESCE(json_extract(meta, '$.processing'), '') <> 'listed_only'"
    for name, size in db.execute(q, (ev_id,)):
        g = c["groups"][group_of(name)]
        if file_ext(name or "") in ("tif", "tiff"):
            c["tiff"] += 1
        g[0] += 1
        g[1] += int(size or 0)
        c["files"] += 1
        c["bytes"] += int(size or 0)
    return c


def _q(vals: list[float], p: float) -> float:
    v = sorted(vals)
    if not v:
        return 1.0
    k = (len(v) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def effective_workers(workers: int | None) -> float:
    w = int(workers if workers is not None else (os.cpu_count() or 2))
    if w <= 0:
        return 1.0
    cpus = os.cpu_count() or w
    w = min(w, cpus)
    return max(1.0, w * (0.85 if w > 1 else 1.0))   # pool overhead / single parent writer


def _band(stats: dict, stage: str, base: float) -> tuple[float, float, float, int]:
    ratios = [r for r in (stats.get("ratios") or {}).get(stage, []) if r and r > 0]
    n = len(ratios)
    if n == 0:   # uncalibrated; OCR: the share of scanned PDFs is unknown before processing (may be none)
        return base * (0.1 if stage == "deep:ocr" else 0.5), base, base * 2.0, 0
    mid = _q(ratios, 0.5)
    lo, hi = _q(ratios, 0.1), _q(ratios, 0.9)
    widen = 1.6 if n < 3 else 1.15
    return base * min(lo, mid) / widen, base * mid, base * max(hi, mid) * widen, n


def estimate(counts: dict, options: dict | None = None, stats: dict | None = None) -> dict:
    """Predicted seconds per stage as (low, likely, high) ranges. counts: count_folder()/count_items() output."""
    o = options or {}
    st = stats if stats is not None else load_stats()
    gc = st.get("group_cost") or {}
    ew = effective_workers(o.get("workers"))
    groups = counts.get("groups") or {}
    proc = 0.0
    for g in GROUPS:
        n, b = (groups.get(g) or [0, 0])[:2]
        per_item, per_mib = gc.get(g) or DEFAULT_COST[g]
        proc += n * per_item + (b / 1048576.0) * per_mib
    stages = {"scan": counts.get("files", 0) / SCAN_FILES_PER_SEC, "process": proc / ew,
              "finalise": FINALISE_BASE_S + counts.get("files", 0) * FINALISE_PER_ITEM_S}
    deferred = {}
    pdfs = (groups.get("pdf") or [0, 0])[0]
    tiffs = int(counts.get("tiff") or 0)
    pics = (groups.get("picture") or [0, 0])[0] - tiffs
    if o.get("ocr", True):
        deferred["ocr"] = (pdfs * OCR_SCAN_SHARE * 3 + tiffs) * OCR_PAGE_S / ew
    if o.get("ocr_images"):
        deferred["ocr"] = deferred.get("ocr", 0.0) + max(0, pics) * 0.3 * OCR_PAGE_S / ew
    media_mib = sum((groups.get(g) or [0, 0])[1] for g in ("audio", "video")) / 1048576.0
    if o.get("transcribe"):
        try:
            from analyser.core import accel
            xr = 0.08 if accel.device_for("ctranslate2")[0] == "cuda" else TRANSCRIBE_X_REALTIME
        except Exception:  # noqa: BLE001
            xr = TRANSCRIBE_X_REALTIME
        deferred["transcribe"] = media_mib * AUDIO_SECS_PER_MIB * xr
    if o.get("translate"):
        deferred["translate"] = (groups.get("text", [0])[0] * 0.05 + groups.get("email", [0])[0] * 0.1) * \
            TRANSLATE_S_PER_ITEM
    out_st = {}
    tot = [0.0, 0.0, 0.0]
    calibrated = []
    for k, v in list(stages.items()) + [(f"deep:{k}", v) for k, v in deferred.items()]:
        lo, mid, hi, n = _band(st, k, v)
        out_st[k] = {"low": round(lo, 1), "likely": round(mid, 1), "high": round(hi, 1), "calibration_runs": n}
        if n:
            calibrated.append(k)
        for i, x in enumerate((lo, mid, hi)):
            tot[i] += x
    first = [0.0, 0.0, 0.0]
    for k in ("scan", "process", "finalise"):
        for i, key in enumerate(("low", "likely", "high")):
            first[i] += out_st[k][key]
    return {"stages": out_st, "total": {"low": round(tot[0], 1), "likely": round(tot[1], 1), "high": round(tot[2], 1)},
            "first_results": {"low": round(first[0], 1), "likely": round(first[1], 1), "high": round(first[2], 1)},
            "files": counts.get("files", 0), "bytes": counts.get("bytes", 0), "partial_count": bool(counts.get("partial")),
            "effective_workers": round(ew, 2), "calibrated_stages": calibrated,
            "calibrated": bool(calibrated), "text": describe(tot, bool(calibrated), bool(counts.get("partial"))),
            "method": "cost model per file group (seconds per item + per MiB) / effective workers; range from the "
                      "spread of actual/estimate ratios of earlier runs on this computer (uncalibrated: x0.5-x2)"}


def fmt_secs(s: float) -> str:
    s = max(0.0, float(s))
    if s < 90:
        return f"{max(1, round(s))} s"
    if s < 5400:
        return f"{round(s / 60)} min"
    return f"{s / 3600:.1f} h"


def describe(tot, calibrated: bool, partial: bool) -> str:
    t = f"about {fmt_secs(tot[0])} - {fmt_secs(tot[2])} (most likely {fmt_secs(tot[1])})"
    if not calibrated:
        t += "; not yet calibrated on this computer"
    if partial:
        t += "; folder only partly counted - lower bound"
    return t


def estimate_for_job(ing) -> dict | None:
    """Estimate made inside the job right after the scan (exact top-level counts)."""
    try:
        c = count_items(ing.db, ing.ev_id)
        d = getattr(ing, "deep_deferred", None) or {}
        o = dict(ing.opts)
        if d:   # two-phase: the estimate covers phase 1 (here) and the deferred work separately
            o.update(ocr=d.get("ocr"), ocr_images=d.get("ocr_images"))
        e = estimate(c, o)
        e["made_at"] = time.time()
        e["counts"] = {g: v for g, v in c["groups"].items() if v[0]}
        return e
    except Exception:  # noqa: BLE001 - an estimate is a convenience
        return None


def after_scan(ing) -> None:
    e = estimate_for_job(ing)
    ing.speed_estimate = e
    if e:
        fr = e["first_results"]
        ing.note(f"ev{ing.ev_id} estimated processing time: {e['text']}"
                 + (f"; first results in {fmt_secs(fr['low'])} - {fmt_secs(fr['high'])}" if ing.deep_deferred else ""))


def record_run(ing, job_result: dict) -> dict | None:
    """Store actual vs estimated per stage + learned per-group costs in <data_dir>/throughput.json."""
    est = getattr(ing, "speed_estimate", None)
    prof = getattr(ing, "prof", None)
    ph = dict(getattr(ing, "phase_seconds", {}) or {})
    try:
        with _STATS_LOCK:
            st = load_stats()
            rat = st.setdefault("ratios", {})
            cmp_ = {}
            if est:
                for k in ("scan", "process", "finalise"):
                    pred = (est["stages"].get(k) or {}).get("likely")
                    if k == "process" and pred and not getattr(ing, "deep_deferred", None):
                        pred += (est["stages"].get("deep:ocr") or {}).get("likely") or 0.0   # OCR ran in-process
                    act = ph.get(k)
                    if pred and act and pred > 0.5 and act > 0.5:
                        base = pred / max((rat.get(k) and _q(rat[k], 0.5)) or 1.0, 1e-6)
                        rat.setdefault(k, []).append(round(act / base, 4))
                        rat[k] = rat[k][-20:]
                        cmp_[k] = {"estimate": pred, "actual": act}
            if prof is not None:     # learn per-group costs (seconds per item at one worker)
                gc = st.setdefault("group_cost", {})
                for g, (n, secs, b, _mx, _mn) in prof.groups.items():
                    if n >= 20 and secs > 0.5:
                        d_item, d_mib = DEFAULT_COST.get(g, DEFAULT_COST["other"])
                        pred = n * d_item + (b / 1048576.0) * d_mib
                        f = secs / pred if pred > 0 else 1.0
                        old = gc.get(g) or [d_item, d_mib]
                        new = [d_item * f, d_mib * f]
                        gc[g] = [round(0.5 * old[0] + 0.5 * new[0], 5), round(0.5 * old[1] + 0.5 * new[1], 5)]
            run = {"at": round(time.time()), "job_id": getattr(ing, "job_id", None),
                   "files": (est or {}).get("files"), "bytes": (est or {}).get("bytes"), "phases": ph,
                   "estimate": (est or {}).get("total"), "actual": round(sum(ph.values()), 1), "stages": cmp_,
                   "workers": (ing.opts or {}).get("workers")}
            st.setdefault("runs", []).append(run)
            st["runs"] = st["runs"][-MAX_RUNS:]
            save_stats(st)
        return run
    except Exception:  # noqa: BLE001 - statistics never fail a run
        return None


def before_done(ing, job_result: dict) -> None:
    """Called from Ingestor.run() before jobs.result is written: profile + estimate vs actual."""
    prof = getattr(ing, "prof", None)
    if prof is None:
        return
    try:
        summ = prof.summary(dict(ing.phase_seconds), (ing.opts or {}).get("workers"))
        try:
            from analyser.core import accel
            summ["device"] = accel.summary()
        except Exception:  # noqa: BLE001
            pass
        for line in prof.lines(summ):
            ing.note(f"ev{ing.ev_id} {line}", echo=False)
        job_result["profile"] = summ
        if getattr(ing, "speed_estimate", None):
            job_result["estimate"] = {k: ing.speed_estimate.get(k) for k in ("total", "first_results", "stages",
                                                                             "calibrated", "text")}
        run = record_run(ing, job_result)
        if run and run.get("estimate"):
            e = run["estimate"]
            ing.note(f"ev{ing.ev_id} actual {fmt_secs(run['actual'])} vs estimated {fmt_secs(e['low'])} - "
                     f"{fmt_secs(e['high'])}", echo=False)
        job_result["log"] = list(ing.log_tail)
        if getattr(ing, "deep_deferred", None):
            job_result["two_phase"] = {"phase": 1, "deferred": ing.deep_deferred}
    except Exception:  # noqa: BLE001
        pass


# ====================================================================== scheduling
HEAVY_S = 0.5     # predicted single-worker seconds from which a top-level file is scheduled first


def predicted_cost(name: str, size: int, opts: dict) -> float:
    g = group_of(name)
    per_item, per_mib = DEFAULT_COST[g]
    c = per_item + (size or 0) / 1048576.0 * per_mib
    ext = file_ext(name)
    if opts.get("ocr") and ext == "pdf":
        c += 1.0          # any PDF may be a scan: OCR stragglers are the main cause of an idle pool at the end
    if opts.get("ocr") and ext in ("tif", "tiff"):
        c += OCR_PAGE_S * 2
    if opts.get("ocr_images") and g == "picture":
        c += OCR_PAGE_S * 0.5
    return c


def schedule(ing) -> int:
    """Longest-first for the heavy top-level files (OCR candidates, big containers / mail stores), the rest in scan
    order. Only with a worker pool: item ids of top-level files are fixed at the scan, results are identical."""
    jobs = list(ing.pending)
    sizes = {}
    try:
        ids = [j["task"]["item_id"] for j in jobs]
        for i in range(0, len(ids), 900):
            part = ids[i:i + 900]
            sizes.update(ing.db.execute(f"SELECT id, size FROM items WHERE id IN ({','.join('?' * len(part))})",
                                        part).fetchall())
    except Exception:  # noqa: BLE001
        return 0
    costed = [(predicted_cost(j["task"]["name"], sizes.get(j["task"]["item_id"]) or 0, ing.opts), n, j)
              for n, j in enumerate(jobs)]
    heavy = sorted([x for x in costed if x[0] >= HEAVY_S], key=lambda x: (-x[0], x[1]))
    if not heavy:
        return 0
    rest = [x for x in costed if x[0] < HEAVY_S]
    ing.pending.clear()
    ing.pending.extend(j for _, _, j in heavy + rest)
    return len(heavy)
