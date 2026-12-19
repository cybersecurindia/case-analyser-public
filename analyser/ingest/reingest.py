"""Re-running a full ingest for an evidence whose items already exist (re-queued finished or interrupted job).

A full ingest re-scans the source and builds the item tree again, so the earlier attempt's items must go first
(Ingestor.purge_previous in analyser/ingest/job.py). Since many feature tables refer to items / artifacts (some with
FOREIGN KEYs), the purge has to know which rows are

* DERIVED     - recomputed by ingest / finalise / feature jobs (text, artifacts, hits, fingerprints, faces ...):
                deleted for the purged items, children before parents, so no FOREIGN KEY is violated;
* ANNOTATION  - examiner work product (tags, findings, key evidence, review coding, TAR decisions, chronology
                links ...): NEVER silently deleted;
* RECORD      - logs / snapshots that keep ids for history (audit, coding history, diary, removed-tag archive ...):
                left untouched and do not hold items back.

A table that refers to items / artifacts but is in none of these lists (a feature added later) is treated as an
ANNOTATION, so an unknown table can only ever make the purge more conservative.

Semantics (docs/validation/requeue_ingest.md):
* no annotation refers to the evidence's items -> the earlier items and their derived rows are removed and the
  source is ingested again (as before; now FOREIGN-KEY safe);
* annotations exist and the job was not explicitly confirmed (params.reingest.confirm) -> the job is REFUSED with
  a message pointing to Re-process (which keeps item ids and every annotation); nothing is deleted and the evidence
  keeps its status;
* annotations exist and the job was confirmed -> like Re-process, nothing an examiner made is deleted: the
  annotated items (and the folders above them) are kept with their ids; when the re-scan finds the same path again
  the kept row is reused (same id, annotations stay attached, derived data replaced; artifacts matched by
  (type, locator, title, time) keep their ids). Kept items / annotated artifacts the re-ingest does not produce
  again stay in the case marked superseded (meta._superseded / data._superseded), as Re-process does.
"""
from __future__ import annotations

import collections
import json
import sqlite3
import time

