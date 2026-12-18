"""Portable cases and the self-contained guarantee.

  POST /api/cases/{c}/portable            export a NEW read-only case folder holding only the selected items -> job
  POST /api/cases/{c}/portable/preview    how many items / bytes a selection would contain (nothing written)
  GET  /api/cases/{c}/selfcheck           fast summary: natives stored vs not stored, missing blobs, source folders
  POST /api/cases/{c}/selfcheck/verify    job: re-hash every blob (+ portable manifest check)

A portable case is an ordinary case folder (case.db + store/ + exports/): any Case Examiner, including the free
reader edition, opens it. Item ids, vpaths and hashes are preserved, so findings and report references stay valid.
Blobs are copied chunk-wise as stored (no recompression) and their SHA-256 is re-computed while copying.

Item roles in a portable case
* selected items (+ family members and linked items when asked): complete - native, thumbnail, text, artifacts ...
* ancestors needed for the evidence tree that were not selected themselves: STRUCTURAL - the row (name, path,
  hashes) is kept so the tree and provenance stay intact, but no native/text is included (stored=0); they are listed
  in table `portable_structural`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from urllib.parse import quote

import zstandard as zstd
from fastapi import APIRouter, Body, HTTPException, Request

from analyser.core.cas import CHUNK_SIZE, PACK_ROLL
from analyser.core import audit_chain
from analyser.core.case import CASE_SUFFIX, SCHEMA_VERSION, TOOL_NAME, TOOL_VERSION, Case, _schema_text, slugify
from analyser.edition import case_flags

from ..api import jobs as jobs_mod
from ..api.search import QueryError, matching_ids
from ..api.state import actor_of, state_of
from ..api.util import iso, jloads

router = APIRouter()

SCOPES = ("findings", "tags", "search", "all")
MANIFEST_NAME = "PORTABLE_MANIFEST.json"
README_NAME = "README.txt"
FORMAT = "case-analyser-portable/1"

# Tables without a per-item column that are copied whole into every portable case.
DIMENSION_TABLES = {"custodians", "evidence", "keyword_lists", "keywords"}
# Handled explicitly (or deliberately not copied) - never by the generic rule.
SPECIAL_TABLES = {"case_info", "items", "blobs", "jobs", "audit", "entities", "entity_hits", "reports", "findings",
                  "finding_links", "finding_folders", "tags", "portable_structural", "sqlite_stat1", "comms"}
# Audit actions that describe the case as a whole (always carried over).
AUDIT_CASE_PREFIXES = ("case.", "evidence.", "ingest.", "verify", "hashset.", "job.", "portable.")


# ============================================================================================ selection
def _chunks(seq, n=800):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _q(n: int) -> str:
    return ",".join("?" * n)


def _folder_closure(con, folder_ids: list[int]) -> set[int]:
    kids: dict = {}
    for fid, parent in con.execute("SELECT id, parent_id FROM finding_folders"):
        kids.setdefault(parent, []).append(fid)
    out, todo = set(), list(folder_ids)
    while todo:
        f = todo.pop()
        if f in out:
            continue
        out.add(f)
        todo += kids.get(f, [])
    return out


def _finding_ids(con, spec: dict) -> list[int] | None:
    """Findings selected by a 'findings' scope (None = not a findings scope)."""
    if spec["scope"] != "findings":
        return None
    if spec.get("folder_ids"):
        fids = sorted(_folder_closure(con, spec["folder_ids"]))
        out = []
        for part in _chunks(fids):
            out += [r[0] for r in con.execute(f"SELECT id FROM findings WHERE folder_id IN ({_q(len(part))})", part)]
        return sorted(out)
    return [r[0] for r in con.execute("SELECT id FROM findings ORDER BY id")]


def resolve_selection(con, spec: dict) -> dict:
    """-> {full: [item ids, complete], structural: [ancestor ids], findings: [ids] | None (= decide by item)}"""
    scope = spec["scope"]
    ids: set[int] = set()
    fids = _finding_ids(con, spec)
    if scope == "all":
        ids = {r[0] for r in con.execute("SELECT id FROM items")}
    elif scope == "tags":
        tag_ids = spec.get("tag_ids") or []
        if tag_ids:
            for part in _chunks(tag_ids):
                ids.update(r[0] for r in con.execute(
                    f"SELECT item_id FROM item_tags WHERE tag_id IN ({_q(len(part))})", part))
        else:
            ids = {r[0] for r in con.execute("SELECT DISTINCT item_id FROM item_tags")}
    elif scope == "search":
        ids = set(matching_ids(con, spec.get("search") or {}))
    elif scope == "findings":
        for part in _chunks(fids):
            q = _q(len(part))
            ids.update(r[0] for r in con.execute(
                f"SELECT item_id FROM findings WHERE id IN ({q}) AND item_id IS NOT NULL", part))
            ids.update(r[0] for r in con.execute(
                f"SELECT a.item_id FROM findings f JOIN artifacts a ON a.id = f.artifact_id WHERE f.id IN ({q})", part))
    if scope != "all":
        if spec.get("include_linked", True):
            # linked data of the findings that travel with the case (examiner-excluded links stay out)
            if fids is None:
                base = []
                for part in _chunks(ids):
                    q = _q(len(part))
                    base += [r[0] for r in con.execute(
                        f"SELECT id FROM findings WHERE item_id IN ({q}) UNION SELECT f.id FROM findings f "
                        f"JOIN artifacts a ON a.id = f.artifact_id WHERE a.item_id IN ({q})", (*part, *part))]
            else:
                base = fids
            for part in _chunks(base):
                q = _q(len(part))
                ids.update(r[0] for r in con.execute(
                    f"SELECT item_id FROM finding_links WHERE finding_id IN ({q}) AND included=1 "
                    f"AND item_id IS NOT NULL", part))
                ids.update(r[0] for r in con.execute(
                    f"SELECT a.item_id FROM finding_links l JOIN artifacts a ON a.id = l.artifact_id "
                    f"WHERE l.finding_id IN ({q}) AND l.included=1", part))
        if spec.get("include_family", True):
            fams = set()
            for part in _chunks(ids):
                fams.update(r[0] for r in con.execute(
                    f"SELECT DISTINCT family_id FROM items WHERE id IN ({_q(len(part))}) AND family_id IS NOT NULL",
                    part))
            for part in _chunks(fams):
                ids.update(r[0] for r in con.execute(
                    f"SELECT id FROM items WHERE family_id IN ({_q(len(part))})", part))
    # keep only ids that exist; add ancestors as structural rows
    existing: set[int] = set()
    for part in _chunks(ids):
        existing.update(r[0] for r in con.execute(f"SELECT id FROM items WHERE id IN ({_q(len(part))})", part))
    structural: set[int] = set()
    if scope != "all":
        frontier = set(existing)
        while frontier:
            parents: set[int] = set()
            for part in _chunks(frontier):
                parents.update(r[0] for r in con.execute(
                    f"SELECT DISTINCT parent_id FROM items WHERE id IN ({_q(len(part))}) AND parent_id IS NOT NULL",
                    part))
            frontier = parents - existing - structural
            structural |= frontier
    return {"full": sorted(existing), "structural": sorted(structural), "findings": fids}


def _selection_stats(con, sel: dict) -> dict:
    n_files = n_bytes = 0
    for part in _chunks(sel["full"]):
        r = con.execute(f"SELECT COUNT(*), COALESCE(SUM(size),0) FROM items WHERE is_dir=0 AND id IN ({_q(len(part))})",
                        part).fetchone()
        n_files += r[0]
        n_bytes += r[1]
    return {"items": len(sel["full"]), "files": n_files, "bytes": n_bytes, "structural_items": len(sel["structural"]),
            "findings": (len(sel["findings"]) if sel["findings"] is not None else None)}


# ============================================================================================== request
def _int_list(v, what: str) -> list[int]:
    if v in (None, ""):
        return []
    if not isinstance(v, list):
        raise HTTPException(400, f"{what} must be a list of ids")
    try:
        return sorted({int(x) for x in v})
    except (TypeError, ValueError):
        raise HTTPException(400, f"{what} must be a list of ids")


def _spec(body: dict) -> dict:
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected a JSON object")
    scope = str(body.get("scope") or "").strip().lower()
    if scope not in SCOPES:
        raise HTTPException(400, f"scope must be one of: {', '.join(SCOPES)}")
    spec = {"scope": scope, "folder_ids": _int_list(body.get("folder_ids"), "folder_ids"),
            "tag_ids": _int_list(body.get("tag_ids"), "tag_ids"),
            "include_family": bool(body.get("include_family", True)),
            "include_linked": bool(body.get("include_linked", True)),
            "include_reports": bool(body.get("include_reports", False))}
    if scope == "search":
        if not isinstance(body.get("search"), dict):
            raise HTTPException(400, "search (a search request object) is required for scope 'search'")
        spec["search"] = body["search"]
    return spec


def _resolve(con, spec: dict) -> dict:
    for fid in spec["folder_ids"]:
        if not con.execute("SELECT 1 FROM finding_folders WHERE id=?", (fid,)).fetchone():
            raise HTTPException(404, f"Finding folder not found: {fid}")
    for tid in spec["tag_ids"]:
        if not con.execute("SELECT 1 FROM tags WHERE id=?", (tid,)).fetchone():
            raise HTTPException(404, f"Tag not found: {tid}")
    try:
        return resolve_selection(con, spec)
    except QueryError as e:
        raise HTTPException(400, str(e))


def folder_name(name: str) -> str:
    return (re.sub(r"-{2,}", "-", slugify(name)) or "case") + CASE_SUFFIX


def _inside(path: str, parent: str) -> bool:
    a, b = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(parent))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


@router.post("/cases/{c}/portable/preview")
def portable_preview(c: str, request: Request, body: dict = Body(...)):
    spec = _spec(body)
    with state_of(request).ro(c) as case:
        sel = _resolve(case.db, spec)
        out = _selection_stats(case.db, sel)
        out["scope"] = spec["scope"]
        return out


@router.post("/cases/{c}/portable")
def portable_export(c: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    spec = _spec(body)
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    if len(name) > 120:
        raise HTTPException(400, "name is too long")
    raw_dest = str(body.get("dest_dir") or "").strip().strip('"')
    if not raw_dest:
        raise HTTPException(400, "dest_dir (destination folder) is required")
    dest_dir = os.path.abspath(os.path.expanduser(raw_dest))
    if not os.path.isdir(dest_dir):
        raise HTTPException(400, f"Destination folder does not exist: {dest_dir}")
    note = str(body.get("note") or "").strip()[:4000]
    with st.ro(c) as case:
        src_path = case.path
        sel = _resolve(case.db, spec)
        stats = _selection_stats(case.db, sel)
    if _inside(dest_dir, src_path):
        raise HTTPException(400, "Choose a destination outside the case folder")
    target = os.path.join(dest_dir, folder_name(name))
    if os.path.exists(target) or os.path.exists(target + ".partial"):
        raise HTTPException(409, f"Already exists: {target} - choose another name or folder")
    if not sel["full"] and not sel["findings"]:
        raise HTTPException(400, "Nothing to export: the selection contains no items")
    try:
        probe = os.path.join(dest_dir, f".ca-write-test-{os.getpid()}")
        with open(probe, "w"):
            pass
        os.remove(probe)
    except OSError as e:
        raise HTTPException(400, f"Destination folder is not writable: {dest_dir} ({e.strerror or e})")
    params = {"scope": spec["scope"], "name": name, "dest": target, "note": note, "items": stats["items"],
              "bytes": stats["bytes"], "include_family": spec["include_family"],
              "include_linked": spec["include_linked"], "include_reports": spec["include_reports"],
              "folder_ids": spec["folder_ids"], "tag_ids": spec["tag_ids"], "search": spec.get("search")}
    with st.rw(path=src_path) as case:
        job_id = case.job_create("portable", params)
    st.start_job_thread(src_path, job_id, run_portable, src_path, job_id, c, spec, sel, name, target, note,
                        actor_of(request))
    return {"job_id": job_id, "dest": target, **stats}


# =============================================================================================== export
def _uri(path: str, query: str = "") -> str:
    p = os.path.abspath(path).replace("\\", "/")
    return "file:" + ("/" if not p.startswith("/") else "") + quote(p, safe="/:") + ("?" + query if query else "")


def _sha_file(path: str) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


def _tables(con, schema: str) -> dict[str, list[str]]:
    """Ordinary tables of an attached schema -> column names (virtual tables and their shadow tables excluded)."""
    rows = con.execute(f"SELECT name, sql FROM {schema}.sqlite_master WHERE type='table'").fetchall()
    virtual = [r[0] for r in rows if (r[1] or "").lstrip().upper().startswith("CREATE VIRTUAL")]
    out = {}
    for name, _sql in rows:
        if name.startswith("sqlite_") or name in virtual or any(name.startswith(v + "_") for v in virtual):
            continue
        out[name] = [r[1] for r in con.execute(f'PRAGMA {schema}.table_info("{name}")')]
    return out


def items_digest(con, schema: str = "main") -> str:
    """SHA-256 over 'id<TAB>sha256<TAB>size<TAB>vpath<LF>' of every item in id order (re-computable any time)."""
    h = hashlib.sha256()
    for r in con.execute(f"SELECT id, sha256, size, vpath FROM {schema}.items ORDER BY id"):
        h.update(f"{r[0]}\t{r[1] or ''}\t{'' if r[2] is None else r[2]}\t{r[3]}\n".encode("utf-8"))
    return h.hexdigest()


class _PackWriter:
    """Appends stored blob bytes to pack files in a new store, hashing each pack file as it is written."""

    def __init__(self, store_dir: str):
        self.dir = store_dir
        self.n = 0
        self.f = None
        self.h = None
        self.size = 0
        self.packs: list[dict] = []

    def _roll(self):
        self._finish()
        self.n += 1
        self.f = open(os.path.join(self.dir, f"pack-{self.n:05d}.dat"), "wb")
        self.h = hashlib.sha256()
        self.size = 0

    def _finish(self):
        if self.f is not None:
            self.f.flush()
            os.fsync(self.f.fileno())
            self.f.close()
            self.packs.append({"file": f"pack-{self.n:05d}.dat", "bytes": self.size, "sha256": self.h.hexdigest()})
            self.f = None

    def begin(self) -> tuple[int, int]:
        if self.f is None or self.size >= PACK_ROLL:
            self._roll()
        return self.n, self.size

    def write(self, b: bytes):
        self.f.write(b)
        self.h.update(b)
        self.size += len(b)

    def close(self) -> list[dict]:
        self._finish()
        return self.packs


def _copy_blobs(dst, src_store: str, dst_store: str, progress) -> dict:
    """Re-pack every blob listed in temp._blobs from the source store. Stored chunks are copied as they are
    (no recompression); the original bytes are re-hashed on the way and must match the blob's SHA-256."""
    dctx = zstd.ZstdDecompressor()
    rows = dst.execute("SELECT b.sha256, b.pack_no, b.offset, b.orig_len, b.chunks FROM src.blobs b "
                       "JOIN temp._blobs w ON w.sha256 = b.sha256 ORDER BY b.pack_no, b.offset").fetchall()
    writer = _PackWriter(dst_store)
    out_rows, total_orig, total_stored = [], 0, 0
    cur_no, cur_f = None, None
    try:
        for i, (sha, pack_no, offset, orig_len, chunks_json) in enumerate(rows, 1):
            if pack_no != cur_no:
                if cur_f:
                    cur_f.close()
                cur_f = open(os.path.join(src_store, f"pack-{pack_no:05d}.dat"), "rb")
                cur_no = pack_no
            cur_f.seek(offset)
            new_no, new_off = writer.begin()
            h, n = hashlib.sha256(), 0
            for stored_len, codec in json.loads(chunks_json):
                raw = cur_f.read(stored_len)
                if len(raw) != stored_len:
                    raise RuntimeError(f"Source store is truncated: blob {sha} (pack {pack_no})")
                data = dctx.decompress(raw, max_output_size=CHUNK_SIZE) if codec == "z" else raw
                h.update(data)
                n += len(data)
                writer.write(raw)
                total_stored += stored_len
            if h.hexdigest() != sha or n != orig_len:
                raise RuntimeError(f"Source blob failed SHA-256 verification: {sha} - run Verify on the source case")
            out_rows.append((sha, new_no, new_off, orig_len, chunks_json))
            total_orig += orig_len
            if i % 25 == 0 or i == len(rows):
                progress(i, len(rows))
    finally:
        if cur_f:
            cur_f.close()
        packs = writer.close()
    dst.executemany("INSERT INTO blobs(sha256, pack_no, offset, orig_len, chunks) VALUES (?,?,?,?,?)", out_rows)
    return {"count": len(out_rows), "bytes_original": total_orig, "bytes_stored": total_stored, "packs": packs}


