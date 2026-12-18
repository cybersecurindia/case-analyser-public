"""Deleted-data recovery steps of disk-image processing, and "Refine volume snapshot" jobs.

Hooks used by analyser/ingest/image_ingest.py (small additive calls):
  after_walk(ing, fs, ctx, info)   end of ImageIngestor._scan_volume (file system still open): deleted-file status of
                                   the volume's deleted entries (analyser/image/overwrite.py) and - when enabled -
                                   metadata carving (analyser/image/metacarve.py) into
                                   ``ev{N}:/{volume}/[Recovered by metadata carving]/...``
  refine_scan(ing)                 scan phase of a refine job (jobs.params.refine): no re-walk; runs the selected
                                   steps; file carving delegates to carve_ingest.carve_only_scan
  after_handle(ing, job, res)      after a recovered item was processed: provenance back into items.meta
  create_refine_job(...)           POST /api/cases/{c}/refine (analyser/features/recovery.py)

Court rules: the image is only read; overwritten content is never presented as a deleted file's content (an entry
whose clusters are all allocated to other files is listed with its metadata only and the reason; a partially
overwritten one carries the overwritten byte ranges in its note); every step is audited and recorded in
refine_runs / evidence_image.notes with its settings.
"""
from __future__ import annotations

import json
import time

REFINE_PARAM = "refine"
STEPS = ("deleted_status", "metadata_carving", "file_carving", "signature_analysis", "hashing", "known_files",
         "windows_artifacts")
STEP_LABELS = {
    "deleted_status": "Deleted-file status (recoverable / overwritten)",
    "metadata_carving": "Metadata carving (orphan MFT / INDX / directory entries / journal inodes)",
    "file_carving": "File carving (signatures in unallocated space)",
    "signature_analysis": "File signature analysis",
    "hashing": "Hashing (MD5, SHA-1, SHA-256) of items not hashed yet",
    "known_files": "Known-file matching (hash sets / NSRL)",
    "windows_artifacts": "Windows artifact parsing (re-run parsers)",
}
IMAGE_ONLY = {"deleted_status", "metadata_carving", "file_carving", "hashing"}
SUPPORTED_FS = ("ntfs", "fat", "exfat", "ext")


def _refine(ing) -> dict:
    r = (getattr(ing, "params", None) or {}).get(REFINE_PARAM)
    return r if isinstance(r, dict) else {}


def _steps(ing) -> set:
    return set(_refine(ing).get("steps") or [])


def wanted_status(ing) -> bool:
    if _refine(ing):
        return "deleted_status" in _steps(ing)
    return (getattr(ing, "opts", None) or {}).get("deleted_status", True) is not False


def wanted_metacarve(ing) -> bool:
    if _refine(ing):
        return "metadata_carving" in _steps(ing)
    o = getattr(ing, "opts", None) or {}
    return bool(o.get("metadata_carving")) or getattr(ing, "profile", None) == "full_carve"


def mc_options(ing) -> dict:
    o = dict((getattr(ing, "opts", None) or {}).get("metacarve_options") or {})
    o.update(((_refine(ing).get("options") or {}).get("metadata_carving")) or {})
    return {"scope": o.get("scope", "unallocated"), "indx_slack": bool(o.get("indx_slack", True)),
            "journal": bool(o.get("journal", True))}


def _notes(db, ev_id) -> dict:
    r = db.execute("SELECT notes FROM evidence_image WHERE evidence_id=?", (ev_id,)).fetchone()
    try:
        n = json.loads(r[0]) if r and r[0] else {}
    except (TypeError, ValueError):
        n = {}
    return n if isinstance(n, dict) else {}


def _save_notes(db, ev_id, notes: dict) -> None:
    db.execute("UPDATE evidence_image SET notes=? WHERE evidence_id=?", (json.dumps(notes, default=str), ev_id))


def _jl(v, default=None):
    if not v:
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


