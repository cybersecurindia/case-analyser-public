"""MIRA Process support endpoints (docs/DESKTOP.md): evidence pre-scan, case details, live processing
status, problem-item list and the processing report.

  GET  /api/process/defaults                 ingest option defaults + machine info for the options screen
  POST /api/process/scan {path}              quick, time-capped pre-scan of an evidence folder
  POST /api/process/check-folder {path, create?}  validate (or create) the folder a new case goes into
  GET  /api/cases/{c}/process/info           case_info key/values (+ id, path)
  PUT  /api/cases/{c}/process/info {k: v}    update whitelisted case_info keys (case_number, agency, ...)
  GET  /api/cases/{c}/process/status         jobs + evidence + item statistics + issues + live log
  GET  /api/cases/{c}/process/issues         paginated problem items (status <> 'ok'; ?status, ?reason, ?evidence_id)
  GET  /api/cases/{c}/process/stats          item statistics for a set of evidence (?evidence_ids=1,2: "this run")
  GET  /api/cases/{c}/process/problem-summary  problem items grouped by reason (explanation, examples, retry hint)
  GET  /api/cases/{c}/process/unknown-breakdown  'Unknown' category by extension / detected type
  POST /api/cases/{c}/process/retry          re-process problem items in place with new settings (job per evidence)
  POST /api/cases/{c}/process/report         write an HTML processing report into <case>/exports/
  POST /api/process/check-duplicate {path, kind, case}   fast fingerprint of a source vs the evidence of a case
  POST /api/cases/{c}/process/check-duplicate {path, kind}   same, case from the URL
  POST /api/cases/{c}/evidence/{id}/reprocess {scope: all|problems, options}   re-process one evidence (job)
  POST /api/cases/{c}/evidence/{id}/reingest {confirm?}   full re-ingest (refused if annotations exist, unless confirmed)
  GET  /api/cases/{c}/parsers                parsers changelog + which have run on this case
  POST /api/cases/{c}/reparse {parsers?, evidence_id?}   re-run newer parsers on stored natives (job)
  GET  /api/cases/{c}/items/{id}/content-source   where an item's content is read from (case store / source / image)
  (analyser/ingest/reprocess.py)
"""
from __future__ import annotations

import html
import os
import re
import threading
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from analyser.core.case import TOOL_NAME, TOOL_VERSION
from analyser.core.categories import GROUP_OF
from analyser.edition import LICENCE_MESSAGE, licence_ok
from analyser.ingest.options import DEFAULTS, file_ext, fs_path
from analyser.ingest.problems import RETRY_STATUSES, classify, describe

from ..state import actor_of, pid_alive, state_of
from ..util import human_size, iso, jloads, qmarks
from .cases import job_out, spawn_ingest

router = APIRouter()

ACTIVE = ("queued", "running")
STATUSES = ("ok", "encrypted", "corrupt", "limit", "unsupported", "error")
INFO_KEYS = ("name", "description", "examiner", "case_number", "agency", "unit", "offence", "notes")
ISSUES_MAX = 200
LOG_LINES = 50

ARCHIVE_EXT = {"zip", "7z", "rar", "tar", "tgz", "gz", "bz2", "tbz", "tbz2", "xz", "txz", "zst", "zstd", "lz",
               "lzma", "cab", "iso", "wim", "arj", "lzh", "lha", "cpio", "rpm", "deb", "dmg", "xar", "z", "001",
               "jar", "apk", "ipa"}
