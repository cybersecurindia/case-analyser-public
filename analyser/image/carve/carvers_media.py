"""Structure-based carvers for pictures (other than JPEG/PNG/GIF), video and audio.

Same contract as the core carvers (analyser/image/carve/carvers.py): ``carve(r, off, limit, opts) -> dict | None``;
the end of every file is taken from its own structure (box / chunk / element / object sizes, page and frame chains,
IFD and directory offsets, declared file sizes) and the structure is checked again (sample tables against the media
data, CRCs of Ogg pages, frame headers of MP3 / AAC / AMR / FLAC, Pillow decode of pictures). When the end cannot
be established the carve is capped (end of the unallocated run, or where the structure breaks) and marked
``partial`` with the reason.

Several signature types share one magic (ISO-BMFF ``ftyp``, RIFF, TIFF): they map to the same carver, which
classifies the file and returns None when its class is not among the selected types (``opts["types"]``).
Signatures may carry a 4th element: the position of the magic inside the header (``????ftyp`` = 4).
No GPL code: pure-Python structure walking; Pillow (HPND) decodes pictures (HEIC is checked structurally - the
pillow-heif wheels bundle GPL x265, so it is not used).
"""
from __future__ import annotations

import re
import struct
import uuid
import zlib

from .carvers import KB, MB, MAX_SIZE as _CORE_MAX_SIZE, VALIDATE_MAX, _pil_check, _res, _zero_sector

GB = 1024 * MB

#: maximum carved size per signature type (merged into the core table; options "max_sizes" may override)
MAX_SIZE = {"mp4": 32 * GB, "m4a": 2 * GB, "heic": 256 * MB, "raw": 512 * MB, "tiff": 4 * GB, "bmp": 1 * GB,
            "webp": 64 * MB, "ico": 16 * MB, "psd": 4 * GB, "jp2": 1 * GB, "avi": 16 * GB, "mkv": 32 * GB,
            "flv": 8 * GB, "asf": 16 * GB, "mpeg_ps": 8 * GB, "mpeg_ts": 16 * GB, "wav": 8 * GB, "mp3": 1 * GB,
            "amr": 256 * MB, "aac": 1 * GB, "ogg": 2 * GB, "flac": 4 * GB, "aiff": 4 * GB}
for _k, _v in MAX_SIZE.items():
    _CORE_MAX_SIZE.setdefault(_k, _v)

#: minimum consecutive frames for a carve that starts on a bare frame sync (no tag / file header)
MIN_SYNC_FRAMES = 8
#: minimum consecutive 188/192-byte packets for an MPEG transport stream
TS_MIN_PACKETS = 64

_MIME = {
    "mp4": ("mp4", "video/mp4"), "mov": ("mov", "video/quicktime"), "m4v": ("m4v", "video/x-m4v"),
    "3gp": ("3gp", "video/3gpp"), "3g2": ("3g2", "video/3gpp2"), "m4a": ("m4a", "audio/mp4"),
    "heic": ("heic", "image/heic"), "heif": ("heif", "image/heif"), "avif": ("avif", "image/avif"),
    "cr3": ("cr3", "image/x-canon-cr3"), "tiff": ("tif", "image/tiff"), "cr2": ("cr2", "image/x-canon-cr2"),
    "nef": ("nef", "image/x-nikon-nef"), "arw": ("arw", "image/x-sony-arw"), "dng": ("dng", "image/x-adobe-dng"),
    "bmp": ("bmp", "image/bmp"), "webp": ("webp", "image/webp"), "ico": ("ico", "image/x-icon"),
    "cur": ("cur", "image/x-icon"), "psd": ("psd", "image/vnd.adobe.photoshop"), "psb": ("psb", "image/vnd.adobe.photoshop"),
    "jp2": ("jp2", "image/jp2"), "j2k": ("j2k", "image/x-jp2-codestream"),
    "avi": ("avi", "video/x-msvideo"), "mkv": ("mkv", "video/x-matroska"), "mka": ("mka", "audio/x-matroska"),
    "webm": ("webm", "video/webm"), "weba": ("webm", "audio/webm"), "flv": ("flv", "video/x-flv"),
    "wmv": ("wmv", "video/x-ms-wmv"), "wma": ("wma", "audio/x-ms-wma"), "mpg": ("mpg", "video/mpeg"),
    "ts": ("ts", "video/mp2t"), "m2ts": ("m2ts", "video/mp2t"),
    "wav": ("wav", "audio/wav"), "mp3": ("mp3", "audio/mpeg"), "amr": ("amr", "audio/amr"),
    "awb": ("awb", "audio/amr-wb"), "aac": ("aac", "audio/aac"), "ogg": ("ogg", "audio/ogg"),
    "opus": ("opus", "audio/ogg"), "oga": ("oga", "audio/ogg"), "ogv": ("ogv", "video/ogg"),
    "spx": ("spx", "audio/ogg"), "flac": ("flac", "audio/flac"), "aiff": ("aiff", "audio/aiff"),
}


def _r(kind, length, validation, method, detail="", mime=None):
    ext, m = _MIME[kind]
    return _res(kind, ext, mime or m, length, validation, method, detail)


def _on(opts, *types) -> bool:
    t = (opts or {}).get("types")
    return not t or any(x in t for x in types)


def _vmax(opts) -> int:
    return int((opts or {}).get("validate_max") or VALIDATE_MAX)


def _pil(r, off, length, opts, kind):
    if length > _vmax(opts):
        return "valid", "structure only (not decoded: large)"
    return _pil_check(r.read(off, length), kind)


def _printable4(t: bytes) -> bool:
    return len(t) == 4 and all(0x20 <= c < 0x7F for c in t)


def _u16(b, o=0, e="<"):
    return struct.unpack_from(e + "H", b, o)[0]


def _u32(b, o=0, e="<"):
    return struct.unpack_from(e + "I", b, o)[0]


def _u64(b, o=0, e="<"):
    return struct.unpack_from(e + "Q", b, o)[0]


# ============================================================================ ISO-BMFF (MP4/MOV/3GP/M4A/HEIF/CR3)
_BMFF_TOP = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"udta", b"uuid", b"meta", b"pdin", b"moof",
             b"mfra", b"sidx", b"styp", b"emsg", b"prft", b"pnot", b"junk", b"PICT", b"idat", b"ssix", b"Xtra",
             b"beam", b"CTBO"}
_QT_START = {b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}
_HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"heif"}
_HEIF_GENERIC = {b"mif1", b"msf1", b"mif2"}
_AVIF_BRANDS = {b"avif", b"avis"}
_VIDEO_NAL = {b"avc1": "avcC", b"avc3": "avcC", b"hvc1": "hvcC", b"hev1": "hvcC"}
_BMFF_METHOD = "iso-bmff: top-level box walk + moov sample tables / meta iloc extents"
_MOOV_PARSE_MAX = 64 * MB


def _bmff_class(major: bytes, brands: set) -> str:
    if major == b"crx ":
        return "cr3"
    if major in _AVIF_BRANDS or (major in _HEIF_GENERIC and brands & _AVIF_BRANDS):
        return "avif"
    if major in _HEIF_BRANDS or (major in _HEIF_GENERIC and brands & _HEIF_BRANDS):
        return "heic"
    if major in _HEIF_GENERIC:
        return "heif"
    if major == b"qt  ":
        return "mov"
    if major in (b"M4A ", b"M4B ", b"M4P "):
        return "m4a"
    if major.startswith(b"M4V"):
        return "m4v"
    if major.startswith(b"3g2"):
        return "3g2"
    if major.startswith(b"3g"):
        return "3gp"
    return "mp4"


def _class_type(cls: str) -> str:
    return {"cr3": "raw", "heic": "heic", "heif": "heic", "avif": "heic", "m4a": "m4a"}.get(cls, "mp4")


def _box_head(r, pos):
    h = r.read(pos, 16)
    if len(h) < 8:
        return None
    size, t = struct.unpack(">I4s", h[:8])
    if size == 1:
        if len(h) < 16:
            return None
        return t, struct.unpack(">Q", h[8:16])[0], 16
    if size == 0:
        return t, -1, 8
    return t, size, 8


def _children(buf: bytes, start: int, end: int):
    """(type, payload start, box end) of the boxes in buf[start:end]; stops at the first malformed box."""
    p = start
    while p + 8 <= end:
        size, t = struct.unpack_from(">I4s", buf, p)
        hl = 8
        if size == 1:
            if p + 16 > end:
                return
            size, hl = struct.unpack_from(">Q", buf, p + 8)[0], 16
        elif size == 0:
            size = end - p
        if size < hl or p + size > end:
            return
        yield t, p + hl, p + size
        p += size


def _find(buf, start, end, *path):
    """Payload ranges of the boxes at path (e.g. b'trak', b'mdia') below buf[start:end]."""
    out = [(start, end)]
    for t in path:
        out = [(s, e) for a, b in out for (tt, s, e) in _children(buf, a, b) if tt == t]
    return out


def _full_u32s(buf, s, e, hdr, n_per):
    """Entries of a full box table: (version/flags, entry_count[, extra]) then n_per u32 per entry."""
    cnt = _u32(buf, s + hdr - 4, ">")
    avail = (e - s - hdr) // (4 * n_per)
    cnt = min(cnt, avail)
    return struct.unpack_from(f">{cnt * n_per}I", buf, s + hdr) if cnt else ()


