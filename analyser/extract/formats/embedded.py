"""Children of document containers (TypeInfo.container == 'office' for non-OOXML documents):

  OLE Word/Excel/PowerPoint  ObjectPool/_N, MBD*, PowerPoint ExOleObjStg (zlib)  -> embedded files
  RTF                         \\objdata OLE1 objects (Package -> original file, others -> their native document)
  OneNote                     FileDataStoreObject payloads
  Safari .webarchive          sub-resources
  iWork                       Data/ media + QuickLook preview (zip members)
  CHM                         topic pages via 7-Zip (caller)
Each embedded object becomes (member path, bytes, display name). Never raises for one bad object.
"""
from __future__ import annotations

import io
import re
import struct
import zlib
from typing import Iterator

CLASS_EXT = {"Word.Document.8": "doc", "Word.Document.6": "doc", "Word.Document.12": "docx",
             "Word.DocumentMacroEnabled.12": "docm", "Excel.Sheet.8": "xls", "Excel.Sheet.5": "xls",
             "Excel.Sheet.12": "xlsx", "Excel.SheetMacroEnabled.12": "xlsm", "Excel.SheetBinaryMacroEnabled.12": "xlsb",
             "Excel.Chart.8": "xls", "PowerPoint.Show.8": "ppt", "PowerPoint.Slide.8": "ppt",
             "PowerPoint.Show.12": "pptx", "PowerPoint.Slide.12": "pptx", "AcroExch.Document": "pdf",
             "AcroExch.Document.11": "pdf", "AcroExch.Document.7": "pdf", "Visio.Drawing.11": "vsd",
             "Visio.Drawing.15": "vsdx", "Paint.Picture": "bmp", "PBrush": "bmp", "Equation.3": "eqn",
             "MSGraph.Chart.8": "bin", "Package": "bin", "SoundRec": "wav"}


def _safe(n: str) -> str:
    n = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", n).strip(" .")
    return n[:150] or "object"


def _ole_object_payload(ole, prefix: list[str]) -> tuple[bytes, str]:
    """(bytes, extension) for one embedded OLE storage."""
    from .cfb import storage_to_bytes
    from .rtf import package_payload
    streams = {p[len(prefix)] for p in ole.listdir(streams=True, storages=False)
               if p[:len(prefix)] == prefix and len(p) == len(prefix) + 1}
    if "\x01Ole10Native" in streams:
        raw = ole.openstream(prefix + ["\x01Ole10Native"]).read()
        size = struct.unpack_from("<I", raw, 0)[0] if len(raw) >= 4 else 0
        native = raw[4:4 + size]
        pkg = package_payload(native)
        if pkg:
            name, data = pkg
            return data, name
        return native, "bin"
    if "Package" in streams:                         # embedded OOXML document
        data = ole.openstream(prefix + ["Package"]).read()
        return data, "zip"
    if "CONTENTS" in streams and len(streams) <= 4:  # e.g. embedded PDF (AcroExch)
        data = ole.openstream(prefix + ["CONTENTS"]).read()
        return data, "pdf" if data[:5] == b"%PDF-" else "bin"
    ext = "doc" if "WordDocument" in streams else "xls" if ("Workbook" in streams or "Book" in streams) else \
        "ppt" if "PowerPoint Document" in streams else "vsd" if "VisioDocument" in streams else "ole"
    return storage_to_bytes(ole, prefix), ext


def ole_children(data: bytes) -> Iterator[tuple[str, bytes, str]]:
    import olefile
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        storages = ole.listdir(streams=False, storages=True)
        seen = set()
        for p in storages:
            if (len(p) == 2 and p[0] == "ObjectPool") or (len(p) == 1 and p[0].startswith("MBD")):
                key = tuple(p)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    payload, ext = _ole_object_payload(ole, list(p))
                except Exception:  # noqa: BLE001
                    continue
                if not payload:
                    continue
                if "." in ext and len(ext) > 5:      # a real file name from an OLE Package
                    name = _safe(ext)
                else:
                    if ext == "zip":
                        ext = _ooxml_ext(payload)
                    name = f"{_safe(p[-1])}.{ext}"
                yield "/".join(p) + "/" + name, payload, name
        if ole.exists("PowerPoint Document"):
            yield from _ppt_objects(ole.openstream("PowerPoint Document").read())
    finally:
        ole.close()


