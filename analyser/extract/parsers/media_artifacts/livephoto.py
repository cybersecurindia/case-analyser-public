"""Live Photos (Apple) and Motion Photos (Samsung / Google).

Apple Live Photo = a still (HEIC / JPEG) + a short QuickTime movie sharing one content identifier (a UUID):
  still   Apple MakerNote ('Apple iOS\\0', version, 'MM', big-endian IFD whose offsets are relative to the MakerNote
          start), tag 0x0011 ContentIdentifier (ASCII)
  movie   moov/meta: 'keys' entry 'com.apple.quicktime.content.identifier'; the 'ilst' item with that key's 1-based
          index holds a 'data' box with the UUID (UTF-8)
  Photos.sqlite (ZASSET.ZKINDSUBTYPE = 2, ZMEDIAGROUPUUID) records the same identifier for library assets; that
  pairing is done at ingest finalise (analyser/features/media_artifacts.py).

Motion Photo = one JPEG with an MP4 appended after the picture:
  Google 'MVIMG' (older)  XMP GCamera:MicroVideo="1", GCamera:MicroVideoOffset = bytes from the END of the file to
                          the start of the video
  Google / Samsung (new)  XMP Camera:MotionPhoto="1" (or GCamera:MotionPhoto) + Container:Directory with an
                          Item:Semantic="MotionPhoto" Item:Length (video = the last Length bytes)
  Samsung (older)         'MotionPhoto_Data' marker followed by the MP4, SEF trailer at the end of the file
Every offset found is checked: the video must start with an ISO-BMFF box ('ftyp').
"""
from __future__ import annotations

import re
import struct
from typing import Optional

UUID_RX = re.compile(rb"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")
APPLE_MN = b"Apple iOS\x00"
QT_KEY = b"com.apple.quicktime.content.identifier"
MAX_SCAN = 8 * 1024 * 1024


# ============================================================================================ Apple
def makernote_content_id(buf: bytes) -> Optional[str]:
    """ContentIdentifier (tag 0x0011) of the Apple MakerNote found in ``buf`` (any JPEG / HEIC prefix)."""
    i = buf.find(APPLE_MN)
    while i >= 0:
        mn = buf[i:]
        bo = mn[12:14]
        end = ">" if bo == b"MM" else "<" if bo == b"II" else None
        if end and len(mn) >= 16:
            try:
                n = struct.unpack_from(end + "H", mn, 14)[0]
                for k in range(min(n, 200)):
                    tag, typ, cnt, val = struct.unpack_from(end + "HHI4s", mn, 16 + 12 * k)
                    if tag == 0x0011 and typ == 2:
                        if cnt <= 4:
                            s = val[:cnt]
                        else:
                            off = struct.unpack(end + "I", val)[0]
                            s = mn[off:off + cnt]
                        s = s.split(b"\x00", 1)[0].decode("ascii", "replace").strip()
                        if UUID_RX.fullmatch(s.encode()):
                            return s.upper()
            except struct.error:
                pass
        i = buf.find(APPLE_MN, i + 1)
    return None


def _boxes(f, start: int, end: int):
    pos, n = start, 0
    while pos + 8 <= end and n < 5000:
        n += 1
        f.seek(pos)
        hdr = f.read(16)
        if len(hdr) < 8:
            return
        size, typ = struct.unpack(">I4s", hdr[:8])
        hl = 8
        if size == 1 and len(hdr) >= 16:
            size, hl = struct.unpack(">Q", hdr[8:16])[0], 16
        elif size == 0:
            size = end - pos
        if size < hl:
            return
        yield typ, pos + hl, min(pos + size, end)
        pos += size


def quicktime_content_id(f, size: int) -> Optional[str]:
    """Content identifier of a QuickTime / MP4 file (moov/meta keys + ilst; also moov/trak/meta)."""
    for typ, s, e in _boxes(f, 0, size):
        if typ != b"moov":
            continue
        if e - s > 64 * 1024 * 1024:
            return None
        f.seek(s)
        moov = f.read(e - s)
        i = moov.find(QT_KEY)
        if i < 0:
            return None
        cid = _keys_ilst(moov)
        if cid:
            return cid
        m = UUID_RX.search(moov, i)       # fallback: the first UUID after the key name
        return m.group(0).decode().upper() if m else None
    return None


