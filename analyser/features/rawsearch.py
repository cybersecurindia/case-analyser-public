"""RAW search of disk images (X-Ways / EnCase "physical / logical search") - API, job and storage.

Searches the BYTES of a disk-image evidence - the whole media, or chosen areas of chosen volumes (allocated,
unallocated, file slack, everything) and the media outside every partition - independently of the file index, for
literal terms in several encodings at once, regular expressions and hex patterns (engine: analyser/image/rawscan.py,
hit attribution: analyser/image/rawscan_map.py). Every hit is attributed to its volume, the owning file (allocated
or deleted entry, via data runs), its slack, unallocated space, file-system metadata or a partition gap.

  GET    /api/cases/{c}/rawsearch/sources                       disk-image evidence with volumes / areas / sizes
  POST   /api/cases/{c}/rawsearch/validate      {terms}          compiled search forms or 400 with the error
  POST   /api/cases/{c}/rawsearch/runs          {evidence_id, terms, scope, options}   start a search (job)
  GET    /api/cases/{c}/rawsearch/runs                          list of searches
  GET    /api/cases/{c}/rawsearch/runs/{rid}                    one search: parameters, statistics, counts, job
  DELETE /api/cases/{c}/rawsearch/runs/{rid}                    delete a search and its hits (audited)
  GET    /api/cases/{c}/rawsearch/runs/{rid}/hits?location=&term_idx=&encoding=&q=&page=&page_size=
  GET    /api/cases/{c}/rawsearch/runs/{rid}/export?format=csv|xlsx   download the hit list (audited)
  GET    /api/cases/{c}/rawsearch/hits/{hid}/context?radius=256 hex + text around the hit, read from the image
  POST   /api/cases/{c}/rawsearch/hits/{hid}/bookmark {title?, comment?, significance?, folder_id?}  -> finding
  POST   /api/cases/{c}/rawsearch/hits/{hid}/carve   {before?, after?}  carve around the hit (files under exports/)

Edition rules: a search writes case tables (rawsearch_runs / rawsearch_hits), so it is NOT available on read-only
(portable) cases - the read-only guard refuses every POST here (default-deny; nothing added to READ_ONLY_ALLOWED).
Listing, viewing hits, context and exports are GETs and stay available. The free reader edition may search cases
that are not read-only (examination, not processing). Evidence is only ever opened read-only.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api.state import actor_of, state_of
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case

router = APIRouter()

LOCATIONS = ("file", "resident", "deleted", "slack", "unallocated", "fs", "outside", "encrypted", "volume")
AREAS = ("all", "allocated", "unallocated", "slack")
CONTEXT = 256
PREVIEW = 48
MAX_HITS_LIMIT = 1_000_000
DEFAULT_MAX_HITS = 100_000
CARVE_MAX_WINDOW = 64 << 20


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


# ============================================================================================ helpers
def _image_row(con, ev_id: int) -> dict:
    if con.execute("SELECT 1 FROM evidence WHERE id=?", (ev_id,)).fetchone() is None:
        _bad(f"Evidence not found: {ev_id}", 404)
    try:
        r = con.execute("SELECT e.image_path, e.media_size, e.format, ev.label, ev.options FROM evidence_image e "
                        "JOIN evidence ev ON ev.id=e.evidence_id WHERE e.evidence_id=?", (ev_id,)).fetchone()
    except Exception:  # noqa: BLE001
        r = None
    if r is None:
        _bad(f"Evidence {ev_id} is not a disk image - raw search works on disk images only")
    try:
        opts = json.loads(r[4] or "{}") or {}
    except (TypeError, ValueError):
        opts = {}
    return {"image_path": r[0], "media_size": r[1], "format": r[2], "label": r[3],
            "passwords": list(opts.get("passwords") or []), "bitlocker_keys": list(opts.get("bitlocker_keys") or [])}


def _open(info: dict):
    from analyser.image import open_image
    p = info["image_path"]
    if not p or not os.path.isfile(p):
        _bad(f"The image file is not available at {p} - attach the evidence drive and try again", 409)
    return open_image(p, passwords=info["passwords"], bitlocker_keys=info["bitlocker_keys"])


def _printable(b: bytes, codec: str | None) -> str:
    try:
        s = b.decode(codec or "latin-1", "replace")
    except LookupError:
        s = b.decode("latin-1", "replace")
    return "".join(ch if (ch.isprintable() and ch != "\ufffd") else "·" for ch in s)


def _codec(enc: str) -> str:
    return {"UTF-8": "utf-8", "UTF-16LE": "utf-16-le", "UTF-16BE": "utf-16-be"}.get(enc, "latin-1")


def _align_text(b: bytes, enc: str, side: str) -> bytes:
    """Trim a context side so multi-byte decoding stays in step with the hit (UTF-16: whole code units)."""
    if enc.startswith("UTF-16") and len(b) % 2:
        return b[1:] if side == "before" else b[:-1]
    return b


def _run_out(r) -> dict:
    d = dict(r)
    for k in ("params", "variants", "stats"):
        try:
            d[k] = json.loads(d[k]) if d.get(k) else None
        except (TypeError, ValueError):
            pass
    return d


def _hit_out(r) -> dict:
    d = dict(r)
    d["sector"] = d["media_offset"] // 512 if d.get("media_offset") is not None else None
    return d


# ============================================================================================ sources
@router.get("/cases/{c}/rawsearch/sources")
def sources(c: str, request: Request):
    """Disk-image evidence of the case with volumes and the size of each searchable area (computed live)."""
    with state_of(request).ro(c) as case:
        try:
            rows = case.db.execute("SELECT e.evidence_id, ev.label, e.image_path, e.media_size, e.format, e.volumes "
                                   "FROM evidence_image e JOIN evidence ev ON ev.id=e.evidence_id "
                                   "ORDER BY e.evidence_id").fetchall()
        except Exception:  # noqa: BLE001
            rows = []
    out = []
    for r in rows:
        ev = {"evidence_id": r[0], "label": r[1], "image_path": r[2], "media_size": r[3], "format": r[4],
              "available": bool(r[2]) and os.path.isfile(r[2]), "volumes": [], "outside_bytes": None}
        if ev["available"]:
            try:
                with state_of(request).ro(c) as case:
                    info = _image_row(case.db, r[0])
                from analyser.image.rawscan import outside_ranges, scan_volumes
                img = _open(info)
                try:
                    ev["media_size"] = img.size
                    for v in scan_volumes(img):
                        ev["volumes"].append({"id": v.id, "name": v.display_name, "offset": v.offset,
                                              "size": v.size, "fs_type": v.fs_type, "encrypted": v.encrypted,
                                              "unlocked": v.unlocked, "error": v.error})
                    ev["outside_bytes"] = sum(e - s for s, e in outside_ranges(img))
                finally:
                    img.close()
            except HTTPException:
                raise
            except Exception as ex:  # noqa: BLE001
                ev["error"] = f"{type(ex).__name__}: {ex}"
        else:
            try:
                ev["volumes"] = json.loads(r[5] or "[]")
            except (TypeError, ValueError):
                ev["volumes"] = []
        out.append(ev)
    from analyser.image.rawscan import ENCODINGS
    return {"evidence": out, "areas": list(AREAS),
            "encodings": [{"id": k, "label": v[2]} for k, v in ENCODINGS.items()],
            "locations": list(LOCATIONS)}


# ============================================================================================ validation
def _check_terms(terms) -> dict:
    from analyser.image.rawscan import TermError, compile_terms
    if not isinstance(terms, list) or not terms:
        _bad("terms must be a non-empty list")
    try:
        comp = compile_terms(terms)
    except TermError as e:
        _bad(str(e))
    return comp


@router.post("/cases/{c}/rawsearch/validate")
def validate(c: str, request: Request, body: dict = Body(...)):
    comp = _check_terms((body or {}).get("terms"))
    return {"terms": comp["terms"], "variants": [v.to_dict() for v in comp["variants"]],
            "skipped": comp["skipped"], "overlap": comp["overlap"]}


def _check_scope(scope) -> dict:
    if not isinstance(scope, dict):
        scope = {"mode": "physical"}
    mode = scope.get("mode") or "physical"
    if mode not in ("physical", "areas"):
        _bad("scope.mode must be 'physical' or 'areas'")
    if mode == "physical":
        return {"mode": "physical"}
    vols = scope.get("volumes") or {}
    if not isinstance(vols, dict):
        _bad("scope.volumes must be an object {volume id: [areas]}")
    clean = {}
    for vid, areas in vols.items():
        if not isinstance(areas, list) or any(a not in AREAS for a in areas):
            _bad(f"scope.volumes.{vid}: areas must be a list of {', '.join(AREAS)}")
        if areas:
            clean[str(vid)] = sorted(set(areas), key=AREAS.index)
    if not clean and not scope.get("outside"):
        _bad("choose at least one volume area or 'outside partitions'")
    return {"mode": "areas", "volumes": clean, "outside": bool(scope.get("outside"))}


# ============================================================================================ runs
@router.post("/cases/{c}/rawsearch/runs")
def start_run(c: str, request: Request, body: dict = Body(...)):
    body = body or {}
    try:
        ev_id = int(body.get("evidence_id"))
    except (TypeError, ValueError):
        _bad("evidence_id is required")
    comp = _check_terms(body.get("terms"))
    scope = _check_scope(body.get("scope"))
    o = body.get("options") or {}
    try:
        max_hits = max(1, min(MAX_HITS_LIMIT, int(o.get("max_hits") or DEFAULT_MAX_HITS)))
        workers = max(0, min(16, int(o.get("workers") if o.get("workers") is not None else min(4, os.cpu_count() or 1))))
    except (TypeError, ValueError):
        _bad("options.max_hits / options.workers must be integers")
    options = {"max_hits": max_hits, "workers": workers, "fragments": bool(o.get("fragments", True))}
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        info = _image_row(case.db, ev_id)
        if not info["image_path"] or not os.path.isfile(info["image_path"]):
            _bad(f"The image file is not available at {info['image_path']} - attach the evidence drive first", 409)
        busy = case.db.execute("SELECT id FROM jobs WHERE kind='rawsearch' AND status IN ('queued','running') AND "
                               "json_extract(params, '$.evidence_id')=?", (ev_id,)).fetchone()
        if busy:
            _bad(f"A raw search (job #{busy[0]}) is still running on this evidence", 409)
        params = {"evidence_id": ev_id, "terms": comp["terms"], "scope": scope, "options": options}
        job_id = case.job_create("rawsearch", {"evidence_id": ev_id, "actor": actor})
        now = time.time()
        cur = case.db.execute("INSERT INTO rawsearch_runs(evidence_id, job_id, status, params, variants, engine, "
                              "image_path, image_size, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
                              (ev_id, job_id, "queued", json.dumps(params, ensure_ascii=False),
                               json.dumps([v.to_dict() for v in comp["variants"]]), _engine(),
                               info["image_path"], info["media_size"], now, actor))
        rid = cur.lastrowid
        case.audit("rawsearch.start", actor, f"rawsearch:{rid}", {"run_id": rid, "job_id": job_id, **params})
        case.db.commit()
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, rid, actor)
    return {"run_id": rid, "job_id": job_id}


def _engine() -> str:
    from analyser.image.rawscan import RAWSCAN_VERSION
    return f"rawscan {RAWSCAN_VERSION} ({TOOL_NAME} {TOOL_VERSION})"


@router.get("/cases/{c}/rawsearch/runs")
def list_runs(c: str, request: Request, evidence_id: int | None = None):
    with state_of(request).ro(c) as case:
        q = ("SELECT r.*, j.status AS job_status, j.done AS job_done, j.total AS job_total, j.message AS job_message, "
             "j.phase AS job_phase FROM rawsearch_runs r LEFT JOIN jobs j ON j.id=r.job_id")
        args = []
        if evidence_id is not None:
            q += " WHERE r.evidence_id=?"
            args.append(evidence_id)
        rows = case.db.execute(q + " ORDER BY r.id DESC", args).fetchall()
        return {"runs": [_run_out(r) for r in rows]}


def _run(con, rid: int):
    r = con.execute("SELECT r.*, j.status AS job_status, j.done AS job_done, j.total AS job_total, "
                    "j.message AS job_message, j.phase AS job_phase FROM rawsearch_runs r "
                    "LEFT JOIN jobs j ON j.id=r.job_id WHERE r.id=?", (rid,)).fetchone()
    if r is None:
        _bad(f"Raw search not found: {rid}", 404)
    return r


@router.get("/cases/{c}/rawsearch/runs/{rid}")
def get_run(c: str, rid: int, request: Request):
    with state_of(request).ro(c) as case:
        d = _run_out(_run(case.db, rid))
        con = case.db
        d["by_location"] = {k: n for k, n in con.execute(
            "SELECT location, COUNT(*) FROM rawsearch_hits WHERE run_id=? GROUP BY location", (rid,))}
        d["by_term"] = [{"term_idx": a, "term": b, "encoding": e, "hits": n} for a, b, e, n in con.execute(
            "SELECT term_idx, term, encoding, COUNT(*) FROM rawsearch_hits WHERE run_id=? "
            "GROUP BY term_idx, encoding ORDER BY term_idx, encoding", (rid,))]
        return d


@router.delete("/cases/{c}/rawsearch/runs/{rid}")
def delete_run(c: str, rid: int, request: Request):
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        r = _run(case.db, rid)
        if r["job_status"] in ("queued", "running"):
            _bad("Cancel the running search first", 409)
        n = case.db.execute("SELECT COUNT(*) FROM rawsearch_hits WHERE run_id=?", (rid,)).fetchone()[0]
        case.db.execute("DELETE FROM rawsearch_hits WHERE run_id=?", (rid,))
        case.db.execute("DELETE FROM rawsearch_runs WHERE id=?", (rid,))
        case.audit("rawsearch.delete", actor, f"rawsearch:{rid}", {"run_id": rid, "hits_deleted": n,
                                                                    "params": json.loads(r["params"])})
        case.db.commit()
    return {"ok": True, "deleted_hits": n}


# ============================================================================================ hits
def _hits_where(rid: int, location: str | None, term_idx: int | None, encoding: str | None, q: str | None):
    w, a = ["run_id=?"], [rid]
    if location:
        locs = [x for x in location.split(",") if x]
        bad = [x for x in locs if x not in LOCATIONS]
        if bad:
            _bad(f"unknown location {bad[0]!r}; expected {', '.join(LOCATIONS)}")
        w.append(f"location IN ({','.join('?' * len(locs))})")
        a += locs
    if term_idx is not None:
        w.append("term_idx=?")
        a.append(term_idx)
    if encoding:
        w.append("encoding=?")
        a.append(encoding)
    if q:
        w.append("(owner_path LIKE ? OR label LIKE ? OR preview_hit LIKE ?)")
        a += [f"%{q}%"] * 3
    return " AND ".join(w), a


@router.get("/cases/{c}/rawsearch/runs/{rid}/hits")
def list_hits(c: str, rid: int, request: Request, location: str | None = None, term_idx: int | None = None,
              encoding: str | None = None, q: str | None = None, page: int = 1, page_size: int = 200):
    page, page_size = max(1, page), max(1, min(1000, page_size))
    with state_of(request).ro(c) as case:
        _run(case.db, rid)
        where, args = _hits_where(rid, location, term_idx, encoding, q)
        total = case.db.execute(f"SELECT COUNT(*) FROM rawsearch_hits WHERE {where}", args).fetchone()[0]
        rows = case.db.execute(f"SELECT * FROM rawsearch_hits WHERE {where} ORDER BY id LIMIT ? OFFSET ?",
                               (*args, page_size, (page - 1) * page_size)).fetchall()
        return {"total": total, "page": page, "page_size": page_size, "hits": [_hit_out(r) for r in rows]}


def _hit(con, hid: int):
    r = con.execute("SELECT * FROM rawsearch_hits WHERE id=?", (hid,)).fetchone()
    if r is None:
        _bad(f"Raw search hit not found: {hid}", 404)
    return r


@router.get("/cases/{c}/rawsearch/hits/{hid}/context")
def hit_context(c: str, hid: int, request: Request, radius: int = CONTEXT):
    """Bytes around the hit, read from the image now (hex + text in the hit's encoding); ``verified`` tells whether
    the +-256-byte context still has the SHA-256 recorded at search time."""
    radius = max(16, min(4096, radius))
    with state_of(request).ro(c) as case:
        h = dict(_hit(case.db, hid))
        h.setdefault("junction_from", None)
        h.setdefault("junction_to", None)
        ev = case.db.execute("SELECT evidence_id FROM rawsearch_runs WHERE id=?", (h["run_id"],)).fetchone()[0]
        info = _image_row(case.db, ev)
    img = _open(info)
    try:
        from analyser.image.rawscan import source_of
        rf, size = source_of(img, h["source"])
        s = max(0, h["offset"] - radius)
        data = rf(s, min(size, h["offset"] + h["length"] + radius) - s)
        logical = None
        if h["fragmented"] and h["junction_from"] is not None:
            # text in logical (file) order: bytes up to the end of the first run, then the next run
            first = h["junction_from"] - h["offset"]
            logical = rf(s, h["junction_from"] - s) + rf(h["junction_to"], h["length"] - first + radius)
        verified = None
        if h["context_sha256"]:
            ctx = rf(h["context_start"], h["context_len"])
            verified = hashlib.sha256(ctx).hexdigest() == h["context_sha256"]
    finally:
        img.close()
    codec = _codec(h["encoding"])
    rel = h["offset"] - s
    tsrc = logical if logical is not None else data
    text = (_printable(_align_text(tsrc[:rel], h["encoding"], "before"), codec)
            + "[" + _printable(tsrc[rel:rel + h["length"]], codec) + "]"
            + _printable(_align_text(tsrc[rel + h["length"]:], h["encoding"], "after"), codec))
    phys_len = (h["junction_from"] - h["offset"]) if logical is not None else h["length"]
    out = {"hit": _hit_out(h), "start": s, "hex": data.hex(), "hit_start": rel, "hit_length": phys_len,
           "text": text, "text_order": "logical" if logical is not None else "physical", "encoding": h["encoding"],
           "verified": verified}
    if logical is not None:
        out["note"] = (f"Fragmented hit: the text is shown in file order (volume offset {h['junction_from']} continues "
                       f"at {h['junction_to']}); the hex view shows the physical bytes, highlighting the first run.")
    return out


# ============================================================================================ job
def run_job(case_path: str, job_id: int, rid: int, actor: str | None):
    from analyser.api import jobs as J
    from analyser.image.errors import OperationCancelled
    case = Case(case_path)
    img = None
    try:
        J._start(case, job_id, "plan")
        run = case.db.execute("SELECT * FROM rawsearch_runs WHERE id=?", (rid,)).fetchone()
        params = json.loads(run["params"])
        case.db.execute("UPDATE rawsearch_runs SET status='running' WHERE id=?", (rid,))
        case.db.commit()
        info = _image_row(case.db, params["evidence_id"])
        last = [0.0, False]

        def cancelled() -> bool:
            now = time.monotonic()
            if now - last[0] >= 0.5:
                last[0] = now
                last[1] = J._cancelled(case, job_id)
            return last[1]

        img = _open(info)
        res = search_image(img, params, passwords=info["passwords"], bitlocker_keys=info["bitlocker_keys"],
                           cancel=cancelled, progress=lambda d, t, ph=None: _progress(case, job_id, d, t, ph))
        _store(case, rid, params, res)
        st = res["stats"]
        case.db.execute("UPDATE rawsearch_runs SET status='done', stats=?, hit_count=?, truncated=?, finished_at=?, "
                        "message=? WHERE id=?",
                        (json.dumps(st, ensure_ascii=False), len(res["hits"]), int(bool(st.get("truncated"))),
                         time.time(), res["message"], rid))
        case.audit("rawsearch.run", actor, f"rawsearch:{rid}", {
            "run_id": rid, "evidence_id": params["evidence_id"], "image": info["image_path"],
            "terms": params["terms"], "scope": params["scope"], "options": params["options"],
            "hits": len(res["hits"]), "truncated": bool(st.get("truncated")), "bytes": st.get("bytes"),
            "seconds": st.get("seconds"), "engine": _engine(), "hits_sha256": res["hits_sha256"]})
        case.db.commit()
        case.job_update(job_id, status="done", phase="done", finished_at=time.time(), message=res["message"],
                        result={"run_id": rid, "hits": len(res["hits"]), "stats": st})
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        is_cancel = isinstance(exc, (OperationCancelled, J.Cancelled))
        try:
            case.db.execute("UPDATE rawsearch_runs SET status=?, finished_at=?, message=? WHERE id=?",
                            ("cancelled" if is_cancel else "failed", time.time(),
                             "Cancelled by user" if is_cancel else f"{type(exc).__name__}: {exc}"[:2000], rid))
            case.audit("rawsearch.cancel" if is_cancel else "rawsearch.fail", actor, f"rawsearch:{rid}",
                       {"run_id": rid, "error": None if is_cancel else str(exc)[:500]})
            case.db.commit()
        except Exception:  # noqa: BLE001
            pass
        if is_cancel:
            try:
                case.job_update(job_id, status="cancelled", phase="cancelled", message="Cancelled by user",
                                finished_at=time.time())
            except Exception:  # noqa: BLE001
                J._fail(case_path, job_id, J.Cancelled())
        else:
            J._fail(case_path, job_id, exc)
    finally:
        if img is not None:
            try:
                img.close()
            except Exception:  # noqa: BLE001
                pass
        case.close()


def _progress(case, job_id, done, total, phase=None):
    try:
        f = {"done": int(done), "total": int(total)}
        if phase:
            f["phase"] = phase
        mb = done / (1 << 20)
        f["message"] = (f"{phase or 'searching'}: {mb:,.0f} of {total / (1 << 20):,.0f} MiB" if total
                        else phase or "searching")
        case.job_update(job_id, **f)
    except Exception:  # noqa: BLE001 - progress must never break the search
        pass


def search_image(img, params: dict, *, passwords=(), bitlocker_keys=(), cancel=None, progress=None) -> dict:
    """Run a raw search on an opened image (no case access): plan -> scan -> attribute -> fragment junctions ->
    context. Returns {"hits": [dict], "stats", "message", "hits_sha256"} with hits in deterministic order."""
    from analyser.image import rawscan as R
    from analyser.image.rawscan_map import Locator, junction_hits
    opts = params.get("options") or {}
    terms = params["terms"]
    t0 = time.monotonic()
    plan = R.plan_ranges(img, params.get("scope") or {"mode": "physical"}, cancel=cancel)
    tick = [0.0]

    def prog(d, t):
        now = time.monotonic()
        if progress and (now - tick[0] >= 1.0 or d >= t):
            tick[0] = now
            progress(d, t, "searching")
    rep = R.scan(img, plan["ranges"], terms, workers=int(opts.get("workers") or 0), passwords=passwords,
                 bitlocker_keys=bitlocker_keys, progress=prog, cancel=cancel,
                 max_hits=int(opts.get("max_hits") or DEFAULT_MAX_HITS))
    st = rep["stats"]
    st["scan_seconds"] = st.pop("seconds")
    variants = rep["variants"]
    if progress:
        progress(0, 0, "locating hits")
    loc = Locator(img, cancel=cancel)
    hits = []
    for src, off, n, vi in rep["hits"]:
        r = loc.resolve(src, off, n)
        hits.append({"source": src, "offset": off, "length": n, "variant": vi, "fragmented": 0, **r})
    # fragment junctions: terms split across non-adjacent data runs of one file (logical search)
    nj = 0
    if opts.get("fragments", True):
        if progress:
            progress(0, 0, "searching fragment junctions")
        scope = params.get("scope") or {"mode": "physical"}
        for v in R.scan_volumes(img):
            if v.encrypted and not v.unlocked:
                continue
            if scope.get("mode") == "areas":
                areas = set((scope.get("volumes") or {}).get(v.id) or [])
                if not areas & {"all", "allocated", "unallocated"}:
                    continue
                inc_alloc = bool(areas & {"all", "allocated"})
                inc_del = bool(areas & {"all", "unallocated"})
            else:
                inc_alloc = inc_del = True
            try:
                vm = loc.vmap(v.id)
            except Exception:  # noqa: BLE001
                continue
            for jh in junction_hits(v, vm, variants, rep["overlap"], include_deleted=inc_del, cancel=cancel):
                if not inc_alloc and not jh["deleted"]:
                    continue
                r = loc.resolve(v.id, jh["offset"], 1)
                r.update(location="deleted" if jh["deleted"] else "file", owner_path=jh["path"],
                         owner_stream=jh["stream"], logical_offset=jh["logical_offset"],
                         label=(f"fragmented: crosses from volume offset {jh['junction']['from']} to "
                                f"{jh['junction']['to']} (data runs of {jh['path']})"), spans=None)
                hits.append({"source": v.id, "offset": jh["offset"], "length": jh["length"],
                             "variant": jh["variant"], "fragmented": 1, "junction": jh["junction"], **r})
                nj += 1
    if cancel and cancel():
        from analyser.image.errors import OperationCancelled
        raise OperationCancelled("raw search cancelled")
    # context (+-256 bytes) hash and short previews; fragmented hits are previewed in logical order
    if progress:
        progress(0, len(hits), "reading context")
    for i, h in enumerate(hits):
        v = variants[h["variant"]]
        h["term_idx"] = v.term_idx
        h["term"] = terms[v.term_idx]["term"]
        h["encoding"] = v.label
        rf, size = R.source_of(img, h["source"])
        cs = max(0, h["offset"] - CONTEXT)
        if h["fragmented"]:
            j = h["junction"]
            first = j["from"] - h["offset"]
            ctx = rf(cs, j["from"] - cs) + rf(j["to"], h["length"] - first + CONTEXT)
            hit_b = ctx[h["offset"] - cs:h["offset"] - cs + h["length"]]
            after = ctx[h["offset"] - cs + h["length"]:][:PREVIEW]
            h["context_start"], h["context_len"] = cs, j["from"] - cs
        else:
            ce = min(size, h["offset"] + h["length"] + CONTEXT)
            ctx = rf(cs, ce - cs)
            hit_b = ctx[h["offset"] - cs:h["offset"] - cs + h["length"]]
            after = ctx[h["offset"] - cs + h["length"]:][:PREVIEW]
            h["context_start"], h["context_len"] = cs, len(ctx)
            ctx_hash_src = ctx
        if h["fragmented"]:
            ctx_hash_src = rf(h["context_start"], h["context_len"])
        h["context_sha256"] = hashlib.sha256(ctx_hash_src).hexdigest()
        before = ctx[max(0, h["offset"] - cs - PREVIEW):h["offset"] - cs]
        codec = _codec(v.label) if v.label != "Hex" else "latin-1"
        h["preview_before"] = _printable(_align_text(before, v.label, "before"), codec)
        h["preview_hit"] = _printable(hit_b, codec) if v.label != "Hex" else hit_b.hex(" ")
        h["preview_after"] = _printable(_align_text(after, v.label, "after"), codec)
        if progress and i % 2000 == 0:
            progress(i, len(hits), "reading context")
    order = {}
    for src, _s, _e in plan["ranges"]:
        order.setdefault(src, len(order))
    hits.sort(key=lambda h: (h["media_offset"] if h["media_offset"] is not None else 1 << 62,
                             order.get(h["source"], 99), h["offset"], h["term_idx"], h["encoding"]))
    hh = hashlib.sha256()
    for h in hits:
        hh.update(f"{h['source']}\t{h['offset']}\t{h['length']}\t{h['term_idx']}\t{h['encoding']}\t"
                  f"{h['location']}\t{h.get('owner_path') or ''}\t{h['context_sha256']}\n".encode("utf-8"))
    by_loc: dict = {}
    for h in hits:
        by_loc[h["location"]] = by_loc.get(h["location"], 0) + 1
    st.update({"parts": plan["parts"], "skipped": rep["skipped"], "fragment_hits": nj, "by_location": by_loc,
               "seconds": round(time.monotonic() - t0, 3), "map_errors": {k: m.error for k, m in loc.maps.items()
                                                                           if m.error}})
    msg = (f"{len(hits):,} hit(s) in {st['bytes'] / (1 << 20):,.0f} MiB searched at "
           f"{st.get('mb_per_s') or 0:,.0f} MB/s" + (" - TRUNCATED at the hit limit" if st.get("truncated") else ""))
    return {"hits": hits, "stats": st, "message": msg, "hits_sha256": hh.hexdigest()}


def _ensure_columns(con) -> None:
    """Cases created by an early build of this feature lack the junction columns (CREATE TABLE IF NOT EXISTS does
    not add columns)."""
    have = {r[1] for r in con.execute("PRAGMA table_info(rawsearch_hits)")}
    for col in ("junction_from", "junction_to"):
        if col not in have:
            con.execute(f"ALTER TABLE rawsearch_hits ADD COLUMN {col} INTEGER")


def _store(case, rid: int, params: dict, res: dict):
    con = case.db
    _ensure_columns(con)
    ev = params["evidence_id"]
    items: dict = {}
    try:
        for iid, vid, p, stream in con.execute(
                "SELECT f.item_id, f.volume_id, f.fs_path, f.stream FROM fs_meta f JOIN items i ON i.id=f.item_id "
                "WHERE i.evidence_id=? AND i.archive_depth=0", (ev,)):
            items.setdefault((vid, p, stream or None), iid)
    except Exception:  # noqa: BLE001 - case without fs_meta
        items = {}
    rows = []
    for h in res["hits"]:
        iid = None
        if h.get("owner_path") and h.get("volume_id"):
            iid = items.get((h["volume_id"], h["owner_path"], h.get("owner_stream") or None)) or \
                items.get((h["volume_id"], h["owner_path"], None))
        h["owner_item_id"] = iid
        rows.append((rid, h["term_idx"], h["term"], h["encoding"], h["source"], h["offset"], h["length"],
                     h.get("media_offset"), h.get("volume_id"), h.get("volume_offset"), h.get("fs_type"),
                     h["location"], h.get("label"), h.get("owner_path"), h.get("owner_stream"), iid,
                     h.get("logical_offset"), h["fragmented"], (h.get("junction") or {}).get("from"),
                     (h.get("junction") or {}).get("to"), h.get("spans"), h["preview_before"],
                     h["preview_hit"], h["preview_after"], h["context_start"], h["context_len"], h["context_sha256"]))
    con.execute("DELETE FROM rawsearch_hits WHERE run_id=?", (rid,))
    con.executemany("INSERT INTO rawsearch_hits(run_id, term_idx, term, encoding, source, offset, length, "
                    "media_offset, volume_id, volume_offset, fs_type, location, label, owner_path, owner_stream, "
                    "owner_item_id, logical_offset, fragmented, junction_from, junction_to, spans, preview_before, "
                    "preview_hit, preview_after, context_start, context_len, context_sha256) VALUES "
                    "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


# ============================================================================================ export
EXPORT_COLS = [("id", "Hit ID", "int"), ("term", "Term", "text"), ("encoding", "Encoding", "text"),
               ("location", "Location", "text"), ("label", "Location detail", "long"),
               ("owner_path", "Owner path", "path"), ("owner_stream", "Stream", "text"),
               ("owner_item_id", "Item ID", "int"), ("logical_offset", "Offset in file", "int"),
               ("volume_id", "Volume", "text"), ("volume_offset", "Volume offset", "int"),
               ("media_offset", "Media offset", "int"), ("sector", "Sector (512)", "int"),
               ("length", "Length", "int"), ("fragmented", "Fragmented", "text"), ("spans", "Continues into", "text"),
               ("preview_before", "Before", "text"), ("preview_hit", "Hit", "text"),
               ("preview_after", "After", "text"), ("context_sha256", "Context SHA-256 (+-256 bytes)", "hash"),
               ("finding_id", "Finding", "int")]


@router.get("/cases/{c}/rawsearch/runs/{rid}/export")
def export_hits(c: str, rid: int, request: Request, format: str = "csv", location: str | None = None,
                term_idx: int | None = None, encoding: str | None = None, q: str | None = None):
    if format not in ("csv", "xlsx"):
        _bad("format must be csv or xlsx")
    st, actor = state_of(request), actor_of(request)
    with st.ro(c) as case:
        run = _run_out(_run(case.db, rid))
        where, args = _hits_where(rid, location, term_idx, encoding, q)
        rows = [_hit_out(r) for r in case.db.execute(f"SELECT * FROM rawsearch_hits WHERE {where} ORDER BY id",
                                                     args)]
        ev = case.db.execute("SELECT label FROM evidence WHERE id=?", (run["evidence_id"],)).fetchone()
        ci = {r[0]: r[1] for r in case.db.execute("SELECT key, value FROM case_info")}
    filters = {k: v for k, v in (("location", location), ("term_idx", term_idx), ("encoding", encoding), ("q", q))
               if v not in (None, "")}
    meta = [("Export", "Raw search hits"), ("Case", ci.get("name")), ("Tool", f"{TOOL_NAME} {TOOL_VERSION}"),
            ("Engine", run.get("engine")), ("Raw search", f"#{rid}"),
            ("Evidence", f"{run['evidence_id']} {ev[0] if ev else ''}"), ("Image", run.get("image_path")),
            ("Terms / scope / options", json.dumps(run["params"], ensure_ascii=False, sort_keys=True)),
            ("Filters", json.dumps(filters, ensure_ascii=False, sort_keys=True)), ("Rows", len(rows)),
            ("Searched at (UTC)", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(run["created_at"]))),
            ("Note", "Offsets are byte offsets; sector = media offset // 512. Context SHA-256 lets anyone re-read the "
                     "+-256 bytes around a hit from the image and confirm them.")]
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        for k, v in meta:
            w.writerow([f"# {k}", v])
        w.writerow([c_[1] for c_ in EXPORT_COLS])
        for r in rows:
            w.writerow([_csv_safe(r.get(k)) for k, _l, _t in EXPORT_COLS])
        data = buf.getvalue().encode("utf-8-sig")
        media = "text/csv; charset=utf-8"
    else:
        from .xlsx_export import Book, col
        book = Book(__import__("datetime").timezone.utc, "UTC")
        sh = book.sheet("Raw search hits", [col(k, label, t) for k, label, t in EXPORT_COLS])
        for r in rows:
            sh.append([("Yes" if r.get(k) else "No") if k == "fragmented" else r.get(k) for k, _l, _t in EXPORT_COLS])
        book.write_source(meta)
        out = io.BytesIO()
        book.save(out)
        data = out.getvalue()
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    sha = hashlib.sha256(data).hexdigest()
    name = f"rawsearch-{rid}.{format}"
    with st.rw(c) as case:
        case.audit("rawsearch.export", actor, f"rawsearch:{rid}", {"run_id": rid, "format": format, "rows": len(rows),
                                                                    "filters": filters, "sha256": sha,
                                                                    "bytes": len(data)})
        case.db.commit()
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"',
                                                     "X-Content-SHA256": sha})


def _csv_safe(v):
    if v is None:
        return ""
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not isinstance(v, (int, float)) else s


# ============================================================================================ bookmark
def _describe(h, run) -> str:
    parts = [f"Raw search #{h['run_id']} hit #{h['id']}: term \u201c{h['term']}\u201d ({h['encoding']}), "
             f"{h['length']} bytes"]
    if h["media_offset"] is not None:
        parts.append(f"media offset {h['media_offset']} (0x{h['media_offset']:X}), sector {h['media_offset'] // 512}")
    if h["volume_id"]:
        parts.append(f"volume {h['volume_id']} offset {h['volume_offset']}")
    parts.append(f"location: {h['location']}" + (f" - {h['label']}" if h["label"] else ""))
    if h["owner_path"]:
        parts.append(f"owner: {h['owner_path']}" + (f":{h['owner_stream']}" if h["owner_stream"] else "")
                     + (f" at file offset {h['logical_offset']}" if h["logical_offset"] is not None else ""))
    parts.append(f"context SHA-256 (bytes {h['context_start']}..{h['context_start'] + h['context_len'] - 1} of "
                 f"{h['source']}): {h['context_sha256']}")
    parts.append(f"image: {run['image_path']}")
    return "; ".join(parts)


@router.post("/cases/{c}/rawsearch/hits/{hid}/bookmark")
def bookmark_hit(c: str, hid: int, request: Request, body: dict | None = Body(None)):
    from . import findings as F
    from .linking import compute_auto_links
    body = body or {}
    st, actor = state_of(request), actor_of(request)
    now = time.time()
    significance = F._significance(body.get("significance") or "supporting")
    folder_id = F._opt_id(body, "folder_id")
    with st.ro(c) as case, F.snapshot(case.db):
        con = case.db
        h = _hit(con, hid)
        run = _run(con, h["run_id"])
        if h["finding_id"]:
            _bad(f"Hit {hid} is already bookmarked (finding {h['finding_id']})", 409)
        iid = h["owner_item_id"]
        target_note = None
        if iid is None:
            r = con.execute("SELECT id FROM items WHERE evidence_id=? AND parent_id IS NULL ORDER BY id LIMIT 1",
                            (run["evidence_id"],)).fetchone()
            if r is None:
                _bad("This evidence has no indexed items to attach the bookmark to; process the image first", 409)
            iid = r[0]
            target_note = "no indexed item owns these bytes; the finding is attached to the evidence root"
        if folder_id is not None:
            F._require_folder(con, folder_id)
        it = F._item(con, iid)
        desc = _describe(h, run)
        prov = F.provenance(con, it, now, locator=desc)
        prov["raw_hit"] = {k: h[k] for k in ("id", "run_id", "term", "encoding", "source", "offset", "length",
                                             "media_offset", "volume_id", "volume_offset", "location", "label",
                                             "owner_path", "owner_stream", "logical_offset", "fragmented",
                                             "context_start", "context_len", "context_sha256")}
        prov["raw_hit"]["image_path"] = run["image_path"]
        if target_note:
            prov["raw_hit"]["note"] = target_note
        t = {"target_kind": "item", "item_id": iid, "artifact_id": None, "entity_id": None, "excerpt": None,
             "provenance": prov}
        links = compute_auto_links(con, t)
    loc = h["media_offset"] if h["media_offset"] is not None else h["offset"]
    title = F._text(body.get("title"), "title", F.TITLE_MAX) or \
        f"Raw hit \u201c{h['term']}\u201d at 0x{loc:X} ({h['location']})"[:F.TITLE_MAX]
    comment = F._text(body.get("comment"), "comment", F.COMMENT_MAX) or ""
    comment = (comment + "\n\n" if comment else "") + desc
    with st.rw(c) as case:
        con = case.db
        F._begin(case)
        if con.execute("SELECT finding_id FROM rawsearch_hits WHERE id=?", (hid,)).fetchone()[0]:
            con.rollback()
            _bad(f"Hit {hid} is already bookmarked", 409)
        pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM findings WHERE folder_id IS ?",
                          (folder_id,)).fetchone()[0]
        fid = F.alloc_ids(con, "findings")
        con.execute(
            "INSERT INTO findings(id, folder_id, position, title, comment, significance, target_kind, item_id, "
            "artifact_id, entity_id, excerpt, provenance, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, folder_id, pos, title, comment, significance, "item", iid, None, None, None,
             json.dumps(prov, ensure_ascii=False), now, actor))
        F._insert_links(con, fid, links, now)
        con.execute("UPDATE rawsearch_hits SET finding_id=? WHERE id=?", (fid, hid))
        case.audit("finding.create", actor, f"finding:{fid}", {
            "id": fid, "folder_id": folder_id, "position": pos, "title": title, "significance": significance,
            "target_kind": "item", "item_id": iid, "item_sha256": prov.get("sha256"),
            "comment_sha256": hashlib.sha256(comment.encode("utf-8")).hexdigest(), "raw_hit": prov["raw_hit"]})
        case.audit("rawsearch.bookmark", actor, f"rawsearch_hit:{hid}", {"hit_id": hid, "run_id": h["run_id"],
                                                                         "finding_id": fid})
    with st.ro(c) as case, F.snapshot(case.db):
        return F.get_finding(case.db, fid)


# ============================================================================================ carve around hit
@router.post("/cases/{c}/rawsearch/hits/{hid}/carve")
def carve_around(c: str, hid: int, request: Request, body: dict | None = Body(None)):
    """Read a window around the hit, look for carvable objects (the file carving signatures) that cover the hit, and
    save the window and every covering object under <case>/exports/rawsearch/ (SHA-256 recorded and audited)."""
    body = body or {}
    try:
        before = max(0, min(CARVE_MAX_WINDOW, int(body.get("before") if body.get("before") is not None else 1 << 20)))
        after = max(1, min(CARVE_MAX_WINDOW, int(body.get("after") if body.get("after") is not None else 4 << 20)))
    except (TypeError, ValueError):
        _bad("before / after must be integers (bytes)")
    st, actor = state_of(request), actor_of(request)
    with st.ro(c) as case:
        h = dict(_hit(case.db, hid))
        run = _run(case.db, h["run_id"])
        info = _image_row(case.db, run["evidence_id"])
        out_dir = os.path.join(case.path, "exports", "rawsearch")
    img = _open(info)
    try:
        from analyser.image.carve import carve_ranges
        from analyser.image.rawscan import source_of
        rf, size = source_of(img, h["source"])
        ws = max(0, (h["offset"] - before) // 512 * 512)
        we = min(size, h["offset"] + h["length"] + after)
        rep = carve_ranges(rf, size, [(ws, we - ws)], {"alignment": 512, "fragments": False})
        window = rf(ws, we - ws)
        os.makedirs(out_dir, exist_ok=True)
        saved = []
        wname = f"hit{hid}-{h['source']}-{ws}-{we - ws}.bin"
        with open(os.path.join(out_dir, wname), "wb") as f:
            f.write(window)
        saved.append({"file": f"rawsearch/{wname}", "kind": "window", "source": h["source"], "offset": ws,
                      "length": we - ws, "sha256": hashlib.sha256(window).hexdigest()})
        covering = []
        for fobj in rep["files"]:
            o, n = int(fobj["offset"]), int(fobj["length"])
            if fobj.get("runs"):
                continue
            if o <= h["offset"] < o + n:
                data = rf(o, n)
                name = f"hit{hid}-carved-{o}.{fobj.get('ext') or fobj['type']}"
                with open(os.path.join(out_dir, name), "wb") as f:
                    f.write(data)
                rec = {"file": f"rawsearch/{name}", "kind": "carved", "type": fobj["type"], "offset": o, "length": n,
                       "validation": fobj.get("validation"), "sha256": hashlib.sha256(data).hexdigest(),
                       "hit_offset_in_object": h["offset"] - o}
                covering.append(rec)
                saved.append(rec)
    finally:
        img.close()
    res = {"hit_id": hid, "window": {"source": h["source"], "start": ws, "end": we}, "found": len(rep["files"]),
           "covering": covering, "saved": saved,
           "note": "Carved objects are reconstructed from contiguous bytes starting at a known file signature; "
                   "validate them before relying on their content."}
    with st.rw(c) as case:
        case.audit("rawsearch.carve", actor, f"rawsearch_hit:{hid}", res)
        case.db.commit()
    return res