MAIL_STORE_EXT = {"pst", "ost", "mbox", "mbx", "mboxrd", "olm"}
EMAIL_EXT = {"eml", "msg", "emlx"}
PICTURE_EXT = {"jpg", "jpeg", "png", "bmp", "gif", "webp", "heic", "heif", "jfif"}
TIFF_EXT = {"tif", "tiff"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mask_options(opts: dict | None) -> dict:
    """Ingest options as stored on the evidence, without secrets (passwords are reduced to a count)."""
    o = dict(opts or {})
    if "passwords" in o:
        o["passwords"] = len(o.get("passwords") or [])
    if "bitlocker_keys" in o:      # disk images: recovery keys are secrets too
        o["bitlocker_keys"] = len(o.get("bitlocker_keys") or [])
    return o


# ===================================================================== defaults
@router.get("/process/defaults")
def process_defaults(request: Request):
    d = dict(DEFAULTS)
    d.pop("passwords", None)
    d.pop("skip_hashsets", None)
    return {"options": d, "cpu_count": os.cpu_count() or 2, "workspace": state_of(request).workspace,
            "platform": os.name}


@router.get("/process/mobile-decoders")
def mobile_decoders():
    """Mobile app decoders available for selective decoding (ingest option ``mobile_apps``; None = all)."""
    from analyser.extract.parsers.mobile import decoders
    try:
        ds = decoders()
    except Exception as e:  # noqa: BLE001 - a broken decoder module must not break the wizard
        return {"decoders": [], "error": f"{type(e).__name__}: {e}"}
    by: dict = {}
    for d in ds:            # one entry per app name (an app can have SQLite + file decoders)
        e = by.setdefault(d["name"], {"name": d["name"], "platforms": [], "kinds": []})
        if d.get("platform") and d["platform"] not in e["platforms"]:
            e["platforms"].append(d["platform"])
        if d.get("kind") and d["kind"] not in e["kinds"]:
            e["kinds"].append(d["kind"])
    return {"decoders": [by[k] for k in sorted(by, key=lambda n: (by[n]["platforms"][:1], n.lower()))]}


# ========================================================================= scan
class ScanIn(BaseModel):
    path: str
    max_seconds: float | None = 5.0


def _container_kind(ext: str, name: str, siblings: set[str]) -> str | None:
    if ext in MAIL_STORE_EXT:
        return "mail_store"
    if ext in EMAIL_EXT:
        return "email"
    if ext in ARCHIVE_EXT or re.fullmatch(r"r\d\d", ext or ""):
        return "archive"
    if not ext and (name + ".msf").lower() in siblings:  # Thunderbird mbox (no extension, has .msf index)
        return "mail_store"
    return None


def prescan(path: str, max_seconds: float = 5.0) -> dict:
    """Walk a folder for at most max_seconds and summarise what processing will find."""
    t0 = time.monotonic()
    max_seconds = max(0.2, min(float(max_seconds or 5.0), 60.0))
    root = os.path.abspath(os.path.expanduser(path.strip().strip('"')))
    out = {"path": root, "files": 0, "folders": 0, "bytes": 0, "partial": False, "seconds": 0.0, "errors": 0,
           "symlinks": 0, "hidden": 0, "top_ext": [], "containers": {"archives": 0, "mail_stores": 0, "emails": 0},
           "container_bytes": 0, "ocr_candidates": {"pdf": 0, "tiff": 0, "pictures": 0}, "largest": [],
           "container_samples": [], "oldest_mtime": None, "newest_mtime": None}
    exts: dict[str, list[int]] = {}
    largest: list[tuple[int, str]] = []
    samples: list[tuple[int, str, str]] = []
    oldest = newest = None
    stack = [(fs_path(root), "")]
    n = 0
    while stack:
        dpath, rel = stack.pop()
        try:
            with os.scandir(dpath) as it:
                entries = list(it)
        except OSError:
            out["errors"] += 1
            continue
        names = {e.name.lower() for e in entries}
        for e in entries:
            n += 1
            if n % 256 == 0 and time.monotonic() - t0 > max_seconds:
                out["partial"] = True
                break
            erel = f"{rel}/{e.name}" if rel else e.name
            try:
                if e.is_symlink():
                    out["symlinks"] += 1
                    continue
                if e.name.startswith("."):
                    out["hidden"] += 1
                if e.is_dir(follow_symlinks=False):
                    out["folders"] += 1
                    stack.append((e.path, erel))
                    continue
                if not e.is_file(follow_symlinks=False):
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                out["errors"] += 1
                continue
            size = st.st_size
            out["files"] += 1
            out["bytes"] += size
            ext = file_ext(e.name)
            x = exts.setdefault(ext, [0, 0])
            x[0] += 1
            x[1] += size
            m = st.st_mtime
            oldest = m if oldest is None or m < oldest else oldest
            newest = m if newest is None or m > newest else newest
            kind = _container_kind(ext, e.name.lower(), names)
            if kind:
                out["containers"][{"archive": "archives", "mail_store": "mail_stores", "email": "emails"}[kind]] += 1
                if kind != "email":
                    out["container_bytes"] += size
                    samples.append((size, erel, kind))
                    if len(samples) > 64:
                        samples.sort(reverse=True)
                        del samples[16:]
            if ext == "pdf":
                out["ocr_candidates"]["pdf"] += 1
            elif ext in TIFF_EXT:
                out["ocr_candidates"]["tiff"] += 1
            elif ext in PICTURE_EXT:
                out["ocr_candidates"]["pictures"] += 1
            largest.append((size, erel))
            if len(largest) > 64:
                largest.sort(reverse=True)
                del largest[5:]
        if out["partial"]:
            break
    largest.sort(reverse=True)
    samples.sort(reverse=True)
    out["largest"] = [{"path": p, "size": s} for s, p in largest[:5]]
    out["container_samples"] = [{"path": p, "size": s, "kind": k} for s, p, k in samples[:8]]
    out["top_ext"] = [{"ext": k, "count": v[0], "bytes": v[1]}
                      for k, v in sorted(exts.items(), key=lambda kv: (-kv[1][0], kv[0]))[:12]]
    out["distinct_ext"] = len(exts)
    out["containers"]["total"] = sum(out["containers"].values())
    out["oldest_mtime"] = iso(oldest)
    out["newest_mtime"] = iso(newest)
    out["seconds"] = round(time.monotonic() - t0, 3)
    return out


@router.post("/process/scan")
def scan(body: ScanIn):
    raw = (body.path or "").strip().strip('"')
    if not raw:
        raise HTTPException(400, "Folder path is required")
    path = os.path.abspath(os.path.expanduser(raw))
    if not os.path.exists(fs_path(path)):
        raise HTTPException(400, f"Folder not found: {path}")
    if not os.path.isdir(fs_path(path)):
        raise HTTPException(400, f"Evidence must be a folder (pre-extracted logical export), not a file: {path}")
    return prescan(path, body.max_seconds or 5.0)


class FolderIn(BaseModel):
    path: str
    create: bool = False


@router.post("/process/check-folder")
def check_folder(body: FolderIn):
    """Validate a case location (exists, is a folder, writable); optionally create it (e.g. Documents\\Cases)."""
    raw = (body.path or "").strip().strip('"')
    if not raw:
        raise HTTPException(400, "Folder path is required")
    path = os.path.abspath(os.path.expanduser(raw))
    created = False
    if body.create and not os.path.exists(fs_path(path)):
        try:
            os.makedirs(fs_path(path), exist_ok=True)
            created = True
        except OSError as e:
            raise HTTPException(400, f"Could not create folder: {e}")
    exists = os.path.exists(fs_path(path))
    is_dir = os.path.isdir(fs_path(path))
    return {"path": path, "exists": exists, "is_dir": is_dir, "created": created,
            "writable": bool(is_dir and os.access(fs_path(path), os.W_OK))}


# ========================================================================= info
def _info_out(case, cid: str) -> dict:
    info = case.info()
    out = {k: info.get(k, "") or "" for k in INFO_KEYS}
    out.update({"id": cid, "path": case.path, "created_at": iso(info.get("created_at")),
                "tool": info.get("tool"), "tool_version": info.get("tool_version")})
    return out


@router.get("/cases/{c}/process/info")
def get_info(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return _info_out(case, c)


@router.put("/cases/{c}/process/info")
def put_info(c: str, request: Request, body: dict = Body(...)):
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected a JSON object")
    unknown = sorted(k for k in body if k not in INFO_KEYS)
    if unknown:
        raise HTTPException(400, f"Unknown case field(s): {', '.join(unknown)} (allowed: {', '.join(INFO_KEYS)})")
    vals = {}
    for k, v in body.items():
        v = "" if v is None else str(v).strip()
        if len(v) > 4000:
            raise HTTPException(400, f"{k} is too long")
        vals[k] = v
    if "name" in vals and not vals["name"]:
        raise HTTPException(400, "Case name cannot be empty")
    st = state_of(request)
    with st.rw(c) as case:
        old = case.info()
        changed = {k: v for k, v in vals.items() if (old.get(k) or "") != v}
        for k, v in changed.items():
            case.set_info(k, v)
        if changed:
            case.audit("case.info", actor=actor_of(request), target=None, detail=changed)
        out = _info_out(case, c)
    st.drop_pool(st.case_path(c))
    return out


# ======================================================================= status
_STATS_CACHE: dict[tuple, tuple[float, tuple, dict]] = {}
_STATS_LOCK = threading.Lock()


def _ev_filter(evidence_id, alias: str = "") -> tuple[str, list]:
    """evidence_id: None (whole case), one id, or a list/tuple of ids."""
    if evidence_id is None:
        return "", []
    if isinstance(evidence_id, (list, tuple, set, frozenset)):
        ids = sorted({int(x) for x in evidence_id})
        if not ids:
            return " AND 0", []
        return f" AND {alias}evidence_id IN ({qmarks(len(ids))})", ids
    return f" AND {alias}evidence_id = ?", [int(evidence_id)]


def _ids_param(v: str | None) -> tuple[int, ...] | None:
    if v is None or v == "":
        return None
    try:
        return tuple(sorted({int(x) for x in str(v).split(",") if x.strip()}))
    except ValueError:
        raise HTTPException(400, "evidence_ids must be a comma-separated list of numbers")


def item_stats(con, evidence_id=None) -> dict:
    """Aggregate item statistics (whole case, or one evidence)."""
    wf, wp = _ev_filter(evidence_id)
    per_ev: dict[int, dict] = {}
    tot = {"items": 0, "files": 0, "pending": 0, "bytes": 0, "source_bytes": 0, "nested": 0, "containers": 0,
           "duplicates": 0, "by_status": {s: 0 for s in STATUSES}}
    for ev, st, cnt, size, src, nested, cont, dup in con.execute(
            "SELECT evidence_id, CASE WHEN category IS NULL THEN '_pending' ELSE status END, COUNT(*), "
            "COALESCE(SUM(size),0), COALESCE(SUM(CASE WHEN archive_depth=0 THEN size END),0), "
            "SUM(archive_depth>0), SUM(is_container), SUM(is_duplicate) "
            f"FROM items WHERE is_dir=0{wf} GROUP BY 1, 2", wp):
        d = per_ev.setdefault(ev, {"files": 0, "pending": 0, "bytes": 0, "source_bytes": 0, "nested": 0,
                                   "containers": 0, "duplicates": 0, "by_status": {s: 0 for s in STATUSES}})
        for target in (d, tot):
            target["files"] += cnt
            target["bytes"] += size
            target["source_bytes"] += src
            target["nested"] += nested or 0
            target["containers"] += cont or 0
            target["duplicates"] += dup or 0
            if st == "_pending":
                target["pending"] += cnt
            else:
                target["by_status"][st] = target["by_status"].get(st, 0) + cnt
    folders = {ev: n for ev, n in con.execute(
        f"SELECT evidence_id, COUNT(*) FROM items WHERE is_dir=1{wf} GROUP BY 1", wp)}
    for ev, d in per_ev.items():
        d["folders"] = folders.get(ev, 0)
        d["items"] = d["files"] + d["folders"]
    tot["folders"] = sum(folders.values())
    tot["items"] = tot["files"] + tot["folders"]
    tot["expanded"] = con.execute(
        "SELECT COUNT(*) FROM items WHERE is_dir=0 AND is_container=1 AND id IN "
        f"(SELECT parent_id FROM items WHERE archive_depth>0{wf}){wf}", wp + wp).fetchone()[0]
    ocr_docs, ocr_pages = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(json_extract(meta, '$.ocr.pages_ocr')),0) FROM items "
        f"WHERE meta LIKE '%\"pages_ocr\"%'{wf}", wp).fetchone()
    tot["ocr_docs"] = ocr_docs
    tot["ocr_pages"] = int(ocr_pages or 0)
    tot["needs_ocr"] = con.execute(
        f"SELECT COUNT(*) FROM items WHERE meta LIKE '%\"ocr_unavailable\"%'{wf}", wp).fetchone()[0]
    ewf, ewp = _ev_filter(evidence_id, "i.")
    tot["emails"] = con.execute(f"SELECT COUNT(*) FROM emails e JOIN items i ON i.id=e.item_id WHERE 1=1{ewf}",
                                ewp).fetchone()[0]
    tot["artifacts"] = con.execute(
        f"SELECT COUNT(*) FROM artifacts a JOIN items i ON i.id=a.item_id WHERE 1=1{ewf}", ewp).fetchone()[0]
    tot["keyword_items"] = con.execute(
        f"SELECT COUNT(DISTINCT k.item_id) FROM keyword_hits k JOIN items i ON i.id=k.item_id WHERE 1=1{ewf}",
        ewp).fetchone()[0]
    by_cat = [{"category": cat, "group": GROUP_OF.get(cat, "Other"), "count": n, "bytes": b}
              for cat, n, b in con.execute(
                  "SELECT category, COUNT(*), COALESCE(SUM(size),0) FROM items "
                  f"WHERE is_dir=0 AND category IS NOT NULL{wf} GROUP BY category ORDER BY 2 DESC", wp)]
    issues = [{"id": r[0], "evidence_id": r[1], "name": r[2], "vpath": r[3], "status": r[4], "detail": r[5],
               "category": r[6], "size": r[7], "depth": r[8]}
              for r in con.execute(
                  "SELECT id, evidence_id, name, vpath, status, status_detail, category, size, archive_depth "
                  f"FROM items WHERE status <> 'ok'{wf} ORDER BY id DESC LIMIT {ISSUES_MAX}", wp)]
    reasons = [{"status": r[0], "reason": r[1], "count": r[2]} for r in con.execute(
        "SELECT status, COALESCE(substr(status_detail, 1, 100), ''), COUNT(*) FROM items "
        f"WHERE status <> 'ok'{wf} GROUP BY 1, 2 ORDER BY 3 DESC, 1 LIMIT 40", wp)]
    return {"totals": tot, "per_evidence": per_ev, "by_category": by_cat, "issues": issues, "issue_reasons": reasons}


