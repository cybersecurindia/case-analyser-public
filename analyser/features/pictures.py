"""Picture intelligence: perceptual fingerprints, similar-picture search, look-alike groups, picture kinds.

Everything this module stores is DERIVED from the pixels of a picture (table ``picture_fp``,
analyser/core/schema_pictures.sql); original items are never modified. Fingerprints are computed at ingest by the
workers (analyser/extract/picture_intel.py via media.py) and, for cases ingested earlier, by the index job.

  GET  /api/cases/{c}/pictures/status
       -> {pictures, indexed, pending, kinds: {photo..}, qr, groups, grouped, with_gps, cameras: [{name, count}],
           ai: {onnxruntime, tags: {available..}, faces: {available..}, tagged, faces_checked}, job: Job | null}
  POST /api/cases/{c}/pictures/index   {reindex?: bool, ai?: bool}   -> {job_id}     (job kind 'picture_index')
       fingerprints pictures that have none (all with reindex), classifies, rebuilds look-alike groups and,
       with ai=true and the optional models installed, runs the AI tagger / face detector.
  GET  /api/cases/{c}/pictures?category=&has_gps=&camera=&min_size=&group=&qr=&faces=&ai_tag=&custodian=&q=
                              &sort=id|taken|name|size|confidence&dir=asc|desc&page=&page_size=
       -> {total, page, page_size, counts: {all, photo, .., unindexed, qr}, items: Picture[]}
       category = photo|screenshot|document|graphic|meme|other|unindexed|qr ; min_size = shorter side in pixels.
  GET  /api/cases/{c}/pictures/similar?item_id=&max_distance=10&limit=100   -> {query, max_distance, total, items: Match[]}
  POST /api/cases/{c}/pictures/search-by-image   multipart: file, max_distance?, limit?
       -> {query: {name, size, sha256, width, height, phash, dhash}, exact: [...item ids with the same SHA-256], ...Match[]}
       The uploaded picture is fingerprinted in memory and NOT stored; the search is audited with its SHA-256.
  GET  /api/cases/{c}/pictures/groups?page=&page_size=&members=12   -> {total, page, page_size, groups: Group[]}
  GET  /api/cases/{c}/pictures/item/{item_id}   -> Picture + {fingerprint: {...}, feats: {...}}

  Picture = {item: ItemSummary, sha256, indexed, derived: true, kind, kind_label, confidence, method, reasons[],
             has_qr, group_id, group_size, width, height, camera, has_gps, source, ai_tags[] | null, faces | null,
             face_boxes[] | null}
  Match   = Picture + {distance (pHash bits of 64), dhash_distance, colour_similarity (0..1),
                       match: 'identical file' | 'whole' | 'crop', score (0..1)}
  Group   = {group_id, size, distinct_files, kinds: {..}, members: Picture[] (first N, each with distance to the
             group's first picture)}

Distances are Hamming distances between 64-bit perceptual hashes: 0-4 re-encoded/resized copies, up to ~10 edited
(brightness, light crop), ~32 unrelated. A match is a lead to verify by eye, not proof of identity. Picture kinds
are rule based ("heuristic-v1") and carry the rules that fired. No nudity/CSAM classification is attempted:
known illegal material is identified with hash sets (analyser/features/hashsets.py).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile

from analyser.api import jobs as case_jobs
from analyser.api.items import summaries
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, jloads, qmarks
from analyser.core.case import Case
from analyser.extract import picture_intel as PI

router = APIRouter()

DEFAULT_DISTANCE = 10
MAX_DISTANCE = 20
GROUP_DISTANCE = 7            # whole-picture pHash bits for look-alike groups (exactly covered by the band index)
GROUP_CROP_DISTANCE = 6
CROP_EXHAUSTIVE = 60_000      # up to this many distinct fingerprints crop pairs are searched exhaustively
MAX_UPLOAD = 64 * 1024 * 1024
MAX_NATIVE = 256 * 1024 * 1024
_COLS = ("item_id", "algo", "source", "phash", "dhash", "phash_c1", "phash_c2", "hist", "width", "height", "feats",
         "kind", "confidence", "method", "reasons", "has_qr", "group_id", "ai_tags", "faces", "face_boxes",
         "ai_model", "camera", "has_gps", "indexed_at")
_EXTRA_COLS = {"camera": "TEXT", "has_gps": "INTEGER NOT NULL DEFAULT 0"}
_MASK = 0xFFFFFFFFFFFFFFFF


# ======================================================================= storage
def ensure_columns(con) -> None:
    """Add columns introduced after a case's picture_fp table was first created (idempotent)."""
    have = {r[1] for r in con.execute("PRAGMA table_info(picture_fp)")}
    if not have:
        return
    for col, decl in _EXTRA_COLS.items():
        if col not in have:
            con.execute(f"ALTER TABLE picture_fp ADD COLUMN {col} {decl}")