def _copy_database(dst, sel: dict, spec: dict, warnings: list[str], notes: list[str]) -> dict:
    """Copy the selected rows from the attached source (schema `src`) into the new case (schema `main`)."""
    everything = spec["scope"] == "all"
    dst.execute("CREATE TEMP TABLE _sel(id INTEGER PRIMARY KEY)")
    dst.execute("CREATE TEMP TABLE _struct(id INTEGER PRIMARY KEY)")
    dst.execute("CREATE TEMP TABLE _find(id INTEGER PRIMARY KEY)")
    dst.execute("CREATE TEMP TABLE _blobs(sha256 TEXT PRIMARY KEY)")
    dst.executemany("INSERT INTO temp._sel VALUES (?)", [(i,) for i in sel["full"]])
    dst.executemany("INSERT INTO temp._struct VALUES (?)", [(i,) for i in sel["structural"]])
    src_t, dst_t = _tables(dst, "src"), _tables(dst, "main")

    def cols(t: str) -> str:
        return ", ".join(f'"{c}"' for c in src_t[t] if c in dst_t[t])

    def copy(t: str, where: str = "", params=()):
        c = cols(t)
        dst.execute(f'INSERT INTO main."{t}"({c}) SELECT {c} FROM src."{t}" {where}', params)

    # ---- items: complete rows, then structural ancestors (no native, no thumbnail)
    copy("items", "WHERE id IN (SELECT id FROM temp._sel)")
    copy("items", "WHERE id IN (SELECT id FROM temp._struct)")
    dst.execute("UPDATE main.items SET stored=0, thumb_sha256=NULL WHERE id IN (SELECT id FROM temp._struct)")
    dst.execute("INSERT INTO main.portable_structural(item_id) SELECT id FROM temp._struct")
    dst.execute("UPDATE main.items SET dup_of=NULL WHERE dup_of IS NOT NULL AND dup_of NOT IN (SELECT id FROM main.items)")
    dst.execute("INSERT INTO main.fts_items(rowid, name, content, meta) SELECT rowid, name, content, meta "
                "FROM src.fts_items WHERE rowid IN (SELECT id FROM temp._sel)")
    dst.execute("INSERT INTO main.fts_items(rowid, name, content, meta) SELECT rowid, name, '', '' "
                "FROM src.fts_items WHERE rowid IN (SELECT id FROM temp._struct)")

    # ---- findings
    if everything:
        dst.execute("INSERT INTO temp._find SELECT id FROM src.findings")
    elif sel["findings"] is not None:
        dst.executemany("INSERT INTO temp._find VALUES (?)", [(i,) for i in sel["findings"]])
    else:
        dst.execute("INSERT INTO temp._find SELECT f.id FROM src.findings f LEFT JOIN src.artifacts a "
                    "ON a.id = f.artifact_id WHERE COALESCE(f.item_id, a.item_id) IN (SELECT id FROM temp._sel)")
    copy("findings", "WHERE id IN (SELECT id FROM temp._find)")
    if everything:
        copy("finding_folders")
    else:
        dst.execute(
            "WITH RECURSIVE up(id) AS (SELECT DISTINCT folder_id FROM main.findings WHERE folder_id IS NOT NULL "
            "UNION SELECT f.parent_id FROM src.finding_folders f JOIN up ON up.id = f.id WHERE f.parent_id IS NOT NULL) "
            f"INSERT INTO main.finding_folders({cols('finding_folders')}) SELECT {cols('finding_folders')} "
            "FROM src.finding_folders WHERE id IN (SELECT id FROM up)")

    # ---- per-item tables (generic: any table with an item_id column, including future feature tables)
    skipped = []
    for t in src_t:
        if t in SPECIAL_TABLES:
            continue
        if t not in dst_t:
            skipped.append(t)
            continue
        c = src_t[t]
        if "item_id" in c:
            copy(t, "WHERE item_id IN (SELECT id FROM temp._sel)" + ("" if not everything else " OR item_id IS NULL"))
        elif "finding_id" in c:
            copy(t, "WHERE finding_id IN (SELECT id FROM temp._find)")
        elif "artifact_id" in c:
            copy(t, "WHERE artifact_id IN (SELECT id FROM main.artifacts)")
        elif everything or t in DIMENSION_TABLES:
            copy(t)
        else:
            skipped.append(t)
    if skipped:
        notes.append("Not carried over (case configuration, not item data): " + ", ".join(sorted(skipped)))
    dst.execute("INSERT INTO main.fts_artifacts(rowid, title, body) SELECT rowid, title, body FROM src.fts_artifacts "
                "WHERE rowid IN (SELECT id FROM main.artifacts)")
    copy("comms", "WHERE item_id IN (SELECT id FROM temp._sel) AND (artifact_id IS NULL OR artifact_id IN "
                  "(SELECT id FROM main.artifacts))")
    if everything:
        copy("comms", "WHERE item_id IS NULL AND (artifact_id IS NULL OR artifact_id IN (SELECT id FROM main.artifacts))")

    # ---- entities seen in the copied items, or bookmarked / linked by a copied finding
    if everything:
        copy("entities")
    else:
        copy("entities", "WHERE id IN (SELECT entity_id FROM src.entity_hits WHERE item_id IN (SELECT id FROM temp._sel) "
                         "UNION SELECT entity_id FROM main.findings WHERE entity_id IS NOT NULL "
                         "UNION SELECT entity_id FROM src.finding_links WHERE entity_id IS NOT NULL AND included=1 "
                         "AND finding_id IN (SELECT id FROM temp._find))")
    copy("entity_hits", "WHERE item_id IN (SELECT id FROM temp._sel)")

    # ---- finding links: keep those whose target travels with the case
    keep = ("finding_id IN (SELECT id FROM temp._find) "
            "AND (item_id IS NULL OR item_id IN (SELECT id FROM temp._sel)) "
            "AND (artifact_id IS NULL OR artifact_id IN (SELECT id FROM main.artifacts)) "
            "AND (entity_id IS NULL OR entity_id IN (SELECT id FROM main.entities))")
    copy("finding_links", "WHERE " + keep)
    total_links = dst.execute("SELECT COUNT(*) FROM src.finding_links WHERE finding_id IN (SELECT id FROM temp._find)").fetchone()[0]
    kept_links = dst.execute("SELECT COUNT(*) FROM main.finding_links").fetchone()[0]

    # ---- tags (definitions in use)
    if everything:
        copy("tags")
    else:
        copy("tags", "WHERE id IN (SELECT tag_id FROM main.item_tags UNION SELECT tag_id FROM main.artifact_tags)")

    # ---- generated reports (optional): rows now, files later
    if spec.get("include_reports") and "reports" in src_t:
        copy("reports", "WHERE files IS NOT NULL")

    # ---- audit trail: case-level events + events about what travels with the case
    if everything:
        copy("audit")
    else:
        like = " OR ".join("action LIKE ?" for _ in AUDIT_CASE_PREFIXES)
        copy("audit", f"WHERE ({like}) "
                      "OR (action LIKE 'item.%' AND CAST(target AS INTEGER) IN (SELECT id FROM temp._sel)) "
                      "OR (action LIKE 'finding.%' AND target LIKE 'finding:%' AND CAST(substr(target, 9) AS INTEGER) "
                      "IN (SELECT id FROM temp._find)) "
                      "OR (action LIKE 'tag.%' AND target IN (SELECT name FROM main.tags))"
                      + (" OR action LIKE 'report.%'" if spec.get("include_reports") else "")
                      + " ORDER BY id", [p + "%" for p in AUDIT_CASE_PREFIXES])

    # ---- blobs wanted: natives + thumbnails of complete items (everything: the whole store)
    if everything:
        dst.execute("INSERT INTO temp._blobs SELECT sha256 FROM src.blobs")
    else:
        dst.execute("INSERT OR IGNORE INTO temp._blobs SELECT sha256 FROM main.items WHERE stored=1 AND sha256 IS NOT NULL "
                    "AND id IN (SELECT id FROM temp._sel)")
        dst.execute("INSERT OR IGNORE INTO temp._blobs SELECT thumb_sha256 FROM main.items WHERE thumb_sha256 IS NOT NULL")
    missing = dst.execute("SELECT COUNT(*) FROM temp._blobs WHERE sha256 NOT IN (SELECT sha256 FROM src.blobs)").fetchone()[0]
    if missing:
        warnings.append(f"{missing} blob(s) referenced by the selection are missing from the source store")
    return {"links_total": total_links, "links_kept": kept_links, "links_dropped": total_links - kept_links,
            "blobs_missing_in_source": missing}