def _cached_stats(path: str, con, evidence_id: int | None, signature: tuple, fresh: bool) -> dict:
    key = (path, evidence_id)
    now = time.monotonic()
    with _STATS_LOCK:
        hit = _STATS_CACHE.get(key)
    if hit and not fresh and hit[0] > now and hit[1] == signature:
        return hit[2]
    t = time.monotonic()
    v = item_stats(con, evidence_id)
    took = time.monotonic() - t
    ttl = min(15.0, max(0.8, took * 4))  # big cases are re-aggregated less often
    with _STATS_LOCK:
        if len(_STATS_CACHE) > 64:
            _STATS_CACHE.clear()
        _STATS_CACHE[key] = (time.monotonic() + ttl, signature, v)
    v = dict(v)
    v["took_ms"] = round(took * 1000, 1)
    return v


def _log_file_tail(case_path: str, job_id: int, n: int = LOG_LINES) -> list[dict]:
    f = os.path.join(case_path, "logs", f"ingest-{job_id}.log")
    try:
        with open(f, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 24_000))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    out = []
    for line in data.splitlines()[-n:]:
        m = re.match(r"^\[ingest (\d\d:\d\d:\d\d)\] (.*)$", line)
        msg = m.group(2) if m else line
        level = "error" if re.search(r"Traceback|Error|FAILED|Exception", msg) else "info"
        out.append({"t": None, "clock": m.group(1) if m else None, "level": level, "msg": msg})
    return out


def live_job(r, now: float) -> dict:
    """job_out + live progress (rates/ETA/current item) for an ingest job."""
    j = job_out(r)
    res = j.get("result") if isinstance(j.get("result"), dict) else {}
    params = j.get("params") or {}
    j["evidence_id"] = params.get("evidence_id")
    active = j["status"] in ACTIVE
    started, finished = r["started_at"], r["finished_at"]
    j["elapsed"] = round((finished or now) - started, 1) if started else None
    live = res if res.get("live") is not None or "items_per_sec" in res else {}
    j["items_per_sec"] = live.get("items_per_sec")
    j["avg_items_per_sec"] = live.get("avg_items_per_sec")
    if j["items_per_sec"] is None and started and not active and res.get("items"):
        j["items_per_sec"] = res.get("items_per_sec") or round(res["items"] / max((finished or now) - started, 1e-6), 2)
    j["current"] = live.get("current") if active else None
    j["current_secs"] = live.get("current_secs") if active else None
    j["bytes_done"] = live.get("bytes_real_done", res.get("bytes"))
    j["bytes_total"] = live.get("bytes_total", res.get("bytes"))
    j["bytes_processed"] = live.get("bytes_done", res.get("bytes_processed"))
    j["phases"] = live.get("phases") or res.get("phases") or {}
    j["warnings"] = live.get("warnings", res.get("warnings"))
    eta = None
    if active and j["phase"] == "process" and j["total"] > j["done"]:
        rate = j["items_per_sec"] or 0
        if rate > 0:
            eta = (j["total"] - j["done"]) / rate
        bt, bd = j["bytes_total"] or 0, j["bytes_done"] or 0
        ps = live.get("phase_seconds") or 0
        if bt > 0 and 0 < bd < bt and ps > 5:  # byte-based estimate is steadier for big files
            eta_b = (bt - bd) / (bd / ps)
            eta = eta_b if eta is None else (eta + eta_b) / 2
    j["eta_seconds"] = round(eta, 1) if eta is not None else None
    j["alive"] = pid_alive(r["pid"]) if (active and j["status"] == "running" and r["pid"]) else None
    if isinstance(j.get("result"), dict):  # the log tail is returned once, at the top level
        j["result"] = {k: v for k, v in j["result"].items() if k not in ("log", "traceback")}
    return j


