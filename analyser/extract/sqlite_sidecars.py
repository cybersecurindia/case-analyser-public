"""SQLite -wal / -journal sidecars: apply the write-ahead log, mine older page versions for records that are not in
the live database (docs/validation/mobile-plumbing.md).

Mobile (and desktop) apps keep their databases in WAL mode: the newest committed changes are often still in
``<name>-wal`` and not yet in ``<name>``. Analysing the database file alone loses them, and the WAL (and a rollback
``<name>-journal``) still holds OLDER versions of pages - rows that were later updated or deleted.

Parent side (analyser/ingest/job.py, one deterministic pass over the jobs of a folder / container / disk image):
  ``link_jobs(jobs, tmp_dir)``      every job ``X-wal`` / ``X-journal`` is attached to the job of its sibling ``X``
                                    (same logical folder) as ``task['sidecars'][suffix] = {path|data|locator, ...}``;
                                    temporary member files are hard-linked/copied so they outlive the sibling's own
                                    processing (removed with ``cleanup_job``).
  ``link_from_db(jobs, db, cas, ev_id)``  re-process / resume: siblings already in the case (CAS or disk-image locator).
Worker side (analyser/ingest/worker.py -> AnalyseOptions.sidecars = {suffix: opener}; analyse._sqlite):
  ``prepare(tmp_db, sidecars)``     the WAL is copied next to the private temp copy of the database and checkpointed
                                    into it by SQLite itself (only committed frames with valid checksums are applied,
                                    exactly as the app would see the database); the journal is never applied.
  ``Prepared.mine(...)``            records found in superseded / uncommitted / previous-generation WAL frames, in
                                    rollback-journal pages and in free pages of the (WAL-applied) database that are not
                                    present in the live tables -> artifacts ``db.recovered_record`` with
                                    ``data.recovered`` = 'wal' | 'journal' | 'freelist' | 'freespace' and a provenance
                                    note. They are never merged into the live rows, the app decoders or the item text.
Without sidecars nothing here runs and the analysis is unchanged.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import struct
import tempfile
from dataclasses import dataclass, field
from typing import Callable, Optional

SUFFIXES = ("-wal", "-journal")
SIDECAR_MAX = 1024 * 1024 * 1024        # sidecars larger than this are not used (recorded in the meta)
MINE_MAX = 512 * 1024 * 1024            # databases larger than this are applied but not mined
INLINE_SIDECAR = 64 * 1024 * 1024       # parent side: sidecars read back from the CAS up to this size
WAL_MAGIC = (0x377F0682, 0x377F0683)
JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")
RECOVERED_TYPE = "db.recovered_record"

NOTES = {
    "wal": "Record found in an older page version in the write-ahead log (-wal) that is not in the live database "
           "(superseded by a later change, uncommitted, or left from a previous WAL cycle). It is NOT part of the "
           "database as the app sees it; values may be an earlier version of a row that still exists.",
    "journal": "Record found in a rollback-journal (-journal) page (the content of the page before a transaction) "
               "that is not in the live database. It is NOT part of the database as the app sees it.",
    "freelist": "Record found on a free (unused) page of the database that is not in the live tables: deleted data.",
    "freespace": "Record found in free space inside a database page (deleted cell / unallocated area) that is not in "
                 "the live tables: deleted data; values may be incomplete.",
}
WAL_STATE_TEXT = {"superseded": "superseded committed frame", "uncommitted": "uncommitted frame",
                  "old_generation": "frame from a previous WAL cycle", "invalid": "frame with a broken checksum",
                  "not_applied": "frame of a WAL that SQLite did not apply"}


# ====================================================================== parent side
def _sidecar_of(vpath: str) -> tuple[str, str] | None:
    for suf in SUFFIXES:
        if vpath.endswith(suf) and len(vpath) > len(suf) and not vpath[:-len(suf)].endswith(("/", "!")):
            return vpath[:-len(suf)], suf
    return None


def _keep_tmp(path: str, tmp_dir: str) -> str | None:
    """A private hard link (or copy) of a temporary member file, so it survives the sibling's own clean-up."""
    try:
        os.makedirs(tmp_dir, exist_ok=True)
        fd, p = tempfile.mkstemp(prefix="sc-", suffix=".bin", dir=tmp_dir)
        os.close(fd)
        os.remove(p)
        try:
            os.link(path, p)
        except OSError:
            shutil.copyfile(path, p)
        return p
    except OSError:
        return None


