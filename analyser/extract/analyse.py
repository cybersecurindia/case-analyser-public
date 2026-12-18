"""analyse(): per-item text, metadata, artifacts, comms, entities, thumbnail, simhash, language.

Never raises. Runs in worker processes; inputs/outputs are picklable.
"""
from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import tempfile
import time
import zipfile
from typing import BinaryIO, Callable, Optional

from .model import Analysis, AnalyseOptions, TypeInfo
from .textutil import decode_bytes, iso, strings, tidy

CONTAINER_KINDS = {"zip", "7z", "rar", "tar", "gz", "bz2", "xz", "cab", "iso", "mbox", "pst"}
IMAGE_KINDS = {"jpg", "png", "gif", "webp", "bmp", "tif", "psd", "ico"}
BMFF_KINDS = {"mp4", "mov", "3gp", "m4a", "heic", "avif"}
STRINGS_KINDS = {"exe", "elf", "macho", "evtx", "regf", "lnk", "ole", "swf", ""}
SQLITE_MAX = 2 * 1024 * 1024 * 1024
STRINGS_MAX_READ = 32 * 1024 * 1024
DB_TIME_BUDGET = 60.0


def _read(opener, limit: int) -> tuple[bytes, bool]:
    with opener() as f:
        data = f.read(limit + 1)
    return data[:limit], len(data) > limit


def _jsonable(o):
    try:
        return json.loads(json.dumps(o, default=str, ensure_ascii=False))
    except Exception:
        return {}


# ------------------------------------------------------------------ sqlite

def _sqlite(opener, size: int, opts: AnalyseOptions, a: Analysis) -> None:
    from .parsers import art
    from .parsers.browser import is_chromium, is_firefox, parse_chromium, parse_firefox
    from .parsers.chats import parse_phone_db
    if size > SQLITE_MAX:
        a.status, a.status_detail = "limit", f"database larger than {SQLITE_MAX >> 20} MiB not parsed"
        return
    fd, tmp = tempfile.mkstemp(prefix="ca_", suffix=".sqlite")
    conn = None
    try:
        with os.fdopen(fd, "wb") as out, opener() as src:
            while True:
                b = src.read(4 * 1024 * 1024)
                if not b:
                    break
                out.write(b)
        uri = pathlib.Path(tmp).as_uri() + "?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True)
        conn.text_factory = lambda b: b.decode("utf-8", "replace")
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        tset = set(tables)
        meta_tables = {}
        buf, n = [], 0
        t0 = time.monotonic()
        for t in tables[:1000]:
            try:
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')]
                cnt = conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
            except sqlite3.Error:
                continue
            meta_tables[t] = cnt
            a.artifacts.append(art("db.table", None, f"{t} ({cnt} rows)",
                                   {"table": t, "columns": cols[:200], "row_count": cnt}, f"table={t}"))
            if n >= opts.max_text_chars or time.monotonic() - t0 > DB_TIME_BUDGET or not cnt:
                continue
            buf.append(f"\n=== Table: {t} ({cnt} rows) ===\n" + "\t".join(cols) + "\n")
            try:
                for row in conn.execute(f'SELECT * FROM "{t}" LIMIT {int(opts.max_db_rows)}'):
                    vals = []
                    for v in row:
                        if v is None or isinstance(v, bytes):
                            vals.append("")
                        else:
                            vals.append(str(v)[:2000])
                    line = "\t".join(vals).rstrip("\t")
                    if line:
                        buf.append(line + "\n")
                        n += len(line)
            except sqlite3.Error:
                pass
        a.meta["tables"] = meta_tables
        a.text = "".join(buf)[: opts.max_text_chars]
        extra = []
        if is_chromium(tset):
            extra = parse_chromium(conn, tset, opts.max_artifacts)
            a.meta["parser"] = "chromium-history"
        elif is_firefox(tset):
            extra = parse_firefox(conn, tset, opts.max_artifacts)
            a.meta["parser"] = "firefox-places"
        else:
            r = parse_phone_db(conn, tset, opts.max_artifacts)
            if r:
                extra, comms, m = r
                base = len(a.artifacts)
                for c in comms:
                    if c.get("artifact_index") is not None:
                        c["artifact_index"] += base
                a.comms.extend(comms)
                a.meta["parser"] = m.get("app")
                a.meta["messages"] = m.get("messages")
        a.artifacts.extend(extra)
    except sqlite3.DatabaseError as e:
        a.status, a.status_detail = "corrupt", f"sqlite: {e}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        try:
            os.remove(tmp)
        except OSError:
            pass