def store_fingerprint(con, item_id: int, fp: dict, source: str = "native") -> None:
    """Insert/replace one fingerprint row (called by ingest for every picture, and by the index job)."""
    feats = fp.get("feats") or {}
    con.execute(
        "INSERT OR REPLACE INTO picture_fp(item_id, algo, source, phash, dhash, phash_c1, phash_c2, hist, width, "
        "height, feats, has_qr, indexed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (item_id, fp.get("algo", PI.ALGO), source, fp["phash"], fp["dhash"], fp.get("phash_c1"), fp.get("phash_c2"),
         bytes.fromhex(fp["hist"]) if fp.get("hist") else None, fp.get("width"), fp.get("height"),
         json.dumps(feats, separators=(",", ":")), 1 if (feats.get("qr") or 0) >= 3 else 0, time.time()))


def _camera_of(meta: dict) -> str | None:
    ex = (meta or {}).get("exif") or {}
    make, model = str(ex.get("Make") or "").strip(), str(ex.get("Model") or "").strip()
    if not make and not model:
        return None
    if make and model.lower().startswith(make.lower().split()[0]):
        return model
    return f"{make} {model}".strip()


def classify_pending(con, only_missing: bool = True, progress=None) -> int:
    """Set kind/confidence/reasons (+ camera, has_gps copied from the item's EXIF) for fingerprint rows."""
    ensure_columns(con)
    where = "WHERE p.kind IS NULL" if only_missing else ""
    rows = con.execute(
        f"SELECT p.item_id, p.feats, i.name, i.text_len, i.meta FROM picture_fp p JOIN items i ON i.id = p.item_id "
        f"{where}").fetchall()
    n = 0
    for part in chunks(rows, 500):
        upd = []
        for iid, feats, name, text_len, meta in part:
            m = jloads(meta, {}) or {}
            f = jloads(feats, {}) or {}
            cam = _camera_of(m)
            gps = bool(m.get("gps"))
            kind, conf, why = PI.classify(f, {"camera": bool(cam), "gps": gps, "name": name,
                                              "text_len": text_len or 0, "ocr": bool(m.get("ocr"))})
            upd.append((kind, conf, PI.METHOD, json.dumps(why), cam, 1 if gps else 0, iid))
        con.executemany("UPDATE picture_fp SET kind=?, confidence=?, method=?, reasons=?, camera=?, has_gps=? "
                        "WHERE item_id=?", upd)
        n += len(upd)
        if progress:
            progress(n, len(rows))
    return n


# ======================================================================= in-memory index (similar search)
class PictureIndex:
    """All fingerprints of a case as integer arrays. A query is a linear scan with int.bit_count()
    (about 15 ms per 200,000 hashes per comparison) - simpler and, at this size, faster than a BK-tree in Python,
    whose pruning is weak at the radii used here (8-12 of 64 bits)."""

    def __init__(self, con):
        self.ids, self.ph, self.c1, self.c2 = [], [], [], []
        for iid, ph, c1, c2 in con.execute("SELECT item_id, phash, phash_c1, phash_c2 FROM picture_fp ORDER BY item_id"):
            self.ids.append(iid)
            p = int(ph, 16)
            self.ph.append(p)
            self.c1.append(int(c1, 16) if c1 else p)
            self.c2.append(int(c2, 16) if c2 else p)

    def search(self, q: dict, max_distance: int) -> dict[int, tuple[int, str]]:
        """item_id -> (best distance, 'whole' | 'crop') for every picture within max_distance."""
        qp = int(q["phash"], 16)
        d = max_distance
        out: dict[int, tuple[int, str]] = {}
        ids = self.ids
        for i, x in enumerate(self.ph):
            n = (x ^ qp).bit_count()
            if n <= d:
                out[ids[i]] = (n, "whole")
        scans = [(qp, self.c1), (qp, self.c2)]
        for k in ("phash_c1", "phash_c2"):
            if q.get(k):
                scans.append((int(q[k], 16), self.ph))
        for qv, arr in scans:
            for i, x in enumerate(arr):
                n = (x ^ qv).bit_count()
                if n <= d:
                    cur = out.get(ids[i])
                    if cur is None or n < cur[0]:
                        out[ids[i]] = (n, "crop")
        return out


_INDEX: dict[str, tuple[tuple, PictureIndex]] = {}
_INDEX_LOCK = threading.Lock()


def get_index(case) -> PictureIndex:
    sig = tuple(case.db.execute("SELECT COUNT(*), MAX(indexed_at), MAX(item_id) FROM picture_fp").fetchone())
    with _INDEX_LOCK:
        hit = _INDEX.get(case.path)
        if hit and hit[0] == sig:
            return hit[1]
    idx = PictureIndex(case.db)
    with _INDEX_LOCK:
        if len(_INDEX) > 8:
            _INDEX.clear()
        _INDEX[case.path] = (sig, idx)
    return idx


