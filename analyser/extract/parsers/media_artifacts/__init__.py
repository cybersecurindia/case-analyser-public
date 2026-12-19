"""Media artifacts (docs/validation/media-artifacts.md): thumbnail caches, Quick Look, Live / Motion Photos,
media-player history and browser-cache objects.

Three entry points, all additive and never raising into the pipeline:
  ``candidate(name, ti, opts)`` + ``run(opener, name, size, ti, opts)``  per-item analysis hook (called from
        parsers/windows.run before the other OS recognisers) -> analyse-result dict or None
  ``sniff_hint(ti, head, name, opener)``  container kind for items whose content holds derived objects
        ('media_thumbcache', 'media_thumbsdb', 'media_motion_photo', 'web_cache_entry', 'web_cache_safari')
  ``expand(kind, src, sink, outer_name)``  derived child items (thumbnail pictures, cached bodies, embedded videos)
        through the container sink, so they get hashes, thumbnails, EXIF and picture fingerprints like any file.
Multi-file caches (Chromium blockfile index + data_N, Quick Look index.sqlite + thumbnails.data, Safari fsCachedData)
are resolved at ingest finalise by analyser/features/media_artifacts.py.
"""
from __future__ import annotations

import re
from typing import Optional

from .. import art

VERSION = "media-artifacts-1"
KINDS = {"media_thumbcache", "media_thumbsdb", "media_motion_photo", "web_cache_entry", "web_cache_safari"}
MAX_READ = 512 * 1024 * 1024
CHILD_KINDS = {"picture", "video", "video_segment", "audio", "playlist", "document"}   # cached bodies made items
SQLITE = b"SQLite format 3\x00"


def _base(name: str) -> str:
    return re.split(r"[\\/]", name or "")[-1]


def _path(opts) -> str:
    return (getattr(opts, "logical_path", None) or "").replace("\\", "/")


def _read(opener, cap: int = MAX_READ) -> bytes:
    with opener() as f:
        return f.read(cap)


# ============================================================================================ per-item analysis
def candidate(name: str, ti, opts) -> bool:
    from . import players
    from ..browser_cache import looks_like_entry_name
    low = _base(name).lower()
    p = _path(opts).lower()
    return (low.startswith("thumbcache_") or low in ("thumbs.db", "ehthumbs.db", "ehthumbs_vista.db", "index.sqlite",
                                                    "cache.db", "medialibrary.db", "vlc_media.db",
                                                    "medialibrary.sqlite")
            or bool(players.INI_NAMES.match(low)) or bool(players.XSPF.search(low))
            or low.endswith(("_0", "_s")) or looks_like_entry_name(_base(name))
            or "/cache2/entries/" in p or "quicklook" in p or "org.videolan" in p)


def run(opener, name: str, size: int, ti, opts) -> Optional[dict]:
    base = _base(name)
    low = base.lower()
    path = _path(opts)
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    with opener() as f:
        head = f.read(65536)
    from . import players, thumbcache
    from .. import browser_cache as bc
    r = None
    if thumbcache.is_thumbcache(head):
        r = _thumbcache(_read(opener), base)
    elif thumbcache.is_thumbsdb(head, base):
        r = _thumbsdb(_read(opener), base)
    elif bc.is_simple(head) and low.endswith(("_0", "_s")):
        r = _web_entry(bc.parse_simple_entry(_read(opener), base), base)
    elif bc.looks_like_entry_name(base) and ("/cache2/entries/" in path.lower() or not path):
        r = _web_entry(bc.parse_firefox_entry(_read(opener), base), base)
    elif head[:16] == SQLITE:
        r = _sqlite(opener, base, low, path, size, limit, opts)
    elif players.INI_NAMES.match(low):
        from ..os_common import text_of
        arts = players.parse_ini(text_of(_read(opener, 16 * 1024 * 1024)), base)
        r = _result(arts, f"{base}: media-player history") if arts else None
    elif players.XSPF.search(low) and b"<playlist" in head[:4096]:
        from ..os_common import text_of
        arts = players.parse_xspf(text_of(_read(opener, 64 * 1024 * 1024)), base)
        r = _result(arts, f"{base}: VLC playlist") if arts else None
    if r is None:
        return None
    m = r.setdefault("meta", {})
    m.setdefault("media_artifact", True)
    m.setdefault("media_artifacts_version", VERSION)
    m.setdefault("support_level", "full")
    return r


