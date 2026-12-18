"""Duplicate sources, "new items only" ingest, re-processing an evidence source, re-running newer parsers.

Duplicate-source warning
  A fast fingerprint of every evidence source is kept in `evidence_fingerprint` (schema_reprocess.sql):
  * folder: order-independent hash over (relative path, size, mtime) of every regular file (strict) and over
    (relative path, size) only (loose - a copy changes timestamps but not names or sizes). Accumulated during the
    ingest scan (no extra pass over the source);
  * image: the acquisition hashes the image records (E01 MD5/SHA-1) and a SHA-256 over the first and last MiB of
    the media plus its size (no full read).
  check_duplicate() computes the same for a path about to be added and compares it with the case; for folders it also
  measures the overlap (same relative path and size) with each folder already in the case, so an incremental export
  (Takeout June after Takeout May) is recognised too.

New items only (ingest option mode='new_only')
  Implemented in analyser/ingest/job.py (Ingestor.handle): an object whose SHA-256 already exists in ANOTHER evidence
  of the case is not added as an item; it is recorded in `evidence_already_present` (vpath, size, SHA-256, the item
  already in the case). Reconciliation: files found at scan = items added + already present.

Re-process an evidence source (ReprocessIngestor; jobs.kind='ingest', params.reprocess={scope:'all', options})
  Re-runs the analysis of every item of the evidence from the case store (or the original file / the image locator
  when the native was not stored) with the current software - no re-scan of the source, no container re-expansion:
  item ids, vpaths, families, findings, tags and review coding are kept; derived data (text, metadata, artifacts,
  entities, communications, e-mail fields, keyword hits, thumbnails, fingerprints) is replaced. Artifacts are matched
  by (type, locator, title, time) so unchanged artifacts keep their ids; artifacts a finding refers to are never
  deleted (marked superseded instead). A native whose SHA-256 differs from the recorded value is never used.
  Each item gets meta.reprocess_history; the run is audited ('process.reprocess').
  scope 'problems' delegates to the existing retry (analyser/ingest/retry.py).

Re-run newer parsers (ReparseRunner; params.reparse={parsers, evidence_id})
  PARSERS_CHANGELOG lists the content-based parsers added since cases were first processed. case_info
  'parsers_version' records the version a case is up to date with (set when the first evidence of a new case is
  processed; absent on older cases = 0) and 'parsers_applied' records parsers run later. Content parsers
  ('takeout', 'windows') re-analyse the stored natives they recognise (ReprocessIngestor restricted to those items);
  case parsers re-run their feature's own job function (custom artifacts, PII/names, picture fingerprints, fuzzy
  index). Nothing is re-ingested.
"""
from __future__ import annotations

import collections
import hashlib
import io
import json
import os
import sqlite3
import time
import traceback
from types import SimpleNamespace

from .job import Cancelled, Ingestor, _rm, log
from .options import fs_path, normalise_options
from .problems import RETRY_STATUSES
from .retry import LIMIT_KEYS, RetryIngestor, create_retry_jobs, masked

# ======================================================================
# parsers changelog
# ======================================================================
PARSERS_CHANGELOG = [
    {"version": 1, "parser": "takeout", "kind": "content", "title": "Google Takeout",
     "detail": "My Activity, Location History / Timeline, Chrome autofill and history, Pay, Keep, Drive and Photos "
               "metadata, Hangouts / Google Chat recognised by structure."},
    {"version": 2, "parser": "windows", "kind": "content", "title": "Windows artifacts",
     "detail": "Registry hives, event logs, Prefetch, LNK and Jump Lists, Recycle Bin, SRUM, Amcache, USN journal - "
               "from disk images and from files exported into folders."},
    {"version": 3, "parser": "custom", "kind": "case", "title": "Custom artifacts",
     "detail": "Enabled examiner-defined artifact definitions (case and library) applied to every item."},
    {"version": 4, "parser": "pii", "kind": "case", "title": "Identifiers and person names",
     "detail": "Indian identifiers (Aadhaar, PAN, UPI, IFSC ...) and person names re-extracted from stored text."},
    {"version": 5, "parser": "pictures", "kind": "case", "title": "Picture fingerprints",
     "detail": "Perceptual fingerprints, picture classes and look-alike groups for pictures not yet fingerprinted."},
    {"version": 6, "parser": "fuzzy", "kind": "case", "title": "Fuzzy search index",
     "detail": "Spelling-variant / phonetic vocabulary used by fuzzy keyword search."},
    {"version": 7, "parser": "socials", "kind": "content", "title": "Social and messaging account exports",
     "detail": "Facebook / Instagram 'Download your information', WhatsApp account reports, X archive, Snapchat "
               "My Data, Telegram account export, Apple Messages chat.db, Signal backups (with the passphrase in "
               "the case password list) - recognised by content."},
]
PARSERS_VERSION = max(e["version"] for e in PARSERS_CHANGELOG)
PARSERS = {e["parser"]: e for e in PARSERS_CHANGELOG}
CONTENT_PARSERS = tuple(e["parser"] for e in PARSERS_CHANGELOG if e["kind"] == "content")
CASE_PARSERS = tuple(e["parser"] for e in PARSERS_CHANGELOG if e["kind"] == "case")

# ingest options a full re-process may change (the rest - limits, natives policy - are fixed by the evidence)
REPROCESS_KEYS = ("ocr", "ocr_images", "ocr_max_pages", "ocr_timeout", "ocr_langs", "ocr_engine",
                  "extract_entities", "thumbnails", "passwords")
INLINE_REPROCESS = 16 * 1024 * 1024
# metadata recorded by ingest (container expansion, image walk, history) that a re-analysis does not reproduce
KEEP_META = {"retry_history", "reprocess_history", "processing", "support_note", "rar_volume_of", "rar_volume",
             "rar_header_encrypted", "rar_volumes", "rar_solid", "rar_backend", "header_encrypted", "archive_type",
             "expanded_with", "mail_reconciliation", "mail_formats", "attachment_notes", "security", "olm_messages",
             "split_volume_of", "split_part", "split_first_part", "python_error", "pst_encryption", "pst_counts",
             "listed_reason", "system_reason"}
PROTECTED_LOCATORS = ("custom:", "takeout:photos-sidecar:")   # artifacts added by features, not by analyse()