def _fk_cleanup(dst, warnings: list[str]) -> int:
    """Remove rows of generically copied tables that reference something that did not travel."""
    removed = 0
    for _ in range(5):
        bad = dst.execute("PRAGMA main.foreign_key_check").fetchall()
        if not bad:
            break
        by_table: dict[str, set] = {}
        for table, rowid, _parent, _fk in bad:
            if rowid is not None:
                by_table.setdefault(table, set()).add(rowid)
        if not by_table:
            break
        for table, rowids in by_table.items():
            for part in _chunks(rowids):
                dst.execute(f'DELETE FROM main."{table}" WHERE rowid IN ({_q(len(part))})', part)
            removed += len(rowids)
            warnings.append(f"{len(rowids)} row(s) of {table} referred to data outside the selection and were left out")
    return removed


README = """{title}
{underline}

PORTABLE CASE (read-only)   -   {tool} {version}

This folder is a complete, self-contained copy of selected material from the case
"{source}". It does not need the original evidence, the original case or a
network connection. Nothing in it can be changed: tagging, bookmarking and report
generation are disabled.

How to open it
  1. Install the free Case Examiner (reader edition - no licence required), or use any
     Case Analyser installation of version {version} or later.
  2. Start Case Examiner, choose File > Open case... and select this folder
     ("{folder}"), or double-click the file case.db inside it.
  3. Keep the folder together: case.db, the store folder and {manifest} belong to
     each other. Copy the whole folder when you pass it on.

What it contains
  Items (complete, with original file)   {items}
  Tree-only entries (parent folders)     {structural}
  Findings (examiner bookmarks)          {findings}
  Stored content                         {bytes} bytes in {blobs} objects
  Scope of this copy                     {scope}
  Created                                {created} by {by}
{note}
Integrity
  {manifest} lists the SHA-256 of every pack file in the store folder and a digest
  over all item hashes. In Case Examiner open "Portable case" and press Verify to
  re-hash every stored object and compare the folder against that manifest.
  SHA-256 of {manifest} at creation is recorded in the source case's audit log and
  in the export record handed over with this folder.

Item numbers, paths and hash values are identical to the source case, so references
in reports remain valid.
"""


