"""Media artifacts (docs/validation/media-artifacts.md): thumbnail caches with deleted-source marking, Live Photos,
Motion Photos, media-player history and browser-cache media.

Per-item parsing happens in the workers (analyser/extract/parsers/media_artifacts, parsers/browser_cache,
parsers/windows/media_mru.py). Ingest finalise (``on_ingest_finalise``) adds the CASE-LEVEL, DERIVED results:

  1. multi-file caches: Quick Look index.sqlite + thumbnails.data (thumbnails rendered to PNG), Chromium blockfile
     index + data_N + f_XXXXXX (cached objects; bodies inside block files stored in the case store, bodies in f_ files
     linked to their item), Safari Cache.db bodies in fsCachedData (linked) -> table media_derived + artifacts
  2. thumbnail source matching: every thumbnail (thumbcache / Thumbs.db child pictures, Quick Look renders) against the
     case: identical SHA-256 (same thumbnail elsewhere), perceptual-hash lead (picture_fp, <= THUMB_DISTANCE bits),
     the recorded name / path (Thumbs.db catalog, Quick Look index) -> source_present | source_deleted | no_match
  3. Live Photo pairing by content identifier (stills + movies) and Photos.sqlite (ZKINDSUBTYPE = 2,
     ZMEDIAGROUPUUID) -> media_live_pair + one media.live_photo artifact per pair
  4. web-video fragments: cached video pieces grouped per media resource; provably contiguous runs concatenated
     (DERIVED, marked) -> media_video_group + web.video_fragment artifacts

  GET /api/cases/{c}/media-artifacts/summary
  GET /api/cases/{c}/media-artifacts/thumbnails?status=&format=&page=&page_size=
  GET /api/cases/{c}/media-artifacts/live-photos
  GET /api/cases/{c}/media-artifacts/played?player=&q=&page=
  GET /api/cases/{c}/media-artifacts/cache?kind=picture|video|video_segment|audio|document|playlist|all&q=&page=
  GET /api/cases/{c}/media-artifacts/video-fragments
  GET /api/cases/{c}/media-artifacts/derived/{id}/content | /thumb      derived bytes (case store)

Wording: a thumbnail with no matching picture is "no matching picture found in the case" (the source may have been
deleted, moved or not acquired); a cached object is "present in cache", never "viewed". Perceptual matches are leads.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from analyser.api.state import state_of

router = APIRouter()

VERSION = "media-artifacts-1"
THUMB_DISTANCE = 6          # pHash bits: a thumbnail is a resized copy (0-4 typical); 6 keeps leads conservative
MAX_READ = 512 * 1024 * 1024
MAX_PAGE = 500
PRESENT_NOTE = ("Object present in the browser cache. Presence in a cache does not by itself show that a person "
                "viewed the page or the object.")
STATUS_TEXT = {
    "source_present": "A matching picture is present in the case",
    "source_deleted": "The matching picture in the case is a deleted file",
    "no_match": "No matching picture found in the case (the source may have been deleted, moved or not acquired)",
}


# ============================================================================================ helpers
def _j(s, default=None):
    try:
        v = json.loads(s) if s else default
    except (TypeError, ValueError):
        return default
    return v if v is not None else default


def _row(con, iid: int):
    con.row_factory = sqlite3.Row
    try:
        return con.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    finally:
        con.row_factory = None


def _read_item(case, iid: int, cap: int = MAX_READ) -> bytes | None:
    from analyser.api import content
    r = _row(case.db, iid)
    if r is None or r["is_dir"]:
        return None
    try:
        src = content.locate(case, r)
        if src is None:
            return None
        return content.read_range(case, src, 0, min(int(src[2]), cap))
    except Exception:  # noqa: BLE001 - unavailable content: the step is skipped for this source
        return None


def _deleted(con, ids) -> set:
    ids = list(ids)
    out: set = set()
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        qm = ",".join("?" * len(part))
        out.update(r[0] for r in con.execute(f"SELECT item_id FROM fs_meta WHERE deleted=1 AND item_id IN ({qm})",
                                             part))
        out.update(r[0] for r in con.execute(f"SELECT id FROM items WHERE id IN ({qm}) AND meta LIKE '%\"carved\"%'",
                                             part))
    return out


def _done(con, iid: int, step: str, sha: str | None) -> bool:
    r = con.execute("SELECT sha256 FROM media_done WHERE item_id=? AND step=?", (iid, step)).fetchone()
    return r is not None and (r[0] or None) == (sha or None)


def _mark(con, iid: int, step: str, sha: str | None) -> None:
    con.execute("INSERT OR REPLACE INTO media_done(item_id, step, sha256) VALUES (?,?,?)", (iid, step, sha))


def _flatten(d) -> str:
    out = []

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif v is not None:
            out.append(str(v))
    walk(d)
    return " ".join(out)[:200_000]


def _add_artifact(con, item_id: int, type_: str, ts, title: str, data: dict, locator: str) -> int:
    from analyser.core.categories import ARTIFACT_TYPES
    data = {k: v for k, v in data.items() if v not in (None, "", [], {})}
    aid = con.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?)",
                      (item_id, type_, ARTIFACT_TYPES.get(type_, "Unknown"), ts, title[:300],
                       json.dumps(data, ensure_ascii=False, default=str), locator)).lastrowid
    con.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, title[:300], _flatten(data)))
    return aid


def _picture_extras(data: bytes, name: str) -> dict:
    """Thumbnail preview + EXIF / GPS + perceptual fingerprint of a derived picture (best effort)."""
    out: dict = {}
    try:
        from analyser.extract import media
        from analyser.extract.model import AnalyseOptions
        r = media.extract_image(io.BytesIO(data), name, AnalyseOptions())
        m = r.get("meta") or {}
        fp = m.pop("_picture_fp", None)
        out["meta"] = {k: v for k, v in m.items() if k in ("width", "height", "format", "exif", "gps", "doc_time_tag")}
        out["thumb"] = r.get("thumb")
        out["doc_time"] = r.get("doc_time")
        if fp:
            out["fp"] = {k: fp.get(k) for k in ("phash", "dhash", "phash_c1", "phash_c2")}
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}"
    return out


def _put_derived(case, kind: str, source_item_id: int, locator: str, name: str, data: bytes | None, ext: str,
                 url: str | None, ts, info: dict, linked_item_id: int | None = None) -> int | None:
    con = case.db
    if con.execute("SELECT 1 FROM media_derived WHERE source_item_id=? AND kind=? AND locator=?",
                   (source_item_id, kind, locator)).fetchone():
        return None
    sha = thumb = None
    size = None
    if data is not None:
        sha = hashlib.sha256(data).hexdigest()
        size = len(data)
        if not case.cas.has(sha):
            case.cas.put_bytes(data, sha, ext)
        if ext in ("jpg", "jpeg", "png", "gif", "webp", "bmp") or info.get("media_kind") == "picture":
            px = _picture_extras(data, name)
            if px.get("thumb"):
                thumb = case.cas.put_bytes(px["thumb"], ext="jpg")
            if px.get("meta"):
                info["picture"] = px["meta"]
            if px.get("fp"):
                info["fingerprint"] = px["fp"]
    return con.execute("INSERT INTO media_derived(kind, source_item_id, locator, name, sha256, size, ext, thumb_sha256, "
                       "linked_item_id, url, ts, data, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (kind, source_item_id, locator, name, sha, size, ext, thumb, linked_item_id, url, ts,
                        json.dumps(info, ensure_ascii=False, default=str), time.time())).lastrowid


def _siblings(con, parent_id) -> dict:
    return {n.lower(): (i, s) for i, n, s in con.execute(
        "SELECT id, name, sha256 FROM items WHERE parent_id IS ? AND is_dir=0", (parent_id,))}


# ============================================================================================ finalise
def on_ingest_finalise(case, actor):
    con = case.db
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='media_derived'").fetchone():
        return None
    stats = {}
    for name, fn in (("quicklook", _step_quicklook), ("blockfile", _step_blockfile), ("safari_fs", _step_safari_fs),
                     ("thumbnails", _step_thumbnails), ("live_photos", _step_live), ("video_fragments", _step_video)):
        try:
            n = fn(case)
        except Exception as e:  # noqa: BLE001 - one step never stops the others
            stats[name] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            continue
        if n:
            stats[name] = n
    if stats:
        case.audit("media_artifacts.finalise", actor, None, {"version": VERSION, **stats})
    return stats or None


def _step_quicklook(case) -> int:
    from analyser.extract.parsers.media_artifacts import quicklook
    con = case.db
    n = 0
    for iid, parent, sha, vpath in con.execute(
            "SELECT id, parent_id, sha256, vpath FROM items WHERE lower(name)='index.sqlite' AND is_dir=0 AND "
            "lower(vpath) LIKE '%quicklook%'").fetchall():
        sib = _siblings(con, parent)
        data_row = sib.get("thumbnails.data")
        if not data_row:
            continue
        key = f"{sha}:{data_row[1]}"
        if _done(con, iid, "quicklook", key):
            continue
        idx = _read_item(case, iid)
        blob = _read_item(case, data_row[0])
        if idx is None or blob is None:
            continue
        fd, tmp = tempfile.mkstemp(prefix="ca_ql_", suffix=".sqlite")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(idx)
            c2 = sqlite3.connect(f"file:{tmp}?mode=ro&immutable=1", uri=True)
            try:
                rows = quicklook.read_index(c2)
            finally:
                c2.close()
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        for r in rows:
            png = quicklook.render(r, blob)
            info = {"cache_format": "quicklook", "source_path": r.get("source_path"),
                    "source_size": r.get("source_size"), "source_modified": r.get("source_modified"),
                    "last_hit": r.get("last_hit"), "hit_count": r.get("hit_count"), "width": r.get("width"),
                    "height": r.get("height"), "provenance": {"index": vpath, "thumbnail_rowid": r["thumbnail_rowid"],
                                                              "data_file_item": data_row[0],
                                                              "offset": r.get("bitmapdata_location"),
                                                              "length": r.get("bitmapdata_length")},
                    "media_kind": "picture",
                    "derived": "bitmap from thumbnails.data rendered to PNG (RGBA rows; pixel order unverified on "
                               "real data)" if png else "bitmap outside thumbnails.data or malformed: not rendered"}
            nm = (r.get("file_name") or f"thumbnail_{r['thumbnail_rowid']}") + ".quicklook.png"
            if _put_derived(case, "quicklook_thumbnail", iid, f"rowid={r['thumbnail_rowid']}", nm, png, "png", None,
                            r.get("last_hit_ts"), info) is not None:
                n += 1
        _mark(con, iid, "quicklook", key)
    return n


def _step_blockfile(case) -> int:
    from analyser.extract.parsers import browser_cache as bc
    con = case.db
    n = 0
    for iid, parent, sha in con.execute(
            "SELECT id, parent_id, sha256 FROM items WHERE name='index' AND is_dir=0").fetchall():
        sib = _siblings(con, parent)
        if "data_1" not in sib:
            continue
        key = sha + ":" + ",".join(f"{k}={v[1]}" for k, v in sorted(sib.items()) if re.match(r"data_\d+$|f_", k))
        if _done(con, iid, "blockfile", hashlib.sha256(key.encode()).hexdigest()):
            continue
        cache: dict = {}

        def read_file(name, _sib=sib):
            if name not in cache:
                ent = _sib.get(name.lower())
                cache[name] = _read_item(case, ent[0]) if ent else None
            return cache[name]
        if not bc.is_blockfile_index(read_file("index") or b""):
            _mark(con, iid, "blockfile", hashlib.sha256(key.encode()).hexdigest())
            continue
        for obj in bc.parse_blockfile(read_file):
            prov = obj.provenance
            loc = f"{prov.get('file')}@{prov.get('offset')}"
            linked = None
            body = None
            if obj.body_ref and obj.body_ref.get("file"):
                ent = sib.get(obj.body_ref["file"].lower())
                linked = ent[0] if ent else None
            else:
                body, note = obj.decoded_body()
                if body is None:
                    body = obj.body
                if note:
                    obj.notes.append(note)
            s = obj.summary()
            ts, basis = obj.best_time()
            if basis:
                s["time_basis"] = f"cache {basis.replace('_', ' ')} (UTC)"
            kind = obj.media_kind()
            did = _put_derived(case, "cache_body", iid, loc, _body_name(obj), body if body else None, obj.ext(),
                               obj.url, ts, {**s, "media_kind": kind}, linked_item_id=linked)
            if did is None:
                continue
            s["derived_id"] = did
            if linked:
                s["body_item_id"] = linked
            _add_artifact(con, iid, "web.cache_object", ts, f"In cache: {obj.url or obj.key}", s,
                          f"cache:chromium_blockfile;{loc}")
            n += 1
        _mark(con, iid, "blockfile", hashlib.sha256(key.encode()).hexdigest())
    return n


def _body_name(obj) -> str:
    from urllib.parse import unquote, urlsplit
    last = unquote(urlsplit(obj.url or "").path.rsplit("/", 1)[-1])[:100] or "body"
    ext = obj.ext()
    return last if last.lower().endswith("." + ext) else f"{last}.{ext}"


def _step_safari_fs(case) -> int:
    """Cache.db rows whose body is in fsCachedData/<uuid>: link the artifact to the fsCachedData item."""
    con = case.db
    n = 0
    for aid, iid, data in con.execute(
            "SELECT a.id, a.item_id, a.data FROM artifacts a WHERE a.type='web.cache_object' AND "
            "json_extract(a.data, '$.cache_format')='safari_cachedb' AND json_extract(a.data, '$.body_ref') IS NOT NULL "
            "AND json_extract(a.data, '$.body_item_id') IS NULL").fetchall():
        d = _j(data, {})
        ref = (d.get("body_ref") or {}).get("fs_cached_data")
        if not ref:
            continue
        par = con.execute("SELECT parent_id FROM items WHERE id=?", (iid,)).fetchone()
        r = con.execute("SELECT i.id FROM items i JOIN items f ON f.id = i.parent_id WHERE f.parent_id IS ? AND "
                        "lower(f.name)='fscacheddata' AND i.name=?", (par[0] if par else None, ref)).fetchone()
        if not r:
            continue
        d["body_item_id"] = r[0]
        con.execute("UPDATE artifacts SET data=? WHERE id=?", (json.dumps(d, ensure_ascii=False), aid))
        meta = _j(con.execute("SELECT meta FROM items WHERE id=?", (r[0],)).fetchone()[0], {}) or {}
        if "web_cache" not in meta:
            meta["web_cache"] = {"cache_format": "safari_cachedb", "url": d.get("url"),
                                 "content_type": d.get("content_type"), "media_kind": d.get("media_kind"),
                                 "cache_item_id": iid, "derived": "linked from Cache.db (isDataOnFS)",
                                 "presence": PRESENT_NOTE}
            con.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), r[0]))
        n += 1
    return n


# ---------------------------------------------------------------------------------------------- thumbnails
def _thumb_items(con):
    return con.execute(
        "SELECT i.id, i.sha256, i.parent_id, json_extract(i.meta, '$.thumbnail_cache') FROM items i "
        "WHERE i.is_dir=0 AND i.meta LIKE '%\"thumbnail_cache\"%' AND json_extract(i.meta, '$.thumbnail_cache') "
        "IS NOT NULL").fetchall()


class _BandIndex:
    """64-bit pHashes in four 16-bit bands. Every hash within THUMB_DISTANCE (<= 7) bits of a query shares at least
    one band with at most one flipped bit (pigeonhole), so probing each band exactly and with each single-bit flip
    finds all of them; candidates are then checked exactly. Deterministic order (distance, item id)."""

    def __init__(self, rows):
        self.b: dict = {}
        for iid, ph in rows:
            for k in range(4):
                self.b.setdefault((k, (ph >> (16 * k)) & 0xFFFF), []).append((iid, ph))

    def near(self, q: int, d: int = THUMB_DISTANCE) -> list:
        seen: dict = {}
        for k in range(4):
            band = (q >> (16 * k)) & 0xFFFF
            for flip in [0] + [1 << j for j in range(16)]:
                for iid, ph in self.b.get((k, band ^ flip), ()):
                    if iid not in seen:
                        n = (q ^ ph).bit_count()
                        if n <= d:
                            seen[iid] = n
        return sorted(((i, n) for i, n in seen.items()), key=lambda x: (x[1], x[0]))


def _step_thumbnails(case) -> int:
    con = case.db
    thumbs = _thumb_items(con)
    derived = con.execute("SELECT id, source_item_id, sha256, data FROM media_derived WHERE kind='quicklook_thumbnail'"
                          ).fetchall()
    if not thumbs and not derived:
        return 0
    thumb_ids = {t[0] for t in thumbs}
    # perceptual index over NON-thumbnail pictures
    fps = _BandIndex((iid, int(ph, 16)) for iid, ph in con.execute("SELECT item_id, phash FROM picture_fp")
                     if iid not in thumb_ids)
    n = 0
    now = time.time()
    for iid, sha, parent, tc in thumbs:
        tcd = _j(tc, {}) or {}
        matches = []
        if sha:
            for (mid,) in con.execute("SELECT id FROM items WHERE sha256=? AND id<>? AND is_dir=0", (sha, iid)):
                if mid not in thumb_ids:
                    matches.append({"item_id": mid, "how": "identical_sha256", "distance": 0})
        fp = con.execute("SELECT phash FROM picture_fp WHERE item_id=?", (iid,)).fetchone()
        if fp:
            for mid, dist in fps.near(int(fp[0], 16)):
                if mid != iid and not any(m["item_id"] == mid for m in matches):
                    matches.append({"item_id": mid, "how": "perceptual_hash", "distance": dist})
        if tcd.get("original_name") and parent is not None:   # Thumbs.db catalog: the file name in the same folder
            folder = con.execute("SELECT parent_id FROM items WHERE id=?", (parent,)).fetchone()
            if folder:
                for (mid,) in con.execute("SELECT id FROM items WHERE parent_id IS ? AND name=? COLLATE NOCASE AND "
                                          "is_dir=0", (folder[0], tcd["original_name"])):
                    if not any(m["item_id"] == mid for m in matches):
                        matches.append({"item_id": mid, "how": "recorded_name", "distance": None})
        n += _store_status(con, f"item:{iid}", iid, None, tcd.get("format"), matches, now)
    for did, src, sha, data in derived:
        d = _j(data, {}) or {}
        matches = []
        if sha:
            for (mid,) in con.execute("SELECT id FROM items WHERE sha256=? AND is_dir=0", (sha,)):
                matches.append({"item_id": mid, "how": "identical_sha256", "distance": 0})
        fpd = d.get("fingerprint") or {}
        if fpd.get("phash"):
            for mid, dist in fps.near(int(fpd["phash"], 16)):
                if not any(m["item_id"] == mid for m in matches):
                    matches.append({"item_id": mid, "how": "perceptual_hash", "distance": dist})
        sp = d.get("source_path")
        if sp:
            ev = con.execute("SELECT evidence_id FROM items WHERE id=?", (src,)).fetchone()
            for (mid,) in con.execute(
                    "SELECT f.item_id FROM fs_meta f JOIN items i ON i.id=f.item_id WHERE f.fs_path=? AND "
                    "i.evidence_id=?", (sp, ev[0] if ev else None)):
                if not any(m["item_id"] == mid for m in matches):
                    matches.append({"item_id": mid, "how": "recorded_path", "distance": None})
            if not any(m["how"] == "recorded_path" for m in matches):
                for (mid,) in con.execute("SELECT id FROM items WHERE vpath LIKE ? AND is_dir=0 LIMIT 5",
                                          ("%" + sp,)):
                    if not any(m["item_id"] == mid for m in matches):
                        matches.append({"item_id": mid, "how": "recorded_path", "distance": None})
        n += _store_status(con, f"derived:{did}", None, did, "quicklook", matches, now)
    return n


def _store_status(con, key, thumb_iid, did, fmt, matches, now) -> int:
    dele = _deleted(con, [m["item_id"] for m in matches])
    for m in matches:
        m["deleted"] = m["item_id"] in dele
    live = [m for m in matches if not m["deleted"]]
    if live:
        status, best = "source_present", live[0]
    elif matches:
        status, best = "source_deleted", matches[0]
    else:
        status, best = "no_match", None
    order = {"identical_sha256": 0, "recorded_path": 1, "recorded_name": 2, "perceptual_hash": 3}
    matches.sort(key=lambda m: (order.get(m["how"], 9), m["distance"] or 0, m["item_id"]))
    if best is not None:
        best = sorted([m for m in matches if m["deleted"] == best["deleted"]],
                      key=lambda m: (order.get(m["how"], 9), m["distance"] or 0, m["item_id"]))[0]
    note = STATUS_TEXT[status] + ("" if not best or best["how"] != "perceptual_hash" else
                                  " (perceptual-hash lead: verify by eye)")
    prev = con.execute("SELECT source_status, matches FROM media_thumb_status WHERE thumb_key=?", (key,)).fetchone()
    mj = json.dumps(matches[:50])
    if prev and prev[0] == status and prev[1] == mj:
        return 0
    con.execute("INSERT OR REPLACE INTO media_thumb_status(thumb_key, thumb_item_id, derived_id, cache_format, "
                "source_status, method, best_item_id, matches, note, computed_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (key, thumb_iid, did, fmt, status, best["how"] if best else "none",
                 best["item_id"] if best else None, mj, note, now))
    return 1


# ---------------------------------------------------------------------------------------------- Live Photos
STILL_EXT = ("heic", "heif", "jpg", "jpeg")
MOVIE_EXT = ("mov", "mp4")


def _step_live(case) -> int:
    con = case.db
    by: dict = {}
    for iid, name, ext, cat, cid in con.execute(
            "SELECT id, name, lower(ext), category, json_extract(meta, '$.apple_content_id') FROM items WHERE "
            "is_dir=0 AND meta LIKE '%apple_content_id%'"):
        if not cid:
            continue
        side = "movie" if (ext in MOVIE_EXT or cat == "Video") else "still" if (ext in STILL_EXT or cat == "Picture") \
            else None
        if side:
            by.setdefault(cid, {"still": [], "movie": []})[side].append(iid)
    pairs: dict = {}
    for cid, d in sorted(by.items()):
        for s in d["still"]:
            for m in (d["movie"] or [None]):
                pairs[(s, m)] = {"content_id": cid, "method": "content_identifier"}
    for s, m, cid, extra in _photos_sqlite_pairs(case):
        cur = pairs.get((s, m))
        if cur:
            cur["method"] = "content_identifier+photos_sqlite"
            cur["photos"] = extra
        else:
            pairs[(s, m)] = {"content_id": cid, "method": "photos_sqlite", "photos": extra}
    n = 0
    for (s, m), d in sorted(pairs.items(), key=lambda x: (x[0][0], x[0][1] or 0)):
        prev = con.execute("SELECT id, method, artifact_id FROM media_live_pair WHERE still_item_id=? AND "
                           "movie_item_id IS ?", (s, m)).fetchone()
        if m is not None:   # a still-only placeholder is replaced once the movie is found
            con.execute("DELETE FROM media_live_pair WHERE still_item_id=? AND movie_item_id IS NULL", (s,))
        if prev and set(d["method"].split("+")) <= set(prev[1].split("+")):
            continue   # nothing new (Photos.sqlite is read once per database version)
        sn = con.execute("SELECT name, doc_time FROM items WHERE id=?", (s,)).fetchone()
        mn = con.execute("SELECT name FROM items WHERE id=?", (m,)).fetchone() if m else None
        dele = _deleted(con, [x for x in (s, m) if x])
        data = {"content_id": d.get("content_id"), "still_item_id": s, "still": sn[0] if sn else None,
                "movie_item_id": m, "movie": mn[0] if mn else None, "method": d["method"],
                "still_deleted": s in dele or None, "movie_deleted": (m in dele) if m else None,
                "photos_sqlite": d.get("photos"),
                "note": "Paired by the Apple content identifier recorded in both files" if "content" in d["method"]
                else "Paired from the Photos library database (Live Photo asset); file match by path / name",
                "movie_missing": None if m else "no movie with this content identifier in the case"}
        title = f"Live Photo: {data['still']}" + (f" + {data['movie']}" if m else " (movie not found)")
        if prev:
            con.execute("UPDATE media_live_pair SET method=?, data=? WHERE id=?", (d["method"], json.dumps(data), prev[0]))
            if prev[2]:
                con.execute("UPDATE artifacts SET data=?, title=? WHERE id=?",
                            (json.dumps({k: v for k, v in data.items() if v not in (None, "")}), title, prev[2]))
        else:
            aid = _add_artifact(con, s, "media.live_photo", sn[1] if sn else None, title, data,
                                f"live_photo:{d.get('content_id') or 'photos'}")
            con.execute("INSERT OR REPLACE INTO media_live_pair(content_id, still_item_id, movie_item_id, method, "
                        "artifact_id, data) VALUES (?,?,?,?,?,?)",
                        (d.get("content_id"), s, m, d["method"], aid, json.dumps(data)))
        n += 1
    return n


def _photos_sqlite_pairs(case):
    con = case.db
    out = []
    for iid, ev, vpath, sha in con.execute(
            "SELECT id, evidence_id, vpath, sha256 FROM items WHERE lower(name)='photos.sqlite' AND is_dir=0").fetchall():
        if _done(con, iid, "photos_sqlite", sha):
            continue
        _mark(con, iid, "photos_sqlite", sha)
        blob = _read_item(case, iid)
        if not blob or blob[:16] != b"SQLite format 3\x00":
            continue
        fd, tmp = tempfile.mkstemp(prefix="ca_ph_", suffix=".sqlite")
        rows = []
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
            c2 = sqlite3.connect(f"file:{tmp}?mode=ro&immutable=1", uri=True)
            try:
                tab = "ZASSET" if c2.execute("SELECT 1 FROM sqlite_master WHERE name='ZASSET'").fetchone() else \
                    "ZGENERICASSET" if c2.execute("SELECT 1 FROM sqlite_master WHERE name='ZGENERICASSET'").fetchone() \
                    else None
                if tab:
                    cols = {r[1].upper() for r in c2.execute(f"PRAGMA table_info({tab})")}
                    if {"ZDIRECTORY", "ZFILENAME", "ZKINDSUBTYPE"} <= cols:
                        mg = "ZMEDIAGROUPUUID" if "ZMEDIAGROUPUUID" in cols else "NULL"
                        rows = c2.execute(f"SELECT Z_PK, ZDIRECTORY, ZFILENAME, {mg} FROM {tab} WHERE ZKINDSUBTYPE=2"
                                          ).fetchall()
            finally:
                c2.close()
        except sqlite3.Error:
            rows = []
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        names = sorted({str(r[2]) for r in rows if r[2]})
        by_name: dict = {}
        for i in range(0, len(names), 500):
            part = names[i:i + 500]
            for sid, spar, svp, snm in con.execute(
                    f"SELECT id, parent_id, vpath, name FROM items WHERE evidence_id=? AND is_dir=0 AND name IN "
                    f"({','.join('?' * len(part))}) ORDER BY id", (ev, *part)):
                by_name.setdefault(snm, []).append((sid, spar, svp))
        for pk, directory, fname, mg in rows:
            if not fname:
                continue
            tail = f"/{directory}/{fname}".lower()
            still = next(((sid, spar) for sid, spar, svp in by_name.get(fname, ()) if svp.lower().endswith(tail)),
                         None)
            if not still:
                continue
            stem = fname.rsplit(".", 1)[0]
            movie = con.execute("SELECT id FROM items WHERE parent_id=? AND is_dir=0 AND (name=? COLLATE NOCASE OR "
                                "name=? COLLATE NOCASE) ORDER BY id LIMIT 1",
                                (still[1], stem + ".MOV", stem + ".mp4")).fetchone()
            out.append((still[0], movie[0] if movie else None, (str(mg).upper() if mg else None),
                        {"photos_item_id": iid, "asset_pk": pk, "directory": directory, "filename": fname}))
    return out


# ---------------------------------------------------------------------------------------------- web video
def _step_video(case) -> int:
    from analyser.extract.parsers.browser_cache import fragments
    con = case.db
    segs = []
    for iid, meta in con.execute(
            "SELECT id, json_extract(meta, '$.web_cache') FROM items WHERE is_dir=0 AND meta LIKE '%\"web_cache\"%' "
            "AND json_extract(meta, '$.web_cache.media_kind') IN ('video', 'video_segment') AND "
            "json_extract(meta, '$.web_cache.derived') IS NOT NULL ORDER BY id"):
        wc = _j(meta, {}) or {}
        if not wc.get("url"):
            continue
        segs.append({"url": wc["url"], "item_id": iid, "cr": wc.get("content_range"),
                     "sparse": wc.get("cache_format") == "chromium_sparse"})
    for did, url, data in con.execute("SELECT id, url, data FROM media_derived WHERE kind='cache_body' AND url IS NOT NULL "
                                      "AND json_extract(data, '$.media_kind') IN ('video', 'video_segment') ORDER BY id"):
        d = _j(data, {}) or {}
        segs.append({"url": url, "derived_id": did, "item_id": d.get("body_item_id"), "cr": d.get("content_range")})
    if not segs:
        return 0
    groups: dict = {}
    for s in segs:
        groups.setdefault(fragments.group_key(s["url"]), []).append(s)
    n = 0
    for key, members in sorted(groups.items()):
        if len(members) < 2:
            continue   # a single cached video is listed under cache objects, not as fragments
        sig_src = json.dumps(sorted([(m.get("item_id"), m.get("derived_id")) for m in members], key=str))
        sig = hashlib.sha256(sig_src.encode()).hexdigest()
        prev = con.execute("SELECT id, signature, artifact_id FROM media_video_group WHERE group_key=?", (key,)).fetchone()
        if prev and prev[1] == sig:
            continue
        pieces = []
        for m in members:
            data = None
            if m.get("item_id"):
                data = _read_item(case, m["item_id"], 256 * 1024 * 1024)
            elif m.get("derived_id"):
                r = con.execute("SELECT sha256 FROM media_derived WHERE id=?", (m["derived_id"],)).fetchone()
                data = case.cas.read(r[0]) if r and r[0] and case.cas.has(r[0]) else None
            if data is None:
                continue
            cr = None
            if m.get("cr"):
                mm = re.match(r"(\d+)-(\d+)/", str(m["cr"]))
                cr = (int(mm.group(1)), int(mm.group(2)), None) if mm else None
            pieces.append({"url": m["url"], "content_range": cr, "sparse_offset": 0 if m.get("sparse") else None,
                           "data": data, "source": {"item_id": m.get("item_id"), "derived_id": m.get("derived_id")}})
        if not pieces:
            continue
        g = fragments.group(pieces)
        for gr in g:
            runs = gr["runs"]
            if len(gr["pieces"]) < 2:
                continue   # a single cached video is listed under cache objects, not as fragments
            first_item = next((p["source"].get("item_id") for p in gr["pieces"] if p["source"].get("item_id")), None)
            src_item = first_item or (con.execute("SELECT source_item_id FROM media_derived WHERE id=?",
                                                  (gr["pieces"][0]["source"].get("derived_id"),)).fetchone() or [None])[0]
            if src_item is None:
                continue
            for k, (run, blob) in enumerate(zip(runs, gr["assembled"])):
                if run.get("pieces", 1) > 1:
                    did = _put_derived(case, "video_assembly", src_item, f"{gr['key']}#run{k}",
                                       f"assembled_{hashlib.sha256(gr['key'].encode()).hexdigest()[:12]}_{k}.mp4",
                                       blob, "mp4", gr["key"], None,
                                       {"group_key": gr["key"], "run": run, "media_kind": "video",
                                        "derived": "DERIVED: cached pieces concatenated in byte / segment order where "
                                                   "they are provably contiguous; the cached pieces are the evidence"})
                    run["derived_id"] = did or (con.execute(
                        "SELECT id FROM media_derived WHERE source_item_id=? AND kind='video_assembly' AND locator=?",
                        (src_item, f"{gr['key']}#run{k}")).fetchone() or [None])[0]
            data = {"group_key": gr["key"], "mode": gr["mode"], "pieces": len(gr["pieces"]),
                    "runs": [{k2: v for k2, v in r.items()} for r in runs], "gaps": gr["gaps"] or None,
                    "piece_list": [{k2: v for k2, v in p.items() if k2 != "data"} for p in gr["pieces"]][:200],
                    "presence": PRESENT_NOTE,
                    "note": "Grouped by URL (range / segment parameters removed). Runs are concatenated only where "
                            "the pieces are contiguous; gaps are listed."}
            title = f"Web video fragments: {gr['key'][:200]} ({len(gr['pieces'])} piece(s), {len(runs)} run(s))"
            if prev and prev[2]:
                con.execute("UPDATE artifacts SET data=?, title=? WHERE id=?",
                            (json.dumps(data, ensure_ascii=False, default=str), title, prev[2]))
                aid = prev[2]
            else:
                aid = _add_artifact(con, src_item, "web.video_fragment", None, title, data, f"video_group:{gr['key'][:200]}")
            con.execute("INSERT INTO media_video_group(group_key, signature, mode, pieces, runs, gaps, artifact_id, "
                        "updated_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(group_key) DO UPDATE SET signature=excluded."
                        "signature, mode=excluded.mode, pieces=excluded.pieces, runs=excluded.runs, gaps=excluded.gaps, "
                        "artifact_id=excluded.artifact_id, updated_at=excluded.updated_at",
                        (key, sig, gr["mode"], json.dumps(data["piece_list"], default=str),
                         json.dumps(data["runs"], default=str), json.dumps(gr["gaps"]), aid, time.time()))
            n += 1
    return n


# ============================================================================================ API
def _page(page, page_size) -> tuple[int, int]:
    ps = max(1, min(int(page_size or 100), MAX_PAGE))
    return max(1, int(page or 1)), ps


def _has_tables(con) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name='media_derived'").fetchone())


@router.get("/cases/{c}/media-artifacts/summary")
def get_summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        types = dict(con.execute("SELECT type, COUNT(*) FROM artifacts WHERE type IN ('media.thumbnail', "
                                 "'media.live_photo', 'media.motion_photo', 'media.played', 'web.cache_object', "
                                 "'web.video_fragment') GROUP BY type").fetchall())
        st = dict(con.execute("SELECT source_status, COUNT(*) FROM media_thumb_status GROUP BY 1").fetchall()) \
            if _has_tables(con) else {}
        fmt = dict(con.execute("SELECT cache_format, COUNT(*) FROM media_thumb_status GROUP BY 1").fetchall()) \
            if _has_tables(con) else {}
        thumbs = len(_thumb_items(con)) + (con.execute("SELECT COUNT(*) FROM media_derived WHERE "
                                                       "kind='quicklook_thumbnail'").fetchone()[0] if _has_tables(con) else 0)
        kinds = dict(con.execute("SELECT json_extract(data, '$.media_kind'), COUNT(*) FROM artifacts WHERE "
                                 "type='web.cache_object' GROUP BY 1").fetchall())
        players = dict(con.execute("SELECT json_extract(data, '$.player'), COUNT(*) FROM artifacts WHERE "
                                   "type='media.played' GROUP BY 1").fetchall())
        motion = con.execute("SELECT COUNT(*) FROM items WHERE is_dir=0 AND meta LIKE '%\"motion_photo\"%' AND "
                             "json_extract(meta, '$.motion_photo.still') IS NOT NULL").fetchone()[0]
    return {"artifact_counts": types, "thumbnails": {"total": thumbs, "by_status": st, "by_format": fmt},
            "cache_objects_by_kind": {k or "other": v for k, v in kinds.items()}, "players": players,
            "motion_photo_videos": motion, "version": VERSION,
            "notes": {"thumbnails": "Thumbnail-to-picture matching: identical SHA-256, the recorded name / path, or a "
                                    "perceptual-hash lead (verify by eye). 'No match' does not prove deletion.",
                      "cache": PRESENT_NOTE}}


def _item_summ(con, ids) -> dict:
    ids = [i for i in set(ids) if i]
    out = {}
    dele = _deleted(con, ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in con.execute(f"SELECT id, name, vpath, thumb_sha256, size, category FROM items WHERE id IN "
                             f"({','.join('?' * len(part))})", part):
            out[r[0]] = {"id": r[0], "name": r[1], "vpath": r[2], "has_thumb": bool(r[3]), "size": r[4],
                         "category": r[5], "deleted": r[0] in dele}
    return out


@router.get("/cases/{c}/media-artifacts/thumbnails")
def get_thumbnails(c: str, request: Request, status: str | None = None, format: str | None = None,
                   page: int = 1, page_size: int = 100):
    page, ps = _page(page, page_size)
    with state_of(request).ro(c) as case:
        con = case.db
        rows = []
        for iid, sha, parent, tc in _thumb_items(con):
            rows.append({"key": f"item:{iid}", "item_id": iid, "derived_id": None, "cache": _j(tc, {})})
        if _has_tables(con):
            for did, src, data, thumb in con.execute("SELECT id, source_item_id, data, thumb_sha256 FROM media_derived "
                                                     "WHERE kind='quicklook_thumbnail' ORDER BY id"):
                d = _j(data, {}) or {}
                rows.append({"key": f"derived:{did}", "item_id": None, "derived_id": did, "source_item_id": src,
                             "has_thumb": bool(thumb), "cache": {"format": "quicklook", **{
                                 k: d.get(k) for k in ("source_path", "source_size", "source_modified", "last_hit",
                                                       "hit_count", "width", "height")}}})
            st = {k: (s, m, b, _j(mt, []), note) for k, s, m, b, mt, note in con.execute(
                "SELECT thumb_key, source_status, method, best_item_id, matches, note FROM media_thumb_status")}
        else:
            st = {}
        for r in rows:
            s = st.get(r["key"])
            r.update({"source_status": s[0] if s else "pending", "method": s[1] if s else None,
                      "best_item_id": s[2] if s else None, "matches": s[3] if s else [],
                      "status_note": s[4] if s else "Not matched yet (computed at ingest finalise)"})
            r["format"] = (r["cache"] or {}).get("format")
        if status:
            rows = [r for r in rows if r["source_status"] == status]
        if format:
            rows = [r for r in rows if r["format"] == format]
        order = {"no_match": 0, "source_deleted": 1, "source_present": 2, "pending": 3}
        rows.sort(key=lambda r: (order.get(r["source_status"], 9), r["key"]))
        total = len(rows)
        rows = rows[(page - 1) * ps:page * ps]
        items = _item_summ(con, [r["item_id"] for r in rows] + [r.get("best_item_id") for r in rows] +
                           [r.get("source_item_id") for r in rows])
        for r in rows:
            r["item"] = items.get(r["item_id"])
            r["best_item"] = items.get(r.get("best_item_id"))
            r["source_item"] = items.get(r.get("source_item_id"))
    return {"total": total, "page": page, "page_size": ps, "rows": rows, "status_text": STATUS_TEXT}


@router.get("/cases/{c}/media-artifacts/live-photos")
def get_live(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        if not _has_tables(con):
            return {"pairs": [], "motion_photos": []}
        pairs = [{"id": i, "content_id": cid, "still_item_id": s, "movie_item_id": m, "method": meth,
                  "artifact_id": aid, "data": _j(d, {})} for i, cid, s, m, meth, aid, d in con.execute(
            "SELECT id, content_id, still_item_id, movie_item_id, method, artifact_id, data FROM media_live_pair "
            "ORDER BY still_item_id, id")]
        motion = []
        for iid, parent, mp in con.execute(
                "SELECT id, parent_id, json_extract(meta, '$.motion_photo') FROM items WHERE is_dir=0 AND "
                "meta LIKE '%\"motion_photo\"%' AND json_extract(meta, '$.motion_photo.still') IS NOT NULL ORDER BY id"):
            motion.append({"video_item_id": iid, "still_item_id": parent, "motion_photo": _j(mp, {})})
        items = _item_summ(con, [p["still_item_id"] for p in pairs] + [p["movie_item_id"] for p in pairs] +
                           [m["video_item_id"] for m in motion] + [m["still_item_id"] for m in motion])
        for p in pairs:
            p["still"], p["movie"] = items.get(p["still_item_id"]), items.get(p["movie_item_id"])
        for m in motion:
            m["still"], m["video"] = items.get(m["still_item_id"]), items.get(m["video_item_id"])
    return {"pairs": pairs, "motion_photos": motion}


def _arts(con, type_, where="", params=(), page=1, ps=100):
    total = con.execute(f"SELECT COUNT(*) FROM artifacts a WHERE a.type=? {where}", (type_, *params)).fetchone()[0]
    rows = con.execute(f"SELECT a.id, a.item_id, a.ts, a.title, a.data, a.locator FROM artifacts a WHERE a.type=? "
                       f"{where} ORDER BY a.ts IS NULL, a.ts DESC, a.id LIMIT ? OFFSET ?",
                       (type_, *params, ps, (page - 1) * ps)).fetchall()
    from analyser.api.util import iso
    return total, [{"id": r[0], "item_id": r[1], "ts": iso(r[2]) if r[2] else None, "title": r[3],
                    "data": _j(r[4], {}), "locator": r[5]} for r in rows]


@router.get("/cases/{c}/media-artifacts/played")
def get_played(c: str, request: Request, player: str | None = None, q: str | None = None, page: int = 1,
               page_size: int = 100):
    page, ps = _page(page, page_size)
    w, p = "", []
    if player:
        w += " AND json_extract(a.data, '$.player') = ?"
        p.append(player)
    if q:
        w += " AND (a.title LIKE ? OR a.data LIKE ?)"
        p += [f"%{q}%", f"%{q}%"]
    with state_of(request).ro(c) as case:
        total, rows = _arts(case.db, "media.played", w, p, page, ps)
        items = _item_summ(case.db, [r["item_id"] for r in rows])
    for r in rows:
        r["source"] = items.get(r["item_id"])
    return {"total": total, "page": page, "page_size": ps, "rows": rows,
            "note": "Media-player history: an MRU / library entry shows the media was opened or listed by the player; "
                    "times are only those the player recorded (MRU key last-written applies to the newest entry)."}


@router.get("/cases/{c}/media-artifacts/cache")
def get_cache(c: str, request: Request, kind: str | None = None, q: str | None = None, page: int = 1,
              page_size: int = 100):
    page, ps = _page(page, page_size)
    w, p = "", []
    if kind and kind != "all":
        w += " AND json_extract(a.data, '$.media_kind') = ?"
        p.append(kind)
    if q:
        w += " AND (a.title LIKE ? OR json_extract(a.data, '$.url') LIKE ?)"
        p += [f"%{q}%", f"%{q}%"]
    with state_of(request).ro(c) as case:
        con = case.db
        total, rows = _arts(con, "web.cache_object", w, p, page, ps)
        # body item = the derived child of the cache entry (same URL), the linked f_ / fsCachedData item, or a
        # derived object in the case store
        for r in rows:
            d = r["data"]
            body = d.get("body_item_id")
            if not body:
                ch = con.execute("SELECT id FROM items WHERE parent_id=? AND json_extract(meta, '$.web_cache.url') IS ? "
                                 "ORDER BY id LIMIT 1", (r["item_id"], d.get("url"))).fetchone()
                body = ch[0] if ch else None
            r["body_item_id"] = body
            r["derived_id"] = d.get("derived_id")
            if r["derived_id"] and _has_tables(con):
                x = con.execute("SELECT thumb_sha256, sha256, size FROM media_derived WHERE id=?", (r["derived_id"],)
                                ).fetchone()
                r["derived"] = {"has_thumb": bool(x and x[0]), "has_content": bool(x and x[1]),
                                "size": x[2] if x else None}
        items = _item_summ(con, [r["item_id"] for r in rows] + [r["body_item_id"] for r in rows])
        for r in rows:
            r["source"] = items.get(r["item_id"])
            r["body"] = items.get(r["body_item_id"])
    return {"total": total, "page": page, "page_size": ps, "rows": rows, "presence": PRESENT_NOTE}


@router.get("/cases/{c}/media-artifacts/video-fragments")
def get_video(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        if not _has_tables(con):
            return {"groups": []}
        groups = [{"id": i, "group_key": k, "mode": m, "pieces": _j(p, []), "runs": _j(r, []), "gaps": _j(g, []),
                   "artifact_id": a} for i, k, m, p, r, g, a in con.execute(
            "SELECT id, group_key, mode, pieces, runs, gaps, artifact_id FROM media_video_group ORDER BY group_key")]
    return {"groups": groups, "presence": PRESENT_NOTE,
            "note": "Assembled runs are DERIVED (concatenation of contiguous cached pieces); the pieces are the "
                    "evidence."}


def _derived(case, did: int):
    if not _has_tables(case.db):
        raise HTTPException(404, "no derived media objects")
    r = case.db.execute("SELECT sha256, thumb_sha256, ext, name FROM media_derived WHERE id=?", (did,)).fetchone()
    if r is None:
        raise HTTPException(404, "derived object not found")
    return r


MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
        "mp4": "video/mp4", "webm": "video/webm"}


@router.get("/cases/{c}/media-artifacts/derived/{did}/content")
def get_derived_content(c: str, did: int, request: Request):
    with state_of(request).ro(c) as case:
        sha, _t, ext, name = _derived(case, did)
        if not sha or not case.cas.has(sha):
            raise HTTPException(404, "content not stored")
        data = case.cas.read(sha)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name or f"derived_{did}")[:120]
    return Response(data, media_type=MIME.get((ext or "").lower(), "application/octet-stream"),
                    headers={"Content-Disposition": f'inline; filename="{safe}"', "X-Content-SHA256": sha,
                             "X-Content-Type-Options": "nosniff"})


@router.get("/cases/{c}/media-artifacts/derived/{did}/thumb")
def get_derived_thumb(c: str, did: int, request: Request):
    with state_of(request).ro(c) as case:
        _s, th, _e, _n = _derived(case, did)
        if not th or not case.cas.has(th):
            raise HTTPException(404, "no preview")
        data = case.cas.read(th)
    return Response(data, media_type="image/jpeg", headers={"X-Content-Type-Options": "nosniff"})
