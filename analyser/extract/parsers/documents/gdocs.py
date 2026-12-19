"""Google Docs / Sheets / Slides: offline copies in Chromium browsers and Google Drive for desktop metadata.

1. Chrome / Edge / Brave IndexedDB for docs.google.com (``.../IndexedDB/https_docs.google.com_0.indexeddb.leveldb/``
   *.log / *.ldb): the Docs offline model keeps document records (id, title, document type, server modified /
   last-synced times) and, for opened documents, the editing commands of the document model. Records are read with
   a minimal LevelDB reader (leveldb_min.py) and the values with a tolerant V8 / Blink value deserializer. From the
   decoded objects: any object with a title and a document id -> document record; Kix ``{"ty": "is", "s": ...}``
   insert-string commands (also inside JSON strings) -> recovered text fragments per document. BEST EFFORT: the
   offline schema is private and changes; values held in external blob files or in compressed wrappers are not
   decoded; text recovered from commands is in command order and may include text that was later deleted.
2. Google Drive for desktop (DriveFS) ``metadata_sqlite_db`` / ``mirror_metadata_sqlite.db``: items table (cloud id,
   title, MIME type, modified / viewed-by-me times, trashed) -> Google Docs-type and office/PDF documents only
   (folders, media and other files are left to the generic SQLite extraction).
"""
from __future__ import annotations

import json
import re
import struct
from typing import Optional

from ._common import art, clip, iso, result, user_of
from ..os_common import unix_any

GAPPS = {"application/vnd.google-apps.document": "Google Docs", "application/vnd.google-apps.spreadsheet":
         "Google Sheets", "application/vnd.google-apps.presentation": "Google Slides",
         "application/vnd.google-apps.drawing": "Google Drawings", "application/vnd.google-apps.form": "Google Forms",
         "application/vnd.google-apps.jam": "Jamboard", "application/vnd.google-apps.site": "Google Sites"}
DOC_MIME = re.compile(r"^application/(pdf|msword|rtf|vnd\.openxmlformats-officedocument\.|vnd\.ms-|"
                      r"vnd\.oasis\.opendocument\.)|^text/(plain|csv)$")
DOCS_PATH = re.compile(r"/indexeddb/https_docs\.google\.com_\d+\.indexeddb\.leveldb/", re.I)


# ================================================================== V8 / Blink value deserializer (tolerant)
class _V8:
    def __init__(self, b: bytes):
        self.b, self.p, self.objs = b, 0, []

    def vi(self) -> int:
        v, s = 0, 0
        while True:
            c = self.b[self.p]
            self.p += 1
            v |= (c & 0x7F) << s
            s += 7
            if not c & 0x80:
                return v

    def val(self, depth: int = 0):
        if depth > 64:
            raise ValueError("too deep")
        b = self.b
        while b[self.p] in (0x00,):
            self.p += 1
        t = chr(b[self.p])
        self.p += 1
        if t == "\xff":
            self.vi()
            return self.val(depth)
        if t in "_0":
            return None
        if t == "T":
            return True
        if t == "F":
            return False
        if t == "I":
            v = self.vi()
            return (v >> 1) ^ -(v & 1)
        if t == "U":
            return self.vi()
        if t == "N":
            v = struct.unpack_from("<d", b, self.p)[0]
            self.p += 8
            return v
        if t == "D":
            v = struct.unpack_from("<d", b, self.p)[0]
            self.p += 8
            return {"__date_ms__": v}
        if t in ('"', "S"):
            n = self.vi()
            s = b[self.p:self.p + n].decode("latin-1" if t == '"' else "utf-8", "replace")
            self.p += n
            return s
        if t == "c":
            n = self.vi()
            s = b[self.p:self.p + n].decode("utf-16-le", "replace")
            self.p += n
            return s
        if t == "o":
            o: dict = {}
            self.objs.append(o)
            while chr(b[self.p]) != "{":
                k = self.val(depth + 1)
                o[str(k)] = self.val(depth + 1)
            self.p += 1
            self.vi()
            return o
        if t == "A":
            n = self.vi()
            arr = []
            self.objs.append(arr)
            for _ in range(n):
                if chr(b[self.p]) == "-":     # hole
                    self.p += 1
                    arr.append(None)
                    continue
                arr.append(self.val(depth + 1))
            while chr(b[self.p]) != "$":
                self.val(depth + 1)
                self.val(depth + 1)
            self.p += 1
            self.vi()
            self.vi()
            return arr
        if t == "a":
            self.vi()
            o = {}
            self.objs.append(o)
            while chr(b[self.p]) != "@":
                k = self.val(depth + 1)
                o[str(k)] = self.val(depth + 1)
            self.p += 1
            self.vi()
            self.vi()
            return list(o.values())
        if t == "^":
            i = self.vi()
            return self.objs[i] if i < len(self.objs) else None
        raise ValueError(f"unsupported V8 tag {t!r}")