def link_jobs(jobs: list, tmp_dir: str) -> int:
    """Attach -wal / -journal sibling jobs to their database's job (same logical folder). Deterministic: depends only
    on the set of jobs, never on processing order. Returns the number of sidecars attached."""
    by_vp = {}
    for j in jobs:
        vp = (j.get("meta") or {}).get("vpath")
        if vp:
            by_vp[vp] = j
    n = 0
    for vp in sorted(by_vp):
        sc = _sidecar_of(vp)
        if not sc:
            continue
        base = by_vp.get(sc[0])
        if base is None or base is by_vp[vp]:
            continue
        j = by_vp[vp]
        t, m = j["task"], j["meta"]
        spec: dict = {"name": t.get("name"), "vpath": vp}
        if t.get("locator") is not None:
            spec["locator"] = t["locator"]
        elif t.get("data") is not None:
            spec["data"] = t["data"]
        elif t.get("path"):
            if m.get("tmp"):                       # temporary member file: removed when its own job is handled
                p = _keep_tmp(t["path"], tmp_dir)
                if p is None:
                    continue
                spec["path"] = p
                base["meta"].setdefault("sidecar_tmps", []).append(p)
            else:
                spec["path"] = t["path"]
        else:
            continue
        base["task"].setdefault("sidecars", {})[sc[1]] = spec
        n += 1
    return n


def link_from_db(jobs: list, db, cas, ev_id: int) -> int:
    """Re-process / resume: database jobs whose -wal / -journal sibling is already in the case (not among the jobs)
    get it from the case store or from its disk-image locator."""
    want = {}
    for j in jobs:
        vp = (j.get("meta") or {}).get("vpath")
        if vp and not _sidecar_of(vp):
            want[vp] = j
    if not want:
        return 0
    try:
        rows = db.execute(
            "SELECT i.vpath, i.name, i.sha256, i.size, i.stored, f.locator FROM items i LEFT JOIN fs_meta f "
            "ON f.item_id=i.id WHERE i.evidence_id=? AND i.is_dir=0 AND (i.name LIKE '%-wal' OR i.name LIKE "
            "'%-journal') ORDER BY i.vpath", (ev_id,)).fetchall()
    except sqlite3.Error:
        rows = [(*r, None) for r in db.execute(
            "SELECT vpath, name, sha256, size, stored FROM items WHERE evidence_id=? AND is_dir=0 AND "
            "(name LIKE '%-wal' OR name LIKE '%-journal') ORDER BY vpath", (ev_id,)).fetchall()]
    n = 0
    import json
    for vp, name, sha, size, stored, loc in rows:
        sc = _sidecar_of(vp or "")
        if not sc or sc[0] not in want:
            continue
        base = want[sc[0]]
        if sc[1] in (base["task"].get("sidecars") or {}):
            continue
        spec: dict = {"name": name, "vpath": vp}
        if loc:
            try:
                spec["locator"] = json.loads(loc)
            except (TypeError, ValueError):
                continue
        elif sha and stored and cas is not None and (size or 0) <= INLINE_SIDECAR:
            try:
                spec["data"] = cas.read(sha)
            except Exception:  # noqa: BLE001 - the database is still analysed without it
                continue
        else:
            continue
        base["task"].setdefault("sidecars", {})[sc[1]] = spec
        n += 1
    return n


def cleanup_job(job: dict) -> None:
    for p in (job.get("meta") or {}).pop("sidecar_tmps", None) or []:
        try:
            os.remove(p)
        except OSError:
            pass


# ====================================================================== worker side
def openers_from_task(task: dict) -> dict:
    """{suffix: opener} for the sidecars attached to a task (worker process)."""
    out = {}
    for suf, spec in sorted((task.get("sidecars") or {}).items()):
        if suf not in SUFFIXES or not isinstance(spec, dict):
            continue
        if spec.get("data") is not None:
            data = spec["data"]
            out[suf] = (lambda d=data: __import__("io").BytesIO(d))
        elif spec.get("locator") is not None:
            loc = spec["locator"]

            def op(loc=loc):
                from analyser.ingest.image_ingest import open_locator, register_keys
                register_keys(loc.get("image"), task.get("opts"))
                return open_locator(loc)
            out[suf] = op
        elif spec.get("path"):
            p = spec["path"]
            out[suf] = (lambda p=p: open(p, "rb"))
        if suf in out:
            out[suf].sidecar_name = spec.get("name")      # type: ignore[attr-defined]
            out[suf].sidecar_vpath = spec.get("vpath")    # type: ignore[attr-defined]
    return out