@router.get("/cases/{c}/process/status")
def process_status(c: str, request: Request, evidence_id: int | None = None, log_job: int | None = None,
                   fresh: bool = False):
    st = state_of(request)
    now = time.time()
    with st.ro(c) as case:
        con = case.db
        info = _info_out(case, c)
        rows = con.execute("SELECT * FROM jobs WHERE kind='ingest' ORDER BY id DESC LIMIT 200").fetchall()
        try:
            from analyser.ingest.reprocess import parsers_status as _ps
            ps = _ps(con)
            parsers_state = {k: ps[k] for k in ("current", "case_version", "pending", "up_to_date", "applied")}
        except Exception:  # noqa: BLE001 - never break the dashboard
            parsers_state = None
        jobs = [live_job(r, now) for r in rows]
        others = [job_out(r) for r in con.execute(
            f"SELECT * FROM jobs WHERE kind<>'ingest' AND status IN ({qmarks(len(ACTIVE))}) ORDER BY id DESC",
            ACTIVE)]
        signature = tuple((j["id"], j["status"], j["phase"]) for j in jobs)
        stats = _cached_stats(case.path, con, evidence_id, signature, fresh)
        evidence = []
        latest_job: dict[int, dict] = {}
        from analyser.features.images import evidence_kinds
        kinds = evidence_kinds(con)
        for j in jobs:
            if j["evidence_id"] is not None and j["evidence_id"] not in latest_job:
                latest_job[j["evidence_id"]] = j
        try:
            from analyser.ingest.reprocess import already_present_summary
            present = already_present_summary(con)
        except Exception:  # noqa: BLE001
            present = {}
        for r in con.execute("SELECT ev.*, cu.name AS cust FROM evidence ev "
                             "LEFT JOIN custodians cu ON cu.id = ev.custodian_id ORDER BY ev.id"):
            opts = _mask_options(jloads(r["options"], {}))
            ev_stats = stats["per_evidence"].get(r["id"]) or {}
            jb = latest_job.get(r["id"])
            evidence.append({
                "mode": opts.get("mode") or "all", "already_present": present.get(r["id"]),
                "id": r["id"], "label": r["label"], "source_root": r["source_root"], "custodian": r["cust"],
                "added_at": iso(r["added_at"]), "added_by": r["added_by"], "status": r["status"],
                "item_count": r["item_count"] or 0, "total_bytes": r["total_bytes"] or 0,
                "manifest_sha256": r["manifest_sha256"], "notes": opts.pop("notes", None) or "", "options": opts,
                "stats": ev_stats, "job_id": jb["id"] if jb else None, "kind": kinds.get(r["id"], "folder")})
        # log tail: requested job, else the running one, else the newest
        focus = None
        if log_job is not None:
            focus = next((r for r in rows if r["id"] == log_job), None)
        if focus is None:
            focus = next((r for r in rows if r["status"] in ACTIVE), rows[0] if rows else None)
        log_lines: list = []
        if focus is not None:
            res = jloads(focus["result"], {}) or {}
            log_lines = res.get("log") if isinstance(res, dict) and isinstance(res.get("log"), list) else []
            if not log_lines:
                log_lines = _log_file_tail(case.path, focus["id"])
            if isinstance(res, dict) and res.get("traceback") and focus["status"] == "failed":
                log_lines = log_lines + [{"t": None, "level": "error", "msg": line}
                                         for line in str(res["traceback"]).strip().splitlines()[-12:]]
    active = [j for j in jobs if j["status"] in ACTIVE]
    first_start = min((r["started_at"] for r in rows if r["started_at"]), default=None)
    last_end = max((r["finished_at"] for r in rows if r["finished_at"]), default=None)
    return {
        "case": info, "now": iso(now), "active": bool(active),
        "running_job_id": active[-1]["id"] if active else None,
        "jobs": jobs, "background_jobs": others, "evidence": evidence,
        "totals": stats["totals"], "by_category": stats["by_category"], "issues": stats["issues"],
        "issue_reasons": stats["issue_reasons"],
        "log": {"job_id": focus["id"] if focus is not None else None, "lines": log_lines[-LOG_LINES:]},
        "first_started_at": iso(first_start), "last_finished_at": iso(last_end),
        "processing_seconds": round(sum((j["elapsed"] or 0) for j in jobs), 1),
        "stats_ms": stats.get("took_ms"),
        "parsers": parsers_state,
    }


@router.get("/cases/{c}/process/issues")
def process_issues(c: str, request: Request, status: str | None = None, evidence_id: int | None = None,
                   q: str | None = None, page: int = 1, page_size: int = 100, reason: str | None = None):
    page = max(1, page)
    page_size = max(1, min(page_size, 1000))
    where, params = ["status <> 'ok'"], []
    if status:
        sts = [s for s in status.split(",") if s]
        bad = [s for s in sts if s not in STATUSES]
        if bad:
            raise HTTPException(400, f"Unknown status: {', '.join(bad)}")
        where.append(f"status IN ({qmarks(len(sts))})")
        params += sts
    if evidence_id is not None:
        where.append("evidence_id = ?")
        params.append(evidence_id)
    if q:
        where.append("(vpath LIKE ? ESCAPE '\\' OR status_detail LIKE ? ESCAPE '\\')")
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        params += [like, like]
    w = " AND ".join(where)
    with state_of(request).ro(c) as case:
        con = case.db
        reasons = {r for r in (reason or "").split(",") if r}
        if reasons:  # reason buckets are computed in Python (analyser/ingest/problems.py)
            ids = [i for i, st, det in con.execute(f"SELECT id, status, status_detail FROM items WHERE {w} "
                                                   "ORDER BY id DESC", params) if classify(st, det) in reasons]
            total = len(ids)
            pick = ids[(page - 1) * page_size: page * page_size]
            w, params = f"id IN ({qmarks(len(pick))})" if pick else "0", list(pick)
            page_args: list = [len(pick) or 1, 0]
        else:
            total = con.execute(f"SELECT COUNT(*) FROM items WHERE {w}", params).fetchone()[0]
            page_args = [page_size, (page - 1) * page_size]
        counts = {s: n for s, n in con.execute(
            "SELECT status, COUNT(*) FROM items WHERE status <> 'ok'"
            + (" AND evidence_id = ?" if evidence_id is not None else "") + " GROUP BY status",
            [evidence_id] if evidence_id is not None else [])}
        items = [{"id": r[0], "evidence_id": r[1], "name": r[2], "vpath": r[3], "status": r[4], "detail": r[5],
                  "category": r[6], "size": r[7], "depth": r[8]}
                 for r in con.execute(
                     "SELECT id, evidence_id, name, vpath, status, status_detail, category, size, archive_depth "
                     f"FROM items WHERE {w} ORDER BY id DESC LIMIT ? OFFSET ?",
                     params + page_args)]
    for it in items:
        it["reason"] = classify(it["status"], it["detail"])
    return {"total": total, "page": page, "page_size": page_size, "counts": counts, "items": items}


@router.get("/cases/{c}/process/stats")
def process_stats(c: str, request: Request, evidence_ids: str | None = None):
    """Item statistics for a subset of the evidence (MIRA Process's "This run" scope)."""
    ids = _ids_param(evidence_ids)
    with state_of(request).ro(c) as case:
        con = case.db
        sig = tuple(tuple(r) for r in con.execute(
            "SELECT id, status, phase FROM jobs WHERE kind='ingest' ORDER BY id DESC LIMIT 200"))
        v = _cached_stats(case.path, con, ids, sig, False)
    return {"evidence_ids": list(ids) if ids is not None else None, "totals": v["totals"],
            "by_category": v["by_category"], "issue_reasons": v["issue_reasons"]}


_RATIO = re.compile(r"ratio (\d+):1|exceeds ([\d.]+):1")
_EXPANDS = re.compile(r"-> (\d+) bytes|expands to >?(\d+) bytes")
_STATUS_RANK = {s: i for i, s in enumerate(("limit", "encrypted", "error", "corrupt", "unsupported"))}


@router.get("/cases/{c}/process/problem-summary")
def problem_summary(c: str, request: Request, evidence_id: int | None = None, evidence_ids: str | None = None,
                    examples: int = 3):
    """Problem items grouped by reason bucket, with plain-words explanation, what to do, examples and
    whether "Retry with new settings" can help (analyser/ingest/problems.py)."""
    ids = _ids_param(evidence_ids) if evidence_ids else evidence_id
    wf, wp = _ev_filter(ids)
    examples = max(0, min(int(examples), 10))
    groups: dict[str, dict] = {}
    with state_of(request).ro(c) as case:
        for iid, ev, vpath, name, st, det, size in case.db.execute(
                "SELECT id, evidence_id, vpath, name, status, status_detail, size FROM items "
                f"WHERE status <> 'ok'{wf} ORDER BY id", wp):
            key = classify(st, det)
            g = groups.get(key)
            if g is None:
                g = groups[key] = {**describe(key), "count": 0, "bytes": 0, "evidence": {}, "examples": [],
                                   "details": {}, "hints": {}}
            g["count"] += 1
            g["bytes"] += size or 0
            g["evidence"][ev] = g["evidence"].get(ev, 0) + 1
            if len(g["examples"]) < examples:
                g["examples"].append({"id": iid, "evidence_id": ev, "vpath": vpath, "name": name, "detail": det})
            d = (det or "")[:160]
            if len(g["details"]) < 50 or d in g["details"]:
                g["details"][d] = g["details"].get(d, 0) + 1
            if key == "limit:ratio" and det:
                m = _RATIO.search(det)
                if m and m.group(1):
                    g["hints"]["ratio_max"] = max(g["hints"].get("ratio_max", 0), int(m.group(1)))
                m = _EXPANDS.search(det)
                if m:
                    b = int(m.group(1) or m.group(2))
                    g["hints"]["expanded_max"] = max(g["hints"].get("expanded_max", 0), b)
    out = []
    for g in groups.values():
        g["detail_sample"] = max(g.pop("details").items(), key=lambda kv: kv[1])[0] if g.get("details") else ""
        g["evidence"] = [{"evidence_id": k, "count": v} for k, v in sorted(g["evidence"].items())]
        out.append(g)
    out.sort(key=lambda g: (_STATUS_RANK.get(g["status"], 9), -g["count"]))
    by_status = {s: 0 for s in STATUSES if s != "ok"}
    for g in out:
        by_status[g["status"]] = by_status.get(g["status"], 0) + g["count"]
    return {"total": sum(g["count"] for g in out), "by_status": by_status, "groups": out,
            "retry_statuses": list(RETRY_STATUSES)}


