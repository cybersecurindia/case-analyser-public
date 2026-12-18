"""Structure-aware file carvers (header/footer + format structure + content validation).

Every carver is ``carve(r, off, limit, opts) -> dict | None``:
  r      Reader over the volume, off = offset of the header, limit = last byte the file may reach (end of the
         unallocated range, capped by the type's maximum size).
  result {"type", "ext", "mime", "length", "validation": "valid"|"partial"|"invalid", "method", "detail"} or None
         when the header was a false positive (nothing that looks like the format).
Carved data is contiguous from the header (no fragment reassembly). The carvers never claim an original file
name or path. validation: valid = complete structure that decodes/parses; partial = the start of a real file whose
end is missing/overwritten/corrupt (kept, flagged); invalid = header matched but the content does not parse.
"""
from __future__ import annotations

import email.parser
import email.policy
import io
import re
import struct
import zlib

KB, MB = 1024, 1024 * 1024

#: maximum carved size per type (bytes); options may override ("max_sizes")
MAX_SIZE = {"jpeg": 64 * MB, "png": 64 * MB, "gif": 32 * MB, "pdf": 256 * MB, "zip": 512 * MB,
            "ole": 256 * MB, "sqlite": 1024 * MB, "eml": 32 * MB, "mbox": 256 * MB, "text": 1 * MB}
#: content validation (Pillow decode, zipfile CRC test, olefile, sqlite quick_check) only up to this size
VALIDATE_MAX = 64 * MB


def _res(typ, ext, mime, length, validation, method, detail=""):
    return {"type": typ, "ext": ext, "mime": mime, "length": int(length), "validation": validation,
            "method": method, "detail": detail}


def _zero_sector(r, start: int, limit: int, align: int = 512) -> int:
    """First sector-aligned all-zero sector in [start, limit) (end of data heuristic) or limit."""
    z = b"\x00" * align
    p = start + (-start % align)          # aligned; chunks are multiples of align so i % align == 0 <=> aligned
    while p + align <= limit:
        n = min(1 << 20, limit - p)
        n -= n % align
        b = r.read(p, n)
        if len(b) < align:
            return p
        i = b.find(z)
        while i >= 0:
            if i % align == 0:
                return p + i
            i = b.find(z, i + (align - i % align))
        p += len(b) - len(b) % align
    return limit


# ============================================================================ JPEG
_JPEG_MARK = re.compile(rb"\xff(?=[^\x00\xd0-\xd7\xff])")
_JPEG_OK_AFTER_SCAN = {0xD9, 0xDA, 0xC4, 0xCC, 0xDB, 0xDD, 0xFE} | set(range(0xE0, 0xF0)) | set(range(0xC0, 0xD0))


