"""File carving as part of disk-image processing (profile ``full_carve``) or as an on-demand job.

Hooks used by analyser/ingest/image_ingest.py (small additive calls):
  carve_scan(ing, img, pairs)   end of ImageIngestor.scan(): carve every included volume's unallocated space and
                                create items ``ev{N}:/{volume}/[Carved]/carved_<offset>.<ext>`` (fs_meta row with a
                                'carved' locator: the processing phase then streams them like any image item)
  carve_only_scan(ing)          on-demand carve job (jobs.params.carve) of an image already walked: no re-walk
  after_handle(ing, job, res)   after an item was processed: carve metadata back into items.meta (the extractor
                                rewrites meta) and SQLite deleted-record recovery (carved + live databases)
  open_carved_locator(loc)      image_ingest.open_locator() dispatch for locator kind 'carved'
  create_carve_job(...)         POST /cases/{c}/evidence/{id}/carve (analyser/features/carving.py)

Rules: carved files never get an original name or path; invalid carves are dropped unless the option
``keep_invalid`` is set; carved files byte-identical (sha256) to an allocated file of the same evidence are not added
(counted as deduplicated); the image is only read.
"""
from __future__ import annotations

import hashlib
import json
import time

CARVE_DIR = "[Carved]"
CARVE_PARAM = "carve"
RECOVERED_TYPE = "sqlite.recovered_record"
SQLITE_MIME = "application/vnd.sqlite3"
SQLITE_RECOVER_MAX = 256 * 1024 * 1024
WORKERS_MIN_BYTES = 64 * 1024 * 1024


def wanted(ing) -> bool:
    return getattr(ing, "profile", None) == "full_carve" or bool((getattr(ing, "params", None) or {}).get(CARVE_PARAM))


def carve_options(ing) -> dict:
    o: dict = {}
    o.update((ing.opts or {}).get("carve_options") or {})
    o.update((ing.params or {}).get("carve_options") or {})
    return o


def _notes(db, ev_id) -> dict:
    r = db.execute("SELECT notes FROM evidence_image WHERE evidence_id=?", (ev_id,)).fetchone()
    try:
        n = json.loads(r[0]) if r and r[0] else {}
    except (TypeError, ValueError):
        n = {}
    return n if isinstance(n, dict) else {}


def _save_notes(db, ev_id, notes: dict) -> None:
    db.execute("UPDATE evidence_image SET notes=? WHERE evidence_id=?", (json.dumps(notes, default=str), ev_id))


# ======================================================================
# locators
# ======================================================================
def open_carved_locator(loc: dict):
    """Read-only stream over a carved file (any process)."""
    from . import image_ingest as ii
    eng = ii.engine()
    if getattr(eng, "__name__", "") == "analyser.image":
        from analyser.image.carve import open_carved
        return open_carved(loc)
    import io                     # another engine implementation (tests): read through its volume
    img = eng.open_image(loc["image"])
    try:
        vol = next(v for v in img.volumes(include_vss=str(loc["volume"]).startswith("vss")) if v.id == loc["volume"])
        return io.BytesIO(vol.read(int(loc["offset"]), int(loc["length"])))
    finally:
        ii._close(img)


