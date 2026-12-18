"""In-process background jobs: keyword rescan, store verification, export.

Each job runs in a daemon thread with its own read-write connection, updates the jobs row
(progress, status) and polls it for 'cancelled'.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
import traceback
import zipfile

from fastapi import HTTPException

from analyser.core.cas import INCOMPRESSIBLE_EXT
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case

from . import content as content_mod
from .report import build_report
from .util import iso, qmarks

BATCH = 400


class Cancelled(Exception):
    pass


def _cancelled(case: Case, job_id: int) -> bool:
    r = case.db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    return bool(r and r[0] == "cancelled")


def _start(case: Case, job_id: int, phase: str):
    case.job_update(job_id, status="running", phase=phase, started_at=time.time(), pid=os.getpid())


def _fail(case_path: str, job_id: int, exc: BaseException):
    try:
        c = Case(case_path)
        if isinstance(exc, Cancelled):
            c.job_update(job_id, phase="cancelled", message="Cancelled by user", finished_at=time.time())
        else:
            c.job_update(job_id, status="failed", message=f"{type(exc).__name__}: {exc}"[:2000],
                         finished_at=time.time())
        c.close()
    except Exception:
        traceback.print_exc()


# ------------------------------------------------------------- keyword terms
def parse_terms(text: str) -> list[dict]:
    """One term per line. '/regex/' = regex; 'case:' prefix = case-sensitive; surrounding quotes stripped;
    blank lines and '#' comments ignored; duplicates removed."""
    out, seen = [], set()
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        cs = False
        if s.lower().startswith("case:"):
            cs = True
            s = s[5:].strip()
        is_re = False
        if len(s) >= 3 and s.startswith("/") and s.endswith("/"):
            is_re = True
            s = s[1:-1]
            try:
                re.compile(s)
            except re.error as e:
                raise HTTPException(400, f"Invalid regular expression /{s}/: {e}")
        elif len(s) >= 2 and s.startswith('"') and s.endswith('"'):
            s = s[1:-1].strip()
        if not s:
            continue
        key = (s if cs or is_re else s.lower(), is_re, cs)
        if key in seen:
            continue
        seen.add(key)
        out.append({"term": s, "is_regex": is_re, "case_sensitive": cs})
    return out


class _FallbackMatcher:
    """Used only if analyser.extract.keywords is unavailable."""

    def __init__(self, keywords: list[dict]):
        self.rx = []
        for k in keywords:
            pat = k["term"] if k.get("is_regex") else re.escape(k["term"])
            try:
                self.rx.append((k["id"], re.compile(pat, 0 if k.get("case_sensitive") else re.I)))
            except re.error:
                pass

    def scan(self, text: str):
        res = []
        for kid, rx in self.rx:
            first, n = None, 0
            for m in rx.finditer(text):
                if m.end() == m.start():
                    continue
                if first is None:
                    first = m
                n += 1
                if n >= 100000:
                    break
            if n:
                a = max(0, first.start() - 70)
                res.append((kid, n, re.sub(r"\s+", " ", text[a:first.end() + 70]).strip()))
        return res


def make_matcher(keywords: list[dict]):
    try:
        from analyser.extract.keywords import Matcher
        return Matcher(keywords)
    except ImportError:
        return _FallbackMatcher(keywords)


def run_keywords(case_path: str, job_id: int, list_id: int):
    case = Case(case_path)
    try:
        _start(case, job_id, "scan")
        kws = [{"id": r[0], "term": r[1], "is_regex": bool(r[2]), "case_sensitive": bool(r[3])}
               for r in case.db.execute("SELECT id, term, is_regex, case_sensitive FROM keywords WHERE list_id=?",
                                        (list_id,))]
        ids = [k["id"] for k in kws]
        if ids:
            case.db.execute(f"DELETE FROM keyword_hits WHERE keyword_id IN ({qmarks(len(ids))})", ids)
        case.db.commit()
        total = case.db.execute("SELECT COUNT(*) FROM fts_items").fetchone()[0] if kws else 0
        case.job_update(job_id, total=total, done=0, message=f"Scanning {total} items for {len(kws)} terms")
        n_items, n_hits = set(), 0
        if kws:
            matcher = make_matcher(kws)
            last, done = -1, 0
            while True:
                rows = case.db.execute(
                    "SELECT rowid, name, content FROM fts_items WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last, BATCH)).fetchall()
                if not rows:
                    break
                if _cancelled(case, job_id):
                    raise Cancelled()
                out = []
                for rowid, name, text in rows:
                    t = (name or "") + "\n" + (text or "")
                    for kid, cnt, snip in matcher.scan(t):
                        out.append((kid, rowid, cnt, snip))
                        n_items.add(rowid)
                        n_hits += cnt
                if out:
                    case.db.executemany(
                        "INSERT OR REPLACE INTO keyword_hits(keyword_id, item_id, count, snippet) VALUES (?,?,?,?)",
                        out)
                last = rows[-1][0]
                done += len(rows)
                case.job_update(job_id, commit=False, done=done)
                case.db.commit()
        case.db.execute("UPDATE keyword_lists SET last_run=? WHERE id=?", (time.time(), list_id))
        result = {"list_id": list_id, "terms": len(kws), "items": len(n_items), "hits": n_hits}
        case.job_update(job_id, status="done", phase="done", result=result, finished_at=time.time(),
                        message=f"{len(n_items)} items hit")
        case.audit("keywords.run", target=str(list_id), detail=result)
        case.db.commit()
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:
            pass
        _fail(case_path, job_id, exc)
    finally:
        case.close()


# -------------------------------------------------------------------- verify
def run_verify(case_path: str, job_id: int, actor: str | None = None):
    case = Case(case_path)
    try:
        _start(case, job_id, "verify")
        shas = [r[0] for r in case.db.execute("SELECT sha256 FROM blobs ORDER BY pack_no, offset")]
        case.job_update(job_id, total=len(shas), done=0)
        ok, failed = 0, []
        for i, sha in enumerate(shas, 1):
            try:
                good = case.cas.verify(sha)
            except Exception:
                good = False
            if good:
                ok += 1
            else:
                failed.append(sha)
            if i % 50 == 0 or i == len(shas):
                if _cancelled(case, job_id):
                    raise Cancelled()
                case.job_update(job_id, done=i)
        result = {"checked": len(shas), "ok": ok, "failed": failed}
        case.job_update(job_id, status="done", phase="done", result=result, finished_at=time.time(),
                        message="All blobs verified" if not failed else f"{len(failed)} blobs FAILED verification")
        case.audit("verify", actor=actor, detail={"checked": len(shas), "ok": ok, "failed": len(failed)})
        case.db.commit()
    except BaseException as exc:  # noqa: BLE001
        _fail(case_path, job_id, exc)
    finally:
        case.close()


# -------------------------------------------------------------------- export
class _HashingWriter:
    def __init__(self, f):
        self.f = f
        self.h = hashlib.sha256()
        self.n = 0

    def write(self, b: bytes):
        self.h.update(b)
        self.n += len(b)
        self.f.write(b)


def run_export(case_path: str, job_id: int, item_ids: list[int], include_natives: bool, actor: str | None = None):
    case = Case(case_path)
    con = case.db
    out_path = None
    try:
        _start(case, job_id, "export")
        os.makedirs(os.path.join(case_path, "exports"), exist_ok=True)
        name = f"export-{job_id:04d}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.zip"
        out_path = os.path.join(case_path, "exports", name)
        case.job_update(job_id, total=len(item_ids), done=0, message=f"Exporting {len(item_ids)} items")
        cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
        manifest_files: dict[str, dict] = {}
        native_bytes = 0
        rows_out = []
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for i in range(0, len(item_ids), 500):
                part = item_ids[i:i + 500]
                if _cancelled(case, job_id):
                    raise Cancelled()
                rows = {r["id"]: r for r in con.execute(
                    f"SELECT * FROM items WHERE id IN ({qmarks(len(part))})", part)}
                tags: dict[int, list] = {}
                for r in con.execute(f"SELECT it.item_id, t.name FROM item_tags it JOIN tags t ON t.id=it.tag_id "
                                     f"WHERE it.item_id IN ({qmarks(len(part))})", part):
                    tags.setdefault(r[0], []).append(r[1])
                for iid in part:
                    r = rows.get(iid)
                    if r is None:
                        continue
                    arc = ""
                    if include_natives and not r["is_dir"]:
                        src = content_mod.locate(case, r)
                        if src is not None:
                            arc = f"natives/{iid}_{content_mod.safe_filename(r['name'])}"
                            ctype = zipfile.ZIP_STORED if (r["ext"] or "").lower() in INCOMPRESSIBLE_EXT \
                                else zipfile.ZIP_DEFLATED
                            zi = zipfile.ZipInfo(arc, date_time=time.gmtime(r["mtime"] or time.time())[:6]
                                                 if (r["mtime"] or 0) >= 315532800 else (1980, 1, 1, 0, 0, 0))
                            zi.compress_type = ctype
                            with zf.open(zi, "w", force_zip64=True) as dst:
                                hw = _HashingWriter(dst)
                                for b in content_mod.iter_range(case_path, src, 0, src[2]):
                                    hw.write(b)
                            manifest_files[arc] = {"sha256": hw.h.hexdigest(), "size": hw.n, "item_id": iid,
                                                   "item_sha256": r["sha256"]}
                            native_bytes += hw.n
                    rows_out.append([iid, r["vpath"], r["name"], r["category"], r["size"], iso(r["mtime"]),
                                     iso(r["ctime"]), iso(r["doc_time"]), r["md5"], r["sha256"],
                                     cust.get(r["custodian_id"], ""), "; ".join(tags.get(iid, [])), arc])
                case.job_update(job_id, done=min(i + 500, len(item_ids)))

            def add_text(arcname: str, data: bytes):
                zf.writestr(arcname, data)
                manifest_files[arcname] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}

            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["id", "vpath", "name", "category", "size", "mtime", "ctime", "doc_time", "md5", "sha256",
                        "custodian", "tags", "native_path"])
            w.writerows(rows_out)
            add_text("items.csv", ("\ufeff" + buf.getvalue()).encode("utf-8"))
            add_text("report.html", build_report(con, title="Export report", item_ids=item_ids,
                                                 actor=actor).encode("utf-8"))
            info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
            manifest = {"tool": TOOL_NAME, "tool_version": TOOL_VERSION, "case": info.get("name"),
                        "job_id": job_id, "created_at": iso(time.time()), "exported_by": actor,
                        "item_count": len(rows_out), "files": manifest_files}
            try:   # audit-log chain head at export time (analyser/core/audit_chain.py)
                from analyser.core.audit_chain import anchor as _chain_anchor
                manifest["audit_chain"] = _chain_anchor(con)
            except Exception:  # noqa: BLE001
                pass
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        size = os.path.getsize(out_path)
        result = {"file": name, "count": len(rows_out), "bytes": size, "native_bytes": native_bytes}
        case.job_update(job_id, status="done", phase="done", result=result, finished_at=time.time(),
                        message=f"Exported {len(rows_out)} items")
        case.audit("export", actor=actor, target=name, detail={"count": len(rows_out), "bytes": size,
                                                              "sha256": _file_sha(out_path)})
        case.db.commit()
    except BaseException as exc:  # noqa: BLE001
        if out_path and os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass
        _fail(case_path, job_id, exc)
    finally:
        case.close()


def _file_sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()
