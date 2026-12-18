"""Custom artifacts (AXIOM-style): examiner-defined parsers for apps the built-in parsers do not know.

Definitions (analyser/extract/custom/defs.py) live in two places:
  * the CASE (table custom_artifact_defs) - travel with the case, apply to this case only;
  * the shared LIBRARY <data_dir>/custom_artifacts/<id>.json - shared by every case on this computer, exported /
    imported as files between labs (6 examples are seeded there).
A definition is addressed as ``<scope>:<id>`` (``case:upi-sms``, ``library:example-android-calllog``).

Results are ordinary artifacts (Artifacts page, timeline, search, entities, communications) of the definition's own
type, except messages mapped as conversations (stored as ``chat.message`` so the Conversations view shows them).
Every produced artifact carries the definition id, version and SHA-256 in ``data._custom`` and in its locator
(``custom:<id>@v<version>:<output>:<row|line|record>``); table custom_artifact_out links artifact -> definition.

  GET    /api/custom-artifacts/meta                         kinds, field types, presets, categories, templates
  GET    /api/custom-artifacts/library                      library definitions
  GET    /api/custom-artifacts/library/audit                library change log (JSON lines)
  GET    /api/cases/{c}/custom-artifacts                    {case: [...], library: [...], runs: [...]} with stats
  POST   /api/cases/{c}/custom-artifacts/validate           {definition} -> {definition, errors, warnings}
  POST   /api/cases/{c}/custom-artifacts                    {definition, scope} save (version +1 when changed)
  POST   /api/cases/{c}/custom-artifacts/{scope}/{id}/enable   {enabled, ack} (plugins need the ack text)
  DELETE /api/cases/{c}/custom-artifacts/{scope}/{id}       delete the definition (its results stay until cleared)
  POST   /api/cases/{c}/custom-artifacts/{scope}/{id}/clear remove this definition's results from the case
  POST   /api/cases/{c}/custom-artifacts/candidates         {definition, q, limit} items the definition would read
  POST   /api/cases/{c}/custom-artifacts/test               {definition, item_id, force, confirm_plugin} preview
  POST   /api/cases/{c}/custom-artifacts/test-upload        multipart: definition, file, confirm_plugin (sample is
                                                            parsed in a temp folder and deleted: NOT stored)
  POST   /api/cases/{c}/custom-artifacts/run                {definition_ids: ["case:x", ...]} -> {job_id}
  GET    /api/cases/{c}/custom-artifacts/export?ids=        export bundle (JSON file)
  POST   /api/cases/{c}/custom-artifacts/export-to          {ids, dst} desktop: write the bundle to a chosen path
  POST   /api/cases/{c}/custom-artifacts/import             {text, scope, overwrite}

Ingest: ``on_ingest_finalise`` applies ENABLED definitions (case + library) to every item not yet scanned by them,
then adopts artifacts produced inside the ingest workers by analyse()'s hook (when a bundle was exported).
"""
from __future__ import annotations

import collections
import json
import os
import shutil
import tempfile
import time

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, qmarks
from analyser.core.case import Case
from analyser.core.categories import CATEGORIES, ENTITY_TYPES
from analyser.extract.custom import defs as D
from analyser.extract.custom import library as L
from analyser.extract.custom import timeconv
from analyser.extract.custom.engine import file_info, prefilter, to_artifacts
from analyser.extract.custom.sandbox import Sandbox, shared

router = APIRouter()

SCOPES = ("case", "library")
MAX_PREVIEW = 200
MAX_UPLOAD = 512 * 1024 * 1024
ITEM_TIMEOUT = 120.0
CANDIDATE_LIMIT = 200


# ======================================================================= case definition store
def _row_def(r) -> dict:
    d = json.loads(r[0])
    d["scope"] = "case"
    d["enabled"] = bool(r[1])
    return d


def case_defs(con) -> list[dict]:
    return [_row_def(r) for r in con.execute("SELECT body, enabled FROM custom_artifact_defs ORDER BY name COLLATE NOCASE")]


def case_get(con, def_id: str) -> dict | None:
    r = con.execute("SELECT body, enabled FROM custom_artifact_defs WHERE id=?", (def_id,)).fetchone()
    return _row_def(r) if r else None


def _case_write(con, d: dict):
    body = {k: v for k, v in d.items() if k != "scope"}
    con.execute("INSERT OR REPLACE INTO custom_artifact_defs(id, name, kind, version, sha256, enabled, body, created_at, "
                "modified_at) VALUES (?,?,?,?,?,?,?,COALESCE((SELECT created_at FROM custom_artifact_defs WHERE id=?),?),?)",
                (d["id"], d.get("name"), d.get("kind"), d.get("version"), d.get("sha256"), 1 if d.get("enabled") else 0,
                 json.dumps(body, ensure_ascii=False), d["id"], time.time(), time.time()))


def case_save(case: Case, defn: dict, actor: str | None) -> tuple[dict, list, list]:
    old = case_get(case.db, defn.get("id") or "") if defn.get("id") else None
    n, errs, warns, changed = L.prepare(defn, old, actor)
    if errs:
        return n, errs, warns
    n["scope"] = "case"
    _case_write(case.db, n)
    case.audit("custom_artifacts.save" if old else "custom_artifacts.create", actor, f"case:{n['id']}",
               {"id": n["id"], "version": n["version"], "sha256": n["sha256"], "kind": n["kind"], "changed": changed,
                **({"code_sha256": n.get("code_sha256")} if n["kind"] == "python" else {})})
    return n, errs, warns