def _ci(con, key: str):
    try:
        r = con.execute("SELECT value FROM case_info WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return r[0] if r else None


def _jl(v, default=None):
    if v in (None, ""):
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def parsers_status(con) -> dict:
    """Which parsers have run on this case. 'pending' = parsers added (or changed) after the case was processed."""
    raw = _ci(con, "parsers_version")
    n_ev = con.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
    try:
        case_v = int(raw) if raw not in (None, "") else (PARSERS_VERSION if n_ev == 0 else 0)
    except ValueError:
        case_v = 0
    applied = _jl(_ci(con, "parsers_applied"), {}) or {}
    pending = [dict(e) for e in PARSERS_CHANGELOG if max(case_v, int(applied.get(e["parser"]) or 0)) < e["version"]]
    return {"current": PARSERS_VERSION, "case_version": case_v, "applied": applied, "evidence": n_ev,
            "pending": pending, "up_to_date": not pending, "changelog": PARSERS_CHANGELOG}


def note_ingest_parsers(case, ev_id: int) -> None:
    """After an ingest: a case whose evidence were all processed by this version is up to date."""
    db = case.db
    if _ci(db, "parsers_version") not in (None, ""):
        return
    others = db.execute("SELECT COUNT(*) FROM evidence WHERE id<>? AND status IN ('done', 'failed')",
                        (ev_id,)).fetchone()[0]
    if not others:
        case.set_info("parsers_version", str(PARSERS_VERSION))


# ======================================================================
# fingerprints / duplicate sources
# ======================================================================
_MOD = 1 << 256


def _h(s: str) -> int:
    return int.from_bytes(hashlib.sha256(s.encode("utf-8", "surrogateescape")).digest(), "big")


class FolderFingerprint:
    """Order-independent fingerprint of a folder (sum of per-file hashes): strict = path+size+mtime, loose = path+size."""

    SAMPLE = 50_000

    def __init__(self):
        self.strict = 0
        self.loose = 0
        self.files = 0
        self.bytes = 0
        self.sample: list[tuple[str, int]] = []

    def add(self, rel: str, size: int, mtime: float | None):
        rel = rel.replace("\\", "/").strip("/")
        size = int(size or 0)
        self.strict = (self.strict + _h(f"{rel}\t{size}\t{int(mtime or 0)}")) % _MOD
        self.loose = (self.loose + _h(f"{rel}\t{size}")) % _MOD
        self.files += 1
        self.bytes += size
        if len(self.sample) < self.SAMPLE:
            self.sample.append((rel, size))

    def result(self, partial: bool = False) -> dict:
        return {"kind": "folder", "method": "manifest", "fingerprint": f"{self.strict:064x}",
                "loose": f"{self.loose:064x}", "files": self.files, "bytes": self.bytes, "partial": partial}


def folder_fingerprint(path: str, max_seconds: float | None = 60.0) -> tuple[dict, list]:
    """Walk a folder (stat only): fingerprint + a sample of (relative path, size) for the overlap check."""
    fp = FolderFingerprint()
    t0 = time.monotonic()
    stack = [(fs_path(path), "")]
    partial = False
    while stack:
        d, rel = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            erel = f"{rel}/{e.name}" if rel else e.name
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append((e.path, erel))
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    fp.add(erel, st.st_size, st.st_mtime)
            except OSError:
                continue
        if max_seconds is not None and time.monotonic() - t0 > max_seconds:
            partial = bool(stack)
            break
    return fp.result(partial), fp.sample


def image_fingerprint(path: str, options: dict | None = None) -> dict:
    """Stored acquisition hashes (if any) + SHA-256 of the first and last MiB of the media and its size."""
    from .image_ingest import _close, open_image, stored_hashes
    nopts = normalise_options(options)
    img = open_image(path, nopts)
    try:
        size = int(getattr(img, "size", 0) or 0)
        mib = 1024 * 1024
        h = hashlib.sha256()
        h.update(img.read(0, min(mib, size)) or b"")
        if size > mib:
            h.update(img.read(max(mib, size - mib), min(mib, size - mib)) or b"")
        h.update(str(size).encode())
        acq = {}
        try:
            acq = stored_hashes(img.acquisition() or {})
        except Exception:  # noqa: BLE001
            acq = {}
    finally:
        _close(img)
    acq_s = ";".join(f"{a}={acq[a]}" for a in sorted(acq))
    return {"kind": "image", "method": "acquisition_hash" if acq else "head_tail", "fingerprint": "ht:" + h.hexdigest(),
            "loose": acq_s or None, "files": None, "bytes": size, "partial": False, "stored_hashes": acq}


def record_fingerprint(db, ev_id: int, fp: dict) -> None:
    db.execute("INSERT OR REPLACE INTO evidence_fingerprint(evidence_id, kind, method, fingerprint, loose, files, bytes, "
               "computed_at) VALUES (?,?,?,?,?,?,?,?)",
               (ev_id, fp["kind"], fp["method"], fp["fingerprint"], fp.get("loose"), fp.get("files"), fp.get("bytes"),
                time.time()))


def fingerprint_from_items(con, ev_id: int) -> dict:
    """Folder fingerprint of an evidence processed before fingerprints were recorded (from its top-level items)."""
    fp = FolderFingerprint()
    prefix = f"ev{ev_id}:/"
    for vp, size, mtime in con.execute(
            "SELECT vpath, size, mtime FROM items WHERE evidence_id=? AND archive_depth=0 AND is_dir=0 AND NOT "
            "(status='unsupported' AND (status_detail LIKE 'symbolic link%' OR status_detail LIKE 'special file%')) "
            "AND NOT (status='error' AND size IS NULL)", (ev_id,)):
        fp.add(vp[len(prefix):], size or 0, mtime)
    r = fp.result()
    r["method"] = "items"
    return r


def _evidence_fps(con) -> list[dict]:
    from analyser.features.images import evidence_kinds
    kinds = evidence_kinds(con)
    stored = {}
    try:
        stored = {r["evidence_id"]: dict(r) for r in con.execute("SELECT * FROM evidence_fingerprint")}
    except sqlite3.OperationalError:
        pass
    out = []
    for r in con.execute("SELECT id, label, source_root, status, item_count FROM evidence ORDER BY id"):
        fp = stored.get(r["id"])
        if fp is None and kinds.get(r["id"]) != "image" and r["status"] in ("done", "failed"):
            fp = fingerprint_from_items(con, r["id"])
        out.append({"id": r["id"], "label": r["label"], "source_root": r["source_root"], "status": r["status"],
                    "kind": kinds.get(r["id"], "folder"), "fp": fp, "item_count": r["item_count"]})
    return out


def _norm(p: str | None) -> str:
    return os.path.normcase(os.path.abspath(p or "")).rstrip("\\/")


def check_duplicate(con, path: str, kind: str = "folder", options: dict | None = None,
                    max_seconds: float = 30.0) -> dict:
    """Compare a source about to be added with the evidence already in the case."""
    path = os.path.abspath(path)
    kind = kind if kind in ("image", "file") else "folder"
    t0 = time.monotonic()
    sample: list = []
    if kind == "image":
        fp = image_fingerprint(path, options)
    elif kind == "file":    # single-file evidence (analyser/ingest/file_evidence.py)
        from .file_evidence import file_fingerprint
        fp = file_fingerprint(path)
    else:
        fp, sample = folder_fingerprint(path, max_seconds=max_seconds)
    matches = []
    for ev in _evidence_fps(con):
        efp = ev["fp"] or {}
        m = None
        if _norm(ev["source_root"]) == _norm(path):
            m = {"match": "same_path", "text": "the same path was added before"}
        if kind == "image" and ev["kind"] == "image" and efp:
            mine = dict(x.split("=", 1) for x in (fp.get("loose") or "").split(";") if "=" in x)
            theirs = dict(x.split("=", 1) for x in (efp.get("loose") or "").split(";") if "=" in x)
            common = [a for a in mine if a in theirs and mine[a] == theirs[a]]
            if common:
                m = {"match": "identical", "text": f"same acquisition {common[0].upper()} hash"}
            elif efp.get("fingerprint") == fp["fingerprint"]:
                m = {"match": "identical", "text": "same media size and the same first and last MiB of data"}
        elif kind == ev["kind"] and kind in ("folder", "file") and efp and not fp.get("partial"):
            if efp.get("fingerprint") == fp["fingerprint"]:
                m = {"match": "identical", "text": f"same {fp['files']:,} files (paths, sizes and dates)"}
            elif efp.get("loose") and efp.get("loose") == fp["loose"]:
                m = {"match": "same_files", "text": f"same {fp['files']:,} files (paths and sizes; dates differ)"}
        if m is not None:
            m.update({"evidence_id": ev["id"], "label": ev["label"], "source_root": ev["source_root"],
                      "status": ev["status"], "files": (efp or {}).get("files"), "kind": ev["kind"]})
            matches.append(m)
    # partial overlap (incremental exports): same relative path and size as files of a folder already in the case
    overlap = []
    if kind == "folder" and sample:
        done = {m["evidence_id"] for m in matches if m["match"] in ("identical", "same_files")}
        for ev in _evidence_fps(con):
            if ev["kind"] != "folder" or ev["id"] in done or ev["status"] not in ("done", "failed"):
                continue
            prefix = f"ev{ev['id']}:/"
            hit = checked = 0
            for rel, size in sample:
                if time.monotonic() - t0 > max_seconds:
                    break
                checked += 1
                r = con.execute("SELECT size FROM items WHERE vpath=?", (prefix + rel,)).fetchone()
                if r is not None and (r[0] or 0) == size:
                    hit += 1
            if checked and hit:
                pct = round(100.0 * hit / checked, 1)
                if pct >= 10 or hit >= 50:
                    overlap.append({"evidence_id": ev["id"], "label": ev["label"], "source_root": ev["source_root"],
                                    "status": ev["status"], "kind": "folder", "match": "overlap",
                                    "overlap_files": hit, "checked": checked, "overlap_pct": pct,
                                    "files": (ev["fp"] or {}).get("files"),
                                    "text": f"{hit:,} of {checked:,} files have the same path and size ({pct:g} %)"})
    matches += sorted(overlap, key=lambda x: -x["overlap_files"])
    order = {"identical": 0, "same_files": 1, "same_path": 2, "overlap": 3}
    matches.sort(key=lambda x: order.get(x["match"], 9))
    return {"path": path, "kind": kind, "fingerprint": {k: v for k, v in fp.items() if k != "stored_hashes"},
            "stored_hashes": fp.get("stored_hashes"), "duplicate": bool(matches), "matches": matches,
            "seconds": round(time.monotonic() - t0, 2)}


def already_present_summary(con, ev_id: int | None = None) -> dict:
    """{evidence_id: {count, bytes, top, nested}} of files skipped as already present (new items only)."""
    q = ("SELECT evidence_id, COUNT(*), COALESCE(SUM(size),0), SUM(archive_depth=0), SUM(archive_depth>0) "
         "FROM evidence_already_present")
    a: tuple = ()
    if ev_id is not None:
        q += " WHERE evidence_id=?"
        a = (ev_id,)
    try:
        rows = con.execute(q + " GROUP BY evidence_id", a).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {r[0]: {"count": r[1], "bytes": r[2], "top": r[3] or 0, "nested": r[4] or 0} for r in rows}


# ======================================================================
# job creation
# ======================================================================
def _clean_reprocess_options(options: dict | None) -> dict:
    opts = dict(options or {})
    unknown = sorted(k for k in opts if k not in REPROCESS_KEYS and k not in LIMIT_KEYS)
    if unknown:
        raise ValueError(f"Unknown re-process option(s): {', '.join(unknown)}")
    if opts.get("passwords") is not None and not isinstance(opts["passwords"], list):
        raise ValueError("passwords must be a list")
    normalise_options({k: v for k, v in opts.items() if k != "passwords"})   # type check (raises)
    return opts


def create_reprocess_job(case, ev_id: int, scope: str, options: dict | None, actor: str | None) -> list[dict]:
    """Queue a re-process of one evidence. scope 'problems' -> retry jobs; 'all' -> one ReprocessIngestor job."""
    db = case.db
    ev = db.execute("SELECT id, options, status FROM evidence WHERE id=?", (ev_id,)).fetchone()
    if ev is None:
        raise LookupError(f"Evidence not found: {ev_id}")
    opts = _clean_reprocess_options(options)
    if scope == "problems":
        return create_retry_jobs(case, ev_id, list(RETRY_STATUSES), None,
                                 {k: v for k, v in opts.items() if k in LIMIT_KEYS or k == "passwords"}, actor)
    if scope != "all":
        raise ValueError("scope must be 'all' or 'problems'")
    new_pw = [str(p) for p in (opts.pop("passwords", None) or []) if p not in (None, "")]
    if new_pw:
        eo = _jl(ev["options"], {}) or {}
        have = [str(p) for p in (eo.get("passwords") or [])]
        eo["passwords"] = have + [p for p in new_pw if p not in have]
        db.execute("UPDATE evidence SET options=? WHERE id=?", (json.dumps(eo), ev_id))
    over = {k: v for k, v in opts.items() if k in REPROCESS_KEYS and v is not None}
    n = db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND sha256 IS NOT NULL",
                   (ev_id,)).fetchone()[0]
    params = {"evidence_id": ev_id, "actor": actor,
              "reprocess": {"scope": "all", "options": over, "passwords_added": len(new_pw), "requested": n}}
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)", (json.dumps(params),))
    case.audit("process.reprocess.request", actor=actor, target=f"ev{ev_id}",
               detail={"job_id": cur.lastrowid, "scope": "all", "items": n, "options": over,
                       "passwords_added": len(new_pw)})
    db.commit()
    return [{"evidence_id": ev_id, "job_id": cur.lastrowid, "items": n}]


