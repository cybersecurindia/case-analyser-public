"""File carving as part of disk-image processing (profile ``full_carve``) or as an on-demand job.

Hooks used by analyser/ingest/image_ingest.py (small additive calls):
  carve_scan(ing, img, pairs)   end of ImageIngestor.scan(): carve every included volume's unallocated space (or the
                                whole volume, option scope='volume') and its file slack, and create items
                                ``ev{N}:/{volume}/[Carved files]/Carved_<sector>[_<byte>].<ext>`` and
                                ``ev{N}:/{volume}/[File slack]/Slack_<sector>_<byte>.<ext>`` (fs_meta row with a
                                'carved' locator: the processing phase then streams them like any image item);
                                NTFS: $I30 index-slack names become fs.i30_slack artifacts of their folder
  add_unalloc_item(ing, vol, info, vitem)  per volume: virtual item "[Unallocated clusters]" (hex viewer only)
  carve_only_scan(ing)          on-demand carve job (jobs.params.carve) of an image already walked: no re-walk
  after_handle(ing, job, res)   after an item was processed: carve metadata back into items.meta (the extractor
                                rewrites meta) and SQLite deleted-record recovery (carved + live databases)
  open_carved_locator(loc)      image_ingest.open_locator() dispatch for locator kind 'carved'
  create_carve_job(...)         POST /cases/{c}/evidence/{id}/carve (analyser/features/carving.py)

Rules: carved files never get an original name or path; invalid carves are dropped unless the option
``keep_invalid`` is set; carved files byte-identical (sha256) to an allocated or deleted file of the same evidence are
kept and marked "duplicate of <item>" (option ``duplicates='skip'``: not added, counted as deduplicated); the image is
only read. Examiner-defined signatures (analyser/image/carve/usersigs.py: global + case library) are used too and the
SHA-256 of the signature set is recorded in the carving summary.
"""
from __future__ import annotations

import hashlib
import json
import time

CARVE_DIR = "[Carved files]"
SLACK_DIR = "[File slack]"
UNALLOC_NAME = "[Unallocated clusters]"
CARVE_PARAM = "carve"
RECOVERED_TYPE = "sqlite.recovered_record"
SQLITE_MIME = "application/vnd.sqlite3"
SQLITE_RECOVER_MAX = 256 * 1024 * 1024
WORKERS_MIN_BYTES = 64 * 1024 * 1024