# (table, column, target 'item' | 'artifact', extra SQL condition or None) - examiner work product
ANNOTATION_REFS: tuple[tuple[str, str, str, str | None], ...] = (
    ("item_tags", "item_id", "item", None),
    ("artifact_tags", "artifact_id", "artifact", None),
    ("findings", "item_id", "item", None),
    ("findings", "artifact_id", "artifact", None),
    ("finding_links", "item_id", "item", None),
    ("finding_links", "artifact_id", "artifact", None),
    ("key_evidence", "target_id", "item", "kind='item'"),
    ("key_evidence", "target_id", "artifact", "kind='artifact'"),
    ("key_evidence", "item_id", "item", None),
    ("persons", "photo_item_id", "item", None),
    ("chrono_fact_links", "ref_id", "item", "kind='item'"),
    ("review_coding", "item_id", "item", None),
    ("review_redactions", "item_id", "item", None),
    ("review_batch_items", "item_id", "item", None),
    ("review_production_docs", "item_id", "item", None),
    ("tar_decisions", "item_id", "item", None),
    ("tar_scope", "item_id", "item", None),
    ("tar_elusion_items", "item_id", "item", None),
    ("prio_elusion_items", "item_id", "item", None),
)
ANNOTATION_LABELS = {
    "item_tags": "item tag", "artifact_tags": "record tag", "findings": "finding / bookmark",
    "finding_links": "finding link", "key_evidence": "key-evidence mark", "persons": "person photo",
    "chrono_fact_links": "chronology link", "review_coding": "review coding", "review_redactions": "redaction",
    "review_batch_items": "review batch assignment", "review_production_docs": "production document",
    "tar_decisions": "TAR decision", "tar_scope": "TAR project scope entry", "tar_elusion_items": "TAR elusion sample",
    "prio_elusion_items": "prioritisation elusion sample",
}
# recomputed data: (table, column, target)
DERIVED_REFS: tuple[tuple[str, str, str], ...] = (
    # remote-access correlation (analyser/features/remote_access.py): recomputed at finalise / on demand
    ("ra_leads", "artifact_id", "artifact"), ("ra_leads", "item_id", "item"),
    ("ra_matches", "artifact_id", "artifact"), ("ra_matches", "item_id", "item"),
    ("ra_transfers", "artifact_id", "artifact"),
    ("comms", "item_id", "item"), ("comms", "artifact_id", "artifact"),
    ("emails", "item_id", "item"), ("entity_hits", "item_id", "item"), ("hash_hits", "item_id", "item"),
    ("keyword_hits", "item_id", "item"), ("fs_meta", "item_id", "item"), ("sig_analysis", "item_id", "item"),
    ("recovery_status", "item_id", "item"), ("picture_fp", "item_id", "item"), ("faces", "item_id", "item"),
    ("face_scanned", "item_id", "item"), ("transcript_segments", "item_id", "item"),
    ("transcripts", "item_id", "item"), ("video_keyframes", "item_id", "item"),
    ("translations", "item_id", "item"), ("translations", "artifact_id", "artifact"),
    ("portable_structural", "item_id", "item"),
    ("phone_links", "item_id", "item"), ("phone_links", "artifact_id", "artifact"),
    ("phone_files", "item_id", "item"), ("phone_files", "report_item_id", "item"),
    ("phone_devices", "report_item_id", "item"), ("phone_devices", "container_item_id", "item"),
    ("phone_devices", "device_artifact_id", "artifact"),
    ("takeout_links", "sidecar_item_id", "item"), ("takeout_links", "target_item_id", "item"),
    ("takeout_links", "gps_artifact_id", "artifact"),
    ("af_candidates", "item_id", "item"), ("af_scans", "item_id", "item"), ("af_artifacts", "item_id", "item"),
    ("af_artifacts", "artifact_id", "artifact"), ("af_entities", "item_id", "item"),
    ("custom_artifact_out", "item_id", "item"), ("custom_artifact_out", "artifact_id", "artifact"),
    ("custom_artifact_scans", "item_id", "item"), ("custom_artifact_entities", "item_id", "item"),
    ("plugin_out", "item_id", "item"), ("plugin_out", "artifact_id", "artifact"), ("plugin_scans", "item_id", "item"),
    ("conn_keys", "item_id", "item"), ("conn_keys", "artifact_id", "artifact"),
    ("deep_items", "item_id", "item"), ("st_events", "item_id", "item"), ("st_events", "artifact_id", "artifact"),
    ("threat_hit_items", "item_id", "item"), ("threat_hit_items", "artifact_id", "artifact"),
    ("threat_hits", "item_id", "item"), ("threat_hits", "artifact_id", "artifact"),
    ("threat_entropy", "item_id", "item"), ("person_items", "item_id", "item"),
    ("prio_scores", "item_id", "item"), ("tar_scores", "item_id", "item"),
    ("rawsearch_hits", "owner_item_id", "item"),
    # media-artifacts (analyser/features/media_artifacts.py): recomputed at ingest finalise
    ("media_done", "item_id", "item"), ("media_derived", "source_item_id", "item"),
    ("media_derived", "linked_item_id", "item"), ("media_thumb_status", "thumb_item_id", "item"),
    ("media_thumb_status", "best_item_id", "item"), ("media_live_pair", "still_item_id", "item"),
    ("media_live_pair", "movie_item_id", "item"), ("media_live_pair", "artifact_id", "artifact"),
    ("media_video_group", "artifact_id", "artifact"),
    # quick-triage file-system listing (analyser/ingest/targeted.py; schema_fs_index.sql): rebuilt by the ingest
    ("fs_index", "item_id", "item"),
)
# history / snapshots: never deleted here, never hold an item back
RECORD_TABLES = frozenset({
    "audit", "audit_chain", "review_coding_history", "artifact_tags_removed", "plugin_tags", "diary_entries",
    "assistant_runs", "assistant_notes", "tag_batches", "tag_batch_rows", "artifact_tag_batches",
    "artifact_tag_batch_rows", "data_exports", "sign_records", "evidence_already_present", "refine_runs",
    "custom_artifact_runs", "plugin_runs", "person_decisions",
    # crypto-credentials: the examiner's audited decision to use a recovery/startup key found in the evidence as a
    # case BitLocker unlock key — examiner work / history. Never recomputed, never deleted, never holds items back.
    "crypto_unlock_keys",
})
# the tables handled by the purge itself
OWN_TABLES = frozenset({"items", "artifacts"})
# column names that refer to items / artifacts by convention (FOREIGN KEYs are found from the schema)
_ITEM_COLS = ("item_id",)
_ART_COLS = ("artifact_id",)

SUPERSEDED_NOTE = ("not produced again by the re-ingest of the source; kept because examiner annotations refer to it "
                   "(or to an item below it)")


