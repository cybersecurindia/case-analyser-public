"""Data export planner: which items / records go where, and why something is not exported.

``Planner(con, case_path, req).entries()`` yields ``Entry`` objects in a deterministic order (item id order for
files and folders, then the app-data / database-record renderer jobs), each with its export path relative to the
export root, its status (``export`` | ``manifest_only`` | ``skip``) and the reason. ``plan_summary()`` runs the
planner without writing anything (POST /data-export/plan).

Item classes (``Entry.ikind``):
  live              allocated file / folder (or any item of a logical / mobile / folder evidence)
  deleted           file-system entry marked deleted (fs_meta.deleted); its deleted-file status comes from
                    recovery_status (recoverable | partially_overwritten | overwritten | resident | no_content | unknown)
  metacarved        recovered by metadata carving (``[Recovered by metadata carving]``)
  recovered_object  APFS objects recovered from older checkpoints (``[Recovered APFS objects]``)
  carved            file carving (``[Carved files]``), with offset / method / fragments / complete in the manifest
  slack             carved from file slack (``[File slack]``)
Members of containers (``a.zip!/x``, attachments of e-mails) inherit the class of their top-level container and
are only exported with ``expand_containers`` (or when they were selected explicitly).

Court rules: an OVERWRITTEN deleted file is never exported as content (its clusters belong to other files) - it is
a manifest-only row with the reason; a partially overwritten one is exported and its overwritten byte ranges are
listed; content that is neither in the case store nor readable from the original source / image is a
manifest-only row ("not available: ...").
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from functools import lru_cache

from analyser.api.util import chunks, qmarks

from .names import PathAllocator, safe_segment
from .request import RequestError

MC_DIR = "[Recovered by metadata carving]"
CARVE_DIR = "[Carved files]"
SLACK_DIR = "[File slack]"
APFS_REC = "[Recovered APFS objects]"
ORPHAN_DIR = "[Orphaned files]"
DELETED_MARK = "[Deleted]"
PARTIAL_DIR = "[Partial]"
EXPANDED = " [expanded]"
MARKERS = {"deleted": DELETED_MARK, "metacarved": MC_DIR, "recovered_object": APFS_REC, "carved": CARVE_DIR,
           "slack": SLACK_DIR}
APP_DATA_DIRS = ("Chats", "Calls", "Contacts", "Locations", "Web history", "Financial transactions",
                 "Accounts and devices", "Other artifacts", "App data.html")
SAMPLE = 20
NOT_REACHABLE = "not available: source image not reachable"


class Entry:
    __slots__ = ("seq", "kind", "item_id", "rel", "vpath", "evidence", "category", "group", "dtype", "status",
                 "reason", "dstatus", "ikind", "carve", "ranges", "md5", "sha1", "sha256", "size", "ctime", "mtime",
                 "atime", "src", "dup_of", "create_empty", "query")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__slots__}


def has_table(con, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


# ------------------------------------------------------------------------------------------- categories
@lru_cache(maxsize=4096)
def ext_category(ext: str | None) -> str:
    try:
        from analyser.extract.sniff import EXT_KIND, TYPES
    except Exception:  # noqa: BLE001
        return "Unknown"
    k = EXT_KIND.get((ext or "").lower())
    if k and k in TYPES:
        return TYPES[k][1]
    return "Unknown"


def group_of(category: str) -> str:
    from analyser.core.categories import GROUP_OF
    return GROUP_OF.get(category, "Other")


@lru_cache(maxsize=200000)
def _seg(s: str) -> str:
    return safe_segment(s)


def _jl(v):
    if not v:
        return None
    try:
        d = json.loads(v)
    except (TypeError, ValueError):
        return None
    return d if isinstance(d, (dict, list)) else None


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ------------------------------------------------------------------------------------------- planner
class Planner:
    def __init__(self, con: sqlite3.Connection, case_path: str, req: dict):
        self.con = con
        self.case_path = case_path
        self.req = req
        self.mode = req["mode"]
        self.o = req["options"]
        self.f = req["filters"]
        from .names import ROOT_RESERVED
        self.alloc = PathAllocator(self.o.get("max_path") or 0,
                                   reserved_root=ROOT_RESERVED + APP_DATA_DIRS + ("Database records (deleted)",))
        self.tables = {t: has_table(con, t) for t in ("fs_meta", "recovery_status", "sig_analysis",
                                                       "evidence_image", "hash_hits", "key_evidence")}
        self.ev_label: dict[int, str] = {}
        self.ev_root: dict[int, str] = {}
        labels: dict[str, int] = {}
        evs = con.execute("SELECT id, label, source_root FROM evidence ORDER BY id").fetchall()
        for r in evs:
            labels[(r[1] or "").casefold()] = labels.get((r[1] or "").casefold(), 0) + 1
        for r in evs:
            lab = r[1] or f"Evidence {r[0]}"
            if labels[(r[1] or "").casefold()] > 1:
                lab = f"{lab} (ev{r[0]})"
            self.ev_label[r[0]] = lab
            self.ev_root[r[0]] = r[2] or ""
        self.image_ev: dict[int, tuple[str, bool]] = {}
        if self.tables["evidence_image"]:
            for eid, p in con.execute("SELECT evidence_id, image_path FROM evidence_image"):
                self.image_ev[eid] = (p, bool(p) and os.path.isfile(p))
        self.container_kind: dict[str, str] = {}
        self.seen_sha: dict[str, str] = {}
        self.explicit = not any(k in req["scope"] for k in ("all", "evidence_ids", "vpath_prefixes"))
        self.scope_item_ids: list[int] | None = None
        self._seq = 0

    # ----------------------------------------------------------------------------- scope -> SQL
    def _scope_sql(self) -> tuple[list[str], list]:
        sc = self.req["scope"]
        con = self.con
        w: list[str] = []
        p: list = []
        if "evidence_ids" in sc:
            w.append(f"i.evidence_id IN ({qmarks(len(sc['evidence_ids']))})")
            p += sc["evidence_ids"]
        elif "vpath_prefixes" in sc:
            parts = []
            for pre in sc["vpath_prefixes"]:
                if pre.endswith(":/"):
                    parts.append("(i.vpath >= ? AND i.vpath < ?)")
                    p += [pre, pre[:-1] + "0"]
                    continue
                pre = pre.rstrip("/")
                parts.append("(i.vpath = ? OR (i.vpath >= ? AND i.vpath < ?) OR (i.vpath >= ? AND i.vpath < ?))")
                p += [pre, pre + "/", pre + "0", pre + "!/", pre + "!0"]
            w.append("(" + " OR ".join(parts) + ")")
        elif "all" not in sc:
            ids = self._explicit_ids()
            con.execute("DROP TABLE IF EXISTS temp.dx_scope")
            con.execute("CREATE TEMP TABLE dx_scope(id INTEGER PRIMARY KEY)")
            for part in chunks(ids, 900):
                con.executemany("INSERT OR IGNORE INTO temp.dx_scope(id) VALUES (?)", [(x,) for x in part])
            # folders: their whole sub-tree; containers with expand_containers: their members
            subs = []
            for part in chunks(ids, 900):
                subs += con.execute(f"SELECT vpath, is_dir, is_container FROM items WHERE id IN ({qmarks(len(part))}) "
                                    f"AND (is_dir=1 OR is_container=1)", part).fetchall()
            for vp, is_dir, is_cont in subs:
                rngs = []
                if is_dir:
                    rngs.append((vp.rstrip("/") + "/", vp.rstrip("/") + "0"))
                if is_cont and (self.o["expand_containers"] or is_dir):
                    rngs.append((vp + "!/", vp + "!0"))
                for a, b in rngs:
                    con.execute("INSERT OR IGNORE INTO temp.dx_scope(id) SELECT id FROM items WHERE vpath >= ? AND "
                                "vpath < ?", (a, b))
            w.append("i.id IN (SELECT id FROM temp.dx_scope)")
        return w, p

    def _explicit_ids(self) -> list[int]:
        sc = self.req["scope"]
        con = self.con
        if "item_ids" in sc:
            ids = sc["item_ids"]
        elif "tag_ids" in sc:
            ids = []
            for part in chunks(sc["tag_ids"], 900):
                ids += [r[0] for r in con.execute(f"SELECT item_id FROM item_tags WHERE tag_id IN "
                                                  f"({qmarks(len(part))})", part)]
        elif "key_evidence" in sc:
            ids = [r[0] for r in con.execute("SELECT item_id FROM key_evidence WHERE item_id IS NOT NULL")] \
                if self.tables["key_evidence"] else []
        else:
            from analyser.api.search import QueryError, matching_ids
            try:
                ids = matching_ids(con, sc["search"])
            except QueryError as e:
                raise RequestError(f"Search scope: {e}")
        return sorted(set(int(x) for x in ids))

    def _filter_sql(self) -> tuple[str, list]:
        f = self.f
        w, p = [], []
        if f["date_from"] is not None:
            w.append("COALESCE(i.doc_time, i.mtime) >= ?")
            p.append(f["date_from"])
        if f["date_to"] is not None:
            w.append("COALESCE(i.doc_time, i.mtime) <= ?")
            p.append(f["date_to"])
        if f["size_min"] is not None:
            w.append("COALESCE(i.size, 0) >= ?")
            p.append(f["size_min"])
        if f["size_max"] is not None:
            w.append("COALESCE(i.size, 0) <= ?")
            p.append(f["size_max"])
        if f["exts"]:
            w.append(f"i.ext IN ({qmarks(len(f['exts']))})")
            p += f["exts"]
        if f["custodians"]:
            ids = set()
            for c in f["custodians"]:
                if str(c).isdigit():
                    ids.add(int(c))
                r = self.con.execute("SELECT id FROM custodians WHERE name=?", (c,)).fetchone()
                if r:
                    ids.add(r[0])
            if not ids:
                return "0", []
            w.append(f"COALESCE(i.custodian_id, (SELECT custodian_id FROM evidence e WHERE e.id=i.evidence_id)) "
                     f"IN ({qmarks(len(ids))})")
            p += sorted(ids)
        if f["exclude_known"] and self.tables["hash_hits"]:
            w.append("NOT EXISTS (SELECT 1 FROM hash_hits h WHERE h.item_id=i.id AND h.category='known_good')")
        return (" AND ".join(w) if w else ""), p

    def filters_active(self) -> bool:
        f = self.f
        return any(f[k] not in (None, [], False) for k in ("date_from", "date_to", "size_min", "size_max", "exts",
                                                            "custodians", "categories", "exclude_known"))

    def _query(self):
        t = self.tables
        cols = ["i.id", "i.evidence_id", "i.vpath", "i.name", "i.ext", "i.is_dir", "i.is_container",
                "i.archive_depth", "i.size", "i.mime", "i.category", "i.ctime", "i.mtime", "i.atime", "i.md5", "i.sha1",
                "i.sha256", "i.stored", "(b.sha256 IS NOT NULL)",
                "CASE WHEN i.meta LIKE '%\"carved\"%' AND json_valid(i.meta) THEN json_extract(i.meta, '$.carved') END",
                "CASE WHEN i.meta LIKE '%\"metacarved\"%' AND json_valid(i.meta) "
                "THEN json_extract(i.meta, '$.metacarved.original_path') END",
                "CASE WHEN i.meta LIKE '%\"processing\"%' AND json_valid(i.meta) "
                "THEN json_extract(i.meta, '$.processing') END",
                "CASE WHEN i.meta LIKE '%\"listed_reason\"%' AND json_valid(i.meta) "
                "THEN json_extract(i.meta, '$.listed_reason') END",
                "CASE WHEN i.meta LIKE '%\"virtual\"%' AND json_valid(i.meta) THEN json_extract(i.meta, '$.virtual') END"]
        joins = ["LEFT JOIN blobs b ON b.sha256 = i.sha256"]
        if t["fs_meta"]:
            cols += ["f.deleted", "(f.locator IS NOT NULL)"]
            joins.append("LEFT JOIN fs_meta f ON f.item_id = i.id")
        else:
            cols += ["NULL", "0"]
        if t["recovery_status"]:
            cols += ["r.status", "r.ranges", "r.overwritten_pct"]
            joins.append("LEFT JOIN recovery_status r ON r.item_id = i.id")
        else:
            cols += ["NULL", "NULL", "NULL"]
        if t["sig_analysis"]:
            cols += ["s.true_category", "s.true_ext", "s.status"]
            joins.append("LEFT JOIN sig_analysis s ON s.item_id = i.id")
        else:
            cols += ["NULL", "NULL", "NULL"]
        sw, sp = self._scope_sql()
        fw, fp = self._filter_sql()
        where = list(sw)
        if fw:
            where.append(f"(i.is_dir = 1 OR ({fw}))")
        sql = (f"SELECT {', '.join(cols)} FROM items i {' '.join(joins)}"
               + (f" WHERE {' AND '.join(where)}" if where else "") + " ORDER BY i.id")
        return sql, sp + fp

    # ----------------------------------------------------------------------------- classification
    @staticmethod
    def classify_vpath(vp: str, carve: dict | None, deleted, mc_path) -> str:
        if carve is not None or f"/{CARVE_DIR}/" in vp or f"/{SLACK_DIR}/" in vp:
            if (carve or {}).get("source") == "slack" or f"/{SLACK_DIR}/" in vp:
                return "slack"
            return "carved"
        if f"/{MC_DIR}/" in vp or mc_path is not None:
            return "metacarved"
        if f"/{APFS_REC}/" in vp:
            return "recovered_object"
        if deleted:
            return "deleted"
        return "live"

    def _top_kind(self, top: str) -> str:
        k = self.container_kind.get(top)
        if k is not None:
            return k
        sel = ("SELECT i.vpath, CASE WHEN i.meta LIKE '%\"carved\"%' AND json_valid(i.meta) THEN "
               "json_extract(i.meta, '$.carved') END, " + ("f.deleted" if self.tables["fs_meta"] else "NULL")
               + " FROM items i " + ("LEFT JOIN fs_meta f ON f.item_id=i.id " if self.tables["fs_meta"] else "")
               + "WHERE i.vpath=?")
        r = self.con.execute(sel, (top,)).fetchone()
        k = self.classify_vpath(top, _jl(r[1]) if r else None, r[2] if r else None, None) if r else "live"
        self.container_kind[top] = k
        return k

    def included(self, ikind: str) -> bool:
        o, m = self.o, self.mode
        if m == "carved":
            return ikind == "carved" or (ikind == "slack" and o["include_slack"])
        if ikind == "carved":
            return o["include_carved"]
        if ikind == "slack":
            return o["include_slack"]
        if m == "deleted":
            return ikind in ("deleted", "metacarved", "recovered_object")
        if ikind == "deleted":
            return o["include_deleted"]
        if ikind in ("metacarved", "recovered_object"):
            return o["include_recovered"]
        return True

    # ----------------------------------------------------------------------------- paths
    def tree_segments(self, ev: int, vp: str, ikind: str, with_deleted_mark: bool = True) -> list[str]:
        """[evidence label, partition, ..., name] with container boundaries '<container> [expanded]'."""
        rest = vp.split(":/", 1)[1] if ":/" in vp else vp
        parts = rest.split("!/")
        segs: list[str] = []
        for n, part in enumerate(parts):
            ps = [x for x in part.split("/") if x != ""]
            if n < len(parts) - 1 and ps:
                ps[-1] = ps[-1] + EXPANDED
            segs += ps
        if with_deleted_mark and ikind == "deleted":
            at = 1 if ev in self.image_ev and len(segs) > 1 else 0
            segs.insert(at, DELETED_MARK)
        return [self.ev_label.get(ev, f"Evidence {ev}")] + segs

    def _category(self, row) -> str:
        if self.o["category_by"] == "extension":
            return ext_category(row["ext"])
        return row["true_category"] or row["category"] or "Unknown"

    def path_for(self, row, ikind: str, category: str, carve: dict | None) -> list[str]:
        m = self.mode
        ev, vp, name = row["evidence_id"], row["vpath"], row["name"]
        if m == "tree":
            return self.tree_segments(ev, vp, ikind)
        group = group_of(category)
        if m == "carved":
            typ = ((carve or {}).get("type") or row["ext"] or "unknown").upper()
            pre = ["Carved"]
            if ikind == "slack":
                pre.append(SLACK_DIR)
            if self.o["carved_split_partial"] and carve is not None and not carve.get("complete"):
                pre.append(PARTIAL_DIR)
            return pre + [group, category, typ, name]
        pre = ["Deleted"] if m == "deleted" else []
        if self.o["category_layout"] == "keep_path":
            segs = self.tree_segments(ev, vp, ikind, with_deleted_mark=(m != "deleted"))
            return pre + [group, category] + segs
        mark = MARKERS.get(ikind)
        if m == "deleted" and ikind == "deleted":
            mark = None
        return pre + [group, category] + ([mark] if mark else []) + [name]

    # ----------------------------------------------------------------------------- content availability
    def _source(self, row, top_level: bool, has_loc: bool) -> tuple[str | None, str | None]:
        if row["stored"] and row["sha256"] and row["in_blobs"]:
            return "cas", None
        ev = row["evidence_id"]
        if top_level:
            root = self.ev_root.get(ev) or ""
            if root and ev not in self.image_ev:
                from analyser.api.content import source_path
                p = source_path(self.con, {"vpath": row["vpath"], "archive_depth": row["archive_depth"],
                                           "evidence_id": ev})
                if p:
                    return "file", None
            if has_loc and ev in self.image_ev:
                img, ok = self.image_ev[ev]
                if ok and row["size"] is not None:
                    return "image", None
                return None, f"{NOT_REACHABLE} ({img})"
        if row["stored"]:
            return None, "not available: content missing from the case store"
        return None, "not available: native content was not stored in the case and the original source is not reachable"

    # ----------------------------------------------------------------------------- main
    def entries(self):
        sql, params = self._query()
        keys = ["id", "evidence_id", "vpath", "name", "ext", "is_dir", "is_container", "archive_depth", "size", "mime",
                "category", "ctime", "mtime", "atime", "md5", "sha1", "sha256", "stored", "in_blobs", "carve",
                "mc_path", "processing", "listed_reason", "virtual", "deleted", "has_loc", "rstatus", "ranges",
                "opct", "true_category", "true_ext", "sig_status"]
        mode, o = self.mode, self.o
        cats = set(self.f["categories"])
        dirs_wanted = mode == "tree"
        create_empty = dirs_wanted and not self.explicit and not self.filters_active()
        scope_ids: list[int] | None = [] if self.explicit or "vpath_prefixes" in self.req["scope"] else None
        cur = self.con.execute(sql, params)
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            for raw in rows:
                row = dict(zip(keys, raw))
                vp = row["vpath"] or ""
                member = "!/" in vp or (row["archive_depth"] or 0) > 0
                carve = _jl(row["carve"]) if row["carve"] else None
                if member:
                    ikind = self._top_kind(vp.split("!/", 1)[0])
                else:
                    ikind = self.classify_vpath(vp, carve, row["deleted"], row["mc_path"])
                    if row["is_container"]:
                        self.container_kind[vp] = ikind
                if not self.included(ikind):
                    continue
                if member and not (o["expand_containers"] or self.explicit):
                    continue
                if scope_ids is not None and not row["is_dir"]:
                    scope_ids.append(row["id"])
                if row["is_dir"]:
                    if not dirs_wanted or ":/" not in vp or vp.endswith(":/"):
                        continue
                    if (vp.split(":/", 1)[1] or "") == "":
                        continue
                    segs = self.tree_segments(row["evidence_id"], vp, ikind)
                    yield self._mk(row, "dir", self.alloc.folder(segs), ikind, None, carve, "export", None,
                                   create_empty=create_empty)
                    continue
                category = self._category(row)
                if cats and category not in cats:
                    continue
                yield self._file_entry(row, ikind, category, carve, member)
        if mode != "carved":
            yield from self._renderer_entries(scope_ids)

    def _mk(self, row, kind, rel, ikind, category, carve, status, reason, **kw) -> Entry:
        self._seq += 1
        e = Entry(seq=self._seq, kind=kind, item_id=row["id"], rel=rel, vpath=row["vpath"],
                  evidence=self.ev_label.get(row["evidence_id"]), category=category,
                  group=group_of(category) if category else None,
                  dtype=(row["true_ext"] or (row["ext"] or None)) if kind != "dir" else None, status=status,
                  reason=reason, ikind=ikind, carve=carve, md5=row["md5"], sha1=row["sha1"], sha256=row["sha256"],
                  size=row["size"], ctime=row["ctime"], mtime=row["mtime"], atime=row["atime"], **kw)
        return e

    def _file_entry(self, row, ikind: str, category: str, carve: dict | None, member: bool) -> Entry:
        o = self.o
        reason = None
        status = "export"
        dstatus = row["rstatus"]
        if ikind in ("deleted", "metacarved", "recovered_object") and not dstatus:
            dstatus = "unknown"
        ranges = row["ranges"]
        src = None
        dup_of = None
        if row["virtual"] or (row["name"] or "").startswith("[Unallocated clusters]"):
            status, reason = "skip", "virtual item (unallocated space view), not a file"
        elif dstatus == "overwritten":
            status = "manifest_only"
            reason = "deleted - content overwritten (every cluster is now allocated to other files); not exported"
        elif row["processing"] == "listed_only" and ikind == "metacarved" and not row["has_loc"] \
                and not row["stored"]:
            status = "manifest_only"
            reason = row["listed_reason"] or "metadata only: no content recoverable"
            if "overwritten" in (reason or ""):
                dstatus = "overwritten"
        elif dstatus == "no_content":
            status, reason = "manifest_only", "deleted - no content recoverable"
        if status == "export":
            top = not member
            src, why = self._source(row, top, bool(row["has_loc"]))
            if src is None:
                status, reason = "manifest_only", why
        if status == "export" and dstatus == "partially_overwritten":
            reason = ("deleted - partially overwritten: the byte ranges listed in overwritten_ranges are now "
                      "allocated to other files (their content there is not this file's)")
        if status == "export" and carve is not None and carve.get("duplicate_of"):
            if self.mode == "carved" or o["include_carved"]:
                dup_of = carve["duplicate_of"]
                if o["carved_duplicates"] == "skip":
                    status, reason = "skip", f"carved duplicate of {dup_of} (same SHA-256)"
                else:
                    reason = f"carved duplicate of {dup_of} (same SHA-256)"
        if status == "export" and carve is not None and not carve.get("complete") and reason is None:
            reason = f"carved: {carve.get('validation') or 'partial'} - {carve.get('detail') or 'may be incomplete'}"
        if status == "export" and self.f["dedupe"] == "hash" and row["sha256"]:
            first = self.seen_sha.get(row["sha256"])
            if first is not None:
                status, reason, dup_of = "skip", f"duplicate of {first} (same SHA-256; dedupe by hash)", first
        segs = self.path_for(row, ikind, category, carve)
        rel = self.alloc.file(segs) if status == "export" else ""   # nothing written -> no path reserved
        if status == "export" and self.f["dedupe"] == "hash" and row["sha256"]:
            self.seen_sha[row["sha256"]] = rel
        return self._mk(row, "file", rel, ikind, category, carve, status, reason, dstatus=dstatus,
                        ranges=ranges, src=src, dup_of=dup_of)

    # ----------------------------------------------------------------------------- app data / db records
    def art_query(self, scope_ids: list[int] | None) -> dict:
        sc = self.req["scope"]
        q: dict = {}
        if "evidence_ids" in sc:
            q["evidence_ids"] = sc["evidence_ids"]
        elif "key_evidence" in sc:
            q["key_evidence"] = True
        elif scope_ids is not None:
            q["item_ids"] = sorted(set(scope_ids))
        if self.f["date_from"] is not None:
            q["date_from"] = self.f["date_from"]
        if self.f["date_to"] is not None:
            q["date_to"] = self.f["date_to"]
        return q

    def _renderer_entries(self, scope_ids):
        o = self.o
        if not has_table(self.con, "artifacts"):
            return
        q = self.art_query(scope_ids)
        dummy = {"id": None, "vpath": None, "evidence_id": None, "true_ext": None, "ext": None, "md5": None,
                 "sha1": None, "sha256": None, "size": None, "ctime": None, "mtime": None, "atime": None}
        if o["app_data"]:
            qq = dict(q)
            rel = ""
            if self.mode == "deleted":
                qq["deleted_only"] = True
                rel = "Deleted"
            n = count_artifacts(self.con, qq, exclude_recovered=True)
            if n:
                e = self._mk(dummy, "app_data", rel, None, None, None, "export",
                             f"{n} parsed records (app data) rendered as " + ", ".join(o["app_data_formats"]),
                             query=qq)
                e.size = n
                yield e
        if o["deleted_db_records"] and self.mode in ("deleted", "category", "tree"):
            n = count_artifacts(self.con, q, recovered_only=True)
            if n:
                rel = "Deleted/Database records" if self.mode == "deleted" else "Database records (deleted)"
                e = self._mk(dummy, "db_records", rel, None, None, None, "export",
                             f"{n} deleted database records recovered from free space / WAL / journal", query=q)
                e.size = n
                yield e


RECOVERED_TYPES = ("db.recovered_record", "sqlite.recovered_record")


def count_artifacts(con, q: dict, exclude_recovered: bool = False, recovered_only: bool = False) -> int:
    rec = ", ".join(f"'{t}'" for t in RECOVERED_TYPES)
    try:
        from .renderers.common import query_where
        where, params, _ = query_where(con, q)
    except ImportError:
        where, params = "1", []
        if q.get("item_ids") is not None:
            where, params = "a.item_id IN (SELECT value FROM json_each(?))", [json.dumps(q["item_ids"])]
        elif q.get("evidence_ids"):
            where = f"a.item_id IN (SELECT id FROM items WHERE evidence_id IN ({qmarks(len(q['evidence_ids']))}))"
            params = list(q["evidence_ids"])
    extra = ""
    if exclude_recovered:
        extra = f" AND a.type NOT IN ({rec})"
    if recovered_only:
        extra = f" AND a.type IN ({rec})"
    return con.execute(f"SELECT COUNT(*) FROM artifacts a WHERE ({where}){extra}", params).fetchone()[0]


# ------------------------------------------------------------------------------------------- summary
def nearest_existing(path: str) -> str | None:
    p = os.path.abspath(path)
    while p and not os.path.exists(p):
        np = os.path.dirname(p)
        if np == p:
            return None
        p = np
    return p


def free_space(dest: str | None) -> int | None:
    if not dest:
        return None
    p = nearest_existing(dest)
    if p is None:
        return None
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


class Summary:
    def __init__(self):
        self.files = 0
        self.bytes = 0
        self.folders = 0
        self.by_status: dict[str, int] = {}
        self.by_category: dict[str, dict] = {}
        self.by_kind: dict[str, int] = {}
        self.by_deleted_status: dict[str, int] = {}
        self.skipped: dict[str, int] = {}
        self.app_data: list[dict] = []
        self.sample: list[str] = []
        self.manifest_rows = 0

    def add(self, e: Entry):
        self.manifest_rows += 1
        if e.kind == "dir":
            self.folders += 1
            return
        if e.kind in ("app_data", "db_records"):
            self.app_data.append({"kind": e.kind, "path": e.rel, "records": e.size, "query": e.query})
            return
        self.by_status[e.status] = self.by_status.get(e.status, 0) + 1
        self.by_kind[e.ikind] = self.by_kind.get(e.ikind, 0) + 1
        if e.dstatus:
            self.by_deleted_status[e.dstatus] = self.by_deleted_status.get(e.dstatus, 0) + 1
        c = self.by_category.setdefault(e.category or "Unknown", {"group": e.group, "files": 0, "bytes": 0,
                                                                   "manifest_only": 0, "skipped": 0})
        if e.status == "export":
            self.files += 1
            self.bytes += int(e.size or 0)
            c["files"] += 1
            c["bytes"] += int(e.size or 0)
            if len(self.sample) < SAMPLE:
                self.sample.append(e.rel)
        else:
            c["manifest_only" if e.status == "manifest_only" else "skipped"] += 1
            r = _reason_key(e.reason)
            self.skipped[r] = self.skipped.get(r, 0) + 1

    def as_dict(self) -> dict:
        return {"files": self.files, "bytes": self.bytes, "folders": self.folders, "by_status": self.by_status,
                "by_category": dict(sorted(self.by_category.items())), "by_kind": self.by_kind,
                "by_deleted_status": self.by_deleted_status,
                "skipped": [{"reason": k, "count": v} for k, v in sorted(self.skipped.items(), key=lambda x: -x[1])],
                "app_data": self.app_data, "sample": self.sample, "manifest_rows": self.manifest_rows}


def _reason_key(r: str | None) -> str:
    r = r or "unspecified"
    if r.startswith(NOT_REACHABLE):
        return NOT_REACHABLE
    for pre in ("duplicate of", "carved duplicate of"):
        if r.startswith(pre):
            return pre + " another exported file (same SHA-256)"
    return r


def plan_summary(con, case_path: str, req: dict) -> dict:
    import time
    t0 = time.time()
    p = Planner(con, case_path, req)
    s = Summary()
    for e in p.entries():
        s.add(e)
    out = s.as_dict()
    warnings = []
    dest = req["output"].get("dest")
    fs = free_space(dest)
    need = s.bytes + 64 * 1024 * 1024
    out["free_space"] = fs
    out["free_space_ok"] = None if fs is None else fs >= need
    if out["free_space_ok"] is False:
        warnings.append(f"Not enough free space at the destination: {s.bytes} bytes to export, {fs} bytes free")
    if s.by_status.get("manifest_only"):
        warnings.append(f"{s.by_status['manifest_only']} file(s) are listed in the manifest only (overwritten or "
                        "content not available) - see 'skipped'")
    na = s.skipped.get(NOT_REACHABLE)
    if na:
        warnings.append(f"{na} file(s) can only be read from the disk image, which is not reachable now - "
                        "reconnect the image at its original path to export them")
    if req["output"]["kind"] == "folder" and req["output"].get("split_gb"):
        warnings.append("split_gb applies to ZIP output only")
    out["warnings"] = warnings
    out["mode"] = req["mode"]
    out["plan_seconds"] = round(time.time() - t0, 3)
    return out
