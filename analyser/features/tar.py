"""Technology-assisted review (TAR) — continuous active learning (CAL) with recall estimation and a defensible record.

A TAR project reviews a frozen SCOPE (snapshot of a saved search, tag, evidence source, search or the whole case).
The examiner codes documents Relevant / Not relevant through the project queue; the decisions are ordinary review
coding (review_coding / review_coding_history, the same field the Review screen and prioritise.py use — nothing is
duplicated). After every `retrain_every` decisions a model is retrained on ALL current decisions in the scope and the
uncoded documents are re-ranked. The queue always serves the top-ranked uncoded document, except every
`calibration_every`-th position, which is a seeded uniformly random uncoded document (calibration). Before the first
model: documents matching the optional seed query first, then seeded random documents.

Validation: an ELUSION TEST draws a seeded random sample of the uncoded (optionally low-ranked) documents; the
examiner codes it blind to the score; the share of relevant documents in the sample (exact Clopper-Pearson interval)
estimates how many relevant documents remain, and recall = found / (found + remaining). A stopping recommendation
combines the elusion estimate with the knee of the gain curve and the recent yield of the queue; every parameter is
shown. The examiner decides — "stop" / "resume" decisions are recorded with the statistics that were on screen.

RANKING IS A REVIEW AID; RELEVANCE DECISIONS ARE THE EXAMINER'S. Nothing is ever coded automatically.

Endpoints (under /api/cases/{c}; actor = X-Examiner; every write audited in the same transaction):
  GET  /tar/scopes                                  saved searches, tags, evidence sources for the scope picker
  GET  /tar/projects                                projects with status
  POST /tar/projects                                {name?, scope, field_key?, positive?, negative?, seed_query?, settings?}
  GET  /tar/projects/{p}                            project + counts + model + staleness
  PUT  /tar/projects/{p}                            {name?, settings?}
  POST /tar/projects/{p}/scope/refresh              re-resolve the scope definition (new evidence) — recorded
  POST /tar/projects/{p}/train                      {wait?, force?} -> job_id | result
  GET  /tar/projects/{p}/queue?limit=               next documents with the reason each is shown
  POST /tar/projects/{p}/code                       {item_id, decision: relevant|not_relevant, note?}
  GET  /tar/projects/{p}/items/{i}/why              score, rank and the features that drove it ("why ranked")
  GET  /tar/projects/{p}/gain                       gain curve + random-review baseline
  GET  /tar/projects/{p}/decisions?offset=&limit=   decision log (who, when, why shown, model version)
  GET  /tar/projects/{p}/models                     model history
  POST /tar/projects/{p}/elusion                    {sample_size?, seed?, min_rank?, confidence?}
  GET  /tar/projects/{p}/elusion                    tests with estimates;  GET .../elusion/{t}/next  next sample doc
  GET  /tar/projects/{p}/stopping                   recommendation with statistics and parameters
  POST /tar/projects/{p}/decision                   {action: stop|resume, note?}
  POST /tar/projects/{p}/verify                     {version?} re-run a model from its stored labels, compare hashes
  POST /tar/projects/{p}/report                     {formats?, title?} -> job_id (court report, annex "TAR")
  POST /tar/projects/{p}/export                     {format: json|csv} -> file in exports/ (sha256 audited)
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import random
import threading
import time
from collections import Counter
from datetime import datetime, timezone

import numpy as np
from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case
from analyser.features import prioritise as pr
from analyser.features import review as rv
from analyser.features import tar_model as tm

router = APIRouter()

LABEL = "Ranking is a review aid; relevance decisions are the examiner's."
DEFAULT_SETTINGS = {"seed": 1729, "C": 4.0, "retrain_every": 10, "auto_retrain": True, "calibration_every": 10,
                    "min_each": 1, "target_recall": 0.75, "confidence": 0.95, "yield_window": 100,
                    "yield_max_rate": 0.02, "knee_min_reviewed": 150}
QUEUE_REASONS = ("top_ranked", "calibration_random", "seed_search", "random_initial", "examiner_selected")
REASON_LABEL = {"top_ranked": "Top-ranked", "calibration_random": "Random (calibration)", "seed_search": "Seed search",
                "random_initial": "Random (before first model)", "examiner_selected": "Chosen by examiner",
                "elusion_sample": "Elusion sample", "recode": "Re-coded"}
DECISIONS = ("relevant", "not_relevant")
DASH = "\u2014"


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


# ================================================================================================ settings / project
def _settings(v, base: dict | None = None) -> dict:
    s = dict(base or DEFAULT_SETTINGS)
    for k, d in DEFAULT_SETTINGS.items():
        s.setdefault(k, d)
    if v is None:
        return s
    if not isinstance(v, dict):
        _bad("settings must be an object")
    lim = {"seed": (0, 2**31 - 1), "retrain_every": (1, 10_000), "calibration_every": (0, 1000), "min_each": (1, 1000),
           "yield_window": (10, 10_000), "knee_min_reviewed": (1, 100_000)}
    flim = {"C": (0.01, 1000.0), "target_recall": (0.05, 0.999), "confidence": (0.5, 0.999), "yield_max_rate": (0.0, 1.0)}
    for k, val in v.items():
        if k not in DEFAULT_SETTINGS:
            _bad(f"Unknown setting: {k}")
        try:
            if k in lim:
                val = int(val)
                if not lim[k][0] <= val <= lim[k][1]:
                    _bad(f"{k} must be between {lim[k][0]} and {lim[k][1]}")
            elif k in flim:
                val = float(val)
                if not flim[k][0] <= val <= flim[k][1]:
                    _bad(f"{k} must be between {flim[k][0]} and {flim[k][1]}")
            elif k == "auto_retrain":
                val = bool(val)
        except (TypeError, ValueError):
            _bad(f"Invalid value for {k}")
        s[k] = val
    return s


def _proj(con, pid: int):
    r = con.execute("SELECT * FROM tar_projects WHERE id=?", (pid,)).fetchone()
    if not r:
        _bad("TAR project not found", 404)
    return r


def _sett(proj) -> dict:
    return _settings(None, jloads(proj["settings"], {}) or {})


def _event(con, pid: int, actor, kind: str, detail: dict | None = None):
    con.execute("INSERT INTO tar_events(project_id, at, actor, kind, detail) VALUES (?,?,?,?,?)",
                (pid, time.time(), actor, kind, json.dumps(detail or {}, ensure_ascii=False, default=str)))


def scope_ids(con, pid: int) -> list[int]:
    return [r[0] for r in con.execute("SELECT item_id FROM tar_scope WHERE project_id=? ORDER BY item_id", (pid,))]


def _negset(proj) -> set:
    return set(jloads(proj["negatives"], []) or []) | {proj["negative"]}


def _label_of(proj, value) -> int | None:
    v = jloads(value) if isinstance(value, str) else value
    vs = v if isinstance(v, list) else [v]
    if proj["positive"] in vs:
        return 1
    if any(x in _negset(proj) for x in vs):
        return 0
    return None


def labels(con, proj) -> dict[int, int]:
    """{item_id: 1 | 0} from the CURRENT coding of the project's field, scope documents only."""
    out = {}
    for iid, val in con.execute("SELECT rc.item_id, rc.value FROM review_coding rc JOIN tar_scope s ON s.item_id=rc.item_id "
                                "AND s.project_id=? WHERE rc.field_id=?", (proj["id"], proj["field_id"])):
        lab = _label_of(proj, val)
        if lab is not None:
            out[iid] = lab
    return out


def coded_ids(con, proj) -> set[int]:
    return {r[0] for r in con.execute("SELECT rc.item_id FROM review_coding rc JOIN tar_scope s ON s.item_id=rc.item_id "
                                      "AND s.project_id=? WHERE rc.field_id=?", (proj["id"], proj["field_id"]))}


def _model_row(con, proj):
    if not proj["model_id"]:
        return None
    return con.execute("SELECT * FROM tar_models WHERE id=?", (proj["model_id"],)).fetchone()


def _since_train(con, proj, model) -> int:
    hid = model["history_id"] if model is not None else 0
    return con.execute("SELECT COUNT(*) FROM review_coding_history h JOIN tar_scope s ON s.item_id=h.item_id AND "
                       "s.project_id=? WHERE h.field_id=? AND h.id>?", (proj["id"], proj["field_id"], hid or 0)).fetchone()[0]


def _model_out(r, full: bool = False) -> dict | None:
    if r is None:
        return None
    met = jloads(r["metrics"], {}) or {}
    out = {"id": r["id"], "version": r["version"], "trained_at": iso(r["trained_at"]), "trained_by": r["trained_by"],
           "trigger": r["trigger"], "positives": r["positives"], "negatives": r["negatives"], "documents": r["documents"],
           "features": r["features"], "labels_sha256": r["labels_sha256"], "model_sha256": r["model_sha256"],
           "ranking_sha256": r["ranking_sha256"], "vectors_sha256": r["vectors_sha256"],
           "seconds": met.get("seconds"), "retrain_seconds": met.get("retrain_seconds")}
    if full:
        out["params"] = jloads(r["params"], {})
        out["metrics"] = met
    return out


_RUNNING: set[tuple[str, int]] = set()
_RUN_LOCK = threading.Lock()