class ReingestRefused(Exception):
    """A full re-ingest would remove items that examiner annotations refer to and was not confirmed."""

    def __init__(self, message: str, counts: dict | None = None):
        super().__init__(message)
        self.counts = counts or {}


# ----------------------------------------------------------------------------------------------- schema
def _tables(db) -> list[str]:
    return [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE "
                                     "'CREATE VIRTUAL TABLE%' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _cols(db, t: str) -> set[str]:
    try:
        return {r[1] for r in db.execute(f'PRAGMA table_info("{t}")')}
    except sqlite3.Error:
        return set()


def item_refs(db) -> list[tuple[str, str, str]]:
    """Every (table, column, target) of this case that refers to items / artifacts: FOREIGN KEYs plus columns
    named item_id / artifact_id, plus the known DERIVED / ANNOTATION columns."""
    out: set[tuple[str, str, str]] = set()
    for t in _tables(db):
        if t in OWN_TABLES or t.startswith("fts_"):
            continue
        cols = _cols(db, t)
        try:
            for fk in db.execute(f'PRAGMA foreign_key_list("{t}")'):
                if fk[2] in ("items", "artifacts"):
                    out.add((t, fk[3], "item" if fk[2] == "items" else "artifact"))
        except sqlite3.Error:
            pass
        for c in _ITEM_COLS:
            if c in cols:
                out.add((t, c, "item"))
        for c in _ART_COLS:
            if c in cols:
                out.add((t, c, "artifact"))
    have = {t: _cols(db, t) for t in {x[0] for x in DERIVED_REFS} | {x[0] for x in ANNOTATION_REFS}}
    for t, c, k in DERIVED_REFS:
        if c in have.get(t, ()):
            out.add((t, c, k))
    for t, c, k, _w in ANNOTATION_REFS:
        if c in have.get(t, ()):
            out.add((t, c, k))
    return sorted(out)


def classify(db) -> tuple[list, list]:
    """(annotation refs [(table, column, target, where)], derived refs [(table, column, target)]) of this case.
    Unknown refs (not DERIVED, not RECORD) are annotations."""
    derived_set = set(DERIVED_REFS)
    ann_keys = {(t, c, k) for t, c, k, _w in ANNOTATION_REFS}
    ann: list = []
    der: list = []
    for t, c, k in item_refs(db):
        if t in RECORD_TABLES:
            continue
        if (t, c, k) in derived_set:
            der.append((t, c, k))
        elif (t, c, k) in ann_keys:
            ann.extend(a for a in ANNOTATION_REFS if a[:3] == (t, c, k))
        else:
            ann.append((t, c, k, None))   # unknown table: conservative
    return ann, der


# ----------------------------------------------------------------------------------------------- scope
def _scope_tables(db, ev_id: int, root_id: int | None) -> None:
    """temp tables with the evidence's earlier items (root excluded) and their artifacts."""
    db.execute("CREATE TEMP TABLE IF NOT EXISTS _ri_items(id INTEGER PRIMARY KEY)")
    db.execute("CREATE TEMP TABLE IF NOT EXISTS _ri_arts(id INTEGER PRIMARY KEY)")
    db.execute("DELETE FROM _ri_items")
    db.execute("DELETE FROM _ri_arts")
    db.execute("INSERT INTO _ri_items SELECT id FROM items WHERE evidence_id=? AND id<>?", (ev_id, root_id or -1))
    db.execute("INSERT INTO _ri_arts SELECT id FROM artifacts WHERE item_id IN (SELECT id FROM _ri_items)")


def annotations(db, ev_id: int, root_id: int | None) -> tuple[dict, set[int], set[int]]:
    """(counts {table: rows}, annotated item ids, annotated artifact ids) for the evidence's earlier items."""
    _scope_tables(db, ev_id, root_id)
    ann, _der = classify(db)
    counts: collections.Counter = collections.Counter()
    items: set[int] = set()
    arts: set[int] = set()
    for t, c, k, where in ann:
        scope = "_ri_items" if k == "item" else "_ri_arts"
        cond = f' AND ({where})' if where else ""
        try:
            ids = [r[0] for r in db.execute(f'SELECT "{c}" FROM "{t}" WHERE "{c}" IN (SELECT id FROM {scope}){cond}')]
        except sqlite3.Error:
            continue
        if ids:
            counts[t] += len(ids)
            (items if k == "item" else arts).update(ids)
    return dict(counts), items, arts


def describe_counts(counts: dict) -> str:
    parts = []
    for t, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])):
        label = ANNOTATION_LABELS.get(t, f"{t} row")
        parts.append(f"{n} {label}{'' if n == 1 or label.endswith('s') else 's'}")
    return ", ".join(parts)