def resolve(con, key: str) -> dict | None:
    scope, _, did = (key or "").partition(":")
    if scope == "case":
        return case_get(con, did)
    if scope == "library":
        return L.get(did)
    return None


def key_of(d: dict) -> str:
    return f"{d.get('scope') or 'case'}:{d['id']}"


def plugin_runnable(d: dict) -> bool:
    """A Python plugin runs (job / ingest) only when enabled with a confirmation for exactly this code."""
    return d.get("kind") != "python" or (bool(d.get("enabled")) and
                                          (d.get("plugin_ack") or {}).get("code_sha256") == D.code_sha256(d))


# ======================================================================= item access
ITEM_COLS = "id, name, vpath, mime, category, size, sha256, stored, is_dir, archive_depth, evidence_id, status"


def _materialise(case: Case, row, tmp_dir: str) -> str | None:
    """Path of a readable copy of the item's native content (case store) or its original file (read-only)."""
    from analyser.api import content
    src = content.locate(case, row)
    if src is None:
        return None
    kind, ref, _size = src
    if kind == "file":
        return ref
    fd, tmp = tempfile.mkstemp(dir=tmp_dir, prefix="item_")
    with os.fdopen(fd, "wb") as f:
        for chunk in case.cas.iter_chunks(ref):
            f.write(chunk)
    return tmp


def _info(row) -> dict:
    return {"name": row["name"] or "", "vpath": row["vpath"] or "", "mime": row["mime"] or "",
            "category": row["category"] or "", "size": row["size"] or 0}


def candidates(con, defn: dict, limit: int | None = None, q: str | None = None, only_new_for: str | None = None):
    """Items whose name / path / MIME / size pass the definition's cheap match rules."""
    sql = f"SELECT {ITEM_COLS} FROM items WHERE is_dir=0 AND COALESCE(status,'') <> 'encrypted' AND size > 0"
    args: list = []
    if only_new_for:
        sql += " AND id NOT IN (SELECT item_id FROM custom_artifact_scans WHERE def_key=?)"
        args.append(only_new_for)
    if q:
        sql += " AND (name LIKE ? OR vpath LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    out = []
    for r in con.execute(sql + " ORDER BY id", args):
        if prefilter(defn, _info(r))[0]:
            out.append(r)
            if limit and len(out) >= limit:
                break
    return out


# ======================================================================= writing results
def _flatten(data) -> str:
    from analyser.ingest.job import flatten
    return flatten(data)


def _stable(loc: str) -> str:
    """Locator without the version, so a re-run of a newer version updates the same artifact rows in place."""
    import re
    return re.sub(r"^(custom:[^@]+)@v\d+:", r"\1:", loc or "")


