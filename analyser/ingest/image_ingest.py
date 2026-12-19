"""Disk images as evidence (docs/IMAGES.md): ingest integration, profiles, resume, verification job.

The image / volume / file-system layer is `analyser.image` (image-engine agent). This module only uses its public
interface: open_image(), Image.volumes()/acquisition()/hash_stream(), Volume.open_fs(), FileSystem.walk(),
FileEntry.* and open_locator(locator).

Flow (parent = single DB writer, as for folders):
  scan     walk every volume's file system and create items (folders, files, deleted entries, per-volume
           "[Orphaned files]" folder, ADS children) with vpaths `ev{N}:/Partition 2 (NTFS)/Users/...` and fs_meta
           rows (incl. the picklable locator). Each file is classified (analyser/ingest/system_paths.py + profile):
           processed, or listed only (meta.processing='listed_only').
  process  workers receive the item LOCATOR (no extraction to disk), stream + hash + sniff + analyse + expand
           containers exactly as for folder files (analyser/ingest/worker.py). Listed-only items are hashed only
           when `hash_system_files` (or store_natives_profile='all') is set.
  resume   re-running an interrupted image job keeps what is complete: the walk re-uses existing items (same vpath
           and same file-system identity), finished items are skipped, partially expanded containers are rolled
           back to their top-level item and redone.
  verify   optional separate job (jobs.kind='image_verify', its own process): Image.hash_stream() compared with the
           stored acquisition hashes -> evidence_image.verify_status / verify_result, audited.
"""
from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import traceback
from typing import BinaryIO

from .containers import Source
from .options import INLINE_MAX, file_ext, normalise_options
from .system_paths import classify, reason as path_reason

HEAD = 64 * 1024
READ = 1024 * 1024
ORPHAN_FOLDER = "[Orphaned files]"
VERIFY_KIND = "image_verify"

# ======================================================================
# engine access (overridable for tests: set_engine(fake) / env ANALYSER_IMAGE_ENGINE=module)
# ======================================================================
_ENGINE = None


def set_engine(mod) -> None:
    """Use another implementation of the analyser.image interface (tests). None restores the default."""
    global _ENGINE
    _ENGINE = mod


def engine():
    if _ENGINE is not None:
        return _ENGINE
    name = os.environ.get("ANALYSER_IMAGE_ENGINE")
    if name:
        return importlib.import_module(name)
    return importlib.import_module("analyser.image")


def engine_available() -> tuple[bool, str | None]:
    try:
        engine()
        return True, None
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def open_image(path: str, opts: dict | None = None):
    o = opts or {}
    return engine().open_image(path, passwords=list(o.get("passwords") or []),
                               bitlocker_keys=list(o.get("bitlocker_keys") or []))


def open_locator(locator: dict) -> BinaryIO:
    if locator.get("kind") == "carved":            # carved file (analyser/ingest/carve_ingest.py)
        from .carve_ingest import open_carved_locator
        return open_carved_locator(locator)
    if locator.get("kind") == "unalloc":           # virtual "[Unallocated clusters]" item (carve_ingest.py)
        from .carve_ingest import open_unalloc_locator
        return open_unalloc_locator(locator)
    if locator.get("kind") == "metacarved":        # recovered by metadata carving (analyser/image/metacarve.py)
        from analyser.image.metacarve import open_recovered
        return open_recovered(locator)
    return engine().open_locator(locator)


_KEYS_DONE: set = set()


def register_keys(image_path: str | None, opts: dict | None) -> None:
    """Tell the engine (in this process) the passwords / BitLocker keys of an image so open_locator() can unlock
    encrypted volumes - locators never carry secrets."""
    o = opts or {}
    pw, keys = tuple(o.get("passwords") or ()), tuple(o.get("bitlocker_keys") or ())
    if not image_path or not (pw or keys):
        return
    k = (image_path, pw, keys)
    if k in _KEYS_DONE:
        return
    fn = getattr(engine(), "set_default_keys", None)
    if callable(fn):
        fn(image_path, passwords=pw, bitlocker_keys=keys)
    _KEYS_DONE.add(k)


def _close(obj):
    try:
        c = getattr(obj, "close", None)
        if callable(c):
            c()
    except Exception:  # noqa: BLE001
        pass


# ======================================================================
# volumes / probe
# ======================================================================
FS_LABEL = {"ntfs": "NTFS", "fat": "FAT", "exfat": "exFAT", "ext": "EXT", "hfs": "HFS+", "apfs": "APFS", "f2fs": "F2FS"}


def _date_str(v) -> str | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return time.strftime("%Y-%m-%d", time.gmtime(float(v)))
    return str(v)[:10]


def _volumes(img, include_vss: bool = False):
    try:
        return img.volumes(include_vss=include_vss)
    except TypeError:   # implementations without the keyword
        return img.volumes()


def volume_label(vol) -> str:
    """'Partition 2 (NTFS)', 'VSS 3 (NTFS 2024-03-01)', 'Volume x (unknown file system)'."""
    vid = str(getattr(vol, "id", "") or "")
    fs = getattr(vol, "fs_type", None)
    fsl = FS_LABEL.get(fs, (fs or "").upper()) if fs else None
    enc = getattr(vol, "encrypted", None)
    if not fsl:
        fsl = (f"{'BitLocker' if enc == 'bitlocker' else str(enc).upper()} locked"
               if enc and not getattr(vol, "unlocked", False) else "unknown file system")
    m = re.match(r"^(p|vss)(\d+)$", vid, re.I)
    if m and m.group(1).lower() == "vss":
        d = _date_str(getattr(vol, "created", None) or getattr(vol, "creation_time", None))
        return f"VSS {int(m.group(2))} ({fsl}{' ' + d if d else ''})"
    if m:
        return f"Partition {int(m.group(2))} ({fsl})"
    return f"Volume {vid or '?'} ({fsl})"


def volume_info(vol) -> dict:
    d = {}
    for k in ("id", "offset", "size", "scheme", "type", "guid", "label", "encrypted", "unlocked", "fs_type"):
        v = getattr(vol, k, None)
        if v is not None and not callable(v):
            d[k] = v if isinstance(v, (int, float, str, bool)) else str(v)
    dn = getattr(vol, "display_name", None)
    dn = dn() if callable(dn) else dn
    d["display"] = str(dn) if dn else volume_label(vol)
    for k in ("error", "parent"):
        v = getattr(vol, k, None)
        if isinstance(v, str) and v:
            d[k] = v
    vinfo = getattr(vol, "info", None)
    if isinstance(vinfo, dict) and vinfo:
        d["info"] = _jsonable(vinfo)
    return d


def _jsonable(obj):
    try:
        return json.loads(json.dumps(obj, default=str))
    except Exception:  # noqa: BLE001
        return {}