def wanted(ing) -> bool:
    want = getattr(ing, "profile", None) == "full_carve" or bool((getattr(ing, "params", None) or {}).get(CARVE_PARAM))
    return want and not getattr(ing, "defer_carve", False)     # two-phase processing (deep.py): phase 2 carves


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
    usig = []
    try:
        from analyser.image.carve.usersigs import effective, library_digest
        usig = effective(getattr(ing.case, "path", None))
    except Exception as e:  # noqa: BLE001 - a broken library never stops carving
        ing.note(f"ev{ing.ev_id}: user carving signatures not loaded: {e}", "warn")
    if usig and "user_signatures" not in opts:
        opts = {**opts, "user_signatures": [{k: v for k, v in x.items() if k != "scope"} for x in usig]}
    t0 = time.time()
    summary = {"status": "running", "job_id": ing.job_id, "started_at": t0, "options": opts, "volumes": [],
               "found": 0, "added": 0, "partial": 0, "complete": 0, "deduplicated": 0, "duplicates_marked": 0,
               "invalid_dropped": 0, "too_small_dropped": 0, "fragmented": 0, "bytes_scanned": 0,
               "slack_bytes_scanned": 0, "slack_files": 0, "i30_slack": 0,
               "by_type": {}, "by_source": {}, "dedup_examples": [],
               "user_signatures": {"count": len(usig), "sha256": library_digest(
                   [{k: v for k, v in x.items() if k != "scope"} for x in usig]) if usig else None,
                   "names": [x["name"] for x in usig][:200]}}
    summary["options"] = {k: v for k, v in opts.items() if k != "user_signatures"}
    from analyser.image.carve import carvers as _carvers
    summary["load_errors"] = dict(getattr(_carvers, "LOAD_ERRORS", {}) or {})
    for mod, err in summary["load_errors"].items():   # a missing carver module is never silent
        ing.note(f"ev{ing.ev_id}: carver module {mod} not loaded ({err}): its file types are not carved", "warn")
        ing.item_warning("error", f"ev{ing.ev_id}:/", f"carver module {mod} not loaded: {err}")
    notes["carve"] = summary
    _save_notes(db, ing.ev_id, notes)
    db.commit()
    alloc = _AllocatedIndex(ing)
    last = [0.0, 0.0]
    mode = "skip" if opts.get("duplicates") == "skip" else "mark"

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
        vs = {"id": vid, "label": label, "source": None, "ranges": 0, "bytes": 0, "found": 0, "added": 0,
              "slack": None}
        summary["volumes"].append(vs)
        if not vitem or not callable(getattr(vol, "read", None)):
            vs["source"] = "skipped (volume not readable)"
            continue
        r = db.execute("SELECT status FROM items WHERE id=?", (vitem,)).fetchone()
        if r and r[0] == "encrypted":
            vs["source"] = "skipped (encrypted volume is locked)"
            continue
        skip_runs = None
        try:
            if opts.get("scope") == "volume":
                ranges, src = [(0, int(getattr(vol, "size", 0) or 0))], "whole volume"
                if opts.get("skip_allocated", True) and real_engine:
                    from analyser.image.carve import allocated_runs
                    skip_runs = allocated_runs(vol)
                    src += " (signatures inside allocated files skipped)"
            else:
                ranges, src = volume_ranges(vol)
        except Exception as e:  # noqa: BLE001
            vs["source"] = f"error: {type(e).__name__}: {e}"
            continue
        vs["source"], vs["ranges"] = src, len(ranges)
        vs["bytes"] = total = sum(n for _, n in ranges)
        vopts = dict(opts)
        if real_engine:
            from analyser.image.carve import volume_geometry
            for k, v in volume_geometry(vol).items():
                vopts.setdefault(k, v)
        base = ing._dir_vpath.get(vitem) or db.execute("SELECT vpath FROM items WHERE id=?", (vitem,)).fetchone()[0]
        folders: dict = {}

        def folder_for(kind: str, _base=base, _vitem=vitem, _folders=folders) -> tuple[int, str]:
            name = SLACK_DIR if kind == "slack" else CARVE_DIR
            if name not in _folders:
                fvp = f"{_base}/{name}"
                fid = ing._folder(_vitem, fvp, name)
                ing._dir_vpath[fid] = fvp
                _folders[name] = (fid, fvp)
            return _folders[name]

        def add_all(files: list[dict]) -> None:
            for f in files:
                src_k = f.get("source") or "unallocated"
                t = summary["by_type"].setdefault(f["type"], {"valid": 0, "partial": 0, "invalid": 0,
                                                             "deduplicated": 0, "duplicates": 0})
                bs = summary["by_source"].setdefault(src_k, {"found": 0, "complete": 0, "partial": 0,
                                                             "duplicates": 0})
                bs["found"] += 1
                dup = alloc.match(f) if f["type"] != "slack_text" else None
                if dup and mode == "skip":
                    t["deduplicated"] += 1
                    summary["deduplicated"] += 1
                    if len(summary["dedup_examples"]) < 50:
                        summary["dedup_examples"].append({"volume": vid, "offset": f["offset"], "length": f["length"],
                                                          "sha256": f["sha256"], "same_as": dup})
                    continue
                if dup:
                    f["duplicate_of"] = dup
                    t["duplicates"] += 1
                    bs["duplicates"] += 1
                    summary["duplicates_marked"] += 1
                    if len(summary["dedup_examples"]) < 50:
                        summary["dedup_examples"].append({"volume": vid, "offset": f["offset"], "length": f["length"],
                                                          "sha256": f["sha256"], "same_as": dup, "kept": True})
                t[f["validation"]] = t.get(f["validation"], 0) + 1
                complete = f["validation"] == "valid"
                bs["complete" if complete else "partial"] += 1
                fid, fvp = folder_for("slack" if src_k == "slack" else "carved")
                if _add_item(ing, fid, fvp, vid, info, vol, f, carved_locator):
                    vs["added"] += 1
                    summary["added"] += 1
                    summary["complete" if complete else "partial"] += 1
                    if f.get("runs"):
                        summary["fragmented"] += 1

        if ranges:
            spec = None
            workers = int(ing.opts.get("workers") or 0)
            if real_engine and workers > 0 and total >= WORKERS_MIN_BYTES:
                spec = {"image": ing.image_path, "volume": vid,
                        "passwords": list(ing.opts.get("passwords") or []),
                        "bitlocker_keys": list(ing.opts.get("bitlocker_keys") or [])}

            def progress(done, tot, _label=label):
                now = time.monotonic()
                if now - last[0] >= 2.0:
                    last[0] = now
                    pct = 100.0 * done / tot if tot else 100.0
                    ing.progress(force=True, message=f"carving {_label}: {pct:.0f}% of {tot // (1 << 20)} MiB "
                                                     f"{'of the volume' if opts.get('scope') == 'volume' else 'unallocated'}")
                    ing.commit()
            ing.note(f"ev{ing.ev_id} carving {label}: {len(ranges)} ranges, {total} bytes ({src})")
            try:
                rep = carve_ranges(vol.read, int(getattr(vol, "size", 0) or 0), ranges, vopts, progress=progress,
                                   cancel=cancel, worker_spec=spec, workers=workers if spec else 0,
                                   skip_runs=skip_runs)
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ == "OperationCancelled":
                    raise Cancelled() from e
                vs["source"] += f"; carving failed: {type(e).__name__}: {e}"
                ing.item_warning("error", f"ev{ing.ev_id}:/{label}", f"carving failed: {type(e).__name__}: {e}")
                rep = None
            if rep is not None:
                st = rep["stats"]
                summary["bytes_scanned"] += st["bytes_scanned"]
                summary["invalid_dropped"] += st["invalid_dropped"]
                summary["too_small_dropped"] += st.get("too_small_dropped", 0)
                vs["found"] = len(rep["files"])
                summary["found"] += len(rep["files"])
                add_all(rep["files"])
                ing.commit(force=True)
        # ---- file slack
        if real_engine and opts.get("carve_slack", True) and opts.get("scope") != "volume":
            try:
                from analyser.image.carve import carve_slack
                ing.progress(force=True, message=f"carving {label}: file slack")
                srep = carve_slack(vol, vopts, cancel=cancel)
                sst = srep["stats"]
                vs["slack"] = {k: sst.get(k) for k in ("files", "bytes", "nonzero", "objects", "text")}
                summary["slack_bytes_scanned"] += sst.get("bytes", 0)
                summary["slack_files"] += sst.get("files", 0)
                summary["found"] += len(srep["files"])
                vs["found"] += len(srep["files"])
                add_all(srep["files"])
                ing.commit(force=True)
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ == "OperationCancelled":
                    raise Cancelled() from e
                vs["slack"] = {"error": f"{type(e).__name__}: {e}"}
        # ---- NTFS $I30 index slack (names of files that were in a folder)
        if real_engine and opts.get("i30_slack", True) and (info.get("fs_type") or getattr(vol, "fs_type", "")) == "ntfs":
            try:
                summary["i30_slack"] += i30_scan(ing, vol, vid, label, cancel)
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ == "OperationCancelled":
                    raise Cancelled() from e
                ing.note(f"ev{ing.ev_id}: $I30 slack scan of {label} failed: {type(e).__name__}: {e}", "warn")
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
             f"({summary['complete']} complete, {summary['partial']} partial, {summary['fragmented']} reassembled "
             f"from fragments), {summary['duplicates_marked']} marked as duplicates of file-system files, "
             f"{summary['deduplicated']} skipped as duplicates, {summary['invalid_dropped']} invalid dropped, "
             f"{summary['i30_slack']} $I30 slack names")
    db.commit()
    return summary


