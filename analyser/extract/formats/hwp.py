"""Hangul Word Processor: HWP 5.x (OLE; own reader per the published HWP 5.0 file format: FileHeader flags,
BodyText/SectionN raw-deflate record streams, HWPTAG_PARA_TEXT with control characters, HwpSummaryInformation,
PrvText fallback), HWPX / OWPML (zip, Contents/sectionN.xml), HWP 3.x (detected + strings).
No pyhwp (AGPL)."""
from __future__ import annotations

import re
import struct
import zipfile
import io
import zlib

from .common import local, result, robust_strings, safe_xml

HWPTAG_BEGIN = 0x10
HWPTAG_PARA_TEXT = HWPTAG_BEGIN + 51
CHAR_CTRL = {0, 10, 13, 24, 25, 26, 27, 28, 29, 30, 31}


def _records(buf: bytes):
    p, n = 0, len(buf)
    while p + 4 <= n:
        h = struct.unpack_from("<I", buf, p)[0]
        p += 4
        tag, level, size = h & 0x3FF, (h >> 10) & 0x3FF, h >> 20
        if size == 0xFFF:
            if p + 4 > n:
                break
            size = struct.unpack_from("<I", buf, p)[0]
            p += 4
        yield tag, level, buf[p:p + size]
        p += size


def para_text(b: bytes) -> str:
    out = []
    i, n = 0, len(b) & ~1
    while i < n:
        c = struct.unpack_from("<H", b, i)[0]
        if c >= 32:
            out.append(chr(c))
            i += 2
            continue
        if c in CHAR_CTRL:
            if c in (10, 13):
                out.append("\n")
            elif c in (24,):
                out.append("-")
            elif c in (30, 31):
                out.append(" ")
            i += 2
        else:            # inline / extended control: 8 WCHARs
            if c == 9:
                out.append("\t")
            i += 16
    return "".join(out)


def _decomp(raw: bytes, compressed: bool) -> bytes:
    if not compressed:
        return raw
    try:
        return zlib.decompress(raw, -15)
    except zlib.error:
        d = zlib.decompressobj(-15)
        return d.decompress(raw)


def header(ole) -> dict:
    fh = ole.openstream("FileHeader").read()
    sig = fh[:32].rstrip(b"\x00").decode("ascii", "replace")
    ver = struct.unpack_from("<I", fh, 32)[0] if len(fh) >= 36 else 0
    props = struct.unpack_from("<I", fh, 36)[0] if len(fh) >= 40 else 0
    return {"signature": sig, "version": f"{ver >> 24}.{(ver >> 16) & 0xFF}.{(ver >> 8) & 0xFF}.{ver & 0xFF}",
            "compressed": bool(props & 1), "password": bool(props & 2), "distribution": bool(props & 4),
            "script": bool(props & 8), "drm": bool(props & 16)}


def _summary(ole) -> dict:
    meta = {}
    for name in ("\x05HwpSummaryInformation",):
        if not ole.exists(name):
            continue
        try:
            props = ole.getproperties(name, convert_time=True)
        except Exception:  # noqa: BLE001
            continue
        from ..textutil import iso, to_epoch
        for pid, key in ((2, "title"), (3, "subject"), (4, "author"), (5, "keywords"), (6, "comments"),
                         (8, "last_modified_by"), (9, "revision")):
            v = props.get(pid)
            if v:
                meta[key] = v.decode("cp949", "replace") if isinstance(v, bytes) else str(v)
        for pid, key in ((12, "created"), (13, "modified"), (11, "last_printed")):
            v = props.get(pid)
            if v is not None and hasattr(v, "year"):
                t = to_epoch(v)
                if t:
                    meta[key] = iso(t)
    return meta


def hwp5_paragraphs(ole, max_chars: int = 5_000_000) -> tuple[list[str], dict]:
    h = header(ole)
    if h["password"]:
        raise PermissionError("password")
    sections = sorted((p for p in ole.listdir() if len(p) == 2 and p[0] == "BodyText" and p[1].startswith("Section")),
                      key=lambda p: int(re.sub(r"\D", "", p[1]) or 0))
    paras: list[str] = []
    total = 0
    for sec in sections:
        buf = _decomp(ole.openstream(sec).read(), h["compressed"])
        for tag, _lvl, body in _records(buf):
            if tag == HWPTAG_PARA_TEXT:
                t = para_text(body).rstrip("\n")
                paras.append(t)
                total += len(t)
                if total > max_chars:
                    return paras, h
    return paras, h


def extract_hwp(ole, opts) -> dict:
    from ..textutil import parse_iso
    meta = _summary(ole)
    try:
        h = header(ole)
    except Exception:  # noqa: BLE001
        h = {}
    meta.update({f"hwp_{k}": v for k, v in h.items() if k in ("version",)})
    if h.get("password"):
        meta["encryption"] = "HWP password"
        return result("", "detected", "Password-protected HWP document.", meta, status="encrypted",
                      status_detail="password-protected HWP document")
    if h.get("distribution"):
        meta["distribution_document"] = True
        prv = ole.openstream("PrvText").read().decode("utf-16-le", "replace") if ole.exists("PrvText") else ""
        return result(prv, "partial", "HWP distribution (read-only, encrypted body) document: only the preview "
                      "text is readable.", meta)
    try:
        paras, _h = hwp5_paragraphs(ole, getattr(opts, "max_text_chars", 5_000_000))
        text = "\n".join(paras)
        level, note = "full", "HWP 5 document: body text of all sections and summary metadata extracted."
    except Exception as e:  # noqa: BLE001
        text = ole.openstream("PrvText").read().decode("utf-16-le", "replace") if ole.exists("PrvText") else ""
        level, note = "partial", f"HWP body could not be decoded ({type(e).__name__}); preview text indexed."
    return result(text, level, note, meta, doc_time=parse_iso(meta.get("created", "")) if meta.get("created") else None)


def extract_hwpx(data: bytes, opts) -> dict:
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    secs = sorted((n for n in names if re.fullmatch(r"Contents/section\d+\.xml", n)),
                  key=lambda s: int(re.sub(r"\D", "", s) or 0))
    paras = []
    for s in secs:
        root = safe_xml(z.read(s))
        for p in root.iter():
            if local(p.tag) == "p":
                t = "".join(x.text or "" for x in p.iter() if local(x.tag) == "t")
                if t:
                    paras.append(t)
    meta: dict = {}
    hpf = "Contents/content.hpf"
    if hpf in names:
        try:
            for el in safe_xml(z.read(hpf)).iter():
                k = local(el.tag)
                if k in ("title", "creator", "subject", "description", "date", "language") and (el.text or "").strip():
                    meta[{"creator": "author"}.get(k, k)] = el.text.strip()
                elif k == "meta" and el.get("name") and (el.text or "").strip():
                    meta.setdefault(el.get("name"), el.text.strip())
        except Exception:  # noqa: BLE001
            pass
    return result("\n".join(paras), "full", "HWPX (OWPML) document: body text and metadata extracted.", meta)


def extract_hwp3(data: bytes, opts) -> dict:
    return result(robust_strings(data), "detected", "HWP 3.x document (pre-2002 proprietary encoding): detected; "
                  "readable strings indexed.", {"format_variant": "HWP 3.x"})