def probe(path: str, options: dict | None = None) -> dict:
    """Fast description of an image (no hashing): format, size, segments, acquisition, volumes."""
    nopts = normalise_options(options)
    img = open_image(path, nopts)
    try:
        vols = []
        try:
            vols = [volume_info(v) for v in _volumes(img, nopts["include_vss"])]
        except Exception as e:  # noqa: BLE001 - report what we have
            vols = [{"error": f"{type(e).__name__}: {e}"}]
        acq = {}
        try:
            acq = img.acquisition() or {}
        except Exception as e:  # noqa: BLE001
            acq = {"error": f"{type(e).__name__}: {e}"}
        return {"path": os.path.abspath(path), "format": getattr(img, "format", None),
                "size": getattr(img, "size", None), "segments": [str(s) for s in (getattr(img, "segments", None) or [])],
                "acquisition": _jsonable(acq), "stored_hashes": stored_hashes(acq), "volumes": vols}
    finally:
        _close(img)


def stored_hashes(acq: dict | None) -> dict:
    """{'md5': hex, ...} recorded by the acquisition tool (accepts md5 / stored_md5 / hashes{md5} spellings)."""
    out = {}
    if not isinstance(acq, dict):
        return out
    pools = [acq] + [acq[k] for k in ("hashes", "stored_hashes", "stored") if isinstance(acq.get(k), dict)]
    for algo in ("md5", "sha1", "sha256"):
        for p in pools:
            v = p.get(algo) or p.get(f"stored_{algo}") or p.get(algo.upper())
            if isinstance(v, (bytes, bytearray)):
                v = bytes(v).hex()
            if isinstance(v, str) and re.fullmatch(r"[0-9a-fA-F]{32,64}", v.strip()) and set(v.strip()) != {"0"}:
                out[algo] = v.strip().lower()
                break
    return out