def i30_scan(ing, vol, vid: str, label: str, cancel) -> int:
    """fs.i30_slack artifacts on each folder item with remnant $I30 entries; returns the number of names."""
    from analyser.extract.parsers.windows.ntfs_history import i30_artifacts, i30_slack_volume
    db = ing.db
    fs = vol.open_fs()
    if fs is None:
        return 0
    n = 0
    for dpath, me, entries in i30_slack_volume(fs, cancel=cancel):
        row = db.execute("SELECT i.id FROM fs_meta f JOIN items i ON i.id=f.item_id WHERE i.evidence_id=? AND "
                         "f.volume_id=? AND f.mft_entry=? AND f.deleted=0 AND i.is_dir=1 ORDER BY i.id LIMIT 1",
                         (ing.ev_id, vid, me)).fetchone()
        if row is None and dpath == "/":
            row = db.execute("SELECT id FROM items WHERE evidence_id=? AND vpath=?",
                             (ing.ev_id, f"ev{ing.ev_id}:/{label}")).fetchone()
        if row is None:
            continue
        iid = row[0]
        for (aid,) in db.execute("SELECT id FROM artifacts WHERE item_id=? AND type='fs.i30_slack'", (iid,)).fetchall():
            db.execute("DELETE FROM fts_artifacts WHERE rowid=?", (aid,))
            db.execute("DELETE FROM artifacts WHERE id=?", (aid,))
        arts = i30_artifacts(dpath, entries, vid)
        for a in arts:
            a.setdefault("category", "Data File")
        ing._write_artifacts_comms(iid, arts, [])
        n += len(arts)
    if n:
        ing.note(f"ev{ing.ev_id}: {n} file names recovered from $I30 index slack of {label}")
    return n


