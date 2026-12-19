"""Office-suite document artifacts (files): owner / lock files, AutoRecover + UnsavedFiles, Office upload cache,
LibreOffice / OpenOffice recent documents.

* Owner file ``~$name.docx`` (Word 162 B, Excel / PowerPoint 165 B; created next to a document while it is open and
  normally deleted on close - a left-over or deleted one shows who had the document open): byte 0 = length of the
  user name (ANSI), name; at offset 54 a 16-bit length + the same name in UTF-16LE. Its own file times (item times)
  are when the document was opened.
* AutoRecover / backup: Word ``*.asd`` (AutoRecover) and ``*.wbk`` (backup copy), Excel ``*.xar``, and anything in
  ``...\\Microsoft\\Office\\UnsavedFiles\\`` (documents that were never saved). They are ordinary Word / Excel / PowerPoint
  containers (OLE or OOXML zip): the content is extracted with the normal document extractors (type decided by
  content) and an artifact labels the item as a RECOVERED document.
* Office upload cache (``...\\Office\\16.0\\OfficeFileCache\\*.fsd|*.fsf``; ODFC = OneDrive / SharePoint documents opened
  in Office): proprietary container - detected, and file names / URLs found in it are listed (best effort, no
  decoding of the cached document content).
* LibreOffice / OpenOffice ``registrymodifications.xcu``: PickList (recent documents: URL, title, filter, pinned,
  in order) - the file stores no per-entry times.
"""
from __future__ import annotations

import re
import struct
from typing import Optional
from urllib.parse import unquote

from ._common import art, clip, result, user_of

OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
RECOVER_EXTS = (".asd", ".wbk", ".xar")


# ------------------------------------------------------------------ owner files
def is_owner_file(low: str, size: int, head: bytes) -> bool:
    if not low.startswith("~$") or not (150 <= size <= 200 or 150 <= len(head) <= 200):
        return False
    n = head[0] if head else 0
    return 0 < n <= 53 and all(32 <= c < 256 for c in head[1:1 + n])


def owner_file(data: bytes, name: str, path: str) -> Optional[dict]:
    n = data[0]
    ansi = data[1:1 + n].decode("cp1252", "replace")
    uni = None
    if len(data) >= 56:
        n2 = struct.unpack_from("<H", data, 54)[0]
        if 0 < n2 <= 54 and 56 + 2 * n2 <= len(data):
            uni = data[56:56 + 2 * n2].decode("utf-16-le", "replace")
    who = uni or ansi
    doc = name[2:]
    a = art("document.owner_file", None, f"Office owner file: '{doc}' was open by {who}",
            {"application": "Microsoft Office", "kind": "owner_file", "document_name_fragment": doc,
             "user_name": who, "user_name_ansi": ansi if ansi != who else None, "folder_user": user_of(path),
             "note": "Office drops the first 2 characters of long names; see the item's own times for when the "
                     "document was opened."}, f"owner:{name}", "office")
    return result([a], f"Office owner (lock) file for '{doc}': last opened by user name '{who}'",
                  {"document_artifact": "office_owner_file", "office_owner": who},
                  note="Office owner (~$) file: user name of who had the document open.")


# ------------------------------------------------------------------ AutoRecover / UnsavedFiles
def recover_kind(low: str, plow: str) -> Optional[str]:
    if "/office/unsavedfiles/" in plow:
        return "unsaved_files"
    if low.endswith(RECOVER_EXTS):
        return {"asd": "word_autorecover", "wbk": "word_backup", "xar": "excel_autorecover"}[low[-3:]]
    return None


def _real_name(head: bytes, opener, name: str) -> str:
    """Name with the extension implied by the content (OLE stream set / OOXML parts)."""
    stem = re.sub(r"\.[^.]*$", "", name) or "recovered"
    if head[:8] == OLE:
        try:
            import olefile
            with opener() as f:
                ole = olefile.OleFileIO(f.read(512 * 1024 * 1024))
            try:
                if ole.exists("WordDocument"):
                    return stem + ".doc"
                if ole.exists("Workbook") or ole.exists("Book"):
                    return stem + ".xls"
                if ole.exists("PowerPoint Document"):
                    return stem + ".ppt"
            finally:
                ole.close()
        except Exception:  # noqa: BLE001
            pass
        return name
    if head[:2] == b"PK":
        try:
            import io
            import zipfile
            with opener() as f:
                z = zipfile.ZipFile(io.BytesIO(f.read(512 * 1024 * 1024)))
            names = set(z.namelist())
            if "word/document.xml" in names:
                return stem + ".docx"
            if "xl/workbook.bin" in names:
                return stem + ".xlsb"
            if "xl/workbook.xml" in names:
                return stem + ".xlsx"
            if "ppt/presentation.xml" in names:
                return stem + ".pptx"
        except Exception:  # noqa: BLE001
            pass
    return name


LABEL = {"unsaved_files": "Office UnsavedFiles (never-saved document)", "word_autorecover": "Word AutoRecover file",
         "word_backup": "Word backup copy (.wbk)", "excel_autorecover": "Excel AutoRecover file"}