# ======================================================================
# scan hook
# ======================================================================
def after_walk(ing, fs, ctx, info=None) -> None:
    """Deleted-file status + metadata carving for one walked volume (fs still open). Never fails the walk."""
    from .job import Cancelled
    if getattr(fs, "fs_type", None) not in SUPPORTED_FS:
        return
    for name, fn in (("deleted-file status", check_deleted if wanted_status(ing) else None),
                     ("metadata carving", metacarve_volume if wanted_metacarve(ing) else None)):
        if fn is None:
            continue
        try:
            fn(ing, fs, ctx)
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001 - recorded, the walk result stays
            if type(e).__name__ == "OperationCancelled":
                raise Cancelled() from e
            msg = f"{name} failed on {ctx.get('base')}: {type(e).__name__}: {e}"
            ing.note(msg, "warn")
            try:
                ing.item_warning("error", ctx.get("base") or f"ev{ing.ev_id}", msg)
            except Exception:  # noqa: BLE001
                pass


# ======================================================================
# deleted-file status
# ======================================================================
def check_deleted(ing, fs, ctx, item_ids: list[int] | None = None, recheck: bool = False) -> dict:
    from analyser.image.overwrite import AllocationMap, content_note, deleted_status
    db = ing.db
    try:
        amap = AllocationMap(fs)
    except Exception as e:  # noqa: BLE001
        ing.note(f"{ctx.get('base')}: deleted-file status not available ({e})", echo=False)
        return {}
    where = ["i.evidence_id=?", "f.volume_id=?", "f.deleted=1", "i.is_dir=0", "f.locator IS NOT NULL"]
    args: list = [ing.ev_id, ctx["volume_id"]]
    if not recheck:
        where.append("NOT EXISTS (SELECT 1 FROM recovery_status r WHERE r.item_id=i.id)")
    if item_ids:
        where.append(f"i.id IN ({','.join('?' * len(item_ids))})")
        args += list(item_ids)
    rows = db.execute("SELECT i.id, i.name, i.size, i.sha256, i.meta, i.category, f.locator, f.note FROM items i "
                      "JOIN fs_meta f ON f.item_id=i.id WHERE " + " AND ".join(where), args).fetchall()
    counts: dict[str, int] = {}
    now = time.time()
    frag: dict = {}
    if rows and getattr(fs, "fs_type", None) in ("fat", "exfat"):
        from analyser.image.overwrite import fat_fragmentation_suspects
        try:
            frag = fat_fragmentation_suspects(fs)
        except Exception as e:  # noqa: BLE001
            ing.note(f"{ctx.get('base')}: fragmentation check failed: {e}", echo=False)
    paths = {}
    if frag:
        paths = {r[0]: r[1] for r in db.execute(
            f"SELECT item_id, fs_path FROM fs_meta WHERE item_id IN ({','.join(str(int(x['id'])) for x in rows)})")}
    for n, r in enumerate(rows):
        loc = _jl(r["locator"], {}) or {}
        if loc.get("kind") or not isinstance(loc.get("key"), dict):
            continue                                    # carved / metacarved: status recorded at creation
        size = r["size"]
        st = deleted_status(fs, loc["key"], size, amap, loc.get("stream"))
        fr = frag.get(paths.get(r["id"]))
        if fr:
            st["fragmentation"] = fr
            if st["status"] == "recoverable":
                st["status"] = "fragmentation_suspected"
        counts[st["status"]] = counts.get(st["status"], 0) + 1
        content = "available" if st["status"] in ("recoverable", "resident") else "none" \
            if st["status"] == "no_content" else "available"
        note = content_note(st)
        if st["status"] == "overwritten":
            if r["sha256"] is None:
                content = "excluded"
                _exclude(ing, r, loc, note)
            else:
                content = "annotated"
                _annotate(db, r["id"], note, processed=True)
        elif st["status"] in ("partially_overwritten", "fragmentation_suspected"):
            content = "annotated"
            _annotate(db, r["id"], note, processed=r["sha256"] is not None)
        if fr and st["status"] != "fragmentation_suspected":
            _annotate(db, r["id"], fr, processed=r["sha256"] is not None)
        db.execute("INSERT OR REPLACE INTO recovery_status(item_id, status, overwritten_pct, ranges, units, "
                   "allocated_units, unit_size, method, allocation_source, content, checked_at, job_id) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (r["id"], st["status"], st.get("overwritten_pct"), json.dumps(st.get("ranges") or []),
                    st.get("units"), st.get("allocated"), st.get("unit_size"), st.get("method"),
                    st.get("allocation_source"), content, now, ing.job_id))
        if n % 500 == 0:
            ing.check_cancel()
            ing.commit()
    if rows:
        ing.note(f"{ctx.get('base')}: deleted-file status of {len(rows)} entries: "
                 + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in sorted(counts.items())), echo=False)
    return counts