# ======================================================================
# evidence registration
# ======================================================================
def is_image_evidence(db, ev_id: int) -> bool:
    try:
        return db.execute("SELECT 1 FROM evidence_image WHERE evidence_id=?", (ev_id,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def looks_like_image(path: str) -> bool:
    return os.path.isfile(path) and bool(re.search(
        r"\.(e01|ex01|s01|l01|dd|raw|img|001|vmdk|vhd|vhdx|qcow2?|qcow|dmg|bin|image)$", path, re.I))


def add_image_evidence(case, path: str, label: str, custodian: str | None, options: dict | None,
                       actor: str | None) -> tuple[int, int]:
    """Register a disk image: evidence + root item + evidence_image (probe) + ingest job (+ verify job when
    verify_image). Returns (evidence_id, job_id)."""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Image file not found: {path}")
    opts = dict(options or {})
    opts["kind"] = "image"
    nopts = normalise_options(opts)
    info = probe(path, nopts)      # raises when the image cannot be opened (bad format, missing segment ...)
    db = case.db
    cust_id = case.custodian_id(custodian)
    label = label or os.path.basename(path)
    cur = db.execute("INSERT INTO evidence(label, source_root, custodian_id, added_at, added_by, status, options) "
                     "VALUES (?,?,?,?,?, 'queued', ?)", (label, path, cust_id, time.time(), actor, json.dumps(opts)))
    ev_id = cur.lastrowid
    db.execute("INSERT INTO items(evidence_id, parent_id, family_id, custodian_id, vpath, name, ext, is_dir, "
               "is_container, archive_depth, category, status) VALUES (?, NULL, NULL, ?, ?, ?, '', 1, 1, 0, "
               "'Folder', 'ok')", (ev_id, cust_id, f"ev{ev_id}:/", label))
    notes = {}
    if nopts["image_profile"] == "full_carve":
        notes["carve"] = {"status": "pending"}     # carving runs at the end of the scan (carve_ingest.py)
    if nopts["store_natives_profile"] != "all":
        notes["natives"] = ("listed-only items are not copied into the case: the image remains their source"
                            if nopts["store_natives_profile"] == "user" else
                            "no natives copied from the image (store_natives_profile=none): the image remains the "
                            "source")
    db.execute("INSERT INTO evidence_image(evidence_id, image_path, segments, format, media_size, acquisition, "
               "verify_status, profile, volumes, notes) VALUES (?,?,?,?,?,?, 'not_run', ?,?,?)",
               (ev_id, path, json.dumps(info["segments"]), info["format"], info["size"],
                json.dumps(info["acquisition"], default=str), nopts["image_profile"], json.dumps(info["volumes"]),
                json.dumps(notes)))
    case.audit("evidence.add", actor=actor, target=f"ev{ev_id}",
               detail={"kind": "image", "path": path, "label": label, "custodian": custodian,
                       "options": _masked(opts), "format": info["format"], "media_size": info["size"],
                       "segments": len(info["segments"]), "stored_hashes": info["stored_hashes"]})
    if nopts["store_natives_profile"] == "none":
        case.set_info("self_contained", "0")
        case.audit("case.not_self_contained", actor=actor, target=f"ev{ev_id}",
                   detail={"reason": "disk image added with store_natives_profile=none (image remains the source)"})
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                     (json.dumps({"evidence_id": ev_id, "actor": actor, "kind": "image"}),))
    job_id = cur.lastrowid
    if nopts["verify_image"]:
        create_verify_job(case, ev_id, actor, commit=False)
    db.commit()
    return ev_id, job_id


def _masked(opts: dict) -> dict:
    o = dict(opts)
    for k in ("passwords", "bitlocker_keys"):
        if o.get(k):
            o[k] = f"[{len(o[k])} supplied]"
    return o


# ======================================================================
# worker side: stream an item through its locator
# ======================================================================
class LocatedSource(Source):
    """An object inside a disk image, opened through its locator (no copy). materialise() writes a temp file for
    the few container formats/tools that need a real path."""

    def __init__(self, locator: dict, size: int, tmp_dir: str | None = None):
        super().__init__(path=None, data=None)
        self.locator = locator
        self._size = size
        self.tmp_dir = tmp_dir
        self._tmp = None

    def open(self) -> BinaryIO:
        if self.path is not None:
            return open(self.path, "rb")
        return open_locator(self.locator)

    def size(self) -> int:
        return self._size

    def bytes(self) -> bytes:
        with self.open() as f:
            return f.read()

    def materialise(self) -> str:
        if self.path is None:
            fd, p = tempfile.mkstemp(prefix="img-", suffix=".bin", dir=self.tmp_dir)
            with os.fdopen(fd, "wb") as out, open_locator(self.locator) as f:
                while True:
                    b = f.read(READ)
                    if not b:
                        break
                    out.write(b)
            self.path = self._tmp = p
        return self.path

    def release(self):
        if self._tmp:
            try:
                os.remove(self._tmp)
            except OSError:
                pass
            self._tmp = None
            self.path = None


def hash_located(task: dict):
    """Stream the item once: hashes + head; small items are kept in memory (Source(data=...)).
    Returns (src, size, md5, sha1, sha256, head)."""
    loc = task["locator"]
    register_keys(loc.get("image"), task.get("opts"))
    md5, sha1, sha256 = hashlib.md5(), hashlib.sha1(), hashlib.sha256()
    size = 0
    head = b""
    keep: list[bytes] | None = []
    with open_locator(loc) as f:
        while True:
            b = f.read(READ)
            if not b:
                break
            if size < HEAD:
                head += b[: HEAD - size]
            size += len(b)
            md5.update(b)
            sha1.update(b)
            sha256.update(b)
            if keep is not None:
                if size <= INLINE_MAX:
                    keep.append(b)
                else:
                    keep = None
    if keep is not None:
        src = Source(data=b"".join(keep))
    else:
        src = LocatedSource(loc, size, task.get("tmp_dir"))
    return src, size, md5.hexdigest(), sha1.hexdigest(), sha256.hexdigest(), head


# ======================================================================
# parent side: natives
# ======================================================================
def store_native(ing, task: dict, res: dict, sha: str, ext: str, listed: bool = False) -> int:
    """Store an image item's native per store_natives_profile. Returns items.stored (0/1)."""
    prof = ing.opts.get("store_natives_profile", "user")
    if prof == "none" or (listed and prof != "all"):
        res.pop("native", None)
        return 0
    if ing.cas.has(sha):
        res.pop("native", None)
        return 1
    data = res.pop("native", None)
    if data is not None:
        ing.cas.put_bytes(data, sha, ext)
        return 1
    try:
        register_keys(task["locator"].get("image"), ing.opts)
        with open_locator(task["locator"]) as f:
            h = _HashingReader(f)
            ing.cas._write(h, sha, ext)      # CAS has no public stream API; same locking/dedup as put_file
        if h.sha.hexdigest() != sha:
            ing.note(f"native of {task['name']} changed while being stored (hash differs)", "warn")
        return 1
    except Exception as e:  # noqa: BLE001 - the item stays indexed; its native remains in the image
        ing.note(f"could not store native of {task['name']}: {type(e).__name__}: {e}", "warn")
        return 0


class _HashingReader:
    def __init__(self, f):
        self.f = f
        self.sha = hashlib.sha256()

    def read(self, n=-1):
        b = self.f.read(n)
        self.sha.update(b)
        return b


def item_locator(db, item_id: int) -> dict | None:
    try:
        r = db.execute("SELECT locator FROM fs_meta WHERE item_id=?", (item_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if not r or not r[0]:
        return None
    try:
        return json.loads(r[0])
    except (TypeError, ValueError):
        return None


# ======================================================================
# ingest
# ======================================================================
from .job import Cancelled, Ingestor, log  # noqa: E402  (job.py imports this module lazily)
from .worker import placeholder_typeinfo  # noqa: E402

_DERIVED = ("finding_links", "findings", "hash_hits", "keyword_hits", "entity_hits", "item_tags", "comms",
            "fts_artifacts", "artifacts", "emails", "fts_items")


class ImageIngestor(Ingestor):
    def __init__(self, case, job_id: int):
        super().__init__(case, job_id)
        r = self.db.execute("SELECT * FROM evidence_image WHERE evidence_id=?", (self.ev_id,)).fetchone()
        if r is None:
            raise ValueError(f"evidence {self.ev_id} is not a disk image")
        self.img_row = r
        self.image_path = r["image_path"]
        self.profile = self.opts["image_profile"]
        if self.profile == "triage":       # user files: index only (no OCR, no thumbnails)
            self.opts = {**self.opts, "ocr": False, "ocr_images": False, "thumbnails": False}
        self.hash_listed = bool(self.opts["hash_system_files"] or self.opts["store_natives_profile"] == "all")
        if self.targeted is not None:      # targeted processing (targeted.py): no profile decisions, no carving
            self.profile = "targeted"
        self.resumed = False
        self.counts = {"files": 0, "folders": 0, "deleted": 0, "orphans": 0, "ads": 0, "listed_only": 0,
                       "processed": 0, "volumes": 0, "reused": 0}
        self._cat_cache: dict[str, dict] = {}
        self._dir_vpath: dict[int, str] = {}
        self._last_vpath = ""
        self._tally = None                 # scan_totals.Tally during scan()
        self.scan_totals = None            # -> jobs.result["scan_totals"] (exception-report reconciliation)

    # ------------------------------------------------------------ hooks
    def check_source(self):
        if not os.path.isfile(self.image_path):
            raise FileNotFoundError(f"Image file not found: {self.image_path}")

    def prepare(self):
        """Resume instead of purge: keep items of an earlier, interrupted attempt."""
        if self.root_id is None:
            self._insert_root()
        n = self.db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND id<>?",
                            (self.ev_id, self.root_id)).fetchone()[0]
        self.resumed = n > 0
        if self.resumed:
            self.note(f"ev{self.ev_id}: resuming - {n} items from a previous attempt are kept")
            self.case.audit("ingest.resume", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "existing_items": n})
            lo = self.db.execute("SELECT MIN(id) FROM items WHERE evidence_id=? AND id<>?",
                                 (self.ev_id, self.root_id)).fetchone()[0]
            self.first_item_id = lo
        note = json.loads(self.img_row["notes"] or "{}") or {}
        if note.get("carving"):
            self.note(f"ev{self.ev_id}: {note['carving']}", "warn")
        self.db.commit()

    # ------------------------------------------------------------- scan
    def scan(self):
        """Scan phase; records per-category scan totals (scan_totals.py) for the exception-report reconciliation."""
        self._tally = None
        try:
            return self._scan()
        finally:
            if self._tally is not None:
                try:
                    self.scan_totals = self._tally.result()
                except Exception as e:  # noqa: BLE001 - bookkeeping never fails the scan
                    self.note(f"ev{self.ev_id}: scan totals not recorded: {type(e).__name__}: {e}", "warn",
                              echo=False)

    def _scan(self):
        from .scan_totals import Tally
        self.real_tasks = []
        incremental = Tally(self, complete=False)   # jobs that add to an already walked evidence
        if self.params.get("refine") and "scan_complete" in self.img_row.keys() and self.img_row["scan_complete"]:
            from .recovery_ingest import refine_scan       # "Refine volume snapshot" job: no re-walk
            self._tally = incremental
            return refine_scan(self)
        quick_up = False
        if self.params.get("targeted_upgrade") is not None and "scan_complete" in self.img_row.keys() \
                and self.img_row["scan_complete"]:
            from .targeted import quick_upgrade_start, upgrade_image_scan
            if not quick_upgrade_start(self):              # "Process fully" after targeted processing: no re-walk
                self._tally = incremental
                return upgrade_image_scan(self)
            quick_up = True                                # after quick triage: re-walk, re-using existing items
        if self.params.get("carve") and "scan_complete" in self.img_row.keys() and self.img_row["scan_complete"]:
            from .carve_ingest import carve_only_scan     # on-demand carve job: no re-walk
            self._tally = incremental
            return carve_only_scan(self)
        self._tally = Tally(self, complete=True)
        if self.resumed:                                   # items kept from an interrupted attempt / quick triage
            self._tally.carry_over()
        img = open_image(self.image_path, self.opts)
        try:
            sel = self.opts.get("volumes")
            want_vss = self.opts["include_vss"] or any(str(x).lower().startswith("vss") for x in sel or [])
            vols = list(_volumes(img, want_vss))
            infos = []
            for vol in vols:
                info = volume_info(vol)
                vid = str(info.get("id"))
                is_vss = str(info.get("scheme")) == "vss" or vid.lower().startswith("vss")
                if sel is not None:
                    included = vid in sel
                else:
                    included = not is_vss or self.opts["include_vss"]
                info["included"] = included
                infos.append(info)
                if included:
                    info["item_id"] = self._scan_volume(vol, info)
                    if getattr(engine(), "__name__", "") == "analyser.image":
                        try:                              # read-only "[Unallocated clusters]" view (carve_ingest.py)
                            from .carve_ingest import add_unalloc_item
                            top = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM items").fetchone()[0]
                            uid = add_unalloc_item(self, vol, info, info["item_id"])
                            if uid and uid > top:          # new (a resumed attempt's item is carried over)
                                self._tally.unallocated(self.db.execute(
                                    "SELECT size FROM items WHERE id=?", (uid,)).fetchone()[0])
                        except Exception as e:  # noqa: BLE001 - never fails the scan
                            self.note(f"ev{self.ev_id}: unallocated-clusters item not added: {e}", "warn", echo=False)
                elif sel is not None:
                    self.note(f"ev{self.ev_id}: volume {info['display']} excluded by the examiner", echo=False)
            self._volume_counts(infos)
            self.db.execute("UPDATE evidence_image SET volumes=?, scan_complete=1 WHERE evidence_id=?",
                            (json.dumps(infos), self.ev_id))
            from .carve_ingest import carve_scan, wanted
            if wanted(self):                              # profile full_carve / carve job (carve_ingest.py)
                carve_scan(self, img, [(v, i) for v, i in zip(vols, infos) if i.get("included")])
        finally:
            _close(img)
        if quick_up:
            from .targeted import quick_upgrade_finish
            quick_upgrade_finish(self)
        c = self.counts
        msg = (f"{c['files']} files ({c['processed']} to process, {c['listed_only']} listed only), "
               f"{c['folders']} folders, {c['deleted']} deleted, {c['ads']} ADS, {c['volumes']} volumes")
        if c.get("indexed"):
            msg += f"; quick triage: {c['indexed']:,} file-system entries listed in the file-table listing"
        self.note(f"ev{self.ev_id} scan: {msg}" + (f"; {c['reused']} items re-used" if c["reused"] else ""),
                  echo=False)
        self.progress(force=True, message=msg)
        self.commit(force=True)

    def _volume_counts(self, infos: list[dict]):
        """Per-volume dashboard counts (items, listed_only, deleted, status) from the database (resume-safe)."""
        per = {}
        for vid, n, nl, nd in self.db.execute(
                "SELECT f.volume_id, COUNT(*), SUM(CASE WHEN json_extract(i.meta, '$.processing')='listed_only' "
                "THEN 1 ELSE 0 END), SUM(f.deleted) FROM fs_meta f JOIN items i ON i.id=f.item_id "
                "WHERE i.evidence_id=? GROUP BY f.volume_id", (self.ev_id,)):
            per[str(vid)] = (n, nl or 0, nd or 0)
        for info in infos:
            n, nl, nd = per.get(str(info.get("id")), (0, 0, 0))
            st = None
            if info.get("item_id"):
                r = self.db.execute("SELECT status FROM items WHERE id=?", (info["item_id"],)).fetchone()
                st = r[0] if r else None
            info.update(items=n, listed_only=nl, deleted=nd,
                        status=(st or "ok") if info.get("included") else "excluded")

    def _vpath_item(self, vpath: str):
        return self.db.execute("SELECT i.id, f.volume_id, f.mft_entry, f.inode, f.stream, f.deleted FROM items i "
                               "LEFT JOIN fs_meta f ON f.item_id=i.id WHERE i.vpath=?", (vpath,)).fetchone()

    def _folder(self, parent_id, vpath, name, status="ok", detail=None, ctime=None, mtime=None, atime=None) -> int:
        if self.resumed:
            r = self._vpath_item(vpath)
            if r is not None:
                return r[0]
        self.counts["folders"] += 1
        return self.insert_item(parent_id, vpath, name, is_dir=1, is_container=1, category="Folder", ext="",
                                status=status, detail=detail, ctime=ctime, mtime=mtime, atime=atime)

    def _scan_volume(self, vol, info: dict):
        self.counts["volumes"] += 1
        label = info["display"]
        base = f"ev{self.ev_id}:/{label}"
        enc = getattr(vol, "encrypted", None)
        status, detail = "ok", None
        fs = None
        if enc and not getattr(vol, "unlocked", False):
            status, detail = "encrypted", (f"{enc} encrypted volume - supply a recovery key or password "
                                           f"(bitlocker_keys / passwords) and re-process")
        else:
            try:
                fs = vol.open_fs()
            except Exception as e:  # noqa: BLE001
                status, detail = "corrupt", f"cannot open file system: {type(e).__name__}: {e}"
            if fs is None and status == "ok":
                status, detail = "unsupported", f"no supported file system found ({info.get('fs_type') or 'unknown'})"
        vid = self._folder(self.root_id, base, label, status=status, detail=detail)
        if status != "ok":
            self.db.execute("UPDATE items SET status=?, status_detail=? WHERE id=?", (status, detail, vid))
            self.item_warning(status, base, detail)
            return vid
        self._dir_vpath[vid] = base
        ctx = {"vol": vol, "volume_id": str(info.get("id")), "fs_type": getattr(vol, "fs_type", None) or
               info.get("fs_type"), "base": base, "vol_item": vid, "dirs": {"/": vid, "": vid}, "orphan": None}
        try:
            from .targeted import quick_volume, quick_walk
            self.walk_progress_hook(fs)    # NTFS $MFT passes that yield no entries: progress + cancel (both modes)
            if quick_volume(self, ctx):    # targeted quick triage: compact fs_index listing, items for matches only
                info["quick_listing"] = quick_walk(self, fs, ctx)
            else:
                for entry in fs.walk(include_deleted=True):
                    self._scan_entry(entry, ctx)
                    self.done += 1
                    self.total = self.done
                    self.progress()
                    self.commit()
            from .recovery_ingest import after_walk        # deleted-file status, metadata carving (recovery_ingest.py)
            after_walk(self, fs, ctx, info)
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001 - keep what was walked; record the problem on the volume
            self.n_errors += 1
            d = f"file-system walk stopped: {type(e).__name__}: {e}"
            self.db.execute("UPDATE items SET status='error', status_detail=? WHERE id=?", (d[:1000], vid))
            self.item_warning("error", base, d)
        finally:
            _close(fs)
        return vid

    def walk_progress_hook(self, fs) -> None:
        """Progress line and cancel check while the NTFS $MFT reader works without yielding entries (pass 1 reads
        the whole $MFT first: minutes on a multi-million-entry E01). The hook (MftWalker.on_progress, through
        fs.on_walk_progress) raises Cancelled when the job is cancelled; ntfs.py lets that propagate (no libfsntfs
        fallback)."""
        if getattr(fs, "fs_type", None) != "ntfs":
            return
        last = [0.0]                          # the first call commits: progress visible + cancel checked at once

        def hook(p: dict) -> None:
            tot, rec, ent = p.get("total") or 0, p.get("records") or 0, p.get("entries") or 0
            msg = f"{p.get('phase') or 'Reading file table (MFT)'}\u2026 " + (
                f"{rec:,} of {tot:,} records" if tot else f"{rec:,} records") + (f"; {ent:,} entries" if ent else "")
            self.progress(message=msg)
            now = time.monotonic()
            if now - last[0] >= 2.0:
                last[0] = now
                self.commit(force=True)       # makes the progress visible; raises Cancelled if the job was cancelled
        try:
            fs.on_walk_progress = hook
        except AttributeError:
            pass

    def _orphan_dir(self, ctx) -> int:
        if ctx["orphan"] is None:
            ctx["orphan"] = self._folder(ctx["vol_item"], f"{ctx['base']}/{ORPHAN_FOLDER}", ORPHAN_FOLDER)
            self._dir_vpath[ctx["orphan"]] = f"{ctx['base']}/{ORPHAN_FOLDER}"
        return ctx["orphan"]

    def _scan_entry(self, e, ctx):
        path = (getattr(e, "path", None) or "").replace("\\", "/").rstrip("/")
        name = getattr(e, "name", None) or path.rsplit("/", 1)[-1]
        if not path:
            if getattr(e, "is_dir", False) and not (name or "").strip("/"):
                return  # the root directory itself
            path = "/" + name
        dirs = ctx["dirs"]
        if getattr(e, "virtual", False) and getattr(e, "is_dir", False):
            if path == "/" + ORPHAN_FOLDER:      # the engine's virtual folder for unresolvable deleted entries
                dirs[path] = self._orphan_dir(ctx)
            return
        deleted = bool(getattr(e, "deleted", False))
        parent_path = path.rsplit("/", 1)[0] or "/"
        comp = path.rsplit("/", 1)[-1] or name     # unique within the walk (engine suffixes colliding deleted names)
        pid = dirs.get(parent_path)
        if pid is None:
            if deleted or getattr(e, "orphan", False) or parent_path == "/" + ORPHAN_FOLDER:
                pid = self._orphan_dir(ctx)
                self.counts["orphans"] += 1
            else:                                 # parent not walked yet: create the folder chain now
                pid = self._ensure_dir(parent_path, ctx)
        if getattr(e, "orphan", False) and pid != ctx.get("orphan"):
            self.counts["orphans"] += 1
        pvp = self._dir_vpath.get(pid)
        if pvp is None:
            pvp = self.db.execute("SELECT vpath FROM items WHERE id=?", (pid,)).fetchone()[0]
        if getattr(e, "is_dir", False) and path in dirs:   # folder created earlier as a placeholder
            iid = dirs[path]
            self._fs_meta(iid, e, ctx, deleted, None, path, True)
            t = getattr(e, "times", None) or {}
            self.db.execute("UPDATE items SET ctime=?, mtime=?, atime=? WHERE id=?",
                            (t.get("created"), t.get("modified"), t.get("accessed"), iid))
            self._last_vpath = self._dir_vpath.get(iid) or pvp
        else:
            iid = self._entry_item(e, ctx, pid, pvp, name, path, deleted, stream=None, comp=comp)
        if iid is None:
            return None
        if getattr(e, "is_dir", False):
            dirs[path] = iid
        for s in getattr(e, "streams", None) or []:
            if not s:
                continue
            self._entry_item(e, ctx, iid, self._last_vpath, f"{name}:{s}", f"{path}:{s}", deleted, stream=s)
        return iid

    def _ensure_dir(self, path: str, ctx) -> int:
        dirs = ctx["dirs"]
        if path in dirs:
            return dirs[path]
        parent = path.rsplit("/", 1)[0] or "/"
        pid = self._ensure_dir(parent, ctx)
        comp = path.rsplit("/", 1)[-1]
        vp = f"{self._dir_vpath.get(pid) or ctx['base']}/{comp}"
        iid = self._folder(pid, vp, comp)
        self._dir_vpath[iid] = vp
        dirs[path] = iid
        return iid

    def _same_entry(self, row, ctx, e, stream, deleted) -> bool:
        ids = getattr(e, "ids", None) or {}
        return (row["volume_id"] == ctx["volume_id"] and (row["stream"] or None) == (stream or None)
                and bool(row["deleted"]) == deleted and row["mft_entry"] == ids.get("mft_entry")
                and row["inode"] == ids.get("inode"))

    def _entry_item(self, e, ctx, pid, parent_vpath, name, path, deleted, stream, comp=None) -> int | None:
        is_dir = bool(getattr(e, "is_dir", False)) and stream is None
        base_vp = f"{parent_vpath}:{stream}" if stream else f"{parent_vpath}/{comp or name}"
        link = getattr(e, "link_target", None) if stream is None else None
        times = getattr(e, "times", None) or {}
        size = getattr(e, "size", None)
        if stream:
            size = None  # ADS size is measured while hashing
        # decision
        listed_reason = None
        if not is_dir:
            cls = classify(path) if self.targeted is None else "targeted"   # targeted: decided below (faster)
            if cls == "bulk":
                listed_reason = path_reason(path) or "operating-system file"
            elif cls == "system" and self.profile in ("triage", "user_first"):
                listed_reason = path_reason(path) or "operating-system / program file"
            elif deleted and cls != "artifact" and self.profile == "triage":
                listed_reason = "deleted entry (triage profile)"
            if link:
                listed_reason = None
            if self.targeted is not None:  # targeted processing: module path patterns decide (targeted.py)
                from .targeted import image_listed_reason
                listed_reason = image_listed_reason(self, path, ctx.get("fs_type"), cls, link)
        vpath, n = base_vp, 1
        while True:
            if self.resumed:
                row = self._vpath_item(vpath)
                if row is not None:
                    if self._same_entry(row, ctx, e, stream, deleted):
                        self.counts["reused"] += 1
                        self._last_vpath = vpath
                        if is_dir:
                            self._dir_vpath[row[0]] = vpath
                            if getattr(self, "_quick_upgrade", False):   # folder of a quick-triage match: full
                                self._fs_meta(row[0], e, ctx, deleted, None, path, True)   # metadata now
                        return row[0]
                    n += 1
                    vpath = _variant(base_vp, n, deleted, stream)
                    continue
            try:
                if is_dir:
                    iid = self.insert_item(pid, vpath, name, is_dir=1, is_container=1,
                                           category="Folder", ext="", ctime=times.get("created"),
                                           mtime=times.get("modified"), atime=times.get("accessed"))
                else:
                    ti = self._name_type(name) if (listed_reason or link) else {}
                    iid = self.insert_item(pid, vpath, name, size=size, ctime=times.get("created"),
                                           mtime=times.get("modified"), atime=times.get("accessed"),
                                           category=ti.get("category"), mime=ti.get("mime"),
                                           status="unsupported" if link else "ok",
                                           detail=f"symbolic link -> {link} (not followed)" if link else None)
                break
            except sqlite3.IntegrityError:
                n += 1
                vpath = _variant(base_vp, n, deleted, stream)
                if n > 1000:
                    raise
        self._last_vpath = vpath
        c = self.counts
        if is_dir:
            self._dir_vpath[iid] = vpath
            c["folders"] += 1
        else:
            c["files"] += 1
            if stream:
                c["ads"] += 1
            if listed_reason:
                c["listed_only"] += 1
                meta = {"processing": "listed_only", "listed_reason": listed_reason, "profile": self.profile}
                if self.targeted is not None:
                    meta.update(content_hashed=False, hash_note="content not read or hashed (targeted processing)")
                if self.opts["store_natives_profile"] != "all":
                    meta["native_source"] = "image"
                self.db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(meta), iid))
                self.db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                                (iid, name, "", ""))
            elif link:
                self.db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                                (iid, name, "", ""))
            else:
                c["processed"] += 1
            if size:
                self.bytes_real += int(size)
            if self._tally is not None:
                from .scan_totals import category
                self._tally.entry(category(vpath, None, None, None, ctx.get("volume_id"), stream), size)
        if deleted:
            c["deleted"] += 1
        self._fs_meta(iid, e, ctx, deleted, stream, path, is_dir)
        return iid

    def _fs_meta(self, iid, e, ctx, deleted, stream, path, is_dir):
        ids = getattr(e, "ids", None) or {}
        times = getattr(e, "times", None) or {}
        attrs = getattr(e, "attributes", None)
        if attrs is not None and not isinstance(attrs, (int, str)):
            attrs = json.dumps(list(attrs), default=str)
        loc = None
        if not is_dir and not getattr(e, "virtual", False) and not (getattr(e, "link_target", None) and not stream):
            lf = getattr(e, "locator_for", None)
            loc = lf(stream) if callable(lf) else getattr(e, "locator", None)
            if loc is not None:
                loc = dict(loc)
                if stream:
                    loc["stream"] = stream
                loc = json.dumps(loc, default=str)
        note = getattr(e, "note", None)
        alloc = getattr(e, "allocated", None)
        res = getattr(e, "resident", None)
        self.db.execute(
            "INSERT OR REPLACE INTO fs_meta(item_id, volume_id, fs_type, allocated, deleted, mft_entry, mft_sequence, "
            "inode, parent_ref, attributes, owner_sid, resident, fn_created, fn_modified, fn_accessed, fn_changed, "
            "changed, stream, fs_path, locator, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (iid, ctx["volume_id"], ctx["fs_type"], None if alloc is None else int(bool(alloc)), int(deleted),
             ids.get("mft_entry"), ids.get("mft_sequence"), ids.get("inode"), ids.get("parent_ref"), attrs,
             getattr(e, "owner_sid", None), None if res is None else int(bool(res)), times.get("fn_created"),
             times.get("fn_modified"), times.get("fn_accessed"), times.get("fn_changed"), times.get("changed"),
             stream, path, loc, note if isinstance(note, str) else None))

    def _name_type(self, name: str) -> dict:
        ext = file_ext(name)
        ti = self._cat_cache.get(ext)
        if ti is None:
            ti = placeholder_typeinfo(name)
            if len(self._cat_cache) < 5000:
                self._cat_cache[ext] = ti
        return ti

    # ---------------------------------------------------------- process
    def process(self):
        db = self.db
        self._rollback_partial()
        rows = db.execute(
            "SELECT i.id, i.name, i.vpath, i.size, i.sha256, i.status, json_extract(i.meta, '$.processing') AS proc, "
            "json_extract(i.meta, '$.listed_reason') AS lreason, "
            "f.locator, f.note FROM items i JOIN fs_meta f ON f.item_id=i.id WHERE i.evidence_id=? AND i.archive_depth=0 "
            "AND i.is_dir=0 AND f.locator IS NOT NULL AND i.sha256 IS NULL AND i.status='ok' ORDER BY i.id",
            (self.ev_id,)).fetchall()
        n_hash = n_full = 0
        for r in rows:
            listed = r["proc"] == "listed_only"
            if listed and not self.hash_listed:
                continue
            if listed and self.targeted is not None and r["lreason"] == "targeted processing: not selected":
                continue                                  # targeted processing: content not read (targeted.py)
            loc = json.loads(r["locator"])
            job = self._new_task(r["id"], r["name"], r["vpath"], 0, real=True)
            t = job["task"]
            t["locator"] = loc
            if r["note"]:
                job["meta"]["fs_note"] = r["note"]
            t["return_native"] = self.opts["store_natives_profile"] == "all" or (
                not listed and self.opts["store_natives_profile"] == "user")
            if listed:
                t["mode"] = "hash"
                job["meta"]["listed"] = True
                n_hash += 1
            else:
                n_full += 1
            self.pending.append(job)
        skipped = db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND archive_depth=0 AND is_dir=0 "
                             "AND (sha256 IS NOT NULL OR status<>'ok')", (self.ev_id,)).fetchone()[0]
        if self.resumed:
            self.note(f"ev{self.ev_id} resume: {skipped} items already complete, {n_full + n_hash} to do")
        self.note(f"ev{self.ev_id} process: {n_full} items to process, {n_hash} listed-only items to hash",
                  echo=False)
        self.real_tasks = []
        super().process()

    def _rollback_partial(self):
        """Resume: top-level items whose container expansion did not finish are rolled back and redone."""
        if not self.resumed:
            return
        db = self.db
        tops: set[str] = set()
        for (vp,) in db.execute("SELECT vpath FROM items WHERE evidence_id=? AND archive_depth>0 AND is_dir=0 "
                                "AND sha256 IS NULL AND status='ok'", (self.ev_id,)):
            tops.add(vp.split("!/", 1)[0])
        if not tops:
            return
        n_desc = 0
        for vp in sorted(tops):
            top = db.execute("SELECT id FROM items WHERE vpath=?", (vp,)).fetchone()
            if top is None:
                continue
            desc = [r[0] for r in db.execute("SELECT id FROM items WHERE vpath>=? AND vpath<?",
                                             (vp + "!/", vp + "!0"))]
            n_desc += len(desc)
            purge_items(db, desc, delete_rows=True)
            purge_items(db, [top[0]], delete_rows=False)
            db.execute("UPDATE items SET sha256=NULL, md5=NULL, sha1=NULL, stored=0, status='ok', status_detail=NULL, "
                       "is_container=0, text_len=0, meta=NULL WHERE id=?", (top[0],))
        self.note(f"ev{self.ev_id} resume: {len(tops)} partially expanded containers rolled back "
                  f"({n_desc} nested items) and redone")
        db.commit()

    # ---------------------------------------------------------- results
    def handle(self, job: dict, res: dict):
        if not job["meta"].get("listed"):
            super().handle(job, res)
            if (job["task"].get("locator") or {}).get("kind") == "carved" or self.profile == "full_carve" \
                    or self.params.get("carve"):
                from .carve_ingest import after_handle
                after_handle(self, job, res)
            if (job["task"].get("locator") or {}).get("kind") == "metacarved":
                from .recovery_ingest import after_handle as _mc_after_handle
                _mc_after_handle(self, job, res)
            note = job["meta"].get("fs_note")
            if note:   # e.g. deleted content recovered assuming contiguous clusters / unreadable data runs
                iid = job["task"]["item_id"]
                r = self.db.execute("SELECT meta FROM items WHERE id=?", (iid,)).fetchone()
                try:
                    m = json.loads(r[0]) if r and r[0] else {}
                except (TypeError, ValueError):
                    m = {}
                if isinstance(m, dict):
                    m["support_note"] = note
                    self.db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(m, default=str), iid))
            return
        task = job["task"]
        iid = task["item_id"]
        self.done += 1
        try:
            if res.get("sha256") is None:
                self.n_errors += 1
                d = str(res.get("error") or "could not read the item to hash it")[:1000]
                self.item_warning("error", job["meta"]["vpath"], d)
                self.db.execute("UPDATE items SET status='error', status_detail=? WHERE id=?", (d, iid))
                return
            stored = store_native(self, task, res, res["sha256"], file_ext(task["name"]), listed=True)
            self.bytes_done += res.get("size") or 0
            self.bytes_real_done += res.get("size") or 0
            self.db.execute("UPDATE items SET size=?, md5=?, sha1=?, sha256=?, stored=? WHERE id=?",
                            (res["size"], res["md5"], res["sha1"], res["sha256"], stored, iid))
        finally:
            task["data"] = None
            res.pop("native", None)
            self._uncommitted += 1

    def finish_evidence(self, status: str):
        super().finish_evidence(status)
        if status == "done":
            c = dict(self.counts)
            c["listed_only_total"] = self.db.execute(
                "SELECT COUNT(*) FROM items WHERE evidence_id=? AND json_extract(meta, '$.processing')='listed_only'",
                (self.ev_id,)).fetchone()[0]
            c["deleted_total"] = self.db.execute(
                "SELECT COUNT(*) FROM fs_meta f JOIN items i ON i.id=f.item_id WHERE i.evidence_id=? AND f.deleted=1",
                (self.ev_id,)).fetchone()[0]
            c["resumed"] = self.resumed
            c["profile"] = self.profile
            notes = json.loads(self.db.execute("SELECT notes FROM evidence_image WHERE evidence_id=?",
                                               (self.ev_id,)).fetchone()[0] or "{}") or {}
            notes["scan"] = c
            self.db.execute("UPDATE evidence_image SET notes=? WHERE evidence_id=?", (json.dumps(notes), self.ev_id))
            self.case.audit("image.ingest", actor=self.actor, target=f"ev{self.ev_id}", detail=c)