def refusal_message(ev_id: int, label: str | None, counts: dict) -> str:
    return (f"Evidence #{ev_id}{f' ({label})' if label else ''} has already been processed and examiner work refers to "
            f"its items: {describe_counts(counts)}. A full re-ingest re-scans the source and rebuilds every item, so it "
            f"was not started and nothing was changed. Use Re-process instead (it re-analyses the items in place and "
            f"keeps item ids, tags, findings, key evidence and review coding). To re-ingest anyway, queue the re-ingest "
            f"again with explicit confirmation: annotated items and their annotations are then kept (marked superseded "
            f"if the source no longer contains them).")


def _ancestors(db, ids: set[int]) -> set[int]:
    out: set[int] = set()
    todo = set(ids)
    while todo:
        q = ",".join("?" * len(todo))
        parents = {r[0] for r in db.execute(f"SELECT parent_id FROM items WHERE id IN ({q}) AND parent_id IS NOT NULL",
                                            list(todo))}
        todo = parents - out - ids
        out |= parents
    return out


def _chunks(seq, n=500):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# ----------------------------------------------------------------------------------------------- purge
class Reingest:
    """State of one confirmed re-ingest with kept (annotated) items; attached to the Ingestor as ing._reingest."""

    def __init__(self, ing, kept_items: dict[str, int], prot_arts: set[int], counts: dict):
        self.ing = ing
        self.kept = dict(kept_items)              # vpath -> item id still waiting to be found by the re-scan
        self.kept_ids = set(kept_items.values())
        self.prot_arts = set(prot_arts)
        self.counts = counts
        self.reused: set[int] = set()
        self.art_pool: dict[int, dict[tuple, list[int]]] = {}
        self.c: collections.Counter = collections.Counter()

    # called by Ingestor.insert_item before inserting a row
    def reuse(self, vpath: str, fields: dict) -> int | None:
        iid = self.kept.pop(vpath, None)
        if iid is None:
            return None
        db = self.ing.db
        _, der = classify(db)
        _clear_derived(db, der, [iid], self.prot_arts)
        pool: dict[tuple, list[int]] = collections.defaultdict(list)
        for r in db.execute("SELECT id, type, locator, title, ts FROM artifacts WHERE item_id=? ORDER BY id", (iid,)):
            if r[0] in self.prot_arts:
                pool[(r[1], r[2], r[3], r[4])].append(r[0])
        self.art_pool[iid] = pool
        sets = ", ".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE items SET {sets}, doc_time=NULL, md5=NULL, sha1=NULL, sha256=NULL, stored=0, "
                   f"thumb_sha256=NULL, is_duplicate=0, dup_of=NULL, text_len=0, simhash=NULL, near_dup_group=NULL, "
                   f"lang=NULL, meta=NULL WHERE id=?", (*fields.values(), iid))
        db.execute("DELETE FROM fts_items WHERE rowid=?", (iid,))
        self.reused.add(iid)
        self.c["items_reused"] += 1
        return iid

    # called by Ingestor._write_artifacts_comms: id of a kept artifact matching this record, or None
    def match_artifact(self, iid: int, key: tuple) -> int | None:
        pool = self.art_pool.get(iid)
        if pool and pool.get(key):
            self.c["artifacts_reused"] += 1
            return pool[key].pop(0)
        return None

    def finish(self) -> dict:
        """After the process phase: mark what the re-ingest did not produce again as superseded."""
        db = self.ing.db
        now = round(time.time(), 3)
        sup = {"job_id": self.ing.job_id, "at": now, "note": SUPERSEDED_NOTE, "reason": "reingest"}
        for iid in sorted(self.kept.values()):
            r = db.execute("SELECT meta FROM items WHERE id=?", (iid,)).fetchone()
            m = _jl(r[0]) if r else {}
            if not isinstance(m, dict):
                m = {"_meta": m}
            m["_superseded"] = sup
            db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(m, default=str, ensure_ascii=False), iid))
            self.c["items_superseded"] += 1
        left = [a for pool in self.art_pool.values() for lst in pool.values() for a in lst]
        for aid in left:
            r = db.execute("SELECT data FROM artifacts WHERE id=?", (aid,)).fetchone()
            d = _jl(r[0]) if r else {}
            if not isinstance(d, dict):
                d = {"_data": d}
            d["_superseded"] = {**sup, "note": "not produced again by the re-ingest; kept because an examiner "
                                               "annotation refers to it"}
            db.execute("UPDATE artifacts SET data=? WHERE id=?", (json.dumps(d, default=str), aid))
            self.c["artifacts_superseded"] += 1
        self.kept.clear()
        self.art_pool.clear()
        out = {"annotations": self.counts, "kept_items": len(self.kept_ids), **dict(self.c)}
        self.ing.case.audit("ingest.reingest.kept", actor=self.ing.actor, target=f"ev{self.ing.ev_id}",
                            detail={"job_id": self.ing.job_id, **out})
        return out