def _exclude(ing, r, loc: dict, note: str) -> None:
    """Overwritten deleted entry not processed yet: metadata only, the content is not extracted / hashed."""
    db = ing.db
    m = _jl(r["meta"], {}) or {}
    if not isinstance(m, dict):
        m = {}
    m.update({"processing": "listed_only", "listed_reason": "deleted entry - content overwritten (all clusters are "
                                                            "now allocated to other files)",
              "recovery": {"content": "excluded", "note": note, "locator": loc}})
    cat = {}
    if r["category"] is None:
        cat = ing._name_type(r["name"]) if hasattr(ing, "_name_type") else {}
    db.execute("UPDATE items SET meta=?, category=COALESCE(category, ?), mime=COALESCE(mime, ?) WHERE id=?",
               (json.dumps(m, default=str), cat.get("category"), cat.get("mime"), r["id"]))
    db.execute("UPDATE fs_meta SET locator=NULL, note=? WHERE item_id=?",
               (((r["note"] + "; ") if r["note"] else "") + note, r["id"]))
    db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
               (r["id"], r["name"], "", ""))


def _annotate(db, iid: int, note: str | None, processed: bool) -> None:
    if not note:
        return
    f = db.execute("SELECT note FROM fs_meta WHERE item_id=?", (iid,)).fetchone()
    old = f[0] if f else None
    if not old or note not in old:
        db.execute("UPDATE fs_meta SET note=? WHERE item_id=?", (((old + "; ") if old else "") + note, iid))
    if processed:      # already extracted: the item meta keeps the warning (the extractor does not run again)
        r = db.execute("SELECT meta, status_detail FROM items WHERE id=?", (iid,)).fetchone()
        m = _jl(r[0], {}) or {}
        if isinstance(m, dict):
            m.setdefault("recovery", {})
            if isinstance(m["recovery"], dict):
                m["recovery"]["note"] = note
            sn = m.get("support_note") or ""
            if note not in sn:
                m["support_note"] = (sn + "; " if sn else "") + note
            db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(m, default=str), iid))