def _result(arts: list, head_line: str, meta: Optional[dict] = None, extra_text: str = "") -> dict:
    lines = [head_line] + [a["title"] for a in arts[:20000]]
    return {"text": "\n".join(lines) + (("\n\n" + extra_text) if extra_text else ""), "meta": meta or {},
            "artifacts": arts}


def _thumbcache(data: bytes, base: str) -> dict:
    from . import thumbcache
    h, entries = thumbcache.parse_thumbcache(data)
    arts = []
    for e in entries:
        if e.get("empty"):
            continue
        d = {"cache_format": "thumbcache", "cache_file": base, "windows_version": h["windows"],
             "cache_entry_hash": e["hash"], "identifier": e.get("identifier"), "width": e.get("width"),
             "height": e.get("height"), "extension": e.get("extension"), "image_format": e.get("ext"),
             "image_size": e.get("data_size"), "entry_offset": e["offset"], "image_offset": e["data_offset"],
             "child_name": f"{e['hash']}.{e.get('ext') or 'bin'}",
             "note": "Thumbnail present in the Explorer thumbnail cache. Its source file is not named by the cache; "
                     "see the case-level match (identical / similar picture, deleted source)."}
        arts.append(art("media.thumbnail", None, f"Thumbnail cache entry {e['hash']} ({base}, "
                        f"{e.get('width') or '?'}x{e.get('height') or '?'} {e.get('ext')})",
                        {k: v for k, v in d.items() if v not in (None, "")}, f"thumbcache:offset={e['offset']}"))
    meta = {"thumbcache": {"format_version": h["version"], "windows": h["windows"], "cache_type": h["cache_type"],
                           "entries": len(entries), "with_image": len(arts),
                           "resynchronised_at": h.get("resynchronised_at")}}
    return _result(arts, f"{base}: Windows thumbnail cache ({h['windows']}), {len(arts)} thumbnails", meta)


def _thumbsdb(data: bytes, base: str) -> dict:
    from . import thumbcache
    info, entries = thumbcache.parse_thumbsdb(data)
    arts = []
    for e in entries:
        d = {"cache_format": "thumbs.db", "cache_file": base, "stream": e["stream"],
             "original_name": e.get("original_name"), "source_modified": e.get("source_modified"),
             "image_format": e.get("ext"), "image_size": e.get("data_size"), "child_name": _thumbsdb_child(e),
             "time_basis": "source file modification time recorded in the Catalog (UTC)"
             if e.get("source_modified") else None}
        arts.append(art("media.thumbnail", e.get("source_modified_ts"),
                        f"Thumbs.db thumbnail: {e.get('original_name') or e['stream']}",
                        {k: v for k, v in d.items() if v not in (None, "")}, f"ole:stream={e['stream']}"))
    return _result(arts, f"{base}: Thumbs.db ({len(arts)} thumbnails)", {"thumbsdb": info})


def _thumbsdb_child(e: dict) -> str:
    nm = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", e.get("original_name") or "")[:120]
    ext = e.get("ext") or "jpg"
    if nm.lower().endswith("." + ext) or (ext == "jpg" and nm.lower().endswith(".jpeg")):
        return f"thumb_{e['stream']}_{nm}"
    return f"thumb_{e['stream']}" + (f"_{nm}" if nm else "") + f".{ext}"


def _web_entry(obj, base: str) -> Optional[dict]:
    if obj is None:
        return None
    s = obj.summary()
    ts, basis = obj.best_time()
    if basis:
        s["time_basis"] = f"cache {basis.replace('_', ' ')} (UTC)"
    a = art("web.cache_object", ts, f"In cache: {obj.url or obj.key}"[:300], s,
            f"cache:{obj.cache_format};file={base}")
    text = "\n".join(filter(None, [obj.url, obj.key if obj.key != obj.url else None, obj.status_line] +
                            [f"{k}: {v}" for k, v in obj.headers]))
    meta = {"web_cache": {"cache_format": obj.cache_format, "url": obj.url, "content_type": obj.content_type,
                          "media_kind": obj.media_kind(), "stored_body_size": s.get("stored_body_size")}}
    return {"text": text, "meta": meta, "artifacts": [a], "doc_time": None}


