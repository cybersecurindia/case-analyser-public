"""Pictures (EXIF, GPS, thumbnails), audio/video header metadata, PE headers."""
from __future__ import annotations

import datetime as _dt
import io
import re
import struct
from typing import Optional

from ..core import timezones as tzs
from .textutil import iso, to_epoch

THUMB_PX = 256
MAC_EPOCH = 2082844800

_EXIF_NAMES = {0x010F: "Make", 0x0110: "Model", 0x0131: "Software", 0x0132: "DateTime", 0x013B: "Artist",
               0x010E: "ImageDescription", 0x8298: "Copyright", 0x9003: "DateTimeOriginal",
               0x9004: "DateTimeDigitized", 0x9010: "OffsetTime", 0x9011: "OffsetTimeOriginal",
               0x9012: "OffsetTimeDigitized", 0xA434: "LensModel",
               0xA433: "LensMake", 0xA420: "ImageUniqueID", 0x9286: "UserComment", 0xA431: "BodySerialNumber",
               0x9C9B: "XPTitle", 0x9C9C: "XPComment", 0x9C9D: "XPAuthor", 0x9C9E: "XPKeywords",
               0x9C9F: "XPSubject", 0xA002: "PixelXDimension", 0xA003: "PixelYDimension",
               0x8827: "ISOSpeedRatings", 0x829A: "ExposureTime", 0x829D: "FNumber", 0x920A: "FocalLength",
               0x0112: "Orientation"}


def _exif_val(v):
    try:
        if isinstance(v, bytes):
            if v[:8] in (b"ASCII\x00\x00\x00", b"UNICODE\x00"):
                enc = "ascii" if v[:5] == b"ASCII" else "utf-16"
                return v[8:].decode(enc, "replace").strip("\x00 ")
            try:
                s = v.decode("utf-16-le").strip("\x00 ")  # XP* tags
                if s and all(c.isprintable() for c in s):
                    return s
            except UnicodeDecodeError:
                pass
            return None
        if isinstance(v, tuple):
            return [_exif_val(x) for x in v]
        if hasattr(v, "numerator") and not isinstance(v, int):
            f = float(v)
            return round(f, 6)
        if isinstance(v, str):
            return v.strip("\x00 ").strip()
        return v
    except Exception:
        return None


def _exif_dt(s, offset: Optional[str] = None) -> Optional[float]:
    if not s or not isinstance(s, str):
        return None
    m = re.match(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})", s)
    if not m:
        return None
    try:
        dt = _dt.datetime(*map(int, m.groups()))
    except ValueError:
        return None
    ts = to_epoch(dt)
    if ts is not None and offset:
        mo = re.match(r"([+-])(\d{2}):?(\d{2})", offset)
        if mo:
            off = int(mo.group(2)) * 3600 + int(mo.group(3)) * 60
            ts -= off if mo.group(1) == "+" else -off
    return ts


def _exif_local(s) -> Optional[_dt.datetime]:
    if not s or not isinstance(s, str):
        return None
    m = re.match(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})", s)
    if not m:
        return None
    try:
        return _dt.datetime(*map(int, m.groups()))
    except ValueError:
        return None


def exif_time(exif: dict) -> tuple[Optional[float], dict]:
    """Best EXIF date -> (UTC epoch, item time-basis meta). EXIF date/time tags are camera wall-clock time;
    OffsetTime* (EXIF 2.31) states the offset -> 'local_detected'; without it the zone is unknown."""
    for tag, otag in (("DateTimeOriginal", "OffsetTimeOriginal"), ("DateTimeDigitized", "OffsetTimeDigitized"),
                      ("DateTime", "OffsetTime")):
        local = _exif_local(exif.get(tag))
        if local is None:
            continue
        off = tzs.parse_offset(exif.get(otag)) if isinstance(exif.get(otag), str) else None
        raw = str(exif.get(tag))
        if off is not None:
            zname = "UTC" if off == 0 else tzs.fixed_offset_label(off)
            ts, _n = tzs.local_to_epoch(local, zname)
            meta = tzs.item_stamp(f"{raw} {exif.get(otag)}", local, tzs.LOCAL_DETECTED, zname, "record")
        else:
            ts = to_epoch(local)
            meta = tzs.item_stamp(raw, local, tzs.LOCAL_UNKNOWN)
        if ts is None:
            continue
        meta["doc_time_tag"] = f"EXIF {tag}" + (f" + {otag}" if off is not None else "")
        return ts, meta
    return None, {}


def _dms(v, ref) -> Optional[float]:
    try:
        d, m, s = (float(x) for x in v)
        val = d + m / 60.0 + s / 3600.0
        if ref in ("S", "W", b"S", b"W"):
            val = -val
        return round(val, 7)
    except Exception:
        return None