def v8_value(b: bytes):
    """Decode a Chromium IndexedDB value (optional varint version prefix + Blink/V8 envelope)."""
    for start in [i for i in range(min(len(b), 12)) if b[i] == 0xFF] or [0]:
        try:
            return _V8(b[start:]).val()
        except (IndexError, ValueError, struct.error, UnicodeDecodeError):
            continue
    return None


# ================================================================== Docs offline model walk
_ID_KEYS = ("id", "docId", "documentId", "doc_id", "resourceId")
_TIME_KEYS = re.compile(r"(?i)(modified|timestamp|lastsynced|synced|time|date)")


def _walk(o, cb, depth=0):
    if depth > 40:
        return
    cb(o)
    if isinstance(o, dict):
        for v in o.values():
            _walk(v, cb, depth + 1)
    elif isinstance(o, list):
        for v in o:
            _walk(v, cb, depth + 1)
    elif isinstance(o, str) and len(o) > 10 and ('"ty"' in o or '"title"' in o) and o.lstrip()[:1] in "[{":
        try:
            _walk(json.loads(o), cb, depth + 1)
        except ValueError:
            pass


def _ts_of(d: dict) -> tuple[Optional[float], Optional[str]]:
    for k, v in d.items():
        if _TIME_KEYS.search(k):
            if isinstance(v, dict) and "__date_ms__" in v:
                v = v["__date_ms__"]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                t = unix_any(v)
                if t:
                    return t, k
    return None, None


def indexeddb(data: bytes, name: str, path: str, limit: int) -> Optional[dict]:
    from .leveldb_min import records
    docs: dict = {}
    texts: dict = {}
    deleted = 0
    n = 0
    for seq, key, val in records(name, data):
        n += 1
        if val is None:
            deleted += 1
            continue
        obj = v8_value(val)
        if obj is None:
            continue
        ctx = {"doc": None}
        if isinstance(obj, dict):
            ctx["doc"] = next((obj[k] for k in _ID_KEYS if isinstance(obj.get(k), str)), None)

        def cb(o, ctx=ctx, seq=seq):
            if not isinstance(o, dict):
                return
            did = next((o[k] for k in _ID_KEYS if isinstance(o.get(k), str) and len(o[k]) >= 10), None)
            if did and isinstance(o.get("title"), str):
                t, basis = _ts_of(o)
                cur = docs.setdefault(did, {"id": did})
                cur.update({k: v for k, v in (("title", o["title"]), ("type", o.get("documentType") or
                                                                      o.get("type") or o.get("docType")))
                            if v})
                if t and (not cur.get("ts") or t > cur["ts"]):
                    cur["ts"], cur["ts_basis"] = t, basis
                cur["seq"] = max(cur.get("seq", 0), seq)
            if o.get("ty") == "is" and isinstance(o.get("s"), str):
                texts.setdefault(ctx["doc"] or "?", []).append(o["s"])
        _walk(obj, cb)
    if not docs and not texts:
        return None
    arts, lines = [], []
    user = user_of(path)
    for did in sorted(set(docs) | {k for k in texts if k != "?"}):
        if len(arts) >= limit:
            break
        d = docs.get(did, {"id": did})
        txt = "".join(texts.get(did, []))
        kind = {"kix": "Google Docs", "ritz": "Google Sheets", "punch": "Google Slides"}.get(str(d.get("type")),
                                                                                             d.get("type"))
        arts.append(art("document.cloud", d.get("ts"), f"Google Docs offline: {d.get('title') or did}",
                        {"application": "Google Docs offline (browser IndexedDB)", "kind": "gdocs_offline",
                         "document_id": did, "title": d.get("title"), "document_type": kind,
                         "url": f"https://docs.google.com/document/d/{did}" if kind in (None, "Google Docs") else None,
                         "recovered_text": clip(txt) or None, "modified": iso(d.get("ts")),
                         "ts_basis": f"'{d['ts_basis']}' field of the offline record" if d.get("ts_basis") else None,
                         "leveldb_sequence": d.get("seq"), "user": user},
                        f"gdocs:{name}:{did}", "google_docs"))
        lines.append(f"--- Google Docs offline: {d.get('title') or '(no title)'} [{did}] ---" + (f"\n{txt}" if txt
                                                                                                   else ""))
    orphan = "".join(texts.get("?", []))
    if orphan:
        lines.append("--- Google Docs offline: text fragments (document not identified) ---\n" + orphan)
    return result(arts, "\n\n".join(lines), {"document_artifact": "gdocs_offline_indexeddb", "leveldb_records": n,
                                             "leveldb_deleted_keys": deleted or None}, "partial",
                  "Google Docs offline (Chromium IndexedDB / LevelDB): BEST EFFORT decoding of a private, changing "
                  "schema - document titles / ids / times and text from insert commands where decodable.")