def _project_out(con, proj, path: str | None = None) -> dict:
    s = _sett(proj)
    lab = labels(con, proj)
    coded = coded_ids(con, proj)
    npos = sum(lab.values())
    model = _model_row(con, proj)
    f = next((x for x in rv.load_fields(con) if x["id"] == proj["field_id"]), None)
    n_dec = con.execute("SELECT COUNT(*) FROM tar_decisions WHERE project_id=?", (proj["id"],)).fetchone()[0]
    return {"id": proj["id"], "name": proj["name"], "scope": jloads(proj["scope"], {}), "scope_count": proj["scope_count"],
            "scope_sha256": proj["scope_sha256"], "field_id": proj["field_id"], "field_key": proj["field_key"],
            "field_label": f["label"] if f else proj["field_key"], "positive": proj["positive"],
            "negative": proj["negative"], "negatives": sorted(_negset(proj)), "seed_query": proj["seed_query"],
            "settings": s, "status": proj["status"], "created_at": iso(proj["created_at"]), "created_by": proj["created_by"],
            "positives": npos, "negatives_coded": len(lab) - npos, "coded": len(coded), "coded_other": len(coded) - len(lab),
            "uncoded": proj["scope_count"] - len(coded), "tar_decisions": n_dec,
            "ready": npos >= s["min_each"] and len(lab) - npos >= s["min_each"],
            "since_train": _since_train(con, proj, model), "model": _model_out(model),
            "training": bool(path and (path, proj["id"]) in _RUNNING), "label": LABEL}


# ================================================================================================ scope
def _resolve_scope(con, scope: dict) -> tuple[list[int], dict, list[int]]:
    """(document ids ascending, stored definition with description, seed-query hits)."""
    scope = rv._dict(scope, "scope")
    t = scope.get("type")
    desc = ""
    if t == "all":
        ids = pr._reviewable_ids(con)
        desc = "All reviewable documents of the case"
        stored = {"type": "all"}
    elif t == "evidence":
        evs = sorted({int(x) for x in (scope.get("evidence_ids") or [])})
        if not evs:
            _bad("scope.evidence_ids is required")
        rows = con.execute(f"SELECT id, label FROM evidence WHERE id IN ({qmarks(len(evs))}) ORDER BY id", evs).fetchall()
        if len(rows) != len(evs):
            _bad("Evidence source not found", 404)
        ids = [r[0] for r in con.execute(
            f"SELECT i.id FROM items i WHERE i.evidence_id IN ({qmarks(len(evs))}) AND {pr._REVIEWABLE} ORDER BY i.id",
            (*evs, *rv.NON_DOC_CATEGORIES))]
        desc = "Evidence: " + ", ".join(r[1] for r in rows)
        stored = {"type": "evidence", "evidence_ids": evs}
    else:
        ids = rv.resolve_source(con, scope)
        if t == "saved_search":
            r = con.execute("SELECT name, query FROM saved_searches WHERE id=?", (scope.get("saved_search_id"),)).fetchone()
            desc = f"Saved search \u201c{r['name']}\u201d"
            stored = {"type": t, "saved_search_id": scope.get("saved_search_id"), "query": jloads(r["query"], {})}
        elif t == "tag":
            r = con.execute("SELECT name FROM tags WHERE id=?", (scope.get("tag_id"),)).fetchone()
            desc = f"Tag \u201c{r['name']}\u201d"
            stored = {"type": t, "tag_id": scope.get("tag_id")}
        elif t == "search":
            q = (scope.get("search") or {}).get("q") or ""
            desc = f"Search \u201c{q}\u201d" if q else "Search (filters only)"
            stored = {"type": t, "search": scope.get("search")}
        else:
            desc = {"folder": "Finding folder", "batch": "Review batch", "items": "Selected items",
                    "coding": "Coded documents"}.get(t, str(t))
            stored = {k: v for k, v in scope.items() if k != "description"}
    stored["description"] = desc
    ids = [i for i in ids if i is not None]
    return ids, stored, []


def _seed_hits(con, ids: list[int], seed_query: str | None) -> list[int]:
    if not seed_query:
        return []
    from analyser.api.search import QueryError, matching_ids
    try:
        hits = set(matching_ids(con, {"q": seed_query}))
    except QueryError as e:
        _bad(f"Invalid seed query: {e}")
    return [i for i in ids if i in hits]


def _sha_ids(ids) -> str:
    return hashlib.sha256(",".join(str(i) for i in sorted(ids)).encode()).hexdigest()


@router.get("/cases/{c}/tar/scopes")
def scopes(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        return {"saved_searches": [{"id": r[0], "name": r[1]} for r in con.execute("SELECT id, name FROM saved_searches ORDER BY name")],
                "tags": [{"id": r[0], "name": r[1], "items": r[2]} for r in con.execute(
                    "SELECT t.id, t.name, COUNT(it.item_id) FROM tags t LEFT JOIN item_tags it ON it.tag_id=t.id "
                    "GROUP BY t.id ORDER BY t.name")],
                "evidence": [{"id": r[0], "label": r[1], "items": r[2]} for r in con.execute(
                    "SELECT id, label, item_count FROM evidence ORDER BY id")],
                "fields": [{"key": f["key"], "label": f["label"], "choices": f["choices"]} for f in rv.load_fields(con)
                           if f["kind"] in ("single", "multi") and f["active"]]}


@router.get("/cases/{c}/tar/projects")
def list_projects(c: str, request: Request):
    st = state_of(request)
    rv._fields_ready(st, c)
    with st.ro(c) as case:
        return [_project_out(case.db, r, case.path) for r in case.db.execute("SELECT * FROM tar_projects ORDER BY id")]


@router.post("/cases/{c}/tar/projects")
def create_project(c: str, request: Request, body: dict = Body(...)):
    b = rv._dict(body)
    st = state_of(request)
    rv._fields_ready(st, c)
    actor = actor_of(request)
    with st.rw(c) as case:
        con = case.db
        rv._begin(case)
        rv.ensure_fields(case)
        key = b.get("field_key") or "relevance"
        f = next((x for x in rv.load_fields(con) if x["key"] == key), None)
        if not f:
            _bad(f"Unknown coding field: {key}")
        if f["kind"] not in ("single", "multi") or not f["active"]:
            _bad("A TAR project needs an active single- or multiple-choice coding field")
        pos = b.get("positive") or (f["choices"][0] if f["choices"] else None)
        if pos not in f["choices"]:
            _bad(f"positive must be one of {', '.join(f['choices'])}")
        others = [x for x in f["choices"] if x != pos]
        neg = b.get("negative") or next((x for x in others if "not" in x.lower()), others[0] if others else None)
        if neg not in others:
            _bad("negative must be another choice of the field")
        negs = b.get("negatives") or [neg]
        if not isinstance(negs, list) or any(x not in others for x in negs):
            _bad("negatives must be other choices of the field")
        negs = [x for x in f["choices"] if x in set(negs) | {neg}]
        ids, stored, _ = _resolve_scope(con, b.get("scope") or {"type": "all"})
        if not ids:
            _bad("The scope contains no reviewable documents")
        seed_query = (str(b.get("seed_query") or "").strip()[:2000] or None)
        hits = set(_seed_hits(con, ids, seed_query))
        s = _settings(b.get("settings"))
        name = str(b.get("name") or "").strip()[:160] or f"TAR \u00b7 {stored['description']}"[:160]
        ssha = _sha_ids(ids)
        pid = con.execute(
            "INSERT INTO tar_projects(name, scope, scope_count, scope_sha256, field_id, field_key, positive, negative, "
            "negatives, seed_query, settings, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, json.dumps(stored, ensure_ascii=False), len(ids), ssha, f["id"], f["key"], pos, neg, json.dumps(negs),
             seed_query, json.dumps(s), time.time(), actor)).lastrowid
        con.executemany("INSERT INTO tar_scope(project_id, item_id, seed_hit) VALUES (?,?,?)",
                        [(pid, i, 1 if i in hits else 0) for i in ids])
        detail = {"name": name, "scope": stored, "scope_count": len(ids), "scope_sha256": ssha, "field": f["key"],
                  "positive": pos, "negative": neg, "negatives": negs, "seed_query": seed_query, "seed_hits": len(hits),
                  "settings": s, "tool_version": TOOL_VERSION, "algorithm": tm.ALGORITHM, "note": LABEL}
        _event(con, pid, actor, "create", detail)
        case.audit("tar.project.create", actor, f"tar:{pid}", detail)
        return _project_out(con, _proj(con, pid), case.path)