# Extensions often seen as 'Unknown' and what they are (shown next to the breakdown)
UNKNOWN_HINTS = {
    "": "no file extension — type decided by content only",
    "bin": "raw binary data", "dat": "application data file", "tmp": "temporary file", "db-wal": "SQLite write-ahead log",
    "db-shm": "SQLite shared memory", "journal": "SQLite journal", "ldb": "LevelDB table (browser / app storage)",
    "idx": "index file", "pak": "application resource pack", "crdownload": "incomplete Chrome download",
    "part": "incomplete download", "enc": "encrypted application data", "crypt14": "WhatsApp encrypted backup",
    "crypt15": "WhatsApp encrypted backup", "thumbnails": "Android thumbnail cache", "nomedia": "Android marker file",
    "exo": "ExoPlayer media cache chunk", "cache": "application cache", "ds_store": "macOS folder metadata",
}


@router.get("/cases/{c}/process/unknown-breakdown")
def unknown_breakdown(c: str, request: Request, evidence_id: int | None = None, evidence_ids: str | None = None,
                      limit: int = 25):
    """Items in the 'Unknown' category grouped by file extension, with detected MIME type, status and samples."""
    ids = _ids_param(evidence_ids) if evidence_ids else evidence_id
    wf, wp = _ev_filter(ids)
    limit = max(1, min(int(limit), 200))
    base = f"FROM items WHERE is_dir=0 AND category='Unknown'{wf}"
    with state_of(request).ro(c) as case:
        con = case.db
        total, total_bytes = con.execute(f"SELECT COUNT(*), COALESCE(SUM(size),0) {base}", wp).fetchone()
        rows = con.execute(f"SELECT LOWER(COALESCE(ext,'')), COUNT(*), COALESCE(SUM(size),0) {base} "
                           "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT ?", wp + [limit]).fetchall()
        exts = []
        for ext, n, b in rows:
            mimes = [{"mime": m or "", "count": k} for m, k in con.execute(
                f"SELECT mime, COUNT(*) {base} AND LOWER(COALESCE(ext,''))=? GROUP BY 1 ORDER BY 2 DESC LIMIT 3",
                wp + [ext])]
            sts = {s: k for s, k in con.execute(
                f"SELECT status, COUNT(*) {base} AND LOWER(COALESCE(ext,''))=? GROUP BY 1", wp + [ext])}
            samples = [{"id": i, "name": nm, "vpath": vp, "size": sz} for i, nm, vp, sz in con.execute(
                f"SELECT id, name, vpath, size {base} AND LOWER(COALESCE(ext,''))=? ORDER BY size DESC LIMIT 3",
                wp + [ext])]
            exts.append({"ext": ext, "count": n, "bytes": b, "mimes": mimes, "status": sts, "samples": samples,
                         "hint": UNKNOWN_HINTS.get(ext)})
        by_status = {s: k for s, k in con.execute(f"SELECT status, COUNT(*) {base} GROUP BY 1", wp)}
        by_mime = [{"mime": m or "", "count": k, "bytes": b} for m, k, b in con.execute(
            f"SELECT mime, COUNT(*), COALESCE(SUM(size),0) {base} GROUP BY 1 ORDER BY 2 DESC LIMIT 10", wp)]
    return {"total": total, "bytes": total_bytes, "extensions": exts, "by_status": by_status, "by_mime": by_mime}


class RetryIn(BaseModel):
    evidence_id: int | None = None
    evidence_ids: list[int] | None = None
    statuses: list[str] = ["limit", "error", "corrupt", "encrypted"]
    reasons: list[str] | None = None
    options: dict | None = None


@router.post("/cases/{c}/process/retry")
def process_retry(c: str, body: RetryIn, request: Request):
    """Re-process problem items in place with new settings (analyser/ingest/retry.py). One job per evidence;
    jobs run one after another like ingests."""
    if not licence_ok():
        raise HTTPException(403, LICENCE_MESSAGE)
    bad = [s for s in body.statuses if s not in RETRY_STATUSES]
    if bad or not body.statuses:
        raise HTTPException(400, f"statuses must be some of: {', '.join(RETRY_STATUSES)}")
    opts = dict(body.options or {})
    unknown = sorted(k for k in opts if k not in ("max_ratio", "ratio_min_bytes", "max_depth", "max_members",
                                                    "max_expand_bytes", "passwords"))
    if unknown:
        raise HTTPException(400, f"Unknown retry option(s): {', '.join(unknown)}")
    for k in ("max_ratio", "ratio_min_bytes", "max_depth", "max_members", "max_expand_bytes"):
        v = opts.get(k)
        if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0):
            raise HTTPException(400, f"{k} must be a non-negative number")
    if opts.get("passwords") is not None and not isinstance(opts["passwords"], list):
        raise HTTPException(400, "passwords must be a list")
    from analyser.ingest.retry import create_retry_jobs
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        if body.evidence_id is not None and not case.db.execute(
                "SELECT 1 FROM evidence WHERE id=?", (body.evidence_id,)).fetchone():
            raise HTTPException(404, f"Evidence not found: {body.evidence_id}")
        try:
            scope = body.evidence_ids if body.evidence_ids else body.evidence_id
            jobs = create_retry_jobs(case, scope, body.statuses, body.reasons, opts, actor)
        except (TypeError, ValueError) as e:
            raise HTTPException(400, f"Invalid option: {e}")
        case_path = case.path
        ids = [j["job_id"] for j in jobs]
        busy = [r["pid"] for r in case.db.execute(
            f"SELECT pid FROM jobs WHERE kind='ingest' AND id NOT IN ({qmarks(len(ids) or 1)}) AND pid IS NOT NULL "
            "AND status IN ('running', 'queued')", ids or [-1])]
    if not jobs:
        raise HTTPException(400, "No matching problem items to retry")
    queued = any(pid_alive(p) for p in busy)
    if not queued:
        try:
            pid = spawn_ingest(case_path, jobs[0]["job_id"])   # the process drains the remaining queued jobs
            with st.rw(path=case_path) as case:
                case.db.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (pid, jobs[0]["job_id"]))
        except Exception as e:  # noqa: BLE001
            with st.rw(path=case_path) as case:
                for j in jobs:
                    case.job_update(j["job_id"], status="failed", message=f"Could not start retry process: {e}",
                                    finished_at=time.time())
            raise HTTPException(500, f"Could not start retry process: {e}")
    return {"jobs": jobs, "queued": queued, "items": sum(j["items"] for j in jobs)}


# ======================================================================= report
def _e(v) -> str:
    return html.escape("" if v is None else str(v))


def _fmt_secs(s) -> str:
    if s is None:
        return "—"
    s = int(round(float(s)))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