# ======================================================================= look-alike groups
def build_groups(con, progress=None, cancelled=None) -> dict:
    """Recompute picture_fp.group_id for the whole case (union of look-alike pairs). Returns stats."""
    rows = con.execute(
        "SELECT p.item_id, p.phash, p.dhash, p.phash_c1, p.phash_c2, p.hist, p.feats, i.sha256 "
        "FROM picture_fp p JOIN items i ON i.id = p.item_id ORDER BY p.item_id").fetchall()
    # nodes = distinct fingerprints (exact copies of a file collapse into one node)
    nodes: dict[tuple, int] = {}
    node_ids: list[list[int]] = []
    info: list[tuple] = []
    for iid, ph, dh, c1, c2, hist, feats, sha in rows:
        key = (ph, dh, c1, c2)
        n = nodes.get(key)
        if n is None:
            n = nodes[key] = len(node_ids)
            node_ids.append([])
            f = jloads(feats, {}) or {}
            p = int(ph, 16)
            info.append((p, int(dh, 16), int(c1, 16) if c1 else p, int(c2, 16) if c2 else p, hist or b"",
                         float(f.get("std", 99.0)) < 6.0))
        node_ids[n].append(iid)
    parent = list(range(len(info)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    buckets: dict[int, list[int]] = {}
    for n, t in enumerate(info):
        if t[5]:
            continue                       # featureless pictures (blank, plain colour) hash alike by accident
        p = t[0]
        for b in range(4):
            buckets.setdefault((b << 16) | ((p >> (16 * b)) & 0xFFFF), []).append(n)
    # Whole-picture pairs: every band exact or with one bit flipped -> all pairs within GROUP_DISTANCE are found.
    # Crop pairs: the same probing up to CROP_EXHAUSTIVE fingerprints; above that exact bands only (every pair
    # within 3 bits, most up to 6) to keep the job time linear. "Find similar" is always exhaustive.
    flips = [0] + [1 << k for k in range(16)]
    crop_flips = flips if len(info) <= CROP_EXHAUSTIVE else [0]
    get = buckets.get
    hsim = PI.hist_similarity
    pairs = 0
    for n, t in enumerate(info):
        if cancelled and n % 2000 == 0 and cancelled():
            raise case_jobs.Cancelled()
        if progress and n % 5000 == 0:
            progress(n, len(info))
        if t[5]:
            continue
        p, dh, hist = t[0], t[1], t[4]
        for b in range(4):
            base, band = b << 16, (p >> (16 * b)) & 0xFFFF
            for fl in flips:
                lst = get(base | (band ^ fl))
                if lst is None:
                    continue
                for m in lst:
                    if m <= n:
                        continue
                    o = info[m]
                    if (o[0] ^ p).bit_count() <= GROUP_DISTANCE and (
                            (o[1] ^ dh).bit_count() <= 16 or hsim(hist, o[4]) >= 0.90):
                        ra, rb = find(n), find(m)
                        if ra != rb:
                            parent[max(ra, rb)] = min(ra, rb)
                            pairs += 1
        for qv in (t[2], t[3]):
            for b in range(4):
                base, band = b << 16, (qv >> (16 * b)) & 0xFFFF
                for fl in crop_flips:
                    lst = get(base | (band ^ fl))
                    if lst is None:
                        continue
                    for m in lst:
                        if m == n:
                            continue
                        o = info[m]
                        if (o[0] ^ qv).bit_count() <= GROUP_CROP_DISTANCE and hsim(hist, o[4]) >= 0.80:
                            ra, rb = find(n), find(m)
                            if ra != rb:
                                parent[max(ra, rb)] = min(ra, rb)
                                pairs += 1
    comps: dict[int, list[int]] = {}
    for n in range(len(info)):
        comps.setdefault(find(n), []).append(n)
    sha_of = {r[0]: r[7] for r in rows}
    con.execute("UPDATE picture_fp SET group_id=NULL WHERE group_id IS NOT NULL")
    groups = grouped = 0
    for members in comps.values():
        ids = sorted(i for n in members for i in node_ids[n])
        if len(ids) < 2 or len({sha_of[i] for i in ids}) < 2:
            continue                       # byte-identical copies only: that is plain de-duplication, not a look-alike
        gid = ids[0]
        for part in chunks(ids, 500):
            con.execute(f"UPDATE picture_fp SET group_id=? WHERE item_id IN ({qmarks(len(part))})", [gid, *part])
        groups += 1
        grouped += len(ids)
    return {"groups": groups, "grouped": grouped, "fingerprints": len(info)}


# ======================================================================= index job
def _read_picture(case, row) -> tuple[bytes | None, str]:
    """Bytes to fingerprint for an item: the native from the case store, else its stored thumbnail."""
    iid, sha, stored, thumb, size = row
    if stored and sha and (size or 0) <= MAX_NATIVE:
        try:
            return case.cas.read(sha), "native"
        except Exception:  # noqa: BLE001
            pass
    if thumb:
        try:
            return case.cas.read(thumb), "thumbnail"
        except Exception:  # noqa: BLE001
            pass
    return None, "missing"


def _fp_task(args):
    iid, data, source, meta = args
    try:
        fp = PI.fingerprint_bytes(data)
        f = fp.get("feats") or {}
        if source == "thumbnail":           # measurements describe the thumbnail; keep the original's facts
            m = meta or {}
            if m.get("width") and m.get("height"):
                fp["width"], fp["height"] = m["width"], m["height"]
                if (m.get("exif") or {}).get("Orientation") in (5, 6, 7, 8):
                    fp["width"], fp["height"] = fp["height"], fp["width"]
                f["w"], f["h"] = fp["width"], fp["height"]
            if m.get("format"):
                f["format"] = m["format"]
        return iid, fp, source, None
    except Exception as e:  # noqa: BLE001
        return iid, None, source, f"{type(e).__name__}: {e}"


def index_case(case, reindex: bool = False, ai: bool = False, progress=None, cancelled=None, set_phase=None) -> dict:
    con = case.db
    ensure_columns(con)
    stats = {"fingerprinted": 0, "from_thumbnail": 0, "failed": 0, "no_content": 0}
    cond = "" if reindex else f"AND (p.item_id IS NULL OR p.algo <> {int(PI.ALGO)})"
    todo = con.execute(
        "SELECT i.id, i.sha256, i.stored, i.thumb_sha256, i.size, i.meta FROM items i "
        f"LEFT JOIN picture_fp p ON p.item_id = i.id WHERE i.category='Picture' AND i.is_dir=0 {cond} ORDER BY i.id"
    ).fetchall()
    total = len(todo)
    if set_phase:
        set_phase("fingerprint", total)
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, min(6, (os.cpu_count() or 2) - 1))) as pool:
        for part in chunks(todo, 64):
            if cancelled and cancelled():
                raise case_jobs.Cancelled()
            tasks = []
            for r in part:
                data, source = _read_picture(case, r[:5])
                if data is None:
                    stats["no_content"] += 1
                    continue
                tasks.append((r[0], data, source, jloads(r[5], {}) if source == "thumbnail" else None))
            for iid, fp, source, err in pool.map(_fp_task, tasks):
                if fp is None:
                    stats["failed"] += 1
                    continue
                store_fingerprint(con, iid, fp, source)
                stats["fingerprinted"] += 1
                if source == "thumbnail":
                    stats["from_thumbnail"] += 1
            done += len(part)
            con.commit()
            if progress:
                progress(done, total)
    if set_phase:
        set_phase("classify", None)
    stats["classified"] = classify_pending(con, only_missing=not reindex)
    con.commit()
    if set_phase:
        set_phase("group", None)
    stats.update(build_groups(con, cancelled=cancelled))
    con.commit()
    if ai:
        stats["ai"] = run_ai(case, progress=progress, cancelled=cancelled, set_phase=set_phase, redo=reindex)
    return stats