def extract_image(f, name: str, opts) -> dict:
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 300_000_000
    meta: dict = {}
    doc_time = None
    arts = []
    text_lines = []
    thumb = None
    im = Image.open(f)
    meta.update({"width": im.width, "height": im.height, "format": im.format, "mode": im.mode})
    exif = {}
    gps = None
    try:
        ex = im.getexif()
        for k, v in ex.items():
            if k in _EXIF_NAMES:
                exif[_EXIF_NAMES[k]] = _exif_val(v)
        try:
            sub = ex.get_ifd(0x8769)
            for k, v in sub.items():
                if k in _EXIF_NAMES:
                    exif[_EXIF_NAMES[k]] = _exif_val(v)
        except Exception:
            pass
        try:
            g = ex.get_ifd(0x8825)
            if g:
                lat = _dms(g.get(2), g.get(1)) if g.get(2) else None
                lon = _dms(g.get(4), g.get(3)) if g.get(4) else None
                if lat is not None and lon is not None and (abs(lat) > 1e-9 or abs(lon) > 1e-9) \
                        and abs(lat) <= 90 and abs(lon) <= 180:
                    gps = {"lat": lat, "lon": lon}
                    if g.get(6) is not None:
                        try:
                            alt = float(g.get(6))
                            if g.get(5) in (1, b"\x01"):
                                alt = -alt
                            gps["alt"] = round(alt, 2)
                        except Exception:
                            pass
                    if g.get(29):
                        gps["gps_date"] = str(g.get(29))
        except Exception:
            pass
    except Exception:
        pass
    exif = {k: v for k, v in exif.items() if v not in (None, "", [])}
    if exif:
        meta["exif"] = exif
        doc_time, tmeta = exif_time(exif)
        meta.update(tmeta)
    if gps:
        gps.update({"taken": doc_time, "make": exif.get("Make"), "model": exif.get("Model")})
        if doc_time is not None and meta.get("time_basis"):   # same EXIF time -> same raw value + basis
            gps.update(tzs.stamp(meta.get("doc_time_raw"), tzs.parse_local(meta.get("doc_time_local")),
                                 meta["time_basis"], meta.get("time_zone"), meta.get("time_zone_source")))
        meta["gps"] = {"lat": gps["lat"], "lon": gps["lon"]}
        arts.append({"type": "media.gps", "category": "Picture", "ts": doc_time,
                     "title": f"{name} @ {gps['lat']:.5f}, {gps['lon']:.5f}", "data": gps,
                     "locator": "exif:gps"})
    if exif.get("Make") or exif.get("Model"):
        text_lines.append(f"Camera: {exif.get('Make') or ''} {exif.get('Model') or ''}".strip())
    for k in ("Software", "Artist", "ImageDescription", "XPTitle", "XPComment", "XPAuthor", "XPKeywords",
              "XPSubject", "UserComment", "Copyright", "BodySerialNumber", "LensModel"):
        if exif.get(k) and isinstance(exif[k], str):
            text_lines.append(f"{k}: {exif[k]}")
    if doc_time:
        text_lines.append(f"Taken: {iso(doc_time)}")
    if gps:
        text_lines.append(f"GPS: {gps['lat']}, {gps['lon']}")
    # PNG text chunks / comments
    try:
        for k, v in (im.info or {}).items():
            if isinstance(v, str) and k.lower() in ("comment", "description", "title", "author", "software",
                                                     "creation time", "parameters"):
                text_lines.append(f"{k}: {v[:2000]}")
    except Exception:
        pass
    if opts.thumbnails:
        try:
            if im.format == "JPEG":
                im.draft("RGB", (THUMB_PX * 2, THUMB_PX * 2))
            if getattr(im, "n_frames", 1) > 1:
                im.seek(0)
            t = ImageOps.exif_transpose(im)
            t.thumbnail((THUMB_PX, THUMB_PX))
            if t.mode not in ("RGB", "L"):
                bg = Image.new("RGB", t.size, (255, 255, 255))
                rgba = t.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[-1])
                t = bg
            out = io.BytesIO()
            t.save(out, "JPEG", quality=75, optimize=True)
            thumb = out.getvalue()
        except Exception as e:
            meta["thumb_error"] = type(e).__name__
    # perceptual fingerprint + picture-kind measurements (derived; moved to the picture_fp table by ingest)
    try:
        from .picture_intel import fingerprint_meta
        fp = fingerprint_meta(im, meta)
        if fp:
            meta["_picture_fp"] = fp
    except Exception:
        pass
    _live_still(f, name, meta, arts, text_lines, doc_time)
    return {"text": "\n".join(text_lines), "meta": meta, "doc_time": doc_time, "artifacts": arts,
            "thumb": thumb}