@router.get("/cases/{c}/tar/projects/{pid}")
def get_project(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        return _project_out(case.db, _proj(case.db, pid), case.path)


@router.put("/cases/{c}/tar/projects/{pid}")
def update_project(c: str, pid: int, request: Request, body: dict = Body(...)):
    b = rv._dict(body)
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        rv._begin(case)
        r = _proj(con, pid)
        detail = {}
        if "name" in b:
            name = str(b.get("name") or "").strip()[:160]
            if not name:
                _bad("name must not be empty")
            con.execute("UPDATE tar_projects SET name=? WHERE id=?", (name, pid))
            detail["name"] = {"old": r["name"], "new": name}
        if "settings" in b:
            old = _sett(r)
            new = _settings(b["settings"], old)
            con.execute("UPDATE tar_projects SET settings=? WHERE id=?", (json.dumps(new), pid))
            detail["settings"] = {"old": old, "new": new}
        if detail:
            _event(con, pid, actor, "update", detail)
            case.audit("tar.project.update", actor, f"tar:{pid}", detail)
        return _project_out(con, _proj(con, pid), case.path)


@router.post("/cases/{c}/tar/projects/{pid}/scope/refresh")
def refresh_scope(c: str, pid: int, request: Request):
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        rv._begin(case)
        r = _proj(con, pid)
        sc = jloads(r["scope"], {}) or {}
        ids, stored, _ = _resolve_scope(con, {k: v for k, v in sc.items() if k not in ("description", "query")})
        old = set(scope_ids(con, pid))
        new = set(ids)
        add, rem = sorted(new - old), sorted(old - new)
        hits = set(_seed_hits(con, add, r["seed_query"]))
        con.executemany("INSERT INTO tar_scope(project_id, item_id, seed_hit) VALUES (?,?,?)",
                        [(pid, i, 1 if i in hits else 0) for i in add])
        for part in chunks(rem):
            con.execute(f"DELETE FROM tar_scope WHERE project_id=? AND item_id IN ({qmarks(len(part))})", (pid, *part))
        ssha = _sha_ids(new)
        con.execute("UPDATE tar_projects SET scope_count=?, scope_sha256=? WHERE id=?", (len(new), ssha, pid))
        detail = {"added": len(add), "removed": len(rem), "scope_count": len(new), "old_scope_sha256": r["scope_sha256"],
                  "scope_sha256": ssha, "added_ids": add[:500], "removed_ids": rem[:500]}
        _event(con, pid, actor, "scope_refresh", detail)
        case.audit("tar.scope.refresh", actor, f"tar:{pid}", detail)
        return _project_out(con, _proj(con, pid), case.path)


# ================================================================================================ training
class NotReady(Exception):
    pass


def _params(proj, s: dict) -> dict:
    return {"algorithm": tm.ALGORITHM, "feature_version": tm.FEATURE_VERSION, "tokenizer": tm.TOKENIZER_VERSION,
            "C": s["C"], "seed": s["seed"], "class_weight": "balanced", "max_features": tm.MAX_FEATURES,
            "word_limit": tm.WORD_LIMIT, "group_weight": tm.GROUP_WEIGHT, "positive": proj["positive"],
            "negatives": sorted(_negset(proj)), "numpy": np.__version__}


def fit_scope(con, path: str, proj, lab: dict[int, int], s: dict, corpus=None) -> dict:
    """Train on `lab` and score the scope (in memory). Deterministic for the same labels and documents."""
    t0 = time.perf_counter()
    corpus = corpus or tm.get_corpus(con, path)
    t1 = time.perf_counter()
    sids = scope_ids(con, proj["id"])
    ks = corpus.ks(sids)
    ids = corpus.ids[ks]
    lab = {i: v for i, v in lab.items() if i in corpus.pos}
    tids = sorted(lab)
    tks = np.array([corpus.pos[i] for i in tids], dtype=np.int64)
    y = np.array([lab[i] for i in tids], dtype=float)
    cols, w, b = tm.train_model(corpus, tks, y, s["C"])
    t2 = time.perf_counter()
    X = tm.scope_matrix(corpus, path, f"{proj['id']}:{proj['scope_sha256']}", ks)
    wf = tm.full_weights(corpus.n_features, cols, w)
    z = tm.score(X, wf, b)
    order = tm.rank_order(z, ids)
    t3 = time.perf_counter()
    return {"corpus": corpus, "ids": ids, "z": z, "order": order, "cols": cols, "w": w, "b": b, "labels": lab,
            "timing": {"features_s": round(t1 - t0, 3), "fit_s": round(t2 - t1, 3), "score_rank_s": round(t3 - t2, 3),
                       "retrain_s": round(t3 - t1, 3)}}


def train(case: Case, pid: int, actor: str | None, trigger: str = "manual", force: bool = False, progress=None) -> dict:
    con = case.db
    t0 = time.time()
    proj = _proj(con, pid)
    s = _sett(proj)
    hist_id = con.execute("SELECT COALESCE(MAX(id), 0) FROM review_coding_history").fetchone()[0]
    if progress:
        progress("features", 0, 3)
    corpus = tm.get_corpus(con, case.path)
    lab = {i: v for i, v in labels(con, proj).items() if i in corpus.pos}
    npos = sum(lab.values())
    nneg = len(lab) - npos
    if npos < s["min_each"] or nneg < s["min_each"]:
        raise NotReady(f"Needs at least {s['min_each']} relevant and {s['min_each']} not relevant decision(s) "
                       f"(now {npos} / {nneg})")
    lh = tm.labels_sha(lab)
    params = _params(proj, s)
    cur = _model_row(con, proj)
    if (cur is not None and not force and cur["labels_sha256"] == lh and cur["corpus_sig"] == corpus.sig
            and jloads(cur["params"], {}) == json.loads(json.dumps(params))):
        return {"unchanged": True, "model": _model_out(cur, True)}
    if progress:
        progress("train", 1, 3)
    r = fit_scope(con, case.path, proj, lab, s, corpus)
    ids, z, order = r["ids"], r["z"], r["order"]
    scores = np.round(1.0 / (1.0 + np.exp(-np.clip(z, -35, 35))) * 100.0, 4)
    coded = coded_ids(con, proj)
    ranked_all = ids[order]
    rsha = tm.ranking_sha(ranked_all)
    rank, n = {}, 0
    for iid in ranked_all.tolist():
        if iid not in coded:
            n += 1
            rank[iid] = n
    blob = tm.pack_model(corpus, r["cols"], r["w"], r["b"])
    msha = hashlib.sha256(blob).hexdigest()
    metrics = {"seconds": None, "retrain_seconds": r["timing"]["retrain_s"], "timing": r["timing"],
               "corpus_build_seconds": corpus.build_seconds, "corpus_documents": len(corpus.ids),
               "corpus_features": corpus.n_features, "uncoded": n, "top_features": tm.top_features(corpus, r["cols"], r["w"]),
               "train_auc": pr.auc(z[np.searchsorted(ids, np.array(sorted(lab), dtype=np.int64))],
                                   [lab[i] for i in sorted(lab)])}
    if progress:
        progress("score", 2, 3)
    rv._begin(case)
    if _proj(con, pid)["model_id"] != proj["model_id"]:
        con.rollback()
        raise NotReady("Another training run finished first; try again")
    version = con.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM tar_models WHERE project_id=?", (pid,)).fetchone()[0]
    metrics["seconds"] = round(time.time() - t0, 2)
    mid = con.execute(
        "INSERT INTO tar_models(project_id, version, trained_at, trained_by, trigger, positives, negatives, documents, "
        "features, labels_sha256, corpus_sig, vectors_sha256, history_id, params, metrics, labels, model, model_sha256, "
        "ranking_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, version, time.time(), actor, trigger, npos, nneg, len(ids), len(r["cols"]), lh, corpus.sig,
         corpus.vectors_sha256, hist_id, json.dumps(params), json.dumps(metrics), tm.pack_labels(lab), blob, msha,
         rsha)).lastrowid
    con.execute("DELETE FROM tar_scores WHERE project_id=?", (pid,))
    con.executemany("INSERT INTO tar_scores(project_id, item_id, model_id, score, rank) VALUES (?,?,?,?,?)",
                    zip([pid] * len(ids), ids.tolist(), [mid] * len(ids), scores.tolist(),
                        [rank.get(i) for i in ids.tolist()]))
    con.execute("UPDATE tar_projects SET model_id=? WHERE id=?", (mid, pid))
    case.audit("tar.train", actor, f"tar:{pid}", {
        "version": version, "model_id": mid, "trigger": trigger, "positives": npos, "negatives": nneg,
        "documents": len(ids), "labels_sha256": lh, "model_sha256": msha, "ranking_sha256": rsha,
        "vectors_sha256": corpus.vectors_sha256, "params": params, "note": LABEL})
    con.commit()
    return {"unchanged": False, "model": _model_out(con.execute("SELECT * FROM tar_models WHERE id=?", (mid,)).fetchone(), True)}


def run_train_job(path: str, job_id: int, pid: int, actor, trigger: str, force: bool):
    case = Case(path)
    try:
        case.job_update(job_id, status="running", phase="features", started_at=time.time(), message="Building features")

        def progress(phase, done, total):
            case.job_update(job_id, phase=phase, done=done, total=total,
                            message={"features": "Building features", "train": "Training model",
                                     "score": "Ranking documents"}.get(phase, phase))
        res = train(case, pid, actor, trigger, force, progress)
        m = res["model"]
        case.job_update(job_id, status="done", phase="done", done=3, total=3, finished_at=time.time(), result=res,
                        message=("Model unchanged (no new decisions)" if res["unchanged"] else
                                 f"TAR model v{m['version']}: {m['positives']} relevant / {m['negatives']} not relevant"))
    except BaseException as exc:  # noqa: BLE001
        try:
            if case.db.in_transaction:
                case.db.rollback()
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc) if isinstance(exc, NotReady) else f"{type(exc).__name__}: {exc}"
            case.job_update(job_id, status="failed", message=str(detail)[:2000], finished_at=time.time())
        except Exception:  # noqa: BLE001
            pass
    finally:
        case.close()
        with _RUN_LOCK:
            _RUNNING.discard((path, pid))