def _fmt_n(n) -> str:
    try:
        return f"{int(n):,}"
    except (TypeError, ValueError):
        return "—"


def _when(t) -> str:
    v = iso(t) if not isinstance(t, str) else t
    return v.replace("T", " ").replace("Z", " UTC") if v else "—"


REPORT_CSS = """
body{font:13px/1.5 'Segoe UI',Roboto,Arial,sans-serif;color:#1b2330;margin:0;background:#f4f6f9}
.wrap{max-width:1100px;margin:0 auto;padding:28px 32px;background:#fff;min-height:100vh}
h1{font-size:22px;margin:0 0 2px}h2{font-size:15px;margin:26px 0 8px;padding-bottom:4px;border-bottom:2px solid #1f6fd1}
.sub{color:#5b6576}.kv{display:grid;grid-template-columns:180px 1fr;gap:3px 12px;margin-top:12px}
.kv div:nth-child(odd){color:#5b6576}.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:8px}
.tile{border:1px solid #dde2ea;border-radius:8px;padding:8px 10px}.tile b{display:block;font-size:18px}
.tile span{color:#5b6576;font-size:12px}table{width:100%;border-collapse:collapse;margin-top:6px;font-size:12px}
th{text-align:left;background:#eef2f7;padding:5px 7px;border-bottom:1px solid #c9d0db;white-space:nowrap}
td{padding:5px 7px;border-bottom:1px solid #e5e9ef;vertical-align:top}.num{text-align:right;white-space:nowrap}
.mono{font-family:Consolas,'JetBrains Mono',monospace;font-size:11.5px;word-break:break-all}
.st{font-weight:600}.st-ok{color:#198a4f}.st-encrypted,.st-limit{color:#b7700c}.st-corrupt,.st-error,.st-failed{color:#d23c3c}
.foot{margin-top:28px;color:#6f7889;font-size:11.5px;border-top:1px solid #dde2ea;padding-top:8px}
@media print{body{background:#fff}.wrap{padding:0}}
"""