# ------------------------------------------------------------------ dispatch

def _apply(a: Analysis, r: dict) -> None:
    if r.get("text"):
        a.text = r["text"]
    if r.get("meta"):
        a.meta.update(r["meta"])
    if r.get("doc_time") and not a.doc_time:
        a.doc_time = r["doc_time"]
    if r.get("artifacts"):
        a.artifacts.extend(r["artifacts"])
    if r.get("thumb"):
        a.thumb = r["thumb"]


FORMAT_KINDS = {"doc", "xls", "ppt", "odt", "ods", "odp", "odg", "fodt", "fods", "fodp", "fodg", "rtf", "epub", "pub",
                "vsd", "mpp", "wps", "hwp", "ole", "wpd", "one", "djvu", "dbf", "mdb", "xps", "vsdx", "mobi", "fb2",
                "hwpx", "hwp3", "wordml", "spreadsheetml", "uof", "mif", "idml", "ipynb", "webarchive", "odb", "wk1",
                "wb", "xl4", "wri", "pages", "numbers", "key", "md", "adoc", "rst", "tex", "xlsb", "chm", "fm"}
OFFICE_ENC_KINDS = {"docx", "xlsx", "pptx", "docm", "xlsm", "pptm", "xlsb", "doc", "xls", "ppt", "pps", "dotx", "xltx",
                    "potx", "dot", "xlt", "pot"}


def _apply_result(a: Analysis, r: dict) -> None:
    _apply(a, r)
    if r.get("status") and r["status"] != "ok":
        a.status, a.status_detail = r["status"], r.get("status_detail")


def _decrypt_office(opener, name: str, size: int, ti: TypeInfo, opts: AnalyseOptions, a: Analysis,
                    extra_ents: list) -> None:
    """Encrypted Office documents: identify the scheme, try the case password list (+ Excel's default key)."""
    import io as _io
    from .formats import crypto
    from .sniff import sniff
    data, _t = _read(opener, opts.max_read_bytes)
    dec, idx, label = crypto.decrypt(data, list(opts.passwords or []))
    a.meta["encryption"] = label
    if dec is None:
        a.status = "encrypted"
        a.status_detail = f"{label}: " + ("none of the supplied passwords worked" if opts.passwords
                                          else "password required")
        a.meta["support_level"] = "detected"
        a.meta["support_note"] = (f"Password-protected Office document ({label}); content is not readable without "
                                  "the password. Add it to the case password list and re-process.")
        return

    def op2():
        return _io.BytesIO(dec)
    ti2 = sniff(dec[:65536], name, op2)
    if ti2.category == "Encrypted":
        a.status, a.status_detail = "encrypted", f"{label}: nested encryption"
        return
    _run(op2, name, len(dec), ti2, opts, a, extra_ents)
    a.meta["decrypted"] = True
    if idx is not None and idx >= 0:
        a.meta["password_index"] = idx
    if idx == -1:
        a.meta["decrypted_with"] = "Excel default key (VelvetSweatshop)"
    a.meta["decrypted_type"] = ti2.ext