# ======================================================================
# virtual "[Unallocated clusters]" item (hex viewer; never hashed / processed / stored)
# ======================================================================
def add_unalloc_item(ing, vol, info: dict, vitem: int | None) -> int | None:
    """Per volume with a readable file system: a read-only virtual item over its unallocated clusters (streamed
    from the image on demand through locator kind 'unalloc'; status 'unsupported' so it is never processed)."""
    if not vitem or (info.get("fs_type") or None) is None:
        return None
    try:
        from analyser.image.carve import volume_ranges
        ranges, src = volume_ranges(vol)
    except Exception:  # noqa: BLE001
        return None
    if src != "unallocated" or not ranges:
        return None
    db = ing.db
    base = ing._dir_vpath.get(vitem) or db.execute("SELECT vpath FROM items WHERE id=?", (vitem,)).fetchone()[0]
    vpath = f"{base}/{UNALLOC_NAME}"
    r = db.execute("SELECT id FROM items WHERE vpath=?", (vpath,)).fetchone()
    if r:
        return r[0]
    size = sum(n for _, n in ranges)
    vid = str(info.get("id") or getattr(vol, "id", ""))
    iid = ing.insert_item(vitem, vpath, UNALLOC_NAME, size=size, mime="application/octet-stream",
                          category="Unknown", ext="", status="unsupported",
                          detail=f"virtual item: the {len(ranges)} unallocated cluster runs of this volume "
                                 f"({size} bytes) in volume order - open in the hex viewer; not processed (carving "
                                 f"recovers files from it)")
    meta = {"virtual": "unallocated", "processing": "virtual", "runs": len(ranges),
            "first_runs": [[a, n] for a, n in ranges[:20]], "native_source": "image"}
    db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(meta), iid))
    loc = {"v": 1, "kind": "unalloc", "image": ing.image_path, "volume": vid, "size": size}
    db.execute("INSERT OR REPLACE INTO fs_meta(item_id, volume_id, fs_type, allocated, deleted, stream, fs_path, "
               "locator, note) VALUES (?,?,?,?,?,?,?,?,?)",
               (iid, vid, info.get("fs_type"), 0, 0, None, None, json.dumps(loc),
                "virtual: unallocated clusters of the volume (read-only view of the image)"))
    db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
               (iid, UNALLOC_NAME, "", ""))
    return iid


_UNALLOC_CACHE: dict = {}


def open_unalloc_locator(loc: dict):
    """Read-only stream over the concatenated unallocated ranges of a volume (any process)."""
    from analyser.image import _cached_image, _default_keys
    from analyser.image._io import ReaderIO
    from analyser.image.carve import runs_reader, volume_ranges
    import os
    path, vid = loc["image"], str(loc["volume"])
    dp, dk = _default_keys.get(os.path.abspath(path), ((), ()))
    img = _cached_image(path, dp, dk)
    vol = img.volume(vid, include_vss=vid.startswith("vss"))
    k = (os.path.abspath(path), vid)
    ranges = _UNALLOC_CACHE.get(k)
    if ranges is None:
        ranges = volume_ranges(vol)[0]
        if len(_UNALLOC_CACHE) > 16:
            _UNALLOC_CACHE.clear()
        _UNALLOC_CACHE[k] = ranges
    return ReaderIO(runs_reader(vol.read, ranges), sum(n for _, n in ranges), name=f"unallocated:{vid}")