def run_ai(case, progress=None, cancelled=None, set_phase=None, redo: bool = False) -> dict:
    """Optional ONNX models over every fingerprinted picture (content tags from the thumbnail-sized picture,
    faces from the picture itself). Results are stored as AI suggestions."""
    caps = PI.ai_capabilities()
    use_tags, use_faces = caps["tags"]["available"], caps["faces"]["available"]
    out = {"tags_model": use_tags, "faces_model": use_faces, "pictures": 0, "tagged": 0, "with_faces": 0}
    if not (use_tags or use_faces):
        out["skipped"] = "optional models or onnxruntime not installed"
        return out
    con = case.db
    cond = "" if redo else "AND p.ai_model IS NULL"
    rows = con.execute(
        "SELECT i.id, i.sha256, i.stored, i.thumb_sha256, i.size FROM picture_fp p JOIN items i ON i.id = p.item_id "
        f"WHERE 1=1 {cond} ORDER BY i.id").fetchall()
    if set_phase:
        set_phase("ai", len(rows))
    from PIL import Image
    model = "; ".join(PI.MODELS[k]["name"] for k, on in (("tags", use_tags), ("faces", use_faces)) if on)
    for n, r in enumerate(rows):
        if cancelled and n % 50 == 0 and cancelled():
            raise case_jobs.Cancelled()
        data, _source = _read_picture(case, r)
        tags = faces = None
        if data is not None:
            try:
                im = Image.open(io.BytesIO(data))
                if im.format == "JPEG":
                    im.draft("RGB", (640, 640))
                rgb, _ = PI._rgb(im)
                tags = PI.ai_tags(rgb) if use_tags else None
                faces = PI.detect_faces(rgb) if use_faces else None
            except Exception:  # noqa: BLE001
                pass
        con.execute("UPDATE picture_fp SET ai_tags=?, faces=?, face_boxes=?, ai_model=? WHERE item_id=?",
                    (json.dumps(tags) if tags is not None else None, len(faces) if faces is not None else None,
                     json.dumps(faces) if faces else None, model, r[0]))
        out["pictures"] += 1
        out["tagged"] += 1 if tags else 0
        out["with_faces"] += 1 if faces else 0
        if n % 100 == 99:
            con.commit()
            if progress:
                progress(n + 1, len(rows))
    con.commit()
    return out