# ================================================================== Google Drive for desktop
def is_drivefs_name(low: str) -> bool:
    return low in ("metadata_sqlite_db", "mirror_metadata_sqlite.db", "mirror_metadata_sqlite")


def drivefs(conn, name: str, path: str, limit: int) -> Optional[dict]:
    from ..os_common import cols, tables
    ts_ = tables(conn)
    tbl = "items" if "items" in ts_ else ("mirror_item" if "mirror_item" in ts_ else None)
    if not tbl:
        return None
    c = cols(conn, tbl)

    def pick(*names):
        return next((n for n in names if n in c), None)
    title = pick("local_title", "title", "local_filename", "filename", "name")
    if not title:
        return None
    fields = {"id": pick("id", "cloud_id", "doc_id"), "title": title, "mime": pick("mime_type", "mimetype"),
              "modified": pick("modified_date", "modified_time", "local_mtime", "mtime"),
              "viewed": pick("viewed_by_me_date"), "trashed": pick("trashed"), "folder": pick("is_folder"),
              "size": pick("file_size", "size"), "owner": pick("is_owner")}
    sel = ", ".join(f'"{v}"' if v else "NULL" for v in fields.values())
    arts, lines = [], []
    user = user_of(path)
    for row in conn.execute(f'SELECT {sel} FROM "{tbl}"'):
        r = dict(zip(fields, row))
        mime = r["mime"] or ""
        ttl = r["title"] or ""
        if r["folder"]:
            continue
        app = GAPPS.get(mime)
        if not (app or DOC_MIME.search(mime) or re.search(r"\.(gdoc|gsheet|gslides)$", ttl, re.I)):
            continue
        if len(arts) >= limit:
            break
        mts, vts = unix_any(r["modified"]), unix_any(r["viewed"])
        arts.append(art("document.cloud", mts, f"Google Drive document: {ttl}" + (" [trashed]" if r["trashed"] else ""),
                        {"application": "Google Drive for desktop", "kind": "drivefs_item", "title": ttl,
                         "document_id": r["id"], "mime_type": mime or None, "document_type": app,
                         "modified": iso(mts), "viewed_by_me": iso(vts), "trashed": bool(r["trashed"]) or None,
                         "size": r["size"], "is_owner": bool(r["owner"]) if r["owner"] is not None else None,
                         "user": user, "ts_basis": "modified_date (cloud modified time, UTC)" if mts else None},
                        f"drivefs:{name}:{r['id'] or ttl}", "google_drive"))
        lines.append(f"{ttl}  [{app or mime}]  id={r['id']}  modified={iso(mts) or '?'}")
    if not arts:
        return None
    return result(arts, "Google Drive for desktop - documents\n" + "\n".join(lines),
                  {"document_artifact": "drivefs_documents", "documents": len(arts)},
                  note="Google Drive for desktop metadata: Google Docs-type and office / PDF documents listed "
                       "(the generic SQLite extraction is kept as well).")