def build_processing_report(case, cid: str, st_payload: dict, actor: str | None) -> str:
    info = st_payload["case"]
    tot = st_payload["totals"]
    jobs = st_payload["jobs"]
    by_ev_job = {}
    for j in jobs:
        if j.get("evidence_id") is not None and j["evidence_id"] not in by_ev_job:
            by_ev_job[j["evidence_id"]] = j
    con = case.db
    kw = [(r[0], r[1], r[2]) for r in con.execute(
        "SELECT l.name, (SELECT COUNT(*) FROM keywords k WHERE k.list_id=l.id), "
        "(SELECT COUNT(DISTINCT h.item_id) FROM keyword_hits h JOIN keywords k ON k.id=h.keyword_id "
        "WHERE k.list_id=l.id) FROM keyword_lists l ORDER BY l.id")]
    p = []
    a = p.append
    a(f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>Processing report — {_e(info.get('name'))}</title>"
      f"<style>{REPORT_CSS}</style></head><body><div class='wrap'>")
    a(f"<h1>Processing report</h1><div class='sub'>{_e(info.get('name'))}"
      f"{' · ' + _e(info.get('case_number')) if info.get('case_number') else ''}</div>")
    a("<div class='kv'>")
    for label, v in (("Case name", info.get("name")), ("Case number / reference", info.get("case_number")),
                     ("Agency / unit", " / ".join(x for x in (info.get("agency"), info.get("unit")) if x)),
                     ("Examiner", info.get("examiner")), ("Description", info.get("description")),
                     ("Case folder", info.get("path")), ("Case created", _when(info.get("created_at"))),
                     ("Processing started", _when(st_payload.get("first_started_at"))),
                     ("Processing finished", _when(st_payload.get("last_finished_at"))),
                     ("Report generated", _when(time.time()) + (f" by {actor}" if actor else "")),
                     ("Software", f"{TOOL_NAME} {TOOL_VERSION}")):
        cls = " class='mono'" if label == "Case folder" else ""
        a(f"<div>{_e(label)}</div><div{cls}>{_e(v) if v else '—'}</div>")
    a("</div>")

    a("<h2>Summary</h2><div class='tiles'>")
    bs = tot.get("by_status", {})
    problems = sum(v for k, v in bs.items() if k != "ok")
    for label, v in (("Evidence sources", _fmt_n(len(st_payload["evidence"]))), ("Items", _fmt_n(tot.get("items"))),
                     ("Files (incl. nested)", _fmt_n(tot.get("files"))), ("Source data", human_size(tot.get("source_bytes"))),
                     ("Containers expanded", _fmt_n(tot.get("expanded"))), ("Nested items", _fmt_n(tot.get("nested"))),
                     ("E-mails", _fmt_n(tot.get("emails"))), ("Parsed artifacts", _fmt_n(tot.get("artifacts"))),
                     ("OCR documents / pages", f"{_fmt_n(tot.get('ocr_docs'))} / {_fmt_n(tot.get('ocr_pages'))}"),
                     ("Duplicates", _fmt_n(tot.get("duplicates"))), ("Items with problems", _fmt_n(problems)),
                     ("Processing time", _fmt_secs(st_payload.get("processing_seconds")))):
        a(f"<div class='tile'><b>{_e(v)}</b><span>{_e(label)}</span></div>")
    a("</div>")

    a("<h2>Evidence sources</h2><table><tr><th>#</th><th>Label</th><th>Custodian</th><th>Source folder</th>"
      "<th>Status</th><th class='num'>Items</th><th class='num'>Size</th><th>Duration</th><th>Manifest SHA-256</th></tr>")
    for ev in st_payload["evidence"]:
        j = by_ev_job.get(ev["id"]) or {}
        a(f"<tr><td>{ev['id']}</td><td><b>{_e(ev['label'])}</b>"
          f"{'<div class=sub>' + _e(ev['notes']) + '</div>' if ev.get('notes') else ''}</td>"
          f"<td>{_e(ev.get('custodian') or '—')}</td><td class='mono'>{_e(ev['source_root'])}</td>"
          f"<td class='st st-{_e(ev['status'])}'>{_e(ev['status'])}</td><td class='num'>{_fmt_n(ev['item_count'])}</td>"
          f"<td class='num'>{_e(human_size(ev['total_bytes']))}</td><td>{_fmt_secs(j.get('elapsed'))}</td>"
          f"<td class='mono'>{_e(ev.get('manifest_sha256') or '—')}</td></tr>")
    a("</table>")

    a("<h2>Processing options</h2><table><tr><th>Evidence</th><th>Natives</th><th>Containers</th><th>OCR</th>"
      "<th>Content</th><th>Workers</th></tr>")
    for ev in st_payload["evidence"]:
        o = {**DEFAULTS, **(ev.get("options") or {})}
        cont = ("expanded, max depth " + str(o.get("max_depth")) if o.get("expand_archives") else "not expanded")
        if o.get("passwords"):
            cont += f", {o['passwords']} password(s) supplied"
        if o.get("use_external_tools"):
            cont += ", 7-Zip/external tools"
        ocr = "off"
        if o.get("ocr") or o.get("ocr_images"):
            ocr = ", ".join(x for x in ("scanned PDFs/TIFF" if o.get("ocr") else "", "pictures" if o.get("ocr_images") else "") if x)
            ocr += f" ({_e(o.get('ocr_langs'))}, engine {_e(o.get('ocr_engine'))})"
        content = ", ".join(x for x in ("entities" if o.get("extract_entities") else "",
                                         "thumbnails" if o.get("thumbnails") else "") if x) or "—"
        a(f"<tr><td>{_e(ev['label'])}</td><td>{'self-contained (copied)' if o.get('store_natives') else 'index only'}</td>"
          f"<td>{_e(cont)}</td><td>{ocr}</td><td>{_e(content)}</td><td>{_e(o.get('workers') or 'auto')}</td></tr>")
    a("</table>")
    from analyser.ingest.options import decoders_limited_text
    for ev in st_payload["evidence"]:
        lim = decoders_limited_text(ev.get("options") or {})
        if lim:
            a(f"<p class='sub'>{_e(ev['label'])}: {_e(lim)} (other apps' files were indexed but not decoded).</p>")
    try:   # targeted processing (analyser/ingest/targeted.py): scope, module versions, files not selected
        from analyser.ingest.targeted import module_info, requested, scope_text, history_text, skipped_steps
        from analyser.ingest.targeted import listing_text
        for ev in st_payload["evidence"]:
            eo = ev.get("options") or {}
            txt = scope_text(eo)
            if txt:
                mods = ", ".join(f"{m['label']} v{m['version']}" for m in module_info(requested(eo) or []))
                lt = listing_text(eo) if (eo.get("targeted_result") or {}).get("listing") else None
                a(f"<p class='sub'><b>{_e(ev['label'])}: {_e(txt)}</b> ({_e(mods)}). Only files the module needs "
                  f"were read and analysed; every other file was listed with its file-system metadata (content not "
                  f"read or hashed for loose / disk-image files)."
                  + (f" Listing mode: {_e(lt)}." if lt else "")
                  + f" Not run: {_e('; '.join(skipped_steps(requested(eo) or [])))}."
                  f" Use “Process fully” to complete the processing.</p>")
            elif history_text(eo):
                a(f"<p class='sub'>{_e(ev['label'])}: {_e(history_text(eo))}.</p>")
    except Exception:  # noqa: BLE001 - never break the report
        pass
    a("<p class='sub'>MD5, SHA-1 and SHA-256 are computed for every file and every nested item. "
      "Exact duplicates are identified case-wide by SHA-256.</p>")

    a("<h2>Items by category</h2><table><tr><th>Category</th><th>Group</th><th class='num'>Items</th>"
      "<th class='num'>Size</th></tr>")
    for r in st_payload["by_category"]:
        a(f"<tr><td>{_e(r['category'])}</td><td>{_e(r['group'])}</td><td class='num'>{_fmt_n(r['count'])}</td>"
          f"<td class='num'>{_e(human_size(r['bytes']))}</td></tr>")
    a("</table>")

    a("<h2>Item status</h2><table><tr><th>Status</th><th class='num'>Items</th><th>Meaning</th></tr>")
    meaning = {"ok": "processed normally", "encrypted": "password protected — content not examined",
               "corrupt": "damaged / unreadable file", "limit": "skipped by a safety limit (depth, size, ratio)",
               "unsupported": "format or tool not available — recorded, not examined",
               "error": "processing error"}
    for s in STATUSES:
        a(f"<tr><td class='st st-{s}'>{s}</td><td class='num'>{_fmt_n(bs.get(s, 0))}</td><td>{meaning[s]}</td></tr>")
    a("</table>")
    if st_payload["issue_reasons"]:
        buckets: dict[str, int] = {}
        for st_, det in con.execute("SELECT status, status_detail FROM items WHERE status <> 'ok'"):
            k = classify(st_, det)
            buckets[k] = buckets.get(k, 0) + 1
        a("<h2>Problem items by reason</h2><table><tr><th>Status</th><th>Reason</th><th>Meaning / what to do</th>"
          "<th class='num'>Items</th></tr>")
        for k, n in sorted(buckets.items(), key=lambda kv: -kv[1]):
            d = describe(k)
            a(f"<tr><td class='st st-{_e(d['status'])}'>{_e(d['status'])}</td><td>{_e(d['title'])}</td>"
              f"<td>{_e(d['explain'])} {_e(d['action'])}</td><td class='num'>{_fmt_n(n)}</td></tr>")
        a("</table>")
        a("<h2>Problem item details (recorded messages)</h2><table><tr><th>Status</th><th>Detail</th><th class='num'>Items</th></tr>")
        for r in st_payload["issue_reasons"]:
            a(f"<tr><td class='st st-{_e(r['status'])}'>{_e(r['status'])}</td><td>{_e(r['reason'] or '—')}</td>"
              f"<td class='num'>{_fmt_n(r['count'])}</td></tr>")
        a("</table>")
        rows = con.execute("SELECT id, evidence_id, vpath, status, status_detail, size FROM items "
                           "WHERE status <> 'ok' ORDER BY id LIMIT 1000").fetchall()
        a(f"<h2>Problem items ({_fmt_n(len(rows))}{' — first 1,000' if len(rows) >= 1000 else ''})</h2>"
          "<table><tr><th>ID</th><th>Path</th><th>Status</th><th>Detail</th><th class='num'>Size</th></tr>")
        for r in rows:
            a(f"<tr><td>{r[0]}</td><td class='mono'>{_e(r[2])}</td><td class='st st-{_e(r[3])}'>{_e(r[3])}</td>"
              f"<td>{_e(r[4] or '')}</td><td class='num'>{_e(human_size(r[5]))}</td></tr>")
        a("</table>")
    if kw:
        a("<h2>Keyword lists</h2><table><tr><th>List</th><th class='num'>Terms</th><th class='num'>Items hit</th></tr>")
        for name, terms, items in kw:
            a(f"<tr><td>{_e(name)}</td><td class='num'>{_fmt_n(terms)}</td><td class='num'>{_fmt_n(items)}</td></tr>")
        a("</table>")
    a("<h2>Processing jobs</h2><table><tr><th>Job</th><th>Evidence</th><th>Status</th><th>Started</th><th>Finished</th>"
      "<th>Scan</th><th>Process</th><th>Finalise</th><th class='num'>Items/s</th><th>Message</th></tr>")
    for j in reversed(jobs):
        ph = j.get("phases") or {}
        a(f"<tr><td>#{j['id']}</td><td>{_e(j.get('evidence_id'))}</td><td class='st st-{_e(j['status'])}'>{_e(j['status'])}</td>"
          f"<td>{_e(_when(j['started_at']))}</td><td>{_e(_when(j['finished_at']))}</td>"
          f"<td>{_fmt_secs(ph.get('scan'))}</td><td>{_fmt_secs(ph.get('process'))}</td><td>{_fmt_secs(ph.get('finalise'))}</td>"
          f"<td class='num'>{_e(j.get('items_per_sec') if j.get('items_per_sec') is not None else '—')}</td>"
          f"<td>{_e(j.get('message') or '')}</td></tr>")
    a("</table>")
    a(f"<div class='foot'>Generated by {_e(TOOL_NAME)} {_e(TOOL_VERSION)} (MIRA Process) on {_e(_when(time.time()))}. "
      f"Case id {_e(cid)}. All times UTC.</div></div></body></html>")
    return "".join(p)