class Writer:
    """Replaces one definition's results in the case: artifacts are updated in place when the same item + record
    is produced again (stable ids keep bookmarks valid), new ones inserted, the rest removed (or, if bookmarked,
    kept and marked superseded)."""

    def __init__(self, db, key: str, defn: dict, replace_all: bool):
        self.db, self.key, self.defn = db, key, defn
        self.existing: dict[tuple[int, str], int] = {}
        self.kept: set[int] = set()
        self.stats = collections.Counter()
        self.replace_all = replace_all
        if replace_all:
            for aid, iid, loc in db.execute("SELECT o.artifact_id, o.item_id, a.locator FROM custom_artifact_out o "
                                            "JOIN artifacts a ON a.id = o.artifact_id WHERE o.def_key=?", (key,)):
                self.existing[(iid, _stable(loc))] = aid
            self._remove_entities(None)
            db.execute("DELETE FROM custom_artifact_scans WHERE def_key=?", (key,))

    def _remove_entities(self, item_id):
        q = "SELECT entity_id, item_id, count FROM custom_artifact_entities WHERE def_key=?"
        args = [self.key]
        if item_id is not None:
            q += " AND item_id=?"
            args.append(item_id)
        rows = self.db.execute(q, args).fetchall()
        for eid, iid, n in rows:
            self.db.execute("UPDATE entity_hits SET count = count - ? WHERE entity_id=? AND item_id=?", (n, eid, iid))
        if rows:
            self.db.execute("DELETE FROM entity_hits WHERE count <= 0")
            ids = sorted({r[0] for r in rows})
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                self.db.execute(f"DELETE FROM entities WHERE id IN ({qmarks(len(part))}) AND id NOT IN "
                                f"(SELECT entity_id FROM entity_hits)", part)
        self.db.execute(q.replace("SELECT entity_id, item_id, count", "DELETE"), args)

    def write_item(self, item_id: int, arts: list, comms: list, ents: list, records: int, errors: int):
        db = self.db
        ids = []
        for a in arts:
            data = json.dumps(a["data"], default=str, ensure_ascii=False)
            k = (item_id, _stable(a["locator"]))
            aid = self.existing.get(k)
            if aid is not None and aid not in self.kept:
                db.execute("UPDATE artifacts SET type=?, category=?, ts=?, title=?, data=?, locator=? WHERE id=?",
                           (a["type"], a["category"], a.get("ts"), a.get("title"), data, a["locator"], aid))
                db.execute("DELETE FROM fts_artifacts WHERE rowid=?", (aid,))
                db.execute("DELETE FROM comms WHERE artifact_id=?", (aid,))
                self.stats["updated"] += 1
            else:
                aid = db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) "
                                 "VALUES (?,?,?,?,?,?,?)", (item_id, a["type"], a["category"], a.get("ts"),
                                                            a.get("title"), data, a["locator"])).lastrowid
                self.stats["inserted"] += 1
            self.kept.add(aid)
            ids.append(aid)
            db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)",
                       (aid, a.get("title") or "", _flatten(a["data"])))
            db.execute("INSERT OR REPLACE INTO custom_artifact_out(artifact_id, def_key, def_id, def_version, def_sha256, "
                       "item_id) VALUES (?,?,?,?,?,?)", (aid, self.key, self.defn["id"], self.defn.get("version"),
                                                         self.defn.get("sha256"), item_id))
        rows = []
        for c in comms:
            ai = c.get("artifact_index")
            if isinstance(ai, int) and 0 <= ai < len(ids) and c.get("sender") and c.get("recipient"):
                rows.append((item_id, ids[ai], c.get("channel") or "chat", c["sender"], c["recipient"], c.get("ts")))
        if rows:
            db.executemany("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (?,?,?,?,?,?)",
                           rows)
        self.stats["comms"] += len(rows)
        if not self.replace_all:
            self._remove_entities(item_id)
        counts: collections.Counter = collections.Counter()
        for t, v, disp in ents:
            if t in ENTITY_TYPES and v:
                counts[(t, str(v)[:500], str(disp or v)[:500])] += 1
        for (t, v, disp), n in counts.items():
            db.execute("INSERT OR IGNORE INTO entities(type, value, display) VALUES (?,?,?)", (t, v, disp))
            eid = db.execute("SELECT id FROM entities WHERE type=? AND value=?", (t, v)).fetchone()[0]
            cur = db.execute("UPDATE entity_hits SET count = count + ? WHERE entity_id=? AND item_id=?", (n, eid, item_id))
            if cur.rowcount == 0:
                db.execute("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (?,?,?)", (eid, item_id, n))
            db.execute("INSERT INTO custom_artifact_entities(def_key, entity_id, item_id, count) VALUES (?,?,?,?) "
                       "ON CONFLICT(def_key, entity_id, item_id) DO UPDATE SET count = count + excluded.count",
                       (self.key, eid, item_id, n))
        self.stats["entities"] += len(counts)
        self.mark_scanned(item_id, records, errors)

    def mark_scanned(self, item_id: int, records: int, errors: int):
        self.db.execute("INSERT OR REPLACE INTO custom_artifact_scans(def_key, item_id, def_sha256, scanned_at, records, "
                        "errors) VALUES (?,?,?,?,?,?)", (self.key, item_id, self.defn.get("sha256"), time.time(),
                                                         records, errors))

    def finish(self) -> dict:
        """Remove previous results that were not produced again (bookmarked ones are kept, marked superseded)."""
        db = self.db
        stale = [aid for aid in self.existing.values() if aid not in self.kept]
        removed = superseded = 0
        for i in range(0, len(stale), 500):
            part = stale[i:i + 500]
            ref = {r[0] for r in db.execute(
                f"SELECT artifact_id FROM findings WHERE artifact_id IN ({qmarks(len(part))}) UNION "
                f"SELECT artifact_id FROM finding_links WHERE artifact_id IN ({qmarks(len(part))})", part + part)}
            gone = [a for a in part if a not in ref]
            for aid in ref:
                r = db.execute("SELECT data, title FROM artifacts WHERE id=?", (aid,)).fetchone()
                if r:
                    d = json.loads(r[0] or "{}")
                    d.setdefault("_custom", {})["superseded"] = True
                    t = r[1] or ""
                    db.execute("UPDATE artifacts SET data=?, title=? WHERE id=?",
                               (json.dumps(d, ensure_ascii=False), t if t.startswith("[superseded]") else
                                f"[superseded] {t}"[:300], aid))
                    db.execute("DELETE FROM custom_artifact_out WHERE artifact_id=?", (aid,))
                    superseded += 1
            if gone:
                q = qmarks(len(gone))
                db.execute(f"DELETE FROM fts_artifacts WHERE rowid IN ({q})", gone)
                db.execute(f"DELETE FROM comms WHERE artifact_id IN ({q})", gone)
                db.execute(f"DELETE FROM custom_artifact_out WHERE artifact_id IN ({q})", gone)
                db.execute(f"DELETE FROM artifacts WHERE id IN ({q})", gone)
                removed += len(gone)
        return {"removed": removed, "superseded_bookmarked": superseded, **self.stats}


def clear_results(db, key: str) -> dict:
    w = Writer(db, key, {"id": key.partition(":")[2]}, replace_all=True)
    return w.finish()