def create_reparse_job(case, parsers: list[str] | None, evidence_id: int | None, actor: str | None) -> dict:
    db = case.db
    st = parsers_status(db)
    if parsers:
        bad = [p for p in parsers if p not in PARSERS]
        if bad:
            raise ValueError(f"Unknown parser(s): {', '.join(bad)} (known: {', '.join(PARSERS)})")
        chosen = [p for p in PARSERS if p in parsers]
    else:
        chosen = [e["parser"] for e in st["pending"]] or list(PARSERS)
    if evidence_id is not None and not db.execute("SELECT 1 FROM evidence WHERE id=?", (evidence_id,)).fetchone():
        raise LookupError(f"Evidence not found: {evidence_id}")
    params = {"evidence_id": evidence_id, "actor": actor,
              "reparse": {"parsers": chosen, "evidence_id": evidence_id, "from_version": st["case_version"],
                          "to_version": PARSERS_VERSION}}
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)", (json.dumps(params),))
    case.audit("process.reparse.request", actor=actor, target=f"ev{evidence_id}" if evidence_id else None,
               detail={"job_id": cur.lastrowid, "parsers": chosen, "evidence_id": evidence_id,
                       "case_parsers_version": st["case_version"], "current": PARSERS_VERSION})
    db.commit()
    return {"job_id": cur.lastrowid, "parsers": chosen, "evidence_id": evidence_id}


