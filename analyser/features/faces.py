"""Face clustering — "show all photos of this person" (OPTIONAL investigative aid; docs/validation/faces.md).

INVESTIGATIVE AID — NOT IDENTIFICATION. Faces in the case's pictures are detected (YuNet, with landmarks), aligned
and turned into 128-d embeddings (SFace) by analyser/extract/face_embed.py; similar faces are grouped by a
deterministic clustering (mutual-kNN graph at a cosine threshold, then exact average-linkage inside each component).
Clusters and similar-face results only say "the model finds these faces similar": every match must be verified by
the examiner on the original pictures. The examiner may name a cluster (linked to a person profile when that
feature is installed), confirm or reject single faces; all such changes are audited. The face models, thresholds and
clustering parameters are recorded with every clustering and in every export.

API
  GET  /faces/capabilities                         engine, models (licences, installed), parameters, disclaimer
  POST /faces/models/install                       download both models (pinned SHA-256) in the background
  POST /faces/models/import {path}                 install a model file obtained offline (hash must match)
  GET  /faces/models/progress
  GET  /cases/{c}/faces/status                     pictures scanned, faces, current clustering, persons feature
  POST /cases/{c}/faces/index {rescan?, threshold?}  job: detect + embed new pictures, then cluster
  POST /cases/{c}/faces/cluster {threshold?}       job: re-cluster (labels carried over by member overlap)
  GET  /cases/{c}/faces/clusters?page=&min_size=&labelled=
  GET  /cases/{c}/faces/clusters/{id}              members (faces, pictures, similarity, review status)
  PUT  /cases/{c}/faces/clusters/{id}              {label?, person_id?, note?}
  PUT  /cases/{c}/faces/clusters/{id}/members/{face_id}   {status: confirmed|rejected|auto}
  GET  /cases/{c}/faces/similar?face_id=&min_sim=&limit=  faces most similar to one face (ranked, banded)
  GET  /cases/{c}/faces/item/{item_id}             faces found in one picture
  GET  /cases/{c}/faces/{face_id}/crop?size=       JPEG of the face (from the picture in the case)
  POST /cases/{c}/faces/export {cluster_ids?}      Excel workbook (models, thresholds, caveats on the source sheet)
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case
from analyser.extract import face_embed as FE

router = APIRouter()

DISCLAIMER = FE.DISCLAIMER
DEFAULT_THRESHOLD = 0.40
MIN_THRESHOLD, MAX_THRESHOLD = 0.25, 0.80
K = 10
METHOD = f"mutual-{K}nn-components + average-linkage (exact, components <= {FE.REFINE_MAX} faces)"
SIM_MIN_DEFAULT = 0.30
STATUSES = ("auto", "confirmed", "rejected")


def _sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def persons_feature(con) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='persons'").fetchone())


def _person(con, pid: int | None) -> dict | None:
    """Person profile (features/persons.py) linked to a cluster: {id, name, status}; merged profiles point at the
    profile they were merged into."""
    if pid is None or not persons_feature(con):
        return None
    try:
        r = con.execute("SELECT name, status, merged_into FROM persons WHERE id=?", (pid,)).fetchone()
    except Exception:  # noqa: BLE001 - other schema version of the persons feature
        return None
    if r is None:
        return None
    d = {"id": pid, "name": r[0], "status": r[1]}
    if r[1] == "merged" and r[2]:
        d["merged_into"] = r[2]
    return d


def _threshold(v) -> float:
    try:
        t = float(v if v is not None else DEFAULT_THRESHOLD)
    except (TypeError, ValueError):
        raise HTTPException(400, "threshold must be a number")
    if not MIN_THRESHOLD <= t <= MAX_THRESHOLD:
        raise HTTPException(400, f"threshold must be between {MIN_THRESHOLD} and {MAX_THRESHOLD}")
    return round(t, 3)


# ================================================================================================ indexing
def index_pictures(case: Case, rescan: bool = False, progress=None, cancelled=None) -> dict:
    from PIL import Image
    from analyser.features.pictures import _read_picture
    con = case.db
    eng = FE.engine()
    tag = FE.model_tag()
    cond = "" if rescan else "AND (s.item_id IS NULL OR s.model IS NOT ? )"
    params = () if rescan else (tag,)
    todo = con.execute(f"SELECT i.id, i.sha256, i.stored, i.thumb_sha256, i.size FROM items i LEFT JOIN face_scanned s "
                       f"ON s.item_id = i.id WHERE i.category='Picture' AND i.is_dir=0 {cond} ORDER BY i.id",
                       params).fetchall()
    stats = {"pictures": len(todo), "with_faces": 0, "faces": 0, "too_small": 0, "no_content": 0, "errors": 0,
             "from_thumbnail": 0, "ms_per_picture": None}
    t0 = time.perf_counter()
    for k, r in enumerate(todo):
        if cancelled and k % 10 == 0 and cancelled():
            raise case_jobs.Cancelled()
        iid = r[0]
        con.execute("DELETE FROM faces WHERE item_id=?", (iid,))
        data, source = _read_picture(case, tuple(r))
        if data is None:
            stats["no_content"] += 1
            con.execute("INSERT OR REPLACE INTO face_scanned(item_id, faces, status, model, scanned_at) "
                        "VALUES (?,0,'no_content',?,?)", (iid, tag, time.time()))
            continue
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
            faces, info = eng.detect_embed(im)
        except Exception as e:  # noqa: BLE001
            stats["errors"] += 1
            con.execute("INSERT OR REPLACE INTO face_scanned(item_id, faces, status, detail, model, scanned_at) "
                        "VALUES (?,0,'error',?,?,?)", (iid, f"{type(e).__name__}: {e}"[:300], tag, time.time()))
            continue
        if source == "thumbnail":
            stats["from_thumbnail"] += 1
        for j, f in enumerate(faces):
            con.execute("INSERT INTO faces(item_id, idx, x, y, w, h, score, landmarks, size_px, source, embedding, "
                        "model, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (iid, j, f["x"], f["y"], f["w"], f["h"], f["score"], json.dumps(f["landmarks"]),
                         f["size_px"], source, FE.to_blob(f["embedding"]), tag, time.time()))
        stats["faces"] += len(faces)
        stats["with_faces"] += 1 if faces else 0
        stats["too_small"] += info["too_small"]
        con.execute("INSERT OR REPLACE INTO face_scanned(item_id, faces, too_small, status, model, scanned_at) "
                    "VALUES (?,?,?,'ok',?,?)", (iid, len(faces), info["too_small"], tag, time.time()))
        if k % 25 == 24:
            con.commit()
            if progress:
                progress(k + 1, len(todo))
    con.commit()
    if todo:
        stats["ms_per_picture"] = round((time.perf_counter() - t0) * 1000 / len(todo), 1)
    return stats


def _load_embeddings(con, tag: str):
    import numpy as np
    ids, vecs = [], []
    for fid, b in con.execute("SELECT id, embedding FROM faces WHERE model=? ORDER BY id", (tag,)):
        ids.append(fid)
        vecs.append(FE.from_blob(b))
    if not vecs:
        return ids, np.zeros((0, FE.EMB_DIM), np.float32)
    return ids, np.vstack(vecs).astype(np.float32)


def recluster(case: Case, threshold: float, actor: str | None) -> dict:
    import numpy as np
    con = case.db
    tag = FE.model_tag()
    t0 = time.perf_counter()
    ids, E = _load_embeddings(con, tag)
    res = FE.cluster(E, threshold, K)
    secs = round(time.perf_counter() - t0, 3)
    old = con.execute("SELECT id FROM face_clusterings WHERE current=1").fetchone()
    cur = con.execute("INSERT INTO face_clusterings(created_at, created_by, threshold, k, method, model, models, faces, "
                      "clusters, singletons, seconds, current) VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                      (time.time(), actor, threshold, K, METHOD, tag, json.dumps(FE.model_info()), len(ids),
                       len(res["clusters"]), res["singletons"], secs))
    cid = cur.lastrowid
    new_members: dict[int, set] = {}
    for ordn, grp in enumerate(res["clusters"], start=1):
        V = E[grp]
        cen = V.mean(axis=0)
        cen /= (np.linalg.norm(cen) or 1.0)
        sims = V @ cen
        rep = grp[int(np.argmax(sims))]
        c = con.execute("INSERT INTO face_clusters(clustering_id, ordinal, size, rep_face_id, cohesion) "
                        "VALUES (?,?,?,?,?)", (cid, ordn, len(grp), ids[rep], round(float(sims.mean()), 4)))
        kid = c.lastrowid
        con.executemany("INSERT INTO face_members(cluster_id, face_id, sim) VALUES (?,?,?)",
                        [(kid, ids[g], round(float(s), 4)) for g, s in zip(grp, sims)])
        new_members[kid] = {ids[g] for g in grp}
    carried = 0
    if old:
        # carry examiner labels (and per-face review) to the new cluster holding most of a labelled old cluster
        for oid, label, pid, note, lby, lat in con.execute(
                "SELECT id, label, person_id, note, label_by, label_at FROM face_clusters WHERE clustering_id=? AND "
                "(label IS NOT NULL OR person_id IS NOT NULL) ORDER BY id", (old[0],)).fetchall():
            om = {r[0]: (r[1], r[2], r[3]) for r in con.execute(
                "SELECT face_id, status, status_by, status_at FROM face_members WHERE cluster_id=?", (oid,))}
            keep = {f for f, s in om.items() if s[0] != "rejected"}
            best, best_n = None, 0
            for kid, mem in sorted(new_members.items()):
                n = len(mem & keep)
                if n > best_n:
                    best, best_n = kid, n
            taken = best and con.execute("SELECT label IS NOT NULL OR person_id IS NOT NULL FROM face_clusters "
                                         "WHERE id=?", (best,)).fetchone()[0]
            if best and best_n * 2 >= max(1, len(keep)) and not taken:
                con.execute("UPDATE face_clusters SET label=?, person_id=?, note=?, label_by=?, label_at=?, "
                            "carried_from=? WHERE id=?", (label, pid, note, lby, lat, oid, best))
                for f, (s, by, at) in om.items():
                    if s != "auto" and f in new_members[best]:
                        con.execute("UPDATE face_members SET status=?, status_by=?, status_at=? WHERE cluster_id=? "
                                    "AND face_id=?", (s, by, at, best, f))
                carried += 1
    con.execute("UPDATE face_clusterings SET current=0")
    con.execute("UPDATE face_clusterings SET current=1 WHERE id=?", (cid,))
    out = {"clustering_id": cid, "faces": len(ids), "clusters": len(res["clusters"]), "singletons": res["singletons"],
           "unrefined_components": res["unrefined"], "labels_carried": carried, "threshold": threshold, "k": K,
           "method": METHOD, "model": tag, "seconds": secs}
    case.audit("faces.cluster", actor, str(cid), out | {"previous": old[0] if old else None,
                                                        "disclaimer": DISCLAIMER})
    con.commit()
    return out


def run_job(case_path: str, job_id: int, actor: str | None, params: dict):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "faces")
        res: dict = {}
        if params.get("index"):
            case.job_update(job_id, phase="detect", message="Detecting and embedding faces (investigative aid)")
            res["index"] = index_pictures(
                case, bool(params.get("rescan")),
                progress=lambda d, t: case.job_update(job_id, done=d, total=t, commit=False),
                cancelled=lambda: case_jobs._cancelled(case, job_id))
            case.audit("faces.index", actor, None, res["index"] | {"models": FE.model_info(),
                                                                   "params": FE.capabilities()["params"]})
            case.db.commit()
        case.job_update(job_id, phase="cluster", message="Clustering faces")
        res["cluster"] = recluster(case, float(params["threshold"]), actor)
        msg = (f"{res['cluster']['faces']} face(s) in {res['cluster']['clusters']} cluster(s), "
               f"{res['cluster']['singletons']} unclustered")
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(), message=msg)
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
            if isinstance(exc, case_jobs.Cancelled):
                case.audit("faces.cancelled", actor, None, {"job_id": job_id})
                case.db.commit()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


# ================================================================================================ model install (app)
_INSTALL: dict = {}
_ILOCK = threading.Lock()


def _install_worker(actor):
    try:
        rec = FE.download_models(progress=lambda d, t: _INSTALL.update(done=d, total=t), actor=actor)
        _INSTALL.update(status="done", models=rec["models"], finished_at=time.time())
    except Exception as e:  # noqa: BLE001
        _INSTALL.update(status="failed", error=f"{type(e).__name__}: {e}", finished_at=time.time())


@router.get("/faces/capabilities")
def capabilities():
    cap = FE.capabilities()
    if _INSTALL:
        cap["install"] = dict(_INSTALL)
    return cap


@router.post("/faces/models/install")
def install_models(request: Request):
    with _ILOCK:
        if _INSTALL.get("status") == "running":
            return dict(_INSTALL)
        _INSTALL.clear()
        _INSTALL.update(status="running", done=0, total=sum(m["size"] for m in FE.MODELS.values()),
                        started_at=time.time())
    threading.Thread(target=_install_worker, args=(actor_of(request),), daemon=True, name="faces-install").start()
    return dict(_INSTALL)


@router.post("/faces/models/import")
def import_models(body: dict = Body(default={})):
    p = str(body.get("path") or "")
    if not os.path.isfile(p):
        raise HTTPException(400, "path must name a local model file")
    try:
        FE.check_allowed(os.path.basename(p))
        return {"installed": FE.import_model(p)}
    except FE.LicenceRefused as e:
        raise HTTPException(403, str(e))
    except FE.FaceError as e:
        raise HTTPException(400, str(e))


@router.get("/faces/models/progress")
def install_progress():
    return dict(_INSTALL) or {"status": "installed" if FE.capabilities()["available"] else "idle"}


# ================================================================================================ case API
def _need_engine():
    if not FE.available():
        raise HTTPException(409, "Face clustering is not available: " + (FE.capabilities()["hint"] or ""))


def _current(con):
    return con.execute("SELECT id, created_at, created_by, threshold, k, method, model, models, faces, clusters, "
                       "singletons, seconds FROM face_clusterings WHERE current=1").fetchone()


def _clustering_dict(r) -> dict | None:
    if r is None:
        return None
    return {"id": r[0], "created_at": iso(r[1]), "created_by": r[2], "threshold": r[3], "k": r[4], "method": r[5],
            "model": r[6], "models": jloads(r[7], {}), "faces": r[8], "clusters": r[9], "singletons": r[10],
            "seconds": r[11]}


@router.get("/cases/{c}/faces/status")
def status(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        pics = con.execute("SELECT COUNT(*) FROM items WHERE category='Picture' AND is_dir=0").fetchone()[0]
        scanned, with_faces, small = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(faces > 0),0), COALESCE(SUM(too_small),0) FROM face_scanned").fetchone()
        nfaces = con.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
        job = con.execute("SELECT id, status, phase, done, total, message FROM jobs WHERE kind='faces' "
                          "ORDER BY id DESC LIMIT 1").fetchone()
        return {"pictures": pics, "scanned": scanned, "with_faces": with_faces, "faces": nfaces,
                "too_small": small, "clustering": _clustering_dict(_current(con)),
                "persons_feature": persons_feature(con), "available": FE.available(),
                "default_threshold": DEFAULT_THRESHOLD, "threshold_range": [MIN_THRESHOLD, MAX_THRESHOLD],
                "job": dict(zip(("id", "status", "phase", "done", "total", "message"), tuple(job))) if job else None,
                "disclaimer": DISCLAIMER, "disclaimer_long": FE.DISCLAIMER_LONG}


def _start_job(request: Request, c: str, params: dict) -> dict:
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        running = case.db.execute("SELECT id FROM jobs WHERE kind='faces' AND status IN ('queued','running')").fetchone()
        if running:
            raise HTTPException(409, f"A face job is already running (job {running[0]})")
        job_id = case.job_create("faces", params)
        case.audit("faces.request", actor, None, params | {"job_id": job_id})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, actor, params)
    return {"job_id": job_id, "disclaimer": DISCLAIMER}


@router.post("/cases/{c}/faces/index")
def start_index(c: str, request: Request, body: dict = Body(default={})):
    _need_engine()
    return _start_job(request, c, {"index": True, "rescan": bool(body.get("rescan")),
                                   "threshold": _threshold(body.get("threshold"))})


@router.post("/cases/{c}/faces/cluster")
def start_cluster(c: str, request: Request, body: dict = Body(default={})):
    return _start_job(request, c, {"index": False, "threshold": _threshold(body.get("threshold"))})


def _cluster_row(con, r) -> dict:
    keys = ("id", "clustering_id", "ordinal", "size", "rep_face_id", "cohesion", "label", "person_id", "note",
            "label_by", "label_at", "carried_from")
    d = dict(zip(keys, tuple(r)))
    d["label_at"] = iso(d["label_at"])
    d["person"] = _person(con, d["person_id"])
    n = con.execute("SELECT COALESCE(SUM(status='confirmed'),0), COALESCE(SUM(status='rejected'),0), "
                    "COUNT(DISTINCT f.item_id) FROM face_members m JOIN faces f ON f.id = m.face_id WHERE "
                    "m.cluster_id=?", (d["id"],)).fetchone()
    d.update(confirmed=n[0], rejected=n[1], pictures=n[2])
    return d


_CCOLS = ("id, clustering_id, ordinal, size, rep_face_id, cohesion, label, person_id, note, label_by, label_at, "
          "carried_from")


@router.get("/cases/{c}/faces/clusters")
def list_clusters(c: str, request: Request, page: int = 1, page_size: int = 60, min_size: int = 2,
                  labelled: str | None = None, q: str | None = None):
    page, page_size = max(1, page), max(1, min(500, page_size))
    with state_of(request).ro(c) as case:
        con = case.db
        cur = _current(con)
        if cur is None:
            return {"clustering": None, "total": 0, "items": [], "disclaimer": DISCLAIMER}
        w, p = ["clustering_id=?", "size>=?"], [cur[0], max(1, min_size)]
        if labelled in ("1", "true", "yes"):
            w.append("(label IS NOT NULL OR person_id IS NOT NULL)")
        elif labelled in ("0", "false", "no"):
            w.append("label IS NULL AND person_id IS NULL")
        if q:
            w.append("label LIKE ?")
            p.append(f"%{q}%")
        where = " AND ".join(w)
        total = con.execute(f"SELECT COUNT(*) FROM face_clusters WHERE {where}", p).fetchone()[0]
        rows = con.execute(f"SELECT {_CCOLS} FROM face_clusters WHERE {where} ORDER BY ordinal LIMIT ? OFFSET ?",
                           p + [page_size, (page - 1) * page_size]).fetchall()
        return {"clustering": _clustering_dict(cur), "total": total, "page": page, "page_size": page_size,
                "items": [_cluster_row(con, r) for r in rows], "disclaimer": DISCLAIMER}


def _face_items(con, face_ids: list[int]) -> dict[int, dict]:
    out = {}
    for part in chunks(face_ids):
        for r in con.execute(f"SELECT f.id, f.item_id, f.idx, f.x, f.y, f.w, f.h, f.score, f.size_px, f.source, "
                             f"i.name, i.vpath, i.sha256, COALESCE(i.doc_time, i.mtime) FROM faces f JOIN items i ON "
                             f"i.id = f.item_id WHERE f.id IN ({qmarks(len(part))})", part):
            out[r[0]] = {"face_id": r[0], "item_id": r[1], "idx": r[2], "box": {"x": r[3], "y": r[4], "w": r[5],
                                                                                 "h": r[6]},
                         "score": r[7], "size_px": r[8], "source": r[9], "name": r[10], "vpath": r[11],
                         "sha256": r[12], "date": iso(r[13])}
    return out


@router.get("/cases/{c}/faces/clusters/{kid}")
def get_cluster(c: str, kid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        r = con.execute(f"SELECT {_CCOLS} FROM face_clusters WHERE id=?", (kid,)).fetchone()
        if r is None:
            raise HTTPException(404, "Cluster not found")
        d = _cluster_row(con, r)
        mem = con.execute("SELECT face_id, sim, status, status_by, status_at FROM face_members WHERE cluster_id=? "
                          "ORDER BY sim DESC, face_id", (kid,)).fetchall()
        info = _face_items(con, [m[0] for m in mem])
        d["members"] = [info[m[0]] | {"sim": m[1], "band": FE.band(m[1] or 0), "status": m[2], "status_by": m[3],
                                      "status_at": iso(m[4])} for m in mem if m[0] in info]
        d["clustering"] = _clustering_dict(con.execute(
            "SELECT id, created_at, created_by, threshold, k, method, model, models, faces, clusters, singletons, "
            "seconds FROM face_clusterings WHERE id=?", (d["clustering_id"],)).fetchone())
        d["disclaimer"] = DISCLAIMER
        return d


@router.put("/cases/{c}/faces/clusters/{kid}")
def update_cluster(c: str, kid: int, request: Request, body: dict = Body(default={})):
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        r = con.execute("SELECT label, person_id, note FROM face_clusters WHERE id=?", (kid,)).fetchone()
        if r is None:
            raise HTTPException(404, "Cluster not found")
        label = r[0] if "label" not in body else (" ".join(str(body.get("label") or "").split())[:200] or None)
        note = r[2] if "note" not in body else (str(body.get("note") or "")[:4000] or None)
        pid = r[1]
        if "person_id" in body:
            pid = body.get("person_id")
            if pid is not None:
                if not persons_feature(con):
                    raise HTTPException(400, "Person profiles are not available in this installation; use a name")
                pid = int(pid)
                pp = _person(con, pid)
                if pp is None or pp["status"] != "active":
                    raise HTTPException(404, f"Person {pid} not found (or not active)")
        con.execute("UPDATE face_clusters SET label=?, person_id=?, note=?, label_by=?, label_at=? WHERE id=?",
                    (label, pid, note, actor, time.time(), kid))
        case.audit("faces.cluster.label", actor, str(kid), {"before": {"label": r[0], "person_id": r[1]},
                                                            "after": {"label": label, "person_id": pid},
                                                            "note_changed": note != r[2]})
        return _cluster_row(con, con.execute(f"SELECT {_CCOLS} FROM face_clusters WHERE id=?", (kid,)).fetchone())


@router.put("/cases/{c}/faces/clusters/{kid}/members/{fid}")
def review_member(c: str, kid: int, fid: int, request: Request, body: dict = Body(default={})):
    s = str(body.get("status") or "")
    if s not in STATUSES:
        raise HTTPException(400, f"status must be one of {', '.join(STATUSES)}")
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        r = con.execute("SELECT status FROM face_members WHERE cluster_id=? AND face_id=?", (kid, fid)).fetchone()
        if r is None:
            raise HTTPException(404, "Face is not a member of this cluster")
        con.execute("UPDATE face_members SET status=?, status_by=?, status_at=? WHERE cluster_id=? AND face_id=?",
                    (s, actor, time.time(), kid, fid))
        item = con.execute("SELECT item_id FROM faces WHERE id=?", (fid,)).fetchone()[0]
        case.audit("faces.member.review", actor, f"{kid}/{fid}", {"before": r[0], "after": s, "item_id": item})
    return {"cluster_id": kid, "face_id": fid, "status": s}


_EMB_CACHE: dict = {}


def _embeddings_cached(con):
    db_file = con.execute("PRAGMA database_list").fetchone()[2] or ""
    tag = FE.model_tag()
    ver = con.execute("SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(SUM(id),0) FROM faces WHERE model=?",
                      (tag,)).fetchone()
    hit = _EMB_CACHE.get(db_file)
    if hit and hit[0] == tuple(ver):
        return hit[1], hit[2]
    ids, E = _load_embeddings(con, tag)
    _EMB_CACHE[db_file] = (tuple(ver), ids, E)
    return ids, E


@router.get("/cases/{c}/faces/similar")
def similar(c: str, request: Request, face_id: int, min_sim: float = SIM_MIN_DEFAULT, limit: int = 100):
    import numpy as np
    limit = max(1, min(1000, limit))
    min_sim = max(0.0, min(1.0, float(min_sim)))
    st = state_of(request)
    with st.ro(c) as case:
        con = case.db
        q = con.execute("SELECT embedding, model, item_id FROM faces WHERE id=?", (face_id,)).fetchone()
        if q is None:
            raise HTTPException(404, "Face not found")
        ids, E = _embeddings_cached(con)
        v = FE.from_blob(q[0])
        sims = E @ v if len(ids) else np.zeros(0, np.float32)
        order = np.lexsort((np.asarray(ids), -sims)) if len(ids) else []
        hits = []
        for i in order:
            if ids[i] == face_id:
                continue
            s = float(sims[i])
            if s < min_sim or len(hits) >= limit:
                break
            hits.append((ids[i], round(s, 4)))
        info = _face_items(con, [h[0] for h in hits] + [face_id])
        clusters = {}
        for part in chunks([h[0] for h in hits]):
            for fid, kid, lab in con.execute(
                    f"SELECT m.face_id, k.id, k.label FROM face_members m JOIN face_clusters k ON k.id = m.cluster_id "
                    f"JOIN face_clusterings g ON g.id = k.clustering_id AND g.current=1 WHERE m.face_id IN "
                    f"({qmarks(len(part))})", part):
                clusters[fid] = {"id": kid, "label": lab}
        path = case.path
    st.audit(path, "faces.similar", actor_of(request), str(face_id), {"min_sim": min_sim, "limit": limit,
                                                                      "results": len(hits), "model": q[1]})
    return {"query": info.get(face_id), "min_sim": min_sim, "model": q[1],
            "reference_same_person": FE.SAME_PERSON_REF, "bands": [list(b) for b in FE.BANDS],
            "items": [info[f] | {"sim": s, "band": FE.band(s), "cluster": clusters.get(f)} for f, s in hits if f in info],
            "disclaimer": DISCLAIMER}


@router.get("/cases/{c}/faces/item/{iid}")
def item_faces(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        sc = con.execute("SELECT faces, too_small, status, scanned_at FROM face_scanned WHERE item_id=?",
                         (iid,)).fetchone()
        ids = [r[0] for r in con.execute("SELECT id FROM faces WHERE item_id=? ORDER BY idx", (iid,))]
        info = _face_items(con, ids)
        cl = {}
        for part in chunks(ids):
            for fid, kid, lab, s in con.execute(
                    f"SELECT m.face_id, k.id, k.label, m.status FROM face_members m JOIN face_clusters k ON "
                    f"k.id = m.cluster_id JOIN face_clusterings g ON g.id = k.clustering_id AND g.current=1 WHERE "
                    f"m.face_id IN ({qmarks(len(part))})", part):
                cl[fid] = {"id": kid, "label": lab, "status": s}
        return {"item_id": iid, "scanned": bool(sc), "status": sc[2] if sc else None,
                "too_small": sc[1] if sc else None, "faces": [info[f] | {"cluster": cl.get(f)} for f in ids],
                "disclaimer": DISCLAIMER}


@router.get("/cases/{c}/faces/{fid}/crop")
def face_crop(c: str, fid: int, request: Request, size: int = 128):
    from analyser.features.pictures import _read_picture
    size = max(32, min(512, size))
    with state_of(request).ro(c) as case:
        con = case.db
        r = con.execute("SELECT f.x, f.y, f.w, f.h, i.id, i.sha256, i.stored, i.thumb_sha256, i.size, f.source "
                        "FROM faces f JOIN items i ON i.id = f.item_id WHERE f.id=?", (fid,)).fetchone()
        if r is None:
            raise HTTPException(404, "Face not found")
        data, _src = _read_picture(case, (r[4], r[5], r[6], r[7], r[8]))
    if data is None:
        raise HTTPException(404, "Picture content is not available in the case")
    try:
        jpg = FE.crop_jpeg(data, {"x": r[0], "y": r[1], "w": r[2], "h": r[3]}, size)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"Cannot render the face: {e}")
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


# ================================================================================================ export
def write_xlsx(case: Case, cluster_ids: list[int] | None, path: str, actor: str | None) -> dict:
    from . import xlsx_export as X
    from analyser.core import audit_chain
    con = case.db
    cur = _current(con)
    if cur is None:
        raise HTTPException(409, "No face clustering yet")
    cl = _clustering_dict(cur)
    tz, label = X._tz(None, con)
    book = X.Book(tz, label)
    w, p = "clustering_id=?", [cl["id"]]
    if cluster_ids:
        w += f" AND id IN ({qmarks(len(cluster_ids))})"
        p += cluster_ids
    rows = con.execute(f"SELECT {_CCOLS} FROM face_clusters WHERE {w} ORDER BY ordinal", p).fetchall()
    s1 = book.sheet("Clusters", [X.col("cluster", "Cluster #", "int", 10), X.col("label", "Examiner label", "text", 28),
                                 X.col("person", "Person profile", "text", 22), X.col("size", "Faces", "int", 8),
                                 X.col("pictures", "Pictures", "int", 9), X.col("confirmed", "Confirmed", "int", 10),
                                 X.col("rejected", "Rejected", "int", 9), X.col("cohesion", "Cohesion", "num", 10),
                                 X.col("label_by", "Labelled by", "text", 16), X.col("note", "Note", "long", 40)])
    s2 = book.sheet("Faces", [X.col("cluster", "Cluster #", "int", 10), X.col("label", "Examiner label", "text", 24),
                              X.col("face", "Face ID", "int", 9), X.col("item", "Item ID", "int", 9),
                              X.col("name", "File name", "text", 28), X.col("vpath", "Path", "path", 50),
                              X.col("sha", "SHA-256", "hash", 66), X.col("date", "Date", "date", 20),
                              X.col("sim", "Similarity to cluster centre", "num", 12),
                              X.col("band", "Band", "text", 10), X.col("status", "Examiner review", "text", 14),
                              X.col("box", "Face box (x, y, w, h fractions)", "text", 26),
                              X.col("px", "Face size (px)", "int", 10), X.col("source", "Analysed from", "text", 12)])
    nfaces = 0
    for r in rows:
        d = _cluster_row(con, r)
        s1.append([d["ordinal"], d["label"], (d["person"] or {}).get("name"), d["size"], d["pictures"],
                   d["confirmed"], d["rejected"], d["cohesion"], d["label_by"], d["note"]])
        mem = con.execute("SELECT face_id, sim, status FROM face_members WHERE cluster_id=? ORDER BY sim DESC, "
                          "face_id", (d["id"],)).fetchall()
        info = _face_items(con, [m[0] for m in mem])
        for fid, sim, stt in mem:
            f = info.get(fid)
            if not f:
                continue
            b = f["box"]
            s2.append([d["ordinal"], d["label"], fid, f["item_id"], f["name"], f["vpath"], f["sha256"], f["date"],
                       sim, FE.band(sim or 0), stt, f"{b['x']}, {b['y']}, {b['w']}, {b['h']}", f["size_px"],
                       f["source"]])
            nfaces += 1
    ci = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    anchor = audit_chain.anchor(con)
    models = cl["models"] or {}
    src = [("Export", "Face clusters — investigative aid, NOT identification"), ("Case", ci.get("name")),
           ("Case number", ci.get("case_number")), ("Tool", f"{TOOL_NAME} {TOOL_VERSION}"),
           ("Generated at (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
           ("Generated by", actor or "(not recorded)"), ("IMPORTANT", FE.DISCLAIMER_LONG),
           ("Face detector", f"{models.get('detector', {}).get('name')} — SHA-256 "
                             f"{models.get('detector', {}).get('sha256')} ({models.get('detector', {}).get('licence')})"),
           ("Face embedding model", f"{models.get('embedder', {}).get('name')} — SHA-256 "
                                    f"{models.get('embedder', {}).get('sha256')} "
                                    f"({models.get('embedder', {}).get('licence')})"),
           ("Detection parameters", FE.capabilities()["params"]),
           ("Clustering", f"#{cl['id']} created {cl['created_at']} by {cl['created_by'] or '(not recorded)'}"),
           ("Clustering method", cl["method"]), ("Cosine threshold", cl["threshold"]), ("Neighbours (k)", cl["k"]),
           ("Similarity bands", "strong >= 0.50; possible >= 0.363 (OpenCV SFace reference on LFW, not calibrated "
                                "for this case); weak below"),
           ("Faces clustered / clusters / unclustered", f"{cl['faces']} / {cl['clusters']} / {cl['singletons']}"),
           ("Rows: Clusters", s1.rows), ("Rows: Faces", s2.rows),
           ("Audit chain head at generation", f"#{anchor.get('head_id')} {anchor.get('head_hash')}"
            if anchor.get("head_hash") else anchor.get("status", "not started")),
           ("Labels", "Cluster labels and review statuses are the examiner's work product, not model output."),
           ("File integrity", "The SHA-256 of this workbook is recorded in the case audit log (faces.export).")]
    book.write_source(src)
    book.save(path)
    return {"clusters": s1.rows, "faces": nfaces, "clustering_id": cl["id"], "threshold": cl["threshold"]}


@router.post("/cases/{c}/faces/export")
def export(c: str, request: Request, body: dict = Body(default={})):
    ids = [int(x) for x in (body.get("cluster_ids") or [])] or None
    actor = actor_of(request)
    st = state_of(request)
    with st.ro(c) as case:
        out_dir = os.path.join(case.path, "exports")
        os.makedirs(out_dir, exist_ok=True)
        name = f"face-clusters-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.xlsx"
        path = os.path.join(out_dir, name)
        tmp = path + ".tmp"
        try:
            res = write_xlsx(case, ids, tmp, actor)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        cpath = case.path
    sha = _sha_file(path)
    res.update(file=name, sha256=sha, bytes=os.path.getsize(path))
    st.audit(cpath, "faces.export", actor, name, res | {"disclaimer": DISCLAIMER})
    return res