# ======================================================================= runner
def run_definitions(case: Case, keys: list[str], actor: str | None, trigger: str, job_id: int | None = None,
                    progress=None, cancelled=None, only_new: bool = False, sandbox: Sandbox | None = None) -> dict:
    """Apply definitions to the case's items. ``only_new`` (ingest) = only items this definition never scanned,
    keeping its earlier results; otherwise its previous results are replaced."""
    db = case.db
    own_sandbox = sandbox is None
    sb = sandbox or Sandbox()
    tmp_dir = tempfile.mkdtemp(prefix="ca_custom_run_", dir=os.path.join(case.path, "tmp") if os.path.isdir(
        os.path.join(case.path, "tmp")) else None)
    summary = {"definitions": [], "artifacts": 0, "items_matched": 0, "errors": 0}
    try:
        plan = []
        for k in keys:
            d = resolve(db, k)
            if d is None:
                summary["definitions"].append({"key": k, "error": "definition not found"})
                continue
            n, errs, _w = D.validate(d)
            if errs:
                summary["definitions"].append({"key": k, "error": "invalid definition: " + errs[0]["message"]})
                continue
            n["scope"] = d.get("scope")
            n["version"] = d.get("version") or n.get("version")
            n["enabled"], n["plugin_ack"] = d.get("enabled"), d.get("plugin_ack")
            if not plugin_runnable(n):
                summary["definitions"].append({"key": k, "error": "Python plugin is not enabled (confirmation "
                                                                  "required) - skipped"})
                continue
            plan.append((k, n, candidates(db, n, only_new_for=k if only_new else None)))
        total = sum(len(c) for _k, _d, c in plan)
        done = 0
        if progress:
            progress(0, total, None)
        for k, d, cands in plan:
            t0 = time.time()
            w = Writer(db, k, d, replace_all=not only_new)
            st = collections.Counter()
            errs_sample: list = []
            cache: dict[str, dict] = {}
            for row in cands:
                if cancelled and cancelled():
                    raise case_jobs.Cancelled()
                done += 1
                st["scanned"] += 1
                path = None
                try:
                    sha = row["sha256"]
                    res = cache.get(sha) if sha else None
                    if res is None:
                        path = _materialise(case, row, tmp_dir)
                        if path is None:
                            st["unavailable"] += 1
                            w.mark_scanned(row["id"], 0, 0)
                            continue
                        info = file_info(path, **_info(row))
                        if db.in_transaction:
                            db.commit()        # never hold the case write lock while a parser runs
                        res = sb.run(d, path, info, preview=None, force=False, timeout=ITEM_TIMEOUT)
                        if sha and len(cache) < 64:
                            cache[sha] = res
                    if res.get("timeout"):
                        st["timeouts"] += 1
                    if not res.get("matched"):
                        w.mark_scanned(row["id"], 0, len(res.get("errors") or []))
                        continue
                    arts, comms, ents = to_artifacts(d, res)
                    n_err = len(res.get("errors") or []) + sum(o.get("error_count", 0) for o in res.get("outputs") or [])
                    for e in (res.get("errors") or [])[:3]:
                        if len(errs_sample) < 20:
                            errs_sample.append({"item_id": row["id"], "message": e})
                    w.write_item(row["id"], arts, comms, ents, len(arts), n_err)
                    st["matched"] += 1
                    st["artifacts"] += len(arts)
                    st["record_errors"] += n_err
                finally:
                    if path and path.startswith(tmp_dir):
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                if progress and (done % 20 == 0):
                    db.commit()
                    progress(done, total, f"{d['name']}: {st['matched']} item(s), {st['artifacts']} record(s)")
            fin = w.finish()
            res = {"key": k, "id": d["id"], "name": d.get("name"), "version": d.get("version"),
                   "sha256": d.get("sha256"), "scanned": st["scanned"], "matched": st["matched"],
                   "artifacts": st["artifacts"], "record_errors": st["record_errors"], "timeouts": st["timeouts"],
                   "unavailable": st["unavailable"], "errors_sample": errs_sample, **fin}
            db.execute("INSERT INTO custom_artifact_runs(def_key, def_id, version, sha256, trigger, actor, job_id, "
                       "started_at, finished_at, items_scanned, items_matched, artifacts, record_errors, removed, result) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (k, d["id"], d.get("version"), d.get("sha256"), trigger, actor, job_id, t0, time.time(),
                        st["scanned"], st["matched"], st["artifacts"], st["record_errors"], fin["removed"],
                        json.dumps(res, default=str)))
            case.audit("custom_artifacts.run", actor, k,
                       {"id": d["id"], "version": d.get("version"), "sha256": d.get("sha256"), "trigger": trigger,
                        "job_id": job_id, "items_scanned": st["scanned"], "items_matched": st["matched"],
                        "artifacts": st["artifacts"], "removed": fin["removed"], "record_errors": st["record_errors"],
                        **({"code_sha256": D.code_sha256(d)} if d.get("kind") == "python" else {})})
            db.commit()
            summary["definitions"].append(res)
            summary["artifacts"] += st["artifacts"]
            summary["items_matched"] += st["matched"]
            summary["errors"] += st["record_errors"]
        if progress:
            progress(done, total, None)
        return summary
    finally:
        if own_sandbox:
            sb.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run_job(case_path: str, job_id: int, keys: list[str], actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "parse")

        def progress(done, total, message):
            f = {"done": done, "total": total}
            if message:
                f["message"] = message
            case.job_update(job_id, **f)
        res = run_definitions(case, keys, actor, "manual", job_id, progress,
                              cancelled=lambda: case_jobs._cancelled(case, job_id))
        msg = (f"{res['artifacts']} record(s) from {res['items_matched']} item(s) by "
               f"{len([d for d in res['definitions'] if not d.get('error')])} definition(s)")
        skipped = [d for d in res["definitions"] if d.get("error")]
        if skipped:
            msg += f"; {len(skipped)} skipped ({skipped[0]['error']})"
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(), message=msg)
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


# ======================================================================= ingest
def active_definitions(con) -> list[dict]:
    out = [d for d in case_defs(con) if d.get("enabled")]
    try:
        out += [d for d in L.list_defs() if d.get("enabled") and not d.get("invalid")]
    except OSError:
        pass
    return [d for d in out if plugin_runnable(d)]