def run_portable(src_path: str, job_id: int, src_id: str, spec: dict, sel: dict, name: str, target: str, note: str,
                 actor: str | None = None):
    case = Case(src_path)
    partial = target + ".partial"
    dst = None
    try:
        jobs_mod._start(case, job_id, "selecting")
        src_chain = audit_chain.source_anchor(case.db)    # source chain head at export (recorded in the copy)
        os.makedirs(os.path.join(partial, "store"))
        os.makedirs(os.path.join(partial, "exports"))
        db_file = os.path.join(partial, "case.db")
        dst = sqlite3.connect(_uri(db_file), uri=True, timeout=60, isolation_level=None)
        dst.execute("PRAGMA journal_mode=DELETE")
        dst.execute("PRAGMA synchronous=OFF")
        schema, stamp = _schema_text()
        dst.executescript(schema)
        dst.execute("PRAGMA foreign_keys=OFF")    # (schema.sql turns them on) bulk copy first, checked afterwards
        dst.execute("ATTACH DATABASE ? AS src", (_uri(os.path.join(src_path, "case.db"), "mode=ro"),))
        warnings: list[str] = []
        notes: list[str] = []
        now = time.time()
        dst.execute("BEGIN")
        case.job_update(job_id, phase="copying records", total=len(sel["full"]), done=0)
        db_stats = _copy_database(dst, sel, spec, warnings, notes)
        if jobs_mod._cancelled(case, job_id):
            raise jobs_mod.Cancelled()

        case.job_update(job_id, phase="copying stored files", done=0,
                        total=dst.execute("SELECT COUNT(*) FROM temp._blobs").fetchone()[0])

        def progress(i, n):
            if jobs_mod._cancelled(case, job_id):
                raise jobs_mod.Cancelled()
            case.job_update(job_id, done=i, total=n)

        blob_stats = _copy_blobs(dst, os.path.join(src_path, "store"), os.path.join(partial, "store"), progress)

        case.job_update(job_id, phase="finalising")
        removed = _fk_cleanup(dst, warnings)
        src_info = {r[0]: r[1] for r in dst.execute("SELECT key, value FROM src.case_info")}
        src_name = src_info.get("name") or src_id
        info = dict(src_info)
        root_of = src_info.get("portable_of") or src_name      # a portable of a portable still names the original
        info.update({"name": name, "schema_version": str(SCHEMA_VERSION), "schema_stamp": stamp,
                     "read_only": "1", "self_contained": "1", "portable_of": root_of,
                     "portable_of_id": src_info.get("portable_of_id") or src_id,
                     "portable_source_path": src_path, "portable_created_at": str(now),
                     "portable_created_by": actor or "", "portable_note": note,
                     "portable_scope": json.dumps({k: v for k, v in spec.items() if v not in (None, [], "")}),
                     "portable_tool_version": TOOL_VERSION})
        if db_stats["links_dropped"]:
            info["portable_dropped_links"] = str(db_stats["links_dropped"])
        dst.executemany("INSERT OR REPLACE INTO main.case_info(key, value) VALUES (?,?)", list(info.items()))

        counts = {
            "items": len(sel["full"]), "structural_items": len(sel["structural"]),
            "files": dst.execute("SELECT COUNT(*) FROM main.items WHERE is_dir=0 AND id IN (SELECT id FROM temp._sel)").fetchone()[0],
            "bytes": dst.execute("SELECT COALESCE(SUM(size),0) FROM main.items WHERE is_dir=0 AND id IN (SELECT id FROM temp._sel)").fetchone()[0],
            "findings": dst.execute("SELECT COUNT(*) FROM main.findings").fetchone()[0],
            "finding_links": db_stats["links_kept"], "dropped_links": db_stats["links_dropped"],
            "tags": dst.execute("SELECT COUNT(*) FROM main.tags").fetchone()[0],
            "tagged_items": dst.execute("SELECT COUNT(DISTINCT item_id) FROM main.item_tags").fetchone()[0],
            "blobs": blob_stats["count"], "bytes_original": blob_stats["bytes_original"],
            "bytes_stored": blob_stats["bytes_stored"], "reports": 0,
        }
        if db_stats["links_dropped"]:
            notes.append(f"{db_stats['links_dropped']} linked-data reference(s) of the findings point to items that are "
                            f"not part of this portable case and were left out")
        # generated reports
        report_files = []
        if spec.get("include_reports"):
            for rid, files in dst.execute("SELECT id, files FROM main.reports").fetchall():
                for f in jloads(files, []) or []:
                    fn = os.path.basename(str(f.get("file") or ""))
                    s = os.path.join(src_path, "exports", fn)
                    if fn and os.path.isfile(s):
                        shutil.copy2(s, os.path.join(partial, "exports", fn))
                        digest, size = _sha_file(os.path.join(partial, "exports", fn))
                        if f.get("sha256") and digest != f["sha256"]:
                            warnings.append(f"Report file {fn} does not match its recorded SHA-256")
                        report_files.append({"file": "exports/" + fn, "bytes": size, "sha256": digest})
                    else:
                        warnings.append(f"Report file missing in the source case: {fn}")
            counts["reports"] = dst.execute("SELECT COUNT(*) FROM main.reports").fetchone()[0]
        digest_items = items_digest(dst)
        detail = {"source": src_name, "source_id": src_id, "scope": spec["scope"], "items": counts["items"],
                  "blobs": counts["blobs"], "items_digest": digest_items, "note": note or None,
                  "dropped_links": db_stats["links_dropped"] or None}
        # the copy starts a NEW tamper-evident chain bound to the source chain head (analyser/core/audit_chain.py)
        audit_chain.start_derived_chain(dst, {"case_id": src_id, "case_name": src_name, **src_chain})
        dst.execute("INSERT INTO main.audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                    (now, actor, "portable.create", name, json.dumps({k: v for k, v in detail.items() if v is not None})))
        audit_chain.seal(dst)
        new_chain = audit_chain.anchor(dst)
        evidence = [{"id": r[0], "label": r[1], "manifest_sha256": r[2], "item_count": r[3], "total_bytes": r[4]}
                    for r in dst.execute("SELECT id, label, manifest_sha256, item_count, total_bytes FROM main.evidence")]
        dst.execute("COMMIT")
        dst.execute("DETACH DATABASE src")
        dst.execute("PRAGMA foreign_keys=ON")
        dst.execute("ANALYZE")
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("The new case database failed its integrity check")
        dst.close()
        dst = None

        src_manifest = os.path.join(src_path, "manifest.json")
        db_sha, db_size = _sha_file(db_file)
        manifest = {
            "format": FORMAT, "tool": TOOL_NAME, "tool_version": TOOL_VERSION, "schema_version": SCHEMA_VERSION,
            "name": name, "folder": os.path.basename(target), "read_only": True,
            "created_at": iso(now), "created_by": actor, "note": note or None,
            "audit_chain": new_chain,
            "source": {"case_id": src_id, "name": src_name, "path": src_path, "audit_chain": src_chain,
                       "created_at": iso(src_info.get("created_at")), "examiner": src_info.get("examiner"),
                       "manifest_sha256": _sha_file(src_manifest)[0] if os.path.isfile(src_manifest) else None,
                       "evidence": evidence},
            "scope": {k: v for k, v in spec.items() if v not in (None, [], "")},
            "counts": counts, "items_digest": digest_items,
            "items_digest_method": "sha256 of 'id<TAB>sha256<TAB>size<TAB>vpath<LF>' per item, id order, UTF-8",
            "packs": [dict(p, file="store/" + p["file"]) for p in blob_stats["packs"]],
            "reports": report_files,
            "case_db": {"bytes": db_size, "sha256_at_export": db_sha,
                        "note": "case.db keeps receiving audit records when the case is opened; "
                                "the packs and the items digest do not change"},
            "notes": notes, "warnings": warnings,
        }
        with open(os.path.join(partial, MANIFEST_NAME), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        man_sha, _ = _sha_file(os.path.join(partial, MANIFEST_NAME))
        title = f"{name}"
        with open(os.path.join(partial, README_NAME), "w", encoding="utf-8", newline="\r\n") as f:
            f.write(README.format(
                title=title, underline="=" * len(title), tool=TOOL_NAME, version=TOOL_VERSION, source=src_name,
                folder=os.path.basename(target), manifest=MANIFEST_NAME, items=counts["items"],
                structural=counts["structural_items"], findings=counts["findings"], bytes=counts["bytes_original"],
                blobs=counts["blobs"], scope=spec["scope"], created=iso(now), by=actor or "unknown",
                note=("\nNote from the examiner\n  " + note.replace("\n", "\n  ") + "\n") if note else ""))
        with open(os.path.join(partial, "manifest.json"), "w", encoding="utf-8") as f:   # ordinary case manifest
            json.dump({"tool": TOOL_NAME, "tool_version": TOOL_VERSION, "case": info, "evidence": evidence,
                       "packs": {p["file"]: p["bytes"] for p in blob_stats["packs"]}, "written_at": now,
                       "portable_manifest_sha256": man_sha, "audit_chain": new_chain,
                       "source_audit_chain": dict(src_chain, case_id=src_id)}, f, indent=2)
        os.replace(partial, target)
        result = {"path": target, "name": name, "manifest": os.path.join(target, MANIFEST_NAME),
                  "manifest_sha256": man_sha, "items_digest": digest_items, "counts": counts,
                  "packs": len(blob_stats["packs"]), "warnings": warnings, "notes": notes, "fk_rows_removed": removed,
                  "bytes_on_disk": db_size + sum(p["bytes"] for p in blob_stats["packs"])}
        case.job_update(job_id, status="done", phase="done", result=result, finished_at=time.time(),
                        message=f"Portable case created: {counts['items']} items, {counts['blobs']} stored objects")
        case.audit("portable.export", actor=actor, target=name,
                   detail={"path": target, "scope": spec["scope"], "items": counts["items"], "blobs": counts["blobs"],
                           "manifest_sha256": man_sha, "items_digest": digest_items, "note": note or None,
                           "source_chain_head": {k: src_chain.get(k) for k in ("head_id", "head_hash")},
                           "copy_chain_id": new_chain.get("chain_id"),
                           "dropped_links": db_stats["links_dropped"]})
        case.db.commit()
    except BaseException as exc:  # noqa: BLE001
        try:
            if dst is not None:
                dst.close()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(partial, ignore_errors=True)
        jobs_mod._fail(src_path, job_id, exc)
    finally:
        case.close()


# ============================================================================================ selfcheck
def _evidence_status(con) -> list[dict]:
    out = []
    for r in con.execute("SELECT id, label, source_root, options, status FROM evidence ORDER BY id"):
        opts = jloads(r[3], {}) or {}
        out.append({"id": r[0], "label": r[1], "source_root": r[2], "status": r[4],
                    "store_natives": opts.get("store_natives") is not False,
                    "source_available": bool(r[2]) and (os.path.isdir(r[2]) or (opts.get("kind") in ("file", "image")
                                                                               and os.path.isfile(r[2])))})
    return out


def selfcheck_summary(case: Case) -> dict:
    con = case.db
    flags = case_flags(con)
    files, stored, size_all, size_stored = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(stored),0), COALESCE(SUM(size),0), "
        "COALESCE(SUM(CASE WHEN stored=1 THEN size ELSE 0 END),0) FROM items WHERE is_dir=0").fetchone()
    structural = con.execute("SELECT COUNT(*) FROM portable_structural").fetchone()[0]
    structural_files = con.execute("SELECT COUNT(*) FROM items WHERE is_dir=0 AND id IN "
                                   "(SELECT item_id FROM portable_structural)").fetchone()[0]
    reasons = [{"status": r[0], "count": r[1]} for r in con.execute(
        "SELECT status, COUNT(*) FROM items WHERE is_dir=0 AND stored=0 AND id NOT IN "
        "(SELECT item_id FROM portable_structural) GROUP BY status ORDER BY 2 DESC")]
    missing = con.execute("SELECT COUNT(*) FROM items WHERE stored=1 AND sha256 IS NOT NULL "
                          "AND sha256 NOT IN (SELECT sha256 FROM blobs)").fetchone()[0]
    missing_thumbs = con.execute("SELECT COUNT(*) FROM items WHERE thumb_sha256 IS NOT NULL "
                                 "AND thumb_sha256 NOT IN (SELECT sha256 FROM blobs)").fetchone()[0]
    n_blobs, b_orig = con.execute("SELECT COUNT(*), COALESCE(SUM(orig_len),0) FROM blobs").fetchone()
    store = os.path.join(case.path, "store")
    packs, missing_packs = [], []
    for (n,) in con.execute("SELECT DISTINCT pack_no FROM blobs ORDER BY 1"):
        f = os.path.join(store, f"pack-{n:05d}.dat")
        if os.path.isfile(f):
            packs.append({"file": os.path.basename(f), "bytes": os.path.getsize(f)})
        else:
            missing_packs.append(os.path.basename(f))
    not_stored = files - stored - structural_files
    evidence = _evidence_status(con)
    last = con.execute("SELECT id, status, result, finished_at, message FROM jobs WHERE kind='verify' "
                       "AND status IN ('done','failed') ORDER BY id DESC LIMIT 1").fetchone()
    has_manifest = os.path.isfile(os.path.join(case.path, MANIFEST_NAME))
    ok = missing == 0 and not missing_packs and flags["self_contained"]
    if missing or missing_packs:
        verdict = "Stored content is missing - the case is damaged or incomplete"
    elif not flags["self_contained"]:
        verdict = "NOT self-contained: some evidence was indexed without storing the original files"
    elif not_stored:
        verdict = "Self-contained. Some files have no stored copy because they could not be read at processing time"
    else:
        verdict = "Self-contained: every file is stored inside the case folder; the source is not needed"
    return {
        **flags, "ok": ok, "verdict": verdict,
        "items": {"files": files, "stored": stored, "not_stored": not_stored, "not_stored_by_status": reasons,
                  "structural": structural, "structural_files": structural_files, "bytes": size_all, "bytes_stored": size_stored},
        "blobs": {"count": n_blobs, "bytes_original": b_orig, "bytes_on_disk": sum(p["bytes"] for p in packs),
                  "missing": missing, "missing_thumbnails": missing_thumbs},
        "packs": packs, "missing_packs": missing_packs, "evidence": evidence,
        "source_needed": False if flags["self_contained"] else True,
        "portable_manifest": has_manifest,
        "last_verify": None if last is None else {"job_id": last[0], "status": last[1], "result": jloads(last[2]),
                                                  "finished_at": iso(last[3]), "message": last[4]},
    }


