"""Review workflow — coding, batches, reviewer statistics (single machine, Relativity / Intella-Connect style).

Endpoints (all under /api/cases/{c}; actor = header X-Examiner; every write is audited in the same transaction):

  GET    /review/fields                         coding fields (defaults are created on first use)
  POST   /review/fields                         {label, kind: single|multi|flag|text, choices?, key?}    review.field.create
  PUT    /review/fields/{id}                    {label?, choices?, active?, position?}                   review.field.update
  POST   /review/code                           {item_ids, values: {key: value}, apply_family?, apply_duplicates?,
                                                 batch_id?, mark_reviewed?}                              review.code
  GET    /review/items/{id}/coding              {values, history[]}   (history: who / when / old -> new, append-only)
  GET    /review/items/{id}/context             family, e-mail thread, exact duplicates (each with coding)
  POST   /review/query                          SearchRequest + {coding?: {key: [values|null] | true}, batch_id?,
                                                 prioritise?: {project_id, min?, max?, sort?: desc|asc}}
  POST   /review/batches                        {source, size, options, reviewer?, name?}                review.batch.create
  GET    /review/batches                        list with progress
  GET    /review/batches/{id}                   batch + ordered items (summary, coding, reviewed)
  PUT    /review/batches/{id}                   {name?, reviewer?, status?}                              review.batch.update
  DELETE /review/batches/{id}                   (coding and history are kept)                            review.batch.delete
  POST   /review/batches/{id}/checkout          {reviewer, force?}                                       review.batch.checkout
  POST   /review/batches/{id}/checkin           {completed?}                                             review.batch.checkin
  POST   /review/batches/{id}/reviewed          {item_ids, reviewed}                                     review.batch.reviewed
  GET    /review/dashboard                      overall progress, coding breakdown, reviewer productivity

Item data is never modified: coding lives in review_coding (current) and review_coding_history (append-only).
Values: single -> choice string, multi -> list of choices, flag -> true, text -> string; null clears a field.
Propagation ("apply to family" / "apply to exact duplicates") writes one history row per affected item with
source = family | duplicate and the item the reviewer actually coded; free-text fields are never propagated.
"""
from __future__ import annotations

import json
import re
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.items import summaries
from analyser.api.search import QueryError, matching_ids, run_search
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, int_list, iso, jloads, qmarks

router = APIRouter()

KINDS = ("single", "multi", "flag", "text")
DEFAULT_FIELDS = [
    ("relevance", "Relevance", "single", ["Relevant", "Not relevant", "Needs further review"]),
    ("privilege", "Privilege", "single", ["None", "Privileged", "Partially privileged"]),
    ("issues", "Issues", "multi", ["Payments", "Communications", "Logistics", "Identity"]),
    ("hot", "Hot document", "flag", []),
    ("note", "Reviewer note", "text", []),
]
STATUSES = ("not_started", "in_progress", "completed")
NON_DOC_CATEGORIES = ("Folder", "Archive", "Mail Store")      # containers are not review documents
SESSION_GAP = 30 * 60        # coding events further apart than this start a new working session
SESSION_MIN = 60             # nominal seconds credited to the first document of a session
MAX_BATCHES = 2000
NOTE_MAX = 20_000


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def _dict(v, name="body") -> dict:
    if not isinstance(v, dict):
        _bad(f"{name} must be a JSON object")
    return v


def _begin(case):
    case.db.execute("BEGIN IMMEDIATE")


# ============================================================================================ fields
def ensure_fields(case) -> None:
    """Create the default coding fields the first time review is used in a case (inside a write transaction)."""
    if case.db.execute("SELECT 1 FROM review_fields LIMIT 1").fetchone():
        return
    now = time.time()
    for pos, (key, label, kind, choices) in enumerate(DEFAULT_FIELDS):
        case.db.execute("INSERT INTO review_fields(key, label, kind, choices, position, created_at, created_by) "
                        "VALUES (?,?,?,?,?,?,?)", (key, label, kind, json.dumps(choices), pos, now, "system"))
    case.audit("review.fields.seed", actor="system", detail={"fields": [f[0] for f in DEFAULT_FIELDS]})


def _field_out(r) -> dict:
    return {"id": r["id"], "key": r["key"], "label": r["label"], "kind": r["kind"],
            "choices": jloads(r["choices"], []) or [], "position": r["position"], "active": bool(r["active"])}


def load_fields(con, include_inactive: bool = True) -> list[dict]:
    rows = con.execute("SELECT * FROM review_fields ORDER BY position, id").fetchall()
    return [_field_out(r) for r in rows if include_inactive or r["active"]]


def _fields_ready(st, c: str) -> None:
    with st.ro(c) as case:
        has = case.db.execute("SELECT 1 FROM review_fields LIMIT 1").fetchone()
    if not has:
        with st.rw(c) as case:
            _begin(case)
            ensure_fields(case)


def _choices(v) -> list[str]:
    if not isinstance(v, list):
        _bad("choices must be a list of strings")
    out = []
    for x in v:
        if not isinstance(x, str) or not x.strip():
            _bad("choices must be non-empty strings")
        x = x.strip()[:120]
        if x not in out:
            out.append(x)
    return out


@router.get("/cases/{c}/review/fields")
def list_fields(c: str, request: Request):
    st = state_of(request)
    _fields_ready(st, c)
    with st.ro(c) as case:
        return load_fields(case.db)