def export_active_bundle(case_path: str) -> str | None:
    """Write the enabled definitions to <case>/tmp/custom_artifacts_active.json for analyse()'s worker hook (set
    ANALYSER_CUSTOM_ARTIFACTS to the returned path before the ingest worker pool starts)."""
    case = Case(case_path, readonly=True)
    try:
        defs = active_definitions(case.db)
    finally:
        case.close()
    if not defs:
        return None
    os.makedirs(os.path.join(case_path, "tmp"), exist_ok=True)
    p = os.path.join(case_path, "tmp", "custom_artifacts_active.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"definitions": defs}, f, ensure_ascii=False)
    return p


def _adopt_worker_artifacts(case: Case) -> int:
    """Artifacts written by analyse()'s worker hook: link them to their definition + mark the items scanned."""
    db = case.db
    rows = db.execute("SELECT a.id, a.item_id, a.data FROM artifacts a WHERE a.locator LIKE 'custom:%' AND a.id NOT IN "
                      "(SELECT artifact_id FROM custom_artifact_out)").fetchall()
    for aid, iid, data in rows:
        c = (json.loads(data or "{}") or {}).get("_custom") or {}
        k = f"{c.get('scope') or 'case'}:{c.get('definition_id')}"
        db.execute("INSERT OR IGNORE INTO custom_artifact_out(artifact_id, def_key, def_id, def_version, def_sha256, "
                   "item_id) VALUES (?,?,?,?,?,?)", (aid, k, c.get("definition_id"), c.get("version"), c.get("sha256"), iid))
        db.execute("INSERT OR IGNORE INTO custom_artifact_scans(def_key, item_id, def_sha256, scanned_at, records, errors) "
                   "VALUES (?,?,?,?,0,0)", (k, iid, c.get("sha256"), time.time()))
    return len(rows)


def on_ingest_finalise(case, actor):
    adopted = _adopt_worker_artifacts(case)
    defs = active_definitions(case.db)
    if not defs:
        return {"adopted": adopted} if adopted else None
    case.db.commit()
    res = run_definitions(case, [key_of(d) for d in defs], actor, "ingest", only_new=True)
    return {"definitions": len(defs), "artifacts": res["artifacts"], "items_matched": res["items_matched"],
            "adopted": adopted}


# ======================================================================= API helpers
def _stats(con) -> dict:
    out = {}
    for k, n, items in con.execute("SELECT def_key, COUNT(*), COUNT(DISTINCT item_id) FROM custom_artifact_out "
                                   "GROUP BY def_key"):
        out[k] = {"artifacts": n, "items": items}
    for r in con.execute("SELECT def_key, version, sha256, trigger, finished_at, items_scanned, items_matched, artifacts, "
                         "record_errors FROM custom_artifact_runs WHERE id IN (SELECT MAX(id) FROM custom_artifact_runs "
                         "GROUP BY def_key)"):
        out.setdefault(r[0], {"artifacts": 0, "items": 0})["last_run"] = {
            "version": r[1], "sha256": r[2], "trigger": r[3], "at": iso(r[4]), "items_scanned": r[5],
            "items_matched": r[6], "artifacts": r[7], "record_errors": r[8]}
    return out


def _summary(d: dict, stats: dict) -> dict:
    k = key_of(d)
    s = stats.get(k, {"artifacts": 0, "items": 0})
    lr = s.get("last_run")
    types = sorted({"chat.message" if (o.get("comms") or {}).get("conversation") else o.get("artifact_type")
                    for o in d.get("outputs") or [] if o.get("artifact_type")})
    return {**d, "key": k, "artifacts": s["artifacts"], "items": s["items"], "last_run": lr,
            "stale": bool(lr and lr.get("sha256") != d.get("sha256")), "artifact_types": types,
            "plugin_ready": plugin_runnable(d) if d.get("kind") == "python" else None}


def _body_def(body) -> dict:
    if not isinstance(body, dict) or not isinstance(body.get("definition"), dict):
        raise HTTPException(400, "Body must be {definition: {...}}")
    return body["definition"]


def _check_scope(scope: str):
    if scope not in SCOPES:
        raise HTTPException(404, f"Unknown scope {scope!r}")


def _busy(con):
    r = con.execute("SELECT id, kind FROM jobs WHERE status IN ('queued','running') AND kind IN "
                    "('ingest','custom_artifacts') ORDER BY id LIMIT 1").fetchone()
    if r:
        raise HTTPException(409, f"A {r[1]} job (#{r[0]}) is still active on this case; try again when it has finished")


def _preview(defn: dict, res: dict) -> dict:
    """Live-test response: records with values, types, per-row errors; plus what would be stored."""
    for o in res.get("outputs") or []:
        o["records"] = [{"n": r["n"], "locator": r["locator"], "values": r["values"], "raw": r.get("raw") or {},
                         "ts": iso(r["ts"]) if r.get("ts") is not None else None, "ts_basis": r.get("ts_basis"),
                         "title": r.get("title"), "errors": r.get("errors") or [],
                         "entities": r.get("entities") or [], "comm": r.get("comm")} for r in o.get("records") or []]
    arts, _c, _e = to_artifacts(defn, {"outputs": [{**o, "records": o["records"][:1]} for o in res.get("outputs") or []]}) \
        if res.get("outputs") else ([], [], [])
    res["sample_artifact"] = arts[0] if arts else None
    return res


def _test_defn(defn_in: dict, confirm_plugin: bool, case: Case, actor, target_detail: dict) -> dict:
    n, errs, warns = D.validate(defn_in)
    if errs:
        raise HTTPException(422, {"message": "Definition is invalid", "errors": errs, "warnings": warns})
    n["scope"] = defn_in.get("scope") or "case"
    n["version"] = defn_in.get("version") or n["version"]
    if n["kind"] == "python":
        if not confirm_plugin:
            raise HTTPException(403, "Testing a Python plugin runs examiner-supplied code: confirm to continue")
        case.audit("custom_artifacts.plugin_test", actor, n["id"],
                   {"id": n["id"], "sha256": n["sha256"], "code_sha256": D.code_sha256(n), **target_detail})
    return n


# ======================================================================= routes
@router.get("/custom-artifacts/meta")
def meta():
    return {"kinds": [{"id": k, "label": D.KIND_LABEL[k]} for k in D.KINDS], "field_types": list(D.FIELD_TYPES),
            "presets": [{"id": k, "label": v} for k, v in timeconv.PRESETS.items()], "categories": CATEGORIES,
            "entity_types": ENTITY_TYPES, "channels": list(D.COMM_CHANNELS), "plugin_ack_text": D.PLUGIN_ACK_TEXT,
            "templates": {k: D.new_template(k) for k in D.KINDS}, "library_dir": L.lib_dir(),
            "schema": D.SCHEMA}


@router.get("/custom-artifacts/library")
def library_list():
    return L.list_defs()


@router.get("/custom-artifacts/library/audit")
def library_audit(limit: int = 500):
    return L.read_audit(min(5000, max(1, limit)))


@router.get("/cases/{c}/custom-artifacts")
def list_all(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        stats = _stats(con)
        cdefs = [_summary(d, stats) for d in case_defs(con)]
        runs = [{"id": r[0], "key": r[1], "version": r[2], "sha256": r[3], "trigger": r[4], "actor": r[5],
                 "job_id": r[6], "finished_at": iso(r[7]), "items_scanned": r[8], "items_matched": r[9],
                 "artifacts": r[10], "record_errors": r[11], "removed": r[12]}
                for r in con.execute("SELECT id, def_key, version, sha256, trigger, actor, job_id, finished_at, "
                                     "items_scanned, items_matched, artifacts, record_errors, removed "
                                     "FROM custom_artifact_runs ORDER BY id DESC LIMIT 50")]
        job = con.execute("SELECT id, status, done, total, message FROM jobs WHERE kind='custom_artifacts' "
                          "ORDER BY id DESC LIMIT 1").fetchone()
    ldefs = [_summary(d, stats) for d in L.list_defs()]
    return {"case": cdefs, "library": ldefs, "runs": runs,
            "job": dict(zip(("id", "status", "done", "total", "message"), job)) if job else None}


@router.post("/cases/{c}/custom-artifacts/validate")
def validate(c: str, request: Request, body: dict = Body(...)):
    n, errs, warns = D.validate(_body_def(body))
    return {"definition": n, "errors": errs, "warnings": warns, "valid": not errs}


@router.post("/cases/{c}/custom-artifacts")
def save(c: str, request: Request, body: dict = Body(...)):
    defn = _body_def(body)
    scope = body.get("scope") or defn.get("scope") or "case"
    _check_scope(scope)
    actor = actor_of(request)
    if scope == "library":
        state_of(request).case_path(c)
        n, errs, warns = L.save(defn, actor)
        if not errs:
            with state_of(request).rw(c) as case:
                case.audit("custom_artifacts.library_save", actor, f"library:{n['id']}",
                           {"id": n["id"], "version": n["version"], "sha256": n["sha256"]})
    else:
        with state_of(request).rw(c) as case:
            n, errs, warns = case_save(case, defn, actor)
    if errs:
        raise HTTPException(422, {"message": "Definition is invalid", "errors": errs, "warnings": warns})
    return {"definition": n, "warnings": warns}


@router.post("/cases/{c}/custom-artifacts/{scope}/{def_id}/enable")
def enable(c: str, scope: str, def_id: str, request: Request, body: dict = Body(default={})):
    _check_scope(scope)
    on = bool((body or {}).get("enabled", True))
    ack = (body or {}).get("ack")
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        if scope == "library":
            try:
                d = L.set_enabled(def_id, on, actor, ack)
            except KeyError:
                raise HTTPException(404, f"Definition not found: {def_id}")
            except PermissionError as e:
                raise HTTPException(403, str(e))
        else:
            d = case_get(case.db, def_id)
            if d is None:
                raise HTTPException(404, f"Definition not found: {def_id}")
            if on and d.get("kind") == "python":
                if (ack or "").strip() != D.PLUGIN_ACK_TEXT:
                    raise HTTPException(403, "Enabling a Python plugin requires the confirmation text")
                d["plugin_ack"] = {"by": actor, "at": D.now_iso(), "code_sha256": D.code_sha256(d)}
            d["enabled"] = on
            _case_write(case.db, d)
        case.audit("custom_artifacts.enable" if on else "custom_artifacts.disable", actor, f"{scope}:{def_id}",
                   {"id": def_id, "version": d.get("version"), "sha256": d.get("sha256"),
                    **({"code_sha256": D.code_sha256(d), "plugin": True} if d.get("kind") == "python" else {})})
    return d


@router.delete("/cases/{c}/custom-artifacts/{scope}/{def_id}")
def delete(c: str, scope: str, def_id: str, request: Request):
    _check_scope(scope)
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        if scope == "library":
            try:
                d = L.delete(def_id, actor)
            except KeyError:
                raise HTTPException(404, f"Definition not found: {def_id}")
        else:
            d = case_get(case.db, def_id)
            if d is None:
                raise HTTPException(404, f"Definition not found: {def_id}")
            case.db.execute("DELETE FROM custom_artifact_defs WHERE id=?", (def_id,))
        case.audit("custom_artifacts.delete", actor, f"{scope}:{def_id}",
                   {"id": def_id, "version": d.get("version"), "sha256": d.get("sha256")})
    return {"deleted": f"{scope}:{def_id}"}


@router.post("/cases/{c}/custom-artifacts/{scope}/{def_id}/clear")
def clear(c: str, scope: str, def_id: str, request: Request):
    _check_scope(scope)
    st = state_of(request)
    with st.rw(c) as case:
        _busy(case.db)
        r = clear_results(case.db, f"{scope}:{def_id}")
        case.audit("custom_artifacts.clear", actor_of(request), f"{scope}:{def_id}", {"id": def_id, **r})
    return r


CANDIDATE_SCAN = 400


def _content_rank(case: Case, defn: dict, rows: list) -> list:
    """Candidates whose first 64 KiB also satisfy the content rule (or SQLite header) first."""
    m = defn.get("match") or {}
    need_sqlite = defn.get("kind") == "sqlite"
    if not m.get("content") and not need_sqlite:
        return rows
    import re
    from analyser.api import content
    from analyser.extract.textutil import decode_bytes
    rx = re.compile(m["content"], re.I | re.M) if m.get("content") else None
    good, rest = [], []
    for r in rows[:CANDIDATE_SCAN]:
        ok = False
        try:
            src = content.locate(case, r)
            if src is not None:
                head = content.read_range(case, src, 0, min(65536, src[2]))
                ok = (not need_sqlite or head.startswith(b"SQLite format 3\x00")) and \
                    (rx is None or bool(rx.search(decode_bytes(head)[0])))
        except Exception:  # noqa: BLE001
            ok = False
        (good if ok else rest).append(r)
    return good + rest


@router.post("/cases/{c}/custom-artifacts/candidates")
def get_candidates(c: str, request: Request, body: dict = Body(...)):
    n, errs, _w = D.validate(_body_def(body))
    if any(e["path"].startswith("match") or e["path"] == "kind" for e in errs):
        raise HTTPException(422, {"message": "Fix the match rules first", "errors": errs})
    q = (body.get("q") or "").strip() or None
    lim = min(CANDIDATE_LIMIT, max(1, int(body.get("limit") or 50)))
    with state_of(request).ro(c) as case:
        rows = candidates(case.db, n, CANDIDATE_SCAN, q)
        rows = _content_rank(case, n, rows)[:lim]
        if not rows and q:   # examiner searched for a specific sample: offer any item with that name
            rows = case.db.execute(f"SELECT {ITEM_COLS} FROM items WHERE is_dir=0 AND (name LIKE ? OR vpath LIKE ?) "
                                   f"ORDER BY id LIMIT ?", (f"%{q}%", f"%{q}%", lim)).fetchall()
            matched = False
        else:
            matched = True
        return {"items": [{"item_id": r["id"], "name": r["name"], "vpath": r["vpath"], "size": r["size"],
                           "mime": r["mime"], "category": r["category"], "matches_rules": matched} for r in rows]}


@router.post("/cases/{c}/custom-artifacts/test")
def test_item(c: str, request: Request, body: dict = Body(...)):
    defn_in = _body_def(body)
    try:
        item_id = int(body.get("item_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "item_id is required")
    preview = min(MAX_PREVIEW, max(1, int(body.get("preview") or 100)))
    actor = actor_of(request)
    st = state_of(request)
    with st.ro(c) as case:
        row = case.db.execute(f"SELECT {ITEM_COLS} FROM items WHERE id=?", (item_id,)).fetchone()
        if row is None or row["is_dir"]:
            raise HTTPException(404, f"Item not found: {item_id}")
    with st.rw(c) as case:        # short write: plugin tests are audited before any code runs
        n = _test_defn(defn_in, bool(body.get("confirm_plugin")), case, actor, {"item_id": item_id})
    with st.ro(c) as case:
        tmp_dir = tempfile.mkdtemp(prefix="ca_custom_test_")
        try:
            path = _materialise(case, row, tmp_dir)
            if path is None:
                raise HTTPException(404, "Native content of this item is not available (not stored in the case)")
            t0 = time.monotonic()
            res = shared().run(n, path, file_info(path, **_info(row)), preview=preview,
                               force=bool(body.get("force", True)), timeout=float(body.get("timeout") or 60))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    res["seconds"] = round(time.monotonic() - t0, 3)
    res["item"] = {"item_id": row["id"], "name": row["name"], "vpath": row["vpath"], "sha256": row["sha256"]}
    res["definition"] = {"id": n["id"], "version": n["version"], "sha256": n["sha256"]}
    return _preview(n, res)


@router.post("/cases/{c}/custom-artifacts/test-upload")
async def test_upload(c: str, request: Request, definition: str = Form(...), file: UploadFile = File(...),
                      confirm_plugin: bool = Form(False), preview: int = Form(100)):
    try:
        defn_in = json.loads(definition)
    except ValueError:
        raise HTTPException(400, "definition must be JSON")
    import hashlib
    actor = actor_of(request)
    st = state_of(request)
    tmp_dir = tempfile.mkdtemp(prefix="ca_custom_sample_")
    try:
        name = os.path.basename((file.filename or "sample").replace("\\", "/")) or "sample"
        path = os.path.join(tmp_dir, "sample.bin")
        h, size = hashlib.sha256(), 0
        with open(path, "wb") as f:
            while True:
                b = await file.read(1024 * 1024)
                if not b:
                    break
                size += len(b)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, f"Sample larger than {MAX_UPLOAD >> 20} MiB")
                h.update(b)
                f.write(b)
        sample = {"sample_name": name, "sample_sha256": h.hexdigest(), "sample_size": size, "stored": False}
        with st.rw(c) as case:
            n = _test_defn(defn_in, confirm_plugin, case, actor, sample)
            case.audit("custom_artifacts.test_sample", actor, n["id"],
                       {"id": n["id"], "sha256": n["sha256"], **sample})
        from analyser.extract.sniff import sniff
        with open(path, "rb") as f:
            head = f.read(65536)
        try:
            ti = sniff(head, name, lambda: open(path, "rb"))
            mime, cat = ti.mime, ti.category
        except Exception:  # noqa: BLE001
            mime, cat = "", ""
        t0 = time.monotonic()
        res = shared().run(n, path, file_info(path, name=name, mime=mime, category=cat), force=True,
                           preview=min(MAX_PREVIEW, max(1, preview)), timeout=60)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)       # the sample never enters the case
    res["seconds"] = round(time.monotonic() - t0, 3)
    res["sample"] = sample
    res["definition"] = {"id": n["id"], "version": n["version"], "sha256": n["sha256"]}
    return _preview(n, res)


@router.post("/cases/{c}/custom-artifacts/run")
def run(c: str, request: Request, body: dict = Body(...)):
    keys = (body or {}).get("definition_ids")
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
        raise HTTPException(400, "definition_ids must be a non-empty list like ['case:my-def', 'library:example-...']")
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        missing = [k for k in keys if resolve(case.db, k) is None]
        if missing:
            raise HTTPException(404, f"Definition not found: {', '.join(missing)}")
        _busy(case.db)
        job_id = case.job_create("custom_artifacts", {"definition_ids": keys, "actor": actor})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, keys, actor)
    return {"job_id": job_id}


@router.get("/cases/{c}/custom-artifacts/export")
def export(c: str, request: Request, ids: str):
    keys = [k for k in (ids or "").split(",") if k.strip()]
    st = state_of(request)
    with st.rw(c) as case:
        ds = []
        for k in keys:
            d = resolve(case.db, k.strip())
            if d is None:
                raise HTTPException(404, f"Definition not found: {k}")
            ds.append(d)
        b = L.bundle(ds, actor_of(request), "case-analyser")
        case.audit("custom_artifacts.export", actor_of(request), None,
                   {"definitions": [{"id": d["id"], "version": d.get("version"), "sha256": d.get("sha256")} for d in ds]})
    fname = L.export_name(ds[0]) if len(ds) == 1 else "custom-artifacts-export.json"
    return Response(json.dumps(b, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.post("/cases/{c}/custom-artifacts/export-to")
def export_to(c: str, request: Request, body: dict = Body(...)):
    """Desktop: write the export bundle to the path chosen in the native Save dialog."""
    keys = [k for k in (body or {}).get("ids") or [] if isinstance(k, str)]
    dst = (body or {}).get("dst")
    if not keys or not isinstance(dst, str) or not dst.strip():
        raise HTTPException(400, "ids and dst are required")
    r = export(c, request, ",".join(keys))
    dst = os.path.abspath(dst)
    with open(dst, "wb") as f:
        f.write(r.body)
    return {"path": dst, "bytes": len(r.body)}


@router.post("/cases/{c}/custom-artifacts/import")
def import_defs(c: str, request: Request, body: dict = Body(...)):
    scope = (body or {}).get("scope") or "case"
    _check_scope(scope)
    try:
        items = L.parse_import((body or {}).get("text") or "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    overwrite = bool(body.get("overwrite"))
    actor = actor_of(request)
    out, errors = [], []
    with state_of(request).rw(c) as case:
        for raw in items:
            claimed = raw.get("sha256")
            raw = {k: v for k, v in raw.items() if k not in ("plugin_ack",)}
            raw["enabled"] = False
            exists = (case_get(case.db, raw.get("id") or "") if scope == "case" else L.get(raw.get("id") or "")) \
                if raw.get("id") else None
            if exists and not overwrite:
                errors.append({"id": raw.get("id"), "message": "a definition with this id exists (import with overwrite "
                                                               "to save it as a new version)"})
                continue
            n, errs, _w = D.validate(raw)
            if errs:
                errors.append({"id": raw.get("id"), "message": errs[0]["message"], "errors": errs})
                continue
            integrity = "verified" if claimed == n["sha256"] else ("no hash in file" if not claimed else "MISMATCH")
            if scope == "library":
                n2, errs, _w = L.save(raw, actor)
            else:
                n2, errs, _w = case_save(case, raw, actor)
            case.audit("custom_artifacts.import", actor, f"{scope}:{n2.get('id')}",
                       {"id": n2.get("id"), "version": n2.get("version"), "sha256": n2.get("sha256"),
                        "file_sha256": claimed, "integrity": integrity})
            out.append({"id": n2.get("id"), "version": n2.get("version"), "sha256": n2.get("sha256"),
                        "integrity": integrity})
    return {"imported": out, "errors": errors}