def _ooxml_ext(b: bytes) -> str:
    head = b[:4000]
    if b"word/" in head:
        return "docx"
    if b"xl/" in head:
        return "xlsx"
    if b"ppt/" in head:
        return "pptx"
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(b)) as z:
            names = z.namelist()
            return "docx" if any(n.startswith("word/") for n in names) else "xlsx" if any(
                n.startswith("xl/") for n in names) else "pptx" if any(n.startswith("ppt/") for n in names) else "zip"
    except zipfile.BadZipFile:
        return "bin"


def _ppt_objects(d: bytes) -> Iterator[tuple[str, bytes, str]]:
    from .pptbin import walk
    n = 0
    for ver, inst, rt, b, nx, depth in walk(d, 0, len(d)):
        if rt != 0x1011:          # ExOleObjStg
            continue
        body = d[b:nx]
        try:
            data = zlib.decompress(body[4:]) if inst == 1 else body
        except zlib.error:
            continue
        if data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            continue
        n += 1
        # unwrap the OLE object storage like the ObjectPool case
        import olefile
        try:
            ole = olefile.OleFileIO(io.BytesIO(data))
            payload, ext = _ole_object_payload(ole, [])
            ole.close()
        except Exception:  # noqa: BLE001
            payload, ext = data, "ole"
        if ext == "zip":
            ext = _ooxml_ext(payload)
        name = _safe(ext) if "." in ext and len(ext) > 5 else f"object{n}.{ext}"
        yield f"ExOleObjStg/{n}/{name}", payload, name


def rtf_children(data: bytes) -> Iterator[tuple[str, bytes, str]]:
    from .rtf import ole1_payload, package_payload, parse
    doc = parse(data, 1000)
    for i, o in enumerate(doc.objects, 1):
        cls = o["class"] or "OLE"
        un = ole1_payload(o["data"])
        if not un:
            continue
        cls2, native = un
        cls = cls or cls2
        if cls2 == "Package" or cls.startswith("Package"):
            pk = package_payload(native)
            if pk:
                name, payload = pk
                yield f"objects/{i}/{_safe(name)}", payload, _safe(name)
                continue
        if native[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            import olefile
            try:
                ole = olefile.OleFileIO(io.BytesIO(native))
                payload, ext = _ole_object_payload(ole, [])
                ole.close()
            except Exception:  # noqa: BLE001
                payload, ext = native, "ole"
            if ext == "zip":
                ext = _ooxml_ext(payload)
            if ext in ("ole", "bin"):
                ext = CLASS_EXT.get(cls, ext)
        else:
            payload, ext = native, CLASS_EXT.get(cls, "bin")
        name = _safe(ext) if "." in ext and len(ext) > 5 else f"object{i}_{_safe(cls)}.{ext}"
        yield f"objects/{i}/{name}", payload, name
    for i, p in enumerate(doc.pictures, 1):
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/emf": "emf", "image/wmf": "wmf",
               "image/bmp": "bmp"}.get(p["type"], "bin")
        yield f"pictures/{i}.{ext}", p["data"], f"picture{i}.{ext}"


def onenote_children(data: bytes) -> Iterator[tuple[str, bytes, str]]:
    from .misc import onenote_files
    for i, (off, b) in enumerate(onenote_files(data), 1):
        ext = _guess_ext(b)
        yield f"embedded/{i}.{ext}", b, f"embedded_{i}.{ext}"


def webarchive_children(data: bytes) -> Iterator[tuple[str, bytes, str]]:
    from .xmldocs import webarchive
    main, subs = webarchive(data)
    for i, s in enumerate(subs, 1):
        url = s.get("WebResourceURL") or f"resource{i}"
        b = s.get("WebResourceData") or b""
        if not b:
            continue
        name = _safe(url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]) or f"resource{i}"
        if "." not in name:
            name += "." + _guess_ext(b)
        yield f"resources/{i}/{name}", b, name


def _guess_ext(b: bytes) -> str:
    sig = [(b"%PDF-", "pdf"), (b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif"),
           (b"PK\x03\x04", "zip"), (b"\xd0\xcf\x11\xe0", "ole"), (b"{\\rtf", "rtf"), (b"<html", "html"),
           (b"<!DOCTYPE", "html"), (b"BM", "bmp")]
    for s, e in sig:
        if b.startswith(s):
            return _ooxml_ext(b) if e == "zip" else e
    return "bin"