def run_index_job(case_path: str, job_id: int, reindex: bool, ai: bool, actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "fingerprint")

        def set_phase(phase, total):
            f = {"phase": phase, "done": 0}
            if total is not None:
                f["total"] = total
            case.job_update(job_id, **f)

        last = [0.0]

        def progress(done, total):
            if time.time() - last[0] > 0.5 or done == total:
                last[0] = time.time()
                case.job_update(job_id, done=done, total=total)

        res = index_case(case, reindex, ai, progress, lambda: case_jobs._cancelled(case, job_id), set_phase)
        msg = (f"{res['fingerprinted']} picture(s) fingerprinted, {res['classified']} classified, "
               f"{res['groups']} look-alike group(s)")
        if res["failed"] or res["no_content"]:
            msg += f"; {res['failed'] + res['no_content']} could not be read"
        case.audit("pictures.index", actor=actor, detail={**{k: v for k, v in res.items() if k != "ai"},
                                                         "reindex": reindex, "ai": res.get("ai"),
                                                         "algo": PI.ALGO, "method": PI.METHOD})
        case.job_update(job_id, status="done", phase="done", done=1, total=1, result=res, finished_at=time.time(), message=msg)
    except BaseException as exc:  # noqa: BLE001
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


def on_ingest_finalise(case, actor):
    """After ingest: classify the pictures fingerprinted by the workers and rebuild the look-alike groups."""
    con = case.db
    if not con.execute("SELECT 1 FROM picture_fp LIMIT 1").fetchone():
        return None
    n = classify_pending(con, only_missing=True)
    g = build_groups(con)
    return {"classified": n, "groups": g["groups"], "grouped": g["grouped"]}


# ======================================================================= API helpers
def _ready(st, c: str) -> None:
    """Older picture_fp tables get their extra columns on first use."""
    with st.ro(c) as case:
        have = {r[1] for r in case.db.execute("PRAGMA table_info(picture_fp)")}
    if have and not set(_EXTRA_COLS) <= have:
        with st.rw(c) as case:
            ensure_columns(case.db)
        st.drop_pool(st.case_path(c))


def _picture(row, item, group_sizes: dict | None = None) -> dict:
    """row = picture_fp row (sqlite3.Row) or None for a picture that is not indexed yet."""
    if row is None:
        return {"item": item, "indexed": False, "derived": True, "kind": None, "kind_label": None,
                "confidence": None, "method": None, "reasons": [], "has_qr": False, "group_id": None,
                "group_size": 0, "width": None, "height": None, "camera": None, "has_gps": False, "source": None,
                "ai_tags": None, "faces": None, "face_boxes": None}
    gid = row["group_id"]
    return {
        "item": item, "indexed": True, "derived": True,
        "kind": row["kind"], "kind_label": PI.CATEGORY_LABEL.get(row["kind"] or "", None),
        "confidence": row["confidence"], "method": row["method"], "reasons": jloads(row["reasons"], []) or [],
        "has_qr": bool(row["has_qr"]), "group_id": gid,
        "group_size": (group_sizes or {}).get(gid, 0) if gid else 0,
        "width": row["width"], "height": row["height"], "camera": row["camera"], "has_gps": bool(row["has_gps"]),
        "source": row["source"],
        "ai_tags": jloads(row["ai_tags"], None) if row["ai_tags"] is not None else None,
        "faces": row["faces"], "face_boxes": jloads(row["face_boxes"], None) if row["face_boxes"] else
        ([] if row["faces"] is not None else None),
    }


def _rows_for(con, ids: list[int]) -> dict:
    out = {}
    for part in chunks(ids):
        for r in con.execute(f"SELECT {', '.join(_COLS)} FROM picture_fp WHERE item_id IN ({qmarks(len(part))})", part):
            out[r["item_id"]] = r
    return out


def _group_sizes(con, gids) -> dict:
    gids = sorted({g for g in gids if g})
    out = {}
    for part in chunks(gids):
        for g, n in con.execute(
                f"SELECT group_id, COUNT(*) FROM picture_fp WHERE group_id IN ({qmarks(len(part))}) GROUP BY group_id",
                part):
            out[g] = n
    return out


def _pictures(con, ids: list[int]) -> list[dict]:
    rows = _rows_for(con, ids)
    sizes = _group_sizes(con, [r["group_id"] for r in rows.values()])
    return [_picture(rows.get(s["id"]), s, sizes) for s in summaries(con, ids)]


def _bool(v) -> bool | None:
    if v is None or v == "":
        return None
    return str(v).lower() in ("1", "true", "yes", "on")