# ======================================================================
# metadata carving
# ======================================================================
def metacarve_volume(ing, fs, ctx, options: dict | None = None) -> dict:
    from analyser.image.metacarve import MC_DIR, MetaCarver
    db = ing.db
    opts = options or mc_options(ing)
    last = [0.0]
    base = ctx["base"]

    def progress(done, tot):
        now = time.monotonic()
        if now - last[0] >= 2.0:
            last[0] = now
            pct = 100.0 * done / tot if tot else 100.0
            ing.progress(force=True, message=f"metadata carving {base.split(':/', 1)[-1]}: {pct:.0f}%")
            ing.commit()

    tick = [0.0]

    def cancel() -> bool:
        now = time.monotonic()
        if now - tick[0] >= 1.0:
            tick[0] = now
            ing.check_cancel()
        return False

    t0 = time.time()
    mc = MetaCarver(fs, progress=progress, cancel=cancel, **opts)
    root = None
    added = existing = 0
    with_content = 0
    mc_dirs: dict[str, int] = {}
    for r in mc.run():
        if root is None:
            root = ing._folder(ctx["vol_item"], f"{base}/{MC_DIR}", MC_DIR)
            ing._dir_vpath[root] = f"{base}/{MC_DIR}"
            mc_dirs[""] = root
        res = _add_recovered(ing, fs, ctx, r, mc_dirs)
        if res == "added":
            added += 1
            if r["content"] in ("runs", "resident"):
                with_content += 1
        elif res == "existing":
            existing += 1
        ing.commit()
    st = dict(mc.stats)
    st.update(added=added, already_present=existing, with_content=with_content, options=opts,
              seconds=round(time.time() - t0, 2), job_id=ing.job_id, volume=ctx["volume_id"], finished_at=time.time())
    notes = _notes(db, ing.ev_id)
    mcn = notes.get("metacarve") if isinstance(notes.get("metacarve"), dict) else {}
    mcn[str(ctx["volume_id"])] = st
    notes["metacarve"] = mcn
    _save_notes(db, ing.ev_id, notes)
    ing.case.audit("image.metacarve", actor=ing.actor, target=f"ev{ing.ev_id}:{ctx['volume_id']}",
                   detail={k: v for k, v in st.items() if k != "notes"})
    ing.note(f"{base}: metadata carving: {st['results']} recovered entries ({with_content} with content), "
             f"{st['duplicates']} duplicates of listed entries skipped")
    ing.commit(force=True)
    return st


def _mc_folder(ing, ctx, mc_dirs: dict, rel: str) -> int:
    from analyser.image.metacarve import MC_DIR
    if rel in mc_dirs:
        return mc_dirs[rel]
    parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
    pid = _mc_folder(ing, ctx, mc_dirs, parent)
    comp = rel.rsplit("/", 1)[-1]
    vp = f"{ctx['base']}/{MC_DIR}/{rel}"
    row = ing.db.execute("SELECT id FROM items WHERE vpath=?", (vp,)).fetchone()
    iid = row[0] if row is not None else ing._folder(pid, vp, comp)
    ing._dir_vpath[iid] = vp
    mc_dirs[rel] = iid
    return iid