@router.post("/cases/{c}/review/fields")
def create_field(c: str, request: Request, body: dict = Body(...)):
    b = _dict(body)
    label = str(b.get("label") or "").strip()[:120]
    kind = b.get("kind")
    if not label:
        _bad("label is required")
    if kind not in KINDS:
        _bad(f"kind must be one of {', '.join(KINDS)}")
    choices = _choices(b.get("choices") or []) if kind in ("single", "multi") else []
    if kind == "single" and not choices:
        _bad("A single-choice field needs at least one choice")
    key = re.sub(r"[^a-z0-9]+", "_", str(b.get("key") or label).lower()).strip("_")[:40] or "field"
    with state_of(request).rw(c) as case:
        _begin(case)
        ensure_fields(case)
        base, n = key, 2
        while case.db.execute("SELECT 1 FROM review_fields WHERE key=?", (key,)).fetchone():
            key, n = f"{base}_{n}", n + 1
        pos = case.db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM review_fields").fetchone()[0]
        fid = case.db.execute(
            "INSERT INTO review_fields(key, label, kind, choices, position, created_at, created_by) VALUES (?,?,?,?,?,?,?)",
            (key, label, kind, json.dumps(choices), pos, time.time(), actor_of(request))).lastrowid
        case.audit("review.field.create", actor_of(request), f"field:{fid}",
                   {"key": key, "label": label, "kind": kind, "choices": choices})
        return _field_out(case.db.execute("SELECT * FROM review_fields WHERE id=?", (fid,)).fetchone())


@router.put("/cases/{c}/review/fields/{fid}")
def update_field(c: str, fid: int, request: Request, body: dict = Body(...)):
    b = _dict(body)
    with state_of(request).rw(c) as case:
        _begin(case)
        r = case.db.execute("SELECT * FROM review_fields WHERE id=?", (fid,)).fetchone()
        if not r:
            _bad("Coding field not found", 404)
        sets, vals, detail = [], [], {"key": r["key"]}
        if "label" in b:
            label = str(b["label"] or "").strip()[:120]
            if not label:
                _bad("label must not be empty")
            sets.append("label=?"); vals.append(label); detail["label"] = label
        if "choices" in b:
            if r["kind"] not in ("single", "multi"):
                _bad("Only choice fields have choices")
            ch = _choices(b["choices"])
            if r["kind"] == "single" and not ch:
                _bad("A single-choice field needs at least one choice")
            sets.append("choices=?"); vals.append(json.dumps(ch))
            detail["choices"] = {"old": jloads(r["choices"], []), "new": ch}
        if "active" in b:
            sets.append("active=?"); vals.append(1 if b["active"] else 0); detail["active"] = bool(b["active"])
        if "position" in b:
            sets.append("position=?"); vals.append(int(b["position"])); detail["position"] = int(b["position"])
        if sets:
            case.db.execute(f"UPDATE review_fields SET {', '.join(sets)} WHERE id=?", (*vals, fid))
            case.audit("review.field.update", actor_of(request), f"field:{fid}", detail)
        return _field_out(case.db.execute("SELECT * FROM review_fields WHERE id=?", (fid,)).fetchone())


# ============================================================================================ coding
def norm_value(field: dict, v):
    """Validate a value for a field; returns the stored form (None = cleared)."""
    kind, name = field["kind"], field["label"]
    if v is None or v == "" or v == [] or v is False:
        return None
    if kind == "single":
        if not isinstance(v, str) or v not in field["choices"]:
            _bad(f"{name}: {json.dumps(v)} is not one of {', '.join(field['choices'])}")
        return v
    if kind == "multi":
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list) or any(x not in field["choices"] for x in v):
            _bad(f"{name}: values must be from {', '.join(field['choices'])}")
        return [x for x in field["choices"] if x in v] or None
    if kind == "flag":
        if v is not True:
            _bad(f"{name}: expected true or false")
        return True
    if not isinstance(v, str):
        _bad(f"{name}: expected text")
    if len(v) > NOTE_MAX:
        _bad(f"{name}: text is too long (maximum {NOTE_MAX} characters)")
    return v.strip() or None


def coding_of(con, ids: list[int]) -> dict[int, dict]:
    """{item_id: {field_key: value}} for the current coding of the given items."""
    out: dict[int, dict] = {}
    keys = {r[0]: r[1] for r in con.execute("SELECT id, key FROM review_fields")}
    for part in chunks(ids):
        for iid, fid, val in con.execute(
                f"SELECT item_id, field_id, value FROM review_coding WHERE item_id IN ({qmarks(len(part))})", part):
            out.setdefault(iid, {})[keys.get(fid, str(fid))] = jloads(val)
    return out


def family_members(con, ids: list[int]) -> dict[int, int]:
    """{member_id: coded_item_id} for the other members of the families of `ids` (documents only)."""
    out: dict[int, int] = {}
    fam: dict[int, int] = {}
    for part in chunks(ids):
        for iid, f in con.execute(f"SELECT id, COALESCE(family_id, id) FROM items WHERE id IN ({qmarks(len(part))})", part):
            fam.setdefault(f, iid)
    for part in chunks(list(fam)):
        qm = qmarks(len(part))
        for iid, f in con.execute(
                f"SELECT id, COALESCE(family_id, id) FROM items WHERE is_dir=0 AND (family_id IN ({qm}) OR id IN ({qm}))",
                part + part):
            out.setdefault(iid, fam[f])
    return out


def duplicate_members(con, ids: list[int]) -> dict[int, int]:
    """{duplicate_id: coded_item_id}: exact duplicates = same sha256, or linked by dup_of (cross-format e-mail copies)."""
    out: dict[int, int] = {}
    for part in chunks(ids):
        qm = qmarks(len(part))
        rows = con.execute(f"SELECT id, sha256, dup_of FROM items WHERE id IN ({qm})", part).fetchall()
        canon = {(r["dup_of"] or r["id"]): r["id"] for r in rows}
        shas = {r["sha256"]: r["id"] for r in rows if r["sha256"]}
        cl = list(canon)
        for iid, d in con.execute(
                f"SELECT id, COALESCE(dup_of, id) FROM items WHERE is_dir=0 AND (dup_of IN ({qmarks(len(cl))}) "
                f"OR id IN ({qmarks(len(cl))}))", cl + cl):
            out.setdefault(iid, canon[d])
        sl = list(shas)
        for sub in chunks(sl):
            for iid, sha in con.execute(
                    f"SELECT id, sha256 FROM items WHERE is_dir=0 AND size > 0 AND sha256 IN ({qmarks(len(sub))})", sub):
                out.setdefault(iid, shas[sha])
    return out