def _jl(v):
    try:
        return json.loads(v) if v else {}
    except (TypeError, ValueError):
        return {}


def _clear_derived(db, der, item_ids, keep_arts: set[int]) -> None:
    """Delete derived rows of these items and of their artifacts not in keep_arts, then those artifacts.
    Children before parents: every FOREIGN KEY to items / artifacts is among `der` (or pins the item)."""
    db.execute("CREATE TEMP TABLE IF NOT EXISTS _ri_del_items(id INTEGER PRIMARY KEY)")
    db.execute("CREATE TEMP TABLE IF NOT EXISTS _ri_del_arts(id INTEGER PRIMARY KEY)")
    db.execute("DELETE FROM _ri_del_items")
    db.execute("DELETE FROM _ri_del_arts")
    for part in _chunks(item_ids):
        db.executemany("INSERT OR IGNORE INTO _ri_del_items(id) VALUES (?)", [(i,) for i in part])
    db.execute("INSERT INTO _ri_del_arts SELECT id FROM artifacts WHERE item_id IN (SELECT id FROM _ri_del_items)")
    db.execute("CREATE TEMP TABLE IF NOT EXISTS _ri_keep_arts(id INTEGER PRIMARY KEY)")
    db.execute("DELETE FROM _ri_keep_arts")
    for part in _chunks(keep_arts):
        db.executemany("INSERT OR IGNORE INTO _ri_keep_arts(id) VALUES (?)", [(i,) for i in part])
    db.execute("DELETE FROM _ri_del_arts WHERE id IN (SELECT id FROM _ri_keep_arts)")
    for t, c, k in der:
        if k == "item":
            # a kept (annotated) artifact keeps its provenance rows (custom / plugin output, comms ...)
            keep = (' AND ("artifact_id" IS NULL OR "artifact_id" NOT IN (SELECT id FROM _ri_keep_arts))'
                    if keep_arts and "artifact_id" in _cols(db, t) else "")
            db.execute(f'DELETE FROM "{t}" WHERE "{c}" IN (SELECT id FROM _ri_del_items){keep}')
        else:
            db.execute(f'DELETE FROM "{t}" WHERE "{c}" IN (SELECT id FROM _ri_del_arts)')
    db.execute("DELETE FROM fts_artifacts WHERE rowid IN (SELECT id FROM _ri_del_arts)")
    db.execute("DELETE FROM artifacts WHERE id IN (SELECT id FROM _ri_del_arts)")