@router.get("/cases/{c}/selfcheck")
def selfcheck(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return selfcheck_summary(case)


def check_manifest(case: Case, progress=None) -> dict | None:
    """Compare a portable case folder with its PORTABLE_MANIFEST.json (None when there is no manifest)."""
    mf = os.path.join(case.path, MANIFEST_NAME)
    if not os.path.isfile(mf):
        return None
    out = {"manifest_sha256": _sha_file(mf)[0], "packs_ok": 0, "packs_failed": [], "items_digest_ok": None}
    try:
        with open(mf, encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        out["error"] = f"Manifest unreadable: {e}"
        return out
    for i, p in enumerate(m.get("packs") or [], 1):
        f = os.path.join(case.path, *str(p.get("file", "")).split("/"))
        good = os.path.isfile(f) and _sha_file(f)[0] == p.get("sha256")
        if good:
            out["packs_ok"] += 1
        else:
            out["packs_failed"].append(p.get("file"))
        if progress:
            progress(i)
    out["items_digest_ok"] = items_digest(case.db) == m.get("items_digest")
    out["ok"] = not out["packs_failed"] and bool(out["items_digest_ok"])
    return out


def run_selfverify(case_path: str, job_id: int, actor: str | None = None):
    """Re-hash every blob (same check as POST /verify) + missing-blob check + portable manifest comparison."""
    case = Case(case_path)
    try:
        jobs_mod._start(case, job_id, "verify")
        shas = [r[0] for r in case.db.execute("SELECT sha256 FROM blobs ORDER BY pack_no, offset")]
        case.job_update(job_id, total=len(shas), done=0)
        ok, failed = 0, []
        for i, sha in enumerate(shas, 1):
            try:
                good = case.cas.verify(sha)
            except Exception:  # noqa: BLE001
                good = False
            if good:
                ok += 1
            else:
                failed.append(sha)
            if i % 50 == 0 or i == len(shas):
                if jobs_mod._cancelled(case, job_id):
                    raise jobs_mod.Cancelled()
                case.job_update(job_id, done=i)
        missing = [r[0] for r in case.db.execute(
            "SELECT id FROM items WHERE stored=1 AND sha256 IS NOT NULL AND sha256 NOT IN (SELECT sha256 FROM blobs) "
            "ORDER BY id LIMIT 1000")]
        case.job_update(job_id, phase="manifest")
        manifest = check_manifest(case)
        good_all = not failed and not missing and (manifest is None or manifest.get("ok"))
        result = {"checked": len(shas), "ok": ok, "failed": failed[:1000], "failed_count": len(failed),
                  "missing_items": missing, "manifest": manifest, "passed": bool(good_all), "selfcheck": True}
        if good_all:
            msg = f"All {len(shas)} stored objects verified" + ("; folder matches its portable manifest" if manifest else "")
        else:
            parts = []
            if failed:
                parts.append(f"{len(failed)} stored object(s) FAILED verification")
            if missing:
                parts.append(f"{len(missing)} item(s) have no stored content")
            if manifest is not None and not manifest.get("ok"):
                parts.append("folder does NOT match its portable manifest")
            msg = "; ".join(parts)
        case.job_update(job_id, status="done", phase="done", result=result, finished_at=time.time(), message=msg)
        case.audit("verify", actor=actor, detail={"checked": len(shas), "ok": ok, "failed": len(failed),
                                                  "missing": len(missing), "selfcheck": True,
                                                  "manifest_ok": None if manifest is None else bool(manifest.get("ok"))})
        case.db.commit()
    except BaseException as exc:  # noqa: BLE001
        jobs_mod._fail(case_path, job_id, exc)
    finally:
        case.close()


@router.post("/cases/{c}/selfcheck/verify")
def selfcheck_verify(c: str, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        job_id = case.job_create("verify", {"selfcheck": True})
        path = case.path
    st.start_job_thread(path, job_id, run_selfverify, path, job_id, actor_of(request))
    return {"job_id": job_id}