def _run(opener, name: str, size: int, ti: TypeInfo, opts: AnalyseOptions, a: Analysis, extra_ents: list):
    from . import docs, mail, media, pim
    k = ti.ext or ""
    cat = ti.category

    if k == "ooxml-enc" or (cat == "Encrypted" and (k in OFFICE_ENC_KINDS or
                                                    ti.mime == "application/x-encrypted-office")):
        _decrypt_office(opener, name, size, ti, opts, a, extra_ents)
        return
    if cat == "Encrypted" and k not in mail.MAIL_KINDS:
        a.status, a.status_detail = "encrypted", "encrypted content"
        return
    if k in CONTAINER_KINDS or cat in ("Folder",):
        return  # expanded by ingest
    if k in FORMAT_KINDS:
        from . import formats
        r = formats.extract(k, opener, name, size, ti, opts)
        if r is not None:
            _apply_result(a, r)
            return

    if k == "pdf":
        with opener() as f:
            try:
                _apply(a, docs.extract_pdf(f, opts))
            except docs.Encrypted as e:
                a.status, a.status_detail = "encrypted", str(e)
        return
    if k in ("docx", "pptx", "xlsx"):
        import io as _io
        from .formats import ooxml
        fn = {"docx": docs.extract_docx, "pptx": docs.extract_pptx, "xlsx": docs.extract_xlsx}[k]
        data, _t = _read(opener, opts.max_read_bytes)
        try:
            strict = ooxml.is_strict(data)
            if strict:
                data = ooxml.strict_to_transitional(data)
            _apply(a, fn(_io.BytesIO(data), opts))
            if strict:
                a.meta["ooxml_strict"] = True
            vt, vm = ooxml.vba_from_package(data)
            if vm:
                a.meta.update(vm)
                if vt:
                    a.text = (a.text or "") + "\n\n" + vt
            a.meta.setdefault("support_level", "full")
        except zipfile.BadZipFile as e:
            a.status, a.status_detail = "corrupt", f"zip: {e}"
        return
    if k in mail.MAIL_KINDS:  # eml msg mht tnef p7m pgp toc — mail agent (analyser/extract/mail.py)
        data, trunc = _read(opener, opts.max_read_bytes)
        r = mail.analyse_mail(k, data, name)
        if trunc:
            a.meta["text_truncated"] = True
        if r.get("status"):
            a.status, a.status_detail = r["status"]
        _apply(a, r)
        a.email = r.get("email")
        a.comms.extend(r.get("comms") or [])
        extra_ents.extend(r.get("persons") or [])
        if a.email:
            for key in ("to_addrs", "cc_addrs", "bcc_addrs"):
                for addr in json.loads(a.email[key] or "[]"):
                    if "@" in addr:
                        extra_ents.append(("email", addr, addr))
        return
    if k in IMAGE_KINDS:
        with opener() as f:
            _apply(a, media.extract_image(f, name, opts))
        if opts.ocr or opts.ocr_images:
            _ocr_image(opener, k, opts, a)
        return
    if k in BMFF_KINDS:
        if k in ("heic", "avif"):
            try:
                with opener() as f:
                    _apply(a, media.extract_image(f, name, opts))
                    return
            except Exception:
                pass
        with opener() as f:
            _apply(a, media.extract_isobmff(f, size, name))
        return
    if k == "mp3":
        with opener() as f:
            _apply(a, media.extract_mp3(f))
        return
    if k == "wav":
        with opener() as f:
            _apply(a, media.extract_wav(f))
        return
    if cat in ("Video", "Audio"):
        return
    if k == "sqlite":
        _sqlite(opener, size, opts, a)
        return
    if k == "plist":
        import plistlib
        data, _ = _read(opener, opts.max_read_bytes)
        obj = plistlib.loads(data)
        buf = docs.TextBuf(opts.max_text_chars)
        docs._json_walk(_jsonable(obj), "", buf)
        a.text = buf.text()
        return
    if k == "exe" or k in STRINGS_KINDS or cat in ("Executable", "Unknown"):
        data, _ = _read(opener, min(opts.max_read_bytes, STRINGS_MAX_READ))
        if k == "exe":
            a.meta.update(media.extract_pe(data[:65536]))
            a.text = strings(data, limit=opts.max_text_chars)
        else:
            from .formats.common import robust_strings
            a.text = robust_strings(data, limit=opts.max_text_chars)
            a.meta["extraction"] = "strings"
            a.meta["support_level"] = "detected"
            a.meta["support_note"] = ("Unrecognised binary format: readable ASCII/UTF-16 strings indexed so the "
                                      "content stays searchable.")
        return

    # ---- text family
    data, trunc = _read(opener, opts.max_read_bytes)
    if trunc:
        a.meta["text_truncated"] = True
    if k in ("html", "svg"):
        _apply(a, docs.extract_html(data, opts) if k == "html" else docs.extract_xml(data, opts))
        return
    if k == "xml":
        _apply(a, docs.extract_xml(data, opts))
        if len((a.text or "").strip()) < 40:
            from .formats.xmldocs import xml_all_text
            t = xml_all_text(data)
            if len(t) > len(a.text or ""):
                a.text = t
                a.meta["attribute_text"] = True
        return
    if k == "json":
        r = docs.extract_json(data, opts)
        if cat == "Chat" and r.get("obj") is not None:
            from .parsers.chats import parse_telegram
            arts, comms, text, m = parse_telegram(r["obj"], name, opts.max_artifacts)
            if arts:
                base = len(a.artifacts)
                for c in comms:
                    c["artifact_index"] += base
                a.artifacts.extend(arts)
                a.comms.extend(comms)
                a.text = text
                a.meta.update(m)
                return
        r.pop("obj", None)
        _apply(a, r)
        return
    if k in ("csv", "tsv"):
        _apply(a, docs.extract_csv(data, opts))
        return
    if k == "rtf":
        text, _ = decode_bytes(data, encoding="latin-1")
        a.text = tidy(docs.rtf_to_text(text))
        import re
        for tag, key in (("title", "title"), ("author", "author"), ("operator", "last_modified_by"),
                         ("company", "company")):
            m = re.search(r"\{\\" + tag + r" ([^}]*)\}", text[:20000])
            if m:
                a.meta[key] = m.group(1).strip()
        return
    text, enc = decode_bytes(data)
    a.meta["encoding"] = enc
    if k == "vcf":
        arts, summary = pim.parse_vcf(text, opts.max_artifacts)
        a.artifacts.extend(arts)
        a.meta["contacts"] = len(arts)
        a.text = text
        return
    if k == "ics":
        arts, summary = pim.parse_ics(text, opts.max_artifacts)
        a.artifacts.extend(arts)
        a.meta["events"] = len(arts)
        a.text = summary + "\n\n" + text
        return
    a.text = text
    if cat == "Chat":
        from .parsers.chats import parse_whatsapp
        arts, comms, m = parse_whatsapp(text, name, opts.max_artifacts)
        base = len(a.artifacts)
        for c in comms:
            c["artifact_index"] += base
        a.artifacts.extend(arts)
        a.comms.extend(comms)
        a.meta.update(m)
        ts = [x["ts"] for x in arts if x.get("ts")]
        if ts:
            a.meta["first_message"] = iso(min(ts))
            a.meta["last_message"] = iso(max(ts))
            a.doc_time = min(ts)
    elif k == "log":
        a.meta["lines"] = text.count("\n") + 1