def start_training(st, path: str, pid: int, actor, trigger: str, force: bool = False) -> int | None:
    with _RUN_LOCK:
        if (path, pid) in _RUNNING:
            return None
        _RUNNING.add((path, pid))
    try:
        with st.rw(path=path) as case:
            job_id = case.job_create("tar", {"project_id": pid, "trigger": trigger})
    except BaseException:
        with _RUN_LOCK:
            _RUNNING.discard((path, pid))
        raise
    st.start_job_thread(path, job_id, run_train_job, path, job_id, pid, actor, trigger, force)
    return job_id


def _due(con, proj) -> bool:
    s = _sett(proj)
    if not s["auto_retrain"] or proj["status"] != "active":
        return False
    model = _model_row(con, proj)
    if model is None:
        lab = labels(con, proj)
        npos = sum(lab.values())
        return npos >= s["min_each"] and len(lab) - npos >= s["min_each"]
    return _since_train(con, proj, model) >= s["retrain_every"]


@router.post("/cases/{c}/tar/projects/{pid}/train")
def train_api(c: str, pid: int, request: Request, body: dict = Body(default={})):
    b = rv._dict(body)
    st = state_of(request)
    path = st.case_path(c)
    with st.ro(c) as case:
        _proj(case.db, pid)
    if b.get("wait"):
        with _RUN_LOCK:
            if (path, pid) in _RUNNING:
                _bad("Training is already running for this project", 409)
            _RUNNING.add((path, pid))
        try:
            case = Case(path)
            try:
                return train(case, pid, actor_of(request), "manual", bool(b.get("force")))
            except NotReady as e:
                _bad(str(e), 409)
            finally:
                if case.db.in_transaction:
                    case.db.rollback()
                case.close()
        finally:
            with _RUN_LOCK:
                _RUNNING.discard((path, pid))
    job = start_training(st, path, pid, actor_of(request), "manual", bool(b.get("force")))
    if job is None:
        _bad("Training is already running for this project", 409)
    return {"job_id": job}


# ================================================================================================ queue
def _open_sample_ids(con, proj) -> dict[int, int]:
    """{item_id: test_id} for elusion-sample documents not yet coded."""
    coded = coded_ids(con, proj)
    out = {}
    for tid, iid in con.execute("SELECT ei.test_id, ei.item_id FROM tar_elusion_items ei JOIN tar_elusion e ON e.id=ei.test_id "
                                "WHERE e.project_id=?", (proj["id"],)):
        if iid not in coded:
            out[iid] = tid
    return out


def _slot(con, pid: int) -> int:
    return con.execute(f"SELECT COUNT(*) FROM tar_decisions WHERE project_id=? AND reason IN ({qmarks(len(QUEUE_REASONS))})",
                       (pid, *QUEUE_REASONS)).fetchone()[0]


def _uncoded(con, proj, exclude: set) -> list[int]:
    return [r[0] for r in con.execute(
        "SELECT s.item_id FROM tar_scope s WHERE s.project_id=? AND NOT EXISTS (SELECT 1 FROM review_coding rc "
        "WHERE rc.item_id=s.item_id AND rc.field_id=?) ORDER BY s.item_id", (proj["id"], proj["field_id"]))
        if r[0] not in exclude]


def _seeded(ids: list[int], key: str) -> list[int]:
    return sorted(ids, key=lambda i: hashlib.sha256(f"{key}:{i}".encode()).digest())


def queue_items(con, proj, limit: int) -> tuple[list[dict], dict]:
    """Next documents: [{item_id, reason, rank, score, slot}]. Deterministic for the same coding history."""
    s = _sett(proj)
    pid = proj["id"]
    excl = set(_open_sample_ids(con, proj))
    n = _slot(con, pid)
    pool = _uncoded(con, proj, excl)
    info = {"slot": n, "remaining": len(pool), "held_for_elusion": len(excl)}
    if not pool:
        return [], info
    out: list[dict] = []
    taken: set[int] = set()
    if not proj["model_id"]:
        seeds = {r[0] for r in con.execute("SELECT item_id FROM tar_scope WHERE project_id=? AND seed_hit=1", (pid,))}
        first = _seeded([i for i in pool if i in seeds], f"tar:{pid}:{s['seed']}:seed")
        rest = _seeded([i for i in pool if i not in seeds], f"tar:{pid}:{s['seed']}:init")
        for i in (first + rest)[:limit]:
            out.append({"item_id": i, "reason": "seed_search" if i in seeds else "random_initial", "rank": None,
                        "score": None, "slot": n + len(out)})
        return out, info
    poolset = set(pool)
    every = s["calibration_every"]
    top_iter = iter([])

    def tops():
        off = 0
        while True:
            rows = con.execute("SELECT item_id, score, rank FROM tar_scores WHERE project_id=? AND rank IS NOT NULL "
                               "ORDER BY rank LIMIT 500 OFFSET ?", (pid, off)).fetchall()
            if not rows:
                break
            for r in rows:
                if r[0] in poolset:
                    yield r[0], r[1], r[2]
            off += 500
        scored = {r[0] for r in con.execute("SELECT item_id FROM tar_scores WHERE project_id=? AND rank IS NOT NULL", (pid,))}
        for i in pool:                       # documents uncoded but not ranked (coded at training, then cleared)
            if i not in scored:
                yield i, None, None
    top_iter = tops()
    sc = {}
    while len(out) < min(limit, len(pool)):
        slot = n + len(out)
        if every and slot % every == every - 1:
            rng = random.Random(f"tar:{pid}:{s['seed']}:cal:{slot}")
            k = rng.randrange(len(pool))
            for d in range(len(pool)):
                cand = pool[(k + d) % len(pool)]
                if cand not in taken:
                    break
            if cand not in taken:
                if cand not in sc:
                    r = con.execute("SELECT score, rank FROM tar_scores WHERE project_id=? AND item_id=?", (pid, cand)).fetchone()
                    sc[cand] = (r[0], r[1]) if r else (None, None)
                out.append({"item_id": cand, "reason": "calibration_random", "rank": sc[cand][1], "score": sc[cand][0],
                            "slot": slot})
                taken.add(cand)
                continue
        nxt = None
        for i, scv, rk in top_iter:
            if i not in taken:
                nxt = (i, scv, rk)
                break
        if nxt is None:
            break
        out.append({"item_id": nxt[0], "reason": "top_ranked", "rank": nxt[2], "score": nxt[1], "slot": slot})
        taken.add(nxt[0])
    return out, info


@router.get("/cases/{c}/tar/projects/{pid}/queue")
def queue(c: str, pid: int, request: Request, limit: int = 10):
    limit = max(1, min(200, int(limit)))
    with state_of(request).ro(c) as case:
        con = case.db
        proj = _proj(con, pid)
        q, info = queue_items(con, proj, limit)
        items = rv.with_coding(con, [x["item_id"] for x in q])
        by = {x["item_id"]: x for x in q}
        for it in items:
            x = by[it["id"]]
            it["tar"] = {"reason": x["reason"], "reason_label": REASON_LABEL[x["reason"]], "rank": x["rank"],
                         "score": x["score"], "slot": x["slot"]}
        model = _model_row(con, proj)
        return {"project": _project_out(con, proj, case.path), "items": items, **info,
                "model_version": model["version"] if model else None, "label": LABEL}


# ================================================================================================ coding
@router.post("/cases/{c}/tar/projects/{pid}/code")
def code(c: str, pid: int, request: Request, body: dict = Body(...)):
    b = rv._dict(body)
    try:
        iid = int(b.get("item_id"))
    except (TypeError, ValueError):
        _bad("item_id is required")
    decision = b.get("decision")
    if decision not in DECISIONS:
        _bad("decision must be relevant or not_relevant")
    note = (str(b.get("note") or "").strip()[:2000] or None)
    actor = actor_of(request)
    st = state_of(request)
    path = st.case_path(c)
    with st.rw(c) as case:
        con = case.db
        rv._begin(case)
        proj = _proj(con, pid)
        if not con.execute("SELECT 1 FROM tar_scope WHERE project_id=? AND item_id=?", (pid, iid)).fetchone():
            _bad("The document is not in this project's scope", 404)
        samples = _open_sample_ids(con, proj)
        already = con.execute("SELECT value FROM review_coding WHERE item_id=? AND field_id=?",
                              (iid, proj["field_id"])).fetchone()
        model = _model_row(con, proj)
        n = _slot(con, pid)
        rank = score = None
        elusion_id = None
        if iid in samples:
            reason, elusion_id = "elusion_sample", samples[iid]
        elif already is not None:
            reason = "recode"
        else:
            if proj["status"] != "active":
                _bad("The project is stopped: resume it to continue the review (elusion samples can still be coded)", 409)
            q, _ = queue_items(con, proj, 25)
            hit = next((x for x in q if x["item_id"] == iid), None)
            reason = hit["reason"] if hit else "examiner_selected"
            if hit:
                rank, score = hit["rank"], hit["score"]
        if reason != "elusion_sample" and rank is None and model is not None:
            r = con.execute("SELECT score, rank FROM tar_scores WHERE project_id=? AND item_id=?", (pid, iid)).fetchone()
            if r:
                score, rank = r[0], r[1]
        choice = proj["positive"] if decision == "relevant" else proj["negative"]
        res = rv.apply_coding(case, [iid], {proj["field_key"]: choice}, actor)
        did = con.execute(
            "INSERT INTO tar_decisions(project_id, item_id, decision, choice, reason, slot, model_version, rank, score, "
            "elusion_id, coder, at, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, iid, decision, choice, reason, n, model["version"] if model else None,
             None if reason == "elusion_sample" else rank, None if reason == "elusion_sample" else score,
             elusion_id, actor, time.time(), note)).lastrowid
        case.audit("tar.code", actor, f"tar:{pid}", {"decision_id": did, "item_id": iid, "decision": decision,
                                                     "choice": choice, "reason": reason, "slot": n,
                                                     "model_version": model["version"] if model else None,
                                                     "elusion_id": elusion_id, "note": note})
        due = _due(con, proj)
        out = {"decision_id": did, "reason": reason, "coding": res}
    out["retrain_job"] = start_training(st, path, pid, actor, "auto") if due else None
    try:    # keep prioritised-review projects on the same field in step (derived data only)
        pr.after_coding(st, c, actor)
    except Exception:  # noqa: BLE001
        pass
    return out