def _variant(base_vp: str, n: int, deleted: bool, stream) -> str:
    if deleted:
        return f"{base_vp} [deleted{'' if n == 2 else ' ' + str(n - 1)}]"
    return f"{base_vp} ({n})"


def purge_items(db, ids: list[int], delete_rows: bool) -> None:
    """Remove derived rows (and optionally the items) for ids - used to redo a partially processed container."""
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        q = ",".join("?" * len(part))
        stmts = [
            (f"DELETE FROM finding_links WHERE item_id IN ({q}) OR artifact_id IN (SELECT id FROM artifacts WHERE "
             f"item_id IN ({q}))", 2),
            (f"DELETE FROM findings WHERE item_id IN ({q}) OR artifact_id IN (SELECT id FROM artifacts WHERE "
             f"item_id IN ({q}))", 2),
            (f"DELETE FROM hash_hits WHERE item_id IN ({q})", 1),
            (f"DELETE FROM keyword_hits WHERE item_id IN ({q})", 1),
            (f"DELETE FROM entity_hits WHERE item_id IN ({q})", 1),
            (f"DELETE FROM comms WHERE item_id IN ({q})", 1),
            (f"DELETE FROM fts_artifacts WHERE rowid IN (SELECT id FROM artifacts WHERE item_id IN ({q}))", 1),
            (f"DELETE FROM artifacts WHERE item_id IN ({q})", 1),
            (f"DELETE FROM emails WHERE item_id IN ({q})", 1),
            (f"DELETE FROM fts_items WHERE rowid IN ({q})", 1),
            (f"DELETE FROM sig_analysis WHERE item_id IN ({q})", 1),
        ]
        if delete_rows:
            stmts += [(f"DELETE FROM item_tags WHERE item_id IN ({q})", 1),
                      (f"DELETE FROM fs_meta WHERE item_id IN ({q})", 1),
                      (f"DELETE FROM recovery_status WHERE item_id IN ({q})", 1),
                      (f"DELETE FROM items WHERE id IN ({q})", 1)]
        for sql, k in stmts:
            try:
                db.execute(sql, part * k)
            except sqlite3.OperationalError:
                pass