def _ocr_image(opener, k: str, opts: AnalyseOptions, a: Analysis) -> None:
    """Multipage / bilevel TIFFs are document scans (opts.ocr); other pictures only with opts.ocr_images."""
    from PIL import Image
    from . import ocr
    with opener() as f:
        try:
            im = Image.open(f)
            frames = getattr(im, "n_frames", 1)
            scan = k == "tif" and (frames > 1 or im.mode == "1" or
                                   str(im.info.get("compression", "")).startswith("group"))
            if scan and opts.ocr:
                picture = False
            elif opts.ocr_images and k not in ("ico", "psd", "gif") and ocr.picture_may_have_text(im):
                picture = True
            else:
                return
            text, m = ocr.ocr_image_frames(f, opts, picture)
        except Exception as e:  # noqa: BLE001 - OCR must never lose the image metadata
            a.meta["ocr_error"] = f"{type(e).__name__}: {str(e)[:200]}"
            return
    if m is None:
        if scan:
            a.meta["ocr_unavailable"] = True
            a.meta["no_text_layer"] = True
        return
    if scan:
        a.meta["scanned_pages"] = frames
    m["source"] = "scan" if scan else "picture"
    a.meta["ocr"] = m
    if text:
        a.text = (text + ("\n\n" + a.text if a.text else "")) if scan else \
            ((a.text + "\n\n" if a.text else "") + "--- Text in image (OCR) ---\n" + text)


