"""Synthetic media-artifact fixtures built in memory from the documented formats (no real data, nothing committed
beyond this generator): thumbcache / Thumbs.db, Quick Look, Chromium Simple + blockfile + sparse, Firefox cache2,
Safari Cache.db, Live Photo still + movie, Motion Photo, VLC / MPC / PotPlayer files, NTUSER media MRUs."""
from __future__ import annotations

import datetime as dt
import gzip
import io
import plistlib
import sqlite3
import struct
import uuid

LIVE_ID = "5A4E2F10-9C3B-4D7E-8A61-0F2B3C4D5E6F"


def ts(s: str) -> float:
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()


def picture(colour=(200, 30, 30), size=(64, 48), fmt="JPEG", exif=None, pattern=0) -> bytes:
    from PIL import Image, ImageDraw
    im = Image.new("RGB", size, colour)
    d = ImageDraw.Draw(im)
    for i in range(0, size[0], 8):
        d.rectangle([i, (i * (pattern + 3)) % size[1], i + 3, size[1] - 1], fill=(colour[2], colour[0], colour[1]))
    d.ellipse([size[0] // 4, size[1] // 4, size[0] // 2 + pattern * 3, size[1] // 2 + pattern * 2], fill=(10, 200, 90))
    out = io.BytesIO()
    kw = {"exif": exif} if exif is not None else {}
    im.save(out, fmt, quality=90, **kw)
    return out.getvalue()


# ================================================================================================ thumbcache
def thumbcache(version: int, images: list[tuple[int, bytes]], width=96, height=72, empty_hash=None) -> bytes:
    if version <= 21:
        hdr = b"CMMM" + struct.pack("<II", version, 1) + struct.pack("<III", 24, 0, len(images))
    else:
        hdr = b"CMMM" + struct.pack("<II", version, 1) + struct.pack("<III", 0, 24, 0)
    out = bytearray(hdr)
    entries = list(images) + ([(empty_hash, b"")] if empty_hash else [])
    for h, img in entries:
        ident = f"{h:016x}".encode("utf-16-le")
        pad = (8 - (len(ident) % 8)) % 8
        body = ident + b"\x00" * pad + img
        if version == 20:
            hl = 56
            e = b"CMMM" + struct.pack("<IQ", hl + len(body), h) + ".jpg".encode("utf-16-le") + \
                struct.pack("<IIII", len(ident), pad, len(img), 0) + struct.pack("<QQ", 0, 0)
        elif version == 21:
            hl = 48
            e = b"CMMM" + struct.pack("<IQ", hl + len(body), h) + struct.pack("<IIII", len(ident), pad, len(img), 0) \
                + struct.pack("<QQ", 0, 0)
        else:
            hl = 56
            e = b"CMMM" + struct.pack("<IQ", hl + len(body), h) + struct.pack("<III", len(ident), pad, len(img)) + \
                struct.pack("<III", width, height, 0) + struct.pack("<QQ", 0, 0)
        assert len(e) == hl, (len(e), hl)
        out += e + body
    return bytes(out)


def make_ole(streams: dict) -> bytes:
    """Minimal compound-file writer (streams >= 4096 bytes so no mini stream is needed)."""
    SEC = 512
    END, FREE, FATSECT, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
    data = b""
    entries = []
    nsec = 0
    payloads = []
    for name, payload in streams.items():
        size = len(payload)
        payload = payload.ljust(max(4096, size), b"\x00")
        n = (len(payload) + SEC - 1) // SEC
        payloads.append((name, payload.ljust(n * SEC, b"\x00"), n, max(4096, size)))
        nsec += n
    nfat = (nsec + 2 + 127) // 128 + 1
    fat = [FATSECT] * nfat + [END]          # FAT sectors, then directory sector
    next_sec = nfat + 1
    for name, payload, n, size in payloads:
        entries.append((name, next_sec, size))
        fat += list(range(next_sec + 1, next_sec + n)) + [END]
        next_sec += n
        data += payload
    fat += [FREE] * (nfat * 128 - len(fat))

    def dirent(name, typ, child, right, start, size):
        nm = name.encode("utf-16-le") + b"\x00\x00"
        return (nm.ljust(64, b"\x00") + struct.pack("<HBB", len(nm), typ, 1) +
                struct.pack("<III", NOSTREAM, right, child) + b"\x00" * 36 + struct.pack("<III", start, size, 0))
    d = dirent("Root Entry", 5, 1 if entries else NOSTREAM, NOSTREAM, END, 0)
    for i, (name, start, size) in enumerate(entries, 1):
        d += dirent(name, 2, NOSTREAM, i + 1 if i < len(entries) else NOSTREAM, start, size)
    assert len(d) <= SEC * 1, "test writer supports up to 3 streams per directory sector"
    d = d.ljust(SEC, b"\x00")
    hdr = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) +
           b"\x00" * 6 + struct.pack("<IIIIIIIII", 0, nfat, nfat, 0, 4096, END, 0, END, 0))
    hdr += struct.pack(f"<{nfat}I", *range(nfat)) + struct.pack("<I", FREE) * (109 - nfat)
    return hdr + struct.pack(f"<{nfat * 128}I", *fat) + d + data