def _sqlite(opener, base, low, path, size, limit, opts) -> Optional[dict]:
    from ..os_common import sqlite_conn, tables, with_generic
    from . import players, quicklook
    from .. import browser_cache as bc
    with sqlite_conn(opener, opts) as conn:
        t = tables(conn)
        if low == "index.sqlite" and quicklook.is_index(t, path):
            rows = quicklook.read_index(conn, limit)
            arts = []
            for d in rows:
                dd = {"cache_format": "quicklook", "cache_file": base, "source_path": d.get("source_path"),
                      "source_size": d.get("source_size"), "source_modified": d.get("source_modified"),
                      "last_hit": d.get("last_hit"), "hit_count": d.get("hit_count"), "width": d.get("width"),
                      "height": d.get("height"), "bitmap_offset": d.get("bitmapdata_location"),
                      "bitmap_length": d.get("bitmapdata_length"), "thumbnail_rowid": d.get("thumbnail_rowid"),
                      "time_basis": "last_hit_date (Mac absolute time, UTC)" if d.get("last_hit") else None,
                      "note": "The picture itself is in thumbnails.data next to index.sqlite (rendered at ingest "
                              "finalise when that file is in the case)."}
                arts.append(art("media.thumbnail", d.get("last_hit_ts"),
                                f"Quick Look thumbnail: {d.get('source_path') or d.get('file_name')}",
                                {k: v for k, v in dd.items() if v not in (None, "")},
                                f"table=thumbnails;rowid={d['thumbnail_rowid']}"))
            r = _result(arts, f"{base}: macOS Quick Look thumbnail cache ({len(arts)} thumbnails)",
                        {"quicklook": {"thumbnails": len(arts)}})
        elif bc.is_cachedb(t):
            arts = []
            for obj in bc.parse_safari_cachedb(conn, None, base, limit):
                r1 = _web_entry(obj, base)
                if r1:
                    arts.extend(r1["artifacts"])
            r = _result(arts, f"{base}: WebKit / CFNetwork cache ({len(arts)} cached objects)",
                        {"web_cache": {"cache_format": "safari_cachedb", "entries": len(arts)}})
        else:
            k = players.sqlite_kind(t)
            if not k:
                return None
            arts = players.parse_sqlite(conn, k, base, limit)
            r = _result(arts, f"{base}: VLC media library ({len(arts)} played / resumed media)")
    return with_generic(opener, size, opts, base, r)


# ============================================================================================ sniff + expand
def sniff_hint(ti, head: bytes, name: str, opener) -> Optional[str]:
    """Container kind for an item holding derived objects, or None. Cheap: head checks, one tail read for cache2."""
    from . import livephoto, thumbcache
    from .. import browser_cache as bc
    base = _base(name)
    low = base.lower()
    if thumbcache.is_thumbcache(head):
        if getattr(ti, "category", "") == "Unknown":
            ti.category = "Data File"
        return "media_thumbcache"
    if thumbcache.is_thumbsdb(head, base):
        return "media_thumbsdb"
    if bc.is_simple(head) and (low.endswith("_0") or low.endswith("_s")):
        if getattr(ti, "category", "") == "Unknown":
            ti.category = "Web History"
        return "web_cache_entry"
    if low == "cache.db" and head[:16] == SQLITE:
        return "web_cache_safari"
    if bc.looks_like_entry_name(base) and opener is not None:
        try:
            with opener() as f:
                f.seek(0, 2)
                size = f.tell()
                if size < 64:
                    return None
                f.seek(size - 4)
                off = bc.firefox.metadata_offset(f.read(4), size)
                if off is None:
                    return None
                f.seek(off)
                meta = f.read(4096)
            nchunks = (off + 262143) // 262144
            p = 4 + 2 * nchunks
            if len(meta) >= p + 4 and int.from_bytes(meta[p:p + 4], "big") in (1, 2, 3):
                return "web_cache_entry"
        except Exception:  # noqa: BLE001
            return None
        return None
    if getattr(ti, "ext", "") == "jpg" and livephoto.motion_photo_hint(head):
        return "media_motion_photo"
    return None