def analyse(opener: Callable[[], BinaryIO], name: str, size: int, ti: TypeInfo,
            opts: Optional[AnalyseOptions] = None) -> Analysis:
    opts = opts or AnalyseOptions()
    a = Analysis()
    extra_ents: list = []
    try:
        if not _ufdr(opener, name, size or 0, ti, opts, a) and \
                not _takeout(opener, name, size or 0, ti, opts, a) and \
                not _windows(opener, name, size or 0, ti, opts, a, extra_ents):
            _run(opener, name, size or 0, ti, opts, a, extra_ents)
        _custom(opener, name, size or 0, ti, opts, a, extra_ents)
        if a.status in ("corrupt", "error") and not (a.text or "").strip() and ti.category in DOC_CATEGORIES:
            _strings_fallback(opener, opts, a)
    except MemoryError:
        a.status, a.status_detail = "error", "out of memory"
    except Exception as e:  # noqa: BLE001 - analyse must never raise
        a.status = "corrupt" if _looks_corrupt(e) else "error"
        a.status_detail = f"{type(e).__name__}: {str(e)[:300]}"
        if not (a.text or "").strip() and ti.category in DOC_CATEGORIES:
            _strings_fallback(opener, opts, a)
    try:
        _post(a, ti, opts, extra_ents)
    except Exception as e:  # noqa: BLE001
        if not a.status:
            a.status, a.status_detail = "error", f"post: {type(e).__name__}: {str(e)[:200]}"
    return a