# ======================================================================
# scan hooks
# ======================================================================
def carve_scan(ing, img, pairs) -> dict | None:
    """pairs: [(volume, info)] of the included volumes (info has 'item_id', 'display', 'id')."""
    from . import image_ingest as ii
    from .job import Cancelled
    db = ing.db
    notes = _notes(db, ing.ev_id)
    prev = notes.get("carve") or {}
    if prev.get("status") == "complete" and prev.get("job_id") == ing.job_id:
        ing.note(f"ev{ing.ev_id}: carving already complete in this job (resume) - not repeated", echo=False)
        return prev
    try:
        from analyser.image.carve import carve_ranges, carved_locator, volume_ranges
    except ImportError as e:  # pragma: no cover
        ing.note(f"ev{ing.ev_id}: carving unavailable: {e}", "warn")
        return None
    opts = carve_options(ing)
    real_engine = getattr(ii.engine(), "__name__", "") == "analyser.image"
    t0 = time.time()
    summary = {"status": "running", "job_id": ing.job_id, "started_at": t0, "options": opts, "volumes": [],
               "found": 0, "added": 0, "partial": 0, "deduplicated": 0, "invalid_dropped": 0, "bytes_scanned": 0,
               "by_type": {}, "dedup_examples": []}
    notes["carve"] = summary
    _save_notes(db, ing.ev_id, notes)
    db.commit()
    alloc = _AllocatedIndex(ing)
    last = [0.0, 0.0]

    def cancel() -> bool:
        now = time.monotonic()
        if now - last[1] >= 1.0:
            last[1] = now
            ing.check_cancel()            # raises Cancelled
        return False

    for vol, info in pairs:
        vid = str(info.get("id") or getattr(vol, "id", ""))
        label = info.get("display") or vid
        vitem = info.get("item_id")
        vs = {"id": vid, "label": label, "source": None, "ranges": 0, "bytes": 0, "found": 0, "added": 0}
        summary["volumes"].append(vs)
        if not vitem or not callable(getattr(vol, "read", None)):
            vs["source"] = "skipped (volume not readable)"
            continue
        r = db.execute("SELECT status FROM items WHERE id=?", (vitem,)).fetchone()
        if r and r[0] == "encrypted":
            vs["source"] = "skipped (encrypted volume is locked)"
            continue
        try:
            ranges, src = volume_ranges(vol)
        except Exception as e:  # noqa: BLE001
            vs["source"] = f"error: {type(e).__name__}: {e}"
            continue
        vs["source"], vs["ranges"] = src, len(ranges)
        vs["bytes"] = total = sum(n for _, n in ranges)
        if not ranges:
            continue
        spec = None
        workers = int(ing.opts.get("workers") or 0)
        if real_engine and workers > 0 and total >= WORKERS_MIN_BYTES:
            spec = {"image": ing.image_path, "volume": vid, "passwords": list(ing.opts.get("passwords") or []),
                    "bitlocker_keys": list(ing.opts.get("bitlocker_keys") or [])}

        def progress(done, tot, _label=label):
            now = time.monotonic()
            if now - last[0] >= 2.0:
                last[0] = now
                pct = 100.0 * done / tot if tot else 100.0
                ing.progress(force=True, message=f"carving {_label}: {pct:.0f}% of {tot // (1 << 20)} MiB "
                                                 f"unallocated")
                ing.commit()
        ing.note(f"ev{ing.ev_id} carving {label}: {len(ranges)} ranges, {total} bytes ({src})")
        try:
            rep = carve_ranges(vol.read, int(getattr(vol, "size", 0) or 0), ranges, opts, progress=progress,
                               cancel=cancel, worker_spec=spec, workers=workers if spec else 0)
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "OperationCancelled":
                raise Cancelled() from e
            vs["source"] += f"; carving failed: {type(e).__name__}: {e}"
            ing.item_warning("error", f"ev{ing.ev_id}:/{label}", f"carving failed: {type(e).__name__}: {e}")
            continue
        st = rep["stats"]
        summary["bytes_scanned"] += st["bytes_scanned"]
        summary["invalid_dropped"] += st["invalid_dropped"]
        vs["found"] = len(rep["files"])
        summary["found"] += len(rep["files"])
        base = ing._dir_vpath.get(vitem) or db.execute("SELECT vpath FROM items WHERE id=?", (vitem,)).fetchone()[0]
        folder = None
        for f in rep["files"]:
            t = summary["by_type"].setdefault(f["type"], {"valid": 0, "partial": 0, "invalid": 0, "deduplicated": 0})
            dup = alloc.match(f)
            if dup:
                t["deduplicated"] += 1
                summary["deduplicated"] += 1
                if len(summary["dedup_examples"]) < 50:
                    summary["dedup_examples"].append({"volume": vid, "offset": f["offset"], "length": f["length"],
                                                      "sha256": f["sha256"], "same_as": dup})
                continue
            t[f["validation"]] += 1
            if folder is None:
                folder = ing._folder(vitem, f"{base}/{CARVE_DIR}", CARVE_DIR)
                ing._dir_vpath[folder] = f"{base}/{CARVE_DIR}"
            if _add_item(ing, folder, f"{base}/{CARVE_DIR}", vid, info, vol, f, carved_locator):
                vs["added"] += 1
                summary["added"] += 1
                if f["validation"] == "partial":
                    summary["partial"] += 1
        ing.commit(force=True)
    summary["status"] = "complete"
    summary["finished_at"] = time.time()
    summary["seconds"] = round(summary["finished_at"] - t0, 2)
    notes = _notes(db, ing.ev_id)
    notes["carve"] = summary
    notes.pop("carving", None)
    _save_notes(db, ing.ev_id, notes)
    ing.case.audit("image.carve", actor=ing.actor, target=f"ev{ing.ev_id}",
                   detail={k: v for k, v in summary.items() if k != "dedup_examples"})
    ing.note(f"ev{ing.ev_id} carving: {summary['found']} found, {summary['added']} added "
             f"({summary['partial']} partial), {summary['deduplicated']} identical to allocated files, "
             f"{summary['invalid_dropped']} invalid dropped")
    db.commit()
    return summary