def _matches(case, q: dict, max_distance: int, limit: int, exclude: int | None = None,
             q_sha: str | None = None) -> tuple[int, list[dict]]:
    con = case.db
    found = get_index(case).search(q, max_distance)
    if exclude is not None:
        found.pop(exclude, None)
    qd = int(q["dhash"], 16)
    qh = bytes.fromhex(q["hist"]) if isinstance(q.get("hist"), str) else (q.get("hist") or b"")
    ranked = sorted(found.items(), key=lambda kv: (kv[1][0], kv[0]))
    total = len(ranked)
    ranked = ranked[: limit * 3]
    rows = _rows_for(con, [i for i, _ in ranked])
    shas = {}
    for part in chunks([i for i, _ in ranked]):
        for iid, sha in con.execute(f"SELECT id, sha256 FROM items WHERE id IN ({qmarks(len(part))})", part):
            shas[iid] = sha
    scored = []
    for iid, (dist, kind) in ranked:
        r = rows.get(iid)
        if r is None:
            continue
        dd = (int(r["dhash"], 16) ^ qd).bit_count()
        cs = PI.hist_similarity(qh, r["hist"] or b"")
        same = bool(q_sha and shas.get(iid) == q_sha)
        score = 1.0 if same else max(0.0, 1.0 - dist / 32.0) * (0.75 + 0.25 * cs)
        scored.append((iid, dist, dd, cs, "identical file" if same else kind, score))
    scored.sort(key=lambda t: (-t[5], t[1], t[0]))
    scored = scored[:limit]
    ids = [t[0] for t in scored]
    sizes = _group_sizes(con, [rows[i]["group_id"] for i in ids])
    items = {s["id"]: s for s in summaries(con, ids)}
    out = []
    for iid, dist, dd, cs, kind, score in scored:
        if iid not in items:
            continue
        p = _picture(rows[iid], items[iid], sizes)
        p.update(distance=dist, dhash_distance=dd, colour_similarity=round(cs, 3), match=kind,
                 score=round(score, 3), sha256=shas.get(iid))
        out.append(p)
    return total, out


def _clamp_distance(v) -> int:
    try:
        return max(0, min(MAX_DISTANCE, int(v)))
    except (TypeError, ValueError):
        return DEFAULT_DISTANCE


# ======================================================================= endpoints
@router.get("/cases/{c}/pictures/status")
def status(c: str, request: Request):
    st = state_of(request)
    _ready(st, c)
    with st.ro(c) as case:
        con = case.db
        pictures = con.execute("SELECT COUNT(*) FROM items WHERE category='Picture' AND is_dir=0").fetchone()[0]
        indexed = con.execute("SELECT COUNT(*) FROM picture_fp p JOIN items i ON i.id=p.item_id "
                              "WHERE i.category='Picture'").fetchone()[0]
        kinds = {k: 0 for k in PI.CATEGORIES}
        for k, n in con.execute("SELECT kind, COUNT(*) FROM picture_fp GROUP BY kind"):
            if k in kinds:
                kinds[k] = n
        groups, grouped = con.execute("SELECT COUNT(DISTINCT group_id), COUNT(group_id) FROM picture_fp").fetchone()
        qr, gps, tagged, checked, faces = con.execute(
            "SELECT COALESCE(SUM(has_qr),0), COALESCE(SUM(has_gps),0), "
            "COALESCE(SUM(ai_tags IS NOT NULL AND ai_tags <> '[]'),0), COALESCE(SUM(ai_model IS NOT NULL),0), "
            "COALESCE(SUM(faces > 0),0) FROM picture_fp").fetchone()
        cams = [{"name": n, "count": k} for n, k in con.execute(
            "SELECT camera, COUNT(*) FROM picture_fp WHERE camera IS NOT NULL GROUP BY camera "
            "ORDER BY COUNT(*) DESC, camera LIMIT 200")]
        job = con.execute("SELECT id, status, phase, done, total, message FROM jobs WHERE kind='picture_index' "
                          "ORDER BY id DESC LIMIT 1").fetchone()
        caps = PI.ai_capabilities()
        return {
            "pictures": pictures, "indexed": indexed, "pending": max(0, pictures - indexed), "kinds": kinds,
            "kind_labels": PI.CATEGORY_LABEL, "method": PI.METHOD, "qr": qr, "groups": groups, "grouped": grouped,
            "with_gps": gps, "cameras": cams,
            "ai": {"onnxruntime": caps["onnxruntime"], "tags": caps["tags"], "faces": caps["faces"],
                   "tagged": tagged, "checked": checked, "with_faces": faces,
                   "notice": "AI-suggested, verify manually"},
            "job": ({"id": job[0], "status": job[1], "phase": job[2], "done": job[3], "total": job[4],
                     "message": job[5]} if job else None),
        }