def _copy(opener, dst: str, limit: int) -> tuple[int, str]:
    h = hashlib.sha256()
    n = 0
    with opener() as src, open(dst, "wb") as out:
        while True:
            b = src.read(4 * 1024 * 1024)
            if not b:
                break
            n += len(b)
            if n > limit:
                raise OverflowError(f"sidecar larger than {limit >> 20} MiB")
            h.update(b)
            out.write(b)
    return n, h.hexdigest()


def _rm(*paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


# ---------------------------------------------------------------------- WAL format
def _cksum(data: bytes, s0: int, s1: int, big: bool) -> tuple[int, int]:
    n = len(data) // 4
    words = struct.unpack((">" if big else "<") + f"{n}I", data[:n * 4])
    for i in range(0, n - 1, 2):
        s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
    return s0, s1


def parse_wal(data: bytes) -> dict | None:
    """WAL header + every frame with its state: committed (applied: newest committed version of the page),
    superseded, uncommitted, old_generation (salt of an earlier WAL cycle), invalid (checksum chain broken)."""
    if len(data) < 32:
        return None
    magic, version, ps, ckpt, salt1, salt2, c1, c2 = struct.unpack(">8I", data[:32])
    if magic not in WAL_MAGIC or not (512 <= ps <= 65536) or ps & (ps - 1):
        return None
    big = magic == 0x377F0683
    hdr_ok = _cksum(data[:24], 0, 0, big) == (c1, c2)
    frames = []
    s0, s1 = c1, c2
    chain = hdr_ok
    last_commit = -1
    off = 32
    while off + 24 + ps <= len(data):
        pgno, commit, fs1, fs2, fc1, fc2 = struct.unpack(">6I", data[off:off + 24])
        page = data[off + 24:off + 24 + ps]
        st = None
        if (fs1, fs2) != (salt1, salt2):
            st = "old_generation"
        elif chain:
            s0, s1 = _cksum(data[off:off + 8], s0, s1, big)
            s0, s1 = _cksum(page, s0, s1, big)
            if (s0, s1) == (fc1, fc2):
                st = "valid"
                if commit:
                    last_commit = len(frames)
            else:
                chain = False
                st = "invalid"
        else:
            st = "invalid"
        frames.append({"index": len(frames), "pgno": pgno, "commit": commit, "state": st, "offset": off,
                       "page_offset": off + 24, "page": page})
        off += 24 + ps
    newest: dict[int, int] = {}
    for f in frames:
        if f["state"] == "valid":
            if f["index"] <= last_commit:
                f["state"] = "committed"
                newest[f["pgno"]] = f["index"]
            else:
                f["state"] = "uncommitted"
    for f in frames:
        if f["state"] == "committed" and newest.get(f["pgno"]) != f["index"]:
            f["state"] = "superseded"
    counts: dict[str, int] = {}
    for f in frames:
        counts[f["state"]] = counts.get(f["state"], 0) + 1
    return {"page_size": ps, "checkpoint_seq": ckpt, "salt": [salt1, salt2], "header_checksum_ok": hdr_ok,
            "big_endian_checksums": big, "frames": frames, "frame_states": dict(sorted(counts.items())),
            "committed_frames": last_commit + 1, "trailing_bytes": len(data) - off}


def parse_journal(data: bytes, db_page_size: int) -> dict | None:
    """Rollback journal: header (magic, record count, nonce, initial db size, sector size, page size) + page records
    (page number, original page content, checksum). A zeroed header (journal_mode=PERSIST) keeps old records."""
    if len(data) < 28:
        return None
    hot = data[:8] == JOURNAL_MAGIC
    if hot:
        nrec, nonce, dbsize, sector, ps = struct.unpack(">5I", data[8:28])
        if not (512 <= ps <= 65536) or ps & (ps - 1):
            ps = db_page_size
        if not (512 <= sector <= 65536):
            sector = 512
    else:
        # zeroed magic: journal_mode=PERSIST after a commit, or a header not yet synced (interrupted transaction)
        if data[:8].strip(b"\x00"):
            return None
        nrec, nonce, dbsize, sector, ps = struct.unpack(">5I", data[8:28])
        if not (512 <= sector <= 65536) or sector & (sector - 1):
            sector = 512
        if ps != db_page_size:
            ps = db_page_size
    if not ps:
        return None
    rec = ps + 8
    avail = max(0, (len(data) - sector) // rec)
    count = avail if (not hot or nrec in (0, 0xFFFFFFFF)) else min(nrec, avail)
    pages = []
    for k in range(count):
        off = sector + k * rec
        pgno = struct.unpack(">I", data[off:off + 4])[0]
        if pgno == 0 or pgno > 0x7FFFFFFF:
            continue
        pages.append({"index": k, "pgno": pgno, "offset": off, "page_offset": off + 4,
                      "page": data[off + 4:off + 4 + ps]})
    return {"hot": hot and nrec != 0, "header": "valid" if hot else "zeroed magic (persisted journal or header not "
            "yet synced)", "records_declared": nrec if hot else None,
            "initial_db_pages": dbsize if hot else None, "page_size": ps, "sector_size": sector, "pages": pages}


# ---------------------------------------------------------------------- prepare + mine
@dataclass
class Prepared:
    info: dict = field(default_factory=dict)
    wal: Optional[dict] = None
    journal: Optional[dict] = None
    names: dict = field(default_factory=dict)      # suffix -> sidecar file name

    def mine(self, db_path: str, limit: int = 100_000) -> list[dict]:
        """Recovered-record artifacts (never raises: errors go to info['mine_error'])."""
        try:
            return _mine(self, db_path, limit)
        except Exception as e:  # noqa: BLE001 - recovery is best effort
            self.info["mine_error"] = f"{type(e).__name__}: {str(e)[:200]}"
            return []


def prepare(tmp_db: str, sidecars: dict) -> Prepared:
    """Read the sidecars; apply the WAL to the private copy ``tmp_db`` (SQLite checkpoint). Never raises."""
    p = Prepared()
    with open(tmp_db, "rb") as f:
        head = f.read(100)
    db_ps = 0
    if len(head) >= 20 and head[:16] == b"SQLite format 3\x00":
        db_ps = struct.unpack(">H", head[16:18])[0]
        db_ps = 65536 if db_ps == 1 else db_ps
    wal_mode = len(head) >= 20 and head[18] == 2 and head[19] == 2
    for suf in SUFFIXES:
        op = (sidecars or {}).get(suf)
        if op is None:
            continue
        key = suf.lstrip("-")
        name = getattr(op, "sidecar_name", None)
        p.names[suf] = name
        d: dict = {"name": name, "logical_path": getattr(op, "sidecar_vpath", None)}
        p.info[key] = d
        side = tmp_db + suf if suf == "-wal" else tmp_db + ".sidecar" + suf
        try:
            size, sha = _copy(op, side, SIDECAR_MAX)
            d.update(size=size, sha256=sha)
            with open(side, "rb") as f:
                data = f.read()
            if suf == "-wal":
                p.wal = parse_wal(data)
                if p.wal is None:
                    d["status"] = "not a valid write-ahead log (header)"
                else:
                    d.update(page_size=p.wal["page_size"], frames=len(p.wal["frames"]),
                             frame_states=p.wal["frame_states"], committed_frames=p.wal["committed_frames"],
                             header_checksum_ok=p.wal["header_checksum_ok"])
                    if p.wal["page_size"] != db_ps:
                        d["status"] = f"page size {p.wal['page_size']} differs from the database ({db_ps}); not applied"
                    elif not wal_mode:
                        d["status"] = "database header is not in WAL mode; SQLite does not read the WAL; not applied"
                    elif not p.wal["committed_frames"]:
                        d["status"] = "no committed frames; nothing to apply"
                    else:
                        _apply_wal(tmp_db, d)
                    if not d.get("applied"):
                        for fr in p.wal["frames"]:
                            if fr["state"] in ("committed", "superseded", "uncommitted"):
                                fr["state"] = "not_applied" if fr["state"] != "uncommitted" else fr["state"]
            else:
                p.journal = parse_journal(data, db_ps)
                if p.journal is None:
                    d["status"] = "not a rollback journal"
                else:
                    d.update(hot=p.journal["hot"], header=p.journal["header"], pages=len(p.journal["pages"]),
                             applied=False)
                    d["status"] = ("hot journal (interrupted transaction): NOT applied - the database file is analysed "
                                   "as found; the journal's page versions are mined for records only"
                                   if p.journal["hot"] else "not applied; page versions mined for records only")
        except Exception as e:  # noqa: BLE001 - the database is still analysed without this sidecar
            d["status"] = f"not used: {type(e).__name__}: {str(e)[:200]}"
        finally:
            _rm(side, tmp_db + "-shm")
    return p


def _apply_wal(tmp_db: str, d: dict) -> None:
    import pathlib
    before = os.path.getsize(tmp_db)
    conn = sqlite3.connect(pathlib.Path(tmp_db).as_uri() + "?mode=rw", uri=True)
    try:
        r = conn.execute("PRAGMA wal_checkpoint(FULL)").fetchone()
        d["checkpoint"] = {"busy": r[0], "log_frames": r[1], "checkpointed": r[2]} if r else None
        ok = bool(r) and r[0] == 0
    finally:
        conn.close()
    d["applied"] = ok
    d["status"] = ("committed frames applied by SQLite (checkpoint into a private working copy; the evidence file is "
                   "unchanged)" if ok else "SQLite could not apply the WAL")
    d["db_size_before"] = before
    d["db_size_after"] = os.path.getsize(tmp_db)


def _schema(db):
    from analyser.image.carve.sqlite_recover import _columns, _tree_cells
    tables: dict[str, dict] = {}
    for _rowid, vals, _, _ in _tree_cells(db, 1):
        if len(vals) >= 5 and vals[0] == "table" and isinstance(vals[3], int) and isinstance(vals[1], str):
            cols = _columns(vals[4] or "")
            tables[vals[1]] = {"rootpage": vals[3], "columns": [c for c, _ in cols],
                               "rowid_alias": [a for _, a in cols]}
    return tables


class _Overlay:
    """A database image with one page replaced (an older page version from the WAL / journal)."""

    def __init__(self, db, pgno: int, page: bytes):
        self._db, self._pgno, self._page = db, pgno, page

    def __getattr__(self, k):
        return getattr(self._db, k)

    def page(self, n: int) -> bytes:
        return self._page if n == self._pgno else self._db.page(n)

    def leaf_cells(self, n: int):
        return type(self._db).leaf_cells(self, n)

    def payload(self, pg, i, plen):
        return type(self._db).payload(self, pg, i, plen)

    def record(self, buf, i, end, ncols=None):
        return type(self._db).record(self, buf, i, end, ncols)


def _mine(p: Prepared, db_path: str, limit: int) -> list[dict]:
    from analyser.image.carve.sqlite_recover import _DB, _key, _named, recover_records
    if os.path.getsize(db_path) > MINE_MAX:
        p.info["mine_skipped"] = f"database larger than {MINE_MAX >> 20} MiB: sidecar pages not mined"
        return []
    with open(db_path, "rb") as f:
        data = f.read()
    db = _DB(data)
    tables = _schema(db)
    page_table: dict[int, str] = {}
    live: dict[str, set] = {}
    # the schema table itself: its rows (in older page versions) are not user records
    master = {"rootpage": 1, "columns": ["type", "name", "tbl_name", "rootpage", "sql"],
              "rowid_alias": [False] * 5}
    for name, t in [("sqlite_master", master)] + list(tables.items()):
        leaves, allp = db.table_pages(t["rootpage"])
        for pg in allp:
            page_table[pg] = name
        s = live.setdefault(name, set())
        for pg in leaves:
            for rowid, vals, _, _ in db.leaf_cells(pg):
                s.add(_key(rowid, vals, t))
    seen: set = set()
    out: list[dict] = []
    counts: dict[str, int] = {}

    def guess(pgno: int, n: int) -> str | None:
        t = page_table.get(pgno)
        if t == "sqlite_master":
            return t
        if t and t in tables and 0 < n <= max(1, len(tables[t]["columns"])):
            return t
        c = [k for k, v in tables.items() if len(v["columns"]) == n]
        return c[0] if len(c) == 1 else None

    def add(kind: str, tname, rowid, vals, complete: bool, prov: dict):
        if len(out) >= limit:
            return
        if tname == "sqlite_master":
            return            # schema rows (table definitions), also in older versions: not user records
        t = tables.get(tname) if tname else None
        k = _key(rowid, vals, t) if t else repr(list(vals.values()) if isinstance(vals, dict) else list(vals))
        if t is not None and k in live.get(tname, ()):
            return
        if (tname, k) in seen:
            return
        seen.add((tname, k))
        named = _named(list(vals), t, rowid) if isinstance(vals, (list, tuple)) else dict(vals)
        src = p.names.get(prov.pop("_suffix", ""), None)
        rid = f" rowid {rowid}" if rowid is not None else ""
        label = {"wal": "write-ahead log", "journal": "rollback journal", "freelist": "free page",
                 "freespace": "free space in a page"}[kind]
        data = {"recovered": kind, "table": tname, "rowid": rowid, "values": named, "complete": bool(complete),
                **prov, "note": NOTES[kind]}
        if src:
            data["sidecar"] = src
        counts[kind] = counts.get(kind, 0) + 1
        loc_bits = ";".join(f"{k2}={prov[k2]}" for k2 in ("frame", "record", "page", "offset") if k2 in prov)
        out.append({"type": RECOVERED_TYPE, "category": "Database", "ts": None,
                    "title": f"Recovered record ({label}) from {tname or 'unknown table'}{rid}"[:300],
                    "data": data, "locator": f"sqlite-sidecar:{kind}:{loc_bits}"})

    # 1. WAL frames other than the applied (newest committed) version of each page
    if p.wal:
        for fr in p.wal["frames"]:
            if fr["state"] == "committed":
                continue
            ov = _Overlay(db, fr["pgno"], fr["page"])
            h = 100 if fr["pgno"] == 1 else 0
            if len(fr["page"]) <= h or fr["page"][h] != 0x0D or len(fr["page"]) != db.ps:
                continue
            for rowid, vals, off, complete in ov.leaf_cells(fr["pgno"]):
                add("wal", guess(fr["pgno"], len(vals)), rowid, vals, complete,
                    {"_suffix": "-wal", "wal_frame_state": fr["state"],
                     "wal_frame_state_text": WAL_STATE_TEXT.get(fr["state"]), "frame": fr["index"],
                     "page": fr["pgno"], "offset": fr["page_offset"] + off})
    # 2. rollback-journal page images
    if p.journal and p.journal["page_size"] == db.ps:
        for rec in p.journal["pages"]:
            pg = rec["page"]
            h = 100 if rec["pgno"] == 1 else 0
            if len(pg) != db.ps or pg[h] != 0x0D:
                continue
            ov = _Overlay(db, rec["pgno"], pg)
            for rowid, vals, off, complete in ov.leaf_cells(rec["pgno"]):
                add("journal", guess(rec["pgno"], len(vals)), rowid, vals, complete,
                    {"_suffix": "-journal", "record": rec["index"], "page": rec["pgno"],
                     "offset": rec["page_offset"] + off})
    # 3. free pages / free space of the (WAL-applied) database
    try:
        rep = recover_records(data, max_records=max(0, limit - len(out)))
    except Exception as e:  # noqa: BLE001
        rep = {"records": []}
        p.info["freelist_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    for r in rep["records"]:
        kind = "freelist" if r.get("source") == "freelist_page" else "freespace"
        vals = r.get("values") or {}
        t = tables.get(r.get("table")) if r.get("table") else None
        add(kind, r.get("table"), r.get("rowid"), list(vals.values()) if t else vals, r.get("complete", False),
            {"source": r.get("source"), "page": r.get("page"), "offset": r.get("offset"),
             "offset_in": "working copy of the database (WAL applied)" if (p.info.get("wal") or {}).get("applied")
             else "database file"})
    p.info["recovered"] = dict(sorted(counts.items()))
    return out


def ctx_sidecars(sidecars: Optional[dict]) -> Optional[Callable]:
    """Ctx.sidecars for the mobile decoders: sidecars(suffix) -> opener | None."""
    if not sidecars:
        return None
    return lambda suffix: sidecars.get(suffix)