def _add_recovered(ing, fs, ctx, r: dict, mc_dirs: dict) -> str:
    from analyser.image.metacarve import MC_DIR, UNKNOWN_PATH, recovered_locator
    db = ing.db
    pp = r.get("parent_path")
    rel = (pp.strip("/") if pp and pp != "/" else "") if pp is not None else UNKNOWN_PATH
    pid = _mc_folder(ing, ctx, mc_dirs, rel)
    folder_vp = f"{ctx['base']}/{MC_DIR}" + (f"/{rel}" if rel else "")
    name = (r.get("name") or f"record@{r['source_offset']}").replace("/", "_")
    vpath = f"{folder_vp}/{name}"
    vol = ctx.get("vol")
    voff = getattr(vol, "offset", None)
    media_off = voff + int(r["source_offset"]) if isinstance(voff, int) and not getattr(vol, "encrypted", None) \
        else None
    prov = {"kind": r["kind"], "source_offset": r["source_offset"], "media_offset": media_off,
            "volume": ctx["volume_id"], "confidence": r["confidence"], "validation": r["validation"],
            "content": r["content"], "record_in_use": r["record_in_use"], "original_path":
                ((pp.rstrip("/") + "/" + r["name"]) if pp else None),
            "ids": {k: v for k, v in (r.get("ids") or {}).items() if v is not None},
            "allocation": (r.get("allocation") or {}).get("status"), "note": r.get("note") or None,
            "times_source": "$FILE_NAME (index entry)" if r["kind"].startswith("ntfs.index") else None}
    row = db.execute("SELECT id, meta FROM items WHERE vpath=?", (vpath,)).fetchone()
    if row is not None:
        m = _jl(row[1], {}) or {}
        old = (m.get("metacarved") or {}) if isinstance(m, dict) else {}
        loc_row = db.execute("SELECT locator FROM fs_meta WHERE item_id=?", (row[0],)).fetchone()
        loc_old = _jl(loc_row[0], {}) if loc_row else {}
        src = old.get("source_offset", ((loc_old or {}).get("prov") or {}).get("source_offset"))
        if src == r["source_offset"]:
            return "existing"
        if not (r["is_dir"] and not old):          # (a placeholder folder is completed below)
            vpath = f"{folder_vp}/{name} [@{r['source_offset']}]"
            if db.execute("SELECT 1 FROM items WHERE vpath=?", (vpath,)).fetchone():
                return "existing"
    t = r.get("times") or {}
    fn_only = not any(t.get(k) for k in ("created", "modified", "accessed"))
    ct = t.get("created") if not fn_only else t.get("fn_created")
    mt = t.get("modified") if not fn_only else t.get("fn_modified")
    at = t.get("accessed") if not fn_only else t.get("fn_accessed")
    loc = recovered_locator(ing.image_path, ctx["volume_id"], r) if not r["is_dir"] else None
    alloc = r.get("allocation") or {}
    note_parts = [f"recovered by metadata carving ({r['kind']}) at volume offset {r['source_offset']}"
                  + (f" (media offset {media_off})" if media_off is not None else "")]
    if r.get("note"):
        note_parts.append(r["note"])
    from analyser.image.overwrite import content_note
    cn = content_note(alloc) if alloc else None
    if cn:
        note_parts.append(cn)
    note = "; ".join(note_parts)
    if r["is_dir"]:
        drow = db.execute("SELECT id FROM items WHERE vpath=?", (vpath,)).fetchone()
        if drow is not None:      # created earlier as the parent folder of other recovered entries
            iid = drow[0]
            db.execute("UPDATE items SET ctime=?, mtime=?, atime=? WHERE id=?", (ct, mt, at, iid))
        else:
            iid = ing.insert_item(pid, vpath, name, is_dir=1, is_container=1, category="Folder", ext="", ctime=ct,
                                  mtime=mt, atime=at)
        ing._dir_vpath[iid] = vpath
        mc_dirs[(rel + "/" if rel else "") + name] = iid
        ing.counts["folders"] = ing.counts.get("folders", 0) + 1
        db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps({"metacarved": prov}, default=str), iid))
    else:
        size = int(r.get("size") or 0)
        if loc is not None:
            loc["prov"] = prov
            iid = ing.insert_item(pid, vpath, name, size=size, ctime=ct, mtime=mt, atime=at)
            db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps({"metacarved": prov}, default=str), iid))
            ing.counts["processed"] = ing.counts.get("processed", 0) + 1
        else:
            ti = ing._name_type(name)
            why = ("content overwritten - every cluster is now allocated to another file"
                   if r["content"] == "overwritten" else "no content recoverable from the recovered metadata")
            iid = ing.insert_item(pid, vpath, name, size=size, ctime=ct, mtime=mt, atime=at,
                                  category=ti.get("category"), mime=ti.get("mime"))
            meta = {"metacarved": prov, "processing": "listed_only", "listed_reason": f"metadata only: {why}"}
            db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(meta, default=str), iid))
            db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                       (iid, name, "", ""))
            ing.counts["listed_only"] = ing.counts.get("listed_only", 0) + 1
        ing.counts["files"] = ing.counts.get("files", 0) + 1
        ing.bytes_real += size
    ing.counts["deleted"] = ing.counts.get("deleted", 0) + 1
    ing.counts["metacarved"] = ing.counts.get("metacarved", 0) + 1
    ids = r.get("ids") or {}
    ex = r.get("extra") or {}
    db.execute(
        "INSERT OR REPLACE INTO fs_meta(item_id, volume_id, fs_type, allocated, deleted, mft_entry, mft_sequence, "
        "inode, parent_ref, attributes, owner_sid, resident, fn_created, fn_modified, fn_accessed, fn_changed, "
        "changed, stream, fs_path, locator, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (iid, ctx["volume_id"], ctx.get("fs_type") or fs.fs_type, 0, 1, ids.get("mft_entry"),
         ids.get("mft_sequence"), ids.get("inode"), ids.get("parent_ref"),
         ex.get("attributes") if isinstance(ex.get("attributes"), int) else None, None,
         1 if r["content"] == "resident" else 0, t.get("fn_created"), t.get("fn_modified"), t.get("fn_accessed"),
         t.get("fn_changed"), t.get("changed"), None, prov["original_path"], json.dumps(loc) if loc else None,
         note))
    if not r["is_dir"]:
        status = alloc.get("status") or ("resident" if r["content"] == "resident" else
                                         "no_content" if r["content"] == "none" else "unknown")
        content = {"runs": "available", "resident": "available", "overwritten": "excluded"}.get(r["content"], "none")
        if status == "partially_overwritten":
            content = "annotated"
        db.execute("INSERT OR REPLACE INTO recovery_status(item_id, status, overwritten_pct, ranges, units, "
                   "allocated_units, unit_size, method, allocation_source, content, checked_at, job_id) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (iid, status, alloc.get("overwritten_pct"), json.dumps(alloc.get("ranges") or []),
                    alloc.get("units"), alloc.get("allocated"), alloc.get("unit_size"),
                    ex.get("content_method") or ("resident data in the record" if r["content"] == "resident"
                                                 else None), alloc.get("allocation_source"), content, time.time(),
                    ing.job_id))
    return "added"