def recovered(opener, name: str, size: int, opts, head: bytes, kind: str, path: str) -> dict:
    from ...analyse import _run
    from ...model import Analysis
    from ...sniff import sniff
    real = _real_name(head, opener, name)
    ti = sniff(head[:65536], real, opener)
    g = Analysis()
    _run(opener, real, size, ti, opts, g, [])
    text = g.text or ""
    if not text.strip():
        from ...formats.common import robust_strings
        with opener() as f:
            text = robust_strings(f.read(64 * 1024 * 1024))
    lbl = LABEL[kind]
    first = (text.strip().split("\n", 1)[0] or "")[:100]
    a = art("document.unsaved", g.doc_time, f"{lbl}: {name}" + (f" - {first}" if first else ""),
            {"application": "Microsoft Office", "kind": kind, "label": "RECOVERED DOCUMENT", "unsaved": True,
             "content_type": ti.ext, "text": clip(text, 20_000), "author": g.meta.get("author"),
             "last_modified_by": g.meta.get("last_modified_by"), "user": user_of(path),
             "ts_basis": "document creation time from its metadata" if g.doc_time else None},
            f"office:recover:{name}", "office")
    meta = dict(g.meta)
    meta.update({"document_artifact": "office_recovered", "recovered_document": lbl, "content_type": ti.ext})
    meta.setdefault("support_level", "full" if text.strip() else "partial")
    r = {"artifacts": list(g.artifacts) + [a], "text": f"--- {lbl.upper()} (RECOVERED DOCUMENT) ---\n{text}",
         "meta": meta, "doc_time": g.doc_time}
    if g.status and g.status != "ok":
        r["meta"]["recovered_status"] = f"{g.status}: {g.status_detail}"
    return r


# ------------------------------------------------------------------ Office upload cache (ODFC)
def is_odfc(low: str, plow: str) -> bool:
    return "/officefilecache/" in plow and low.endswith((".fsd", ".fsf"))


def odfc(data: bytes, name: str, path: str) -> dict:
    d = data[:64 * 1024 * 1024]
    runs = [m.group().decode("ascii") for m in re.finditer(rb"[\x20-\x7e]{6,}", d)]
    runs += [m.group().decode("utf-16-le") for m in re.finditer(rb"(?:[\x20-\x7e]\x00){6,}", d)]
    s = "\n".join(runs)
    urls = sorted(set(re.findall(r"https?://[^\s\"'<>]{8,300}", s)))[:200]
    docs = sorted(set(re.findall(r"[^\\/:*?\"<>|\r\n]{1,120}\.(?:docx?|xlsx?|xlsb|pptx?|one|pdf|vsdx)\b", s,
                                 re.I)))[:200]
    arts = [art("document.cloud", None, f"Office upload cache entry ({name}): {d}",
                {"application": "Microsoft Office (OfficeFileCache)", "kind": "odfc_entry", "document_name": d,
                 "urls": urls[:20] or None, "user": user_of(path)}, f"odfc:{name}:{d}", "office")
            for d in docs]
    return result(arts, "\n".join(["Office upload cache (OfficeFileCache)"] + docs + urls) + "\n\n" + s[:500_000],
                  {"document_artifact": "office_file_cache", "documents_named": len(docs)}, "partial",
                  "Office upload cache (FSD/FSF, proprietary): document names / URLs found in the file are listed; "
                  "the cached content itself is not decoded.")


# ------------------------------------------------------------------ LibreOffice / OpenOffice
def is_xcu(low: str) -> bool:
    return low == "registrymodifications.xcu"


def xcu(data: bytes, name: str, path: str) -> Optional[dict]:
    from ...formats.common import local, safe_xml
    root = safe_xml(data)
    items: dict = {}
    order: list = []
    for it in root:
        if local(it.tag) != "item":
            continue
        p = next((v for k, v in it.attrib.items() if local(k) == "path"), "")
        if "PickList" not in p:
            continue
        for node in it:
            if local(node.tag) != "node":
                continue
            nm = next((v for k, v in node.attrib.items() if local(k) == "name"), "")
            props = {}
            for pr in node:
                if local(pr.tag) != "prop":
                    continue
                pn = next((v for k, v in pr.attrib.items() if local(k) == "name"), "")
                val = next((x.text for x in pr if local(x.tag) == "value"), None)
                props[pn] = val
            if p.endswith("ItemList"):
                items[nm] = props
            elif p.endswith("OrderList") and props.get("HistoryItemRef"):
                order.append((int(nm) if nm.isdigit() else 999, props["HistoryItemRef"]))
    if not items and not order:
        return None
    ranked = [u for _, u in sorted(order)]
    urls = ranked + [u for u in items if u not in ranked]
    arts, lines = [], []
    user = user_of(path)
    for pos, u in enumerate(urls):
        pr = items.get(u, {})
        fpath = unquote(u[8:]) if u.startswith("file:///") else u
        if re.match(r"^[A-Za-z]:/", fpath):
            fpath = fpath.replace("/", "\\")
        arts.append(art("document.recent", None, f"LibreOffice recent document: {fpath}",
                        {"application": "LibreOffice / OpenOffice", "kind": "libreoffice_picklist", "path": fpath,
                         "url": u, "title": pr.get("Title"), "filter": pr.get("Filter"),
                         "pinned": pr.get("Pinned") == "true" or None, "read_only": pr.get("ReadOnly") == "true" or None,
                         "mru_position": pos if u in ranked else None, "user": user},
                        f"xcu:{name}:{pos}", "libreoffice"))
        lines.append(f"{pos + 1}. {fpath}" + (f"  ({pr['Title']})" if pr.get("Title") else ""))
    return result(arts, "LibreOffice recent documents (PickList)\n" + "\n".join(lines),
                  {"document_artifact": "libreoffice_recent", "recent_documents": len(arts)},
                  note="LibreOffice / OpenOffice registrymodifications.xcu PickList; no per-entry times are stored "
                       "(the file's modified time is the last change).")