def _parse_trak(buf, s, e) -> dict:
    tr = {"handler": None, "format": None, "chunks": [], "nal_len": None, "samples": 0}
    for ms, me in _find(buf, s, e, b"mdia"):
        for t, ps, pe in _children(buf, ms, me):
            if t == b"hdlr" and pe - ps >= 12:
                tr["handler"] = buf[ps + 8:ps + 12].decode("latin-1")
            elif t == b"mdhd" and pe - ps >= 24:
                v = buf[ps]
                ts, dur = (_u32(buf, ps + 20, ">"), _u64(buf, ps + 24, ">")) if v == 1 else \
                    (_u32(buf, ps + 12, ">"), _u32(buf, ps + 16, ">"))
                if ts:
                    tr["seconds"] = dur / ts
        for ss, se in _find(buf, ms, me, b"minf", b"stbl"):
            stco, stsc, sizes, const, count = [], [], None, 0, 0
            for t, ps, pe in _children(buf, ss, se):
                if t == b"stsd" and pe - ps >= 16:
                    tr["format"] = buf[ps + 12:ps + 16]
                    want = _VIDEO_NAL.get(tr["format"])
                    if want:
                        i = buf.find(want.encode(), ps, pe)
                        if want == "avcC" and 0 < i and i + 9 <= pe:
                            tr["nal_len"] = (buf[i + 8] & 3) + 1
                        elif want == "hvcC" and 0 < i and i + 26 <= pe:
                            tr["nal_len"] = (buf[i + 25] & 3) + 1
                elif t == b"stco":
                    stco = list(_full_u32s(buf, ps, pe, 8, 1))
                elif t == b"co64" and pe - ps >= 8:
                    n = min(_u32(buf, ps + 4, ">"), (pe - ps - 8) // 8)
                    stco = list(struct.unpack_from(f">{n}Q", buf, ps + 8)) if n else []
                elif t == b"stsc":
                    v = _full_u32s(buf, ps, pe, 8, 3)
                    stsc = [(v[i], v[i + 1]) for i in range(0, len(v), 3)]
                elif t == b"stsz" and pe - ps >= 12:
                    const, count = _u32(buf, ps + 4, ">"), _u32(buf, ps + 8, ">")
                    if const == 0:
                        n = min(count, (pe - ps - 12) // 4)
                        sizes = struct.unpack_from(f">{n}I", buf, ps + 12) if n else ()
                        count = n
                elif t == b"stz2" and pe - ps >= 12:
                    fs, count = buf[ps + 7], _u32(buf, ps + 8, ">")
                    raw = buf[ps + 12:pe]
                    if fs == 16:
                        count = min(count, len(raw) // 2)
                        sizes = struct.unpack_from(f">{count}H", raw) if count else ()
                    elif fs == 8:
                        count = min(count, len(raw))
                        sizes = tuple(raw[:count])
                    elif fs == 4:
                        count = min(count, len(raw) * 2)
                        sizes = tuple((raw[i // 2] >> (4 * (1 - i % 2))) & 15 for i in range(count))
            tr["samples"] = count
            if stco and stsc:
                cum = [0]
                if sizes is not None:
                    acc = 0
                    for x in sizes:
                        acc += x
                        cum.append(acc)
                smp = 0
                for ri, (fc, spc) in enumerate(stsc):
                    last = stsc[ri + 1][0] - 1 if ri + 1 < len(stsc) else len(stco)
                    for c in range(max(1, fc), min(last, len(stco)) + 1):
                        if sizes is not None:
                            a, b = min(smp, count), min(smp + spc, count)
                            nb, first = cum[b] - cum[a], (sizes[a] if a < count else 0)
                        else:
                            nb, first = spc * const, const
                        tr["chunks"].append((stco[c - 1], nb, first))
                        smp += spc
    return tr


def _parse_moov(buf: bytes, hl: int = 8) -> dict:
    info = {"tracks": [], "fragmented": False, "seconds": None, "compressed": False}
    for t, ps, pe in _children(buf, hl, len(buf)):
        if t == b"mvhd" and pe - ps >= 20:
            v = buf[ps]
            ts, dur = (_u32(buf, ps + 20, ">"), _u64(buf, ps + 24, ">")) if v == 1 else \
                (_u32(buf, ps + 12, ">"), _u32(buf, ps + 16, ">"))
            if ts:
                info["seconds"] = dur / ts
        elif t == b"trak":
            info["tracks"].append(_parse_trak(buf, ps, pe))
        elif t == b"mvex":
            info["fragmented"] = True
        elif t == b"cmov":
            info["compressed"] = True
    return info


def _parse_iloc(buf, s, e):
    """(max end of file-offset extents, item count, open_ended) of an 'iloc' payload."""
    v = buf[s]
    p = s + 4
    if p + 2 > e:
        return None
    os_, ls_ = buf[p] >> 4, buf[p] & 15
    bos, isz = buf[p + 1] >> 4, (buf[p + 1] & 15 if v in (1, 2) else 0)
    p += 2
    if any(x not in (0, 4, 8) for x in (os_, ls_, bos, isz)):
        return None

    def rd(n):
        nonlocal p
        if n == 0:
            return 0
        if p + n > e:
            raise ValueError("iloc truncated")
        x = int.from_bytes(buf[p:p + n], "big")
        p += n
        return x
    try:
        cnt = rd(2 if v < 2 else 4)
        mx, open_ended = 0, False
        for _ in range(cnt):
            rd(2 if v < 2 else 4)
            cm = rd(2) & 15 if v in (1, 2) else 0
            rd(2)
            base = rd(bos)
            for _ in range(rd(2)):
                if isz:
                    rd(isz)
                eo, el = rd(os_), rd(ls_)
                if cm == 0:
                    if el == 0:
                        open_ended = True
                    mx = max(mx, base + eo + el)
        return mx, cnt, open_ended
    except ValueError:
        return None


def _parse_meta(buf: bytes) -> dict:
    """HEIF 'meta' (full box): handler, primary item, iloc extents, image size."""
    info = {"handler": None, "iloc": None, "size": None}
    for t, ps, pe in _children(buf, 12, len(buf)):
        if t == b"hdlr" and pe - ps >= 12:
            info["handler"] = buf[ps + 8:ps + 12].decode("latin-1")
        elif t == b"iloc":
            info["iloc"] = _parse_iloc(buf, ps, pe)
        elif t == b"iprp":
            for s2, e2 in _find(buf, ps, pe, b"ipco", b"ispe"):
                if e2 - s2 >= 12 and not info["size"]:
                    info["size"] = (_u32(buf, s2 + 4, ">"), _u32(buf, s2 + 8, ">"))
    return info


def _check_video_samples(r, off, tr) -> int | None:
    """Relative offset of the first sampled video chunk whose first sample is not a length-prefixed NAL unit
    (overwritten / fragmented data), or None. Checks up to 256 chunks spread over the file."""
    n = tr.get("nal_len")
    if not n or not tr["chunks"]:
        return None
    ch = sorted(tr["chunks"])
    step = max(1, len(ch) // 256)
    for co, nb, first in ch[::step]:
        if first <= n:
            continue
        b = r.read(off + co, n + 1)
        if len(b) < n + 1:
            return co
        ln = int.from_bytes(b[:n], "big")
        if ln == 0 or ln + n > first or b[n] & 0x80:
            return co
    return None


def _moov_media_end(moov: dict) -> int:
    """Furthest byte (relative to the file start) of the media data referenced by the sample tables."""
    return max((co + nb for tr in moov["tracks"] for co, nb, _ in tr["chunks"]), default=0)


def carve_isobmff(r, off, limit, opts):
    h = r.read(off, 64)
    if len(h) < 16:
        return None
    size, t = struct.unpack(">I4s", h[:8])
    if t == b"ftyp":
        if size < 16 or size > 4096 or size % 4 or not _printable4(h[8:12]):
            return None
        major = h[8:12]
        brands = {h[i:i + 4] for i in range(16, min(size, len(h)) - 3, 4)}
        cls = _bmff_class(major, brands)
    elif t in _QT_START:
        if size != 1 and (size < 8 or (t == b"wide" and size != 8)):
            return None
        major, cls = None, "mov"
    else:
        return None
    if not _on(opts, _class_type(cls)):
        return None
    boxes = []
    pos = off
    stop = trunc = None
    to_eof = None
    moov = None
    while pos + 8 <= limit:
        bh = _box_head(r, pos)
        if bh is None:
            break
        bt, bsz, hl = bh
        if bt not in _BMFF_TOP:
            stop = "end of the box chain"
            break
        if boxes and (bt == b"ftyp" or (bt == b"moov" and moov is not None)):
            stop = f"next file starts ('{bt.decode()}')"
            break
        if moov is not None and bt in (b"wide", b"mdat") and not moov["fragmented"] and \
                any(b[0] == b"mdat" for b in boxes) and _moov_media_end(moov) <= pos - off:
            stop = f"next file starts ('{bt.decode()}' after a complete movie)"   # ftyp-less QuickTime files
            break
        if bsz == -1:
            to_eof = (bt, pos, hl)
            break
        if bsz < hl:
            stop = f"invalid box size at +{pos - off}"
            break
        if pos + bsz > limit:
            trunc = (bt, pos, bsz)
            break
        boxes.append((bt, pos, bsz, hl))
        if bt == b"moov" and moov is None and bsz <= _MOOV_PARSE_MAX:
            moov = _parse_moov(r.read(pos, bsz), hl)
        pos += bsz
    types = [b[0] for b in boxes] + ([to_eof[0]] if to_eof else []) + ([trunc[0]] if trunc else [])
    if major is None and not ({b"moov", b"mdat"} & set(types)):
        return None                    # QuickTime start without ftyp: needs a movie or media-data box
    if len(types) < 2 and not to_eof:
        if major is None or not trunc:
            return None
    # ---------------------------------------------------------------- index boxes
    meta = None
    for bt, bp, bs, hl in boxes:
        if bt == b"meta" and meta is None and bs <= _MOOV_PARSE_MAX:
            meta = _parse_meta(r.read(bp, bs))
    notes = []
    media_end = _moov_media_end(moov) if moov else 0
    if meta and meta["iloc"]:
        media_end = max(media_end, meta["iloc"][0])
    # refine the class from the tracks: audio-only movies
    if moov and cls in ("mp4", "m4v", "mov", "3gp", "3g2"):
        hs = {tr["handler"] for tr in moov["tracks"]}
        if "soun" in hs and "vide" not in hs:
            if cls in ("mp4", "m4v"):
                cls = "m4a"
            notes.append("audio only")
    mime = None
    if cls in ("3gp", "3g2", "mov") and "audio only" in notes:
        mime = {"3gp": "audio/3gpp", "3g2": "audio/3gpp2", "mov": "audio/quicktime"}[cls]
    # ---------------------------------------------------------------- end
    v = "valid"
    if trunc:
        end = limit
        v = "partial"
        notes.append(f"'{trunc[0].decode('latin-1')}' box at +{trunc[1] - off} declares {trunc[2]} bytes; "
                     f"the unallocated range ends after {limit - off}")
    elif to_eof:
        bt, bp, hl = to_eof
        if media_end and (moov or meta) and media_end >= bp + hl - off:
            end = off + media_end
            notes.append(f"last box '{bt.decode('latin-1')}' runs to end of file: end taken from the sample tables")
            if end > limit:
                end, v = limit, "partial"
                notes.append("sample data beyond the unallocated range")
        else:
            end = _zero_sector(r, bp + hl, limit, (opts or {}).get("alignment", 512) or 512)
            v = "partial"
            notes.append(f"last box '{bt.decode('latin-1')}' runs to end of file and no index gives its size: "
                         "carved to the first zero sector / end of range")
    else:
        end = pos
    length = end - off
    has_index = moov is not None or (meta is not None and meta["iloc"] is not None) or \
        (trunc is not None and trunc[0] == b"moov")
    has_media = b"mdat" in types or (meta is not None and meta["iloc"] is not None)
    if not has_index:
        if not has_media:
            return _r(cls, length, "invalid", _BMFF_METHOD, "no movie (moov) or item (meta) box")
        v = "partial"
        notes.append("media data without a movie (moov) box: index missing or overwritten (not playable without "
                     "repair)")
    elif moov is not None:
        if moov["compressed"]:
            notes.append("compressed movie header (cmov): tables not checked")
        elif moov["fragmented"]:
            nf = types.count(b"moof")
            notes.append(f"fragmented movie: {nf} fragments")
        elif media_end > length:
            v = "partial"
            notes.append(f"sample tables reference data up to +{media_end}, the carved file ends at +{length} "
                         "(truncated)")
        elif not media_end and any(tr["samples"] for tr in moov["tracks"]):
            v = "partial"
            notes.append("no chunk offsets in the sample tables")
        for tr in moov["tracks"]:
            if tr["handler"] == "vide" and media_end <= length:
                bad = _check_video_samples(r, off, tr)
                if bad is not None:
                    v = "partial"
                    notes.append(f"video sample data at +{bad} is not a valid NAL unit: overwritten or the file is "
                                 "fragmented from about there")
                    break
        tk = ", ".join(f"{tr['handler'] or '?'} {(tr['format'] or b'?').decode('latin-1').strip()}"
                       for tr in moov["tracks"])
        notes.insert(0, f"{len(moov['tracks'])} track(s) ({tk})" +
                     (f", {moov['seconds']:.1f} s" if moov.get("seconds") else ""))
    elif meta is not None:
        mx, cnt, open_ended = meta["iloc"]
        notes.insert(0, f"{cnt} item(s)" + (f", {meta['size'][0]}x{meta['size'][1]}" if meta["size"] else ""))
        if mx > length:
            v = "partial"
            notes.append(f"item extents reach +{mx}, the carved file ends at +{length} (truncated)")
        if open_ended:
            notes.append("an item extent runs to end of file")
    if v == "valid" and cls == "avif":
        pv, pd = _pil(r, off, length, opts, "avif")
        notes.append(pd)
        if pv != "valid":
            v = "partial"
    elif cls in ("heic", "heif") and v == "valid":
        notes.append("structure only (HEIF decoding not available)")
    if stop and stop != "end of the box chain" and v == "valid" and not to_eof:
        notes.append(stop)
    brand = f"brand '{major.decode('latin-1').strip()}'; " if major else "QuickTime (no ftyp); "
    return _r(cls, length, v, _BMFF_METHOD, brand + "; ".join(notes), mime)


# ============================================================================ RIFF (WAV / AVI / WebP) + AIFF
_RIFF_METHOD = {"wav": "riff/wave: RIFF size + chunk walk + fmt check", "avi": "riff/avi: RIFF size (+ AVIX "
                "continuations) + hdrl/movi chunk walk", "webp": "riff/webp: RIFF size + chunk walk + decode"}
_AVI_CK = re.compile(rb"^(\d\d(dc|db|wb|tx|pc)|ix\d\d|JUNK|LIST|idx1|RIFF)$")


def _riff_chunks(r, start, end):
    """(id, pos, size) of the chunks in [start, end); returns (chunks, broken_at or None)."""
    out = []
    p = start
    while p + 8 <= end:
        h = r.read(p, 8)
        cid, sz = h[:4], _u32(h, 4)
        if not _printable4(cid):
            return out, p
        if p + 8 + sz > end:
            out.append((cid, p, sz))
            return out, p
        out.append((cid, p, sz))
        p += 8 + sz + (sz & 1)
    return out, None


def _wav_fmt(b: bytes):
    if len(b) < 16:
        return None
    tag, ch, rate, avg, align, bits = struct.unpack_from("<HHIIHH", b)
    if not (1 <= ch <= 64 and 1000 <= rate <= 768000 and align >= 1):
        return None
    return {"tag": tag, "channels": ch, "rate": rate, "avg": avg, "align": align, "bits": bits}


def carve_riff(r, off, limit, opts):
    h = r.read(off, 64)
    if len(h) < 12:
        return None
    form = h[8:12]
    if h[:4] == b"RF64":
        if form != b"WAVE" or h[12:16] != b"ds64" or not _on(opts, "wav"):
            return None
        riff = _u64(h, 20)
        kind = "wav"
    elif h[:4] == b"RIFF":
        kind = {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp"}.get(form)
        if kind is None or not _on(opts, kind):
            return None
        riff = _u32(h, 4)
    else:
        return None
    method = _RIFF_METHOD[kind] + ("" if h[:4] == b"RIFF" else " (RF64 64-bit sizes)")
    first = h[12:16]
    if not _printable4(first) or (kind == "webp" and first not in (b"VP8 ", b"VP8L", b"VP8X")):
        return None
    if kind == "avi" and first != b"LIST":
        return None
    notes = []
    streamed = riff in (0, 0xFFFFFFFF) or riff < 4
    end = off + 8 + riff + (riff & 1) if not streamed else limit
    v = "valid"
    if end > limit:
        if not streamed:
            notes.append(f"RIFF size {riff} reaches beyond the unallocated range ({limit - off} bytes)")
        end, v = limit, "partial"
    chunks, broken = _riff_chunks(r, off + 12, end)
    if not chunks:
        return None
    if not streamed and broken is None and v == "valid":
        cid, p, sz = chunks[-1]
        if sz & 1 and p + 8 + sz == end and end < limit and r.read(end, 1) == b"\x00":
            end += 1               # odd last chunk: its pad byte follows (writers that leave it out of the RIFF size)
            notes.append("pad byte of the odd-sized last chunk included (not counted in the RIFF size)")
    ids = [c[0] for c in chunks]
    if kind == "wav":
        fmt = data = None
        rf_data = 0
        for cid, p, sz in chunks:
            if cid == b"fmt ":
                fmt = _wav_fmt(r.read(p + 8, min(sz, 40)))
            elif cid == b"data":
                data = (p, sz)
            elif cid == b"ds64":
                ds = r.read(p + 8, 24)
                if len(ds) == 24:
                    rf_data = _u64(ds, 8)
        if fmt is None:
            return _r("wav", min(end, off + 4096) - off, "invalid", method, "no valid 'fmt ' chunk")
        if h[:4] == b"RF64" and data and data[1] == 0xFFFFFFFF:
            data = (data[0], rf_data)
        if data is None:
            v = "partial"
            notes.append("no 'data' chunk")
        else:
            dend = data[0] + 8 + data[1]
            if streamed:
                if data[1] in (0, 0xFFFFFFFF) or dend > limit:
                    end = _zero_sector(r, data[0] + 8, limit, (opts or {}).get("alignment", 512) or 512)
                    v = "partial"
                    notes.append("RIFF/data sizes not set (recording not finalised): carved to the first zero "
                                 "sector / end of range")
                else:
                    end = dend
                    notes.append("RIFF size not set: end taken from the 'data' chunk")
            elif dend > end:
                v = "partial"
                notes.append(f"'data' chunk declares {data[1]} bytes beyond the RIFF end")
            if fmt["avg"]:
                notes.insert(0, f"{fmt['channels']} ch, {fmt['rate']} Hz, {fmt['bits']} bit, "
                             f"{data[1] / fmt['avg']:.1f} s" if data[1] != 0xFFFFFFFF else "")
    elif kind == "avi":
        if ids[0] != b"LIST" or r.read(chunks[0][1] + 8, 4) != b"hdrl":
            return None
        avih = r.read(chunks[0][1] + 12, 8 + 56)
        if avih[:4] != b"avih":
            return None
        frames, streams, w, hh = struct.unpack_from("<I4xI4xII", avih, 8 + 16)
        notes.append(f"{w}x{hh}, {streams} stream(s), {frames} frames")
        movi = next(((p, sz) for cid, p, sz in chunks if cid == b"LIST" and r.read(p + 8, 4) == b"movi"), None)
        if movi is None:
            v = "partial"
            notes.append("no 'movi' list")
        else:
            mend = min(movi[0] + 8 + movi[1], end)
            p, n = movi[0] + 12, 0
            while p + 8 <= mend and n < 4_000_000:
                ck = r.read(p, 8)
                if not _AVI_CK.match(ck[:4]):
                    v = "partial"
                    notes.append(f"'movi' chunk chain breaks at +{p - off} (overwritten or fragmented)")
                    break
                n += 1
                p += 12 if ck[:4] in (b"LIST", b"RIFF") else 8 + _u32(ck, 4) + (_u32(ck, 4) & 1)
            notes.append(f"{n} movi chunks")
        if b"idx1" in ids:
            notes.append("idx1 index present")
        # OpenDML: RIFF 'AVIX' continuations follow the first RIFF
        nx = 0
        while v == "valid" and end + 12 <= limit:
            x = r.read(end, 12)
            if x[:4] != b"RIFF" or x[8:12] != b"AVIX":
                break
            xs = _u32(x, 4)
            if end + 8 + xs > limit:
                end, v = limit, "partial"
                notes.append("AVIX continuation cut by the end of the unallocated range")
                break
            end += 8 + xs + (xs & 1)
            nx += 1
        if nx:
            notes.append(f"{nx} OpenDML AVIX continuation(s)")
    else:  # webp
        if v == "valid":
            pv, pd = _pil(r, off, end - off, opts, "webp")
            notes.append(pd)
            if pv != "valid":
                v = "partial"
    if broken is not None and v == "valid" and not streamed:
        v = "partial"
        notes.append(f"chunk chain breaks at +{broken - off}")
    return _r(kind, end - off, v, method, "; ".join(x for x in notes if x))


def _ext80(b: bytes) -> float:
    e = ((b[0] & 0x7F) << 8) | b[1]
    m = int.from_bytes(b[2:10], "big")
    return 0.0 if m == 0 else m * 2.0 ** (e - 16383 - 63)


def carve_aiff(r, off, limit, opts):
    h = r.read(off, 12)
    if len(h) < 12 or h[:4] != b"FORM" or h[8:12] not in (b"AIFF", b"AIFC"):
        return None
    size = _u32(h, 4, ">")
    if size < 4 + 8 + 18:
        return None
    method = "iff/aiff: FORM size + chunk walk + COMM/SSND check"
    end = off + 8 + size + (size & 1)
    v, notes = "valid", []
    if end > limit:
        end, v = limit, "partial"
        notes.append(f"FORM size {size} reaches beyond the unallocated range")
    p, comm, ssnd = off + 12, None, None
    while p + 8 <= end:
        ck = r.read(p, 8)
        cid, sz = ck[:4], _u32(ck, 4, ">")
        if not _printable4(cid):
            if v == "valid":
                v = "partial"
                notes.append(f"chunk chain breaks at +{p - off}")
            break
        if cid == b"COMM":
            comm = r.read(p + 8, 18)
        elif cid == b"SSND":
            ssnd = sz
        p += 8 + sz + (sz & 1)
    if comm is None or len(comm) < 18:
        return None
    ch, frames, bits = struct.unpack_from(">HIH", comm)
    rate = _ext80(comm[8:18])
    if not (1 <= ch <= 64 and 1000 <= rate <= 768000):
        return None
    notes.insert(0, f"{ch} ch, {rate:.0f} Hz, {bits} bit, {frames / rate:.1f} s")
    if ssnd is None and frames:
        v = "partial"
        notes.append("no SSND chunk")
    return _r("aiff", end - off, v, method, "; ".join(notes))


# ============================================================================ Matroska / WebM (EBML)
_EBML_L1 = {0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1F43B675, 0x1C53BB6B, 0x1941A469, 0x1043A770, 0x1254C367,
            0xEC, 0xBF}
_CLUSTER = 0x1F43B675
_CLUSTER_CHILD = {0xE7, 0x5854, 0xA7, 0xAB, 0xA3, 0xA0, 0xAF, 0xEC, 0xBF}
_EBML_METHOD = "ebml: Segment size / element walk (clusters of unknown size walked) + Tracks check"


def _vint(b: bytes, p: int, keep_marker: bool):
    """(value, length, unknown) of an EBML variable-length integer at b[p]; None when malformed."""
    if p >= len(b):
        return None
    x = b[p]
    if x == 0:
        return None
    n = 8 - x.bit_length() + 1
    if p + n > len(b):
        return None
    val = x if keep_marker else x & (0xFF >> n)
    for i in range(1, n):
        val = (val << 8) | b[p + i]
    unknown = not keep_marker and val == (1 << (7 * n)) - 1
    return val, n, unknown


def _ebml_el(r, pos):
    b = r.read(pos, 12)
    a = _vint(b, 0, True)
    if not a or a[1] > 4:
        return None
    s = _vint(b, a[1], False)
    if not s:
        return None
    return a[0], s[0], a[1] + s[1], s[2]


def _ebml_tracks(buf: bytes) -> list:
    out = []
    p = 0
    while p < len(buf):
        e = _vint(buf, p, True)
        s = e and _vint(buf, p + e[1], False)
        if not s:
            break
        ds = p + e[1] + s[1]
        if e[0] == 0xAE:
            tt = codec = None
            q = ds
            while q < min(len(buf), ds + s[0]):
                e2 = _vint(buf, q, True)
                s2 = e2 and _vint(buf, q + e2[1], False)
                if not s2:
                    break
                d2 = q + e2[1] + s2[1]
                if e2[0] == 0x83:
                    tt = int.from_bytes(buf[d2:d2 + s2[0]], "big")
                elif e2[0] == 0x86:
                    codec = buf[d2:d2 + s2[0]].decode("latin-1", "replace")
                q = d2 + s2[0]
            out.append((tt, codec))
        p = ds + s[0]
    return out


def carve_ebml(r, off, limit, opts):
    el = _ebml_el(r, off)
    if not el or el[0] != 0x1A45DFA3 or el[3] or el[1] > 4096:
        return None
    hdr = r.read(off + el[2], el[1])
    m = re.search(rb"\x42\x82([\x81-\x88])", hdr)
    if not m:
        return None
    n = m.group(1)[0] & 0x7F
    doctype = hdr[m.end():m.end() + n].rstrip(b"\x00")
    if doctype not in (b"matroska", b"webm"):
        return None
    pos = off + el[2] + el[1]
    seg = _ebml_el(r, pos)
    while seg and seg[0] == 0xEC and not seg[3]:                    # Void before the Segment
        pos += seg[2] + seg[1]
        seg = _ebml_el(r, pos)
    if not seg or seg[0] != 0x18538067:
        return _r("webm" if doctype == b"webm" else "mkv", pos - off, "invalid", _EBML_METHOD, "no Segment element")
    ds = pos + seg[2]
    seg_end = None if seg[3] else ds + seg[1]
    bound = min(seg_end, limit) if seg_end is not None else limit
    p, seen, nclusters, broken, tracks, cut = ds, set(), 0, None, [], False
    while p < bound:
        e = _ebml_el(r, p)
        if not e or e[0] not in _EBML_L1:
            if seg_end is not None:
                broken = p
            break
        eid, esz, ehl, unk = e
        seen.add(eid)
        if unk:
            if eid != _CLUSTER:
                broken = p
                break
            nclusters += 1
            q = p + ehl
            nxt = None
            while q < bound:
                c = _ebml_el(r, q)
                if not c:
                    break
                if c[0] in _EBML_L1:
                    nxt = q
                    break
                if c[0] not in _CLUSTER_CHILD or c[3]:
                    break
                q += c[2] + c[1]
            p = min(q, bound)
            if nxt is None:
                break
            continue
        if p + ehl + esz > bound:
            cut = p + ehl + esz > limit
            if not cut:
                broken = p
            p = bound
            break
        if eid == 0x1654AE6B and esz <= 1 * MB:
            tracks = _ebml_tracks(r.read(p + ehl, esz))
        if eid == _CLUSTER:
            nclusters += 1
        p += ehl + esz
    video = any(t == 1 for t, _ in tracks)
    kind = ("webm" if video or not tracks else "weba") if doctype == b"webm" else ("mkv" if video or not tracks
                                                                                   else "mka")
    notes = [f"DocType {doctype.decode()}", f"{len(tracks)} track(s) (" +
             ", ".join(c or "?" for _, c in tracks) + f"), {nclusters} cluster(s)"]
    v = "valid"
    if seg_end is not None:
        end = seg_end
        if seg_end > limit:
            end, v = limit, "partial"
            notes.append(f"Segment declares {seg[1]} bytes; the unallocated range ends first")
        elif broken is not None:
            v = "partial"
            notes.append(f"element chain breaks at +{broken - off} (overwritten or fragmented); carved to the "
                         "declared Segment end")
    else:
        end = p
        notes.append("Segment size unknown (live / streamed recording): end = last element of the chain")
        if p >= limit:
            v = "partial"
            notes.append("chain reaches the end of the unallocated range")
    if 0x1654AE6B not in seen or nclusters == 0:
        v = "partial" if (0x1654AE6B in seen or nclusters) else "invalid"
        notes.append("no Tracks element" if 0x1654AE6B not in seen else "no Cluster")
    return _r(kind, end - off, v, _EBML_METHOD, "; ".join(notes))


# ============================================================================ ASF (WMV / WMA)
def _guid(s: str) -> bytes:
    return uuid.UUID(s).bytes_le


ASF_HEADER = _guid("75B22630-668E-11CF-A6D9-00AA0062CE6C")
_ASF_DATA = _guid("75B22636-668E-11CF-A6D9-00AA0062CE6C")
_ASF_FILEPROP = _guid("8CABDCA1-A947-11CF-8EE4-00C00C205365")
_ASF_STREAMPROP = _guid("B7DC0791-A9B7-11CF-8EE6-00C00C205365")
_ASF_AUDIO = _guid("F8699E40-5B4D-11CF-A8FD-00805F5C442B")
_ASF_VIDEO = _guid("BC19EFC0-5B4D-11CF-A8FD-00805F5C442B")
_ASF_INDEXES = {_guid("33000890-E5B1-11CF-89F4-00A0C90349CB"), _guid("D6E229D3-35DA-11D1-9034-00A0C90349BE"),
                _guid("FEB103F8-12AD-4C64-840F-2A1D2F7AD48C"), _guid("3CB73FD0-0C4A-4803-953D-EDF7B6228F0C")}


def carve_asf(r, off, limit, opts):
    h = r.read(off, 30)
    if len(h) < 30 or h[:16] != ASF_HEADER:
        return None
    hsize, nobj = _u64(h, 16), _u32(h, 24)
    if not (30 < hsize <= 16 * MB) or h[28] != 1 or h[29] != 2 or not (1 <= nobj <= 1000):
        return None
    method = "asf: header objects (file properties size) + data object + index objects"
    hdr = r.read(off, hsize)
    p, fsize, flags, pmin, pmax, npk, video, audio = 30, 0, 0, 0, 0, 0, False, False
    for _ in range(nobj):
        if p + 24 > len(hdr):
            break
        g, sz = hdr[p:p + 16], _u64(hdr, p + 16)
        if sz < 24 or p + sz > len(hdr):
            break
        if g == _ASF_FILEPROP and sz >= 104:
            fsize, npk = _u64(hdr, p + 40), _u64(hdr, p + 56)
            flags, pmin, pmax = _u32(hdr, p + 88), _u32(hdr, p + 92), _u32(hdr, p + 96)
        elif g == _ASF_STREAMPROP and sz >= 40:
            video |= hdr[p + 24:p + 40] == _ASF_VIDEO
            audio |= hdr[p + 24:p + 40] == _ASF_AUDIO
        p += sz
    kind = "wmv" if video or not audio else "wma"
    notes = [("video" if video else "audio" if audio else "no stream properties")]
    pos = off + hsize
    d = r.read(pos, 50)
    v = "valid"
    if len(d) < 50 or d[:16] != _ASF_DATA:
        return _r(kind, min(pos, limit) - off, "partial", method, "header without a data object")
    dsz = _u64(d, 16)
    if dsz < 50:
        return _r(kind, pos - off, "partial", method, "invalid data object size")
    if pmin and pmin == pmax and npk and (dsz - 50) != npk * pmin:
        notes.append(f"data object size does not match {npk} packets of {pmin} bytes")
        v = "partial"
    pos += dsz
    nidx = 0
    while pos + 24 <= limit:
        o = r.read(pos, 24)
        if o[:16] not in _ASF_INDEXES:
            break
        isz = _u64(o, 16)
        if isz < 24 or pos + isz > limit:
            break
        pos += isz
        nidx += 1
    notes.append(f"{npk} data packets, {nidx} index object(s)")
    broadcast = flags & 1
    if fsize and not broadcast:
        if off + fsize > limit:
            return _r(kind, limit - off, "partial", method,
                      "; ".join(notes + [f"file size {fsize} reaches beyond the unallocated range"]))
        if fsize != pos - off:
            v = "partial"
            notes.append(f"file properties declare {fsize} bytes, objects end at +{pos - off}")
            pos = off + max(fsize, pos - off) if pos <= limit else limit
    else:
        notes.append("broadcast / no file size: end = last top-level object")
    if pos > limit:
        pos, v = limit, "partial"
        notes.append("data object cut by the end of the unallocated range")
    return _r(kind, pos - off, v, method, "; ".join(notes))


# ============================================================================ FLV
_FLV_FILESIZE = re.compile(rb"filesize\x00(.{8})", re.S)


def carve_flv(r, off, limit, opts):
    h = r.read(off, 13)
    if len(h) < 13 or h[:4] != b"FLV\x01" or h[4] & 0xFA or _u32(h, 5, ">") < 9 or _u32(h, 5, ">") > 1024:
        return None
    hs = _u32(h, 5, ">")
    if _u32(r.read(off + hs, 4), 0, ">") != 0:
        return None
    method = "flv: header + tag chain (PreviousTagSize check) + onMetaData filesize"
    pos, n, declared, trunc = off + hs + 4, 0, None, False
    while pos + 15 <= limit:
        t = r.read(pos, 11)
        typ, dsz = t[0] & 0x1F, int.from_bytes(t[1:4], "big")
        if typ not in (8, 9, 18) or t[0] & 0xC0 or t[8:11] != b"\x00\x00\x00":
            break
        if pos + 11 + dsz + 4 > limit:
            trunc = True
            break
        if _u32(r.read(pos + 11 + dsz, 4), 0, ">") != 11 + dsz:
            break
        if typ == 18 and declared is None and dsz < 64 * KB:
            m = _FLV_FILESIZE.search(r.read(pos + 11, dsz))
            if m:
                fs = struct.unpack(">d", m.group(1))[0]
                declared = int(fs) if 0 < fs < 1 << 50 else None
        n += 1
        pos += 11 + dsz + 4
    if n == 0:
        return None
    notes = [f"{n} tags"]
    v = "valid"
    if trunc:
        v = "partial"
        notes.append("last tag cut by the end of the unallocated range")
        pos = limit
    elif declared:
        if declared == pos - off:
            notes.append("matches the onMetaData file size")
        elif declared > pos - off:
            v = "partial"
            notes.append(f"onMetaData declares {declared} bytes; tag chain ends at +{pos - off} (truncated or "
                         "overwritten)")
        else:
            notes.append(f"onMetaData declares {declared} bytes (tag chain is longer)")
    else:
        notes.append("no declared file size: end = last tag of an unbroken chain")
    return _r("flv", pos - off, v, method, "; ".join(notes))


# ============================================================================ MPEG program stream / transport stream
def _ps_walk(b: bytes, p: int, stop: int) -> int:
    """Walk packs / PES packets in b from p while < stop; returns the position reached."""
    while p + 6 <= len(b) and p < stop:
        if b[p:p + 3] != b"\x00\x00\x01":
            return -1
        c = b[p + 3]
        if c == 0xBA:
            if p + 14 <= len(b) and (b[p + 4] & 0xC0) == 0x40:
                p += 14 + (b[p + 13] & 7)
            elif (b[p + 4] & 0xF0) == 0x20:
                p += 12
            else:
                return -1
        elif c >= 0xBB:
            p += 6 + _u16(b, p + 4, ">")
        else:
            return -1
    return p


def _ps_mid_stream(r, off) -> bool:
    """True when a pack shortly before off chains exactly to off (off is a pack inside a longer stream)."""
    lo = max(0, off - 8192)
    b = r.read(lo, off - lo + 16)
    i = b.rfind(b"\x00\x00\x01\xba", 0, off - lo)
    while i >= 0:
        if _ps_walk(b, i, off - lo) == off - lo:
            return True
        i = b.rfind(b"\x00\x00\x01\xba", 0, i)
    return False


def carve_mpeg_ps(r, off, limit, opts):
    h = r.read(off, 16)
    if len(h) < 14 or h[:4] != b"\x00\x00\x01\xba" or not ((h[4] & 0xC4) == 0x44 or (h[4] & 0xF1) == 0x21):
        return None
    method = "mpeg-ps: pack / PES packet chain to the program end code"
    if _ps_mid_stream(r, off):
        return None
    pos, packs, pes, endcode, trunc = off, 0, 0, False, False
    streams = set()
    buf, bstart, chunk = b"", off, 4096
    while pos + 4 <= limit:
        if pos + 16 > bstart + len(buf):
            buf, bstart = r.read(pos, min(chunk, limit - pos)), pos
            chunk = min(chunk * 4, 1 << 20)
            if len(buf) < 4:
                break
        i = pos - bstart
        b = buf[i:i + 16]
        if b[:3] != b"\x00\x00\x01":
            break
        c = b[3]
        if c == 0xBA:
            if len(b) >= 14 and (b[4] & 0xC0) == 0x40:
                pos += 14 + (b[13] & 7)
            elif len(b) >= 12 and (b[4] & 0xF0) == 0x20:
                pos += 12
            else:
                break
            packs += 1
        elif c == 0xB9:
            pos += 4
            endcode = True
            break
        elif c >= 0xBB and len(b) >= 6:
            pos += 6 + _u16(b, 4, ">")
            pes += 1
            if 0xC0 <= c <= 0xEF or c == 0xBD:
                streams.add(c)
        else:
            break
    if pos > limit:
        pos, trunc = limit, True
    if packs < 8 and not endcode:
        return None
    if not streams:
        return _r("mpg", pos - off, "invalid", method, f"{packs} packs without audio/video packets")
    vid = sum(1 for s in streams if 0xE0 <= s <= 0xEF)
    notes = [f"{packs} packs, {pes} PES packets, {vid} video / {len(streams) - vid} audio stream(s)"]
    v = "valid"
    if trunc or pos >= limit:
        v = "partial"
        notes.append("pack chain reaches the end of the unallocated range")
    elif endcode:
        notes.append("program end code")
    else:
        notes.append("no program end code: end = last packet of an unbroken chain")
    return _r("mpg", pos - off, v, method, "; ".join(notes))


def carve_mpeg_ts(r, off, limit, opts):
    for sync, psize in ((0, 188), (4, 192)):
        head = r.read(off, psize * 4)
        if len(head) < psize * 4 or head[sync::psize][:4] != b"\x47\x47\x47\x47":
            continue
        if off >= psize and r.read(off - psize + sync, 1) == b"\x47":
            return None                                   # the previous packet is in sync: inside a stream
        pos, n, trunc = off, 0, False
        while pos + psize <= limit:
            blk = r.read(pos, min(psize * 8192, (limit - pos) // psize * psize))
            k = len(blk) // psize
            if k == 0:
                break
            s = blk[sync:k * psize:psize]
            good = len(s) - len(s.lstrip(b"\x47"))
            n += good
            pos += good * psize
            if good < k:
                break
        else:
            trunc = pos + psize > limit and n > 0
        if n < TS_MIN_PACKETS:
            return None
        pids = set()
        first = r.read(off, min(n, 4000) * psize)
        for i in range(0, len(first), psize):
            pids.add(((first[i + sync + 1] & 0x1F) << 8) | first[i + sync + 2])
        kind = "ts" if psize == 188 else "m2ts"
        method = f"mpeg-ts: {psize}-byte packet sync chain (0x47)"
        notes = [f"{n} packets, {len(pids)} PIDs"]
        v = "valid"
        if 0 not in pids:
            v = "partial"
            notes.append("no PAT (PID 0) in the first packets")
        if trunc or pos >= limit:
            v = "partial"
            notes.append("packet chain reaches the end of the unallocated range")
        else:
            notes.append("no end marker in the format: end = last packet in sync")
        return _r(kind, pos - off, v, method, "; ".join(notes))
    return None


# ============================================================================ MP3 / AAC (ADTS)
_MP3_BR = {1: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
           2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
_MP3_SR = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
_ADTS_SR = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)


def _mp3_frame(h: bytes):
    """(frame length, stream key) of an MPEG-1/2/2.5 Layer III frame header, or None."""
    if len(h) < 4 or h[0] != 0xFF or (h[1] & 0xE0) != 0xE0:
        return None
    ver, layer = (h[1] >> 3) & 3, (h[1] >> 1) & 3
    bri, sri = h[2] >> 4, (h[2] >> 2) & 3
    if ver == 1 or layer != 1 or bri in (0, 15) or sri == 3 or (h[3] & 3) == 2:
        return None
    br = _MP3_BR[1 if ver == 3 else 2][bri] * 1000
    sr = _MP3_SR[ver][sri]
    return (144 if ver == 3 else 72) * br // sr + ((h[2] >> 1) & 1), (ver, sri)


def _adts_frame(h: bytes):
    if len(h) < 7 or h[0] != 0xFF or (h[1] & 0xF6) != 0xF0:
        return None
    sfi = (h[2] >> 2) & 0xF
    if sfi > 12:
        return None
    flen = ((h[3] & 3) << 11) | (h[4] << 3) | (h[5] >> 5)
    if flen < (7 if h[1] & 1 else 9):
        return None
    return flen, (h[1] & 0xF8, h[2] & 0xFC, ((h[2] & 1) << 2) | (h[3] >> 6))


def _frame_chain(r, pos, limit, parse, maxn=None):
    """Walk consecutive frames: (end, count, key, cut_by_limit). Reads grow from 4 KiB (most hits of a weak frame
    sync are rejected after one or two frames) to 1 MiB."""
    n, key, cut = 0, None, False
    buf, bstart, chunk = b"", pos, 4096
    while pos + 4 <= limit and (maxn is None or n < maxn):
        if pos + 16 > bstart + len(buf):
            buf, bstart = r.read(pos, min(chunk, limit - pos)), pos
            chunk = min(chunk * 4, 1 << 20)
            if len(buf) < 4:
                break
        i = pos - bstart
        f = parse(buf[i:i + 16])
        if not f or (key is not None and f[1] != key):
            break
        if pos + f[0] > limit:
            cut = True
            break
        key = f[1]
        n += 1
        pos += f[0]
    return pos, n, key, cut


def _mid_stream(r, off, parse, maxlen) -> bool:
    """True when a frame of the same stream ends exactly at off (off is inside a stream, not a file start)."""
    lo = max(0, off - maxlen)
    b = r.read(lo, off - lo + 16)
    k = parse(b[off - lo:off - lo + 16])
    if not k:
        return False
    for i in range(off - lo - 1, -1, -1):
        if b[i] == 0xFF:
            f = parse(b[i:i + 16])
            if f and f[1] == k[1] and lo + i + f[0] == off:
                return True
    return False


def _xing_frames(r, pos):
    h = r.read(pos, 200)
    f = _mp3_frame(h)
    if not f:
        return None
    ver, mono = (h[1] >> 3) & 3, (h[3] >> 6) == 3
    side = (17 if mono else 32) if ver == 3 else (9 if mono else 17)
    x = 4 + side
    if h[x:x + 4] in (b"Xing", b"Info") and len(h) >= x + 12 and _u32(h, x + 4, ">") & 1:
        return _u32(h, x + 8, ">")
    if h[36:40] == b"VBRI" and len(h) >= 36 + 18:
        return _u32(h, 36 + 14, ">")
    return None


def _mp3_trailer(r, pos, limit) -> tuple[int, list]:
    notes = []
    t = r.read(pos, 32)
    if t[:8] == b"APETAGEX" and len(t) == 32:
        sz = _u32(t, 12)
        if _u32(t, 20) & (1 << 29) and pos + 32 + sz <= limit:
            pos += 32 + sz
            notes.append("APEv2 tag")
            t = r.read(pos, 3)
    if t[:3] == b"TAG" and pos + 128 <= limit:
        pos += 128
        notes.append("ID3v1 tag")
    return pos, notes


def carve_mp3(r, off, limit, opts):
    h = r.read(off, 10)
    if len(h) < 4:
        return None
    method = "mpeg audio: ID3v2 size + Layer III frame chain (+ Xing/VBRI count, ID3v1/APE trailer)"
    notes = []
    if h[:3] == b"ID3":
        if len(h) < 10 or not (2 <= h[3] <= 4) or h[4] == 0xFF or any(x & 0x80 for x in h[6:10]):
            return None
        tsz = (h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]
        start = off + 10 + tsz + (10 if h[3] == 4 and h[5] & 0x10 else 0)
        if start > limit:
            return None
        pad = r.read(start, 64 * KB)                     # zero padding after the declared tag size
        start += len(pad) - len(pad.lstrip(b"\x00"))
        notes.append(f"ID3v2.{h[3]} tag {tsz} bytes")
        need = 4
        if r.read(start, 4) == b"fLaC" and _on(opts, "flac"):           # ID3v2 written before a FLAC stream
            res = carve_flac(r, start, limit, opts)
            if res:
                res["length"] += start - off
                res["detail"] = f"ID3v2 tag before fLaC; {res['detail']}"
            return res
        if not _mp3_frame(r.read(start, 4)):
            if _on(opts, "aac") and _adts_frame(r.read(start, 16)):
                return _carve_adts_from(r, off, start, limit, opts, notes)
            return _r("mp3", min(start, limit) - off, "invalid", method, "ID3 tag not followed by MPEG audio frames")
    else:
        if not _mp3_frame(h):
            return None
        start, need = off, MIN_SYNC_FRAMES
    end, n, key, cut = _frame_chain(r, start, limit, _mp3_frame)
    if n < need:
        return None if start == off else _r("mp3", end - off, "invalid", method, f"only {n} frames after the tag")
    if start == off and _mid_stream(r, off, _mp3_frame, 1441 + 16):
        return None                                       # a frame boundary inside a longer stream
    v = "valid"
    xing = _xing_frames(r, start)
    notes.append(f"{n} frames, {_MP3_SR[key[0]][key[1]]} Hz")
    if cut:
        v = "partial"
        notes.append("frame chain cut by the end of the unallocated range")
        end = limit
    elif xing is not None:
        if n < xing:
            v = "partial"
            notes.append(f"Xing/VBRI header declares {xing} frames, {n} found (truncated or overwritten)")
        else:
            notes.append("frame count matches the Xing/VBRI header")
    end2, tn = _mp3_trailer(r, end, limit)
    notes += tn
    if not cut and xing is None and not tn:
        notes.append("no length field in the format: end = end of the unbroken frame chain")
    return _r("mp3", end2 - off, v, method, "; ".join(notes))


def _carve_adts_from(r, off, start, limit, opts, notes):
    method = "aac adts: frame chain (frame_length fields)"
    end, n, key, cut = _frame_chain(r, start, limit, _adts_frame)
    need = MIN_SYNC_FRAMES if start == off else 4
    if n < need:
        return None
    if start == off and _mid_stream(r, off, _adts_frame, 8192 + 16):
        return None
    notes = notes + [f"{n} ADTS frames, {_ADTS_SR[key[1] >> 2 & 0xF]} Hz"]
    v = "valid"
    if cut:
        v, end = "partial", limit
        notes.append("frame chain cut by the end of the unallocated range")
    else:
        end, tn = _mp3_trailer(r, end, limit)
        notes += tn or ["no length field in the format: end = end of the unbroken frame chain"]
    return _r("aac", end - off, v, method, "; ".join(notes))


def carve_adts(r, off, limit, opts):
    if not _adts_frame(r.read(off, 16)):
        return None
    return _carve_adts_from(r, off, off, limit, opts, [])


# ============================================================================ AMR / AMR-WB
_AMR_NB = (13, 14, 16, 18, 20, 21, 27, 32, 6) + (0,) * 6 + (1,)
_AMR_WB = (18, 24, 33, 37, 41, 47, 51, 59, 61, 6) + (0,) * 4 + (1, 1)


def carve_amr(r, off, limit, opts):
    h = r.read(off, 9)
    if h[:9] == b"#!AMR-WB\n":
        sizes, kind, pos = _AMR_WB, "awb", off + 9
        speech = range(0, 9)
    elif h[:6] == b"#!AMR\n":
        sizes, kind, pos = _AMR_NB, "amr", off + 6
        speech = range(0, 8)
    else:
        return None
    method = "amr: '#!AMR' header + frame table walk (frame type / quality bits)"
    n, modes, cut = 0, set(), False
    buf, bstart, chunk = b"", pos, 4096
    while pos < limit:
        if pos + 1 > bstart + len(buf):
            buf, bstart = r.read(pos, min(chunk, limit - pos)), pos
            chunk = min(chunk * 4, 1 << 20)
            if not buf:
                break
        b = buf[pos - bstart]
        ft = (b >> 3) & 15
        if b & 0x83 or not b & 4 or not sizes[ft]:
            break                                          # padding bits set, bad-quality flag (zeros) or bad type
        if ft in speech:
            if n >= 50 and ft not in modes:
                break                                      # a new codec mode after the start: foreign data
            if n < 50:
                modes.add(ft)
        if pos + sizes[ft] > limit:
            cut = True
            break
        pos += sizes[ft]
        n += 1
    if n < 2:
        return _r(kind, pos - off, "invalid", method, "no frames after the header") if n else None
    rate = 50
    notes = [f"{n} frames, {n / rate:.1f} s"]
    v = "valid"
    if cut:
        v, pos = "partial", limit
        notes.append("frame chain cut by the end of the unallocated range")
    else:
        notes.append("no length field in the format: end = end of the unbroken frame chain")
    return _r(kind, pos - off, v, method, "; ".join(notes))


# ============================================================================ Ogg (Opus / Vorbis / FLAC / Theora / Speex)
_REV8 = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


def ogg_crc(page: bytes) -> int:
    """Ogg page CRC (poly 0x04C11DB7, init 0, not reflected) over the page with the CRC field zeroed - computed with
    zlib's reflected CRC-32 on bit-reversed bytes."""
    c = zlib.crc32(page.translate(_REV8), 0xFFFFFFFF) ^ 0xFFFFFFFF
    return int(f"{c:032b}"[::-1], 2)


def _ogg_codec(pkt: bytes):
    if pkt.startswith(b"OpusHead"):
        return "opus", "Opus"
    if pkt.startswith(b"\x01vorbis"):
        return "ogg", "Vorbis"
    if pkt.startswith(b"\x7fFLAC"):
        return "oga", "FLAC"
    if pkt.startswith(b"Speex   "):
        return "spx", "Speex"
    if pkt.startswith(b"\x80theora"):
        return "ogv", "Theora"
    return None, None


def carve_ogg(r, off, limit, opts):
    h = r.read(off, 27 + 255)
    if len(h) < 28 or h[:6] != b"OggS\x00\x02" or h[26] == 0:
        return None
    method = "ogg: page chain (CRC-32 of every page, sequence numbers) to the end-of-stream page"
    pos, n, streams, eos, kind, codec = off, 0, {}, set(), None, None
    bos_phase, broken, cut, gran = True, None, False, {}
    first_serial = None
    while pos + 27 <= limit:
        ph = r.read(pos, 27 + 255)
        if ph[:5] != b"OggS\x00" or len(ph) < 27:
            broken = "no page header"
            break
        htype, serial, seq = ph[5], _u32(ph, 14), _u32(ph, 18)
        nseg = ph[26]
        if len(ph) < 27 + nseg:
            cut = True
            break
        plen = 27 + nseg + sum(ph[27:27 + nseg])
        if pos + plen > limit:
            cut = True
            break
        page = r.read(pos, plen)
        if ogg_crc(page[:22] + b"\x00\x00\x00\x00" + page[26:]) != _u32(page, 22):
            broken = "CRC mismatch"
            break
        if htype & 2:
            if not bos_phase or serial in streams:
                broken = "next file starts"
                break
            streams[serial] = 0
            if first_serial is None:
                first_serial = serial
                kind, codec = _ogg_codec(page[27 + nseg:27 + nseg + 16])
                if kind is None:
                    return None
        else:
            bos_phase = False
            if serial not in streams:
                broken = "page of another stream"
                break
        if seq != streams[serial]:
            broken = f"page sequence gap in stream {serial:#x} (missing pages)"
            break
        streams[serial] = seq + 1
        g = struct.unpack_from("<q", page, 6)[0]
        if g >= 0:
            gran[serial] = g
        n += 1
        pos += plen
        if htype & 4:
            eos.add(serial)
            if eos >= set(streams):
                break
    if n == 0:
        return None
    notes = [f"{codec}, {len(streams)} logical stream(s), {n} pages"]
    g = gran.get(first_serial)
    if g and kind == "opus":
        notes.append(f"{g / 48000:.1f} s")
    v = "valid"
    if eos >= set(streams):
        notes.append("all streams end with an end-of-stream page")
    else:
        v = "partial"
        if cut:
            pos = limit
            notes.append("page cut by the end of the unallocated range")
        else:
            notes.append(f"no end-of-stream page: chain stops at +{pos - off} ({broken}; truncated, overwritten "
                         "or fragmented)")
    return _r(kind, pos - off, v, method, "; ".join(notes))


# ============================================================================ FLAC
def _crc_table(poly, width):
    top, mask = 1 << (width - 1), (1 << width) - 1
    t = []
    for i in range(256):
        c = i << (width - 8)
        for _ in range(8):
            c = ((c << 1) ^ poly) if c & top else (c << 1)
        t.append(c & mask)
    return t


_CRC8 = _crc_table(0x07, 8)
_CRC16 = _crc_table(0x8005, 16)
_FLAC_SYNC = re.compile(rb"\xff[\xf8\xf9]")
_FLAC_BS = (0, 192, 576, 1152, 2304, 4608, -8, -16, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768)


def _flac_header(b: bytes, strat: int | None = None):
    """(number, block size or None, header length) of a FLAC frame header with a correct CRC-8, or None."""
    if len(b) < 6 or b[0] != 0xFF or (b[1] & 0xFE) != 0xF8:
        return None
    if strat is not None and (b[1] & 1) != strat:
        return None
    bsc, src, ch, ss = b[2] >> 4, b[2] & 15, b[3] >> 4, (b[3] >> 1) & 7
    if bsc == 0 or src == 15 or ch > 10 or ss == 3 or b[3] & 1:
        return None
    x = b[4]
    if x < 0x80:
        num, k = x, 1
    elif 0xC0 <= x < 0xFE:
        k = 8 - (x ^ 0xFF).bit_length()
        num = x & (0x7F >> k)
        if len(b) < 4 + k:
            return None
        for i in range(1, k):
            if (b[4 + i] & 0xC0) != 0x80:
                return None
            num = (num << 6) | (b[4 + i] & 0x3F)
    else:
        return None
    p = 4 + k
    bs = _FLAC_BS[bsc]
    if bs == -8:
        bs, p = (b[p] + 1 if p < len(b) else None), p + 1
    elif bs == -16:
        bs, p = (int.from_bytes(b[p:p + 2], "big") + 1 if p + 2 <= len(b) else None), p + 2
    if src == 12:
        p += 1
    elif src in (13, 14):
        p += 2
    if p >= len(b):
        return None
    c = 0
    for x in b[:p]:
        c = _CRC8[c ^ x]
    if c != b[p]:
        return None
    return num, bs, p + 1


def _flac_last_end(r, cur, hdr, limit, span, bytes_per_sample, bs):
    """End of the last frame: positions where the running CRC-16 over the frame is 0 (its CRC is appended
    big-endian). A run of such positions (zero bytes after the frame keep the CRC at 0) counts once, by its start;
    of several candidates the one nearest the size expected from the earlier frames is taken (best effort)."""
    fr = r.read(cur, min(span, limit - cur))
    c, cands, prev = 0, [], False
    for i, x in enumerate(fr):
        c = ((c << 8) & 0xFFFF) ^ _CRC16[(c >> 8) ^ x]
        z = c == 0 and i + 1 > hdr[2] + 2
        if z and not prev:
            cands.append(i + 1)
        prev = z
    if not cands:
        return None
    if bytes_per_sample is None or len(cands) == 1:
        return cur + cands[0]
    want = bytes_per_sample * bs
    return cur + min(cands, key=lambda k: abs(k - want))


def carve_flac(r, off, limit, opts):
    h = r.read(off, 42)
    if len(h) < 42 or h[:4] != b"fLaC" or (h[4] & 0x7F) != 0 or int.from_bytes(h[5:8], "big") != 34:
        return None
    si = h[8:42]
    minbs, maxbs = _u16(si, 0, ">"), _u16(si, 2, ">")
    maxfs = int.from_bytes(si[7:10], "big")
    rate = int.from_bytes(si[10:13], "big") >> 4
    total = int.from_bytes(si[13:18], "big") & ((1 << 36) - 1)
    ch, bps = ((si[12] >> 1) & 7) + 1, (((si[12] & 1) << 4) | (si[13] >> 4)) + 1
    minfs = int.from_bytes(si[4:7], "big")
    if minbs < 16 or maxbs < minbs or not 1 <= rate <= 655350 or bps < 4 or (minfs and maxfs and minfs > maxfs):
        return None
    method = "flac: metadata blocks + frame chain (header CRC-8, frame numbers) + last frame CRC-16"
    pos, last = off + 4, False
    nblocks = 0
    while not last and pos + 4 <= limit and nblocks < 1024:
        bh = r.read(pos, 4)
        last, bt, bl = bool(bh[0] & 0x80), bh[0] & 0x7F, int.from_bytes(bh[1:4], "big")
        if bt > 6 or (nblocks and bt == 0):
            return _r("flac", pos - off, "invalid", method, "invalid metadata block")
        pos += 4 + bl
        nblocks += 1
    if pos > limit:
        return _r("flac", limit - off, "partial", method, "metadata blocks cut by the end of the unallocated range")
    first = _flac_header(r.read(pos, 32))
    if not first:
        return _r("flac", pos - off, "invalid", method, f"{nblocks} metadata blocks, no audio frame after them")
    strat = r.read(pos, 2)[1] & 1
    expect, nframes, samples = first[0], 0, 0
    span = (maxfs or 1 * MB) + 64
    cur = pos
    end = None
    while True:
        hdr = _flac_header(r.read(cur, 32), strat)
        if not hdr or hdr[0] != expect:
            break
        nframes += 1
        bs = hdr[1] or maxbs
        samples += bs
        expect += bs if strat else 1
        win = r.read(cur + hdr[2], min(span, max(0, limit - cur - hdr[2])))
        nxt = None
        for m in _FLAC_SYNC.finditer(win):
            cand = _flac_header(win[m.start():m.start() + 32], strat)
            if cand and cand[0] == expect:
                nxt = cur + hdr[2] + m.start()
                break
        if nxt is None:
            end = _flac_last_end(r, cur, hdr, limit, span, (cur - pos) / (samples - bs) if samples > bs else None, bs)
            break
        cur = nxt
    notes = [f"{nblocks} metadata blocks, {nframes} frames, {rate} Hz, {ch} ch, {bps} bit"]
    v = "valid"
    if end is None:
        v = "partial"
        end = max(cur, min(limit, cur + span))
        notes.append(f"frame chain breaks at +{cur - off} (truncated or overwritten)")
    elif total:
        if samples < total:
            v = "partial"
            notes.append(f"STREAMINFO declares {total} samples, frames hold {samples} (truncated)")
        else:
            notes.append(f"{total / rate:.1f} s; sample count matches STREAMINFO")
    else:
        notes.append("STREAMINFO without a sample count: end = last frame (CRC-16 checked)")
    return _r("flac", min(end, limit) - off, v, method, "; ".join(notes))


# ============================================================================ BMP
def carve_bmp(r, off, limit, opts):
    h = r.read(off, 54)
    if len(h) < 26 or h[:2] != b"BM" or h[6:10] != b"\x00\x00\x00\x00":
        return None
    size, pixoff, dib = _u32(h, 2), _u32(h, 10), _u32(h, 14)
    if dib not in (12, 40, 52, 56, 64, 108, 124):
        return None
    if dib == 12:
        w, hh, planes, bpp = struct.unpack_from("<HHHH", h, 18)
        comp, isz = 0, 0
    else:
        if len(h) < 54:
            return None
        w, hh, planes, bpp, comp, isz = struct.unpack_from("<iiHHII", h, 18)
    hh = abs(hh)
    if not (0 < w <= 65535 and 0 < hh <= 65535 and planes == 1 and bpp in (1, 2, 4, 8, 16, 24, 32, 64)
            and comp in (0, 1, 2, 3, 4, 5, 6, 11, 12, 13)):
        return None
    if pixoff < 14 + dib or (size and pixoff > size) or pixoff > 64 * MB:
        return None
    method = "bmp: file-size field + DIB header + pixel data size"
    notes = [f"{w}x{hh}, {bpp} bpp, DIB header {dib}"]
    if comp in (0, 3, 6):
        need = pixoff + ((w * bpp + 31) // 32) * 4 * hh
    else:
        need = pixoff + isz if isz else 0
    if dib == 124:                                      # BITMAPV5: an embedded ICC profile may follow the pixels
        v5 = r.read(off + 14 + 112, 8)
        if len(v5) == 8 and _u32(v5, 0) and _u32(v5, 4):
            need = max(need, 14 + _u32(v5, 0) + _u32(v5, 4))
    if size >= need and size >= 26:
        length = size
    elif need:
        length = need
        notes.append(f"file-size field {size} smaller than the image data: computed size used")
    else:
        return None
    v = "valid"
    if off + length > limit:
        length, v = limit - off, "partial"
        notes.append("cut by the end of the unallocated range")
    pv, pd = _pil(r, off, length, opts, "bmp")
    notes.append(pd)
    if pv == "invalid":
        return _r("bmp", length, "invalid", method, "; ".join(notes))
    if pv != "valid":
        v = "partial"
    return _r("bmp", length, v, method, "; ".join(notes))


# ============================================================================ TIFF + TIFF-based camera RAW
_TIFF_SZ = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
_TIFF_PTR = {34665: "Exif", 34853: "GPS", 40965: "Interop", 330: "SubIFD"}
_TIFF_METHOD = "tiff: IFD chain + Exif/GPS/SubIFDs + strip/tile/JPEG ranges -> furthest referenced byte"


def _tiff_vals(r, off, e, typ, cnt, raw4):
    sz = _TIFF_SZ.get(typ, 0) * cnt
    data = raw4[:sz] if sz <= 4 else r.read(off + _u32(raw4, 0, e), min(sz, 4 * MB))
    if typ == 3:
        return list(struct.unpack_from(f"{e}{len(data) // 2}H", data))
    if typ in (4, 13, 9):
        return list(struct.unpack_from(f"{e}{len(data) // 4}I", data))
    return []


def carve_tiff(r, off, limit, opts):
    h = r.read(off, 16)
    if len(h) < 16:
        return None
    if h[:4] == b"II*\x00":
        e = "<"
    elif h[:4] == b"MM\x00*":
        e = ">"
    else:
        return None
    ifd0 = _u32(h, 4, e)
    if ifd0 < 8 or ifd0 > min(limit - off, 256 * MB):
        return None
    cr2 = h[8:10] == b"CR" and h[10] == 2
    queue = [(ifd0, "IFD0")]
    if cr2:
        queue.append((_u32(h, 12, e), "CR2 raw IFD"))
    seen, max_end, out_of_range, nifd = set(), 8, 0, 0
    make = b""
    dng = False
    ranges = []
    while queue and nifd < 64:
        io_, label = queue.pop(0)
        if io_ in seen or io_ < 8 or off + io_ + 2 > limit:
            if io_ not in seen and io_ >= 8:
                out_of_range += 1
            continue
        seen.add(io_)
        n = _u16(r.read(off + io_, 2), 0, e)
        if n == 0 or n > 4096:
            if nifd == 0:
                return None
            out_of_range += 1
            continue
        blk = r.read(off + io_ + 2, n * 12 + 4)
        if len(blk) < n * 12 + 4:
            out_of_range += 1
            break
        nifd += 1
        max_end = max(max_end, io_ + 2 + n * 12 + 4)
        tags = {}
        prev, unordered, bad = -1, 0, 0
        for i in range(n):
            tag, typ, cnt = struct.unpack_from(f"{e}HHI", blk, i * 12)
            raw4 = blk[i * 12 + 8:i * 12 + 12]
            unordered += tag <= prev
            prev = tag
            sz = _TIFF_SZ.get(typ)
            if sz is None:
                bad += 1
                continue
            nb = sz * cnt
            if nb > 4:
                vo = _u32(raw4, 0, e)
                if vo + nb > limit - off:
                    out_of_range += 1
                else:
                    max_end = max(max_end, vo + nb)
            if tag in (273, 279, 324, 325, 513, 514, 330, 34665, 34853, 40965):
                tags[tag] = _tiff_vals(r, off, e, typ, min(cnt, 1 << 20), raw4)
            elif tag == 271 and nifd == 1:
                make = (raw4 if nb <= 4 else r.read(off + _u32(raw4, 0, e), min(nb, 64))).split(b"\x00")[0]
            elif tag == 50706:
                dng = True
        if nifd == 1 and (bad > n // 4 or unordered > n // 4 or n < 3):
            return None                                   # not a real IFD
        for a, b in ((273, 279), (324, 325)):
            for o, c in zip(tags.get(a, ()), tags.get(b, ())):
                ranges.append((o, c))
        if tags.get(513) and tags.get(514):
            ranges.append((tags[513][0], tags[514][0]))
        for t, lab in _TIFF_PTR.items():
            for p in tags.get(t, ()):
                queue.append((p, lab))
        nxt = _u32(blk, n * 12, e)
        if nxt:
            queue.append((nxt, f"IFD{nifd}"))
    for o, c in ranges:
        if o + c > limit - off:
            out_of_range += 1
        else:
            max_end = max(max_end, o + c)
    if cr2:
        kind = "cr2"
    elif dng:
        kind = "dng"
    elif make.upper().startswith(b"NIKON"):
        kind = "nef"
    elif make.upper().startswith(b"SONY"):
        kind = "arw"
    else:
        kind = "tiff"
    if not _on(opts, "tiff" if kind == "tiff" else "raw"):
        return None
    length = max_end
    notes = [f"{nifd} IFDs, {len(ranges)} strips/tiles/previews"]
    if make:
        notes.append(f"Make {make.decode('latin-1', 'replace').strip()}")
    v = "valid"
    if out_of_range:
        v = "partial"
        length = max(length, limit - off)
        notes.append(f"{out_of_range} referenced range(s) beyond the unallocated range (truncated)")
    if not ranges:
        v = "partial" if v == "valid" else v
        notes.append("no image data ranges")
    if kind == "tiff" and v == "valid":
        pv, pd = _pil(r, off, length, opts, "tiff")
        notes.append(pd)
        if pv != "valid":
            v = "partial"
    elif kind != "tiff":
        notes.append("camera raw: structure checked (raw data not decoded); maker-note internal offsets not followed")
    return _r(kind, length, v, _TIFF_METHOD, "; ".join(notes))


# ============================================================================ ICO / CUR
def carve_ico(r, off, limit, opts):
    h = r.read(off, 6)
    if len(h) < 6 or h[:2] != b"\x00\x00" or h[2:4] not in (b"\x01\x00", b"\x02\x00"):
        return None
    n = _u16(h, 4)
    if not 1 <= n <= 255:
        return None
    cur = h[2] == 2
    d = r.read(off + 6, 16 * n)
    if len(d) < 16 * n:
        return None
    end = 6 + 16 * n
    for i in range(n):
        w, hh, colors, res, planes, bpp, sz, io_ = struct.unpack_from("<BBBBHHII", d, i * 16)
        if res not in (0, 255) or sz < 40 or io_ < 6 + 16 * n or sz > 16 * MB:
            return None
        if not cur and (planes > 1 or bpp not in (0, 1, 4, 8, 16, 24, 32)):
            return None
        img = r.read(off + io_, 8)
        if img[:8] != b"\x89PNG\r\n\x1a\n" and img[:4] not in (b"\x28\x00\x00\x00", b"\x0c\x00\x00\x00",
                                                            b"\x6c\x00\x00\x00", b"\x7c\x00\x00\x00"):
            return None
        end = max(end, io_ + sz)
    kind = "cur" if cur else "ico"
    method = "ico/cur: directory -> furthest image (offset + size) + decode"
    if off + end > limit:
        return _r(kind, limit - off, "partial", method, f"{n} images; cut by the end of the unallocated range")
    pv, pd = _pil(r, off, end, opts, "ico")
    return _r(kind, end, "valid" if pv == "valid" else ("partial" if pv == "partial" else "invalid"), method,
              f"{n} image(s); {pd}")


# ============================================================================ PSD / PSB
def carve_psd(r, off, limit, opts):
    h = r.read(off, 26)
    if len(h) < 26 or h[:4] != b"8BPS" or h[4:6] not in (b"\x00\x01", b"\x00\x02") or h[6:12] != bytes(6):
        return None
    psb = h[5] == 2
    ch, hh, w, depth, mode = struct.unpack_from(">HIIHH", h, 12)
    lim = 300000 if psb else 30000
    if not (1 <= ch <= 56 and 1 <= hh <= lim and 1 <= w <= lim and depth in (1, 8, 16, 32) and mode <= 9):
        return None
    kind = "psb" if psb else "psd"
    method = "psd: header + section lengths (colour data, resources, layers) + merged image data"
    pos = off + 26
    for i in range(3):
        b = r.read(pos, 8 if (psb and i == 2) else 4)
        ln = int.from_bytes(b, "big")
        pos += len(b) + ln
        if pos > limit:
            return _r(kind, limit - off, "partial", method, "sections cut by the end of the unallocated range")
    comp = _u16(r.read(pos, 2), 0, ">")
    pos += 2
    notes = [f"{w}x{hh}, {ch} channels, {depth} bit, mode {mode}"]
    rows = ch * hh
    if comp == 0:
        end = pos + rows * ((w * depth + 7) // 8)
    elif comp == 1:
        cs = 4 if psb else 2
        tbl = r.read(pos, rows * cs)
        if len(tbl) < rows * cs:
            return _r(kind, limit - off, "partial", method, "RLE byte counts cut")
        cnt = struct.unpack(f">{rows}{'I' if psb else 'H'}", tbl)
        end = pos + rows * cs + sum(cnt)
    else:
        end = _zero_sector(r, pos, limit, (opts or {}).get("alignment", 512) or 512)
        return _r(kind, end - off, "partial", method, "; ".join(notes + [
            "merged image ZIP-compressed: its length is not stored; carved to the first zero sector"]))
    if end > limit:
        return _r(kind, limit - off, "partial", method, "; ".join(notes + ["image data cut by the end of the range"]))
    pv, pd = _pil(r, off, end - off, opts, "psd")
    notes.append(pd)
    return _r(kind, end - off, "valid" if pv == "valid" else "partial", method, "; ".join(notes))


# ============================================================================ JPEG 2000 (JP2 boxes / raw codestream)
JP2_SIG = b"\x00\x00\x00\x0cjP  \r\n\x87\n"
_JP2_TOP = {b"ftyp", b"rreq", b"jp2h", b"jp2c", b"jp2i", b"xml ", b"uuid", b"uinf", b"res ", b"asoc", b"ftbl",
            b"dtbl", b"jpch", b"jplh", b"cgrp", b"free", b"jP  "}


def _j2k_end(r, pos, limit):
    """End of a JPEG 2000 codestream starting at pos (SOC): main header segments, tile-parts by Psot, EOC."""
    if r.read(pos, 4) != b"\xff\x4f\xff\x51":
        return None, "no SOC/SIZ"
    p = pos + 2
    while p + 2 <= limit:
        m = r.read(p, 12)
        if len(m) < 2 or m[0] != 0xFF:
            return None, f"no marker at +{p - pos}"
        if m[1] == 0xD9:
            return p + 2, None
        if m[1] == 0x90:
            psot = _u32(m, 6, ">")
            if psot == 0:
                q = r.find(b"\xff\xd9", p + 12, limit)
                return (q + 2, None) if q >= 0 else (None, "last tile-part without EOC")
            if psot < 14:
                return None, "invalid tile-part length"
            p += psot
            continue
        if 0x30 <= m[1] <= 0x3F:
            p += 2
            continue
        p += 2 + _u16(m, 2, ">")
    return None, "codestream cut by the end of the unallocated range"


def carve_jp2(r, off, limit, opts):
    if r.read(off, 12) != JP2_SIG:
        return None
    method = "jpeg2000: jp2 box chain + codestream tile-parts to EOC + decode"
    pos, types, cend, note = off, [], None, None
    while pos + 8 <= limit:
        bh = _box_head(r, pos)
        if not bh or bh[0] not in _JP2_TOP or (types and bh[0] == b"jP  "):
            break
        bt, bs, hl = bh
        if bt == b"jp2c":
            cend, note = _j2k_end(r, pos + hl, limit if bs == -1 else min(limit, pos + bs))
            if bs == -1:
                types.append(bt)
                pos = cend if cend else limit
                break
        if bs < hl or bs == -1:
            break
        if pos + bs > limit:
            types.append(bt)
            pos = limit
            note = note or "box cut by the end of the unallocated range"
            break
        types.append(bt)
        pos += bs
    if b"ftyp" not in types:
        return None
    if b"jp2c" not in types or cend is None:
        return _r("jp2", pos - off, "partial", method, note or "no codestream box")
    pv, pd = _pil(r, off, pos - off, opts, "jp2")
    return _r("jp2", pos - off, "valid" if pv == "valid" else "partial", method, f"{len(types)} boxes; {pd}")


def carve_j2k(r, off, limit, opts):
    siz = r.read(off, 16)
    if len(siz) < 16 or siz[:4] != b"\xff\x4f\xff\x51" or not 41 <= _u16(siz, 4, ">") <= 49155:
        return None
    end, note = _j2k_end(r, off, limit)
    method = "jpeg2000 codestream: main header + tile-parts (Psot) to EOC + decode"
    if end is None:
        return _r("j2k", min(limit, off + 4096) - off, "partial", method, note)
    pv, pd = _pil(r, off, end - off, opts, "j2k")
    return _r("j2k", end - off, "valid" if pv == "valid" else "partial", method, pd)


# ============================================================================ registry
SIGNATURES = [
    # ISO base media: magic at +4 (the box size comes first); one carver, classified by brand
    ("mp4", b"ftyp", carve_isobmff, 4), ("m4a", b"ftyp", carve_isobmff, 4), ("heic", b"ftyp", carve_isobmff, 4),
    ("raw", b"ftyp", carve_isobmff, 4),
    ("mp4", b"moov", carve_isobmff, 4), ("mp4", b"mdat", carve_isobmff, 4), ("mp4", b"wide", carve_isobmff, 4),
    ("mp4", b"free", carve_isobmff, 4), ("mp4", b"skip", carve_isobmff, 4), ("mp4", b"pnot", carve_isobmff, 4),
    ("wav", b"RIFF", carve_riff), ("avi", b"RIFF", carve_riff), ("webp", b"RIFF", carve_riff),
    ("wav", b"RF64", carve_riff),
    ("aiff", b"FORM", carve_aiff),
    ("mkv", b"\x1a\x45\xdf\xa3", carve_ebml),
    ("asf", ASF_HEADER, carve_asf),
    ("flv", b"FLV\x01", carve_flv),
    ("ogg", b"OggS\x00\x02", carve_ogg),
    ("flac", b"fLaC", carve_flac),
    ("amr", b"#!AMR", carve_amr),
    ("mp3", b"ID3", carve_mp3),
    ("mp3", b"\xff\xfb", carve_mp3), ("mp3", b"\xff\xfa", carve_mp3), ("mp3", b"\xff\xf3", carve_mp3),
    ("mp3", b"\xff\xf2", carve_mp3), ("mp3", b"\xff\xe3", carve_mp3), ("mp3", b"\xff\xe2", carve_mp3),
    ("aac", b"\xff\xf1", carve_adts), ("aac", b"\xff\xf9", carve_adts),
    ("bmp", b"BM", carve_bmp),
    ("tiff", b"II*\x00", carve_tiff), ("tiff", b"MM\x00*", carve_tiff),
    ("raw", b"II*\x00", carve_tiff), ("raw", b"MM\x00*", carve_tiff),
    ("ico", b"\x00\x00\x01\x00", carve_ico), ("ico", b"\x00\x00\x02\x00", carve_ico),
    ("psd", b"8BPS", carve_psd),
    ("jp2", JP2_SIG, carve_jp2), ("jp2", b"\xff\x4f\xff\x51", carve_j2k),
    ("mpeg_ps", b"\x00\x00\x01\xba", carve_mpeg_ps),
    ("mpeg_ts", b"\x47", carve_mpeg_ts), ("mpeg_ts", b"\x47", carve_mpeg_ts, 4),
]
ALL_TYPES = ("bmp", "tiff", "raw", "webp", "heic", "ico", "psd", "jp2",
             "mp4", "avi", "mkv", "flv", "asf", "mpeg_ps", "mpeg_ts",
             "wav", "mp3", "amr", "m4a", "aac", "ogg", "flac", "aiff")
#: MPEG-PS/TS are off by default (weak framing, large; enable for CCTV / camcorder / set-top-box media)
DEFAULT_TYPES = tuple(t for t in ALL_TYPES if t not in ("mpeg_ps", "mpeg_ts"))