def _ufdr(opener, name: str, size: int, ti: TypeInfo, opts: AnalyseOptions, a: Analysis) -> bool:
    """Cellebrite report.xml (analyser/extract/parsers/ufdr): device profile + decoded records; True when handled."""
    if (ti.ext or "") != "xml":
        return False
    try:
        from .parsers.ufdr import run as ufdr_run
        r = ufdr_run(opener, name, size, ti, opts)
    except Exception as e:  # noqa: BLE001 - fall back to the generic extractor
        a.meta["ufdr_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        return False
    if not r:
        return False
    a.comms.extend(r.get("comms") or [])
    _apply(a, r)
    return True


def _takeout(opener, name: str, size: int, ti: TypeInfo, opts: AnalyseOptions, a: Analysis) -> bool:
    """Google Takeout files (analyser/extract/parsers/takeout): recognised by structure; True when handled."""
    if (ti.ext or "") not in ("json", "html", "csv", "tsv", "txt", "") or ti.category == "Chat":
        return False
    try:
        from .parsers.takeout import run as takeout_run
        r = takeout_run(opener, name, size, ti, opts)
    except Exception as e:  # noqa: BLE001 - fall back to the generic extractor
        a.meta["takeout_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        return False
    if not r:
        return False
    base = len(a.artifacts)
    for c in r.get("comms") or []:
        if c.get("artifact_index") is not None:
            c["artifact_index"] += base
    a.comms.extend(r.get("comms") or [])
    _apply(a, r)
    return True



def _windows(opener, name: str, size: int, ti: TypeInfo, opts: AnalyseOptions, a: Analysis, extra_ents: list) -> bool:
    """Windows artifacts (analyser/extract/parsers/windows): recognised by content; True when handled."""
    try:
        from .parsers.windows import run as windows_run
        r = windows_run(opener, name, size, ti, opts)
    except Exception as e:  # noqa: BLE001 - fall back to the generic extractor
        a.meta["windows_artifact_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        return False
    if not r:
        return False
    extra_ents.extend(r.pop("entities", None) or [])
    _apply(a, r)
    return True


def _custom(opener, name: str, size: int, ti: TypeInfo, opts: AnalyseOptions, a: Analysis, extra_ents: list) -> None:
    """Examiner-defined custom artifacts (analyser/extract/custom), after the built-in parsers. No-op unless the
    ingest exported an active definitions bundle; never fails the item."""
    if a.status == "encrypted" or not os.environ.get("ANALYSER_CUSTOM_ARTIFACTS"):
        return
    try:
        from .custom.hook import apply
        apply(opener, name, size, ti, opts, a, extra_ents)
    except Exception as e:  # noqa: BLE001
        a.meta["custom_artifacts_error"] = f"{type(e).__name__}: {str(e)[:200]}"


def _strings_fallback(opener, opts: AnalyseOptions, a: Analysis) -> None:
    """A damaged document never ends up unsearchable: keep the error status, add its readable strings."""
    try:
        from .formats.common import robust_strings
        data, _ = _read(opener, min(opts.max_read_bytes, STRINGS_MAX_READ))
        a.text = robust_strings(data, limit=opts.max_text_chars)
        a.meta["extraction"] = "strings"
        a.meta["support_level"] = "partial" if a.text else "detected"
        a.meta["support_note"] = "Damaged or unsupported structure: readable strings indexed."
    except Exception:  # noqa: BLE001
        pass


def _looks_corrupt(e: Exception) -> bool:
    n = type(e).__name__
    return n in ("BadZipFile", "PdfReadError", "PdfStreamError", "UnidentifiedImageError", "DecompressionBombError",
                 "struct.error", "error", "ParseError", "EOFError", "InvalidFileException", "XLRDError",
                 "DatabaseError", "OSError", "ValueError", "KeyError", "IndexError", "UnicodeDecodeError") or \
        "corrupt" in str(e).lower() or "truncated" in str(e).lower()


DOC_CATEGORIES = {"Word Processing", "Spreadsheet", "Presentation", "PDF", "Text", "Web Page", "Email", "Database",
                  "Data File", "Log", "Contacts", "Calendar", "Chat"}


def _support(a: Analysis, ti: TypeInfo) -> None:
    m = a.meta
    if "support_level" in m or ti.category not in DOC_CATEGORIES:
        return
    if a.status == "encrypted":
        m["support_level"] = "detected"
        m.setdefault("support_note", "Encrypted: identified, content not readable without the key/password.")
    elif a.status in ("corrupt", "error"):
        m["support_level"] = "detected"
        m.setdefault("support_note", f"Could not be parsed ({a.status}); see status detail.")
    elif m.get("extraction") == "strings":
        m["support_level"] = "partial"
    else:
        m["support_level"] = "full"


def _post(a: Analysis, ti: TypeInfo, opts: AnalyseOptions, extra_ents: list) -> None:
    from .entities import extract_entities, host_of
    _support(a, ti)
    from .lang import detect_lang
    from .simhash import simhash
    if a.text and len(a.text) > opts.max_text_chars:
        a.text = a.text[: opts.max_text_chars]
        a.meta["text_truncated"] = True
    a.text = (a.text or "").replace("\x00", "")
    for art in a.artifacts:
        if art.get("type", "").startswith("web.") and len(extra_ents) < opts.max_entities * 4:
            u = (art.get("data") or {}).get("url")
            if u and isinstance(u, str) and u.startswith(("http://", "https://")):
                extra_ents.append(("url", u[:2048], u[:2048]))
                h = host_of(u)
                if h:
                    extra_ents.append(("domain", h, h))
    if opts.extract_entities and (a.text or extra_ents):
        a.entities = extract_entities(a.text, extra_ents, limit=opts.max_entities)
    if len(a.text) >= 200 and ti.category not in ("Database", "Web History"):
        a.simhash = simhash(a.text)
    if a.text and (ti.category not in ("Executable", "Unknown", "Database", "Web History", "Picture", "Video",
                                       "Audio") or (a.meta.get("ocr") or {}).get("pages_ocr")):
        a.lang = detect_lang(a.text)
    a.meta = _jsonable(a.meta)
    if a.artifacts:
        a.artifacts = _jsonable(a.artifacts)
    if a.email:
        a.email = _jsonable(a.email)