def thumbsdb(items: list[tuple[int, str, str, bytes]]) -> bytes:
    """items: (id, original name, modified 'YYYY-mm-dd HH:MM:SS', jpeg)."""
    cat = bytearray(struct.pack("<HHIII", 16, 7, len(items), 96, 96))
    streams = {}
    for ident, nm, mod, img in items:
        name = nm.encode("utf-16-le") + b"\x00\x00"
        ln = 16 + len(name) + 4
        ft = int((ts(mod) + 11644473600) * 1e7)
        cat += struct.pack("<IIQ", ln, ident, ft) + name + b"\x00" * 4
        streams[str(ident)[::-1]] = struct.pack("<III", 12, 1, len(img)) + img
    return make_ole({"Catalog": bytes(cat), **streams})


# ================================================================================================ Quick Look
def quicklook(rows: list[dict]) -> tuple[bytes, bytes]:
    """rows: {folder, name, w, h, rgba (bytes w*h*4), last_hit 'YYYY-mm-dd HH:MM:SS', size, modified}."""
    import tempfile
    import os
    data = bytearray()
    fd, p = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    con = sqlite3.connect(p)
    con.executescript("CREATE TABLE files (file_id INTEGER PRIMARY KEY, folder TEXT, file_name TEXT, version BLOB);"
                      "CREATE TABLE thumbnails (file_id INTEGER, size INTEGER, width INTEGER, height INTEGER, "
                      "bitspercomponent INTEGER, bitsperpixel INTEGER, bytesperrow INTEGER, "
                      "bitmapdata_location INTEGER, bitmapdata_length INTEGER, hit_count INTEGER, "
                      "last_hit_date REAL);")
    for i, r in enumerate(rows, 1):
        ver = plistlib.dumps({"date": dt.datetime.fromtimestamp(ts(r["modified"]), dt.timezone.utc).replace(tzinfo=None),
                              "size": r["size"], "gen": 1}, fmt=plistlib.FMT_BINARY)
        con.execute("INSERT INTO files VALUES (?,?,?,?)", (i, r["folder"], r["name"], ver))
        bpr = r["w"] * 4
        off = len(data)
        data += r["rgba"]
        con.execute("INSERT INTO thumbnails VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (i, 128, r["w"], r["h"], 8, 32, bpr, off, len(r["rgba"]), 3, ts(r["last_hit"]) - 978307200))
    con.commit()
    con.close()
    b = open(p, "rb").read()
    os.unlink(p)
    return b, bytes(data)


def rgba(w, h, colour=(255, 0, 0)) -> bytes:
    return bytes(list(colour) + [255]) * (w * h)


# ================================================================================================ Chromium
def _pickle_headers(headers: str, req: float, resp: float) -> bytes:
    def wt(t):
        return int(t * 1e6) + 11644473600 * 1_000_000
    raw = headers.replace("\r\n", "\x00").encode("latin-1") + b"\x00"
    s = struct.pack("<i", len(raw)) + raw + b"\x00" * ((4 - len(raw) % 4) % 4)
    payload = struct.pack("<iqq", 0x10003, wt(req), wt(resp)) + s
    return struct.pack("<I", len(payload)) + payload


def simple_entry(url: str, body: bytes, headers: str, req: float, resp: float, key_prefix="1/0/_dk_https://a.test https://a.test ") -> bytes:
    key = (key_prefix + url).encode()
    out = struct.pack("<QIII", 0xFCFB6D1BA7725C30, 5, len(key), 0x1234) + b"\x00" * 4 + key
    out += body + struct.pack("<QIII", 0xF4FA6F45970D41D8, 1, 0, len(body)) + b"\x00" * 4
    s0 = _pickle_headers(headers, req, resp)
    out += s0 + b"\x11" * 32 + struct.pack("<QIII", 0xF4FA6F45970D41D8, 3, 0, len(s0)) + b"\x00" * 4
    return out


def sparse_entry(url: str, ranges: list[tuple[int, bytes]]) -> bytes:
    key = ("1/0/_dk_https://a.test https://a.test " + url).encode()
    out = struct.pack("<QIII", 0xFCFB6D1BA7725C30, 5, len(key), 0x99) + b"\x00" * 4 + key
    for off, data in ranges:
        out += struct.pack("<QqqI", 0xEB97BF016553676B, off, len(data), 0) + b"\x00" * 4 + data
    return out


def blockfile(entries: list[dict], created: float) -> dict:
    """entries: {url, headers, body, req, resp}; bodies <= 1024 bytes go to data_3 blocks, larger ones to f_ files.
    Returns {file name: bytes}."""
    def wt(t):
        return int(t * 1e6) + 11644473600 * 1_000_000

    def bf(n, size):
        return bytearray(struct.pack("<IIhhii", 0xC104CAC3, 0x20000, n, 0, size, 0) + b"\x00" * (8192 - 20))
    files = {"data_0": bf(0, 36), "data_1": bf(1, 256), "data_2": bf(2, 1024), "data_3": bf(3, 4096)}
    table_len = 256
    idx = bytearray(368 + 4 * table_len)
    struct.pack_into("<IIiiiiIi", idx, 0, 0xC103CAC3, 0x30000, len(entries), 0, 3, 0, 0, table_len)
    struct.pack_into("<q", idx, 40, wt(created))
    nxt_block = {"data_1": 0, "data_2": 0}
    for i, e in enumerate(entries):
        def put(fname, blob, btype):
            bs = {2: 256, 3: 1024}[btype]
            nb = max(1, (len(blob) + bs - 1) // bs)
            start = nxt_block[fname]
            nxt_block[fname] += nb
            f = files[fname]
            need = 8192 + (start + nb) * bs
            if len(f) < need:
                f += b"\x00" * (need - len(f))
            f[8192 + start * bs:8192 + start * bs + len(blob)] = blob
            return 0x80000000 | (btype << 28) | ((nb - 1) << 24) | (int(fname[-1]) << 16) | start
        hdr = _pickle_headers(e["headers"], e["req"], e["resp"])
        ha = put("data_2", hdr, 3)
        if len(e["body"]) <= 1024:
            ba = put("data_2", e["body"], 3)
        else:
            fname = f"f_{i + 1:06x}"
            files[fname] = e["body"]
            ba = 0x80000000 | (i + 1)
        key = e["url"].encode()
        st = bytearray(256)
        struct.pack_into("<IIIiiiqiI", st, 0, 0xABC0 + i, 0, 0, 1, 0, 0, wt(e["resp"]), len(key), 0)
        struct.pack_into("<4i", st, 40, len(hdr), len(e["body"]), 0, 0)
        struct.pack_into("<4I", st, 56, ha, ba, 0, 0)
        st[96:96 + len(key)] = key
        ea = put("data_1", bytes(st), 2)
        struct.pack_into("<I", idx, 368 + 4 * (i * 7 % table_len), ea)
    files["index"] = idx
    return {k: bytes(v) for k, v in files.items()}


# ================================================================================================ Firefox
def firefox_entry(url: str, body: bytes, response_head: str, fetched: float, modified: float) -> bytes:
    key = (":" + url).encode()
    nchunks = (len(body) + 262143) // 262144
    meta = struct.pack(">I", 0) + b"\x00\x00" * nchunks
    meta += struct.pack(">8I", 3, 2, int(fetched), int(modified), 1000, 0xFFFFFFFF, len(key), 0)
    meta += key + b"\x00"
    for k, v in (("request-method", "GET"), ("response-head", response_head), ("net-response-time-onstart", "12")):
        meta += k.encode() + b"\x00" + v.encode() + b"\x00"
    return body + meta + struct.pack(">I", len(body))


def firefox_name(url: str) -> str:
    import hashlib
    return hashlib.sha1((":" + url).encode()).hexdigest().upper()


# ================================================================================================ Safari
def safari_cachedb(entries: list[dict]) -> bytes:
    import os
    import tempfile
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    con = sqlite3.connect(p)
    con.executescript(
        "CREATE TABLE cfurl_cache_response(entry_ID INTEGER PRIMARY KEY, version INTEGER, hash_value INTEGER, "
        "storage_policy INTEGER, request_key TEXT UNIQUE, time_stamp NOT NULL DEFAULT CURRENT_TIMESTAMP, partition TEXT);"
        "CREATE TABLE cfurl_cache_blob_data(entry_ID INTEGER PRIMARY KEY, response_object BLOB, request_object BLOB, "
        "proto_props BLOB, user_info BLOB);"
        "CREATE TABLE cfurl_cache_receiver_data(entry_ID INTEGER PRIMARY KEY, isDataOnFS INTEGER, receiver_data BLOB);")
    for i, e in enumerate(entries, 1):
        con.execute("INSERT INTO cfurl_cache_response VALUES (?,?,?,?,?,?,?)",
                    (i, 0, 0, 0, e["url"], e["stamp"], None))
        resp = plistlib.dumps({"Array": [e["url"], 200, e["headers"], 1], "Version": 1}, fmt=plistlib.FMT_BINARY)
        con.execute("INSERT INTO cfurl_cache_blob_data VALUES (?,?,?,?,?)", (i, resp, None, None, None))
        if e.get("fs"):
            con.execute("INSERT INTO cfurl_cache_receiver_data VALUES (?,?,?)", (i, 1, e["fs"]))
        else:
            con.execute("INSERT INTO cfurl_cache_receiver_data VALUES (?,?,?)", (i, 0, e["body"]))
    con.commit()
    con.close()
    b = open(p, "rb").read()
    os.unlink(p)
    return b


# ================================================================================================ Live / Motion Photos
def apple_makernote(cid: str) -> bytes:
    s = cid.encode() + b"\x00"
    mn = bytearray(b"Apple iOS\x00" + b"\x00\x01" + b"MM")
    mn += struct.pack(">H", 2)
    data_off = 14 + 2 + 12 * 2 + 4
    mn += struct.pack(">HHII", 0x0001, 9, 1, 14)                      # MakerNoteVersion (SLONG)
    mn += struct.pack(">HHII", 0x0011, 2, len(s), data_off)          # ContentIdentifier
    mn += struct.pack(">I", 0)
    mn += s
    return bytes(mn)


def live_still(cid: str = LIVE_ID, colour=(20, 90, 200)) -> bytes:
    from PIL import Image
    ex = Image.Exif()
    ex[0x010F] = "Apple"
    ex[0x0110] = "iPhone 13"
    ex[0x0132] = "2024:03:05 10:00:00"
    ifd = ex.get_ifd(0x8769)
    ifd[0x9003] = "2024:03:05 10:00:00"
    ifd[0x927C] = apple_makernote(cid)
    return picture(colour, exif=ex)


def _box(t: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + t + payload


def live_movie(cid: str = LIVE_ID) -> bytes:
    key = b"com.apple.quicktime.content.identifier"
    keys = _box(b"keys", b"\x00\x00\x00\x00" + struct.pack(">I", 2)
                + struct.pack(">I", 8 + 24) + b"mdta" + b"com.apple.quicktime.make"
                + struct.pack(">I", 8 + len(key)) + b"mdta" + key)
    data = _box(b"data", struct.pack(">II", 1, 0) + cid.encode())
    ilst = _box(b"ilst", struct.pack(">I", 8 + len(data)) + struct.pack(">I", 2) + data)
    meta = _box(b"meta", _box(b"hdlr", b"\x00" * 8 + b"mdta" + b"\x00" * 13) + keys + ilst)
    ct = int(ts("2024-03-05 10:00:00")) + 2082844800
    mvhd = _box(b"mvhd", struct.pack(">IIIII", 0, ct, ct, 600, 1800) + b"\x00" * 80)
    return _box(b"ftyp", b"qt  \x00\x00\x00\x00qt  ") + _box(b"mdat", b"\x00" * 64) + _box(b"moov", mvhd + meta)


def mp4_clip(tag: bytes = b"clip") -> bytes:
    return _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41") + _box(b"moov", _box(b"mvhd", b"\x00" * 100)) + \
        _box(b"mdat", tag * 50)


def motion_photo(style: str = "google_new") -> tuple[bytes, bytes]:
    from PIL import Image
    still = picture((240, 200, 20), size=(80, 60))
    video = mp4_clip(b"mpv!")
    if style == "google_old":
        xmp = (f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               f'<rdf:Description xmlns:GCamera="http://ns.google.com/photos/1.0/camera/" GCamera:MicroVideo="1" '
               f'GCamera:MicroVideoVersion="1" GCamera:MicroVideoOffset="{len(video)}" '
               f'GCamera:MicroVideoPresentationTimestampUs="1500000"/></rdf:RDF></x:xmpmeta>')
    elif style == "samsung":
        xmp = None
    else:
        xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               '<rdf:Description xmlns:Camera="http://ns.google.com/photos/1.0/camera/" '
               'xmlns:Container="http://ns.google.com/photos/1.0/container/" '
               'xmlns:Item="http://ns.google.com/photos/1.0/container/item/" Camera:MotionPhoto="1" '
               'Camera:MotionPhotoVersion="1" Camera:MotionPhotoPresentationTimestampUs="900000">'
               '<Container:Directory><rdf:Seq><rdf:li rdf:parseType="Resource"><Container:Item Item:Mime="image/jpeg" '
               'Item:Semantic="Primary" Item:Length="0" Item:Padding="0"/></rdf:li><rdf:li rdf:parseType="Resource">'
               f'<Container:Item Item:Mime="video/mp4" Item:Semantic="MotionPhoto" Item:Length="{len(video)}"/>'
               '</rdf:li></rdf:Seq></Container:Directory></rdf:Description></rdf:RDF></x:xmpmeta>')
    if xmp:
        app1 = b"http://ns.adobe.com/xap/1.0/\x00" + xmp.encode()
        still = still[:2] + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + still[2:]
        return still + video, video
    trailer = b"MotionPhoto_Data" + video + b"SEFH" + b"\x00" * 20 + b"SEFT"
    # Samsung marker in the head XMP-less file: hint via an XMP-like 'MotionPhoto' token is not present, so add the
    # APP1 marker Samsung writes ('MotionPhoto_Data' is found in the trailer)
    app1 = b"http://ns.adobe.com/xap/1.0/\x00" + b'<x:xmpmeta><rdf:Description GCamera:MotionPhoto="1"/></x:xmpmeta>'
    still = still[:2] + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + still[2:]
    return still + trailer, video


# ================================================================================================ players
VLC_INI = ("[General]\nqt-privacy-ask=false\n\n[RecentsMRL]\nlist=file:///C:/Users/ravi/Videos/meeting%20cut.mp4, "
           "https://media.example.test/live/stream.m3u8, file:///D:/clips/raid.mkv\ntimes=125000, 0, 61000\n")
MPC_INI = "[Settings]\nLanguage=0\n[Recent File List]\nFile1=D:\\clips\\raid.mkv\nFile2=C:\\Users\\ravi\\Videos\\b.avi\n"
POT_INI = "[Settings]\nX=1\n[RememberFiles]\n0=E:\\movies\\sample.mp4*00:12:31\n"
XSPF = ('<?xml version="1.0" encoding="UTF-8"?><playlist xmlns="http://xspf.org/ns/0/" version="1"><trackList>'
        '<track><location>file:///home/ravi/v/a.mp4</location><title>a</title><duration>30000</duration></track>'
        '</trackList></playlist>')


def medialibrary_db() -> bytes:
    import os
    import tempfile
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    con = sqlite3.connect(p)
    con.executescript(
        "CREATE TABLE Media(id_media INTEGER PRIMARY KEY, type INTEGER, duration INTEGER, play_count INTEGER, "
        "last_played_date INTEGER, insertion_date INTEGER, title TEXT, filename TEXT, progress REAL);"
        "CREATE TABLE File(id_file INTEGER PRIMARY KEY, media_id INTEGER, mrl TEXT, type INTEGER);"
        "CREATE TABLE Folder(id_folder INTEGER PRIMARY KEY, path TEXT);")
    con.execute("INSERT INTO Media VALUES (1,1,90000,3,?,?,'raid footage','raid.mp4',0.5)",
                (int(ts("2024-03-06 21:15:00")), int(ts("2024-03-01 08:00:00"))))
    con.execute("INSERT INTO Media VALUES (2,1,1000,0,0,?,'never','never.mp4',0)", (int(ts("2024-03-01 08:00:00")),))
    con.execute("INSERT INTO File VALUES (1,1,'file:///storage/emulated/0/DCIM/raid.mp4',1)")
    con.execute("INSERT INTO File VALUES (2,2,'file:///storage/emulated/0/never.mp4',1)")
    con.commit()
    con.close()
    b = open(p, "rb").read()
    os.unlink(p)
    return b