def _add_item(ing, folder: int, folder_vp: str, vid: str, info: dict, vol, f: dict, carved_locator) -> bool:
    db = ing.db
    name = f"carved_{f['offset']}.{f['ext']}"
    vpath = f"{folder_vp}/{name}"
    if db.execute("SELECT 1 FROM items WHERE vpath=?", (vpath,)).fetchone():
        return False                          # resume / repeated carve job: already there
    loc = carved_locator(ing.image_path, vid, f)
    media_off = None
    voff = getattr(vol, "offset", None)
    if isinstance(voff, int) and not getattr(vol, "encrypted", None):
        media_off = voff + f["offset"]
    loc["media_offset"] = media_off
    meta = carved_meta(loc, media_off)
    iid = ing.insert_item(folder, vpath, name, size=f["length"], mime=f.get("mime"))
    db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps({"carved": meta}), iid))
    note = (f"carved from unallocated space at volume offset {f['offset']}"
            + (f" (media offset {media_off})" if media_off is not None else "")
            + f", {f['length']} bytes, {f['type']} {f['validation']}; original name and path unknown")
    db.execute(
        "INSERT OR REPLACE INTO fs_meta(item_id, volume_id, fs_type, allocated, deleted, stream, fs_path, locator, "
        "note) VALUES (?,?,?,?,?,?,?,?,?)",
        (iid, vid, info.get("fs_type") or getattr(vol, "fs_type", None), 0, 0, None, None, json.dumps(loc), note))
    ing.counts["files"] = ing.counts.get("files", 0) + 1
    ing.counts["carved"] = ing.counts.get("carved", 0) + 1
    ing.bytes_real += int(f["length"])
    return True


def carved_meta(loc: dict, media_off=None) -> dict:
    c = loc.get("carve") or {}
    return {"source_offset": loc["offset"], "media_offset": media_off, "length": loc["length"],
            "volume": loc["volume"], "type": c.get("type"), "method": c.get("method"),
            "validation": c.get("validation"), "status": "partial" if c.get("validation") == "partial" else "ok",
            "detail": c.get("detail"), "sha256_at_carve": c.get("sha256"),
            "name_note": "carved data: the original file name and path are unknown"}