def _pil_check(data: bytes, kind: str) -> tuple[str, str]:
    """('valid'|'partial'|'invalid', detail) by decoding with Pillow."""
    try:
        from PIL import Image
    except ImportError:
        return "valid", "structure only (Pillow not available)"
    try:
        im = Image.open(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001
        return "invalid", f"Pillow cannot open the {kind}: {type(e).__name__}"
    try:
        if kind == "jpeg":
            im.draft("RGB", (max(1, im.width // 8), max(1, im.height // 8)))
        if im.width * im.height > 20000 * 20000:
            return "valid", "structure only (too large to decode)"
        im.load()
        return "valid", f"decoded {im.width}x{im.height} {im.mode}"
    except Exception as e:  # noqa: BLE001
        return "partial", f"decoding stopped: {type(e).__name__}: {str(e)[:120]}"


def carve_jpeg(r, off, limit, opts):
    head = r.read(off, 4)
    if len(head) < 4 or head[:3] != b"\xff\xd8\xff":
        return None
    pos = off + 2
    end = None
    broken = None
    nseg = 0
    from_scan = -1          # position of the last marker found inside scan data (random hits after overwrites)
    apps: list = []         # (marker, segment position, length) of APP1 / APP2 segments before the first scan
    while pos < limit:
        b = r.read(pos, 4)
        if len(b) < 2:
            break
        if b[0] != 0xFF:
            broken = f"no marker at +{pos - off}"
            if from_scan >= 0:
                pos = from_scan
            break
        m = b[1]
        if m == 0xFF:
            pos += 1
            continue
        if m == 0xD9:
            end = pos + 2
            break
        if m == 0x01 or 0xD0 <= m <= 0xD7:
            pos += 2
            continue
        if m in (0x00, 0xD8) or len(b) < 4:
            broken = f"invalid marker 0x{m:02x} at +{pos - off}"
            break
        if pos != from_scan:
            from_scan = -1
        seg = struct.unpack(">H", b[2:4])[0]
        if seg < 2:
            broken = f"invalid segment length at +{pos - off}"
            break
        nseg += 1
        if m in (0xE1, 0xE2) and len(apps) < 16:
            apps.append((m, pos, seg))
        pos += 2 + seg
        if m != 0xDA:
            continue
        # entropy-coded scan data: find the next real marker
        stop = _zero_sector(r, pos, limit)
        found = -1
        p = pos
        while p < stop:
            chunk = r.read(p, min(1 << 20, stop - p) + 1)
            mm = _JPEG_MARK.search(chunk)
            if mm and p + mm.start() < stop:
                found = p + mm.start()
                break
            p += 1 << 20
        if found < 0:
            pos = stop
            broken = "scan data ends without a marker (truncated or overwritten)"
            break
        mk = r.read(found + 1, 1)[0]
        if mk not in _JPEG_OK_AFTER_SCAN:
            pos = found
            broken = f"unexpected marker 0x{mk:02x} in scan data at +{found - off} (overwritten?)"
            break
        pos = from_scan = found
    if nseg == 0:
        return None
    if end is not None:
        data = r.read(off, end - off)
        v, d = _pil_check(data, "jpeg") if end - off <= opts.get("validate_max", VALIDATE_MAX) else \
            ("valid", "structure only (not decoded: large)")
        if v == "invalid":
            v = "partial"   # structure complete (SOI..EOI) but not decodable: damaged content
        method = "jpeg: SOI..EOI segment walk + decode"
        img_end = end
        mpo = _mpo_end(r, apps, end, limit)
        if mpo:
            end, n = mpo
            d += f"; MPO / multi-picture: {n} images (MPF index), first image ends at +{img_end - off}"
            method += " + MPF index"
        mv = _motion_video(r, off, apps, end, limit, opts)
        if mv:
            vs, ve, how = mv
            d += f"; motion photo: embedded MP4 video at +{vs - off} ({ve - vs} bytes, {how}) included"
            method += " + motion-photo video"
            end = ve
        return _res("jpeg", "jpg", "image/jpeg", end - off, v, method, d)
    length = max(2, min(pos, limit) - off)
    data = r.read(off, min(length, opts.get("validate_max", VALIDATE_MAX)))
    v, d = _pil_check(data, "jpeg")
    v = "invalid" if v == "invalid" else "partial"
    return _res("jpeg", "jpg", "image/jpeg", length, v, "jpeg: SOI..EOI segment walk + decode",
                f"no EOI: {broken or 'reached the end of the unallocated range'}; {d}")


def _mpo_end(r, apps, eoi_end: int, limit: int):
    """(end, images) of a multi-picture JPEG (CIPA DC-007 MPF index in APP2), else None."""
    for m, p, seg in apps:
        if m != 0xE2:
            continue
        body = r.read(p + 4, seg - 2)
        if not body.startswith(b"MPF\x00") or len(body) < 16:
            continue
        base = p + 8                                   # offsets are relative to the MPF TIFF header
        t = body[4:]
        e = "<" if t[:2] == b"II" else ">" if t[:2] == b"MM" else None
        if e is None:
            return None
        try:
            ifd = struct.unpack(e + "I", t[4:8])[0]
            n = struct.unpack(e + "H", t[ifd:ifd + 2])[0]
            ents = None
            for i in range(min(n, 64)):
                tag, _typ, cnt, val = struct.unpack(e + "HHII", t[ifd + 2 + 12 * i: ifd + 14 + 12 * i])
                if tag == 0xB002:
                    ents = t[val:val + cnt]
            if not ents:
                return None
            end, k = eoi_end, 0
            for i in range(len(ents) // 16):
                _attr, size, ioff = struct.unpack(e + "III", ents[16 * i:16 * i + 12])
                if i == 0 or not ioff:
                    continue
                st = base + ioff
                if st < eoi_end or st + size > limit or r.read(st, 2) != b"\xff\xd8":
                    return None
                if r.read(st + size - 2, 2) != b"\xff\xd9":
                    return None
                end = max(end, st + size)
                k += 1
            return (end, k + 1) if k else None
        except (struct.error, IndexError):
            return None
    return None


def _motion_video(r, off: int, apps, end: int, limit: int, opts):
    """(start, end, how) of the MP4 appended to a Samsung / Google motion photo, else None. Only when the XMP says
    it is a motion photo and an ISO-BMFF 'ftyp' box follows the JPEG within 256 bytes."""
    xmp = b"".join(r.read(p + 4, min(seg - 2, 65536)) for m, p, seg in apps if m == 0xE1)
    if not any(k in xmp for k in (b"MotionPhoto", b"MicroVideo", b"MotionPhoto_Data")):
        tail = r.read(end, 64)
        if b"MotionPhoto_Data" not in tail:
            return None
    after = r.read(end, 256 + 8)
    i = after.find(b"ftyp")
    if i < 4:
        return None
    vs = end + i - 4
    try:
        from .carvers_media import carve_isobmff
        res = carve_isobmff(r, vs, min(limit, vs + 4 * 1024 * MB), opts)
    except Exception:  # noqa: BLE001
        res = None
    if res and res.get("validation") == "valid":
        return vs, vs + res["length"], "ISO-BMFF structure valid"
    p = vs                                             # fallback: top-level box chain
    while p + 8 <= limit:
        sz, bt = struct.unpack(">I4s", r.read(p, 8))
        if sz == 1:
            sz = struct.unpack(">Q", r.read(p + 8, 8))[0]
        if sz < 8 or not bt.isalnum() and bt not in (b"free", b"skip"):
            break
        p += sz
    if p - vs <= 8 or p > limit:
        return None
    return vs, p, "box chain"


# ============================================================================ PNG
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def carve_png(r, off, limit, opts):
    if r.read(off, 8) != PNG_SIG:
        return None
    pos = off + 8
    first = True
    cgbi = False
    n = 0
    while pos + 12 <= limit:
        h = r.read(pos, 8)
        if len(h) < 8:
            break
        ln, typ = struct.unpack(">I4s", h)
        if first and typ == b"CgBI":
            cgbi = True                   # Apple iOS-optimised PNG: CgBI chunk before IHDR
        elif first and typ != b"IHDR":
            return None
        first = False
        if ln > limit - pos or not typ.isalpha():
            return _res("png", "png", "image/png", pos - off, "partial" if n else "invalid",
                        "png: chunk walk + CRC", f"invalid chunk at +{pos - off}")
        body = r.read(pos + 4, 4 + ln)
        crc = r.read(pos + 8 + ln, 4)
        if len(crc) < 4 or zlib.crc32(body) & 0xFFFFFFFF != struct.unpack(">I", crc)[0]:
            # keep the damaged chunk (its start is original data) when it is not the first one
            return _res("png", "png", "image/png", min(limit, pos + 12 + ln) - off if n else pos - off,
                        "partial" if n else "invalid",
                        "png: chunk walk + CRC", f"CRC mismatch in {typ.decode('latin-1')} chunk at +{pos - off}")
        n += 1
        pos += 12 + ln
        if typ == b"IEND":
            length = pos - off
            v, d = ("valid", f"{n} chunks, all CRCs correct")
            if cgbi:                      # standard decoders cannot read CgBI: validated by structure + CRCs
                return _res("png", "png", "image/png", length, v, "png: chunk walk + CRC",
                            d + "; Apple CgBI (iOS-optimised) PNG - not decodable by standard decoders, "
                                "validated by chunk structure and CRCs")
            if length <= opts.get("validate_max", VALIDATE_MAX):
                pv, pd = _pil_check(r.read(off, length), "png")
                if pv != "valid":
                    v, d = "partial", pd
            return _res("png", "png", "image/png", length, v, "png: chunk walk + CRC", d)
    return _res("png", "png", "image/png", pos - off, "partial" if n else "invalid", "png: chunk walk + CRC",
                "no IEND chunk (truncated)")


# ============================================================================ GIF
def carve_gif(r, off, limit, opts):
    h = r.read(off, 13)
    if len(h) < 13 or h[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    w, hgt, flags = struct.unpack("<HHB", h[6:11])
    if w == 0 or hgt == 0:
        return None
    pos = off + 13
    if flags & 0x80:
        pos += 3 * (2 << (flags & 7))
    nimg = 0

    reached = [pos]

    def sub_blocks(p):
        while p < limit:
            b = r.read(p, 1)
            if not b:
                return -1
            if b[0] == 0:
                return p + 1
            p += 1 + b[0]
            reached[0] = min(p, limit)
        return -1

    while pos < limit:
        b = r.read(pos, 1)
        if not b:
            break
        t = b[0]
        if t == 0x3B:
            length = pos + 1 - off
            v, d = _pil_check(r.read(off, length), "gif") if length <= opts.get("validate_max", VALIDATE_MAX) \
                else ("valid", "structure only")
            if v == "invalid":
                v = "partial"
            return _res("gif", "gif", "image/gif", length, v, "gif: block walk to trailer", f"{nimg} images; {d}")
        if t == 0x21:
            p = sub_blocks(pos + 2)
        elif t == 0x2C:
            d = r.read(pos, 10)
            if len(d) < 10:
                break
            lf = d[9]
            p = pos + 10 + (3 * (2 << (lf & 7)) if lf & 0x80 else 0) + 1   # + LZW minimum code size
            p = sub_blocks(p)
            nimg += 1
        else:
            break
        if p < 0:
            break
        pos = p
    if nimg == 0:
        return _res("gif", "gif", "image/gif", pos - off, "invalid", "gif: block walk to trailer", "no image data")
    end = max(pos, min(reached[0], pos + 4 * MB))
    return _res("gif", "gif", "image/gif", end - off, "partial", "gif: block walk to trailer",
                f"no trailer after {nimg} images (truncated or overwritten)")


# ============================================================================ PDF
_PDF_TOKENS = re.compile(rb"%%EOF|%PDF-|endobj|stream\r?\n")
_PDF_LENGTH = re.compile(rb"/Length\s+(\d+)(?!\s+\d+\s+R)")
_STARTXREF = re.compile(rb"startxref\s+(\d+)\s*$")


_PDF_LIN_L = re.compile(rb"/Linearized\s+[\d.]+.{0,200}?/L\s+(\d+)", re.S)


def carve_pdf(r, off, limit, opts):
    if r.read(off, 5) != b"%PDF-":
        return None
    # linearized PDF: the first object declares the exact file length (/L); the first %%EOF ends only the first
    # page section, so it must not end the carve
    m = _PDF_LIN_L.search(r.read(off, 2048))
    if m:
        n = int(m.group(1))
        if 1024 < n and off + n <= limit and b"%%EOF" in r.read(off + n - 32, 32):
            d = f"linearized: /L {n} bytes declared in the first object, %%EOF at the declared end"
            try:
                from .carvers_docs import pdf_structure
                ok, note = pdf_structure(r.read(off, n)) if n <= opts.get("validate_max", VALIDATE_MAX) else \
                    (True, "")
            except Exception:  # noqa: BLE001 - optional extension
                ok, note = True, ""
            return _res("pdf", "pdf", "application/pdf", n, "valid" if ok else "partial",
                        "pdf: linearization length (/L) + %%EOF", d + (f"; {note}" if note else ""))
    align = opts.get("alignment", 512) or 1
    lookahead = int(opts.get("pdf_eof_lookahead", 1 * MB))
    eofs: list[int] = []
    last_endobj = -1
    open_stream = stream_len = -1
    pos = off + 5
    chunk = 1 << 20
    stop = limit
    while pos < stop:
        b = r.read(pos, min(chunk, stop - pos) + 8)
        if not b:
            break
        for m in _PDF_TOKENS.finditer(b):
            a = pos + m.start()
            if a >= stop:
                break
            tok = m.group()
            if tok == b"%%EOF":
                eofs.append(a)
                stop = min(limit, a + lookahead)
            elif tok == b"endobj":
                last_endobj = a + 6
                open_stream = -1
            elif tok.startswith(b"stream"):
                if a == 0 or b[m.start() - 1:m.start()] != b"d":      # not 'endstream'
                    open_stream = a + len(tok)
                    ln = _PDF_LENGTH.findall(r.read(max(off, a - 300), a - max(off, a - 300)))
                    stream_len = int(ln[-1]) if ln else -1
            elif a % align == 0:     # another PDF starts on a sector boundary: this one has ended
                stop = a
                break
        pos += chunk
    if eofs:
        e = eofs[-1] + 5
        tail = r.read(e, 2)
        if tail[:2] == b"\r\n":
            e += 2
        elif tail[:1] in (b"\n", b"\r"):
            e += 1
        tail = r.read(max(off, eofs[-1] - 1024), eofs[-1] - max(off, eofs[-1] - 1024))
        m = _STARTXREF.search(tail.rstrip())
        detail = f"{len(eofs)} %%EOF marker(s), last one used"
        v = "partial"
        if m:
            x = int(m.group(1))
            target = r.read(off + x, 32) if x < e - off else b""
            if target.startswith(b"xref") or re.match(rb"\s*\d+\s+\d+\s+obj", target):
                v = "valid"
                detail += "; startxref points to the cross-reference"
            else:
                detail += "; startxref does not point to a cross-reference (damaged)"
        else:
            detail += "; no startxref before %%EOF"
        return _res("pdf", "pdf", "application/pdf", e - off, v, "pdf: %PDF..last %%EOF + xref check", detail)
    if open_stream > 0 and stream_len > 0 and open_stream + stream_len > last_endobj:
        return _res("pdf", "pdf", "application/pdf", min(limit, open_stream + stream_len) - off, "partial",
                    "pdf: %PDF..last %%EOF + xref check",
                    "no %%EOF (truncated); carved to the declared end of the last (unterminated) stream")
    if last_endobj > 0:
        return _res("pdf", "pdf", "application/pdf", last_endobj - off, "partial",
                    "pdf: %PDF..last %%EOF + xref check", "no %%EOF (truncated); carved up to the last 'endobj'")
    return _res("pdf", "pdf", "application/pdf", min(limit, off + 4096) - off, "invalid",
                "pdf: %PDF..last %%EOF + xref check", "no objects found")


# ============================================================================ ZIP / OOXML / ODF
_ZIP_NEXT = re.compile(rb"PK(\x03\x04|\x01\x02|\x07\x08)")


def _zip_kind(names: list[str], mimetype: bytes | None) -> tuple[str, str, str]:
    try:                                   # finer ZIP-family kinds (XPS, ODG, iWork, VSDX, XLSB, HWPX, IDML ...)
        from .carvers_docs import zip_kind_ext
        k = zip_kind_ext(names, mimetype)
        if k:
            return k
    except Exception:  # noqa: BLE001 - optional extension
        pass
    s = set(names)
    if "word/document.xml" in s:
        return "docx", "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if "xl/workbook.xml" in s:
        return "xlsx", "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if "ppt/presentation.xml" in s:
        return "pptx", "pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    if mimetype:
        mt = mimetype.decode("ascii", "replace").strip()
        ext = {"application/vnd.oasis.opendocument.text": "odt",
               "application/vnd.oasis.opendocument.spreadsheet": "ods",
               "application/vnd.oasis.opendocument.presentation": "odp",
               "application/epub+zip": "epub"}.get(mt)
        if ext:
            return ext, ext, mt
    if "AndroidManifest.xml" in s and "classes.dex" in s:
        return "apk", "apk", "application/vnd.android.package-archive"
    if "META-INF/MANIFEST.MF" in s:
        return "jar", "jar", "application/java-archive"
    return "zip", "zip", "application/zip"


def carve_zip(r, off, limit, opts):
    if r.read(off, 4) != b"PK\x03\x04":
        return None
    pos = off
    names: list[str] = []
    mimetype = None
    nlocal = 0
    while pos + 30 <= limit:
        h = r.read(pos, 30)
        if h[:4] != b"PK\x03\x04":
            break
        (_, _, flags, method, _, _, crc, csize, usize, nlen, xlen) = struct.unpack("<IHHHHHIIIHH", h)
        name = r.read(pos + 30, nlen)
        if len(name) < nlen or nlen == 0 or nlen > 4096:
            break
        try:
            nm = name.decode("utf-8" if flags & 0x800 else "cp437")
        except UnicodeDecodeError:
            nm = name.decode("latin-1")
        data_start = pos + 30 + nlen + xlen
        if csize == 0xFFFFFFFF:       # zip64: sizes in the extra field
            extra = r.read(pos + 30 + nlen, xlen)
            i = 0
            while i + 4 <= len(extra):
                hid, hl = struct.unpack("<HH", extra[i:i + 4])
                if hid == 1 and hl >= 16:
                    usize, csize = struct.unpack("<QQ", extra[i + 4:i + 20])
                    break
                i += 4 + hl
        if flags & 0x08 and csize == 0:
            # sizes follow in a data descriptor: find the next header
            p = data_start
            nxt = -1
            while p < limit:
                b = r.read(p, min(1 << 20, limit - p) + 3)
                m = _ZIP_NEXT.search(b)
                if m and p + m.start() < limit:
                    nxt = p + m.start()
                    break
                p += 1 << 20
            if nxt < 0:
                break
            if r.read(nxt, 4) == b"PK\x07\x08":
                d = r.read(nxt, 24)
                c32 = struct.unpack("<I", d[8:12])[0]
                nxt += 16 if r.read(nxt + 16, 2) == b"PK" else 24
                csize = c32
            pos = nxt
        else:
            if nm == "mimetype" and method == 0 and csize < 200:
                mimetype = r.read(data_start, csize)
            pos = data_start + csize
        names.append(nm)
        nlocal += 1
    if nlocal == 0:
        return None
    typ, ext, mime = _zip_kind(names, mimetype)
    method_s = "zip: local headers -> central directory -> end record (+ CRC test)"
    # central directory
    cd_start = pos
    ncd = 0
    while pos + 46 <= limit and r.read(pos, 4) == b"PK\x01\x02":
        h = r.read(pos, 46)
        nlen, xlen, clen = struct.unpack("<HHH", h[28:34])
        pos += 46 + nlen + xlen + clen
        ncd += 1
    if ncd == 0:
        return _res(typ, ext, mime, pos - off, "partial", method_s,
                    f"{nlocal} local entries, no central directory (truncated or overwritten)")
    sig = r.read(pos, 4)
    if sig == b"PK\x06\x06":
        sz = struct.unpack("<Q", r.read(pos + 4, 8))[0]
        pos += 12 + sz
        if r.read(pos, 4) == b"PK\x06\x07":
            pos += 20
        sig = r.read(pos, 4)
    if sig != b"PK\x05\x06":
        return _res(typ, ext, mime, pos - off, "partial", method_s, "no end-of-central-directory record")
    eocd = r.read(pos, 22)
    if len(eocd) < 22:
        return _res(typ, ext, mime, pos - off, "partial", method_s, "end record truncated")
    total, cd_size, cd_off, clen = struct.unpack("<HIIH", eocd[10:22])
    end = pos + 22 + clen
    if end > limit:
        return _res(typ, ext, mime, limit - off, "partial", method_s, "archive comment truncated")
    detail = f"{nlocal} local / {ncd} central entries"
    v = "valid"
    if total != 0xFFFF and total != ncd:
        v, detail = "partial", detail + f"; end record says {total} entries"
    if cd_off != 0xFFFFFFFF and cd_off != cd_start - off:
        v, detail = "partial", detail + "; central directory offset mismatch"
    if v == "valid" and end - off <= opts.get("validate_max", VALIDATE_MAX):
        import zipfile
        try:
            with zipfile.ZipFile(io.BytesIO(r.read(off, end - off))) as z:
                bad = z.testzip()
            if bad:
                v, detail = "partial", detail + f"; CRC error in member {bad!r} (overwritten data)"
            else:
                detail += "; all member CRCs correct"
        except Exception as e:  # noqa: BLE001
            v, detail = "partial", detail + f"; zipfile: {type(e).__name__}: {str(e)[:100]}"
    return _res(typ, ext, mime, end - off, v, method_s, detail)


# ============================================================================ OLE2 (doc/xls/ppt/msg)
OLE_SIG = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_FREE = 0xFFFFFFFF


def _ole_kind(names: list[str]) -> tuple[str, str, str]:
    s = {n.lower() for n in names}
    if "worddocument" in s:
        return "doc", "doc", "application/msword"
    if "workbook" in s or "book" in s:
        return "xls", "xls", "application/vnd.ms-excel"
    if "powerpoint document" in s:
        return "ppt", "ppt", "application/vnd.ms-powerpoint"
    if any(n.startswith("__substg1.0_") for n in s):
        return "msg", "msg", "application/vnd.ms-outlook"
    if "thumbs.db" in s or "catalog" in s:
        return "ole", "db", "application/x-ole-storage"
    return "ole", "ole", "application/x-ole-storage"


def carve_ole(r, off, limit, opts):
    h = r.read(off, 512)
    if len(h) < 512 or h[:8] != OLE_SIG:
        return None
    shift = struct.unpack("<H", h[0x1E:0x20])[0]
    if shift not in (9, 12):
        return None
    ss = 1 << shift
    nfat, first_dir = struct.unpack("<II", h[0x2C:0x34])
    first_difat, ndifat = struct.unpack("<II", h[0x44:0x4C])
    if nfat == 0 or nfat > (1 << 20) or ndifat > (1 << 16):
        return None
    method = "ole2: header + FAT -> highest used sector (+ olefile parse)"
    fat_secs = [x for x in struct.unpack("<109I", h[0x4C:0x4C + 436]) if x < 0xFFFFFFFA][:nfat]
    d = first_difat
    hops = 0
    per = ss // 4 - 1
    while len(fat_secs) < nfat and d < 0xFFFFFFFA and hops < ndifat + 1:
        blk = r.read(off + (d + 1) * ss, ss)
        if len(blk) < ss:
            break
        vals = struct.unpack(f"<{ss // 4}I", blk)
        fat_secs += [x for x in vals[:per] if x < 0xFFFFFFFA][:nfat - len(fat_secs)]
        d = vals[per]
        hops += 1
    if len(fat_secs) < nfat:
        return _res("ole", "ole", "application/x-ole-storage", ss, "partial", method,
                    f"only {len(fat_secs)} of {nfat} FAT sectors referenced")
    max_used = -1
    for i, fs in enumerate(fat_secs):
        blk = r.read(off + (fs + 1) * ss, ss)
        if len(blk) < ss:
            return _res("ole", "ole", "application/x-ole-storage", max(ss, (fs + 1) * ss), "partial", method,
                        "FAT sector beyond the unallocated range")
        vals = struct.unpack(f"<{ss // 4}I", blk)
        for j in range(len(vals) - 1, -1, -1):
            if vals[j] != _FREE:
                max_used = max(max_used, i * (ss // 4) + j)
                break
    if max_used < 0:
        return None
    length = (max_used + 2) * ss
    if off + length > limit:
        return _res("ole", "ole", "application/x-ole-storage", limit - off, "partial", method,
                    f"needs {length} bytes, the unallocated range ends after {limit - off}")
    typ, ext, mime = "ole", "ole", "application/x-ole-storage"
    v, detail = "valid", f"{nfat} FAT sectors, sector size {ss}"
    if length <= opts.get("validate_max", VALIDATE_MAX):
        try:
            import olefile
            with olefile.OleFileIO(io.BytesIO(r.read(off, length))) as of:
                names = ["/".join(x) for x in of.listdir(streams=True, storages=True)]
                tops = [x[0] for x in of.listdir(streams=True, storages=True)]
            typ, ext, mime = _ole_kind(tops + names)
            detail += f"; {len(names)} streams/storages"
        except ImportError:
            detail += "; structure only (olefile not available)"
        except Exception as e:  # noqa: BLE001
            v, detail = "partial", detail + f"; olefile: {type(e).__name__}: {str(e)[:100]}"
    return _res(typ, ext, mime, length, v, method, detail)


# ============================================================================ SQLite
SQLITE_SIG = b"SQLite format 3\x00"


def sqlite_check(data: bytes) -> tuple[bool, str]:
    import sqlite3
    b = bytearray(data[:100])
    if b[18] == 2 or b[19] == 2:       # WAL mode: open as rollback-journal copy
        data = bytes(b[:18]) + b"\x01\x01" + data[20:]
    con = sqlite3.connect(":memory:")
    try:
        con.deserialize(data)
        res = con.execute("PRAGMA quick_check").fetchall()
        ok = len(res) == 1 and res[0][0] == "ok"
        n = con.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        return ok, (f"quick_check ok, {n} schema objects" if ok else f"quick_check: {str(res[:3])[:150]}")
    except Exception as e:  # noqa: BLE001
        return False, f"sqlite: {type(e).__name__}: {str(e)[:120]}"
    finally:
        con.close()


def carve_sqlite(r, off, limit, opts):
    h = r.read(off, 100)
    if len(h) < 100 or h[:16] != SQLITE_SIG:
        return None
    ps = struct.unpack(">H", h[16:18])[0]
    ps = 65536 if ps == 1 else ps
    if ps < 512 or ps & (ps - 1):
        return None
    change, npages = struct.unpack(">II", h[24:32])
    valid_for = struct.unpack(">I", h[92:96])[0]
    method = "sqlite: header page size x page count (+ quick_check)"
    if npages == 0 or valid_for != change:
        # legacy header: page count not trustworthy -> take pages while they look like b-tree / free pages
        return _res("sqlite", "sqlite", "application/vnd.sqlite3", ps, "partial", method,
                    "header page count not valid (legacy writer); only the first page carved")
    length = ps * npages
    if off + length > limit:
        return _res("sqlite", "sqlite", "application/vnd.sqlite3", limit - off, "partial", method,
                    f"{npages} pages expected; the unallocated range ends after {(limit - off) // ps}")
    if length <= opts.get("validate_max", VALIDATE_MAX):
        ok, d = sqlite_check(r.read(off, length))
        return _res("sqlite", "sqlite", "application/vnd.sqlite3", length, "valid" if ok else "partial", method,
                    f"{npages} pages of {ps}; {d}")
    return _res("sqlite", "sqlite", "application/vnd.sqlite3", length, "valid", method,
                f"{npages} pages of {ps}; structure only (large)")


# ============================================================================ e-mail (EML / MBOX) + text
_TEXT_BAD = re.compile(rb"[\x00-\x08\x0b\x0e-\x1a\x1c-\x1f\x7f]")
_HDR_LINE = re.compile(rb"^[A-Za-z][A-Za-z0-9-]{1,40}:[ \t]")
_MBOX_FROM = re.compile(rb"^From \S+ +(Mon|Tue|Wed|Thu|Fri|Sat|Sun) ")
_MAIL_KEYS = {"from", "to", "cc", "subject", "date", "message-id", "received", "mime-version", "return-path",
              "delivered-to", "reply-to", "content-type"}
EMAIL_PREFIXES = (b"Return-Path:", b"Received:", b"From:", b"Delivered-To:", b"Message-ID:", b"Message-Id:",
                  b"MIME-Version:", b"Date:", b"Subject:", b"To:", b"X-", b"Reply-To:", b"From ")


def _text_end(r, off, limit) -> int:
    pos = off
    while pos < limit:
        b = r.read(pos, min(1 << 20, limit - pos))
        if not b:
            return pos
        m = _TEXT_BAD.search(b)
        if m:
            return pos + m.start()
        pos += len(b)
    return limit


def carve_email(r, off, limit, opts):
    head = r.read(off, 8192)
    is_mbox = bool(_MBOX_FROM.match(head))
    if not is_mbox and not _HDR_LINE.match(head):
        return None
    bad = _TEXT_BAD.search(head)
    if bad and bad.start() < 64:
        return None
    hdr_end = head.find(b"\n\n")
    hdr_end2 = head.find(b"\r\n\r\n")
    if hdr_end < 0 and hdr_end2 < 0:
        return None
    end = _text_end(r, off, limit)
    data = r.read(off, min(end - off, 4 * MB))
    body = data.split(b"\n", 1)[1] if is_mbox else data
    try:
        msg = email.parser.BytesParser(policy=email.policy.compat32).parsebytes(body, headersonly=True)
    except Exception:  # noqa: BLE001
        return None
    keys = {k.lower() for k in msg.keys()}
    if "from" not in keys or len(keys & _MAIL_KEYS) < 3:
        return None
    typ, ext, mime = ("mbox", "mbox", "application/mbox") if is_mbox else ("eml", "eml", "message/rfc822")
    length = end - off
    method = "e-mail: RFC 5322 header block + text extent"
    v, detail = "valid", f"{len(keys & _MAIL_KEYS)} mail headers"
    ct = msg.get("Content-Type", "") or ""
    m = re.search(r'boundary="?([^";\s]+)"?', ct, re.I)
    if m:
        closing = ("--" + m.group(1) + "--").encode("latin-1", "replace")
        if r.find(closing, off, end) < 0:
            v, detail = "partial", detail + "; multipart without closing boundary (truncated or overwritten)"
        else:
            cend = r.find(closing, off, end) + len(closing)
            tail = r.read(cend, 2)
            cend += 2 if tail == b"\r\n" else (1 if tail[:1] == b"\n" else 0)
            length = max(cend, off) - off if not is_mbox else length
    if end >= limit and v == "valid":
        detail += "; text continues to the end of the range"
    return _res(typ, ext, mime, length, v, method, detail)


def carve_text(r, off, limit, opts):
    cap = min(limit, off + int(opts.get("text_max", MAX_SIZE["text"])))
    end = _text_end(r, off, cap)
    n = end - off
    if n < int(opts.get("text_min", 512)):
        return None
    data = r.read(off, min(n, 64 * KB))
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as e:
        if e.start < len(data) - 4:
            return None
    words = len(re.findall(rb"[A-Za-z]{3,}", data))
    if words < max(5, len(data) // 200):
        return None
    return _res("text", "txt", "text/plain", n, "valid", "text: printable run", f"{n} bytes of text"
                + ("; capped" if end >= cap and cap < limit else ""))


# ============================================================================ registry
#: (type, signature bytes, carver); the scanner matches the signature at aligned offsets (or anywhere)
SIGNATURES = [
    ("jpeg", b"\xff\xd8\xff", carve_jpeg),
    ("png", PNG_SIG, carve_png),
    ("gif", b"GIF87a", carve_gif),
    ("gif", b"GIF89a", carve_gif),
    ("pdf", b"%PDF-", carve_pdf),
    ("zip", b"PK\x03\x04", carve_zip),
    ("ole", OLE_SIG, carve_ole),
    ("sqlite", SQLITE_SIG, carve_sqlite),
]
EMAIL_SIGNATURES = [("eml", p, carve_email) for p in EMAIL_PREFIXES]
#: signatures too weak to search at every byte: used only at sector starts (extension modules may add some)
ALIGNED_SIGNATURES: list = []
ALL_TYPES = ("jpeg", "png", "gif", "pdf", "zip", "ole", "sqlite", "eml", "text")
DEFAULT_TYPES = ("jpeg", "png", "gif", "pdf", "zip", "ole", "sqlite", "eml")

# ---------------------------------------------------------------------------- extension carver modules
# Each module (own file per area) exports SIGNATURES [(type, magic, fn)], optionally EMAIL-style lists in
# SIGNATURES too, ALL_TYPES and DEFAULT_TYPES tuples. Helpers above (_res, _zero_sector, _pil_check, ...) may be
# imported from this module. Loaded last so a broken extension never disables the core carvers.
import importlib as _importlib

#: extension modules that failed to load: {module: "ExcType: message"} - reported in the carving report so a
#: missing carver type is never silent
LOAD_ERRORS: dict = {}
for _mod in ("carvers_docs", "carvers_media", "carvers_misc"):
    try:
        _m = _importlib.import_module(f"{__package__}.{_mod}")
    except ModuleNotFoundError as _e:
        if _e.name != f"{__package__}.{_mod}":
            LOAD_ERRORS[_mod] = f"{type(_e).__name__}: {_e}"
        continue
    except Exception as _e:  # noqa: BLE001 - a broken extension must not disable the core carvers
        LOAD_ERRORS[_mod] = f"{type(_e).__name__}: {str(_e)[:300]}"
        continue
    SIGNATURES += list(getattr(_m, "SIGNATURES", []))
    ALIGNED_SIGNATURES += list(getattr(_m, "ALIGNED_SIGNATURES", []))
    ALL_TYPES = tuple(dict.fromkeys(ALL_TYPES + tuple(getattr(_m, "ALL_TYPES", ()))))
    DEFAULT_TYPES = tuple(dict.fromkeys(DEFAULT_TYPES + tuple(getattr(_m, "DEFAULT_TYPES", ()))))

# improved EML carver (exact end by Content-Length / closing boundary; consecutive deleted mails kept apart)
if "carvers_docs" not in LOAD_ERRORS:
    try:
        from .carvers_docs import carve_eml as _carve_eml
        EMAIL_SIGNATURES = [(t, p, _carve_eml if not p.startswith(b"From ") else fn) for t, p, fn in EMAIL_SIGNATURES]
    except ImportError:
        pass