# ======================================================================
# verification job (jobs.kind='image_verify'; runs in its own process, parallel to processing)
# ======================================================================
def create_verify_job(case, ev_id: int, actor: str | None, commit: bool = True) -> int:
    if not is_image_evidence(case.db, ev_id):
        raise ValueError(f"evidence {ev_id} is not a disk image")
    r = case.db.execute(f"SELECT id FROM jobs WHERE kind='{VERIFY_KIND}' AND status IN ('queued','running') AND "
                        f"json_extract(params, '$.evidence_id')=?", (ev_id,)).fetchone()
    if r:
        return r[0]
    cur = case.db.execute("INSERT INTO jobs(kind, status, params) VALUES (?, 'queued', ?)",
                          (VERIFY_KIND, json.dumps({"evidence_id": ev_id, "actor": actor})))
    case.audit("image.verify.request", actor=actor, target=f"ev{ev_id}", detail={"job_id": cur.lastrowid})
    if commit:
        case.db.commit()
    return cur.lastrowid


def queued_verify_jobs(db, ev_id: int | None = None) -> list[int]:
    sql = f"SELECT id FROM jobs WHERE kind='{VERIFY_KIND}' AND status='queued' AND pid IS NULL"
    a: tuple = ()
    if ev_id is not None:
        sql += " AND json_extract(params, '$.evidence_id')=?"
        a = (ev_id,)
    return [r[0] for r in db.execute(sql, a)]