def after_handle(ing, job: dict, res: dict) -> None:
    """The extractor rewrote items.meta: put the metadata-carving provenance back."""
    task = job.get("task") or {}
    loc = task.get("locator") or {}
    iid = task.get("item_id")
    if iid is None or loc.get("kind") != "metacarved" or not loc.get("prov"):
        return
    r = ing.db.execute("SELECT meta FROM items WHERE id=?", (iid,)).fetchone()
    m = _jl(r[0] if r else None, {}) or {}
    if isinstance(m, dict):
        m["metacarved"] = loc["prov"]
        ing.db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(m, default=str), iid))


# ======================================================================
# refine job
# ======================================================================
def refine_scan(ing) -> None:
    """Scan phase of a refine job: run the selected image steps on the already walked evidence."""
    from . import image_ingest as ii
    db = ing.db
    rf = _refine(ing)
    steps = _steps(ing)
    item_ids = rf.get("item_ids") or None
    run_id = rf.get("run_id")
    result: dict = {}
    if run_id:
        db.execute("UPDATE refine_runs SET status='running', started_at=?, job_id=? WHERE id=?",
                   (time.time(), ing.job_id, run_id))
        db.commit()
    if steps & {"deleted_status", "metadata_carving"}:
        infos = _jl(db.execute("SELECT volumes FROM evidence_image WHERE evidence_id=?",
                               (ing.ev_id,)).fetchone()[0], []) or []
        vol_filter = None
        if item_ids:
            vol_filter = {r[0] for r in db.execute(
                f"SELECT DISTINCT volume_id FROM fs_meta WHERE item_id IN ({','.join('?' * len(item_ids))})",
                item_ids)}
        img = ii.open_image(ing.image_path, ing.opts)
        try:
            want_vss = any(str(i.get("id", "")).startswith("vss") and i.get("included") for i in infos)
            vols = {str(v.id): v for v in ii._volumes(img, want_vss)}
            for info in infos:
                vid = str(info.get("id"))
                if not info.get("included") or not info.get("item_id") or vid not in vols:
                    continue
                if vol_filter is not None and vid not in vol_filter:
                    continue
                vol = vols[vid]
                try:
                    fs = vol.open_fs()
                except Exception as e:  # noqa: BLE001
                    result.setdefault("errors", []).append(f"{vid}: {type(e).__name__}: {e}")
                    continue
                if fs is None or getattr(fs, "fs_type", None) not in SUPPORTED_FS:
                    continue
                base = db.execute("SELECT vpath FROM items WHERE id=?", (info["item_id"],)).fetchone()[0]
                ing._dir_vpath[info["item_id"]] = base
                ctx = {"vol": vol, "volume_id": vid, "fs_type": getattr(vol, "fs_type", None) or info.get("fs_type"),
                       "base": base, "vol_item": info["item_id"], "dirs": {}, "orphan": None}
                try:
                    if "deleted_status" in steps:
                        c = check_deleted(ing, fs, ctx, item_ids, recheck=True)
                        agg = result.setdefault("deleted_status", {})
                        for k, v in c.items():
                            agg[k] = agg.get(k, 0) + v
                    if "metadata_carving" in steps and not item_ids:
                        st = metacarve_volume(ing, fs, ctx, mc_options(ing))
                        result.setdefault("metadata_carving", {})[vid] = {
                            k: st.get(k) for k in ("results", "added", "with_content", "duplicates", "bytes_scanned",
                                                   "by_kind", "seconds")}
                finally:
                    ii._close(fs)
        finally:
            ii._close(img)
    if "signature_analysis" in steps:      # recomputed (with content checks) by the finalise hook of this job
        q = "DELETE FROM sig_analysis WHERE item_id IN (SELECT id FROM items WHERE evidence_id=?)"
        args: list = [ing.ev_id]
        if item_ids:
            q = f"DELETE FROM sig_analysis WHERE item_id IN ({','.join('?' * len(item_ids))})"
            args = list(item_ids)
        db.execute(q, args)
    if "hashing" in steps:
        ing.hash_listed = True             # process(): listed-only items without hashes are hashed now
    if run_id:
        db.execute("UPDATE refine_runs SET result=? WHERE id=?", (json.dumps(result, default=str), run_id))
    ing.commit(force=True)
    if "file_carving" in steps and not item_ids:
        from .carve_ingest import carve_only_scan
        carve_only_scan(ing)