@router.post("/cases/{c}/process/report")
def process_report(c: str, request: Request):
    st = state_of(request)
    payload = process_status(c, request, fresh=True)
    actor = actor_of(request)
    with st.ro(c) as case:
        doc = build_processing_report(case, c, payload, actor)
        path = case.path
    name = "processing-report-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + ".html"
    out_dir = os.path.join(path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    f = os.path.join(out_dir, name)
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(doc)
    st.audit(path, "report.processing", actor, name, {"bytes": len(doc.encode("utf-8"))})
    return {"name": name, "path": f, "bytes": os.path.getsize(f),
            "url": f"/api/cases/{c}/exports/{name}"}


# ================================================= duplicates, re-process, newer parsers (analyser/ingest/reprocess.py)
class DupIn(BaseModel):
    path: str
    kind: str | None = "folder"
    case: str | None = None
    options: dict | None = None


def _check_dup(st, c: str | None, body: DupIn) -> dict:
    path = os.path.abspath(os.path.expanduser((body.path or "").strip().strip('"')))
    kind = (body.kind or "folder").lower()
    if kind == "mobile":
        kind = "file" if os.path.isfile(path) else "folder"
    if kind not in ("folder", "image", "file"):
        raise HTTPException(400, "kind must be 'folder', 'image' or 'file'")
    if os.path.isfile(path) and kind != "image":
        from analyser.ingest.file_evidence import mobile_folder_of
        mf = mobile_folder_of(path)      # backup chosen by its Manifest.plist / info.xml
        if mf is not None:
            path, kind = mf, "folder"
        elif kind == "folder":
            kind = "file"
    if not c:
        raise HTTPException(400, "case is required")
    if not body.path or not os.path.exists(path):
        raise HTTPException(400, f"Path not found: {body.path}")
    if kind == "folder" and not os.path.isdir(path):
        raise HTTPException(400, f"Not a folder: {path}")
    from analyser.ingest.reprocess import check_duplicate
    with st.ro(c) as case:
        try:
            return check_duplicate(case.db, path, kind, body.options)
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - e.g. an image the engine cannot open
            raise HTTPException(400, f"Cannot fingerprint {path}: {type(e).__name__}: {e}")


@router.post("/process/check-duplicate")
def check_duplicate_ep(body: DupIn, request: Request):
    """Fast fingerprint of a folder / disk image compared with the evidence already in a case (body.case)."""
    return _check_dup(state_of(request), body.case, body)


@router.post("/cases/{c}/process/check-duplicate")
def check_duplicate_case(c: str, body: DupIn, request: Request):
    return _check_dup(state_of(request), c, body)


def _start_ingest_jobs(st, case_path: str, ids: list[int], what: str) -> bool:
    """Spawn the ingest process for the first job unless another ingest of the case is running (it then drains the
    queue). Returns True when the jobs wait behind a running job."""
    with st.rw(path=case_path) as case:
        busy = [r["pid"] for r in case.db.execute(
            f"SELECT pid FROM jobs WHERE kind='ingest' AND id NOT IN ({qmarks(len(ids) or 1)}) AND pid IS NOT NULL "
            "AND status IN ('running', 'queued')", ids or [-1])]
    if any(pid_alive(p) for p in busy):
        return True
    try:
        pid = spawn_ingest(case_path, ids[0])
        with st.rw(path=case_path) as case:
            case.db.execute("UPDATE jobs SET pid=? WHERE id=? AND pid IS NULL", (pid, ids[0]))
    except Exception as e:  # noqa: BLE001
        with st.rw(path=case_path) as case:
            for j in ids:
                case.job_update(j, status="failed", message=f"Could not start {what} process: {e}",
                                finished_at=time.time())
        raise HTTPException(500, f"Could not start {what} process: {e}")
    return False


class ReprocessIn(BaseModel):
    scope: str = "all"
    options: dict | None = None


@router.post("/cases/{c}/evidence/{ev_id}/reprocess")
def reprocess_evidence(c: str, ev_id: int, body: ReprocessIn, request: Request):
    """Re-process one evidence source. scope 'problems' = retry its problem items (analyser/ingest/retry.py);
    'all' = re-run the analysis of every item from the case store (no re-scan; ids, findings, tags and review
    coding kept; derived data replaced)."""
    if not licence_ok():
        raise HTTPException(403, LICENCE_MESSAGE)
    if body.scope not in ("all", "problems"):
        raise HTTPException(400, "scope must be 'all' or 'problems'")
    from analyser.ingest.reprocess import create_reprocess_job
    st = state_of(request)
    with st.rw(c) as case:
        try:
            jobs = create_reprocess_job(case, ev_id, body.scope, body.options, actor_of(request))
        except LookupError as e:
            raise HTTPException(404, str(e))
        except (TypeError, ValueError) as e:
            raise HTTPException(400, f"Invalid option: {e}")
        case_path = case.path
    if not jobs:
        raise HTTPException(400, "This evidence has no problem items to re-process")
    queued = _start_ingest_jobs(st, case_path, [j["job_id"] for j in jobs], "re-process")
    return {"scope": body.scope, "jobs": jobs, "queued": queued, "items": sum(j["items"] for j in jobs)}


class ReingestIn(BaseModel):
    confirm: bool = False


@router.post("/cases/{c}/evidence/{ev_id}/reingest")
def reingest_evidence(c: str, ev_id: int, body: ReingestIn, request: Request):
    """Full re-ingest of a folder / single-file evidence (re-scan of the source; analyser/ingest/reingest.py).
    409 when examiner annotations refer to its items and confirm is not set (use Re-process instead); with confirm
    the annotated items are kept (same ids) and their annotations preserved."""
    if not licence_ok():
        raise HTTPException(403, LICENCE_MESSAGE)
    from analyser.ingest.reingest import ReingestRefused, create_reingest_job
    st = state_of(request)
    with st.rw(c) as case:
        try:
            out = create_reingest_job(case, ev_id, actor_of(request), confirm=body.confirm)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except ReingestRefused as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        case_path = case.path
    out["queued"] = _start_ingest_jobs(st, case_path, [out["job_id"]], "re-ingest")
    return out


@router.get("/cases/{c}/parsers")
def get_parsers(c: str, request: Request):
    from analyser.ingest.reprocess import parsers_status
    with state_of(request).ro(c) as case:
        return parsers_status(case.db)


class ReparseIn(BaseModel):
    parsers: list[str] | None = None
    evidence_id: int | None = None


@router.post("/cases/{c}/reparse")
def reparse(c: str, body: ReparseIn, request: Request):
    """Re-run content-based parsers added since the case was processed on its stored natives (no re-ingest)."""
    if not licence_ok():
        raise HTTPException(403, LICENCE_MESSAGE)
    from analyser.ingest.reprocess import create_reparse_job
    st = state_of(request)
    with st.rw(c) as case:
        try:
            job = create_reparse_job(case, body.parsers, body.evidence_id, actor_of(request))
        except LookupError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        case_path = case.path
    job["queued"] = _start_ingest_jobs(st, case_path, [job["job_id"]], "re-parse")
    return job


@router.get("/cases/{c}/items/{iid}/content-source")
def item_content_source(c: str, iid: int, request: Request):
    from .. import content as cm
    with state_of(request).ro(c) as case:
        r = case.db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"Item not found: {iid}")
        return {"item_id": iid, **cm.content_source(case, r)}


# ================================================= mobile extractions as evidence (analyser/ingest/file_evidence.py)
class MobileProbeIn(BaseModel):
    path: str
    passwords: list[str] | None = None


@router.post("/process/mobile-probe")
def mobile_probe(body: MobileProbeIn):
    """Detect a mobile extraction by content (UFDR, CLBX, UFD/UFDX, ADB backup, iTunes/Finder backup folder,
    file-system ZIP/TAR): device, extraction, size, members, encryption and whether a password is needed."""
    from analyser.ingest.file_evidence import probe
    raw = (body.path or "").strip().strip('"')
    if not raw:
        raise HTTPException(400, "Path is required")
    path = os.path.abspath(os.path.expanduser(raw))
    if not os.path.exists(fs_path(path)):
        raise HTTPException(400, f"Not found: {path}")
    try:
        return probe(path, body.passwords or [])
    except Exception as e:  # noqa: BLE001 - unreadable file
        raise HTTPException(400, f"Cannot read {path}: {type(e).__name__}: {e}")


@router.get("/cases/{c}/evidence/{ev_id}/source")
def evidence_source_ep(c: str, ev_id: int, request: Request):
    """Single-file / mobile-backup evidence details: detected kind, device, acquisition files and their hashes."""
    from analyser.ingest.file_evidence import evidence_source
    with state_of(request).ro(c) as case:
        if case.db.execute("SELECT 1 FROM evidence WHERE id=?", (ev_id,)).fetchone() is None:
            raise HTTPException(404, f"Evidence not found: {ev_id}")
        src = evidence_source(case.db, ev_id)
        if src is None:
            return {"evidence_id": ev_id, "kind": None}
        files = [{k: v for k, v in f.items() if k not in ("path",)} for f in (src.get("files") or [])]
        return {"evidence_id": ev_id, **{k: v for k, v in src.items() if k != "files"}, "files": files}