# ======================================================================
# re-process (re-analysis in place)
# ======================================================================
class ReprocessIngestor(RetryIngestor):
    def __init__(self, case, job_id: int, params: dict | None = None):
        super().__init__(case, job_id, params=params)
        self.rq = self.params.get("reprocess") or {}
        over = {k: v for k, v in (self.rq.get("options") or {}).items() if k in REPROCESS_KEYS and k != "passwords"
                and v is not None}
        base = _jl(self.ev["options"], {}) or {}
        opts = normalise_options({**base, **over})
        if opts.get("image_profile") == "triage" and base.get("kind") == "image":
            opts.update(ocr=False, ocr_images=False, thumbnails=False)
        opts["mode"] = "all"
        self.opts = opts
        self.new_only = False
        self.task_opts = {**opts, "expand_archives": False}    # members exist as their own items
        self.scope = self.rq.get("scope") or "all"
        self.parsers = [p for p in (self.rq.get("parsers") or []) if p in CONTENT_PARSERS]
        self.c = collections.Counter()
        self._cur_iid: int | None = None
        self.ev_status_before = self.ev["status"] if self.ev["status"] not in ("queued", "running") else "done"

    # ------------------------------------------------------------------ run
    def run(self):
        db = self.db
        st = db.execute("SELECT status FROM jobs WHERE id=?", (self.job_id,)).fetchone()[0]
        if st == "cancelled":
            self.case.job_update(self.job_id, commit=True, finished_at=time.time(), message="Cancelled by user")
            return
        self.case.job_update(self.job_id, commit=False, status="running", pid=os.getpid(),
                             started_at=time.time(), message=None, finished_at=None)
        db.execute("UPDATE evidence SET status='running' WHERE id=?", (self.ev_id,))
        self.case.audit("process.reprocess.start", actor=self.actor, target=f"ev{self.ev_id}",
                        detail={"job_id": self.job_id, "scope": self.scope, "options": self.rq.get("options") or {}})
        db.commit()
        self.note(f"ev{self.ev_id} re-process of every item from the case store (no re-scan of the source)")
        try:
            counts = self.execute(finalise_case=True)
            Ingestor.finish_evidence(self, self.ev_status_before)
            elapsed = time.monotonic() - self._started
            self.phase_seconds[self.phase] = round(time.monotonic() - self._phase_t0, 2)
            self.case.audit("process.reprocess", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "scope": self.scope,
                                    "options": self.rq.get("options") or {}, **counts})
            msg = (f"Re-processed {counts['reanalysed']} items of evidence #{self.ev_id} - "
                   f"{counts['unavailable']} without an available native, {counts['failed']} failed "
                   f"(earlier results kept)")
            self.note(f"ev{self.ev_id} {msg}")
            proc_s = self.phase_seconds.get("process") or 0
            job_result = {"evidence_id": self.ev_id, "reprocess": counts, "items": self.n_items_total,
                          "errors": self.n_errors, "seconds": round(elapsed, 2), "bytes_processed": self.bytes_done,
                          "warnings": self.n_warn, "phases": dict(self.phase_seconds),
                          "items_per_sec": round(counts["reanalysed"] / proc_s, 2) if proc_s > 0 else None,
                          "live": False, "log": list(self.log_tail), **(self.finalise_stats or {})}
            cur = db.execute("UPDATE jobs SET status='done', phase='done', finished_at=?, done=?, message=?, result=? "
                             "WHERE id=? AND status='running'",
                             (time.time(), self.total, msg, json.dumps(job_result, default=str), self.job_id))
            if cur.rowcount == 0:
                raise Cancelled()
            db.commit()
        except Cancelled:
            self._shutdown_pool(kill=True)
            db.rollback()
            db.execute("UPDATE evidence SET status=? WHERE id=?", (self.ev_status_before, self.ev_id))
            self.case.job_update(self.job_id, commit=False, finished_at=time.time(),
                                 message="Re-process cancelled by user (items already re-analysed are kept)",
                                 result=self.live_status(final=True))
            self.case.audit("process.reprocess.cancelled", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "done": self.done})
            db.commit()
        except BaseException as e:
            self._shutdown_pool(kill=True)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            tb = traceback.format_exc()
            db.execute("UPDATE evidence SET status=? WHERE id=?", (self.ev_status_before, self.ev_id))
            self.case.job_update(self.job_id, commit=False, status="failed", finished_at=time.time(),
                                 message=f"Re-process failed: {type(e).__name__}: {e}"[:2000],
                                 result={"error": f"{type(e).__name__}: {e}", "traceback": tb[-4000:],
                                         "live": False, "log": list(self.log_tail)})
            self.case.audit("process.reprocess.failed", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "error": f"{type(e).__name__}: {e}"})
            db.commit()
            log(f"ev{self.ev_id} re-process FAILED: {type(e).__name__}: {e}")
            if not isinstance(e, Exception):
                raise

    finalise_stats: dict | None = None

    def execute(self, finalise_case: bool) -> dict:
        """select -> process -> (finalise). Used by run() and by ReparseRunner (finalise_case=False)."""
        os.makedirs(self.tmp_dir, exist_ok=True)
        self.set_phase("scan")
        self.select_all()
        self.set_phase("process")
        self.real_tasks = []
        self.process()
        self.set_phase("finalise")
        self.commit(force=True)
        if finalise_case:
            lo = self.db.execute("SELECT MIN(id) FROM items WHERE evidence_id=?", (self.ev_id,)).fetchone()[0]
            self.first_item_id = lo
            from .finalise import finalise
            self.finalise_stats = finalise(self)
        return self.counts()

    def counts(self) -> dict:
        c = self.c
        return {"selected": c["selected"], "reanalysed": c["reanalysed"], "failed": c["failed"],
                "unavailable": c["unavailable"], "hash_mismatch": c["hash_mismatch"],
                "listed_only_skipped": c["listed_only"], "containers_skipped": c["containers_skipped"],
                "not_matching_parsers": c["not_matching"], "artifacts_kept": c["art_kept"],
                "artifacts_updated": c["art_updated"], "artifacts_added": c["art_added"],
                "artifacts_removed": c["art_removed"], "artifacts_superseded": c["art_superseded"],
                "parsers": self.parsers or None}

    # --------------------------------------------------------------- select
    def select_all(self):
        db = self.db
        rows = db.execute(
            "SELECT id, parent_id, vpath, name, ext, status, status_detail, is_dir, is_container, archive_depth, "
            "sha256, stored, family_id, size, category, meta FROM items WHERE evidence_id=? AND is_dir=0 "
            "AND sha256 IS NOT NULL ORDER BY id", (self.ev_id,)).fetchall()
        self.total = len(rows)
        jobs = []
        for r in rows:
            self.done += 1
            self.progress()
            m = _jl(r["meta"], {}) or {}
            if isinstance(m, dict) and m.get("processing") == "listed_only":
                self.c["listed_only"] += 1
                continue
            if r["is_container"] and r["category"] in ("Archive", "Mail Store"):
                self.c["containers_skipped"] += 1   # pure containers carry no text of their own
                continue
            nat = self._native(r)
            if nat is None:
                if not self.parsers:
                    self.c["unavailable"] += 1
                    self.unavailable.append({"id": r["id"], "vpath": r["vpath"]})
                    self._rhistory(r["id"], note="native not available (not stored, source unreachable) - not "
                                                 "re-processed")
                continue
            if self.parsers and not self._matches_parsers(r, nat):
                self.c["not_matching"] += 1
                continue
            job = self._task(r, nat)
            if job is None:
                self.c["unavailable"] += 1
                continue
            self.c["selected"] += 1
            jobs.append(job)
        self.pending.extend(jobs)
        what = f"parsers {', '.join(self.parsers)}" if self.parsers else "every item"
        self.note(f"ev{self.ev_id} re-process ({what}): {len(jobs)} items to re-analyse"
                  + (f", {self.c['unavailable']} without an available native" if self.c["unavailable"] else ""))
        self.progress(force=True, message=f"{len(jobs)} items to re-analyse")
        self.commit(force=True)

    def _head(self, nat, n: int = 65536) -> bytes:
        try:
            if nat[0] == "cas":
                return self.cas.read(nat[1], 0, n)
            if nat[0] == "path":
                with open(fs_path(nat[1]), "rb") as f:
                    return f.read(n)
            from .image_ingest import open_locator, register_keys
            register_keys(nat[1].get("image"), self.opts)
            with open_locator(nat[1]) as f:
                return f.read(n)
        except Exception:  # noqa: BLE001
            return b""

    def _matches_parsers(self, r, nat) -> bool:
        name, ext, cat = r["name"], (r["ext"] or ""), r["category"] or ""
        head = None
        if "takeout" in self.parsers:
            from analyser.extract.parsers import takeout as tk
            if ext in tk.TEXT_KINDS and cat != "Chat":
                head = self._head(nat)
                try:
                    if tk.detect(name, head, ext):
                        return True
                except Exception:  # noqa: BLE001
                    pass
        if "windows" in self.parsers:
            from analyser.extract.parsers import windows as wn
            if wn.candidate(name, SimpleNamespace(ext=ext, category=cat)):
                head = self._head(nat) if head is None else head
                try:
                    if wn.detect(name, head[:wn.HEAD], r["size"] or 0):
                        return True
                except Exception:  # noqa: BLE001
                    pass
        if "socials" in self.parsers:
            from analyser.extract.parsers import socials as so
            ti = SimpleNamespace(ext=ext, category=cat)
            if ext == "sqlite" or so.candidate(ti):
                head = self._head(nat) if head is None else head
                try:
                    if (ext == "sqlite" and b"chat_message_join" in head) or \
                            so.detect(name, head, ext, r["size"] or 0, cat):
                        return True
                except Exception:  # noqa: BLE001
                    pass
        return False

    def _task(self, r, nat) -> dict | None:
        fam = r["family_id"] if r["family_id"] not in (None, r["id"]) else None
        if nat[0] == "cas" and (r["size"] or 0) <= INLINE_REPROCESS:
            try:
                data = self.cas.read(nat[1])
            except Exception as e:  # noqa: BLE001
                self.note(f"cannot read stored native of {r['vpath']}: {type(e).__name__}: {e}", "warn")
                return None
            job = self._new_task(r["id"], r["name"], r["vpath"], r["archive_depth"], data=data, fam_ctx=fam)
            self.pending_inline += len(data)
            job["meta"]["existing"] = True
            job["meta"]["expect_sha"] = r["sha256"]
        else:
            job = self._task_for(r, nat)
            if job is None:
                return None
        job["task"]["opts"] = self.task_opts
        return job

    # ------------------------------------------------------------- results
    def _rhistory(self, iid: int, note: str | None = None, changes: dict | None = None):
        db = self.db
        row = db.execute("SELECT meta FROM items WHERE id=?", (iid,)).fetchone()
        meta = _jl(row[0], {}) if row else {}
        if not isinstance(meta, dict):
            meta = {"_meta": meta}
        h = meta.get("reprocess_history")
        h = h if isinstance(h, list) else []
        e = {"at": round(time.time(), 3), "job_id": self.job_id,
             "scope": f"parsers:{','.join(self.parsers)}" if self.parsers else self.scope,
             "options": masked(self.rq.get("options")) or {k: v for k, v in (self.rq.get("options") or {}).items()
                                                           if k != "passwords"}}
        if note:
            e["note"] = note
        if changes:
            e["changes"] = changes
        h.append(e)
        meta["reprocess_history"] = h[-20:]
        db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(meta, default=str, ensure_ascii=False), iid))
        self.touched.add(iid)

    def handle(self, job: dict, res: dict):
        meta = job["meta"]
        if not meta.get("existing"):
            return Ingestor.handle(self, job, res)
        iid = job["task"]["item_id"]
        db = self.db
        row = db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
        if row is None:
            self.done += 1
            return
        expect = meta.get("expect_sha") or row["sha256"]

        def drop_tmp():
            if meta.get("tmp"):
                _rm(meta["tmp"])
            for ch in res.get("children") or []:
                if ch.get("tmp"):
                    _rm(ch["tmp"])
            res.pop("native", None)
            job["task"]["data"] = None

        if res.get("sha256") is None:
            self.done += 1
            self.c["failed"] += 1
            drop_tmp()
            self._rhistory(iid, note=f"re-analysis failed ({str(res.get('error') or 'could not read')[:200]}) - "
                                     "earlier results kept")
            return
        if expect and res["sha256"] != expect:
            self.done += 1
            self.c["hash_mismatch"] += 1
            drop_tmp()
            self._rhistory(iid, note=f"native SHA-256 {res['sha256'][:16]}... differs from the recorded value - "
                                     "not used, earlier results kept")
            return
        old_meta = _jl(row["meta"], {}) or {}
        n_art0 = db.execute("SELECT COUNT(*) FROM artifacts WHERE item_id=?", (iid,)).fetchone()[0]
        em0 = db.execute("SELECT attachment_count, thread_id FROM emails WHERE item_id=?", (iid,)).fetchone()
        prot = " OR ".join("COALESCE(locator, '') LIKE ?" for _ in PROTECTED_LOCATORS)
        pargs = [p + "%" for p in PROTECTED_LOCATORS]
        db.execute("DELETE FROM keyword_hits WHERE item_id=?", (iid,))
        db.execute("DELETE FROM entity_hits WHERE item_id=?", (iid,))
        db.execute(f"DELETE FROM comms WHERE item_id=? AND (artifact_id IS NULL OR artifact_id IN (SELECT id FROM "
                   f"artifacts WHERE item_id=? AND NOT ({prot})))", (iid, iid, *pargs))
        db.execute("DELETE FROM emails WHERE item_id=?", (iid,))
        an = res.get("an")
        if isinstance(an, dict):
            an["artifacts"] = [a for a in (an.get("artifacts") or [])
                               if not str(a.get("locator") or "").startswith("custom:")]
        self._cur_iid = iid
        try:
            Ingestor.handle(self, job, res)     # writes text, meta, artifacts (matched), entities, e-mail ...
        finally:
            self._cur_iid = None
        new = db.execute("SELECT status, status_detail, meta, text_len FROM items WHERE id=?", (iid,)).fetchone()
        nm = _jl(new["meta"], {}) or {}
        if not isinstance(nm, dict):
            nm = {"_meta": nm}
        if isinstance(old_meta, dict):
            for k, v in old_meta.items():
                if k in KEEP_META and k not in nm:
                    nm[k] = v
        # the tree is not re-expanded: keep container flag and family as recorded at ingest
        db.execute("UPDATE items SET is_container=?, family_id=?, meta=? WHERE id=?",
                   (row["is_container"], row["family_id"], json.dumps(nm, default=str, ensure_ascii=False) if nm
                    else None, iid))
        if em0 is not None:
            db.execute("UPDATE emails SET attachment_count=COALESCE(?, attachment_count), thread_id=? WHERE item_id=?",
                       (em0[0], em0[1], iid))
        n_art1 = db.execute("SELECT COUNT(*) FROM artifacts WHERE item_id=?", (iid,)).fetchone()[0]
        changes = {}
        if (row["status"], row["text_len"]) != (new["status"], new["text_len"]):
            changes.update(status=[row["status"], new["status"]], text_len=[row["text_len"], new["text_len"]])
        if n_art0 != n_art1:
            changes["artifacts"] = [n_art0, n_art1]
        self.c["reanalysed"] += 1
        self._rhistory(iid, changes=changes or None)

    def _write_artifacts_comms(self, iid, arts, comms):
        if iid != self._cur_iid:
            return super()._write_artifacts_comms(iid, arts, comms)
        from .job import flatten
        db = self.db
        prot = " OR ".join("COALESCE(locator, '') LIKE ?" for _ in PROTECTED_LOCATORS)
        pargs = [p + "%" for p in PROTECTED_LOCATORS]
        old = db.execute(f"SELECT id, type, locator, title, ts FROM artifacts WHERE item_id=? AND NOT ({prot}) "
                         f"ORDER BY id", (iid, *pargs)).fetchall()
        pool: dict[tuple, list[int]] = collections.defaultdict(list)
        for r in old:
            pool[(r["type"], r["locator"], r["title"], r["ts"])].append(r["id"])
        ids = []
        for a in arts:
            data = a.get("data") or {}
            key = (a.get("type") or "unknown", a.get("locator"), a.get("title"), a.get("ts"))
            body = json.dumps(data, default=str, ensure_ascii=False)
            if pool.get(key):
                aid = pool[key].pop(0)
                cur = db.execute("UPDATE artifacts SET category=?, data=? WHERE id=? AND (data IS NOT ? OR category "
                                 "IS NOT ?)", (a.get("category") or "Unknown", body, aid, body,
                                               a.get("category") or "Unknown"))
                self.c["art_updated" if cur.rowcount else "art_kept"] += 1
                db.execute("INSERT OR REPLACE INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)",
                           (aid, a.get("title") or "", flatten(data)))
            else:
                cur = db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) "
                                 "VALUES (?,?,?,?,?,?,?)", (iid, key[0], a.get("category") or "Unknown", key[3],
                                                            key[2], body, key[1]))
                aid = cur.lastrowid
                db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)",
                           (aid, a.get("title") or "", flatten(data)))
                self.c["art_added"] += 1
            ids.append(aid)
        left = [i for lst in pool.values() for i in lst]
        if left:
            refd = _referenced_artifacts(db, left)
            for aid in left:
                if aid in refd:
                    r = db.execute("SELECT data FROM artifacts WHERE id=?", (aid,)).fetchone()
                    d = _jl(r[0], {}) if r else {}
                    if not isinstance(d, dict):
                        d = {"_data": d}
                    d["_superseded"] = {"job_id": self.job_id, "at": round(time.time(), 3),
                                        "note": "not produced by the re-analysis; kept because a finding or tag refers to it"}
                    db.execute("UPDATE artifacts SET data=? WHERE id=?", (json.dumps(d, default=str), aid))
                    self.c["art_superseded"] += 1
                else:
                    db.execute("DELETE FROM fts_artifacts WHERE rowid=?", (aid,))
                    db.execute("DELETE FROM artifacts WHERE id=?", (aid,))
                    self.c["art_removed"] += 1
        rows = []
        for c in comms:
            ai = c.get("artifact_index")
            aid = ids[ai] if isinstance(ai, int) and 0 <= ai < len(ids) else None
            if not c.get("sender") or not c.get("recipient"):
                continue
            rows.append((iid, aid, c.get("channel") or "email", c["sender"], c["recipient"], c.get("ts")))
        if rows:
            db.executemany("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (?,?,?,?,?,?)",
                           rows)

    def _export_custom_bundle(self):
        """Custom artifacts are re-run by their own job / the 'custom' parser, never inside a re-analysis."""
        os.environ.pop("ANALYSER_CUSTOM_ARTIFACTS", None)
        return None

    def _add_children(self, cid, meta, task, children, child_ctx):
        for ch in children:     # containers are not re-expanded (their members are items of their own)
            if ch.get("tmp"):
                _rm(ch["tmp"])
            ch["data"] = None