@router.post("/cases/{c}/pictures/index")
def start_index(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    reindex, ai = bool(body.get("reindex")), bool(body.get("ai"))
    st = state_of(request)
    with st.rw(c) as case:
        running = case.db.execute("SELECT id FROM jobs WHERE kind='picture_index' AND status IN ('queued','running') "
                                  "ORDER BY id DESC LIMIT 1").fetchone()
        path = case.path
        if running and (path, running[0]) in st.live_jobs:
            return {"job_id": running[0], "already_running": True}
        job_id = case.job_create("picture_index", {"reindex": reindex, "ai": ai})
    st.start_job_thread(path, job_id, run_index_job, path, job_id, reindex, ai, actor_of(request))
    return {"job_id": job_id}


_SORTS = {"id": "i.id", "taken": "i.doc_time", "name": "i.name COLLATE NOCASE", "size": "i.size",
          "confidence": "p.confidence", "pixels": "(p.width * p.height)"}


@router.get("/cases/{c}/pictures")
def list_pictures(c: str, request: Request, category: str | None = None, has_gps: str | None = None,
                  camera: str | None = None, min_size: int | None = None, group: int | None = None,
                  qr: str | None = None, faces: str | None = None, ai_tag: str | None = None,
                  custodian: str | None = None, q: str | None = None, sort: str = "id", dir: str = "asc",
                  page: int = 1, page_size: int = 120):
    page, page_size = max(1, page), min(500, max(1, page_size))
    st = state_of(request)
    _ready(st, c)
    w, p = ["i.category='Picture'", "i.is_dir=0"], []
    if has_gps is not None and _bool(has_gps) is not None:
        w.append("COALESCE(p.has_gps,0)=?")
        p.append(1 if _bool(has_gps) else 0)
    if camera:
        w.append("p.camera=?")
        p.append(camera)
    if min_size:
        w.append("MIN(p.width, p.height) >= ?")
        p.append(int(min_size))
    if group:
        w.append("p.group_id=?")
        p.append(int(group))
    if _bool(faces) is not None:
        w.append("p.faces > 0" if _bool(faces) else "p.faces = 0")
    if ai_tag:
        w.append("EXISTS (SELECT 1 FROM json_each(p.ai_tags) WHERE json_extract(value,'$.tag')=?)")
        p.append(ai_tag)
    if custodian:
        w.append("i.custodian_id IN (SELECT id FROM custodians WHERE name=?)")
        p.append(custodian)
    if q:
        w.append("i.name LIKE ? ESCAPE '\\'")
        p.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    base_w, base_p = list(w), list(p)
    if _bool(qr) is not None:
        w.append("COALESCE(p.has_qr,0)=?")
        p.append(1 if _bool(qr) else 0)
    if category:
        if category == "unindexed":
            w.append("p.item_id IS NULL")
        elif category == "qr":
            w.append("p.has_qr=1")
        elif category in PI.CATEGORIES:
            w.append("p.kind=?")
            p.append(category)
        elif category != "all":
            raise HTTPException(400, f"Unknown category: {category}")
    order = _SORTS.get(sort)
    if not order:
        raise HTTPException(400, f"Unknown sort: {sort}")
    d = "DESC" if str(dir).lower() == "desc" else "ASC"
    frm = "FROM items i LEFT JOIN picture_fp p ON p.item_id = i.id"
    with st.ro(c) as case:
        con = case.db
        total = con.execute(f"SELECT COUNT(*) {frm} WHERE {' AND '.join(w)}", p).fetchone()[0]
        counts = {k: 0 for k in PI.CATEGORIES}
        counts.update(all=0, unindexed=0, qr=0)
        for k, n, nq in con.execute(f"SELECT CASE WHEN p.item_id IS NULL THEN 'unindexed' ELSE p.kind END, COUNT(*), "
                                    f"COALESCE(SUM(p.has_qr),0) {frm} WHERE {' AND '.join(base_w)} GROUP BY 1", base_p):
            counts["all"] += n
            counts["qr"] += nq
            if k in counts:
                counts[k] += n
        ids = [r[0] for r in con.execute(
            f"SELECT i.id {frm} WHERE {' AND '.join(w)} ORDER BY {order} IS NULL, {order} {d}, i.id LIMIT ? OFFSET ?",
            (*p, page_size, (page - 1) * page_size))]
        return {"total": total, "page": page, "page_size": page_size, "counts": counts,
                "method": PI.METHOD, "items": _pictures(con, ids)}


@router.get("/cases/{c}/pictures/similar")
def similar(c: str, request: Request, item_id: int, max_distance: int = DEFAULT_DISTANCE, limit: int = 100):
    st = state_of(request)
    _ready(st, c)
    max_distance, limit = _clamp_distance(max_distance), min(500, max(1, limit))
    t0 = time.perf_counter()
    with st.ro(c) as case:
        con = case.db
        it = con.execute("SELECT id, name, vpath, sha256, category FROM items WHERE id=?", (item_id,)).fetchone()
        if not it:
            raise HTTPException(404, f"Item not found: {item_id}")
        r = con.execute("SELECT phash, dhash, phash_c1, phash_c2, hist FROM picture_fp WHERE item_id=?",
                        (item_id,)).fetchone()
        if not r:
            raise HTTPException(409, "This picture has no fingerprint yet - run the picture index first")
        q = {"phash": r[0], "dhash": r[1], "phash_c1": r[2], "phash_c2": r[3], "hist": r[4]}
        total, items = _matches(case, q, max_distance, limit, exclude=item_id, q_sha=it["sha256"])
        query = _pictures(con, [item_id])
        path = case.path
    st.audit(path, "pictures.similar", actor_of(request), item_id,
             {"vpath": it["vpath"], "sha256": it["sha256"], "max_distance": max_distance, "results": total})
    return {"query": query[0] if query else None, "max_distance": max_distance, "total": total, "items": items,
            "derived": True, "took_ms": round((time.perf_counter() - t0) * 1000, 1)}


@router.post("/cases/{c}/pictures/search-by-image")
async def search_by_image(c: str, request: Request, file: UploadFile = File(...),
                          max_distance: int = Form(DEFAULT_DISTANCE), limit: int = Form(100)):
    data = await file.read(MAX_UPLOAD + 1)
    if not data:
        raise HTTPException(400, "The uploaded file is empty")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "The picture is larger than 64 MB")
    sha = hashlib.sha256(data).hexdigest()
    try:
        fp = PI.fingerprint_bytes(data, with_features=False)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Not a readable picture: {type(e).__name__}")
    max_distance, limit = _clamp_distance(max_distance), min(500, max(1, limit))
    st = state_of(request)
    _ready(st, c)
    t0 = time.perf_counter()
    with st.ro(c) as case:
        con = case.db
        exact = [r[0] for r in con.execute("SELECT id FROM items WHERE sha256=? AND is_dir=0 ORDER BY id LIMIT 200",
                                           (sha,))]
        indexed = con.execute("SELECT COUNT(*) FROM picture_fp").fetchone()[0]
        total, items = _matches(case, fp, max_distance, limit, q_sha=sha)
        path = case.path
    name = os.path.basename(file.filename or "")[:200]
    st.audit(path, "pictures.search_by_image", actor_of(request), None,
             {"query_sha256": sha, "query_name": name, "query_size": len(data), "max_distance": max_distance,
              "results": total, "exact_matches": len(exact), "stored": False})
    return {"query": {"name": name, "size": len(data), "sha256": sha, "width": fp["width"], "height": fp["height"],
                      "phash": fp["phash"], "dhash": fp["dhash"], "stored": False},
            "exact": exact, "indexed": indexed, "max_distance": max_distance, "total": total, "items": items,
            "derived": True, "took_ms": round((time.perf_counter() - t0) * 1000, 1)}