# ================================================================================================ explanations
@router.get("/cases/{c}/tar/projects/{pid}/items/{iid}/why")
def why(c: str, pid: int, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        proj = _proj(con, pid)
        model = _model_row(con, proj)
        if model is None:
            return {"model_version": None, "note": "No model yet: documents are shown by seed search / random order.",
                    "label": LABEL}
        corpus = tm.get_corpus(con, case.path)
        if iid not in corpus.pos:
            _bad("The document has no feature vector (not a reviewable document)", 404)
        d = tm.unpack_model(model["model"])
        cols = np.array([corpus.index.get(f, -1) for f in d["features"]], dtype=np.int64)
        ok = cols >= 0
        wf = tm.full_weights(corpus.n_features, cols[ok], d["coef"][ok])
        ex = tm.explain(corpus, corpus.pos[iid], wf, float(d["intercept"]))
        r = con.execute("SELECT score, rank FROM tar_scores WHERE project_id=? AND item_id=?", (pid, iid)).fetchone()
        stale = corpus.sig != model["corpus_sig"]
        return {"item_id": iid, "model_version": model["version"], "score": r[0] if r else None,
                "rank": r[1] if r else None, **ex, "stale_features": stale,
                "note": ("Contribution of each feature = tf-idf value x model weight (log-odds); positive pushes the "
                         "document up the ranking. " + LABEL), "label": LABEL}


# ================================================================================================ gain / log
def _sample_items(con, pid: int) -> set[int]:
    return {r[0] for r in con.execute("SELECT ei.item_id FROM tar_elusion_items ei JOIN tar_elusion e ON e.id=ei.test_id "
                                      "WHERE e.project_id=?", (pid,))}


def review_sequence(con, proj) -> list[dict]:
    """Scope documents in the order they were first coded (Relevant / Not relevant), excluding elusion samples;
    label = the CURRENT decision. Source: review_coding_history (every route that codes the field)."""
    lab = labels(con, proj)
    samp = _sample_items(con, proj["id"])
    first_reason = {}
    for iid, reason in con.execute("SELECT item_id, reason FROM tar_decisions WHERE project_id=? ORDER BY id", (proj["id"],)):
        first_reason.setdefault(iid, reason)
    seen = set()
    out = []
    for hid, iid, new, actor, at in con.execute(
            "SELECT h.id, h.item_id, h.new_value, h.actor, h.at FROM review_coding_history h JOIN tar_scope s ON "
            "s.item_id=h.item_id AND s.project_id=? WHERE h.field_id=? ORDER BY h.id", (proj["id"], proj["field_id"])):
        if iid in seen or iid in samp or new is None or _label_of(proj, new) is None or iid not in lab:
            continue
        seen.add(iid)
        out.append({"item_id": iid, "label": lab[iid], "reason": first_reason.get(iid, "outside_tar"), "actor": actor,
                    "at": at, "history_id": hid})
    return out


def gain_curve(con, proj) -> dict:
    seq = review_sequence(con, proj)
    cum, r = [], 0
    for x in seq:
        r += x["label"]
        cum.append(r)
    pts = [{"reviewed": i + 1, "relevant": cum[i]} for i in range(len(cum))]
    cal = [x for x in seq if x["reason"] == "calibration_random"]
    k = sum(x["label"] for x in cal)
    prev = (k / len(cal)) if cal else None
    lo, hi = tm.clopper_pearson(k, len(cal), 0.95) if cal else (None, None)
    est_total = None           # estimated relevant in the scope (found at draw + estimated eluded), latest complete test
    for t in con.execute("SELECT * FROM tar_elusion WHERE project_id=? ORDER BY id DESC", (proj["id"],)):
        e = _elusion_out(con, proj, t)
        if e["complete"] and e["estimate"]:
            est_total = round(t["found"] + e["estimate"]["eluded"], 1)
            break
    return {"points": tm.downsample([{"reviewed": 0, "relevant": 0}] + pts), "reviewed": len(seq), "relevant": r,
            "estimated_total_relevant": est_total,
            "scope": proj["scope_count"], "curve": cum,
            "calibration": {"sampled": len(cal), "relevant": k, "rate": None if prev is None else round(prev, 4),
                            "low": None if lo is None else round(lo, 4), "high": None if hi is None else round(hi, 4),
                            "note": ("Random calibration documents drawn from the uncoded documents at different times; "
                                     "an indication of prevalence only, not a recall estimate.")},
            "baseline_note": ("Dashed line: expected yield of reviewing in random order, from the latest elusion "
                              "test's estimate of the relevant documents in the scope." if est_total is not None else
                              "The random-order baseline is drawn once an elusion test has been coded.")}


@router.get("/cases/{c}/tar/projects/{pid}/gain")
def gain(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        g = gain_curve(case.db, _proj(case.db, pid))
        g.pop("curve", None)
        return g


@router.get("/cases/{c}/tar/projects/{pid}/decisions")
def decisions(c: str, pid: int, request: Request, offset: int = 0, limit: int = 100):
    limit = max(1, min(1000, int(limit)))
    with state_of(request).ro(c) as case:
        con = case.db
        _proj(con, pid)
        total = con.execute("SELECT COUNT(*) FROM tar_decisions WHERE project_id=?", (pid,)).fetchone()[0]
        rows = con.execute("SELECT d.*, i.name, i.vpath FROM tar_decisions d LEFT JOIN items i ON i.id=d.item_id "
                           "WHERE d.project_id=? ORDER BY d.id DESC LIMIT ? OFFSET ?", (pid, limit, max(0, int(offset)))).fetchall()
        return {"total": total, "items": [{"id": r["id"], "item_id": r["item_id"], "name": r["name"], "vpath": r["vpath"],
                                           "decision": r["decision"], "choice": r["choice"], "reason": r["reason"],
                                           "reason_label": REASON_LABEL.get(r["reason"], r["reason"]), "slot": r["slot"],
                                           "model_version": r["model_version"], "rank": r["rank"], "score": r["score"],
                                           "elusion_id": r["elusion_id"], "coder": r["coder"], "at": iso(r["at"]),
                                           "note": r["note"]} for r in rows]}


@router.get("/cases/{c}/tar/projects/{pid}/models")
def models(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        _proj(case.db, pid)
        return [_model_out(r, True) for r in case.db.execute(
            "SELECT * FROM tar_models WHERE project_id=? ORDER BY version DESC", (pid,))]


# ================================================================================================ elusion
def _elusion_out(con, proj, r, with_ids: bool = False) -> dict:
    ids = [x[0] for x in con.execute("SELECT item_id FROM tar_elusion_items WHERE test_id=? ORDER BY position", (r["id"],))]
    lab = labels(con, proj)
    coded = coded_ids(con, proj)
    done = [i for i in ids if i in coded]
    judged = [i for i in done if i in lab]
    k = sum(lab[i] for i in judged)
    n = len(judged)
    est = tm.elusion_estimate(k, n, r["population"], r["found"], r["confidence"]) if n else None
    sset = set(ids)
    after = [x[0] for x in con.execute(
        "SELECT DISTINCT h.item_id FROM review_coding_history h JOIN tar_scope s ON s.item_id=h.item_id AND s.project_id=? "
        "WHERE h.field_id=? AND h.id>?", (proj["id"], proj["field_id"], r["history_id"] or 0))]
    later = [i for i in after if i not in sset]
    m = con.execute("SELECT version FROM tar_models WHERE id=?", (r["model_id"],)).fetchone() if r["model_id"] else None
    out = {"id": r["id"], "model_version": m[0] if m else None, "min_rank": r["min_rank"], "population": r["population"],
           "excluded": r["excluded"], "found": r["found"], "reviewed_at_draw": r["reviewed"], "sample_size": r["sample_size"],
           "seed": r["seed"], "confidence": r["confidence"], "created_at": iso(r["created_at"]), "created_by": r["created_by"],
           "coded": len(done), "judged": n, "coded_other": len(done) - n, "relevant": k, "complete": len(done) >= len(ids),
           "stale": len(later), "estimate": est,
           "coders": dict(Counter(x[0] or "" for x in con.execute(
               "SELECT coder FROM tar_decisions WHERE project_id=? AND elusion_id=?", (proj["id"], r["id"])))),
           "note": ("Recall = relevant found before the sample was drawn / (that + estimated relevant left among the "
                    f"{r['population']} uncoded documents eligible for the sample). Interval: exact Clopper-Pearson "
                    f"{r['confidence']:.0%}. An estimate for the examiner, not a determination."
                    + (f" The {r['excluded']} uncoded documents ranked above {r['min_rank']} were not sampled; the "
                       "estimate assumes they will be reviewed." if r["min_rank"] else ""))}
    if later:
        out["stale_note"] = (f"{len(later)} other scope document(s) were coded after this sample was drawn: the counts "
                             "used here are those at draw time. Draw a new sample for a final estimate.")
    if with_ids:
        out["item_ids"] = ids
    return out


@router.post("/cases/{c}/tar/projects/{pid}/elusion")
def create_elusion(c: str, pid: int, request: Request, body: dict = Body(default={})):
    b = rv._dict(body)
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        rv._begin(case)
        proj = _proj(con, pid)
        s = _sett(proj)
        try:
            seed = int(b.get("seed", s["seed"]))
            conf = float(b.get("confidence", s["confidence"]))
            min_rank = int(b["min_rank"]) if b.get("min_rank") not in (None, "", 0) else None
        except (TypeError, ValueError):
            _bad("seed, confidence and min_rank must be numbers")
        if not 0.5 <= conf <= 0.999:
            _bad("confidence must be between 0.5 and 0.999")
        if _open_sample_ids(con, proj):
            _bad("An elusion sample is still being coded: finish it first", 409)
        pool = _uncoded(con, proj, set())
        excluded = 0
        if min_rank:
            if not proj["model_id"]:
                _bad("min_rank needs a trained model", 409)
            ranked = [r[0] for r in con.execute("SELECT item_id FROM tar_scores WHERE project_id=? AND rank IS NOT NULL "
                                                "ORDER BY rank", (pid,))]
            ps = set(pool)
            cur = [i for i in ranked if i in ps]
            top = set(cur[:min_rank])
            excluded = len(top)
            pool = [i for i in pool if i not in top]
        if not pool:
            _bad("No uncoded documents are eligible for the sample")
        lab = labels(con, proj)
        found = sum(lab.values())
        plan = tm.suggested_sample_size(len(pool), found, s["target_recall"], conf)
        try:
            n = int(b.get("sample_size") or plan["n"])
        except (TypeError, ValueError):
            _bad("sample_size must be a number")
        if not 1 <= n <= 20_000:
            _bad("sample_size must be between 1 and 20000")
        n = min(n, len(pool))
        rng = random.Random(seed)
        sample = rng.sample(pool, n)
        hist_id = con.execute("SELECT COALESCE(MAX(id), 0) FROM review_coding_history").fetchone()[0]
        tid = con.execute(
            "INSERT INTO tar_elusion(project_id, model_id, min_rank, population, excluded, found, reviewed, history_id, "
            "sample_size, seed, confidence, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, proj["model_id"], min_rank, len(pool), excluded, found, len(coded_ids(con, proj)), hist_id, n, seed,
             conf, time.time(), actor)).lastrowid
        con.executemany("INSERT INTO tar_elusion_items(test_id, item_id, position) VALUES (?,?,?)",
                        [(tid, i, p) for p, i in enumerate(sample)])
        detail = {"test_id": tid, "population": len(pool), "excluded": excluded, "min_rank": min_rank, "found": found,
                  "sample_size": n, "seed": seed, "confidence": conf, "sampling": "random.Random(seed).sample(uncoded "
                  "ids ascending, n)", "suggested": plan, "sample_sha256": _sha_ids(sample)}
        _event(con, pid, actor, "elusion_create", detail)
        case.audit("tar.elusion.create", actor, f"tar:{pid}", detail)
        out = _elusion_out(con, proj, con.execute("SELECT * FROM tar_elusion WHERE id=?", (tid,)).fetchone())
        out["suggested"] = plan
        return out


@router.get("/cases/{c}/tar/projects/{pid}/elusion")
def list_elusion(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        proj = _proj(con, pid)
        s = _sett(proj)
        pool = _uncoded(con, proj, set(_open_sample_ids(con, proj)))
        found = sum(labels(con, proj).values())
        return {"tests": [_elusion_out(con, proj, r) for r in con.execute(
            "SELECT * FROM tar_elusion WHERE project_id=? ORDER BY id DESC", (pid,))],
                "suggested": tm.suggested_sample_size(len(pool), found, s["target_recall"], s["confidence"]),
                "uncoded": len(pool), "found": found}


@router.get("/cases/{c}/tar/projects/{pid}/elusion/{tid}/next")
def elusion_next(c: str, pid: int, tid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        proj = _proj(con, pid)
        r = con.execute("SELECT * FROM tar_elusion WHERE id=? AND project_id=?", (tid, pid)).fetchone()
        if not r:
            _bad("Elusion test not found", 404)
        coded = coded_ids(con, proj)
        ids = [x[0] for x in con.execute("SELECT item_id FROM tar_elusion_items WHERE test_id=? ORDER BY position", (tid,))]
        left = [i for i in ids if i not in coded]
        items = rv.with_coding(con, left[:1])
        for it in items:
            it["tar"] = {"reason": "elusion_sample", "reason_label": REASON_LABEL["elusion_sample"], "rank": None,
                         "score": None, "slot": None}
        return {"test": _elusion_out(con, proj, r), "items": items, "remaining": len(left),
                "note": "Code the sample without looking at scores or ranks (they are hidden here)."}


# ================================================================================================ stopping
def stopping(con, proj) -> dict:
    s = _sett(proj)
    g = gain_curve(con, proj)
    kn = tm.knee(g["curve"], s["knee_min_reviewed"])
    flags = [x["label"] for x in review_sequence(con, proj) if x["reason"] == "top_ranked"]
    yl = tm.recent_yield(flags, s["yield_window"], s["yield_max_rate"])
    tests = [_elusion_out(con, proj, r) for r in con.execute(
        "SELECT * FROM tar_elusion WHERE project_id=? ORDER BY id DESC", (proj["id"],))]
    latest = next((t for t in tests if t["complete"] and t["estimate"]), None)
    el = {"met": False, "target_recall": s["target_recall"], "confidence": s["confidence"]}
    if latest is None:
        el["reason"] = "no completed elusion test"
    else:
        est = latest["estimate"]
        el.update(test_id=latest["id"], recall=est["recall"], recall_low=est["recall_low"],
                  recall_high=est["recall_high"], eluded=est["eluded"], eluded_high=est["eluded_high"],
                  sample=latest["judged"], relevant_in_sample=latest["relevant"], population=latest["population"],
                  stale=latest["stale"])
        if latest["stale"]:
            el["reason"] = "the latest completed elusion test is out of date (documents were coded after it was drawn)"
        elif est["recall_low"] is None:
            el["reason"] = "no relevant document found: recall cannot be estimated"
        else:
            el["met"] = est["recall_low"] >= s["target_recall"]
            if not el["met"]:
                el["reason"] = (f"lower {s['confidence']:.0%} bound of recall {est['recall_low']:.1%} is below the "
                                f"target {s['target_recall']:.0%}")
    uncoded = proj["scope_count"] - len(coded_ids(con, proj))
    if uncoded == 0:
        rec, text = "complete", "Every document in the scope has been coded; no estimate is needed."
    elif el["met"] and (kn["met"] or yl["met"]):
        rec = "stop_supported"
        text = (f"The statistics support stopping: the elusion test estimates recall {el['recall']:.1%} "
                f"(lower {s['confidence']:.0%} bound {el['recall_low']:.1%} >= target {s['target_recall']:.0%}) and "
                + ("the gain curve has flattened (knee criterion met)" if kn["met"] else
                   f"the last {yl['window']} top-ranked documents yielded {yl['relevant']} relevant") + ".")
    elif kn["met"] or yl["met"]:
        rec = "validate"
        text = ("The review appears to have levelled off. Draw an elusion test (random sample of the uncoded documents) "
                "and code it to estimate recall before deciding to stop.") if not latest or latest["stale"] else (
                "The review has levelled off but the elusion test does not reach the target recall: continue reviewing, "
                "then validate again.")
    else:
        rec = "continue"
        text = "Continue reviewing the top-ranked documents: relevant documents are still being found."
    return {"recommendation": rec, "text": text, "knee": kn, "yield": yl, "elusion": el, "reviewed": g["reviewed"],
            "relevant": g["relevant"], "uncoded": uncoded, "calibration": g["calibration"],
            "parameters": {"target_recall": s["target_recall"], "confidence": s["confidence"],
                           "yield_window": s["yield_window"], "yield_max_rate": s["yield_max_rate"],
                           "knee_min_reviewed": s["knee_min_reviewed"],
                           "knee_rule": "rho >= 156 - min(relevant found, 150) (after Cormack & Grossman, 2016)",
                           "rule": "stop is supported when the elusion lower bound of recall >= target AND (knee met OR "
                                   "recent yield <= max rate)"},
            "status": proj["status"],
            "label": "A recommendation from review statistics. The decision to stop is the examiner's. " + LABEL}


@router.get("/cases/{c}/tar/projects/{pid}/stopping")
def stopping_api(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        return stopping(case.db, _proj(case.db, pid))


@router.post("/cases/{c}/tar/projects/{pid}/decision")
def decide(c: str, pid: int, request: Request, body: dict = Body(...)):
    b = rv._dict(body)
    action = b.get("action")
    if action not in ("stop", "resume"):
        _bad("action must be stop or resume")
    note = (str(b.get("note") or "").strip()[:4000] or None)
    if action == "stop" and not note:
        _bad("Record the reason for stopping (note)")
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        rv._begin(case)
        proj = _proj(con, pid)
        snap = stopping(con, proj)
        snap.pop("label", None)
        con.execute("UPDATE tar_projects SET status=? WHERE id=?", ("stopped" if action == "stop" else "active", pid))
        detail = {"action": action, "note": note, "statistics": snap}
        _event(con, pid, actor, action, detail)
        case.audit(f"tar.{action}", actor, f"tar:{pid}", detail)
        return _project_out(con, _proj(con, pid), case.path)


# ================================================================================================ verification
@router.post("/cases/{c}/tar/projects/{pid}/verify")
def verify(c: str, pid: int, request: Request, body: dict = Body(default={})):
    """Re-run a stored model version from its recorded labels (fresh feature build) and compare the hashes."""
    b = rv._dict(body)
    actor = actor_of(request)
    st = state_of(request)
    with st.ro(c) as case:
        con = case.db
        proj = _proj(con, pid)
        v = b.get("version")
        r = (con.execute("SELECT * FROM tar_models WHERE project_id=? AND version=?", (pid, int(v))).fetchone() if v
             else _model_row(con, proj))
        if r is None:
            _bad("Model version not found", 404)
        sig = tm.corpus_signature(con)
        if sig != r["corpus_sig"]:
            _bad("The case's documents changed since this model was trained (new evidence or text): its features "
                 "cannot be rebuilt identically", 409)
        t0 = time.time()
        corpus = tm.Corpus(con, sig)                       # fresh build: features are reproduced, not cached
        lab = tm.unpack_labels(r["labels"])
        s = dict(_sett(proj), C=jloads(r["params"], {}).get("C", _sett(proj)["C"]))
        res = fit_scope(con, case.path, proj, lab, s, corpus)
        blob = tm.pack_model(corpus, res["cols"], res["w"], res["b"])
        out = {"version": r["version"], "labels_sha256": tm.labels_sha(lab), "labels_match": tm.labels_sha(lab) == r["labels_sha256"],
               "vectors_sha256": corpus.vectors_sha256, "vectors_match": corpus.vectors_sha256 == r["vectors_sha256"],
               "model_sha256": hashlib.sha256(blob).hexdigest(),
               "ranking_sha256": tm.ranking_sha(res["ids"][res["order"]]), "seconds": round(time.time() - t0, 2)}
        out["model_match"] = out["model_sha256"] == r["model_sha256"]
        out["ranking_match"] = out["ranking_sha256"] == r["ranking_sha256"]
        out["reproduced"] = bool(out["labels_match"] and out["vectors_match"] and out["ranking_match"])
    with st.rw(c) as case:
        rv._begin(case)
        _event(case.db, pid, actor, "verify", out)
        case.audit("tar.verify", actor, f"tar:{pid}", out)
    return out


# ================================================================================================ report / export
def report_section(con, settings: dict | None) -> list[dict]:
    """Report-model blocks for the annex 'Technology-assisted review' (one sub-section per project)."""
    want = (settings or {}).get("tar_project_ids")
    projs = con.execute("SELECT * FROM tar_projects ORDER BY id").fetchall()
    if want:
        projs = [p for p in projs if p["id"] in set(want)]
    blocks: list[dict] = [{"t": "p", "text": (
        "Technology-assisted review (continuous active learning). A statistical model ranked the documents of each "
        "scope from the examiner's own decisions so that likely relevant documents were reviewed first. " + LABEL +
        " Every document counted as relevant below was coded by a named person; no document was coded by the model.")}]
    if not projs:
        blocks.append({"t": "note", "tone": "info", "text": "No technology-assisted review project exists in this case."})
        return blocks
    for proj in projs:
        blocks += _project_blocks(con, proj)
    return blocks


def _project_blocks(con, proj) -> list[dict]:
    s = _sett(proj)
    sc = jloads(proj["scope"], {}) or {}
    model = _model_row(con, proj)
    lab = labels(con, proj)
    coded = coded_ids(con, proj)
    stop = stopping(con, proj)
    out: list[dict] = [{"t": "subhead", "text": f"Project {proj['id']}: {proj['name']}"}]
    out.append({"t": "kv", "rows": [
        {"k": "Scope", "v": f"{sc.get('description') or sc.get('type')} \u2014 {proj['scope_count']} documents "
                             f"(snapshot taken {iso(proj['created_at'])})"},
        {"k": "Scope SHA-256", "v": proj["scope_sha256"], "mono": True},
        {"k": "Coding", "v": f"{proj['field_key']}: relevant = \u201c{proj['positive']}\u201d; not relevant = "
                             + ", ".join(f"\u201c{x}\u201d" for x in sorted(_negset(proj)))},
        {"k": "Seed query", "v": proj["seed_query"] or "(none)"},
        {"k": "Created", "v": f"{iso(proj['created_at'])} by {proj['created_by'] or DASH}"},
        {"k": "Status", "v": proj["status"]}]})
    out.append({"t": "subhead", "text": "Method and parameters"})
    out.append({"t": "list", "items": [
        f"Software: {TOOL_NAME} {TOOL_VERSION}; algorithm: {tm.ALGORITHM}; feature version {tm.FEATURE_VERSION}; "
        f"tokenizer {tm.TOKENIZER_VERSION} (same word rules as the case full-text index, English and Indic scripts).",
        f"Classifier: L2-regularised logistic regression, C = {s['C']}, balanced class weights, L-BFGS from zero "
        "(cold start) — the ranking depends only on the decisions, so the same decisions reproduce the same ranking "
        "(ties broken by item id).",
        f"Protocol: continuous active learning; retrain every {s['retrain_every']} decision(s); queue serves the top-"
        f"ranked uncoded document, every {s['calibration_every']}th position a seeded random document (calibration)"
        if s["calibration_every"] else
        f"Protocol: continuous active learning; retrain every {s['retrain_every']} decision(s); queue serves the "
        "top-ranked uncoded document (no calibration sampling).",
        f"Random seed {s['seed']} (queue sampling); elusion samples use their own recorded seed.",
        f"Stopping parameters: target recall {s['target_recall']:.0%} at {s['confidence']:.0%} confidence; recent-yield "
        f"window {s['yield_window']} at <= {s['yield_max_rate']:.1%}; knee criterion after {s['knee_min_reviewed']} "
        "documents."]})
    n_dec = Counter()
    by_coder: dict[str, list[int]] = {}
    for coder, dec, reason in con.execute("SELECT coder, decision, reason FROM tar_decisions WHERE project_id=?", (proj["id"],)):
        n_dec[reason] += 1
        x = by_coder.setdefault(coder or "\u2014", [0, 0])
        x[0] += 1
        x[1] += dec == "relevant"
    npos = sum(lab.values())
    out.append({"t": "subhead", "text": "Decisions"})
    out.append({"t": "stats", "items": [["documents in scope", str(proj["scope_count"])], ["coded", str(len(coded))],
                                        ["relevant", str(npos)], ["not relevant", str(len(lab) - npos)],
                                        ["not coded", str(proj["scope_count"] - len(coded))]]})
    out.append({"t": "table", "columns": [{"label": "Coder", "w": 50}, {"label": "Decisions (TAR queue)", "w": 25, "align": "right"},
                                          {"label": "Relevant", "w": 25, "align": "right"}],
                "rows": [[k, str(v[0]), str(v[1])] for k, v in sorted(by_coder.items())],
                "empty": "No decisions were made through the TAR queue."})
    out.append({"t": "table", "columns": [{"label": "Why the document was shown", "w": 70},
                                          {"label": "Decisions", "w": 30, "align": "right"}],
                "rows": [[REASON_LABEL.get(k, k), str(v)] for k, v in sorted(n_dec.items())], "empty": "\u2014"})
    other = len(coded) - sum(n_dec.values())
    if other > 0:
        out.append({"t": "p", "text": f"{other} scope document(s) were coded outside the TAR queue (Review screen, "
                                      "batches or family / duplicate propagation); they are training examples too."})
    out.append({"t": "subhead", "text": "Model history"})
    rows = []
    for r in con.execute("SELECT * FROM tar_models WHERE project_id=? ORDER BY version", (proj["id"],)):
        rows.append([f"v{r['version']}", iso(r["trained_at"]), r["trained_by"] or "\u2014", r["trigger"],
                     f"{r['positives']} / {r['negatives']}", r["labels_sha256"][:16], r["ranking_sha256"][:16]])
    if len(rows) > 60:
        rows = rows[:10] + [["\u2026", f"{len(rows) - 20} versions omitted (full list in the TAR export)", "", "", "", "", ""]] + rows[-10:]
    out.append({"t": "table", "columns": [{"label": "Version", "w": 9}, {"label": "Trained (UTC)", "w": 20},
                                          {"label": "By", "w": 14}, {"label": "Trigger", "w": 9},
                                          {"label": "Rel. / not", "w": 12}, {"label": "Labels SHA-256", "w": 18, "mono": True},
                                          {"label": "Ranking SHA-256", "w": 18, "mono": True}],
                "rows": rows, "empty": "No model was trained."})
    g = gain_curve(con, proj)
    cur = g["curve"]
    if cur:
        pts = sorted({max(1, round(len(cur) * f / 10)) for f in range(1, 11)})
        out.append({"t": "subhead", "text": "Gain curve (relevant found against documents reviewed)"})
        out.append({"t": "table", "columns": [{"label": "Documents reviewed", "w": 34, "align": "right"},
                                              {"label": "Relevant found", "w": 33, "align": "right"},
                                              {"label": "Share of all relevant found", "w": 33, "align": "right"}],
                    "rows": [[str(p), str(cur[p - 1]), f"{cur[p - 1] / cur[-1]:.1%}" if cur[-1] else "\u2014"] for p in pts]})
        out.append({"t": "p", "text": "Elusion-sample documents are excluded from the curve (they are validation)."})
    out.append({"t": "subhead", "text": "Elusion tests (recall estimates)"})
    trows = []
    for r in con.execute("SELECT * FROM tar_elusion WHERE project_id=? ORDER BY id", (proj["id"],)):
        t = _elusion_out(con, proj, r)
        e = t["estimate"]
        trows.append([str(t["id"]), f"{t['created_at']} by {t['created_by'] or DASH}", str(t["seed"]),
                      f"{t['population']}" + (f" (top {t['min_rank']} excluded)" if t["min_rank"] else ""),
                      f"{t['judged']} / {t['sample_size']}", str(t["relevant"]),
                      "\u2014" if not e or e["recall"] is None else
                      f"{e['recall']:.1%} ({e['recall_low']:.1%}\u2013{e['recall_high']:.1%})",
                      "\u2014" if not e else f"{e['eluded']:.0f} ({e['eluded_low']:.0f}\u2013{e['eluded_high']:.0f})",
                      ", ".join(f"{k or DASH} {v}" for k, v in sorted(t["coders"].items())) or "\u2014"])
    out.append({"t": "table", "columns": [{"label": "Test", "w": 6}, {"label": "Drawn", "w": 18}, {"label": "Seed", "w": 8},
                                          {"label": "Eligible", "w": 10}, {"label": "Coded / sample", "w": 10},
                                          {"label": "Relevant in sample", "w": 9},
                                          {"label": "Recall (CI)", "w": 14}, {"label": "Relevant left (CI)", "w": 12},
                                          {"label": "Coded by", "w": 13}],
                "rows": trows, "empty": "No elusion test was drawn."})
    out.append({"t": "p", "text": "Intervals: exact Clopper-Pearson binomial, two-sided at the stated confidence. "
                                  "Recall = relevant found before the sample / (that + estimated relevant left)."})
    out.append({"t": "subhead", "text": "Stopping"})
    out.append({"t": "p", "text": f"Recommendation at the time of this report: {stop['text']} ({stop['parameters']['rule']}.)"})
    out.append({"t": "list", "items": [
        "Knee: " + (f"knee at {stop['knee'].get('knee_at')} documents, slope ratio {stop['knee'].get('rho')} against "
                    f"threshold {stop['knee'].get('threshold')} \u2014 {'met' if stop['knee']['met'] else 'not met'}"
                    if stop["knee"].get("rho") is not None else stop["knee"].get("reason", "not met")),
        "Recent yield: " + (f"{stop['yield']['relevant']} relevant in the last {stop['yield']['window']} top-ranked "
                            f"documents \u2014 {'met' if stop['yield']['met'] else 'not met'}"
                            if "relevant" in stop["yield"] else stop["yield"].get("reason", "not met")),
        "Elusion: " + ("met" if stop["elusion"]["met"] else stop["elusion"].get("reason", "not met"))]})
    ev = con.execute("SELECT * FROM tar_events WHERE project_id=? AND kind IN ('stop','resume','verify','scope_refresh') "
                     "ORDER BY id", (proj["id"],)).fetchall()
    erows = []
    for e in ev:
        d = jloads(e["detail"], {}) or {}
        what = {"stop": f"Stopped: {d.get('note') or ''} [recommendation then: {(d.get('statistics') or {}).get('recommendation')}]",
                "resume": f"Resumed: {d.get('note') or ''}",
                "verify": f"Re-ran model v{d.get('version')}: ranking {'reproduced' if d.get('reproduced') else 'NOT reproduced'}",
                "scope_refresh": f"Scope refreshed: +{d.get('added')} / -{d.get('removed')} documents"}[e["kind"]]
        erows.append([iso(e["at"]), e["actor"] or "\u2014", what])
    out.append({"t": "table", "columns": [{"label": "When (UTC)", "w": 22}, {"label": "Who", "w": 16}, {"label": "Decision / event", "w": 62}],
                "rows": erows, "empty": "No stop decision has been recorded."})
    out.append({"t": "note", "tone": "info", "text": (
        "Limitations: recall is estimated from a random sample and is uncertain (see the interval); the estimate is "
        "valid for the scope snapshot only; documents without extracted text are ranked from metadata only; the model "
        "learns the examiner's own decisions, so consistent coding matters. " + LABEL)})
    return out


@router.post("/cases/{c}/tar/projects/{pid}/report")
def report(c: str, pid: int, request: Request, body: dict = Body(default={})):
    from analyser.features import reports as R
    from analyser.features.report_render import SettingsError, normalise_settings
    b = rv._dict(body)
    st = state_of(request)
    actor = actor_of(request)
    with st.ro(c) as case:
        proj = _proj(case.db, pid)
        path = case.path
    off = {k: False for k in ("case_summary", "evidence", "methodology", "findings", "linked_data", "excerpts",
                              "thumbnails", "hash_hits", "audit_summary", "exceptions", "chronology")}
    try:
        settings = normalise_settings({"title": b.get("title") or f"Technology-assisted review \u2014 {proj['name']}",
                                       "formats": b.get("formats") or ["pdf", "docx", "html"],
                                       "examiner": b.get("examiner"), "include_glossary": False,
                                       "include": dict(off, tar=True, cover=True, toc=True)})
    except SettingsError as e:
        _bad(str(e))
    if not settings["include"].get("tar"):
        _bad("The report builder does not offer the TAR annex in this version", 501)
    settings["tar_project_ids"] = [pid]
    with st.rw(path=path) as case:
        job_id = case.job_create("report", {"title": settings["title"], "formats": settings["formats"], "tar_project": pid})
        _event(case.db, pid, actor, "report", {"job_id": job_id, "formats": settings["formats"]})
        case.db.commit()
    st.start_job_thread(path, job_id, R.run_report_job, path, job_id, settings, actor)
    return {"job_id": job_id}


def export_record(con, proj) -> dict:
    pid = proj["id"]
    return {
        "tool": TOOL_NAME, "tool_version": TOOL_VERSION, "label": LABEL,
        "project": {k: proj[k] for k in proj.keys() if k not in ("settings", "scope", "negatives")} | {
            "settings": _sett(proj), "scope": jloads(proj["scope"], {}), "negatives": sorted(_negset(proj))},
        "scope_item_ids": scope_ids(con, pid),
        "models": [{k: (r[k] if k not in ("params", "metrics") else jloads(r[k], {})) for k in r.keys()
                    if k not in ("labels", "model")} | {"labels": [[i, v] for i, v in sorted(tm.unpack_labels(r["labels"]).items())]}
                   for r in con.execute("SELECT * FROM tar_models WHERE project_id=? ORDER BY version", (pid,))],
        "decisions": [dict(r) for r in con.execute("SELECT * FROM tar_decisions WHERE project_id=? ORDER BY id", (pid,))],
        "elusion_tests": [dict(_elusion_out(con, proj, r, True)) for r in con.execute(
            "SELECT * FROM tar_elusion WHERE project_id=? ORDER BY id", (pid,))],
        "events": [dict(r) | {"detail": jloads(r["detail"], {})} for r in con.execute(
            "SELECT * FROM tar_events WHERE project_id=? ORDER BY id", (pid,))],
        "stopping": stopping(con, proj),
        "gain_curve": gain_curve(con, proj)["curve"],
    }


@router.post("/cases/{c}/tar/projects/{pid}/export")
def export(c: str, pid: int, request: Request, body: dict = Body(default={})):
    b = rv._dict(body)
    fmt = b.get("format") or "json"
    if fmt not in ("json", "csv"):
        _bad("format must be json or csv")
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        rv._begin(case)
        proj = _proj(con, pid)
        if fmt == "json":
            data = json.dumps(export_record(con, proj), ensure_ascii=False, indent=1, default=str).encode("utf-8")
        else:
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["decision_id", "at_utc", "coder", "item_id", "vpath", "sha256", "decision", "choice", "reason",
                        "queue_slot", "model_version", "rank", "score", "elusion_test", "note"])
            for r in con.execute("SELECT d.*, i.vpath, i.sha256 FROM tar_decisions d LEFT JOIN items i ON i.id=d.item_id "
                                 "WHERE d.project_id=? ORDER BY d.id", (pid,)):
                w.writerow([r["id"], iso(r["at"]), r["coder"], r["item_id"], r["vpath"], r["sha256"], r["decision"],
                            r["choice"], r["reason"], r["slot"], r["model_version"], r["rank"], r["score"],
                            r["elusion_id"], r["note"]])
            data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        out_dir = os.path.join(case.path, "exports")
        os.makedirs(out_dir, exist_ok=True)
        name = f"tar-{pid}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{'record' if fmt == 'json' else 'decisions'}.{fmt}"
        p = os.path.join(out_dir, name)
        with open(p + ".tmp", "wb") as fh:
            fh.write(data)
        os.replace(p + ".tmp", p)
        sha = hashlib.sha256(data).hexdigest()
        detail = {"file": name, "format": fmt, "sha256": sha, "bytes": len(data)}
        _event(con, pid, actor, "export", detail)
        case.audit("tar.export", actor, f"tar:{pid}", detail)
        return dict(detail, url=f"/api/cases/{c}/exports/{name}")
