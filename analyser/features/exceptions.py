"""Processing exception report (Intella / Relativity style): a formal, complete accounting of every item that was
not fully processed, and a reconciliation showing that every source file is accounted for.

  GET  /api/cases/{c}/exceptions/summary                       reconciliation + summaries (by reason, status,
                                                               custodian, evidence, file type)
  GET  /api/cases/{c}/exceptions/items?reason=&status=&evidence_id=&q=&page=&page_size=
  GET  /api/cases/{c}/exceptions.csv | .xlsx | .html | .pdf    download (generated on request, audited)
  POST /api/cases/{c}/exceptions/report {format}               write the file into <case>/exports/ (for the desktop
                                                               save dialog) -> {name, path, url, sha256, bytes}

Every generated file is audited as `report.exceptions` with its SHA-256. The report is read-only: it never changes
item data. Output is a pure function of the case database (and of the generation time, which is printed), so the
same case state and time give byte-identical files.

Reconciliation (per evidence and for the case):
  * top-level (source) files found at scan = processed OK + processed with exceptions (partial support, empty text,
    OCR problems) + problem items by status + not processed (pending) + excluded (no exclusion rules exist) + other;
    counts and bytes are computed independently (SQL totals vs. per-item classification) and compared;
  * the same accounting for items extracted from containers (nested items) and for folders;
  * the scan record of the ingest job, the recorded evidence totals and the manifest SHA-256 are re-checked;
  * disk images: items that are not files of the live file system - virtual "[Unallocated clusters]" items, carved
    files, file slack, metadata-carved files, volume-shadow-copy files, recovered APFS objects - are "derived items"
    (analyser/ingest/scan_totals.py), reconciled on their own lines and never counted as source files; the scan
    totals the image ingest recorded per category are compared with the manifest category by category (like with
    like: alternate data streams are sized when read, not at scan, so they are shown but not in the byte check);
  * containers that declare a member count (zip central directory, mail-store counts from mail_reconciliation, mbox
    separators) are compared with the members actually recorded; every difference is listed, never hidden.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import threading
import time
import zipfile

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api.state import actor_of, state_of
from analyser.core.case import TOOL_NAME, TOOL_VERSION
from analyser.ingest import scan_totals as ST
from analyser.ingest.problems import classify, describe
from analyser.ingest.targeted import REASON as TARGETED_REASON

router = APIRouter()

STATUSES = ("ok", "encrypted", "corrupt", "limit", "unsupported", "error")
PROBLEM_STATUSES = ("encrypted", "corrupt", "limit", "unsupported", "error")
# outcome classes of the reconciliation, in report order
CLASSES = ("ok", "exceptions", "encrypted", "corrupt", "limit", "unsupported", "error", "pending", "excluded",
           "other")
CLASS_LABELS = {
    "ok": "Processed completely",
    "exceptions": "Processed with exceptions (partial support, no text, OCR)",
    "encrypted": "Encrypted",
    "corrupt": "Damaged / corrupt",
    "limit": "Stopped by a safety limit",
    "unsupported": "Unsupported / not followed",
    "error": "Processing error",
    "pending": "Not processed (ingest incomplete)",
    "excluded": "Excluded by a processing rule",
    "other": "Other / unrecognised status",
}
TEXT_BEARING = {"Word Processing", "Spreadsheet", "Presentation", "PDF", "Text"}
MAIL_CATS = {"Mail Store"}
ZIP_EXTS = {"zip", "zipx"}
ZIP_CD_MAX = 5000            # containers whose central directory is read per evaluation
PDF_MAX_ROWS = 10_000        # exception rows printed in the PDF/HTML report (CSV/XLSX are always complete)
ANNEX_MAX_ROWS = 2_000       # rows of the exception list in the court-report annex (detailed layout)

# reasons that are not an item status (item processed, but not completely)
EXTRA_REASONS = {
    "pending:not_processed": (
        "Not processed \u2014 ingest incomplete",
        "The item was recorded at scan but its content was not analysed (the ingest was interrupted or is still "
        "running).",
        "Resume or re-run processing of this evidence."),
    "partial:support": (
        "Partial support \u2014 content partly extracted",
        "The format is recognised, but only part of its content (for example text strings) could be extracted.",
        "Review the native file in a specialist viewer if its content matters."),
    "detected:support": (
        "Identified only \u2014 content not extracted",
        "The file type was identified, but its content could not be extracted by this version.",
        "Examine the native file with a specialist tool."),
    "text:empty": (
        "No text extracted from a text-bearing document",
        "The document type normally contains text, but no text was extracted (empty document, picture-only "
        "content or an unusual variant).",
        "Open the native file to confirm whether it holds text; run OCR if it is a scan."),
    "ocr:failed": (
        "OCR failed",
        "Optical character recognition was attempted but failed; text in images or scanned pages is not searchable.",
        "Retry processing; if it fails again, OCR the native file with another tool."),
    "ocr:unavailable": (
        "OCR not available",
        "The item contains scanned pages, but no OCR engine was available, so the scanned text is not searchable.",
        "Install the OCR engine (System readiness) and retry processing."),
    "ocr:skipped": (
        "Scanned pages not OCR'd (OCR disabled)",
        "The item contains scanned pages; OCR was switched off in the processing settings.",
        "Retry processing with OCR enabled if the scanned text is needed."),
    "excluded:targeted": (
        "Not selected by targeted processing",
        "Targeted processing analysed only the files the selected module needs (analyser/ingest/targeted.py). This "
        "file was recorded with its file-system metadata (name, path, size, times); its content was not analysed. "
        "Loose files and files inside a disk image were not read or hashed; files extracted from a container were "
        "hashed and stored.",
        "Use \u201cProcess fully\u201d on the evidence to analyse the remaining files (nothing processed is redone)."),
}


def reason_info(key: str) -> dict:
    if key in EXTRA_REASONS:
        title, explain, action = EXTRA_REASONS[key]
        return {"key": key, "status": key.split(":")[0], "title": title, "explain": explain, "action": action,
                "retry": ["analyse"] if key.startswith(("ocr:", "text:")) else []}
    return describe(key)


# ======================================================================== item scan
_COLS = ("i.id, i.evidence_id, i.parent_id, i.custodian_id, i.vpath, i.name, i.ext, i.category, i.is_dir, "
         "i.is_container, i.archive_depth, i.size, i.md5, i.sha1, i.sha256, i.stored, i.status, i.status_detail, "
         "i.text_len, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.support_level') END, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.support_note') END, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.ocr_error') END, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.ocr_unavailable') END, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.ocr_skipped') END, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.scanned_pages') END, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.retry_history') END, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.mail_reconciliation') END, "
         "CASE WHEN json_valid(i.meta) THEN json_extract(i.meta, '$.listed_reason') END, " + ST.SQL_COLUMNS)
_KEYS = ("id", "evidence_id", "parent_id", "custodian_id", "vpath", "name", "ext", "category", "is_dir",
         "is_container", "depth", "size", "md5", "sha1", "sha256", "stored", "status", "detail", "text_len",
         "support_level", "support_note", "ocr_error", "ocr_unavailable", "ocr_skipped", "scanned_pages",
         "retry_history", "mail_recon", "listed_reason") + ST.COLUMN_KEYS


def item_flags(r: dict) -> list[str]:
    """Reason keys of one item (empty = processed completely). The first key is the primary reason."""
    st = r["status"] or "ok"
    if st != "ok":
        return [classify(st, r["detail"])]
    if r["is_dir"]:
        return []
    if r.get("listed_reason") == TARGETED_REASON:   # targeted processing: excluded by the examiner's selection
        return ["excluded:targeted"]
    if r["category"] is None:
        return ["pending:not_processed"]
    out = []
    sl = r["support_level"]
    if sl == "detected":
        out.append("detected:support")
    elif sl == "partial":
        out.append("partial:support")
    ocr = None
    if r["ocr_error"]:
        ocr = "ocr:failed"
    elif r["ocr_unavailable"]:
        ocr = "ocr:unavailable"
    elif r["ocr_skipped"] and r["scanned_pages"]:
        ocr = "ocr:skipped"
    if ocr:
        out.append(ocr)
    if (r["category"] in TEXT_BEARING and not r["text_len"] and (r["size"] or 0) > 0 and sl != "detected"
            and not ocr):
        out.append("text:empty")
    return out


def outcome_class(r: dict, flags: list[str]) -> str:
    st = r["status"] or "ok"
    if st != "ok":
        return st if st in PROBLEM_STATUSES else "other"
    if flags and flags[0] == "pending:not_processed":
        return "pending"
    if flags and flags[0].startswith("excluded:"):
        return "excluded"
    return "exceptions" if flags else "ok"


def _jl(v, default=None):
    if v is None or v == "":
        return default
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def _utc(t) -> str:
    if t is None:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(float(t)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def retry_summary(hist) -> tuple[int, str, float | None]:
    h = _jl(hist, []) or []
    if not isinstance(h, list) or not h:
        return 0, "", None
    parts = []
    for e in h:
        if not isinstance(e, dict):
            continue
        s = f"{_utc(e.get('at'))} job #{e.get('job_id')}: {e.get('from') or '?'} \u2192 {e.get('to') or '?'}"
        if e.get("note"):
            s += f" ({e['note']})"
        parts.append(s)
    last = h[-1].get("at") if isinstance(h[-1], dict) else None
    return len(parts), "; ".join(parts), last


# ======================================================================== container counts
class _CasReader(io.RawIOBase):
    """Seekable read-only view of a CAS blob (enough for zipfile to read the central directory)."""

    def __init__(self, cas, sha: str):
        self.cas, self.sha, self.pos = cas, sha, 0
        self.n = cas.size(sha)

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else (self.pos + off if whence == 1 else self.n + off)
        return self.pos

    def tell(self):
        return self.pos

    def readinto(self, b):
        end = min(self.pos + len(b), self.n)
        if self.pos >= end:
            return 0
        data = self.cas.read(self.sha, self.pos, end)
        b[:len(data)] = data
        self.pos += len(data)
        return len(data)


def zip_declared(case, r: dict, source_root: str | None) -> tuple[int | None, str]:
    """(file entries in the zip central directory, where it was read from) - read only, never modifies."""
    f = None
    where = ""
    try:
        if r["stored"] and r["sha256"] and case.cas.has(r["sha256"]):
            f = io.BufferedReader(_CasReader(case.cas, r["sha256"]), 1 << 16)
            where = "case store copy"
        elif r["depth"] == 0 and source_root:
            rel = r["vpath"].split(":/", 1)[1] if ":/" in r["vpath"] else ""
            if os.path.isfile(source_root) and r.get("evidence_id") is not None:   # single-file evidence
                from analyser.ingest.file_evidence import source_base
                source_root = source_base(case.db, r["evidence_id"], source_root)
            p = os.path.join(source_root, *rel.split("/"))
            if os.path.isfile(p):
                f = open(p, "rb")
                where = "original source file"
        if f is None:
            return None, "native bytes not available"
        with zipfile.ZipFile(f) as zf:
            n = sum(1 for i in zf.infolist() if not i.is_dir())
        return n, f"zip central directory ({where})"
    except Exception as e:  # noqa: BLE001 - damaged archive: reported, not fatal
        return None, f"central directory unreadable ({type(e).__name__})"
    finally:
        if f is not None:
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass


# ======================================================================== engine
def _scan_record(case, ev_id: int) -> dict | None:
    """Files/bytes recorded by the scan phase of the latest completed (non-retry) ingest job of the evidence."""
    con = case.db
    rows = con.execute("SELECT id, params, result FROM jobs WHERE kind='ingest' AND status='done' "
                       "AND json_extract(params, '$.evidence_id')=? ORDER BY id DESC", (ev_id,)).fetchall()
    for jid, params, result in rows:
        p = _jl(params, {}) or {}
        if p.get("retry") or p.get("reprocess") is not None or p.get("reparse") is not None:
            continue
        res = _jl(result, {}) or {}
        rx = re.compile(rf"ev{ev_id} scan: (\d+) files, (\d+) bytes")
        files = None
        for ln in res.get("log") or []:
            m = rx.search(str((ln or {}).get("msg") if isinstance(ln, dict) else ln))
            if m:
                files = int(m.group(1))
                break
        if files is None:
            try:
                with open(os.path.join(case.path, "logs", f"ingest-{jid}.log"), "rb") as fh:
                    m = rx.search(fh.read(400_000).decode("utf-8", "replace"))
                if m:
                    files = int(m.group(1))
            except OSError:
                pass
        return {"job_id": jid, "files": files, "bytes": res.get("bytes")}
    return None


def _is_image(con, ev_id: int) -> bool:
    try:
        return con.execute("SELECT 1 FROM evidence_image WHERE evidence_id=?", (ev_id,)).fetchone() is not None
    except Exception:  # noqa: BLE001 - case without the image tables
        return False


def _image_scan_record(case, ev_id: int) -> dict | None:
    """Scan record of a disk-image evidence: the per-category totals (scan_totals.py) of the latest job that walked
    the image, plus those of later jobs that added items without a re-walk (carve, refine, process fully).
    Jobs recorded before per-category totals existed give only a total ('legacy')."""
    con = case.db
    rows = con.execute("SELECT id, params, result FROM jobs WHERE kind='ingest' AND status='done' "
                       "AND json_extract(params, '$.evidence_id')=? ORDER BY id", (ev_id,)).fetchall()
    rec: dict | None = None
    for jid, params, result in rows:
        p = _jl(params, {}) or {}
        if p.get("retry") or p.get("reprocess") is not None or p.get("reparse") is not None:
            continue
        res = _jl(result, {}) or {}
        st = ST.job_scan_totals(res)
        incremental = (not st["complete"]) if st else bool(
            p.get("refine") or p.get("carve") or p.get("targeted_upgrade") is not None)
        if not incremental or rec is None:
            rec = {"jobs": [], "categories": {}, "legacy_bytes": 0, "legacy": False, "carried_over": None}
        rec["jobs"].append(jid)
        if st:
            if st.get("carried_over") and not incremental:
                rec["carried_over"] = st["carried_over"]
            for k, v in st["categories"].items():
                c = rec["categories"].setdefault(k, {"items": 0, "bytes": 0})
                c["items"] += int(v.get("items") or 0)
                c["bytes"] = None if v.get("bytes") is None or c["bytes"] is None else c["bytes"] + int(v["bytes"])
        else:
            rec["legacy"] = True
        rec["legacy_bytes"] += int(res.get("bytes") or 0)
    if rec is not None:
        rec["job_id"] = rec["jobs"][-1]
    return rec


def _jobs_txt(rec: dict) -> str:
    j = rec["jobs"]
    return f"ingest job #{j[0]}" if len(j) == 1 else "ingest jobs " + ", ".join(f"#{x}" for x in j)


def _image_scan_checks(chk, rec: dict, man: dict) -> None:
    """Scan totals vs manifest, category by category (comparing like with like)."""
    def m(k, f):
        return sum(man.get(c, {}).get(f, 0) for c in (ST.CARVING if k == "carving" else (k,)))
    jobs = _jobs_txt(rec)
    ads_n, ads_b = m("ads", "items"), m("ads", "bytes")
    if rec["legacy"]:
        excl = m("unallocated", "bytes") + ads_b
        tot = sum(v.get("bytes", 0) for v in man.values())
        chk("Bytes recorded at scan = bytes of file-system entries and carved / recovered items in the manifest "
            "(virtual unallocated-clusters items and alternate data streams excluded)", rec["legacy_bytes"],
            tot - excl, f"{jobs}; recorded before per-category scan totals: one total only. Excluded from the "
                        f"manifest side because the scan never counts them: {m('unallocated', 'items'):,} virtual "
                        f"unallocated-clusters item(s), {m('unallocated', 'bytes'):,} bytes; {ads_n:,} alternate "
                        f"data stream(s), {ads_b:,} bytes (sized when read)")
        return
    sc = rec["categories"]
    carried = rec.get("carried_over")
    cnote = (f"; includes {sum(v['items'] for v in carried.values()):,} item(s) already in the case when the scan "
             "started (resumed / re-walked)") if carried else ""
    fs = sc.get("file_system", {"items": 0, "bytes": 0})
    ad = sc.get("ads", {"items": 0, "bytes": None})
    chk("File-system entries recorded at scan = source files in the manifest (count)",
        fs["items"] + ad["items"], m("file_system", "items") + ads_n, f"{jobs}{cnote}")
    chk("File-system bytes recorded at scan = bytes of source files in the manifest, excluding alternate data "
        "streams", fs["bytes"], m("file_system", "bytes"),
        f"{jobs}; {ads_n:,} alternate data stream(s) ({ads_b:,} bytes) are sized when the stream is read, not at "
        f"scan, so they are counted but not in this byte check" if ads_n else jobs)
    for k in ("vss", "recovered_object", "unallocated", "carving"):
        s_ = sc.get(k)
        if not s_ and not m(k, "items"):
            continue
        s_ = s_ or {"items": 0, "bytes": 0}
        lab = ST.LABELS[k]
        note = jobs + (f"; manifest: {m('carved', 'items'):,} carved, {m('slack', 'items'):,} file slack, "
                       f"{m('metacarved', 'items'):,} metadata-carved" if k == "carving" else "")
        chk(f"{lab} recorded at scan = in the manifest (count)", s_["items"], m(k, "items"), note)
        chk(f"{lab} recorded at scan = in the manifest (bytes)", s_["bytes"], m(k, "bytes"), note)


def _already_present(con, ev_id: int) -> dict:
    """Files skipped by a 'new items only' ingest (analyser/ingest/reprocess.py): not items, but accounted for."""
    try:
        r = con.execute("SELECT COUNT(*), COALESCE(SUM(size),0), COALESCE(SUM(archive_depth=0),0), "
                        "COALESCE(SUM(CASE WHEN archive_depth=0 THEN size ELSE 0 END),0) "
                        "FROM evidence_already_present WHERE evidence_id=?", (ev_id,)).fetchone()
    except Exception:  # noqa: BLE001 - older case without the table
        r = (0, 0, 0, 0)
    return {"count": r[0] or 0, "bytes": r[1] or 0, "top": r[2] or 0, "top_bytes": r[3] or 0,
            "nested": (r[0] or 0) - (r[2] or 0), "nested_bytes": (r[1] or 0) - (r[3] or 0)}


def _empty_classes() -> dict:
    return {k: {"count": 0, "bytes": 0} for k in CLASSES}


def compute(case) -> dict:
    """Full exception dataset for the case: {'summary': ..., 'rows': [exception rows]}."""
    con = case.db
    cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    evs = [dict(r) for r in con.execute("SELECT * FROM evidence ORDER BY id")]
    evmap = {e["id"]: e for e in evs}
    per: dict[int, dict] = {}
    for e in evs:
        per[e["id"]] = {"top": _empty_classes(), "nested": _empty_classes(), "folders": {"total": 0, "problem": 0},
                        "non_regular": 0, "children": {}, "containers": [], "all": 0, "derived": {}}
    rows_out: list[dict] = []
    by_reason: dict[str, dict] = {}
    by_cust: dict[str, dict] = {}
    by_type: dict[tuple, dict] = {}
    by_status = {s: 0 for s in CLASSES if s != "ok"}
    containers: list[dict] = []
    cur = con.execute(f"SELECT {_COLS} FROM items i ORDER BY i.evidence_id, i.vpath")
    for t in cur:
        r = dict(zip(_KEYS, t))
        ev = r["evidence_id"]
        p = per.get(ev)
        if p is None:   # item of an evidence row that no longer exists: still accounted for
            p = per[ev] = {"top": _empty_classes(), "nested": _empty_classes(),
                           "folders": {"total": 0, "problem": 0}, "non_regular": 0, "children": {},
                           "containers": [], "all": 0, "derived": {}}
        p["all"] += 1
        flags = item_flags(r)
        if r["is_dir"]:
            p["folders"]["total"] += 1
            if flags:
                p["folders"]["problem"] += 1
        else:
            cls = outcome_class(r, flags)
            dcat = ST.row_category(r) if r["depth"] == 0 else None
            if dcat in ST.DERIVED:   # not a file of the live file system: reconciled on its own line
                bucket = p["derived"].setdefault(dcat, _empty_classes())
            else:
                bucket = p["top"] if r["depth"] == 0 else p["nested"]
            bucket[cls]["count"] += 1
            bucket[cls]["bytes"] += r["size"] or 0
            if dcat == "unallocated":   # virtual view, never processed by design: not a processing exception
                continue
            if r["depth"] == 0 and dcat not in ST.DERIVED and (flags and flags[0] in ("unsupported:link", "unsupported:special")
                                    or (r["status"] == "error" and r["size"] is None)):
                p["non_regular"] += 1
            if r["depth"] > 0 and "!/" in r["vpath"]:
                parent = r["vpath"].rsplit("!/", 1)[0]
                p["children"][parent] = p["children"].get(parent, 0) + 1
            if r["is_container"] and (r["category"] in MAIL_CATS or (r["ext"] or "") in ZIP_EXTS
                                      or r["mail_recon"]):
                containers.append({k: r[k] for k in ("id", "evidence_id", "vpath", "name", "ext", "category",
                                                     "depth", "sha256", "stored", "status", "detail",
                                                     "mail_recon")})
        if not flags:
            continue
        key = flags[0]
        info = reason_info(key)
        if key == "excluded:targeted":   # grouped (counts / bytes) - not one row per file (can be millions)
            g = by_reason.get(key)
            if g is None:
                g = by_reason[key] = {**info, "count": 0, "bytes": 0}
            g["count"] += 1
            g["bytes"] += r["size"] or 0
            by_status["excluded"] = by_status.get("excluded", 0) + 1
            continue
        n_retry, retry_txt, last_retry = retry_summary(r["retry_history"])
        evr = evmap.get(ev) or {}
        cname = cust.get(r["custodian_id"]) or cust.get(evr.get("custodian_id")) or ""
        detail = r["detail"] or r["ocr_error"] or r["support_note"] or ""
        row = {"id": r["id"], "evidence_id": ev, "evidence": evr.get("label") or f"#{ev}", "custodian": cname,
               "vpath": r["vpath"], "name": r["name"], "ext": r["ext"] or "", "category": r["category"] or "",
               "is_dir": bool(r["is_dir"]), "depth": r["depth"], "size": r["size"], "md5": r["md5"] or "",
               "sha1": r["sha1"] or "", "sha256": r["sha256"] or "", "status": r["status"] or "ok",
               "support_level": r["support_level"] or "", "reason": key, "reason_title": info["title"],
               "flags": flags, "detail": str(detail)[:1000], "action": info["action"],
               "retry_settings": info.get("retry") or [], "retry_count": n_retry, "retry_history": retry_txt,
               "last_retry_at": last_retry}
        rows_out.append(row)
        g = by_reason.get(key)
        if g is None:
            g = by_reason[key] = {**info, "count": 0, "bytes": 0}
        g["count"] += 1
        g["bytes"] += r["size"] or 0
        k2 = cname or "(no custodian)"
        c = by_cust.setdefault(k2, {"custodian": k2, "count": 0, "bytes": 0})
        c["count"] += 1
        c["bytes"] += r["size"] or 0
        tk = (r["category"] or ("Folder" if r["is_dir"] else "Not yet identified"), (r["ext"] or "").lower())
        ty = by_type.setdefault(tk, {"category": tk[0], "ext": tk[1], "count": 0, "bytes": 0})
        ty["count"] += 1
        ty["bytes"] += r["size"] or 0
        cls = outcome_class(r, flags)
        by_status[cls] = by_status.get(cls, 0) + 1

    # ---- containers with a declared member count
    n_zip = 0
    for ct in containers:
        p = per[ct["evidence_id"]]
        found = p["children"].get(ct["vpath"], 0)
        mr = _jl(ct["mail_recon"], None)
        entry = {"id": ct["id"], "vpath": ct["vpath"], "name": ct["name"], "status": ct["status"],
                 "detail": ct["detail"] or "", "found": found, "declared": None, "source": "", "extracted": None,
                 "failed": None, "result": ""}
        if isinstance(mr, dict):
            entry["source"] = str(mr.get("count_source") or "mail-store count")
            entry["extracted"] = mr.get("extracted")
            entry["failed"] = mr.get("failed")
            decl = mr.get("expected")
            if decl is None and mr.get("separators_found") is not None:
                decl = mr.get("separators_found")
                entry["source"] = "mbox message separators"
            entry["declared"] = decl
        elif (ct["ext"] or "") in ZIP_EXTS:
            if n_zip < ZIP_CD_MAX:
                n_zip += 1
                entry["declared"], entry["source"] = zip_declared(case, ct, evmap.get(ct["evidence_id"], {})
                                                                  .get("source_root"))
            else:
                entry["source"] = f"not checked (more than {ZIP_CD_MAX:,} zip containers)"
        else:
            entry["source"] = "no member count declared by the format"
        d = entry["declared"]
        if d is None:
            entry["result"] = "no declared count"
        elif found == d and not entry["failed"]:
            entry["result"] = "matched"
        else:
            diff = found - d
            why = f"container status: {ct['status']}" + (f" \u2014 {ct['detail']}" if ct["detail"] else "") \
                if ct["status"] != "ok" else "no container error was recorded"
            entry["result"] = (f"{abs(diff):,} fewer member(s) recorded than declared" if diff < 0 else
                               f"{diff:,} more member(s) recorded than declared" if diff > 0 else
                               f"{entry['failed']} member(s) failed") + f" ({why})"
        p["containers"].append(entry)

    # ---- per-evidence reconciliation with independent checks
    ev_out = []
    case_top, case_nested = _empty_classes(), _empty_classes()
    case_derived: dict[str, dict] = {}
    all_balanced = True
    for ev_id in sorted(per):
        p = per[ev_id]
        e = evmap.get(ev_id) or {"id": ev_id, "label": f"(evidence #{ev_id} record missing)"}
        n0all, b0all = con.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM items WHERE evidence_id=? "
                                   "AND is_dir=0 AND archive_depth=0", (ev_id,)).fetchone()
        man = ST.manifest_by_category(con, ev_id)          # SQL classification of the same items
        dn = sum(man.get(k, {}).get("items", 0) for k in ST.DERIVED)
        db_ = sum(man.get(k, {}).get("bytes", 0) for k in ST.DERIVED)
        n0, b0 = n0all - dn, b0all - db_
        n1, b1 = con.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM items WHERE evidence_id=? AND is_dir=0 "
                             "AND archive_depth>0", (ev_id,)).fetchone()
        nf, = con.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=1", (ev_id,)).fetchone()
        nall, = con.execute("SELECT COUNT(*) FROM items WHERE evidence_id=?", (ev_id,)).fetchone()
        top_sum = sum(v["count"] for v in p["top"].values())
        top_b = sum(v["bytes"] for v in p["top"].values())
        nest_sum = sum(v["count"] for v in p["nested"].values())
        nest_b = sum(v["bytes"] for v in p["nested"].values())
        checks = []

        def chk(name, expected, actual, note="", info=False):
            ok = expected == actual
            checks.append({"check": name, "expected": expected, "actual": actual, "ok": ok, "note": note,
                           "informational": info})
        chk("Source files found = sum of outcome classes (count)", n0, top_sum)
        chk("Source files found = sum of outcome classes (bytes)", b0, top_b)
        chk("Extracted items = sum of outcome classes (count)", n1, nest_sum)
        chk("Extracted items = sum of outcome classes (bytes)", b1, nest_b)
        der = p["derived"]
        for k in ST.DERIVED:   # derived items (disk images): each category on its own line
            if k not in der and not man.get(k):
                continue
            cl = der.get(k) or _empty_classes()
            lab = ST.LABELS[k]
            chk(f"{lab} found = sum of outcome classes (count)", man.get(k, {}).get("items", 0),
                sum(v["count"] for v in cl.values()), "derived items")
            chk(f"{lab} found = sum of outcome classes (bytes)", man.get(k, {}).get("bytes", 0),
                sum(v["bytes"] for v in cl.values()), "derived items")
        if dn or der:
            chk("Items in case = source files + derived items + extracted items + folders", nall,
                n0 + dn + n1 + nf)
        else:
            chk("Items in case = source files + extracted items + folders", nall, n0 + n1 + nf)
        is_img = ev_id in evmap and _is_image(con, ev_id)
        scan = (_image_scan_record(case, ev_id) if is_img else _scan_record(case, ev_id)) if ev_id in evmap \
            else None
        # "new items only" ingests: files whose content was already in the case are recorded, not added as items
        ap = _already_present(con, ev_id)
        ap_note = (f"; {ap['top']:,} file(s) already present in the case were not added (new items only)"
                   if ap["top"] else "")
        if scan and is_img:
            _image_scan_checks(chk, scan, man)
        elif scan:
            if scan.get("files") is not None:
                chk("Regular files recorded at scan = regular source files in the manifest"
                    + (" + already present" if ap["top"] else ""), scan["files"],
                    n0 - p["non_regular"] + ap["top"],
                    f"ingest job #{scan['job_id']}; {p['non_regular']:,} link / special / unreadable entries "
                    f"excluded{ap_note}")
            if scan.get("bytes") is not None:
                chk("Bytes recorded at scan = bytes of source files in the manifest"
                    + (" + already present" if ap["top"] else ""), scan["bytes"], b0 + ap["top_bytes"],
                    f"ingest job #{scan['job_id']}{ap_note}")
        if ev_id in evmap:
            if dn:
                chk("Recorded evidence size = bytes of source files + derived items", e.get("total_bytes"),
                    b0 + db_, f"evidence record; derived items: {dn:,} item(s), {db_:,} bytes")
            else:
                chk("Recorded evidence size = bytes of source files", e.get("total_bytes"), b0,
                    "evidence record")
            chk("Recorded evidence item count = items in case", e.get("item_count"), nall,
                "evidence record")
            h = hashlib.sha256()
            prefix = f"ev{ev_id}:/"
            for vp, size, sha in con.execute(
                    "SELECT vpath, size, sha256 FROM items WHERE evidence_id=? AND archive_depth=0 AND is_dir=0 "
                    "ORDER BY vpath", (ev_id,)):
                h.update(f"{vp[len(prefix):]}\t{size if size is not None else ''}\t{sha or ''}\n".encode("utf-8"))
            chk("Manifest SHA-256 recomputed = recorded manifest SHA-256", e.get("manifest_sha256") or "",
                h.hexdigest())
            chk("Processing of the evidence completed", "done", e.get("status") or "")
        disc = [c for c in p["containers"] if c["result"] not in ("matched", "no declared count")]
        balanced = all(c["ok"] for c in checks)
        all_balanced = all_balanced and balanced
        for k in CLASSES:
            for src, dst in ((p["top"], case_top), (p["nested"], case_nested)):
                dst[k]["count"] += src[k]["count"]
                dst[k]["bytes"] += src[k]["bytes"]
        derived_out = []
        for k in ST.DERIVED:
            if k in der or man.get(k):
                cl = der.get(k) or _empty_classes()
                derived_out.append({"key": k, "label": ST.LABELS[k], "explain": ST.EXPLAIN[k],
                                    "count": man.get(k, {}).get("items", 0), "bytes": man.get(k, {}).get("bytes", 0),
                                    "classes": cl})
                cd = case_derived.setdefault(k, _empty_classes())
                for c in CLASSES:
                    cd[c]["count"] += cl[c]["count"]
                    cd[c]["bytes"] += cl[c]["bytes"]
        ads = man.get("ads") or {"items": 0, "bytes": 0}
        exc_n = sum(1 for r in rows_out if r["evidence_id"] == ev_id)
        ev_out.append({
            "evidence_id": ev_id, "label": e.get("label"), "custodian": cust.get(e.get("custodian_id")) or "",
            "source_root": e.get("source_root"), "status": e.get("status"), "manifest_sha256": e.get("manifest_sha256"),
            "source_files": n0, "source_bytes": b0, "extracted_items": n1, "extracted_bytes": b1, "folders": nf,
            "folders_with_problems": p["folders"]["problem"], "non_regular": p["non_regular"], "items": nall,
            "top": p["top"], "nested": p["nested"], "scan": scan, "checks": checks, "balanced": balanced,
            "derived": derived_out, "derived_items": dn, "derived_bytes": db_, "ads": ads,
            "containers": {"checked": sum(1 for c in p["containers"] if c["declared"] is not None),
                           "matched": sum(1 for c in p["containers"] if c["result"] == "matched"),
                           "no_count": sum(1 for c in p["containers"] if c["declared"] is None),
                           "discrepancies": disc, "all": p["containers"]},
            "exceptions": exc_n, "already_present": ap})
    totals = {"items": sum(e["items"] for e in ev_out), "source_files": sum(e["source_files"] for e in ev_out),
              "source_bytes": sum(e["source_bytes"] for e in ev_out),
              "extracted_items": sum(e["extracted_items"] for e in ev_out),
              "derived_items": sum(e["derived_items"] for e in ev_out),
              "derived_bytes": sum(e["derived_bytes"] for e in ev_out),
              "folders": sum(e["folders"] for e in ev_out), "exceptions": len(rows_out),
              "exception_bytes": sum(r["size"] or 0 for r in rows_out),
              "container_discrepancies": sum(len(e["containers"]["discrepancies"]) for e in ev_out),
              "failed_checks": sum(1 for e in ev_out for c in e["checks"] if not c["ok"])}
    by_ev = [{"evidence_id": e["evidence_id"], "label": e["label"], "custodian": e["custodian"],
              "count": e["exceptions"]} for e in ev_out]
    summary = {
        "totals": totals, "balanced": all_balanced and totals["container_discrepancies"] == 0,
        "reconciliation_balanced": all_balanced,
        "classes": [{"key": k, "label": CLASS_LABELS[k]} for k in CLASSES],
        "case_top": case_top, "case_nested": case_nested, "evidence": ev_out,
        "case_derived": [{"key": k, "label": ST.LABELS[k], "explain": ST.EXPLAIN[k], "classes": case_derived[k]}
                         for k in ST.DERIVED if k in case_derived],
        "by_reason": sorted(by_reason.values(), key=lambda g: (-g["count"], g["key"])),
        "by_status": by_status,
        "by_custodian": sorted(by_cust.values(), key=lambda g: (-g["count"], g["custodian"])),
        "by_evidence": by_ev,
        "by_type": sorted(by_type.values(), key=lambda g: (-g["count"], g["category"], g["ext"])),
        "excluded_note": _targeted_note(con) or "This version applies no exclusion rules: every file found at scan was submitted for "
                         "processing.",
        "decoder_limits": decoder_limits(evs),
        "targeted": _targeted_scopes(con),
    }
    try:   # signature analysis, deleted-file status, refine runs (analyser/features/recovery.py)
        from .recovery import exception_summary
        summary["recovery"] = exception_summary(con)
    except Exception:  # noqa: BLE001 - optional section
        summary["recovery"] = None
    return {"summary": summary, "rows": rows_out}


_CACHE: dict[str, tuple] = {}
_CACHE_LOCK = threading.Lock()


def _targeted_scopes(con) -> list[dict]:
    """Evidence processed with targeted processing (analyser/ingest/targeted.py)."""
    try:
        from analyser.ingest.targeted import evidence_scopes
        return evidence_scopes(con)
    except Exception:  # noqa: BLE001 - optional section
        return []


def _targeted_note(con) -> str | None:
    rows = [r for r in _targeted_scopes(con) if r["targeted"]]
    if not rows:
        return None
    return ("Targeted processing is an exclusion rule chosen by the examiner: files of the evidence below that the "
            "selected module does not need were recorded with their metadata and are counted as \u201cExcluded by a "
            "processing rule\u201d (grouped under \u201cNot selected by targeted processing\u201d, not listed one by "
            "one). No other exclusion rules are applied.")


def decoder_limits(evs) -> list[dict]:
    """Evidence processed with selective mobile decoding (ingest option mobile_apps; analyser/ingest/options.py)."""
    from analyser.ingest.options import decoders_limited_text
    out = []
    for e in evs:
        txt = decoders_limited_text(_jl(e.get("options"), {}) or {})
        if txt:
            out.append({"evidence_id": e["id"], "label": e.get("label"), "text": txt})
    return out


def _signature(con) -> tuple:
    a = con.execute("SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(SUM(status<>'ok'),0), "
                    "COALESCE(SUM(category IS NULL),0) FROM items").fetchone()
    b = con.execute("SELECT COALESCE(MAX(id),0), COALESCE(MAX(finished_at),0), COUNT(*) FROM jobs").fetchone()
    c = con.execute("SELECT group_concat(id || ':' || status || ':' || COALESCE(manifest_sha256,''), ',') "
                    "FROM evidence").fetchone()
    return tuple(a) + tuple(b) + tuple(c)


def dataset(case) -> dict:
    sig = _signature(case.db)
    with _CACHE_LOCK:
        hit = _CACHE.get(case.path)
        if hit and hit[0] == sig:
            return hit[1]
    data = compute(case)
    with _CACHE_LOCK:
        _CACHE[case.path] = (sig, data)
    return data


def filter_rows(rows, reason=None, status=None, evidence_id=None, q=None, custodian=None) -> list[dict]:
    reasons = {x for x in (reason or "").split(",") if x}
    sts = {x for x in (status or "").split(",") if x}
    ql = (q or "").strip().lower()
    out = []
    for r in rows:
        if reasons and r["reason"] not in reasons and not (reasons & set(r["flags"])):
            continue
        if sts and r["status"] not in sts and not ("ok" in sts and r["status"] == "ok"):
            continue
        if evidence_id is not None and r["evidence_id"] != evidence_id:
            continue
        if custodian and r["custodian"] != custodian:
            continue
        if ql and ql not in r["vpath"].lower() and ql not in r["detail"].lower():
            continue
        out.append(r)
    return out


# ======================================================================== exports
CSV_COLUMNS = [("item_id", "id"), ("evidence_id", "evidence_id"), ("evidence", "evidence"),
               ("custodian", "custodian"), ("virtual_path", "vpath"), ("name", "name"), ("extension", "ext"),
               ("file_type", "category"), ("is_folder", "is_dir"), ("nesting_depth", "depth"), ("size_bytes", "size"),
               ("md5", "md5"), ("sha1", "sha1"), ("sha256", "sha256"), ("status", "status"),
               ("support_level", "support_level"), ("reason_code", "reason"), ("reason", "reason_title"),
               ("all_reasons", "flags"), ("detail", "detail"), ("retry_attempts", "retry_count"),
               ("retry_history", "retry_history"), ("recommended_action", "action")]


def _cell(r, k):
    v = r.get(k)
    if k == "flags":
        return ";".join(v or [])
    if k == "is_dir":
        return "yes" if v else "no"
    return "" if v is None else v


def _formula_safe(v):
    """Neutralise spreadsheet formula injection in exported text (paths/details come from evidence)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def export_csv(data: dict) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([c for c, _ in CSV_COLUMNS])
    for r in data["rows"]:
        w.writerow([_formula_safe(_cell(r, k)) for _, k in CSV_COLUMNS])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def export_xlsx(data: dict, meta: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    bold = Font(bold=True)
    head = PatternFill("solid", fgColor="EAF0F6")
    ws = wb.active
    ws.title = "Exceptions"
    ws.append([c for c, _ in CSV_COLUMNS])
    for c in ws[1]:
        c.font, c.fill = bold, head
    for r in data["rows"]:
        ws.append([_formula_safe(_cell(r, k)) for _, k in CSV_COLUMNS])
    ws.freeze_panes = "A2"
    if data["rows"]:
        ws.auto_filter.ref = ws.dimensions
    for col, wdt in zip("ABCDEFGHIJKLMNOPQRSTUVW", (8, 8, 22, 18, 60, 28, 8, 16, 8, 8, 12, 34, 42, 66, 12, 12, 22,
                                                     36, 30, 60, 8, 60, 60)):
        ws.column_dimensions[col].width = wdt
    s = data["summary"]
    ws2 = wb.create_sheet("Reconciliation")
    ws2.append(["Processing exception report", meta["case_name"]])
    ws2.append(["Generated (UTC)", meta["generated_utc"]])
    ws2.append(["Tool", meta["tool_line"]])
    ws2.append(["Reconciliation balanced", "yes" if s["reconciliation_balanced"] else "NO"])
    ws2.append([])
    ws2.append(["Evidence", "Level", "Outcome", "Items", "Bytes"])
    for c in ws2[ws2.max_row]:
        c.font = bold
    for e in s["evidence"]:
        for level, key in (("Source files", "top"), ("Extracted items", "nested")):
            for k in CLASSES:
                v = e[key][k]
                ws2.append([f"#{e['evidence_id']} {e['label']}", level, CLASS_LABELS[k], v["count"], v["bytes"]])
            ws2.append([f"#{e['evidence_id']} {e['label']}", level, "Total",
                        sum(v["count"] for v in e[key].values()), sum(v["bytes"] for v in e[key].values())])
        for d in e.get("derived") or []:   # derived items (disk images), each category on its own lines
            level = f"Derived: {d['label']}"
            for k in CLASSES:
                v = d["classes"][k]
                if v["count"]:
                    ws2.append([f"#{e['evidence_id']} {e['label']}", level, CLASS_LABELS[k], v["count"], v["bytes"]])
            ws2.append([f"#{e['evidence_id']} {e['label']}", level, "Total", d["count"], d["bytes"]])
    if s.get("case_derived"):
        ws2.append([])
        ws2.append(["Derived item category", "What it is"])
        for c in ws2[ws2.max_row]:
            c.font = bold
        for d in s["case_derived"]:
            ws2.append([d["label"], d["explain"]])
    ws2.append([])
    ws2.append(["Evidence", "Check", "Expected", "Actual", "Result", "Note"])
    for c in ws2[ws2.max_row]:
        c.font = bold
    for e in s["evidence"]:
        for c in e["checks"]:
            ws2.append([f"#{e['evidence_id']} {e['label']}", c["check"], _formula_safe(str(c["expected"])),
                        _formula_safe(str(c["actual"])), "agrees" if c["ok"] else "DIFFERS", c["note"]])
    for col, wdt in zip("ABCDEF", (30, 60, 30, 30, 12, 60)):
        ws2.column_dimensions[col].width = wdt
    ws3 = wb.create_sheet("Containers")
    ws3.append(["Evidence", "Item", "Virtual path", "Declared members", "Count source", "Members recorded",
                "Result"])
    for c in ws3[1]:
        c.font = bold
    for e in s["evidence"]:
        for ct in e["containers"]["all"]:
            ws3.append([e["evidence_id"], ct["id"], _formula_safe(ct["vpath"]), ct["declared"], ct["source"],
                        ct["found"], ct["result"]])
    ws4 = wb.create_sheet("By reason")
    ws4.append(["Reason code", "Reason", "Items", "Bytes", "What it means", "Recommended action"])
    for c in ws4[1]:
        c.font = bold
    for g in s["by_reason"]:
        ws4.append([g["key"], g["title"], g["count"], g["bytes"], g["explain"], g["action"]])
    # fixed document properties -> deterministic bytes for the same data and generation time
    from datetime import datetime, timezone
    dt = datetime.fromtimestamp(int(meta["generated_at"]), timezone.utc).replace(tzinfo=None)
    wb.properties.created = dt
    wb.properties.modified = dt
    wb.properties.creator = meta["tool_line"]
    wb.properties.title = "Processing exception report"
    buf = io.BytesIO()
    wb.save(buf)
    return _normalise_zip(buf.getvalue(), dt)


def _normalise_zip(data: bytes, dt) -> bytes:
    """Rewrite the xlsx zip with fixed member timestamps (openpyxl stamps the current time)."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            zi = zipfile.ZipInfo(info.filename, date_time=(max(dt.year, 1980), dt.month, dt.day, dt.hour,
                                                           dt.minute, dt.second))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = info.external_attr
            body = src.read(info.filename)
            if info.filename == "docProps/core.xml":   # openpyxl always stamps dcterms:modified with "now"
                stamp = dt.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
                body = re.sub(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)",
                              lambda m: m.group(1) + stamp + m.group(2), body)
            z.writestr(zi, body)
    return out.getvalue()


# ---------------------------------------------------------------- report model (shared with the court report)
def _n(v) -> str:
    try:
        return f"{int(v or 0):,}"
    except (TypeError, ValueError):
        return "\u2014"


def recon_table(e: dict) -> dict:
    """Outcome classes of one evidence: source files and extracted items side by side, with totals."""
    rows = []
    for k in CLASSES:
        a, b = e["top"][k], e["nested"][k]
        if a["count"] or b["count"] or k in ("ok", "excluded"):
            rows.append([CLASS_LABELS[k], _n(a["count"]), _n(a["bytes"]), _n(b["count"]), _n(b["bytes"])])
    rows.append(["Total accounted for", _n(sum(v["count"] for v in e["top"].values())),
                 _n(sum(v["bytes"] for v in e["top"].values())), _n(sum(v["count"] for v in e["nested"].values())),
                 _n(sum(v["bytes"] for v in e["nested"].values()))])
    ap = e.get("already_present") or {}
    if ap.get("count"):
        rows.append(["Already present in the case — not added (new items only)", _n(ap["top"]),
                     _n(ap["top_bytes"]), _n(ap["nested"]), _n(ap["nested_bytes"])])
        rows.append(["Found = added + already present",
                     _n(sum(v["count"] for v in e["top"].values()) + ap["top"]),
                     _n(sum(v["bytes"] for v in e["top"].values()) + ap["top_bytes"]),
                     _n(sum(v["count"] for v in e["nested"].values()) + ap["nested"]),
                     _n(sum(v["bytes"] for v in e["nested"].values()) + ap["nested_bytes"])])
    return {"t": "table", "columns": [
        {"label": "Outcome", "w": 40}, {"label": "Source files", "w": 13, "align": "right"},
        {"label": "Bytes", "w": 17, "align": "right"}, {"label": "Extracted items", "w": 13, "align": "right"},
        {"label": "Bytes", "w": 17, "align": "right"}], "rows": rows, "empty": ""}


DERIVED_INTRO = (
    "Derived items are items of a disk image that are not files of its live file systems: virtual items, files "
    "recovered by carving or from file slack, files recovered from orphaned file-system records, files of volume "
    "shadow copies and recovered APFS objects. They are reconciled on their own lines, are not counted as source "
    "files, and the totals recorded for them at scan are compared with the manifest category by category.")


def derived_table(e: dict) -> dict:
    """Derived items of one evidence (disk images): one line per category with its outcome and an explanation."""
    rows = []
    for d in e.get("derived") or []:
        outc = "; ".join(f"{CLASS_LABELS[k]}: {_n(d['classes'][k]['count'])}" for k in CLASSES
                         if d["classes"][k]["count"])
        rows.append([d["label"], _n(d["count"]), _n(d["bytes"]), outc or "\u2014", d["explain"]])
    return {"t": "table", "columns": [
        {"label": "Derived items", "w": 20}, {"label": "Items", "w": 9, "align": "right"},
        {"label": "Bytes", "w": 14, "align": "right"}, {"label": "Outcome", "w": 22},
        {"label": "What it is", "w": 35}], "rows": rows, "empty": "No derived items."}


def checks_table(e: dict) -> dict:
    return {"t": "table", "columns": [
        {"label": "Check", "w": 44}, {"label": "Expected", "w": 22, "mono": True},
        {"label": "Actual", "w": 22, "mono": True}, {"label": "Result", "w": 12}],
        "rows": [[c["check"] + (f" ({c['note']})" if c["note"] else ""), _short(c["expected"]), _short(c["actual"]),
                  "Agrees" if c["ok"] else "DIFFERS"] for c in e["checks"]], "empty": "No checks were possible."}


def _short(v) -> str:
    if isinstance(v, int):
        return f"{v:,}"
    s = "\u2014" if v in (None, "") else str(v)
    return s


def summary_blocks(data: dict, *, full_list: bool, list_cap: int, ref_note: str | None = None,
                   compact: bool = False) -> list:
    """Report-model blocks (analyser/features/report_render/model.py block types) for the exception annex and
    the standalone exception report. Neutral, factual wording."""
    s = data["summary"]
    tot = s["totals"]
    blocks: list = [{"t": "p", "text": (
        "This section accounts for every item recorded in the case. Each source file found when the evidence was "
        "scanned is assigned to exactly one processing outcome, and the outcome totals are compared with the "
        "totals recorded independently by the scan, the evidence record and the source manifest. Items that were "
        "not processed completely (exceptions) are listed with the recorded reason.")}]
    if tot.get("derived_items"):
        blocks.append({"t": "p", "text": DERIVED_INTRO + (
            f" This case holds {_n(tot['derived_items'])} derived item(s), {_n(tot['derived_bytes'])} bytes."),
            "style": "muted"})
    blocks.append({"t": "stats", "items": [
        ["Source files", _n(tot["source_files"])], ["Extracted items", _n(tot["extracted_items"])],
        ["Exceptions", _n(tot["exceptions"])], ["Checks that differ", _n(tot["failed_checks"])]]})
    if s["reconciliation_balanced"]:
        blocks.append({"t": "note", "tone": "info", "text": (
            f"Reconciliation: all {_n(tot['source_files'])} source files and {_n(tot['extracted_items'])} extracted "
            "items are accounted for; every independent check agrees.")})
    else:
        blocks.append({"t": "note", "tone": "warn", "text": (
            f"Reconciliation: {_n(tot['failed_checks'])} check(s) differ. The differences are listed below for each "
            "evidence source.")})
    if tot["container_discrepancies"]:
        blocks.append({"t": "note", "tone": "warn", "text": (
            f"{_n(tot['container_discrepancies'])} container(s) hold a different number of recorded members than "
            "their own index declares; they are listed below with the recorded container status.")})
    blocks.append({"t": "p", "text": s["excluded_note"], "style": "muted"})
    for d in s.get("targeted") or []:
        blocks.append({"t": "note", "tone": "warn", "text": (
            f"Evidence #{d['evidence_id']} ({d['label']}): {d['text']}" + (
                f" \u2014 {d['listed']:,} file(s) not selected (metadata only)." if d.get("targeted") else ".")
            + (f" {d['history']}." if d.get("history") and d.get("targeted") else ""))})
    for d in s.get("decoder_limits") or []:
        blocks.append({"t": "note", "tone": "warn", "text": (
            f"Evidence #{d['evidence_id']} ({d['label']}): {d['text']}. Files of other apps were indexed (text, "
            "tables, metadata) but not decoded into app records.")})
    if s.get("recovery"):
        from .recovery import exception_blocks
        blocks.extend(exception_blocks(s["recovery"]))
    blocks.append({"t": "subhead", "text": "Exceptions by reason"})
    blocks.append({"t": "table", "columns": [
        {"label": "Reason", "w": 34}, {"label": "Items", "w": 9, "align": "right"},
        {"label": "Bytes", "w": 13, "align": "right"}, {"label": "Recommended action", "w": 44}],
        "rows": [[g["title"], _n(g["count"]), _n(g["bytes"]), g["action"] or "\u2014"] for g in s["by_reason"]],
        "empty": "No exceptions are recorded."})
    if s["by_custodian"]:
        blocks.append({"t": "subhead", "text": "Exceptions by custodian"})
        blocks.append({"t": "table", "columns": [{"label": "Custodian", "w": 60},
                                                 {"label": "Items", "w": 20, "align": "right"},
                                                 {"label": "Bytes", "w": 20, "align": "right"}],
                       "rows": [[g["custodian"], _n(g["count"]), _n(g["bytes"])] for g in s["by_custodian"]],
                       "empty": ""})
    if s["by_type"]:
        blocks.append({"t": "subhead", "text": "Exceptions by file type"})
        blocks.append({"t": "table", "columns": [{"label": "File type", "w": 46}, {"label": "Extension", "w": 18},
                                                 {"label": "Items", "w": 16, "align": "right"},
                                                 {"label": "Bytes", "w": 20, "align": "right"}],
                       "rows": [[g["category"], g["ext"] or "\u2014", _n(g["count"]), _n(g["bytes"])]
                                for g in s["by_type"][:60]], "empty": ""})
    if compact:   # readable court-report layout: one reconciliation row per evidence + container differences
        blocks.append({"t": "subhead", "text": "Reconciliation by evidence source"})
        rows = []
        for e in s["evidence"]:
            t, nst = e["top"], e["nested"]
            prob = sum(t[k]["count"] + nst[k]["count"] for k in CLASSES if k not in ("ok", "exceptions"))
            rows.append([f"#{e['evidence_id']} {e['label']}", _n(e["source_files"]), _n(e["extracted_items"]),
                         _n(t["ok"]["count"] + nst["ok"]["count"]),
                         _n(t["exceptions"]["count"] + nst["exceptions"]["count"]), _n(prob),
                         "Balanced" if e["balanced"] else
                         f"{sum(1 for c in e['checks'] if not c['ok'])} check(s) differ"])
        blocks.append({"t": "table", "columns": [
            {"label": "Evidence", "w": 28}, {"label": "Source files", "w": 11, "align": "right"},
            {"label": "Extracted", "w": 11, "align": "right"}, {"label": "Complete", "w": 11, "align": "right"},
            {"label": "With exceptions", "w": 12, "align": "right"}, {"label": "Not processed", "w": 12,
                                                                      "align": "right"},
            {"label": "Result", "w": 15}], "rows": rows, "empty": "No evidence sources have been added."})
        for e in s["evidence"]:
            if e.get("derived"):
                blocks.append({"t": "p", "text": f"Derived items of evidence #{e['evidence_id']} ({e['label']})",
                               "style": "strong"})
                blocks.append(derived_table(e))
        disc = [(e, c) for e in s["evidence"] for c in e["containers"]["discrepancies"]]
        failed = [(e, c) for e in s["evidence"] for c in e["checks"] if not c["ok"]]
        if failed:
            blocks.append({"t": "table", "columns": [
                {"label": "Evidence", "w": 18}, {"label": "Check", "w": 40}, {"label": "Expected", "w": 21,
                                                                             "mono": True},
                {"label": "Actual", "w": 21, "mono": True}],
                "rows": [[f"#{e['evidence_id']}", c["check"], _short(c["expected"]), _short(c["actual"])]
                         for e, c in failed], "empty": ""})
        if disc:
            blocks.append({"t": "table", "columns": [
                {"label": "Item", "w": 7, "align": "right"}, {"label": "Container", "w": 37, "mono": True},
                {"label": "Declared", "w": 12, "align": "right"}, {"label": "Recorded", "w": 13, "align": "right"},
                {"label": "Result", "w": 31}],
                "rows": [[str(c["id"]), c["vpath"], _n(c["declared"]), _n(c["found"]), c["result"]]
                         for _, c in disc], "empty": ""})
    for e in ([] if compact else s["evidence"]):
        blocks.append({"t": "subhead", "text": f"Evidence #{e['evidence_id']} \u2014 {e['label']}"})
        blocks.append({"t": "kv", "rows": [
            {"k": "Custodian", "v": e["custodian"] or "\u2014"},
            {"k": "Source path", "v": e["source_root"] or "\u2014", "mono": True},
            {"k": "Manifest SHA-256", "v": e["manifest_sha256"] or "\u2014", "mono": True},
            {"k": "Source files / bytes", "v": f"{_n(e['source_files'])} / {_n(e['source_bytes'])}"},
            *([{"k": "Derived items / bytes", "v": f"{_n(e['derived_items'])} / {_n(e['derived_bytes'])}"}]
              if e.get("derived_items") else []),
            {"k": "Extracted items / folders", "v": f"{_n(e['extracted_items'])} / {_n(e['folders'])}"},
            {"k": "Exceptions", "v": _n(e["exceptions"])},
            {"k": "Reconciliation", "v": "balanced" if e["balanced"] else "differences found (see checks)"}]})
        blocks.append({"t": "p", "text": "Outcome of every source file (as found at scan) and every item extracted "
                                         "from a container", "style": "strong"})
        blocks.append(recon_table(e))
        if e.get("derived"):
            blocks.append({"t": "p", "text": "Derived items (not files of the live file systems; reconciled "
                                             "separately)", "style": "strong"})
            blocks.append(derived_table(e))
        blocks.append({"t": "p", "text": "Independent checks", "style": "strong"})
        blocks.append(checks_table(e))
        cs = e["containers"]
        if cs["all"]:
            blocks.append({"t": "p", "text": (
                f"Containers with a declared member count: {_n(cs['checked'])} checked, {_n(cs['matched'])} "
                f"matched, {_n(len(cs['discrepancies']))} differ; {_n(cs['no_count'])} without a declared count."),
                "style": "small"})
        if cs["discrepancies"]:
            blocks.append({"t": "table", "columns": [
                {"label": "Item", "w": 7, "align": "right"}, {"label": "Container", "w": 34, "mono": True},
                {"label": "Declared", "w": 12, "align": "right"}, {"label": "Recorded", "w": 13, "align": "right"},
                {"label": "Result", "w": 34}],
                "rows": [[str(c["id"]), c["vpath"], _n(c["declared"]), _n(c["found"]),
                          f"{c['result']}; count source: {c['source']}"] for c in cs["discrepancies"]],
                "empty": ""})
    rows = data["rows"]
    blocks.append({"t": "subhead", "text": "Exception list"})
    if not full_list:
        blocks.append({"t": "p", "text": ref_note or (
            f"The complete list of {_n(len(rows))} exception item(s) is produced as the separate processing "
            "exception report (PDF, CSV and XLSX) generated from the same case data.")})
        return blocks
    if not rows:
        blocks.append({"t": "p", "text": "No exceptions are recorded.", "style": "muted"})
        return blocks
    shown = rows[:list_cap]
    if len(rows) > len(shown):
        blocks.append({"t": "note", "tone": "info", "text": (
            f"The first {_n(len(shown))} of {_n(len(rows))} exception items are listed; the CSV/XLSX export of the "
            "processing exception report contains every item.")})
    blocks.append({"t": "table", "columns": [
        {"label": "Item", "w": 7, "align": "right"}, {"label": "Virtual path", "w": 31, "mono": True},
        {"label": "Size", "w": 9, "align": "right"}, {"label": "Reason", "w": 17}, {"label": "Detail", "w": 19},
        {"label": "SHA-256", "w": 17, "mono": True, "hash": True}],
        "rows": [[str(r["id"]), r["vpath"], _n(r["size"]) if r["size"] is not None else "\u2014",
                  r["reason_title"] + (f" (retried {r['retry_count']}\u00d7)" if r["retry_count"] else ""),
                  (r["detail"] or "\u2014")[:300], r["sha256"] or "\u2014"] for r in shown], "empty": ""})
    return blocks


def report_model(case, data: dict, generated_at: float, actor: str | None = None) -> dict:
    info = {r[0]: r[1] for r in case.db.execute("SELECT key, value FROM case_info")}
    gen = float(generated_at)
    utc = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(gen))
    digest = hashlib.sha256(json.dumps(data["summary"]["totals"], sort_keys=True).encode()).hexdigest()
    code = "EXC-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
    examiner = info.get("examiner") or actor or None
    meta = {"report_id": 0, "report_code": code, "title": "Processing exception report",
            "case_name": info.get("name") or "Case", "case_number": info.get("case_number") or None,
            "agency": info.get("agency") or None, "offence": info.get("offence") or None, "examiner": examiner,
            "generated_at": gen, "generated_utc": utc, "generated_local": None,
            "generated_human": time.strftime("%d %b %Y, %H:%M UTC", time.gmtime(gen)).lstrip("0"),
            "timezone_label": "UTC", "tool": TOOL_NAME, "tool_version": TOOL_VERSION,
            "tool_line": f"{TOOL_NAME} {TOOL_VERSION}", "marking": "CONFIDENTIAL \u2014 LAW ENFORCEMENT SENSITIVE",
            "settings_sha256": digest, "layout": "detailed", "lang": "en"}
    fields = [{"k": k, "v": str(v)} for k, v in (
        ("Case number", meta["case_number"]), ("Examiner", examiner), ("Date of report", meta["generated_human"]),
        ("Report reference", code)) if v]
    cover = {"kicker": "Processing exception report", "title": "Processing exceptions and reconciliation",
             "subtitle": meta["case_name"], "fields": fields,
             "statement": (f"Produced with {meta['tool_line']} from the case database on {utc}. The SHA-256 of this "
                           "file is recorded in the case audit trail (action \u201creport.exceptions\u201d).")}
    blocks = summary_blocks(data, full_list=True, list_cap=PDF_MAX_ROWS)
    sections = [{"anchor": "sec-exceptions", "number": "1", "title": "Exceptions and reconciliation",
                 "heading": "1. Exceptions and reconciliation", "level": 1, "appendix": False, "front": False,
                 "blocks": blocks}]
    return {"version": 2, "layout": "detailed", "meta": meta, "cover": cover, "toc": False,
            "toc_entries": [{"level": 1, "anchor": "sec-exceptions", "text": sections[0]["heading"]}],
            "sections": sections}


FORMATS = {"csv": ("text/csv; charset=utf-8", "csv"),
           "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
           "html": ("text/html; charset=utf-8", "html"), "pdf": ("application/pdf", "pdf")}


def build_file(case, fmt: str, generated_at: float, actor: str | None = None, data: dict | None = None) -> bytes:
    data = data if data is not None else dataset(case)
    if fmt == "csv":
        return export_csv(data)
    model = report_model(case, data, generated_at, actor)
    if fmt == "xlsx":
        return export_xlsx(data, model["meta"])
    from .report_render import render
    return render(model, fmt)


def file_name(fmt: str, generated_at: float) -> str:
    return f"exception-report-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(generated_at))}.{FORMATS[fmt][1]}"


# ======================================================================== endpoints
@router.get("/cases/{c}/exceptions/summary")
def exceptions_summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return dataset(case)["summary"]


@router.get("/cases/{c}/exceptions/items")
def exceptions_items(c: str, request: Request, reason: str | None = None, status: str | None = None,
                     evidence_id: int | None = None, custodian: str | None = None, q: str | None = None,
                     page: int = 1, page_size: int = 100):
    page = max(1, page)
    page_size = max(1, min(page_size, 1000))
    with state_of(request).ro(c) as case:
        rows = filter_rows(dataset(case)["rows"], reason, status, evidence_id, q, custodian)
    return {"total": len(rows), "page": page, "page_size": page_size,
            "items": rows[(page - 1) * page_size: page * page_size]}


def _make(c: str, request: Request, fmt: str):
    if fmt not in FORMATS:
        raise HTTPException(400, f"Unsupported format: {fmt}")
    st = state_of(request)
    actor = actor_of(request)
    gen = time.time()
    with st.ro(c) as case:
        data = build_file(case, fmt, gen, actor)
        path = case.path
        tot = dataset(case)["summary"]["totals"]
    return st, path, actor, gen, data, tot


def _audit(st, path, actor, name, fmt, data, tot, where):
    st.audit(path, "report.exceptions", actor, name, {
        "format": fmt, "file": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
        "exceptions": tot["exceptions"], "source_files": tot["source_files"], "failed_checks": tot["failed_checks"],
        "container_discrepancies": tot["container_discrepancies"], "delivered": where})


@router.get("/cases/{c}/exceptions.{fmt}")
def exceptions_download(c: str, fmt: str, request: Request):
    st, path, actor, gen, data, tot = _make(c, request, fmt)
    name = file_name(fmt, gen)
    _audit(st, path, actor, name, fmt, data, tot, "download")
    return Response(data, media_type=FORMATS[fmt][0], headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Content-SHA256": hashlib.sha256(data).hexdigest()})


@router.post("/cases/{c}/exceptions/report")
def exceptions_report(c: str, request: Request, body: dict = Body(default={})):
    fmt = str((body or {}).get("format") or "pdf").lower()
    st, path, actor, gen, data, tot = _make(c, request, fmt)
    name = file_name(fmt, gen)
    out_dir = os.path.join(path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    f = os.path.join(out_dir, name)
    tmp = f + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, f)
    _audit(st, path, actor, name, fmt, data, tot, "case exports folder")
    return {"name": name, "path": f, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "url": f"/api/cases/{c}/exports/{name}", "format": fmt}