def _referenced_artifacts(db, ids: list[int]) -> set[int]:
    out: set[int] = set()
    q = ",".join("?" * len(ids))
    for sql in (f"SELECT artifact_id FROM findings WHERE artifact_id IN ({q})",
                f"SELECT artifact_id FROM finding_links WHERE artifact_id IN ({q})",
                f"SELECT gps_artifact_id FROM takeout_links WHERE gps_artifact_id IN ({q})",
                f"SELECT artifact_id FROM artifact_tags WHERE artifact_id IN ({q})"):   # examiner-tagged records
        try:
            out.update(r[0] for r in db.execute(sql, ids))
        except sqlite3.OperationalError:
            pass
    return out


def rescan_keywords(db, ids) -> int:
    """Replace keyword hits of these items (same text as the ingest / keyword-list job)."""
    ids = sorted(set(ids))
    kws = [dict(id=r[0], term=r[1], is_regex=bool(r[2]), case_sensitive=bool(r[3]))
           for r in db.execute("SELECT id, term, is_regex, case_sensitive FROM keywords")]
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        db.execute(f"DELETE FROM keyword_hits WHERE item_id IN ({','.join('?' * len(part))})", part)
    if not kws or not ids:
        return 0
    from analyser.extract.keywords import Matcher
    m = Matcher(kws)
    n = 0
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        batch = []
        for rid, name, content in db.execute(
                f"SELECT rowid, name, content FROM fts_items WHERE rowid IN ({','.join('?' * len(part))})", part):
            for kid, count, snip in m.scan((name or "") + "\n" + (content or "")):
                batch.append((kid, rid, count, snip))
        if batch:
            db.executemany("INSERT OR REPLACE INTO keyword_hits(keyword_id, item_id, count, snippet) VALUES (?,?,?,?)",
                           batch)
            n += len(batch)
    return n