def expand(kind: str, src, sink, outer_name: str) -> None:
    from . import thumbcache
    from .. import browser_cache as bc
    base = _base(outer_name)
    if kind == "media_thumbcache":
        h, entries = thumbcache.parse_thumbcache(src.bytes())
        for e in entries:
            if e.get("empty"):
                continue
            sink.add_bytes(f"{e['hash']}.{e.get('ext') or 'bin'}", e["image"])
            sink.children[-1]["meta"] = {"thumbnail_cache": {
                "format": "thumbcache", "windows": h["windows"], "cache_file": base, "cache_entry_hash": e["hash"],
                "identifier": e.get("identifier"), "width": e.get("width"), "height": e.get("height"),
                "entry_offset": e["offset"], "image_offset": e["data_offset"], "image_size": e["data_size"],
                "derived": "thumbnail picture exported unchanged from the cache entry"}}
    elif kind == "media_thumbsdb":
        info, entries = thumbcache.parse_thumbsdb(src.bytes())
        for e in entries:
            sink.add_bytes(_thumbsdb_child(e), e["image"], mtime=None)
            sink.children[-1]["meta"] = {"thumbnail_cache": {
                "format": "thumbs.db", "cache_file": base, "stream": e["stream"], "stream_offset": e["stream_offset"],
                "original_name": e.get("original_name"), "source_modified": e.get("source_modified"),
                "derived": "thumbnail picture exported from the OLE stream (stream header removed)"}}
    elif kind == "media_motion_photo":
        from . import livephoto
        with src.open() as f:
            f.seek(0, 2)
            size = f.tell()
            loc = livephoto.locate_motion_video(f, size)
            if not loc:
                return
            f.seek(loc["offset"])
            data = f.read(loc["length"])
        stem = base.rsplit(".", 1)[0]
        sink.add_bytes(f"{stem}_motion.mp4", data)
        sink.children[-1]["meta"] = {"motion_photo": {
            "still": base, "offset": loc["offset"], "length": loc["length"], "method": loc["method"],
            "xmp": loc.get("xmp"), "derived": "video embedded in the Motion Photo JPEG, exported unchanged"}}
        sink.item_meta["motion_photo"] = {"video_offset": loc["offset"], "video_length": loc["length"],
                                          "method": loc["method"]}
    elif kind == "web_cache_entry":
        data = src.bytes()
        obj = bc.parse_simple_entry(data, base) if bc.is_simple(data[:8]) else bc.parse_firefox_entry(data, base)
        if obj is None:
            return
        _emit_body(obj, sink, base)
    elif kind == "web_cache_safari":
        import os
        import sqlite3
        import tempfile
        import pathlib
        fd, tmp = tempfile.mkstemp(prefix="ca_wc_", suffix=".sqlite", dir=getattr(sink, "tmp_dir", None))
        try:
            with os.fdopen(fd, "wb") as out, src.open() as f:
                while True:
                    b = f.read(4 * 1024 * 1024)
                    if not b:
                        break
                    out.write(b)
            conn = sqlite3.connect(pathlib.Path(tmp).as_uri() + "?mode=ro&immutable=1", uri=True)
            try:
                try:
                    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                except sqlite3.Error:
                    return
                if not bc.is_cachedb(names):
                    return   # another app's 'Cache.db': not a CFNetwork cache, nothing to expand
                for obj in bc.parse_safari_cachedb(conn, None, base):
                    _emit_body(obj, sink, base)
            finally:
                conn.close()
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _child_name(obj, suffix: str = "") -> str:
    from urllib.parse import unquote, urlsplit
    last = unquote(urlsplit(obj.url or "").path.rsplit("/", 1)[-1])
    last = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", last)[:100] or "body"
    ext = obj.ext()
    if not last.lower().endswith("." + ext):
        last = f"{last}.{ext}"
    return (f"{suffix}_" if suffix else "") + last


def _emit_body(obj, sink, base: str) -> None:
    from .. import browser_cache as bc
    kind = obj.media_kind()
    if obj.cache_format == "chromium_sparse":
        data, gaps = bc.sparse_assemble(obj)
        note = "contiguous prefix of the sparse (range-request) entry" + (f"; gap at {gaps[0]}" if gaps else "")
        dec_note = None
    else:
        if kind not in CHILD_KINDS or obj.body is None:
            return
        data, dec_note = obj.decoded_body()
        note = "cached response body" + ("" if not dec_note else f" ({dec_note})")
        if data is None:
            data = obj.body
            note = "cached response body as stored (" + (dec_note or "not decoded") + ")"
    if not data:
        return
    tag = f"entry{obj.provenance.get('entry_id')}" if obj.cache_format == "safari_cachedb" else ""
    sink.add_bytes(_child_name(obj, tag), data)
    sink.children[-1]["meta"] = {"web_cache": {
        "cache_format": obj.cache_format, "cache_file": base, "url": obj.url, "content_type": obj.content_type,
        "content_encoding": obj.content_encoding, "media_kind": kind, "stored_body_size": obj.body_size,
        "content_range": obj.summary().get("content_range"), "provenance": obj.provenance or None,
        "sparse_ranges": [[o, len(b)] for o, b in obj.sparse][:200] or None,
        "cache_times": {k: v for k, v in obj.summary().get("cache_times", {}).items()} or None,
        "derived": note, "presence": bc.PRESENT_NOTE}}