def _live_still(f, name: str, meta: dict, arts: list, text_lines: list, doc_time) -> None:
    """media-artifacts: Apple Live Photo content identifier (MakerNote) and Motion Photo (embedded MP4) markers
    (analyser/extract/parsers/media_artifacts/livephoto.py). Never fails the picture."""
    try:
        from .parsers.media_artifacts import livephoto
        f.seek(0, 2)
        size = f.tell()
        f.seek(0)
        head = f.read(262144 if name.lower().endswith((".jpg", ".jpeg")) or size > 64 * 1024 * 1024
                      else min(size, livephoto.MAX_SCAN))
        cid = livephoto.makernote_content_id(head) if b"Apple iOS\x00" in head else None
        if cid:
            meta["apple_content_id"] = cid
            text_lines.append(f"Live Photo content identifier: {cid}")
        if head[:3] == b"\xff\xd8\xff" and livephoto.motion_photo_hint(head[:65536]):
            loc = livephoto.locate_motion_video(f, size, head[:262144])
            if loc:
                meta["motion_photo"] = {"video_offset": loc["offset"], "video_length": loc["length"],
                                        "method": loc["method"]}
                text_lines.append(f"Motion Photo: embedded video of {loc['length']} bytes ({loc['method']})")
                arts.append({"type": "media.motion_photo", "category": "Picture", "ts": doc_time,
                             "title": f"Motion Photo {name}: embedded video {loc['length']} bytes",
                             "data": {"still": name, "video_offset": loc["offset"], "video_length": loc["length"],
                                      "method": loc["method"], "xmp": loc.get("xmp"),
                                      "note": "The embedded video is exported as a child item of this picture."},
                             "locator": f"jpeg:offset={loc['offset']}"})
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ ISO-BMFF (mp4/mov/m4a/3gp/heic)

def _boxes(f, start: int, end: int):
    pos = start
    n = 0
    while pos + 8 <= end and n < 10000:
        n += 1
        f.seek(pos)
        hdr = f.read(16)
        if len(hdr) < 8:
            return
        size, typ = struct.unpack(">I4s", hdr[:8])
        hl = 8
        if size == 1:
            if len(hdr) < 16:
                return
            size = struct.unpack(">Q", hdr[8:16])[0]
            hl = 16
        elif size == 0:
            size = end - pos
        if size < hl:
            return
        yield typ, pos + hl, min(pos + size, end)
        pos += size


_ISO6709 = re.compile(rb"([+-]\d{1,2}\.\d{2,})([+-]\d{1,3}\.\d{2,})([+-]\d+(?:\.\d+)?)?/?")


def extract_isobmff(f, size: int, name: str) -> dict:
    meta: dict = {}
    doc_time = None
    arts = []
    for typ, s, e in _boxes(f, 0, size):
        if typ == b"ftyp":
            f.seek(s)
            meta["brand"] = f.read(4).decode("latin-1").strip()
        elif typ == b"moov":
            for t2, s2, e2 in _boxes(f, s, e):
                if t2 == b"mvhd":
                    f.seek(s2)
                    b = f.read(32)
                    ver = b[0]
                    if ver == 1:
                        ct, mt = struct.unpack(">QQ", b[4:20])
                        tsc, dur = struct.unpack(">IQ", b[20:32])
                    else:
                        ct, mt, tsc, dur = struct.unpack(">IIII", b[4:20])
                    if ct > MAC_EPOCH:
                        doc_time = float(ct - MAC_EPOCH)
                        meta["created"] = iso(doc_time)
                        # QuickTime/MP4 mvhd creation_time: seconds since 1904-01-01 UTC by specification
                        meta.update(tzs.item_stamp(f"mvhd creation_time={ct}", None, tzs.UTC))
                    if tsc:
                        meta["duration_s"] = round(dur / tsc, 2)
            if e - s <= 32 * 1024 * 1024:
                f.seek(s)
                moov = f.read(e - s)
                m = None
                i = moov.find(b"\xa9xyz")
                if i >= 0:
                    m = _ISO6709.search(moov, i, i + 64)
                if not m:
                    i = moov.find(b"ISO6709")
                    if i >= 0:
                        m = _ISO6709.search(moov, i)
                if m:
                    lat, lon = float(m.group(1)), float(m.group(2))
                    if abs(lat) <= 90 and abs(lon) <= 180 and (lat or lon):
                        data = {"lat": lat, "lon": lon, "taken": doc_time}
                        if m.group(3):
                            try:
                                data["alt"] = float(m.group(3))
                            except ValueError:
                                pass
                        meta["gps"] = {"lat": lat, "lon": lon}
                        arts.append({"type": "media.gps", "category": "Picture", "ts": doc_time,
                                     "title": f"{name} @ {lat:.5f}, {lon:.5f}", "data": data,
                                     "locator": "moov:udta"})
                mm = re.search(rb"com\.apple\.quicktime\.model.{0,400}?data.{8}([ -~]{2,60})", moov, re.S)
                if mm:
                    meta["model"] = mm.group(1).decode("latin-1")
    text = []
    try:   # media-artifacts: Live Photo movie / HEIC still content identifier (parsers/media_artifacts/livephoto.py)
        from .parsers.media_artifacts import livephoto
        cid = livephoto.quicktime_content_id(f, size) if meta.get("brand") not in ("heic", "heix", "mif1") else None
        if cid is None and meta.get("brand") in ("heic", "heix", "mif1", "hevc"):
            f.seek(0)
            cid = livephoto.makernote_content_id(f.read(min(size, livephoto.MAX_SCAN)))
        if cid:
            meta["apple_content_id"] = cid
            text.append(f"Live Photo content identifier: {cid}")
    except Exception:  # noqa: BLE001
        pass
    if meta.get("gps"):
        text.append(f"GPS: {meta['gps']['lat']}, {meta['gps']['lon']}")
    if meta.get("model"):
        text.append(f"Model: {meta['model']}")
    return {"text": "\n".join(text), "meta": meta, "doc_time": doc_time, "artifacts": arts}