class _AllocatedIndex:
    """sha256 dedupe against allocated (file-system) items of the same evidence: known hashes, else hash only
    candidates with the same size (through their locators)."""

    def __init__(self, ing):
        self.ing = ing
        self.cache: dict[int, str | None] = {}

    def match(self, f: dict) -> str | None:
        db = self.ing.db
        rows = db.execute(
            "SELECT i.id, i.vpath, i.sha256, fm.locator FROM items i JOIN fs_meta fm ON fm.item_id=i.id "
            "WHERE i.evidence_id=? AND i.is_dir=0 AND i.archive_depth=0 AND i.size=? AND fm.deleted=0 "
            "AND COALESCE(fm.allocated, 1)=1 AND fm.locator IS NOT NULL AND fm.locator NOT LIKE '%\"kind\": \"carved\"%'",
            (self.ing.ev_id, f["length"])).fetchall()
        for iid, vpath, sha, loc in rows:
            if sha is None:
                if iid not in self.cache:
                    self.cache[iid] = self._hash(loc)
                sha = self.cache[iid]
            if sha == f["sha256"]:
                return vpath
        return None

    def _hash(self, loc_json: str) -> str | None:
        from . import image_ingest as ii
        try:
            loc = json.loads(loc_json)
            ii.register_keys(loc.get("image"), self.ing.opts)
            h = hashlib.sha256()
            with ii.open_locator(loc) as fh:
                for b in iter(lambda: fh.read(1 << 20), b""):
                    h.update(b)
            return h.hexdigest()
        except Exception:  # noqa: BLE001 - unreadable allocated file: no dedupe against it
            return None


def carve_only_scan(ing) -> None:
    """On-demand carve job: the file systems were walked before (scan_complete) - carve, and recover deleted
    SQLite records of live databases, without re-walking."""
    from . import image_ingest as ii
    db = ing.db
    infos = json.loads(db.execute("SELECT volumes FROM evidence_image WHERE evidence_id=?",
                                  (ing.ev_id,)).fetchone()[0] or "[]") or []
    img = ii.open_image(ing.image_path, ing.opts)
    try:
        want_vss = any(str(i.get("id", "")).startswith("vss") and i.get("included") for i in infos)
        vols = {str(v.id): v for v in ii._volumes(img, want_vss)}
        pairs = [(vols[str(i["id"])], i) for i in infos if i.get("included") and i.get("item_id")
                 and str(i.get("id")) in vols]
        for _, i in pairs:
            ing._dir_vpath[i["item_id"]] = db.execute("SELECT vpath FROM items WHERE id=?",
                                                      (i["item_id"],)).fetchone()[0]
        carve_scan(ing, img, pairs)
    finally:
        ii._close(img)
    if carve_options(ing).get("sqlite_live", True):
        rows = db.execute("SELECT i.id, fm.locator, i.size FROM items i JOIN fs_meta fm ON fm.item_id=i.id "
                          "WHERE i.evidence_id=? AND i.mime=? AND fm.locator IS NOT NULL AND i.sha256 IS NOT NULL",
                          (ing.ev_id, SQLITE_MIME)).fetchall()
        n = 0
        for iid, loc, size in rows:
            if size and size <= SQLITE_RECOVER_MAX:
                n += recover_item_sqlite(ing, iid, json.loads(loc))
                ing.commit()
        if rows:
            ing.note(f"ev{ing.ev_id}: {n} deleted SQLite records recovered from {len(rows)} live databases")
    ing.commit(force=True)


# ======================================================================
# after processing
# ======================================================================
def after_handle(ing, job: dict, res: dict) -> None:
    task = job.get("task") or {}
    loc = task.get("locator") or {}
    iid = task.get("item_id")
    if iid is None or res.get("sha256") is None:
        return
    db = ing.db
    if loc.get("kind") == "carved":
        r = db.execute("SELECT meta, status, status_detail FROM items WHERE id=?", (iid,)).fetchone()
        try:
            m = json.loads(r[0]) if r and r[0] else {}
        except (TypeError, ValueError):
            m = {}
        if not isinstance(m, dict):
            m = {}
        prev = m.get("carved") or {}
        cm = carved_meta(loc, loc.get("media_offset", prev.get("media_offset")))
        m["carved"] = cm
        detail = r[2] if r else None
        if cm["status"] == "partial" and not detail:
            detail = f"partially recovered by carving: {cm.get('detail') or ''}"[:1000]
        db.execute("UPDATE items SET meta=?, status_detail=? WHERE id=?", (json.dumps(m, default=str), detail, iid))
    mime = ((res.get("ti") or {}).get("mime") or "")
    if wanted(ing) and mime == SQLITE_MIME and (res.get("size") or 0) <= SQLITE_RECOVER_MAX:
        recover_item_sqlite(ing, iid, loc)