# ======================================================================
# re-run newer parsers
# ======================================================================
class ReparseRunner:
    """One job (kind 'ingest', params.reparse) re-running the requested parsers on stored natives."""

    def __init__(self, case, job_id: int):
        self.case = case
        self.db = case.db
        self.job_id = job_id
        row = self.db.execute("SELECT params FROM jobs WHERE id=?", (job_id,)).fetchone()
        self.params = _jl(row[0], {}) if row else {}
        self.rp = self.params.get("reparse") or {}
        self.parsers = [p for p in PARSERS if p in (self.rp.get("parsers") or [])]
        self.ev_scope = self.rp.get("evidence_id")
        self.actor = self.params.get("actor")
        self.sub: ReprocessIngestor | None = None
        self.log: list = []

    def note(self, msg: str, level: str = "info"):
        self.log.append({"t": round(time.time(), 2), "level": level, "msg": msg})
        log(msg)

    def _cancelled(self) -> bool:
        r = self.db.execute("SELECT status FROM jobs WHERE id=?", (self.job_id,)).fetchone()
        return bool(r and r[0] == "cancelled")

    def _phase(self, phase: str, message: str, done: int = 0, total: int = 0):
        self.case.job_update(self.job_id, phase=phase, message=message, done=done, total=total,
                             result={"live": True, "phase": phase, "log": self.log[-50:]})

    def run(self):
        db = self.db
        if self._cancelled():
            self.case.job_update(self.job_id, finished_at=time.time(), message="Cancelled by user")
            return
        t0 = time.monotonic()
        self.case.job_update(self.job_id, commit=False, status="running", pid=os.getpid(), started_at=time.time(),
                             message=None, finished_at=None)
        self.case.audit("process.reparse.start", actor=self.actor, target=None,
                        detail={"job_id": self.job_id, "parsers": self.parsers, "evidence_id": self.ev_scope})
        db.commit()
        results: dict = {}
        try:
            content = [p for p in self.parsers if p in CONTENT_PARSERS]
            touched: set[int] = set()
            if content:
                evs = [self.ev_scope] if self.ev_scope is not None else [
                    r[0] for r in db.execute("SELECT id FROM evidence WHERE status IN ('done', 'failed') ORDER BY id")]
                for ev in evs:
                    self.note(f"re-running {', '.join(content)} on evidence #{ev}")
                    sub = ReprocessIngestor(self.case, self.job_id, params={
                        "evidence_id": ev, "actor": self.actor, "reprocess": {"scope": "parsers", "parsers": content}})
                    self.sub = sub
                    sub.log_tail.extend(self.log[-20:])
                    try:
                        results[f"ev{ev}"] = sub.execute(finalise_case=False)
                    finally:
                        sub.cleanup()
                        self.sub = None
                    self.log = list(sub.log_tail)
                    touched |= sub.touched
                self._phase("finalise", "updating keyword hits and links")
                results["keyword_hits"] = rescan_keywords(db, touched)
                try:
                    from .finalise import near_dups
                    results["near_dup_items"] = near_dups(db)
                except Exception:  # noqa: BLE001
                    pass
                db.commit()
                for p in content:
                    self._hook(p, results)
            for p in self.parsers:
                if p in CASE_PARSERS:
                    if self._cancelled():
                        raise Cancelled()
                    self._phase("parsers", f"running {PARSERS[p]['title']}")
                    self._case_parser(p, results)
            ok = [p for p in self.parsers if not (isinstance(results.get(p), dict) and results[p].get("error"))]
            state = None
            if self.ev_scope is None:
                applied = _jl(_ci(db, "parsers_applied"), {}) or {}
                for p in ok:
                    applied[p] = PARSERS_VERSION
                self.case.set_info("parsers_applied", json.dumps(applied, sort_keys=True))
                db.commit()
                state = parsers_status(db)
                if state["up_to_date"]:
                    self.case.set_info("parsers_version", str(PARSERS_VERSION))
                    db.commit()
                    state = parsers_status(db)
            secs = round(time.monotonic() - t0, 2)
            failed = [p for p in self.parsers if p not in ok]
            audit = {"job_id": self.job_id, "parsers": self.parsers, "evidence_id": self.ev_scope, "seconds": secs,
                     "failed": failed, "results": results,
                     "parsers_version": state["case_version"] if state else None}
            self.case.audit("process.reparse", actor=self.actor, target=None, detail=json.loads(
                json.dumps(audit, default=str)))
            msg = (f"Re-ran {len(ok)} parser(s) ({', '.join(PARSERS[p]['title'] for p in ok)})"
                   + (f"; {len(failed)} failed" if failed else "") + f" in {secs:.1f}s")
            self.note(msg)
            res = {"reparse": results, "parsers": self.parsers, "failed": failed, "seconds": secs,
                   "parsers_status": state, "live": False, "log": self.log[-50:]}
            cur = db.execute("UPDATE jobs SET status='done', phase='done', finished_at=?, message=?, result=? "
                             "WHERE id=? AND status='running'", (time.time(), msg, json.dumps(res, default=str),
                                                                 self.job_id))
            if cur.rowcount == 0:
                raise Cancelled()
            db.commit()
        except Cancelled:
            if self.sub is not None:
                self.sub._shutdown_pool(kill=True)
            db.rollback()
            self.case.job_update(self.job_id, commit=False, finished_at=time.time(),
                                 message="Cancelled by user (items already re-analysed are kept)")
            self.case.audit("process.reparse.cancelled", actor=self.actor, target=None, detail={"job_id": self.job_id})
            db.commit()
        except BaseException as e:
            if self.sub is not None:
                self.sub._shutdown_pool(kill=True)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            tb = traceback.format_exc()
            self.case.job_update(self.job_id, commit=False, status="failed", finished_at=time.time(),
                                 message=f"Re-running parsers failed: {type(e).__name__}: {e}"[:2000],
                                 result={"error": f"{type(e).__name__}: {e}", "traceback": tb[-4000:], "live": False,
                                         "log": self.log[-50:]})
            self.case.audit("process.reparse.failed", actor=self.actor, target=None,
                            detail={"job_id": self.job_id, "error": f"{type(e).__name__}: {e}"})
            db.commit()
            if not isinstance(e, Exception):
                raise

    def _hook(self, p: str, results: dict):
        mod = {"takeout": "takeout", "windows": "windows_artifacts"}.get(p)
        if not mod:
            return
        try:
            import importlib
            m = importlib.import_module(f"analyser.features.{mod}")
            r = m.on_ingest_finalise(self.case, self.actor)
            self.db.commit()
            if r:
                results[f"{p}_links"] = r
        except Exception as e:  # noqa: BLE001
            self.db.rollback()
            results[f"{p}_links"] = {"error": f"{type(e).__name__}: {e}"}

    def _case_parser(self, p: str, results: dict):
        db = self.db
        try:
            if p == "custom":
                from analyser.features import custom_artifacts as ca
                defs = ca.active_definitions(db)
                db.commit()
                if defs:
                    r = ca.run_definitions(self.case, [ca.key_of(d) for d in defs], self.actor, "reparse")
                    results[p] = {"definitions": len(defs), "artifacts": r.get("artifacts"),
                                  "items_matched": r.get("items_matched")}
                else:
                    results[p] = {"definitions": 0}
            elif p == "pii":
                from analyser.features.pii import rescan
                r = rescan(db)
                results[p] = {"items": r.get("items"), "items_with_text": r.get("items_with_text")}
            elif p == "pictures":
                from analyser.features.pictures import index_case
                results[p] = index_case(self.case, reindex=False)
            elif p == "fuzzy":
                from analyser.features.fuzzy import build_index
                results[p] = build_index(db)
            db.commit()
            self.note(f"{PARSERS[p]['title']}: done")
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001 - one parser failing does not stop the others
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            results[p] = {"error": f"{type(e).__name__}: {e}"}
            self.note(f"{PARSERS[p]['title']} failed: {type(e).__name__}: {e}", "error")

    def cleanup(self):
        if self.sub is not None:
            self.sub.cleanup()