# ------------------------------------------------------------------ ID3 / WAV

def _syncsafe(b: bytes) -> int:
    return (b[0] << 21) | (b[1] << 14) | (b[2] << 7) | b[3]


def _id3_text(b: bytes) -> str:
    if not b:
        return ""
    enc, body = b[0], b[1:]
    try:
        if enc == 0:
            s = body.decode("latin-1")
        elif enc == 1:
            s = body.decode("utf-16")
        elif enc == 2:
            s = body.decode("utf-16-be")
        else:
            s = body.decode("utf-8")
    except UnicodeDecodeError:
        s = body.decode("latin-1", "replace")
    return s.replace("\x00", " / ").strip(" /")


def extract_mp3(f) -> dict:
    head = f.read(10)
    meta: dict = {}
    if head[:3] == b"ID3":
        ver = head[3]
        size = _syncsafe(head[6:10])
        data = f.read(min(size, 4 * 1024 * 1024))
        pos = 0
        names = {"TIT2": "title", "TPE1": "artist", "TALB": "album", "TDRC": "year", "TYER": "year",
                 "TCON": "genre", "TENC": "encoded_by", "TSSE": "encoder", "TCOP": "copyright"}
        while pos + 10 <= len(data):
            fid = data[pos:pos + 4]
            if not fid.strip(b"\x00"):
                break
            fsz = _syncsafe(data[pos + 4:pos + 8]) if ver >= 4 else struct.unpack(">I", data[pos + 4:pos + 8])[0]
            body = data[pos + 10: pos + 10 + fsz]
            k = fid.decode("latin-1", "replace")
            if k in names:
                meta[names[k]] = _id3_text(body)[:500]
            elif k == "COMM" and len(body) > 4:
                meta["comment"] = _id3_text(body[:1] + body[4:])[:1000]
            pos += 10 + fsz
    text = "\n".join(f"{k}: {v}" for k, v in meta.items() if v)
    return {"text": text, "meta": meta}


def extract_wav(f) -> dict:
    meta: dict = {}
    hdr = f.read(12)
    if hdr[:4] != b"RIFF":
        return {"text": "", "meta": meta}
    byte_rate = None
    for _ in range(64):
        ch = f.read(8)
        if len(ch) < 8:
            break
        cid, sz = struct.unpack("<4sI", ch)
        if cid == b"fmt ":
            b = f.read(sz)
            if len(b) >= 16:
                _fmt, chans, rate, byte_rate = struct.unpack("<HHII", b[:12])
                meta.update(channels=chans, sample_rate=rate)
            if sz % 2:
                f.read(1)
            continue
        if cid == b"data":
            if byte_rate:
                meta["duration_s"] = round(sz / byte_rate, 2)
            break
        f.seek(sz + (sz % 2), 1)
    return {"text": "", "meta": meta}


def extract_pe(head: bytes) -> dict:
    meta: dict = {}
    try:
        off = struct.unpack("<I", head[0x3C:0x40])[0]
        if head[off:off + 4] == b"PE\x00\x00":
            machine, nsec, tstamp = struct.unpack("<HHI", head[off + 4:off + 12])
            chars = struct.unpack("<H", head[off + 22:off + 24])[0]
            meta["machine"] = {0x14c: "x86", 0x8664: "x64", 0xaa64: "arm64", 0x1c0: "arm"}.get(machine, hex(machine))
            meta["sections"] = nsec
            meta["is_dll"] = bool(chars & 0x2000)
            if 0 < tstamp < 4102444800:
                meta["compiled"] = iso(float(tstamp))
            magic = struct.unpack("<H", head[off + 24:off + 26])[0]
            meta["pe32_plus"] = magic == 0x20B
    except Exception:
        pass
    return meta
