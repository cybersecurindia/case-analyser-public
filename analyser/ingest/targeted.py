"""Targeted processing (ingest option ``targeted_modules``): analyse only what a question needs.

The examiner adds a disk image / folder / mobile extraction and ticks one module (first module: "Remote access &
file transfers"). Instead of the whole pipeline:

  * disk images   every file-system entry (allocated, deleted, orphaned, ADS, VSS volumes when included) is still
                  walked and recorded with its METADATA (name, path, size, MACB times, MFT / inode ids, deleted flag)
                  - this is cheap and the correlation needs it (a transferred file is matched by name / size / path).
                  CONTENT is read, hashed and analysed only for entries matching the selected modules' path patterns
                  (analyser/ingest/targeted_modules/); every other entry is ``listed_only`` with
                  ``listed_reason = "targeted processing: not selected"`` and ``content_hashed = false``.
  * folders and   top-level container files (UFDR / CLBX / ZIP / TAR / ADB / Oxygen / iTunes Manifest ...) are hashed
    mobile        and expanded as usual; their members are hashed and stored (they were extracted anyway) but only
    extractions   members matching the patterns are analysed (logical paths). Loose non-matching files are listed
                  with metadata only (not read, not hashed).
  * finalise      only the feature hooks the modules declare plus the mandatory integrity / audit steps run
                  (MANDATORY_HOOKS); OCR, thumbnails, entity extraction, transcription, translation, two-phase deep
                  processing and carving are off unless a module needs them.

Everything is recorded: the ``ingest.targeted`` audit entry (modules, versions, pattern count and sources), the
processing report, the exception report (class "Excluded by a processing rule"), the exhibit details and the
Remote access annex header (``annex_header``).

"Process fully" (``create_upgrade_job``) runs the remaining work later: disk images re-classify the targeted-listed
entries with the evidence's normal image profile and process only items without results (nothing is re-walked, no
item is created twice, ids / tags / findings stay); folders and extractions analyse the listed items from the source
folder (loose files) or from the case store (container members). Afterwards the evidence is a normal, fully
processed evidence; the history is kept in ``evidence.options.targeted_history``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from .options import file_ext, fs_path

REASON = "targeted processing: not selected"
PARAM_UPGRADE = "targeted_upgrade"
OPTION = "targeted_modules"
# finalise hooks that always run (integrity, audit, hash matching, time correctness, user rules)
MANDATORY_HOOKS = frozenset({"hashsets", "recovery", "timezones", "automation", "artifact_tags", "os_artifacts"})
# heavy steps switched off in targeted mode unless a module declares it needs them
_NEED_OPTS = {"ocr": ("ocr", "ocr_images"), "thumbnails": ("thumbnails",), "entities": ("extract_entities",),
              "transcribe": ("transcribe",), "translate": ("translate",)}
# top-level files of folder / file evidence that are evidence CONTAINERS: always expanded (members are then filtered)
CONTAINER_EXT = {"ufdr", "ufd", "ufdx", "clbx", "zip", "tar", "tgz", "gz", "7z", "rar", "ab", "ofb", "ofbx", "ofbr",
                 "ad1", "l01", "lx01", "backup", "bak", "dar"}
CONTAINER_NAMES = {"manifest.plist", "manifest.db", "manifest.mbdb", "info.plist", "status.plist", "info.xml",
                   "backupfiles1.db"}
FS_PLATFORMS = {"ntfs": ("windows",), "apfs": ("macos", "ios"), "hfs": ("macos", "ios"),
                "ext": ("linux", "android"), "f2fs": ("android",)}
_SPECIAL = {"retry", "reprocess", "reparse", "deep", "refine", "carve", PARAM_UPGRADE}
# listing of disk images (option ``targeted_listing``): 'quick' = quick triage - every file-system entry goes into the
# compact fs_index table (schema_fs_index.sql) and only pattern matches become case items; 'full' = every entry is a
# case item (listed_only). Modules in QUICK_DEFAULT use 'quick' unless the examiner asks for the full file listing.
LISTING_OPTION = "targeted_listing"
LISTINGS = ("quick", "full")
QUICK_DEFAULT = frozenset({"remote_access"})
QUICK_FS = frozenset({"ntfs"})          # file systems listed in quick mode; others use the full listing (walk)
INDEX_NOTE = "file-system listing only (content not examined)"
LISTING_LABEL = {"quick": "quick triage (file-table listing; only matching files became case items)",
                 "full": "full file listing (every file is a case item)"}


# ============================================================================== modules / options
def modules():
    from .targeted_modules import all_modules
    return all_modules()


def requested(opts: dict | None) -> list[str] | None:
    """Module ids of the targeted_modules option (None = full processing). Unknown ids are dropped here; the
    API validates them at add time (validate())."""
    v = (opts or {}).get(OPTION)
    if v in (None, "", False):
        return None
    if isinstance(v, str):
        v = v.replace(";", ",").split(",")
    if not isinstance(v, (list, tuple, set)):
        return None
    ids = sorted({str(x).strip() for x in v if x is not None and str(x).strip()})
    known = modules()
    ids = [i for i in ids if i in known]
    return ids or None


def listing_mode(opts: dict | None) -> str | None:
    """'quick' | 'full' for a targeted ingest (None = full processing). Explicit option first, else the modules'
    default ('quick' for remote_access)."""
    ids = requested(opts)
    if not ids:
        return None
    v = str((opts or {}).get(LISTING_OPTION) or "").strip().lower()
    if v in LISTINGS:
        return v
    return "quick" if any(i in QUICK_DEFAULT for i in ids) else "full"


def listing_text(opts: dict | None) -> str | None:
    """Listing mode in words for reports (None when not targeted)."""
    o = opts or {}
    if not requested(o):
        return None
    used = (o.get("targeted_result") or {}).get("listing") if isinstance(o.get("targeted_result"), dict) else None
    return LISTING_LABEL.get(used or listing_mode(o))


def validate(opts: dict | None) -> None:
    lv = (opts or {}).get(LISTING_OPTION)
    if lv not in (None, "") and str(lv).strip().lower() not in LISTINGS:
        raise ValueError(f"targeted_listing must be one of {', '.join(LISTINGS)}")
    v = (opts or {}).get(OPTION)
    if v in (None, "", False):
        return
    if isinstance(v, str):
        v = v.replace(";", ",").split(",")
    if not isinstance(v, (list, tuple, set)) or not v:
        raise ValueError("targeted_modules must be a list of module ids")
    known = modules()
    bad = [str(x) for x in v if str(x).strip() not in known]
    if bad:
        raise ValueError(f"unknown targeted module(s): {', '.join(bad)}; known: {', '.join(sorted(known))}")


def module_info(ids) -> list[dict]:
    known = modules()
    return [{"id": i, "label": known[i].label, "short": known[i].short or known[i].label,
             "version": known[i].version} for i in ids if i in known]


def scope_text(opts: dict | None) -> str | None:
    """'Targeted: Remote access' for reports / evidence rows; None for full processing."""
    ids = requested(opts)
    if ids:
        txt = "Targeted: " + ", ".join(m["short"] for m in module_info(ids))
        tr = (opts or {}).get("targeted_result")
        return txt + (" (quick triage)" if isinstance(tr, dict) and tr.get("listing") == "quick" else "")
    up = (opts or {}).get("targeted_upgrade")
    if isinstance(up, dict) and up.get("status") not in (None, "done"):
        return "Targeted, upgrade to full processing " + str(up.get("status"))
    return None


def history_text(opts: dict | None) -> str | None:
    h = (opts or {}).get("targeted_history")
    if not isinstance(h, list) or not h:
        return None
    last = h[-1]
    mods = ", ".join(m.get("short") or m.get("id") for m in last.get("modules") or [])
    return f"First processed as targeted ({mods}); upgraded to full processing (job #{last.get('upgrade_job')})"


def public_modules() -> list[dict]:
    out = []
    for m in modules().values():
        plats = sorted({p.platform for p in m.path_patterns})
        out.append({"id": m.id, "label": m.label, "short": m.short or m.label, "description": m.description,
                    "examples": m.examples, "version": m.version, "patterns": len(m.path_patterns),
                    "platforms": plats, "features": list(m.features), "artifact_types": list(m.artifact_types),
                    "needs": sorted(m.needs), "pattern_sources": list(m.pattern_sources),
                    "skipped": skipped_steps([m.id])})
    return out


def skipped_steps(ids) -> list[str]:
    needs = set()
    for m in (modules()[i] for i in ids if i in modules()):
        needs |= set(m.needs)
    out = ["Content of files that do not match the module (listed with name, path, size and times only — not read, "
           "not hashed)"]
    if "ocr" not in needs:
        out.append("OCR")
    if "thumbnails" not in needs:
        out.append("Thumbnails")
    if "entities" not in needs:
        out.append("Entity extraction")
    out += ["Speech-to-text and translation", "File carving and metadata carving",
            "Feature steps not needed by the module (faces, pictures, threat scans, intel …)"]
    return out


# ============================================================================== matching
def _glob_rx(g: str) -> str:
    g = g.replace("\\", "/").strip().strip("/").lower()
    out, i = [], 0
    while i < len(g):
        c = g[i]
        if g.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif g.startswith("/**", i) and i + 3 == len(g):
            out.append("(?:/.*)?")
            i += 3
        elif g.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return "(?:^|/)" + "".join(out) + "$"


def norm_path(p: str) -> str:
    p = (p or "").replace("\\", "/").replace("!/", "/").lower()
    while "//" in p:
        p = p.replace("//", "/")
    return p if p.startswith("/") else "/" + p


_COMMON_SEGS = {"users", "appdata", "roaming", "local", "windows", "system32", "syswow64", "programdata", "data",
                "library", "home", "var", "private", "mobile", "media", "0", "logs", "log", "config", "sdcard",
                "android", "apps", "user", "user_de", "databases", "files", "application support", "preferences",
                "microsoft", "winevt", "etc", "opt", "root", "containers", "system", "system_ce", "share", ".local",
                ".config", "packages", "recent", "documents", "downloads", "desktop", "pictures", "videos", "music",
                "program files", "program files (x86)", "temp", "tmp", "public", "default", "common files"}


class Selector:
    """Compiled path patterns of the selected modules, one alternation per platform set (cached)."""

    def __init__(self, ids: list[str]):
        known = modules()
        self.ids = [i for i in ids if i in known]
        self.mods = [known[i] for i in self.ids]
        self.needs = set().union(*[set(m.needs) for m in self.mods]) if self.mods else set()
        self.features = set().union(*[set(m.features) for m in self.mods]) if self.mods else set()
        self.patterns = [p for m in self.mods for p in m.path_patterns]
        self._rx: dict[tuple, object] = {}
        self._dcache: dict = {}
        self.inherit: set[int] = set()       # items whose descendants are analysed (the item itself matched)
        self.listing = "full"                 # 'quick' | 'full' (attach(); LISTING_OPTION)
        self.counts = {"selected": 0, "listed": 0, "members_selected": 0, "members_listed": 0,
                       "containers_expanded": 0, "index_only": 0, "indexed": 0}

    def _compiled(self, plats: tuple | None):
        """Index for a platform set: patterns keyed by their most distinctive literal path segment, by the
        extension of a '*.ext' last segment, or by the first 3 characters of a 'prefix*' segment; patterns with no
        usable key are always tested. A path then tests only the few patterns whose key it contains (1M paths in
        seconds instead of minutes with one big alternation)."""
        k = plats or ("*",)
        ix = self._rx.get(k)
        if ix is None:
            pats = [p for p in self.patterns if plats is None or p.platform in plats or p.platform == "any"]
            lit: dict[str, list] = {}
            ext: dict[str, list] = {}
            pre: dict[str, list] = {}
            always: list = []
            for p in pats:
                rx = re.compile(_glob_rx(p.glob))
                segs = [x for x in p.glob.replace("\\", "/").strip("/").lower().split("/") if x and x != "**"]
                lits = [x for x in segs if not any(c in x for c in "*?")]
                prefs = [x.split("*")[0].split("?")[0] for x in segs if any(c in x for c in "*?")]
                prefs = [x for x in prefs if len(x) >= 3]
                if lits:
                    key = max(lits, key=lambda x: (x not in _COMMON_SEGS, len(x)))
                    if key not in _COMMON_SEGS or not prefs:
                        lit.setdefault(key, []).append(rx)
                        continue
                    # only common folder names are literal ('users/*/ntuser.dat.log*'): the file-name prefix is
                    # far more selective (same result, a required part of the path either way)
                    pre.setdefault(max(prefs, key=len)[:3], []).append(rx)
                    continue
                last = segs[-1] if segs else ""
                m = re.fullmatch(r"\*\.([^*?/]+)", last)
                if m:
                    ext.setdefault(m.group(1), []).append(rx)
                    continue
                if prefs:
                    pre.setdefault(max(prefs, key=len)[:3], []).append(rx)
                else:
                    always.append(rx)
            ix = self._rx[k] = (lit, ext, pre, always)
        return ix

    def match(self, path: str, fs_type: str | None = None) -> bool:
        plats = FS_PLATFORMS.get((fs_type or "").lower()) if fs_type else None
        ix = self._compiled(plats)
        lit, ext, pre, always = ix
        p = norm_path(path)
        d, _sl, last = p.rpartition("/")
        # candidates of the folder part are the same for every file of a folder: cached per folder (quick triage
        # tests ~1M paths; same candidate set as testing every segment, so the result is identical)
        dk = (id(ix), d)
        dc = self._dcache.get(dk)
        if dc is None:
            dc = []
            for sg in d.split("/"):
                if sg:
                    c = lit.get(sg)
                    if c:
                        dc += c
                    c = pre.get(sg[:3])
                    if c:
                        dc += c
            if len(self._dcache) > 65_536:
                self._dcache.clear()
            self._dcache[dk] = dc
        cands = always + dc if always else list(dc)
        if last:
            c = lit.get(last)
            if c:
                cands += c
            c = pre.get(last[:3])
            if c:
                cands += c
            if "." in last:
                for e in (last.rsplit(".", 1)[-1], last.split(".", 1)[-1]):
                    c = ext.get(e)
                    if c:
                        cands += c
        return any(rx.search(p) for rx in cands) if cands else False

    def which(self, path: str) -> list[str]:
        """Descriptions of the patterns that match (item detail / tests)."""
        p = norm_path(path)
        return [x.description or x.glob for x in self.patterns if re.search(_glob_rx(x.glob), p)]

    def audit_detail(self) -> dict:
        return {"modules": module_info(self.ids), "patterns": len(self.patterns),
                "pattern_sources": sorted({s for m in self.mods for s in m.pattern_sources}),
                "features": sorted(self.features), "mandatory_hooks": sorted(MANDATORY_HOOKS),
                "needs": sorted(self.needs), "reason": REASON, "listing": self.listing,
                "listing_text": LISTING_LABEL.get(self.listing)}


def attach(ing) -> Selector | None:
    """Called from Ingestor.__init__: a Selector when this ingest is targeted (and opts adjusted), else None."""
    params = getattr(ing, "params", None) or {}
    if any(k in params for k in _SPECIAL):
        return None
    ids = requested(getattr(ing, "opts", None))
    if not ids:
        return None
    sel = Selector(ids)
    sel.listing = listing_mode(ing.opts) or "full"
    o = dict(ing.opts)
    for need, keys in _NEED_OPTS.items():
        if need not in sel.needs:
            for k in keys:
                o[k] = False
    o["two_phase"] = False
    # the metadata walk of a targeted ingest is the long part: commit in bigger batches so the writer gap after each
    # commit (job.py WRITER_GAP_S, kept for API writers) costs ~5% of the walk instead of ~45%
    ing.commit_every_n = 10_000
    ing.commit_every_s = 3.0
    o["mode"] = "all" if o.get("mode") != "new_only" else "new_only"
    ing.opts = o
    return sel


def announce(ing) -> None:
    """Audit + log line at the start of a targeted ingest (called from process())."""
    sel = getattr(ing, "targeted", None)
    if sel is None or getattr(ing, "_tgt_announced", False):
        return
    ing._tgt_announced = True
    ing.case.audit("ingest.targeted", actor=ing.actor, target=f"ev{ing.ev_id}",
                   detail={"job_id": ing.job_id, **sel.audit_detail()})
    ing.note(f"ev{ing.ev_id}: targeted processing - " + ", ".join(m.label for m in sel.mods)
             + f" ({len(sel.patterns)} path patterns); other files are listed with metadata only"
             + (f"; listing: {LISTING_LABEL[sel.listing]}" if getattr(ing, "image_path", None) else ""), echo=False)


# ============================================================================== disk images
def image_listed_reason(ing, path: str, fs_type: str | None, cls: str, link) -> str | None:
    """Targeted decision for one image entry (replaces the profile decision). None = process the content."""
    sel = ing.targeted
    if link:
        return None
    if sel.match(path, fs_type):
        sel.counts["selected"] += 1
        return None
    sel.counts["listed"] += 1
    return REASON


def listed_meta(extra: dict | None = None) -> dict:
    m = {"processing": "listed_only", "listed_reason": REASON, "profile": "targeted", "content_hashed": False,
         "hash_note": "content not read or hashed (targeted processing)"}
    if extra:
        m.update(extra)
    return m


# ============================================================================== quick triage listing
_IDX_INS = ("INSERT INTO fs_index(evidence_id, volume, path, name_lower, size, is_dir, deleted, ctime, mtime, atime, "
            "btime, fn_btime, mft_ref, mft_seq, parent_ref, item_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
_IDX_BATCH = 20_000


def quick_volume(ing, ctx) -> bool:
    """True when this volume of a targeted image ingest is listed in quick mode (fs_index)."""
    sel = getattr(ing, "targeted", None)
    return sel is not None and sel.listing == "quick" and str(ctx.get("fs_type") or "").lower() in QUICK_FS


def listing_entries(fs):
    """The listing source of a quick walk: the file system's own walk. For NTFS this is the sequential $MFT reader
    when the engine provides it (analyser/image/filesystems/ntfs_mft.py, default NTFS walk), else libfsntfs.
    Returns (iterator, words for the progress line, expected source 'mft' | 'walk')."""
    mft = getattr(fs, "fs_type", "") == "ntfs"
    if mft:
        try:
            from analyser.image.filesystems.ntfs_mft import walk_mode
            mft = walk_mode() != "libfsntfs"
        except Exception:  # noqa: BLE001 - older engine: directory walk
            mft = False
    words = "Reading file table (MFT)" if mft else "Listing file system"
    return fs.walk(include_deleted=True), words, "mft" if mft else "walk"


def quick_walk(ing, fs, ctx) -> dict:
    """Quick triage of one volume: every entry (allocated, deleted, orphaned) is written to fs_index in bulk; only
    entries matching the module patterns (or having a matching ADS) become case items, created exactly as in the
    full listing (same vpaths, fs_meta, decisions), with their folder chain. Returns counts for the scan record."""
    if getattr(fs, "on_walk_progress", None) is None:      # $MFT pass 1 progress + cancel (normally set already by
        hook = getattr(ing, "walk_progress_hook", None)     # ImageIngestor._scan_volume for both listing modes)
        if hook is not None:
            hook(fs)
    ev, vol = ing.ev_id, ctx["volume_id"]
    ing.db.execute("DELETE FROM fs_index WHERE evidence_id=? AND volume=?", (ev, vol))     # resume: rebuilt
    ing.db.execute("DROP INDEX IF EXISTS ix_fs_index_name")   # bulk load without index maintenance; rebuilt below
    # bulk load: commits are time-based (every 5 s, each followed by the writer gap for API writers) instead of
    # every 10,000 rows - the gap after each commit would otherwise cost ~20% of the listing time
    keep_n, keep_s = getattr(ing, "commit_every_n", None), getattr(ing, "commit_every_s", None)
    ing.commit_every_n, ing.commit_every_s = 1 << 40, 5.0
    try:
        return _quick_listing(ing, fs, ctx)
    finally:
        for k, v in (("commit_every_n", keep_n), ("commit_every_s", keep_s)):
            if v is None:
                ing.__dict__.pop(k, None)     # job.py defaults apply again
            else:
                setattr(ing, k, v)


def _quick_listing(ing, fs, ctx) -> dict:
    from .image_ingest import ORPHAN_FOLDER
    sel = ing.targeted
    db = ing.db
    ev, vol, fst = ing.ev_id, ctx["volume_id"], ctx.get("fs_type")
    match = sel.match
    dirs = ctx["dirs"]
    orphan_root = "/" + ORPHAN_FOLDER
    rows: list[tuple] = []
    n = n_items = n_del = 0
    created_dirs: set[str] = set()
    t0 = time.monotonic()
    it, words, src = listing_entries(fs)

    def flush():
        if rows:
            db.executemany(_IDX_INS, rows)
            rows.clear()
            ing.commit()

    for e in it:
        n += 1
        path = (e.path or "").replace("\\", "/").rstrip("/")
        is_dir = bool(e.is_dir)
        virtual = bool(getattr(e, "virtual", False))
        if not path or (virtual and is_dir):
            continue                    # the root itself / the engine's virtual orphan folder
        name = e.name or path.rsplit("/", 1)[-1]
        deleted = bool(e.deleted)
        hit = False
        if not is_dir:
            hit = virtual or match(path, fst)
            if not hit and e.streams:
                hit = any(s and match(f"{path}:{s}", fst) for s in e.streams)
        iid = None
        if hit:
            parent = path.rsplit("/", 1)[0] or "/"
            if parent not in dirs:
                if parent == orphan_root or parent.startswith(orphan_root + "/"):
                    dirs[orphan_root] = ing._orphan_dir(ctx)     # the same folder the full listing uses
                if parent not in dirs:                           # live or deleted folder chain of the match
                    before = len(dirs)
                    ing._ensure_dir(parent, ctx)
                    if len(dirs) != before:
                        created_dirs.update(_chain(parent))
            iid = ing._scan_entry(e, ctx)
            if iid is not None:
                n_items += 1
        elif not is_dir:
            sel.counts["index_only"] += 1
        if deleted:
            n_del += 1
        t = e.times or {}
        ids = e.ids or {}
        rows.append((ev, vol, path, name.lower(), None if is_dir else e.size, int(is_dir), int(deleted),
                     t.get("changed"), t.get("modified"), t.get("accessed"), t.get("created"), t.get("fn_created"),
                     ids.get("mft_entry"), ids.get("mft_sequence"), ids.get("parent_ref"), iid))
        if len(rows) >= _IDX_BATCH:
            flush()
        if not n & 4095:
            ing.done = ing.total = n
            rate = n / max(time.monotonic() - t0, 1e-6)
            ing.progress(message=f"{words}\u2026 {n:,} entries ({rate:,.0f}/s); {n_items:,} matching files")
    flush()
    src = (getattr(fs, "info", None) or {}).get("walk") or src     # 'mft' | 'libfsntfs (MFT walk failed: ...)'
    ing.done = ing.total = n
    ing.progress(force=True, message=f"Finishing the file listing\u2026 {n:,} entries listed; {n_items:,} matching "
                                     f"files; folder metadata")
    ing.commit(force=True)                 # progress visible; Cancel honoured
    _backfill_dirs(ing, ctx, created_dirs)
    ing.progress(force=True, message=f"Finishing the file listing\u2026 indexing {n:,} entries for name look-ups")
    ing.commit(force=True)
    db.execute("CREATE INDEX IF NOT EXISTS ix_fs_index_name ON fs_index(name_lower)")
    dt = time.monotonic() - t0
    sel.counts["indexed"] += n
    ing.counts["indexed"] = ing.counts.get("indexed", 0) + n
    ing.done = ing.total = n
    msg = (f"{words}: {n:,} entries in {dt:.1f} s ({n / max(dt, 1e-6):,.0f}/s, source {src}); {n_items:,} matching "
           f"files became case items, the rest are in the quick-triage listing")
    ing.note(f"ev{ev} {ctx.get('base')}: {msg}", echo=False)
    ing.progress(force=True, message=msg)
    ing.commit(force=True)
    return {"entries": n, "items": n_items, "deleted": n_del, "seconds": round(dt, 2), "source": src}


def _chain(path: str) -> list[str]:
    parts = path.strip("/").split("/")
    return ["/" + "/".join(parts[:i]) for i in range(1, len(parts) + 1)]


def _backfill_dirs(ing, ctx, paths: set[str]) -> None:
    """Folders created for the chain of a matching file get their own file-system metadata from fs_index (times,
    MFT ids, deleted flag), so "Process fully" re-uses them (same entry) instead of creating a second folder."""
    from .image_ingest import ORPHAN_FOLDER
    paths = {p for p in paths if p not in ("/", "", "/" + ORPHAN_FOLDER)}
    if not paths:
        return
    db = ing.db
    dirs = ctx["dirs"]
    # every row is updated by its primary key: fs_index has no path index (bulk-loaded), and an UPDATE ... WHERE
    # path=? per folder scanned the whole listing each time (minutes to hours on a multi-million-entry volume)
    todo = []
    for row in db.execute(
            "SELECT id, path, deleted, ctime, mtime, atime, btime, fn_btime, mft_ref, mft_seq, parent_ref FROM fs_index "
            "WHERE evidence_id=? AND volume=? AND is_dir=1", (ing.ev_id, ctx["volume_id"])):
        if row[1] in paths:
            iid = dirs.get(row[1])
            if iid is not None:
                todo.append((iid, row))
    last = time.monotonic()
    for k, (iid, (rid, path, deleted, ct, mt, at, bt, fbt, ref, seq, pref)) in enumerate(todo, 1):
        db.execute("UPDATE items SET ctime=?, mtime=?, atime=? WHERE id=?", (bt, mt, at, iid))
        db.execute("INSERT OR REPLACE INTO fs_meta(item_id, volume_id, fs_type, allocated, deleted, mft_entry, "
                   "mft_sequence, inode, parent_ref, fn_created, changed, fs_path, note) VALUES "
                   "(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (iid, ctx["volume_id"], ctx["fs_type"], int(not deleted), int(deleted), ref, seq, None, pref, fbt,
                    ct, path, "folder metadata from the quick-triage listing"))
        db.execute("UPDATE fs_index SET item_id=? WHERE id=?", (iid, rid))
        if time.monotonic() - last >= 2.0:
            last = time.monotonic()
            ing.progress(force=True, message=f"Finishing the file listing\u2026 folder metadata {k:,} of {len(todo):,}")
            ing.commit(force=True)         # progress visible; Cancel honoured


def index_only_count(con, ev_id: int) -> int:
    """Files of the evidence recorded only in the quick-triage listing (no case item)."""
    try:
        return con.execute("SELECT COUNT(*) FROM fs_index WHERE evidence_id=? AND is_dir=0 AND item_id IS NULL",
                           (ev_id,)).fetchone()[0]
    except Exception:  # noqa: BLE001 - table absent (older case not yet re-opened)
        return 0


# ============================================================================== folders / extractions
def _is_container_name(name: str) -> bool:
    low = (name or "").lower()
    return file_ext(low) in CONTAINER_EXT or low in CONTAINER_NAMES


def filter_real_tasks(ing, tasks: list) -> list:
    """Folder / single-file evidence: keep top-level files that match or are evidence containers; list the rest."""
    sel = ing.targeted
    keep = []
    db = ing.db
    for t in tasks:
        iid, p, name, vpath = t
        logical = vpath.split(":", 1)[1] if ":" in vpath else vpath
        if sel.match(logical):
            sel.counts["selected"] += 1
            sel.inherit.add(iid)
            keep.append(t)
        elif _is_container_name(name) or ing.is_file_source:
            sel.counts["containers_expanded"] += 1
            keep.append(t)
        else:
            sel.counts["listed"] += 1
            from .worker import placeholder_typeinfo
            ti = placeholder_typeinfo(name)
            db.execute("UPDATE items SET meta=?, category=COALESCE(category, ?), mime=COALESCE(mime, ?) WHERE id=?",
                       (json.dumps(listed_meta({"native_source": "source folder"})), ti.get("category"),
                        ti.get("mime"), iid))
            db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                       (iid, name, "", ""))
    return keep


def list_member(ing, kid: int, parent_item: int, vpath: str, name: str, ch: dict) -> bool:
    """Called by Ingestor._add_children for every extracted member. True = listed here (hashed + stored, not
    analysed); False = queue it for analysis as usual."""
    sel = ing.targeted
    if parent_item in sel.inherit:
        sel.inherit.add(kid)
        return False
    if getattr(ing, "image_path", None) is not None:   # disk images: only matched files are expanded at all
        return False
    logical = vpath.split(":", 1)[1] if ":" in vpath else vpath
    if sel.match(logical):
        sel.counts["members_selected"] += 1
        sel.inherit.add(kid)
        return False
    data, tmp = ch.get("data"), ch.get("tmp")
    md5, sha1, sha256 = hashlib.md5(), hashlib.sha1(), hashlib.sha256()
    size = 0
    try:
        if data is not None:
            md5.update(data), sha1.update(data), sha256.update(data)
            size = len(data)
        elif tmp:
            with open(fs_path(tmp), "rb") as f:
                while True:
                    b = f.read(1 << 20)
                    if not b:
                        break
                    md5.update(b), sha1.update(b), sha256.update(b)
                    size += len(b)
        else:
            return False
        sha = sha256.hexdigest()
        ext = file_ext(name)
        stored = 0
        try:
            if not ing.cas.has(sha):
                if data is not None:
                    ing.cas.put_bytes(data, sha, ext)
                else:
                    ing.cas.put_file(tmp, sha, ext)
            stored = 1
        except Exception as e:  # noqa: BLE001 - the item stays listed with its hashes
            ing.note(f"native of {vpath} not stored: {type(e).__name__}: {e}", "warn", echo=False)
        from .worker import placeholder_typeinfo
        ti = placeholder_typeinfo(name)
        meta = listed_meta({"content_hashed": True, "hash_note": "hashed and stored, content not analysed "
                                                                 "(targeted processing)"})
        if ch.get("meta"):
            meta["member_meta"] = ch["meta"]
        ing.db.execute("UPDATE items SET size=?, md5=?, sha1=?, sha256=?, stored=?, category=?, mime=?, meta=? "
                       "WHERE id=?", (size, md5.hexdigest(), sha1.hexdigest(), sha, stored, ti.get("category"),
                                      ti.get("mime"), json.dumps(meta, default=str), kid))
        ing.db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                       (kid, name, "", ""))
        sel.counts["members_listed"] += 1
        ing.bytes_done += size
        return True
    finally:
        if tmp and data is None:
            try:
                os.remove(tmp)
            except OSError:
                pass


# ============================================================================== finalise
def allowed_hook(ing, name: str) -> bool:
    sel = getattr(ing, "targeted", None)
    if sel is None:
        return True
    return name in MANDATORY_HOOKS or name in sel.features


def after_finalise(ing, stats: dict) -> None:
    """Record counts on the evidence + audit; close an upgrade run."""
    db = ing.db
    sel = getattr(ing, "targeted", None)
    if sel is not None:
        n_listed = db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND CASE WHEN "
                              "json_valid(meta) THEN json_extract(meta, '$.listed_reason') END=?",
                              (ing.ev_id, REASON)).fetchone()[0]
        n_idx = index_only_count(db, ing.ev_id)
        res = {**sel.counts, "listed_total": n_listed + n_idx, "listed_items": n_listed, "index_only": n_idx,
               "listing": sel.listing if getattr(ing, "image_path", None) else "full",
               "modules": module_info(sel.ids), "skipped_hooks": stats.get("targeted_skipped_hooks") or []}
        stats["targeted"] = res
        _set_option(db, ing.ev_id, "targeted_result", {**res, "job_id": ing.job_id, "at": time.time()})
        ing.case.audit("ingest.targeted.done", actor=ing.actor, target=f"ev{ing.ev_id}", detail=res)
    if (getattr(ing, "params", None) or {}).get(PARAM_UPGRADE) is not None:
        left = db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND CASE WHEN "
                          "json_valid(meta) THEN json_extract(meta, '$.listed_reason') END=?",
                          (ing.ev_id, REASON)).fetchone()[0] + index_only_count(db, ing.ev_id)
        opts = _options(db, ing.ev_id)
        up = dict(opts.get("targeted_upgrade") or {})
        up.update(status="done" if left == 0 else "incomplete", finished_at=time.time(), remaining=left)
        hist = list(opts.get("targeted_history") or [])
        if hist:
            hist[-1] = {**hist[-1], "upgraded_at": time.time(), "upgrade_job": ing.job_id, "remaining": left}
        opts["targeted_upgrade"] = up
        opts["targeted_history"] = hist
        db.execute("UPDATE evidence SET options=? WHERE id=?", (json.dumps(opts), ing.ev_id))
        stats["targeted_upgrade"] = up
        ing.case.audit("ingest.targeted.upgrade.done", actor=ing.actor, target=f"ev{ing.ev_id}",
                       detail={"job_id": ing.job_id, "remaining_listed": left})


def _options(db, ev_id) -> dict:
    r = db.execute("SELECT options FROM evidence WHERE id=?", (ev_id,)).fetchone()
    try:
        o = json.loads(r[0]) if r and r[0] else {}
    except (TypeError, ValueError):
        o = {}
    return o if isinstance(o, dict) else {}


def _set_option(db, ev_id, k, v):
    o = _options(db, ev_id)
    o[k] = v
    db.execute("UPDATE evidence SET options=? WHERE id=?", (json.dumps(o, default=str), ev_id))


# ============================================================================== reports
def evidence_scopes(con) -> list[dict]:
    """Evidence processed (or first processed) with targeted processing: for reports."""
    out = []
    for ev_id, label, options in con.execute("SELECT id, label, options FROM evidence ORDER BY id"):
        try:
            o = json.loads(options or "{}") or {}
        except (TypeError, ValueError):
            o = {}
        txt = scope_text(o)
        hist = history_text(o)
        if not (txt or hist):
            continue
        n = con.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND CASE WHEN json_valid(meta) "
                        "THEN json_extract(meta, '$.listed_reason') END=?", (ev_id, REASON)).fetchone()[0]
        n_idx = index_only_count(con, ev_id)
        ids = requested(o) or []
        out.append({"evidence_id": ev_id, "label": label, "text": txt or hist, "targeted": bool(ids),
                    "modules": module_info(ids) or ((o.get("targeted_history") or [{}])[-1].get("modules") or []),
                    "listed": n + n_idx, "listed_items": n, "index_only": n_idx,
                    "listing": listing_mode(o) if ids else None, "listing_text": listing_text(o) if ids else None,
                    "history": hist})
    return out


def annex_header(con, evidence_ids=None) -> str | None:
    """Sentence for the Remote access annex / any module report: what was (not) analysed. None when every
    evidence was processed fully."""
    rows = [r for r in evidence_scopes(con) if r["targeted"] and (evidence_ids is None or r["evidence_id"] in
                                                                   set(evidence_ids))]
    if not rows:
        return None
    parts = []
    for r in rows:
        mods = ", ".join(m["label"] for m in r["modules"])
        if r.get("index_only"):
            parts.append(f"{r['label']} (#{r['evidence_id']}): only {mods} was analysed (quick triage); "
                         f"{r['listed']:,} other files were recorded in the file-system listing only (name, path, "
                         f"size, times; content not read or hashed, not case items, not searchable). Transferred "
                         f"files matched against that listing are marked \u201c{INDEX_NOTE}\u201d")
        else:
            parts.append(f"{r['label']} (#{r['evidence_id']}): only {mods} was analysed; {r['listed']:,} other files "
                         f"were listed with file-system metadata only (content not read or hashed)")
    return ("Targeted processing: " + "; ".join(parts) + ". Files absent from these results may exist in the "
            "unprocessed part of the evidence; use \u201cProcess fully\u201d before relying on an absence.")


# ============================================================================== upgrade ("Process fully")
def create_upgrade_job(case, ev_id: int, actor: str | None, commit: bool = True) -> dict:
    db = case.db
    ev = db.execute("SELECT id, status FROM evidence WHERE id=?", (ev_id,)).fetchone()
    if ev is None:
        raise LookupError(f"evidence {ev_id} not found")
    r = db.execute("SELECT id FROM jobs WHERE kind='ingest' AND status IN ('queued','running') AND "
                   "json_extract(params, '$.evidence_id')=?", (ev_id,)).fetchone()
    if r:
        raise RuntimeError(f"processing of evidence {ev_id} is queued or running (job {r[0]})")
    opts = _options(db, ev_id)
    n = db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND CASE WHEN json_valid(meta) THEN "
                   "json_extract(meta, '$.listed_reason') END=?", (ev_id, REASON)).fetchone()[0] \
        + index_only_count(db, ev_id)
    ids = requested(opts)
    if not ids and not n:
        raise ValueError(f"evidence {ev_id} was not processed with targeted processing (nothing to upgrade)")
    hist = list(opts.get("targeted_history") or [])
    if ids:
        hist.append({"modules": module_info(ids), "requested_at": time.time(), "by": actor,
                     "result": opts.get("targeted_result")})
    opts.pop(OPTION, None)
    opts["targeted_history"] = hist
    opts["targeted_upgrade"] = {"status": "queued", "requested_at": time.time(), "by": actor, "listed": n}
    db.execute("UPDATE evidence SET options=?, status='queued' WHERE id=?", (json.dumps(opts, default=str), ev_id))
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                     (json.dumps({"evidence_id": ev_id, "actor": actor, PARAM_UPGRADE: {"listed": n}}),))
    job_id = cur.lastrowid
    opts["targeted_upgrade"]["job_id"] = job_id
    db.execute("UPDATE evidence SET options=? WHERE id=?", (json.dumps(opts, default=str), ev_id))
    case.audit("ingest.targeted.upgrade.request", actor=actor, target=f"ev{ev_id}",
               detail={"job_id": job_id, "listed_items": n, "modules": (hist[-1]["modules"] if hist else [])})
    if commit:
        db.commit()
    return {"job_id": job_id, "listed": n}


def upgrade_ingestor(case, job_id: int):
    from .image_ingest import ImageIngestor, is_image_evidence
    row = case.db.execute("SELECT params FROM jobs WHERE id=?", (job_id,)).fetchone()
    ev_id = int((json.loads(row[0] or "{}") or {})["evidence_id"])
    if is_image_evidence(case.db, ev_id):
        return ImageIngestor(case, job_id)
    return TargetedUpgradeIngestor(case, job_id)


def _mark_running(ing):
    opts = _options(ing.db, ing.ev_id)
    up = dict(opts.get("targeted_upgrade") or {})
    up.update(status="running", job_id=ing.job_id, started_at=time.time())
    opts["targeted_upgrade"] = up
    ing.db.execute("UPDATE evidence SET options=? WHERE id=?", (json.dumps(opts, default=str), ing.ev_id))


def quick_upgrade_start(ing) -> bool:
    """"Process fully" of an image first processed with the quick-triage listing: the entries that are only in
    fs_index have no case item yet, so the image is walked again (resume semantics: existing items - matches and
    their folders - are re-used with the same ids; the rest are created with the evidence's image profile).
    False = full listing was used (no re-walk needed)."""
    if not index_only_count(ing.db, ing.ev_id):
        return False
    _mark_running(ing)
    ing.resumed = True
    ing._quick_upgrade = True
    n = index_only_count(ing.db, ing.ev_id)
    ing.note(f"ev{ing.ev_id} process fully: the evidence was triaged with the quick listing; {n:,} listed entries "
             "become case items now (the image is walked again, existing items are re-used)", echo=False)
    ing.commit(force=True)
    return True


def quick_upgrade_finish(ing) -> None:
    """After the re-walk: re-decide items that were targeted-listed (e.g. a file with a matching ADS) and drop the
    quick-triage listing of this evidence (every entry is a case item now)."""
    upgrade_image_scan(ing, carve=False)
    n = ing.db.execute("DELETE FROM fs_index WHERE evidence_id=?", (ing.ev_id,)).rowcount
    ing.note(f"ev{ing.ev_id} process fully: quick-triage listing of {n:,} entries replaced by case items",
             echo=False)
    ing.commit(force=True)


def upgrade_image_scan(ing, carve: bool = True) -> None:
    """ImageIngestor.scan() of an upgrade job: re-decide the targeted-listed entries with the normal image profile
    (no re-walk). process() then picks up every item without a hash that is not listed."""
    from .system_paths import classify, reason as path_reason
    db = ing.db
    _mark_running(ing)
    prof = ing.profile
    n_proc = n_list = 0
    rows = db.execute("SELECT i.id, i.meta, f.fs_path, f.deleted FROM items i JOIN fs_meta f ON f.item_id=i.id WHERE "
                      "i.evidence_id=? AND i.is_dir=0 AND CASE WHEN json_valid(i.meta) THEN "
                      "json_extract(i.meta, '$.listed_reason') END=?", (ing.ev_id, REASON)).fetchall()
    for iid, meta, path, deleted in rows:
        cls = classify(path or "")
        lr = None
        if cls == "bulk":
            lr = path_reason(path) or "operating-system file"
        elif cls == "system" and prof in ("triage", "user_first"):
            lr = path_reason(path) or "operating-system / program file"
        elif deleted and cls != "artifact" and prof == "triage":
            lr = "deleted entry (triage profile)"
        if lr:
            m = {"processing": "listed_only", "listed_reason": lr, "profile": prof, "targeted_upgraded": True}
            if ing.opts.get("store_natives_profile") != "all":
                m["native_source"] = "image"
            db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(m), iid))
            n_list += 1
        else:
            db.execute("UPDATE items SET meta=NULL WHERE id=?", (iid,))
            n_proc += 1
    ing.note(f"ev{ing.ev_id} process fully: {n_proc} listed items queued for processing, {n_list} stay listed by "
             f"the '{prof}' image profile", echo=False)
    ing.case.audit("ingest.targeted.upgrade.start", actor=ing.actor, target=f"ev{ing.ev_id}",
                   detail={"job_id": ing.job_id, "to_process": n_proc, "listed_by_profile": n_list, "profile": prof})
    ing.commit(force=True)
    if prof == "full_carve" and carve:
        try:
            from .carve_ingest import carve_only_scan
            carve_only_scan(ing)
        except Exception as e:  # noqa: BLE001 - carving can be run later with Refine
            ing.note(f"ev{ing.ev_id}: file carving not run ({type(e).__name__}: {e}); use Refine", "warn")


from .job import Ingestor  # noqa: E402


class TargetedUpgradeIngestor(Ingestor):
    """'Process fully' for folder / single-file evidence: analyse the targeted-listed items in place."""

    def check_source(self):
        n_top = self.db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND is_dir=0 AND archive_depth=0 AND "
                                "CASE WHEN json_valid(meta) THEN json_extract(meta, '$.listed_reason') END=?",
                                (self.ev_id, REASON)).fetchone()[0]
        if n_top:
            super().check_source()

    def prepare(self):
        lo = self.db.execute("SELECT MIN(id) FROM items WHERE evidence_id=?", (self.ev_id,)).fetchone()[0]
        self.first_item_id = lo
        self.new_only = False      # the items exist already: never dropped as "already present"
        _mark_running(self)
        self.db.commit()

    def scan(self):
        db = self.db
        self.real_tasks = []
        self._up_jobs = []
        root = self.source_root
        base_dir = os.path.dirname(root) if self.is_file_source else root
        prefix = f"ev{self.ev_id}:/"
        rows = db.execute("SELECT id, name, vpath, archive_depth, sha256, family_id FROM items WHERE evidence_id=? AND "
                          "is_dir=0 AND CASE WHEN json_valid(meta) THEN json_extract(meta, '$.listed_reason') END=? "
                          "ORDER BY id", (self.ev_id, REASON)).fetchall()
        n_missing = 0
        for iid, name, vpath, depth, sha, fam in rows:
            if depth == 0:
                p = os.path.join(base_dir, *vpath[len(prefix):].split("/"))
                if not os.path.isfile(fs_path(p)):
                    n_missing += 1
                    continue
                db.execute("UPDATE items SET meta=NULL WHERE id=?", (iid,))
                self.real_tasks.append((iid, p, name, vpath))
                continue
            if not sha or not self.cas.has(sha):
                n_missing += 1
                continue
            top = db.execute("SELECT id FROM items WHERE vpath=?", (vpath.split("!/", 1)[0],)).fetchone()
            db.execute("UPDATE items SET meta=NULL WHERE id=?", (iid,))
            size = self.cas.size(sha)
            data, tmp = None, None
            if size <= 32 * 1024 * 1024:
                data = self.cas.read(sha)
            else:
                os.makedirs(self.tmp_dir, exist_ok=True)
                tmp = os.path.join(self.tmp_dir, f"up-{iid}.bin")
                with open(tmp, "wb") as f:
                    for b in self.cas.iter_chunks(sha):
                        f.write(b)
            self._up_jobs.append(self._new_task(iid, name, vpath, depth, path=tmp, data=data,
                                                top_id=top[0] if top else iid, fam_ctx=fam, tmp=tmp))
        self.total = self.done = len(rows)
        msg = f"{len(self.real_tasks) + len(self._up_jobs)} listed items to analyse"
        if n_missing:
            msg += f"; {n_missing} not available (source file missing / native not stored) - they stay listed"
            self.note(f"ev{self.ev_id} process fully: {n_missing} listed items cannot be analysed (source not "
                      "available)", "warn")
        self.note(f"ev{self.ev_id} process fully: {msg}", echo=False)
        self.case.audit("ingest.targeted.upgrade.start", actor=self.actor, target=f"ev{self.ev_id}",
                        detail={"job_id": self.job_id, "to_process": len(self.real_tasks) + len(self._up_jobs),
                                "unavailable": n_missing})
        self.progress(force=True, message=msg)
        self.commit(force=True)

    def process(self):
        self.pending.extend(getattr(self, "_up_jobs", []))
        super().process()