def apply_coding(case, item_ids: list[int], values: dict, actor: str | None, apply_family: bool = False,
                 apply_duplicates: bool = False, batch_id: int | None = None, mark_reviewed: bool = True) -> dict:
    """Code items inside the caller's write transaction. Returns counts; writes history + audit."""
    con = case.db
    ensure_fields(case)
    fields = {f["key"]: f for f in load_fields(con)}
    norm: dict[str, object] = {}
    for key, v in values.items():
        f = fields.get(key)
        if not f:
            _bad(f"Unknown coding field: {key}")
        if not f["active"]:
            _bad(f"Coding field {f['label']} is retired")
        norm[key] = norm_value(f, v)
    ids = list(dict.fromkeys(item_ids))
    found = set()
    for part in chunks(ids):
        found |= {r[0] for r in con.execute(f"SELECT id FROM items WHERE is_dir=0 AND id IN ({qmarks(len(part))})", part)}
    missing = [i for i in ids if i not in found]
    if missing:
        _bad(f"Item not found or not a document: {missing[0]}", 404)
    targets: dict[int, tuple[str, int | None]] = {i: ("direct", None) for i in ids}
    if apply_family:
        for m, src in family_members(con, ids).items():
            targets.setdefault(m, ("family", src))
    if apply_duplicates:
        for m, src in duplicate_members(con, list(targets)).items():
            via = targets.get(src, ("direct", None))
            targets.setdefault(m, ("duplicate", via[1] or src))
    now = time.time()
    current: dict[tuple[int, int], str] = {}
    tl = list(targets)
    for part in chunks(tl):
        for iid, fid, val in con.execute(
                f"SELECT item_id, field_id, value FROM review_coding WHERE item_id IN ({qmarks(len(part))})", part):
            current[(iid, fid)] = val
    changed, touched = 0, set()
    for iid, (source, src_item) in targets.items():
        for key, new in norm.items():
            f = fields[key]
            if source != "direct" and f["kind"] == "text":
                continue
            old = current.get((iid, f["id"]))
            new_j = None if new is None else json.dumps(new, ensure_ascii=False)
            if (None if old is None else json.dumps(jloads(old), ensure_ascii=False)) == new_j:
                continue
            con.execute("INSERT INTO review_coding_history(item_id, field_id, field_key, old_value, new_value, at, actor, "
                        "source, source_item_id, batch_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (iid, f["id"], key, old, new_j, now, actor, source, src_item, batch_id))
            if new_j is None:
                con.execute("DELETE FROM review_coding WHERE item_id=? AND field_id=?", (iid, f["id"]))
            else:
                con.execute("INSERT OR REPLACE INTO review_coding(item_id, field_id, value, updated_at, updated_by) "
                            "VALUES (?,?,?,?,?)", (iid, f["id"], new_j, now, actor))
            changed += 1
            touched.add(iid)
    reviewed = 0
    if batch_id is not None and mark_reviewed:
        reviewed = _mark_reviewed(case, batch_id, ids, True, actor, now)
    case.audit("review.code", actor, f"items:{len(ids)}", {
        "item_ids": ids[:200], "items": len(ids), "values": norm, "apply_family": bool(apply_family),
        "apply_duplicates": bool(apply_duplicates), "propagated_to": len(targets) - len(ids), "changes": changed,
        "batch_id": batch_id})
    return {"coded": len(ids), "propagated": len(targets) - len(ids), "changes": changed,
            "items_changed": len(touched), "reviewed": reviewed}


def _mark_reviewed(case, batch_id: int, ids: list[int], reviewed: bool, actor, now) -> int:
    con = case.db
    b = con.execute("SELECT status FROM review_batches WHERE id=?", (batch_id,)).fetchone()
    if not b:
        _bad("Batch not found", 404)
    n = 0
    for part in chunks(ids):
        if reviewed:
            n += con.execute(f"UPDATE review_batch_items SET reviewed_at=?, reviewed_by=? WHERE batch_id=? AND "
                             f"reviewed_at IS NULL AND item_id IN ({qmarks(len(part))})", (now, actor, batch_id, *part)).rowcount
        else:
            n += con.execute(f"UPDATE review_batch_items SET reviewed_at=NULL, reviewed_by=NULL WHERE batch_id=? AND "
                             f"reviewed_at IS NOT NULL AND item_id IN ({qmarks(len(part))})", (batch_id, *part)).rowcount
    if n and reviewed and b["status"] == "not_started":
        con.execute("UPDATE review_batches SET status='in_progress' WHERE id=?", (batch_id,))
    return n


@router.post("/cases/{c}/review/code")
def code_items(c: str, request: Request, body: dict = Body(...)):
    b = _dict(body)
    ids = int_list(b.get("item_ids"))
    if not ids:
        _bad("item_ids is required")
    values = _dict(b.get("values") or {}, "values")
    batch_id = b.get("batch_id")
    st = state_of(request)
    with st.rw(c) as case:
        _begin(case)
        res = apply_coding(case, ids, values, actor_of(request), bool(b.get("apply_family")),
                           bool(b.get("apply_duplicates")), int(batch_id) if batch_id is not None else None,
                           b.get("mark_reviewed", True) is not False)
        res["coding"] = {str(k): v for k, v in coding_of(case.db, ids[:500]).items()}
    try:    # prioritised review: retrain in the background every N decisions (derived data only)
        from analyser.features import prioritise
        res["retrain_jobs"] = prioritise.after_coding(st, c, actor_of(request))
    except Exception:  # noqa: BLE001 — coding is committed; prioritisation must never fail it
        res["retrain_jobs"] = []
    return res


def _history(con, iid: int) -> list[dict]:
    return [{"id": r["id"], "field": r["field_key"], "old": jloads(r["old_value"]), "new": jloads(r["new_value"]),
             "at": iso(r["at"]), "actor": r["actor"], "source": r["source"], "source_item_id": r["source_item_id"],
             "batch_id": r["batch_id"]}
            for r in con.execute("SELECT * FROM review_coding_history WHERE item_id=? ORDER BY id DESC", (iid,))]


def _need_item(con, iid: int):
    r = con.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    if not r:
        _bad("Item not found", 404)
    return r


@router.get("/cases/{c}/review/items/{iid}/coding")
def item_coding(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        _need_item(case.db, iid)
        return {"item_id": iid, "values": coding_of(case.db, [iid]).get(iid, {}), "history": _history(case.db, iid)}


def with_coding(con, ids: list[int]) -> list[dict]:
    cod = coding_of(con, ids)
    out = summaries(con, ids)
    for it in out:
        it["coding"] = cod.get(it["id"], {})
    return out


@router.get("/cases/{c}/review/items/{iid}/context")
def item_context(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        r = _need_item(con, iid)
        fam = r["family_id"] or iid
        fam_ids = [x[0] for x in con.execute(
            "SELECT id FROM items WHERE is_dir=0 AND (family_id=? OR id=?) ORDER BY (id<>?), id LIMIT 200", (fam, fam, fam))]
        thread_ids: list[int] = []
        t = con.execute("SELECT thread_id FROM emails WHERE item_id IN (?,?) AND thread_id IS NOT NULL", (iid, fam)).fetchone()
        if t:
            thread_ids = [x[0] for x in con.execute(
                "SELECT item_id FROM emails WHERE thread_id=? ORDER BY sent_at IS NULL, sent_at, item_id LIMIT 200", (t[0],))]
        dups = [d for d in duplicate_members(con, [iid]) if d != iid][:100]
        batches = [{"id": x[0], "name": x[1], "reviewed": x[2] is not None} for x in con.execute(
            "SELECT b.id, b.name, bi.reviewed_at FROM review_batch_items bi JOIN review_batches b ON b.id=bi.batch_id "
            "WHERE bi.item_id=? ORDER BY b.id", (iid,))]
        nred = con.execute("SELECT COUNT(*) FROM review_redactions WHERE item_id=? AND deleted_at IS NULL", (iid,)).fetchone()[0]
        return {"item_id": iid, "family": with_coding(con, fam_ids) if len(fam_ids) > 1 else [],
                "thread": with_coding(con, thread_ids) if len(thread_ids) > 1 else [],
                "duplicates": with_coding(con, dups), "batches": batches, "redactions": nred}


# ============================================================================================ query
def coding_filter(con, ids: list[int], spec: dict) -> list[int]:
    """Keep ids whose coding matches every entry of spec: {key: [values or null]} (any of; null = not coded),
    {key: true} (coded / flag set), {key: false} (not coded)."""
    if not spec:
        return ids
    fields = {f["key"]: f for f in load_fields(con)}
    keep = ids
    for key, want in spec.items():
        f = fields.get(key)
        if not f:
            _bad(f"Unknown coding field: {key}")
        vals = {r[0]: jloads(r[1]) for r in con.execute("SELECT item_id, value FROM review_coding WHERE field_id=?", (f["id"],))}
        if want is True:
            keep = [i for i in keep if i in vals]
        elif want is False or want is None:
            keep = [i for i in keep if i not in vals]
        else:
            ws = want if isinstance(want, list) else [want]
            none_ok = any(w is None for w in ws)
            wset = {w for w in ws if w is not None}

            def ok(i):
                v = vals.get(i)
                if v is None:
                    return none_ok
                return bool(wset & set(v)) if isinstance(v, list) else v in wset
            keep = [i for i in keep if ok(i)]
    return keep


def reviewable(con, ids: list[int]) -> list[int]:
    """Drop folders and container categories (archives, mail stores) — not review documents."""
    ok = set()
    for part in chunks(ids):
        ok |= {r[0] for r in con.execute(
            f"SELECT id FROM items WHERE is_dir=0 AND COALESCE(category,'') NOT IN ({qmarks(len(NON_DOC_CATEGORIES))}) "
            f"AND id IN ({qmarks(len(part))})", (*NON_DOC_CATEGORIES, *part))}
    return [i for i in ids if i in ok]


def resolve_source(con, source: dict) -> list[int]:
    """Item ids (ascending, documents only) for a batch / production source description."""
    source = _dict(source, "source")
    t = source.get("type")
    try:
        if t == "search":
            ids = matching_ids(con, _dict(source.get("search") or {}, "source.search"))
        elif t == "saved_search":
            r = con.execute("SELECT query FROM saved_searches WHERE id=?", (source.get("saved_search_id"),)).fetchone()
            if not r:
                _bad("Saved search not found", 404)
            ids = matching_ids(con, jloads(r[0], {}) or {})
        elif t == "tag":
            if not con.execute("SELECT 1 FROM tags WHERE id=?", (source.get("tag_id"),)).fetchone():
                _bad("Tag not found", 404)
            ids = [r[0] for r in con.execute("SELECT item_id FROM item_tags WHERE tag_id=? ORDER BY item_id", (source.get("tag_id"),))]
        elif t == "folder":
            if not con.execute("SELECT 1 FROM finding_folders WHERE id=?", (source.get("folder_id"),)).fetchone():
                _bad("Finding folder not found", 404)
            ids = [r[0] for r in con.execute(
                "WITH RECURSIVE f(id) AS (SELECT ? UNION SELECT ff.id FROM finding_folders ff JOIN f ON ff.parent_id=f.id) "
                "SELECT DISTINCT item_id FROM findings WHERE folder_id IN (SELECT id FROM f) AND item_id IS NOT NULL "
                "ORDER BY item_id", (source.get("folder_id"),))]
        elif t == "batch":
            ids = [r[0] for r in con.execute("SELECT item_id FROM review_batch_items WHERE batch_id=? ORDER BY item_id",
                                             (source.get("batch_id"),))]
        elif t == "items":
            ids = sorted(set(int_list(source.get("item_ids"))))
        elif t == "coding":
            ids = [r[0] for r in con.execute("SELECT DISTINCT item_id FROM review_coding ORDER BY item_id")]
        else:
            _bad("source.type must be search, saved_search, tag, folder, batch, items or coding")
    except QueryError as e:
        _bad(f"Invalid search query: {e}")
    ids = reviewable(con, ids)
    if isinstance(source.get("coding"), dict):
        ids = coding_filter(con, ids, source["coding"])
    return ids


@router.post("/cases/{c}/review/query")
def review_query(c: str, request: Request, body: dict = Body(default={})):
    """The normal search (same request shape) restricted by coding and/or batch membership; items carry `coding`."""
    b = _dict(body)
    spec = b.get("coding") or {}
    batch_id = b.get("batch_id")
    page = max(1, int(b.get("page") or 1))
    page_size = min(1000, max(1, int(b.get("page_size") or 100)))
    t0 = time.perf_counter()
    st = state_of(request)
    _fields_ready(st, c)
    with st.ro(c) as case:
        con = case.db
        req = {k: b.get(k) for k in ("q", "filters", "include_dirs") if b.get(k) is not None}
        prio = b.get("prioritise")        # {project_id, min?, max?, sort?}: AI-suggested priority filter / sort
        pscores: dict = {}
        if not spec and batch_id is None and not prio:
            res = run_search(con, dict(req, sort=b.get("sort"), page=page, page_size=page_size, facets=b.get("facets", False)))
        else:
            try:
                ids = matching_ids(con, req)
            except QueryError as e:
                return {"total": 0, "took_ms": 0, "page": page, "page_size": page_size, "items": [], "query_error": str(e)}
            if batch_id is not None:
                inb = {r[0] for r in con.execute("SELECT item_id FROM review_batch_items WHERE batch_id=?", (batch_id,))}
                ids = [i for i in ids if i in inb]
            ids = coding_filter(con, ids, _dict(spec, "coding"))
            by_score = False
            if prio:
                from analyser.features import prioritise
                ids, pscores, by_score = prioritise.apply_query(con, ids, prio)
            sort = {} if by_score else (b.get("sort") or {})
            col = {"name": "name COLLATE NOCASE", "size": "size", "mtime": "mtime", "doc_time": "doc_time",
                   "category": "category", "ext": "ext"}.get(sort.get("field") or "")
            if col:
                con.execute("DROP TABLE IF EXISTS temp._rq")
                con.execute("CREATE TEMP TABLE _rq(id INTEGER PRIMARY KEY)")
                con.executemany("INSERT INTO temp._rq VALUES (?)", [(i,) for i in ids])
                d = "ASC" if str(sort.get("dir") or "").lower() == "asc" else "DESC"
                page_ids = [r[0] for r in con.execute(
                    f"SELECT i.id FROM temp._rq q JOIN items i ON i.id=q.id ORDER BY {col} {d}, i.id LIMIT ? OFFSET ?",
                    (page_size, (page - 1) * page_size))]
                con.execute("DROP TABLE IF EXISTS temp._rq")
            else:
                page_ids = ids[(page - 1) * page_size: page * page_size]
            items = []
            if page_ids:      # snippets / scores for the page through the normal search
                sub = run_search(con, {"q": req.get("q"), "filters": {"ids": page_ids}, "page_size": len(page_ids),
                                       "include_dirs": req.get("include_dirs"), "facets": False})
                by = {it["id"]: it for it in sub.get("items", [])}
                items = [by[i] for i in page_ids if i in by]
            res = {"total": len(ids), "page": page, "page_size": page_size, "items": items}
        cod = coding_of(con, [it["id"] for it in res.get("items", [])])
        for it in res.get("items", []):
            it["coding"] = cod.get(it["id"], {})
            if prio:
                it["priority"] = {"score": pscores.get(it["id"])}
        res["took_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return res


# ============================================================================================ batches
def plan_batches(con, ids: list[int], size: int, keep_families: bool = True, exclude_duplicates: bool = False,
                 order: str = "id") -> tuple[list[list[int]], dict]:
    """Split ids into ordered batches. Rules:
      * exclude_duplicates: only the first occurrence (lowest id) of each exact-duplicate group in the set is kept;
      * order: id | date (document date, oldest first) | thread (e-mail conversation, then date);
      * keep_families: a family (e-mail + attachments) is never split — a batch may end short of `size`, and a
        family larger than `size` becomes one oversized batch."""
    rows = {}
    for part in chunks(ids):
        for r in con.execute(
                f"SELECT i.id, COALESCE(i.family_id, i.id) AS fam, COALESCE(i.dup_of, i.id) AS canon, i.sha256, i.size, "
                f"COALESCE(i.doc_time, i.mtime) AS dt FROM items i WHERE i.id IN ({qmarks(len(part))})", part):
            rows[r["id"]] = r
    ids = [i for i in ids if i in rows]
    dropped = 0
    if exclude_duplicates:
        seen, kept = set(), []
        for i in sorted(ids):
            r = rows[i]
            keys = [("c", r["canon"])] + ([("s", r["sha256"])] if r["sha256"] and (r["size"] or 0) > 0 else [])
            if any(k in seen for k in keys):
                dropped += 1
                continue
            seen.update(keys)
            kept.append(i)
        ids = kept
    thread: dict[int, int] = {}
    if order == "thread":
        fams = list({rows[i]["fam"] for i in ids} | set(ids))
        for part in chunks(fams):
            for iid, tid in con.execute(f"SELECT item_id, thread_id FROM emails WHERE item_id IN ({qmarks(len(part))})", part):
                if tid is not None:
                    thread[iid] = tid
    big = float("inf")

    def key(i):
        r = rows[i]
        dt = r["dt"] if r["dt"] is not None else big
        if order == "date":
            return (dt, i)
        if order == "thread":
            t = thread.get(r["fam"], thread.get(i))
            return (0, t, dt, i) if t is not None else (1, 0, dt, i)
        return (i,)
    if keep_families:
        groups: dict[int, list[int]] = {}
        for i in ids:
            groups.setdefault(rows[i]["fam"], []).append(i)
        for f, g in groups.items():
            g.sort(key=lambda i: (i != f, i))
        # a family sorts by its parent document when present, else by its first member
        units = sorted(groups.values(), key=lambda g: key(g[0]))
    else:
        units = [[i] for i in sorted(ids, key=key)]
    batches: list[list[int]] = []
    cur: list[int] = []
    for u in units:
        if cur and len(cur) + len(u) > size:
            batches.append(cur)
            cur = []
        cur = cur + u
        if len(cur) >= size:
            batches.append(cur)
            cur = []
    if cur:
        batches.append(cur)
    return batches, {"documents": len(ids), "duplicates_excluded": dropped}


def _batch_out(con, r, stats: dict | None = None) -> dict:
    if stats is None:
        s = con.execute("SELECT COUNT(*), COUNT(reviewed_at), MAX(reviewed_at) FROM review_batch_items WHERE batch_id=?",
                        (r["id"],)).fetchone()
        stats = {"total": s[0], "reviewed": s[1], "last": s[2]}
    return {"id": r["id"], "name": r["name"], "source": jloads(r["source"], {}), "options": jloads(r["options"], {}),
            "reviewer": r["reviewer"], "status": r["status"], "checked_out_by": r["checked_out_by"],
            "checked_out_at": iso(r["checked_out_at"]), "created_at": iso(r["created_at"]), "created_by": r["created_by"],
            "completed_at": iso(r["completed_at"]), "total": stats["total"], "reviewed": stats["reviewed"],
            "last_activity": iso(stats.get("last"))}


@router.post("/cases/{c}/review/batches")
def create_batches(c: str, request: Request, body: dict = Body(...)):
    b = _dict(body)
    opts = _dict(b.get("options") or {}, "options")
    try:
        raw = b.get("size", opts.get("size"))
        size = 50 if raw is None else int(raw)
    except (TypeError, ValueError):
        _bad("size must be a number")
    if not 1 <= size <= 5000:
        _bad("size must be between 1 and 5000")
    order = opts.get("order") or "id"
    if order not in ("id", "date", "thread"):
        _bad("options.order must be id, date or thread")
    keep_fam = opts.get("keep_families", True) is not False
    excl_dup = bool(opts.get("exclude_duplicates"))
    excl_batched = bool(opts.get("exclude_batched"))
    reviewer = (str(b.get("reviewer")).strip()[:120] or None) if b.get("reviewer") else None
    prefix = str(b.get("name") or "Batch").strip()[:120] or "Batch"
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        ids = resolve_source(con, b.get("source") or {})    # read before taking the write lock (uses temp tables)
        _begin(case)
        ensure_fields(case)
        skipped = 0
        if excl_batched:
            inb = {r[0] for r in con.execute("SELECT DISTINCT item_id FROM review_batch_items")}
            skipped = sum(1 for i in ids if i in inb)
            ids = [i for i in ids if i not in inb]
        plan, info = plan_batches(con, ids, size, keep_fam, excl_dup, order)
        if not plan:
            _bad("No documents to batch (the source is empty, or everything is already batched / excluded)")
        if len(plan) > MAX_BATCHES:
            _bad(f"This would create {len(plan)} batches (maximum {MAX_BATCHES}); use a larger batch size")
        options = {"size": size, "keep_families": keep_fam, "exclude_duplicates": excl_dup, "order": order,
                   "exclude_batched": excl_batched}
        now = time.time()
        n0 = con.execute("SELECT COUNT(*) FROM review_batches WHERE name LIKE ?", (prefix.replace("%", "") + " %",)).fetchone()[0]
        out = []
        for k, members in enumerate(plan, 1):
            name = f"{prefix} {n0 + k:03d}"
            bid = con.execute("INSERT INTO review_batches(name, source, options, reviewer, created_at, created_by) "
                              "VALUES (?,?,?,?,?,?)", (name, json.dumps(b.get("source")), json.dumps(options), reviewer,
                                                       now, actor)).lastrowid
            con.executemany("INSERT INTO review_batch_items(batch_id, item_id, position) VALUES (?,?,?)",
                            [(bid, iid, p) for p, iid in enumerate(members)])
            case.audit("review.batch.create", actor, f"batch:{bid}", {
                "name": name, "documents": len(members), "source": b.get("source"), "options": options,
                "reviewer": reviewer})
            out.append(_batch_out(con, con.execute("SELECT * FROM review_batches WHERE id=?", (bid,)).fetchone()))
        return {"batches": out, "documents": info["documents"], "duplicates_excluded": info["duplicates_excluded"],
                "already_batched_skipped": skipped}


@router.get("/cases/{c}/review/batches")
def list_batches(c: str, request: Request, reviewer: str | None = None, status: str | None = None):
    with state_of(request).ro(c) as case:
        con = case.db
        stats = {r[0]: {"total": r[1], "reviewed": r[2], "last": r[3]} for r in con.execute(
            "SELECT batch_id, COUNT(*), COUNT(reviewed_at), MAX(reviewed_at) FROM review_batch_items GROUP BY batch_id")}
        out = []
        for r in con.execute("SELECT * FROM review_batches ORDER BY id"):
            if (reviewer and r["reviewer"] != reviewer) or (status and r["status"] != status):
                continue
            out.append(_batch_out(con, r, stats.get(r["id"], {"total": 0, "reviewed": 0, "last": None})))
        return out


def _need_batch(con, bid: int):
    r = con.execute("SELECT * FROM review_batches WHERE id=?", (bid,)).fetchone()
    if not r:
        _bad("Batch not found", 404)
    return r


@router.get("/cases/{c}/review/batches/{bid}")
def get_batch(c: str, bid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        out = _batch_out(con, _need_batch(con, bid))
        rows = con.execute("SELECT item_id, reviewed_at, reviewed_by FROM review_batch_items WHERE batch_id=? ORDER BY position",
                           (bid,)).fetchall()
        rev = {r[0]: r for r in rows}
        items = with_coding(con, [r[0] for r in rows])
        red = set()
        for part in chunks(list(rev)):
            red |= {r[0] for r in con.execute(f"SELECT DISTINCT item_id FROM review_redactions WHERE deleted_at IS NULL "
                                              f"AND item_id IN ({qmarks(len(part))})", part)}
        for it in items:
            r = rev[it["id"]]
            it["reviewed"] = r[1] is not None
            it["reviewed_at"] = iso(r[1])
            it["reviewed_by"] = r[2]
            it["has_redactions"] = it["id"] in red
        out["items"] = items
        return out


@router.put("/cases/{c}/review/batches/{bid}")
def update_batch(c: str, bid: int, request: Request, body: dict = Body(...)):
    b = _dict(body)
    with state_of(request).rw(c) as case:
        _begin(case)
        r = _need_batch(case.db, bid)
        sets, vals, detail = [], [], {}
        if "name" in b:
            name = str(b["name"] or "").strip()[:160]
            if not name:
                _bad("name must not be empty")
            sets.append("name=?"); vals.append(name); detail["name"] = name
        if "reviewer" in b:
            rv = str(b["reviewer"] or "").strip()[:120] or None
            sets.append("reviewer=?"); vals.append(rv); detail["reviewer"] = {"old": r["reviewer"], "new": rv}
        if "status" in b:
            if b["status"] not in STATUSES:
                _bad(f"status must be one of {', '.join(STATUSES)}")
            sets.append("status=?"); vals.append(b["status"]); detail["status"] = {"old": r["status"], "new": b["status"]}
            sets.append("completed_at=?"); vals.append(time.time() if b["status"] == "completed" else None)
            if b["status"] == "completed":
                sets += ["checked_out_by=NULL", "checked_out_at=NULL"]
        if sets:
            case.db.execute(f"UPDATE review_batches SET {', '.join(sets)} WHERE id=?", (*vals, bid))
            case.audit("review.batch.update", actor_of(request), f"batch:{bid}", detail)
        return _batch_out(case.db, _need_batch(case.db, bid))


@router.delete("/cases/{c}/review/batches/{bid}")
def delete_batch(c: str, bid: int, request: Request):
    with state_of(request).rw(c) as case:
        _begin(case)
        r = _need_batch(case.db, bid)
        n = case.db.execute("SELECT COUNT(*), COUNT(reviewed_at) FROM review_batch_items WHERE batch_id=?", (bid,)).fetchone()
        case.db.execute("DELETE FROM review_batch_items WHERE batch_id=?", (bid,))
        case.db.execute("DELETE FROM review_batches WHERE id=?", (bid,))
        case.audit("review.batch.delete", actor_of(request), f"batch:{bid}",
                   {"name": r["name"], "documents": n[0], "reviewed": n[1], "note": "coding and coding history are kept"})
        return {"ok": True}


@router.post("/cases/{c}/review/batches/{bid}/checkout")
def checkout_batch(c: str, bid: int, request: Request, body: dict = Body(default={})):
    b = _dict(body)
    who = str(b.get("reviewer") or actor_of(request) or "").strip()[:120]
    if not who:
        _bad("reviewer is required to check out a batch")
    with state_of(request).rw(c) as case:
        _begin(case)
        r = _need_batch(case.db, bid)
        if r["status"] == "completed":
            _bad("This batch is completed; re-open it before checking it out", 409)
        if r["checked_out_by"] and r["checked_out_by"] != who and not b.get("force"):
            _bad(f"Batch is checked out by {r['checked_out_by']}", 409)
        case.db.execute("UPDATE review_batches SET checked_out_by=?, checked_out_at=?, status='in_progress', "
                        "reviewer=COALESCE(reviewer, ?) WHERE id=?", (who, time.time(), who, bid))
        case.audit("review.batch.checkout", actor_of(request), f"batch:{bid}",
                   {"reviewer": who, "forced_from": r["checked_out_by"] if r["checked_out_by"] not in (None, who) else None})
        return _batch_out(case.db, _need_batch(case.db, bid))


@router.post("/cases/{c}/review/batches/{bid}/checkin")
def checkin_batch(c: str, bid: int, request: Request, body: dict = Body(default={})):
    b = _dict(body)
    with state_of(request).rw(c) as case:
        _begin(case)
        r = _need_batch(case.db, bid)
        done = bool(b.get("completed"))
        s = case.db.execute("SELECT COUNT(*), COUNT(reviewed_at) FROM review_batch_items WHERE batch_id=?", (bid,)).fetchone()
        if done and s[1] < s[0] and not b.get("force"):
            _bad(f"{s[0] - s[1]} documents in this batch are not reviewed yet", 409)
        if done:
            case.db.execute("UPDATE review_batches SET checked_out_by=NULL, checked_out_at=NULL, status='completed', "
                            "completed_at=? WHERE id=?", (time.time(), bid))
        else:
            case.db.execute("UPDATE review_batches SET checked_out_by=NULL, checked_out_at=NULL WHERE id=?", (bid,))
        case.audit("review.batch.checkin", actor_of(request), f"batch:{bid}",
                   {"by": r["checked_out_by"], "completed": done, "reviewed": s[1], "documents": s[0]})
        return _batch_out(case.db, _need_batch(case.db, bid))


@router.post("/cases/{c}/review/batches/{bid}/reviewed")
def set_reviewed(c: str, bid: int, request: Request, body: dict = Body(...)):
    b = _dict(body)
    ids = int_list(b.get("item_ids"))
    flag = b.get("reviewed", True) is not False
    with state_of(request).rw(c) as case:
        _begin(case)
        n = _mark_reviewed(case, bid, ids, flag, actor_of(request), time.time())
        case.audit("review.batch.reviewed", actor_of(request), f"batch:{bid}", {"item_ids": ids[:200], "reviewed": flag, "changed": n})
        return _batch_out(case.db, _need_batch(case.db, bid))


# ============================================================================================ dashboard
def productivity(con) -> list[dict]:
    """Per reviewer: documents coded directly, active hours and documents / hour from the coding history.
    Active time = sum of working sessions; a session ends after SESSION_GAP seconds without coding and the first
    document of each session is credited SESSION_MIN seconds."""
    ev: dict[str, list[tuple[float, int]]] = {}
    for actor, at, iid in con.execute("SELECT COALESCE(actor, ''), at, item_id FROM review_coding_history "
                                      "WHERE source='direct' ORDER BY at, id"):
        ev.setdefault(actor or "(unnamed)", []).append((at, iid))
    out = []
    for actor, rows in ev.items():
        secs, last, sessions = 0.0, None, 0
        for at, _ in rows:
            if last is None or at - last > SESSION_GAP:
                secs += SESSION_MIN
                sessions += 1
            else:
                secs += at - last
            last = at
        docs = len({i for _, i in rows})
        hours = secs / 3600
        out.append({"reviewer": actor, "documents": docs, "decisions": len(rows), "sessions": sessions,
                    "hours": round(hours, 3), "docs_per_hour": round(docs / hours, 1) if hours > 0 else None,
                    "first_activity": iso(rows[0][0]), "last_activity": iso(rows[-1][0])})
    out.sort(key=lambda r: -r["documents"])
    return out


@router.get("/cases/{c}/review/dashboard")
def dashboard(c: str, request: Request):
    st = state_of(request)
    _fields_ready(st, c)
    with st.ro(c) as case:
        con = case.db
        docs = con.execute(f"SELECT COUNT(*) FROM items WHERE is_dir=0 AND COALESCE(category,'') NOT IN "
                           f"({qmarks(len(NON_DOC_CATEGORIES))})", NON_DOC_CATEGORIES).fetchone()[0]
        coded = con.execute("SELECT COUNT(DISTINCT item_id) FROM review_coding").fetchone()[0]
        bi = con.execute("SELECT COUNT(DISTINCT item_id), COUNT(DISTINCT CASE WHEN reviewed_at IS NOT NULL THEN item_id END) "
                         "FROM review_batch_items").fetchone()
        bstat = {s: 0 for s in STATUSES}
        for s, n in con.execute("SELECT status, COUNT(*) FROM review_batches GROUP BY status"):
            bstat[s] = n
        fields = []
        for f in load_fields(con, include_inactive=False):
            if f["kind"] == "text":
                n = con.execute("SELECT COUNT(*) FROM review_coding WHERE field_id=?", (f["id"],)).fetchone()[0]
                fields.append(dict(f, counts=[{"value": "With note", "count": n}]))
                continue
            cnt: dict[str, int] = {}
            for (val,) in con.execute("SELECT value FROM review_coding WHERE field_id=?", (f["id"],)):
                v = jloads(val)
                for x in (v if isinstance(v, list) else ["Yes" if v is True else v]):
                    cnt[x] = cnt.get(x, 0) + 1
            order = f["choices"] or sorted(cnt)
            fields.append(dict(f, counts=[{"value": x, "count": cnt.get(x, 0)} for x in order]))
        prod = productivity(con)
        per: dict[str, dict] = {}
        for r in con.execute("SELECT b.reviewer, b.status, COUNT(bi.item_id), COUNT(bi.reviewed_at) FROM review_batches b "
                             "LEFT JOIN review_batch_items bi ON bi.batch_id=b.id GROUP BY b.id"):
            p = per.setdefault(r[0] or "(unassigned)", {"batches": 0, "completed": 0, "assigned": 0, "reviewed": 0})
            p["batches"] += 1
            p["completed"] += r[1] == "completed"
            p["assigned"] += r[2]
            p["reviewed"] += r[3]
        names = list(dict.fromkeys([p["reviewer"] for p in prod] + list(per)))
        pm = {p["reviewer"]: p for p in prod}
        reviewers = [dict({"reviewer": n, "documents": 0, "decisions": 0, "sessions": 0, "hours": 0, "docs_per_hour": None,
                           "first_activity": None, "last_activity": None}, **pm.get(n, {}),
                          **per.get(n, {"batches": 0, "completed": 0, "assigned": 0, "reviewed": 0})) for n in names]
        by_day = [{"day": d, "documents": n} for d, n in con.execute(
            "SELECT date(at, 'unixepoch') d, COUNT(DISTINCT item_id) FROM review_coding_history WHERE source='direct' "
            "GROUP BY d ORDER BY d DESC LIMIT 30")][::-1]
        return {"documents": docs, "coded": coded, "batched": bi[0], "reviewed": bi[1] or 0, "batches": bstat,
                "fields": fields, "reviewers": reviewers, "by_day": by_day,
                "redacted_documents": con.execute("SELECT COUNT(DISTINCT item_id) FROM review_redactions WHERE deleted_at IS NULL").fetchone()[0],
                "productions": con.execute("SELECT COUNT(*) FROM review_productions").fetchone()[0]}