def recover_item_sqlite(ing, iid: int, loc: dict) -> int:
    """Recover deleted records of an SQLite database item into artifacts (type sqlite.recovered_record)."""
    from . import image_ingest as ii
    from analyser.image.carve.sqlite_recover import recover_records
    db = ing.db
    try:
        ii.register_keys(loc.get("image"), ing.opts)
        with ii.open_locator(loc) as fh:
            data = fh.read()
        rep = recover_records(data)
    except Exception as e:  # noqa: BLE001 - best effort
        ing.note(f"SQLite record recovery failed for item {iid}: {type(e).__name__}: {e}", "warn", echo=False)
        return 0
    for (aid,) in db.execute("SELECT id FROM artifacts WHERE item_id=? AND type=?", (iid, RECOVERED_TYPE)).fetchall():
        db.execute("DELETE FROM fts_artifacts WHERE rowid=?", (aid,))
        db.execute("DELETE FROM artifacts WHERE id=?", (aid,))
    arts = []
    for rec in rep["records"]:
        rid = f" rowid {rec['rowid']}" if rec.get("rowid") is not None else ""
        arts.append({"type": RECOVERED_TYPE, "category": "Database", "ts": None,
                     "title": f"Recovered deleted record from {rec.get('table') or 'unknown table'}{rid} "
                              f"({rec['source'].replace('_', ' ')})",
                     "data": {**rec, "note": "deleted record recovered from free space of the database; values "
                                             "may be incomplete" + ("" if rec.get("complete") else
                                                                    " (row id lost / header rebuilt)")},
                     "locator": f"sqlite-recovered:page={rec['page']};offset={rec['offset']}"})
    if arts:
        ing._write_artifacts_comms(iid, arts, [])
    r = db.execute("SELECT meta FROM items WHERE id=?", (iid,)).fetchone()
    try:
        m = json.loads(r[0]) if r and r[0] else {}
    except (TypeError, ValueError):
        m = {}
    if isinstance(m, dict):
        m["sqlite_recovery"] = {"records": len(rep["records"]), "by_source": rep["by_source"],
                                "freelist_pages": rep["freelist_pages"]}
        db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(m, default=str), iid))
    return len(rep["records"])


# ======================================================================
# on-demand job
# ======================================================================
def create_carve_job(case, ev_id: int, actor: str | None, options: dict | None = None, commit: bool = True) -> int:
    """Queue an ingest job that carves an already processed image (jobs.kind='ingest', params.carve=true): the
    standard ingest runner picks it up (resume semantics: existing items are kept)."""
    from .image_ingest import is_image_evidence
    if not is_image_evidence(case.db, ev_id):
        raise ValueError(f"evidence {ev_id} is not a disk image")
    r = case.db.execute("SELECT id FROM jobs WHERE kind='ingest' AND status IN ('queued','running') AND "
                        "json_extract(params, '$.evidence_id')=?", (ev_id,)).fetchone()
    if r:
        raise RuntimeError(f"processing of evidence {ev_id} is queued or running (job {r[0]})")
    cur = case.db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                          (json.dumps({"evidence_id": ev_id, "actor": actor, CARVE_PARAM: True,
                                       "carve_options": options or {}}),))
    case.db.execute("UPDATE evidence SET status='queued' WHERE id=?", (ev_id,))
    case.audit("image.carve.request", actor=actor, target=f"ev{ev_id}",
               detail={"job_id": cur.lastrowid, "options": options or {}})
    if commit:
        case.db.commit()
    return cur.lastrowid