def run_verify(case_path: str, job_id: int) -> dict:
    """Full-media re-hash compared with the stored acquisition hash. Never touches item data."""
    from analyser.core.case import Case
    case = Case(case_path)
    try:
        db = case.db
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        params = json.loads(job["params"] or "{}")
        ev_id = int(params["evidence_id"])
        actor = params.get("actor")
        if job["status"] == "cancelled":
            return {"status": "cancelled"}
        row = db.execute("SELECT * FROM evidence_image WHERE evidence_id=?", (ev_id,)).fetchone()
        ev = db.execute("SELECT options FROM evidence WHERE id=?", (ev_id,)).fetchone()
        opts = normalise_options(json.loads(ev["options"] or "{}") if ev else {})
        t0 = time.time()
        case.job_update(job_id, status="running", phase="hashing", pid=os.getpid(), started_at=t0, done=0,
                        total=row["media_size"] or 0, message="Re-hashing the full media")
        db.execute("UPDATE evidence_image SET verify_status='running' WHERE evidence_id=?", (ev_id,))
        db.commit()
        acq = json.loads(row["acquisition"] or "{}") or {}
        stored = stored_hashes(acq)
        last = [0.0, 0.0]
        cancelled = [False]

        def is_cancelled() -> bool:
            now = time.monotonic()
            if now - last[1] >= 1.0:
                last[1] = now
                try:
                    st = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
                    cancelled[0] = bool(st and st[0] == "cancelled")
                except sqlite3.OperationalError:
                    pass
            return cancelled[0]

        def progress(done=None, total=None, *a, **kw):
            """done/total = bytes hashed / media size (as the engine reports them)."""
            now = time.monotonic()
            final = isinstance(done, (int, float)) and isinstance(total, (int, float)) and done >= total
            if now - last[0] < 1.0 and not final:
                return
            last[0] = now
            if is_cancelled():
                raise Cancelled()
            if isinstance(done, (int, float)):
                f = {"done": int(done)}
                if isinstance(total, (int, float)) and total > 0:
                    f["total"] = int(total)
                try:
                    case.job_update(job_id, **f)
                except sqlite3.OperationalError:
                    pass

        result = {"job_id": job_id, "started_at": t0, "stored": stored, "algorithms": None}
        try:
            img = open_image(row["image_path"], opts)
            try:
                algos = tuple(a for a in ("md5", "sha1", "sha256") if a in stored) or ("md5", "sha1", "sha256")
                result["algorithms"] = list(algos)
                try:
                    raw = img.hash_stream(algos=algos, progress=progress, cancel=is_cancelled) or {}
                except TypeError:   # implementations without the cancel keyword
                    raw = img.hash_stream(algos=algos, progress=progress) or {}
            finally:
                _close(img)
            if cancelled[0]:
                raise Cancelled()
            computed = {k.lower(): (v.hex() if isinstance(v, (bytes, bytearray)) else str(v)).lower()
                        for k, v in raw.items() if k.lower() in ("md5", "sha1", "sha256") and v}
            result["computed"] = computed
            for k in ("bytes", "read_errors", "complete"):
                if k in raw:
                    result[k] = raw[k] if k != "read_errors" else list(raw[k] or [])[:200]
            per = {a: computed.get(a) == stored[a] for a in stored if a in computed}
            result["per_algorithm"] = per
            if not stored:
                status = "no_stored_hash"
            elif not per:
                status, result["error"] = "error", "no comparable hash was computed"
            else:
                status = "match" if all(per.values()) else "mismatch"
        except Exception as e:  # noqa: BLE001
            if not (isinstance(e, Cancelled) or type(e).__name__ == "OperationCancelled" or cancelled[0]):
                status = "error"
                result["error"] = f"{type(e).__name__}: {e}"
                result["traceback"] = traceback.format_exc()[-2000:]
            else:
                status = "cancelled"
        if status == "cancelled":
            db.execute("UPDATE evidence_image SET verify_status='not_run' WHERE evidence_id=?", (ev_id,))
            case.job_update(job_id, commit=False, finished_at=time.time(), message="Cancelled by user")
            case.audit("image.verify.cancelled", actor=actor, target=f"ev{ev_id}", detail={"job_id": job_id})
            db.commit()
            return {"status": "cancelled"}
        result["finished_at"] = time.time()
        result["seconds"] = round(result["finished_at"] - t0, 2)
        result["status"] = status
        db.execute("UPDATE evidence_image SET verify_status=?, verify_result=? WHERE evidence_id=?",
                   (status, json.dumps(result), ev_id))
        audit = {k: v for k, v in result.items() if k != "traceback"}
        case.audit("image.verify", actor=actor, target=f"ev{ev_id}", detail=audit)
        msg = {"match": "Image hash verified: matches the acquisition hash",
               "mismatch": "IMAGE HASH MISMATCH: computed hash differs from the acquisition hash",
               "no_stored_hash": "Image re-hashed; no stored acquisition hash to compare with",
               "error": f"Verification failed: {result.get('error')}"}[status]
        fin = {}
        if status != "error":   # the whole media was hashed: done == total (bytes)
            total = int(result.get("bytes") or row["media_size"] or 0)
            fin = {"done": total, "total": total}
        case.job_update(job_id, commit=False, status="failed" if status == "error" else "done", phase="done",
                        finished_at=time.time(), message=msg, result={k: v for k, v in result.items()}, **fin)
        db.commit()
        log(f"ev{ev_id} image verification: {status}")
        return result
    finally:
        case.close()