def create_refine_job(case, ev_id: int, steps: list[str], options: dict | None, item_ids: list[int] | None,
                      actor: str | None, commit: bool = True) -> dict:
    """Queue a refine job (jobs.kind='ingest', params.refine) for a disk-image evidence."""
    from .image_ingest import is_image_evidence
    db = case.db
    bad = [s for s in steps if s not in STEPS]
    if bad or not steps:
        raise ValueError(f"unknown refine step(s): {', '.join(bad) or '(none selected)'}; known: {', '.join(STEPS)}")
    if not is_image_evidence(db, ev_id):
        raise ValueError(f"evidence {ev_id} is not a disk image")
    r = db.execute("SELECT id FROM jobs WHERE kind='ingest' AND status IN ('queued','running') AND "
                   "json_extract(params, '$.evidence_id')=?", (ev_id,)).fetchone()
    if r:
        raise RuntimeError(f"processing of evidence {ev_id} is queued or running (job {r[0]})")
    steps = [s for s in STEPS if s in steps]
    opts = options or {}
    now = time.time()
    cur = db.execute("INSERT INTO refine_runs(evidence_id, actor, steps, options, item_ids, status, created_at) "
                     "VALUES (?,?,?,?,?,?,?)", (ev_id, actor, json.dumps(steps), json.dumps(opts),
                                                json.dumps(item_ids) if item_ids else None, "queued", now))
    run_id = cur.lastrowid
    params = {"evidence_id": ev_id, "actor": actor,
              REFINE_PARAM: {"run_id": run_id, "steps": steps, "options": opts, "item_ids": item_ids or None}}
    if "file_carving" in steps and not item_ids:
        params["carve"] = True
        params["carve_options"] = opts.get("file_carving") or {}
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)", (json.dumps(params),))
    job_id = cur.lastrowid
    db.execute("UPDATE refine_runs SET job_id=? WHERE id=?", (job_id, run_id))
    db.execute("UPDATE evidence SET status='queued' WHERE id=?", (ev_id,))
    case.audit("refine.request", actor=actor, target=f"ev{ev_id}",
               detail={"job_id": job_id, "run_id": run_id, "steps": steps, "options": opts,
                       "items": len(item_ids) if item_ids else None})
    if commit:
        db.commit()
    return {"run_id": run_id, "job_id": job_id, "steps": steps}