def carved_name(f: dict) -> str:
    """Deterministic X-Ways style name: Carved_<sector>[_<byte in sector>].<ext> (Slack_... for file slack)."""
    off = int(f["offset"])
    sec, inner = divmod(off, 512)
    pre = "Slack" if f.get("source") == "slack" else "Carved"
    return f"{pre}_{sec}{'_' + str(inner) if inner else ''}.{f['ext']}"


def _add_item(ing, folder: int, folder_vp: str, vid: str, info: dict, vol, f: dict, carved_locator) -> bool:
    db = ing.db
    name = carved_name(f)
    vpath = f"{folder_vp}/{name}"
    if db.execute("SELECT 1 FROM items WHERE vpath=?", (vpath,)).fetchone():
        return False                          # resume / repeated carve job: already there
    loc = carved_locator(ing.image_path, vid, f)
    media_off = None
    voff = getattr(vol, "offset", None)
    if isinstance(voff, int) and not getattr(vol, "encrypted", None):
        media_off = voff + f["offset"]
        if loc.get("runs"):
            loc["media_runs"] = [[voff + a, n] for a, n in loc["runs"]]
    loc["media_offset"] = media_off
    for k in ("duplicate_of", "slack_offset", "slack_length", "strings"):
        if f.get(k) is not None:
            loc.setdefault("carve", {})[k] = f[k] if k != "strings" else f[k][:20]
    meta = carved_meta(loc, media_off)
    iid = ing.insert_item(folder, vpath, name, size=f["length"], mime=f.get("mime"))
    detail = None
    if f.get("duplicate_of"):
        detail = f"duplicate of {f['duplicate_of']} (same SHA-256)"
    db.execute("UPDATE items SET meta=?, status_detail=? WHERE id=?", (json.dumps({"carved": meta}), detail, iid))
    where = (f"recovered from the file slack of {f['slack_of']}" if f.get("source") == "slack"
             else "carved from the volume" if f.get("source") == "volume" else "carved from unallocated space")
    note = (f"{where} at volume offset {f['offset']} (sector {f['offset'] // 512})"
            + (f" (media offset {media_off})" if media_off is not None else "")
            + (f", reassembled from {len(f['runs'])} fragments {f['runs']}" if f.get("runs") else "")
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
    m = {"source_offset": loc["offset"], "media_offset": media_off, "length": loc["length"],
         "sector": int(loc["offset"]) // 512, "volume": loc["volume"], "type": c.get("type"), "method": c.get("method"),
         "validation": c.get("validation"), "status": "partial" if c.get("validation") == "partial" else "ok",
         "complete": c.get("validation") == "valid",
         "source": c.get("source") or "unallocated", "detail": c.get("detail"), "sha256_at_carve": c.get("sha256"),
         "name_note": "carved data: the original file name and path are unknown"}
    if loc.get("runs"):
        m["runs"] = loc["runs"]
        m["media_runs"] = loc.get("media_runs")
        m["fragments"] = len(loc["runs"])
    for k in ("slack_of", "slack_offset", "slack_length", "duplicate_of", "strings"):
        if c.get(k) is not None:
            m[k] = c[k]
    return m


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
            "WHERE i.evidence_id=? AND i.is_dir=0 AND i.archive_depth=0 AND i.size=? "
            "AND fm.locator IS NOT NULL AND fm.locator NOT LIKE '%\"kind\": \"carved\"%' "
            "AND fm.locator NOT LIKE '%\"kind\": \"unalloc\"%' ORDER BY fm.deleted, i.id",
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
        if cm.get("duplicate_of") and "duplicate of" not in (detail or ""):
            detail = (f"{detail}; " if detail else "") + f"duplicate of {cm['duplicate_of']} (same SHA-256)"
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