@router.get("/cases/{c}/pictures/groups")
def groups(c: str, request: Request, page: int = 1, page_size: int = 30, members: int = 12):
    page, page_size, members = max(1, page), min(200, max(1, page_size)), min(200, max(1, members))
    st = state_of(request)
    _ready(st, c)
    with st.ro(c) as case:
        con = case.db
        total = con.execute("SELECT COUNT(DISTINCT group_id) FROM picture_fp WHERE group_id IS NOT NULL").fetchone()[0]
        grows = con.execute(
            "SELECT p.group_id, COUNT(*), COUNT(DISTINCT i.sha256) FROM picture_fp p JOIN items i ON i.id=p.item_id "
            "WHERE p.group_id IS NOT NULL GROUP BY p.group_id ORDER BY COUNT(*) DESC, p.group_id LIMIT ? OFFSET ?",
            (page_size, (page - 1) * page_size)).fetchall()
        out = []
        for gid, size, distinct in grows:
            ids = [r[0] for r in con.execute("SELECT item_id FROM picture_fp WHERE group_id=? ORDER BY item_id LIMIT ?",
                                             (gid, members))]
            pics = _pictures(con, ids)
            rows = _rows_for(con, ids)
            head = rows.get(gid) or (rows[ids[0]] if ids else None)
            kinds: dict[str, int] = {}
            for k, n in con.execute("SELECT kind, COUNT(*) FROM picture_fp WHERE group_id=? GROUP BY kind", (gid,)):
                kinds[k or "other"] = n
            if head is not None:
                hq = {k: head[k] for k in ("phash", "phash_c1", "phash_c2")}
                for pc in pics:
                    r = rows.get(pc["item"]["id"])
                    if r is not None:
                        dist, how = PI.match_distance(hq, {k: r[k] for k in ("phash", "phash_c1", "phash_c2")})
                        pc.update(distance=dist, match=how)
            out.append({"group_id": gid, "size": size, "distinct_files": distinct, "kinds": kinds, "members": pics})
        return {"total": total, "page": page, "page_size": page_size, "groups": out, "derived": True,
                "rule": f"pHash within {GROUP_DISTANCE} of 64 bits (whole picture) or {GROUP_CROP_DISTANCE} "
                        f"(central crop) and matching gradient/colour signature"}


@router.get("/cases/{c}/pictures/item/{item_id}")
def picture_detail(c: str, item_id: int, request: Request):
    st = state_of(request)
    _ready(st, c)
    with st.ro(c) as case:
        con = case.db
        pics = _pictures(con, [item_id])
        if not pics:
            raise HTTPException(404, f"Item not found: {item_id}")
        p = pics[0]
        r = _rows_for(con, [item_id]).get(item_id)
        sha = con.execute("SELECT sha256 FROM items WHERE id=?", (item_id,)).fetchone()[0]
        p["sha256"] = sha
        if r is not None:
            p["fingerprint"] = {"algo": r["algo"], "phash": r["phash"], "dhash": r["dhash"],
                                "phash_c1": r["phash_c1"], "phash_c2": r["phash_c2"],
                                "hist": (r["hist"] or b"").hex(), "source": r["source"],
                                "indexed_at": r["indexed_at"], "ai_model": r["ai_model"]}
            p["feats"] = jloads(r["feats"], {})
        return p