def purge(ing) -> None:
    """Ingestor.purge_previous: remove the earlier attempt's items (FOREIGN-KEY safe), refusing or keeping
    annotated items as described in the module docstring. Commits."""
    db = ing.db
    ev_id, root_id = ing.ev_id, ing.root_id
    n = db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=? AND id<>?", (ev_id, root_id or -1)).fetchone()[0]
    if not n:
        if root_id is None:
            ing._insert_root()
        return
    counts, ann_items, ann_arts = annotations(db, ev_id, root_id)
    confirm = bool((ing.params.get("reingest") or {}).get("confirm"))
    if counts and not confirm:
        raise ReingestRefused(refusal_message(ev_id, ing.ev["label"], counts), counts)
    pinned: set[int] = set(ann_items)
    for part in _chunks(ann_arts):
        pinned.update(r[0] for r in db.execute(f"SELECT item_id FROM artifacts WHERE id IN ({','.join('?' * len(part))})",
                                               part))
    pinned |= _ancestors(db, pinned)
    pinned.discard(root_id)
    ing.note(f"ev{ev_id}: removing {n - len(pinned)} items from a previous attempt"
             + (f"; keeping {len(pinned)} items that examiner annotations refer to ({describe_counts(counts)})"
                if pinned else ""))
    _ann, der = classify(db)
    if pinned:
        db.execute("CREATE TEMP TABLE IF NOT EXISTS _ri_pin(id INTEGER PRIMARY KEY)")
        db.execute("DELETE FROM _ri_pin")
        db.executemany("INSERT INTO _ri_pin(id) VALUES (?)", [(i,) for i in pinned])
        db.execute("DELETE FROM _ri_items WHERE id IN (SELECT id FROM _ri_pin)")
    ids = [r[0] for r in db.execute("SELECT id FROM _ri_items")]
    _clear_derived(db, der, ids, set())
    db.execute("DELETE FROM fts_items WHERE rowid IN (SELECT id FROM _ri_items)")
    db.execute("DELETE FROM items WHERE id IN (SELECT id FROM _ri_items)")
    if pinned:
        kept = {r[0]: r[1] for r in db.execute("SELECT vpath, id FROM items WHERE id IN (SELECT id FROM _ri_pin)")}
        ing._reingest = Reingest(ing, kept, ann_arts, counts)
        ing.case.audit("ingest.reingest.confirmed", actor=ing.actor, target=f"ev{ev_id}",
                       detail={"job_id": ing.job_id, "annotations": counts, "items_removed": len(ids),
                               "items_kept": len(pinned), "artifacts_kept": len(ann_arts)})
    elif counts:   # confirmed but nothing to keep (cannot happen; annotations always pin) - audit anyway
        ing.case.audit("ingest.reingest.confirmed", actor=ing.actor, target=f"ev{ev_id}",
                       detail={"job_id": ing.job_id, "annotations": counts, "items_removed": len(ids)})
    db.commit()


def status_after_refusal(db, ev_id: int) -> str:
    """Evidence status to restore when a re-ingest is refused: 'done' if an ingest of it ever finished."""
    r = db.execute("SELECT 1 FROM audit WHERE action='ingest.done' AND target=? LIMIT 1", (f"ev{ev_id}",)).fetchone()
    return "done" if r else "failed"


# ----------------------------------------------------------------------------------------------- queue
def create_reingest_job(case, ev_id: int, actor: str | None, confirm: bool = False) -> dict:
    """Queue a full re-ingest of a folder / single-file evidence (re-scan of the source). Raises LookupError (no such
    evidence), ValueError (disk image), RuntimeError (already queued / running), ReingestRefused (annotations exist
    and confirm is False). Commits."""
    db = case.db
    ev = db.execute("SELECT id, label, status FROM evidence WHERE id=?", (ev_id,)).fetchone()
    if ev is None:
        raise LookupError(f"Evidence not found: {ev_id}")
    from .image_ingest import is_image_evidence
    if is_image_evidence(db, ev_id):
        raise ValueError("Disk-image evidence is not re-ingested: use Resume (interrupted processing) or Re-process")
    r = db.execute("SELECT id FROM jobs WHERE kind='ingest' AND status IN ('queued','running') AND "
                   "json_extract(params, '$.evidence_id')=?", (ev_id,)).fetchone()
    if r:
        raise RuntimeError(f"Processing of evidence {ev_id} is queued or running (job {r[0]})")
    root = db.execute("SELECT id FROM items WHERE vpath=?", (f"ev{ev_id}:/",)).fetchone()
    counts, _i, _a = annotations(db, ev_id, root[0] if root else None)
    if counts and not confirm:
        case.audit("ingest.reingest.refused", actor=actor, target=f"ev{ev_id}", detail={"annotations": counts})
        db.commit()
        raise ReingestRefused(refusal_message(ev_id, ev["label"], counts), counts)
    params = {"evidence_id": ev_id, "actor": actor, "reingest": {"confirm": bool(confirm), "annotations": counts}}
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)", (json.dumps(params),))
    db.execute("UPDATE evidence SET status='queued' WHERE id=?", (ev_id,))
    case.audit("ingest.reingest.request", actor=actor, target=f"ev{ev_id}",
               detail={"job_id": cur.lastrowid, "confirm": bool(confirm), "annotations": counts})
    db.commit()
    return {"evidence_id": ev_id, "job_id": cur.lastrowid, "confirm": bool(confirm), "annotations": counts}