def _keys_ilst(moov: bytes) -> Optional[str]:
    k = moov.find(b"keys")
    while k >= 4:
        size = struct.unpack_from(">I", moov, k - 4)[0]
        body = moov[k + 4:k - 4 + size]
        if len(body) >= 8:
            cnt = struct.unpack_from(">I", body, 4)[0]
            p, idx = 8, None
            for n in range(1, min(cnt, 500) + 1):
                if p + 8 > len(body):
                    break
                ksz = struct.unpack_from(">I", body, p)[0]
                if body[p + 8:p + ksz] == QT_KEY:
                    idx = n
                    break
                p += max(ksz, 8)
            if idx is not None:
                il = moov.find(b"ilst", k)
                if il >= 4:
                    isz = struct.unpack_from(">I", moov, il - 4)[0]
                    p, end = il + 4, il - 4 + isz
                    while p + 8 <= end:
                        bsz, btyp = struct.unpack_from(">II", moov, p)
                        if bsz < 8:
                            break
                        if btyp == idx:
                            d = moov.find(b"data", p, p + bsz)
                            if d >= 4:
                                dsz = struct.unpack_from(">I", moov, d - 4)[0]
                                val = moov[d + 12:d - 4 + dsz]
                                if UUID_RX.fullmatch(val.strip(b"\x00")):
                                    return val.strip(b"\x00").decode().upper()
                        p += bsz
        k = moov.find(b"keys", k + 4)
    return None


def content_id_of(f, size: int, kind: str) -> Optional[str]:
    """kind: 'jpg' | 'heic' | 'mov' (QuickTime / MP4)."""
    if kind in ("mov", "mp4"):
        return quicktime_content_id(f, size)
    f.seek(0)
    return makernote_content_id(f.read(min(size or MAX_SCAN, MAX_SCAN)))


# ============================================================================================ Motion Photos
def _xmp(head: bytes) -> str:
    i = head.find(b"<x:xmpmeta")
    if i < 0:
        i = head.find(b"http://ns.adobe.com/xap/1.0/")
    if i < 0:
        return ""
    j = head.find(b"</x:xmpmeta>", i)
    return head[i:j + 12 if j > 0 else i + 65536].decode("utf-8", "replace")


def _attr(xmp: str, names: tuple) -> Optional[str]:
    for n in names:
        m = re.search(rf'{n}\s*=\s*"([^"]*)"', xmp) or re.search(rf"<{n}>([^<]*)</{n}>", xmp)
        if m:
            return m.group(1).strip()
    return None


def motion_photo_hint(head: bytes) -> bool:
    """Cheap test on the first 64 KiB of a JPEG (sniff)."""
    if head[:3] != b"\xff\xd8\xff":
        return False
    return any(k in head for k in (b"MicroVideo", b"MotionPhoto", b"motionphoto"))


def locate_motion_video(f, size: int, head: Optional[bytes] = None) -> Optional[dict]:
    """-> {offset, length, method, xmp: {...}} of the embedded MP4, or None. Every candidate is verified ('ftyp')."""
    f.seek(0)
    head = head if head is not None else f.read(256 * 1024)
    if head[:3] != b"\xff\xd8\xff":
        return None
    xmp = _xmp(head)
    cands = []
    xinfo = {}
    off = _attr(xmp, ("GCamera:MicroVideoOffset",))
    if off and off.isdigit():
        xinfo["MicroVideoOffset"] = int(off)
        xinfo["MicroVideoPresentationTimestampUs"] = _attr(xmp, ("GCamera:MicroVideoPresentationTimestampUs",))
        cands.append((size - int(off), "XMP GCamera:MicroVideoOffset"))
    if re.search(r'(Camera|GCamera):MotionPhoto\s*=\s*"1"|<(Camera|GCamera):MotionPhoto>1<', xmp):
        xinfo["MotionPhoto"] = 1
        ts = _attr(xmp, ("Camera:MotionPhotoPresentationTimestampUs", "GCamera:MotionPhotoPresentationTimestampUs"))
        if ts:
            xinfo["MotionPhotoPresentationTimestampUs"] = ts
        for m in re.finditer(r"<Container:Item\b[^>]*>|<rdf:li[^>]*>\s*<Container:Item\b[^>]*>", xmp):
            item = m.group(0)
            if re.search(r'Item:Semantic\s*=\s*"MotionPhoto"', item):
                ln = re.search(r'Item:Length\s*=\s*"(\d+)"', item)
                if ln:
                    xinfo["ContainerItemLength"] = int(ln.group(1))
                    cands.append((size - int(ln.group(1)), "XMP Container:Directory MotionPhoto item"))
    # Samsung marker (search the tail; the video is usually a few MB)
    tail_len = min(size, 64 * 1024 * 1024)
    f.seek(size - tail_len)
    tail = f.read(tail_len)
    j = tail.rfind(b"MotionPhoto_Data")
    if j >= 0:
        cands.append((size - tail_len + j + len(b"MotionPhoto_Data"), "Samsung MotionPhoto_Data marker"))
    for start, method in cands:
        if not (0 < start < size - 8):
            continue
        f.seek(start)
        b = f.read(12)
        if b[4:8] == b"ftyp":
            end = size
            if method.startswith("Samsung"):
                # the SEF trailer (if any) follows the video: stop at the end of the last top-level box
                end = _bmff_end(f, start, size)
            return {"offset": start, "length": end - start, "method": method, "xmp": xinfo or None}
    return None


def _bmff_end(f, start: int, size: int) -> int:
    pos = start
    for typ, s, e in _boxes(f, start, size):
        if not re.fullmatch(rb"[a-z0-9 ]{4}", typ, re.I):
            break
        pos = e
    return pos if pos > start else size
