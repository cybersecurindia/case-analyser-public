"""Synthetic picture / video / audio samples for the media carvers (tests/test_carve_media.py).

Everything is generated at test time with the standard library (+ Pillow for pictures): structurally faithful
files (boxes, chunks, EBML elements, ASF objects, Ogg pages with real CRCs, FLAC frames with real CRC-8/CRC-16,
MPEG audio frames ...) with pseudo-random payloads. CRCs are computed here with independent bit-by-bit reference
implementations, not with the carver's helpers. No real recordings or personal data."""
from __future__ import annotations

import io
import random
import struct
import uuid
import wave


def _rnd(seed):
    return random.Random(seed)


def _payload(r: random.Random, n: int, avoid_ff: bool = True) -> bytes:
    b = bytearray(r.randbytes(n))
    if avoid_ff:
        for i in range(n):
            if b[i] == 0xFF:
                b[i] = 0x7F
    return bytes(b)


# ================================================================== ISO-BMFF
def box(t: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), t) + payload


def fbox(t: bytes, payload: bytes, version: int = 0, flags: int = 0) -> bytes:
    return box(t, struct.pack(">I", (version << 24) | flags) + payload)


def _trak(handler: bytes, fmt: bytes, sizes: list[int], offsets: list[int], per_chunk: int, entry_extra: bytes):
    stsd_entry = struct.pack(">I4s", 8 + 6 + 2 + len(entry_extra), fmt) + bytes(6) + struct.pack(">H", 1) + entry_extra
    stbl = box(b"stbl", fbox(b"stsd", struct.pack(">I", 1) + stsd_entry)
               + fbox(b"stts", struct.pack(">III", 1, len(sizes), 1000))
               + fbox(b"stsc", struct.pack(">IIII", 1, 1, per_chunk, 1))
               + fbox(b"stsz", struct.pack(">II", 0, len(sizes)) + b"".join(struct.pack(">I", s) for s in sizes))
               + fbox(b"stco", struct.pack(">I", len(offsets)) + b"".join(struct.pack(">I", o) for o in offsets)))
    mdia = box(b"mdia", fbox(b"mdhd", struct.pack(">IIIIHH", 0, 0, 1000, len(sizes) * 1000 // 25, 0, 0))
               + fbox(b"hdlr", struct.pack(">I4s", 0, handler) + bytes(12) + b"handler\x00")
               + box(b"minf", stbl))
    return box(b"trak", fbox(b"tkhd", bytes(80), flags=3) + mdia)


def mp4(brand: bytes = b"isom", *, seed: int = 1, video: bool = True, audio: bool = True, moov_first: bool = False,
        nsamples: int = 40, mdat_size_zero: bool = False, mdat64: bool = False, compat=(b"isom", b"mp42")) -> bytes:
    """MP4/MOV/3GP/M4A/CR3-like movie: avc1 video samples are 4-byte-length-prefixed NAL units (as in real
    files), audio samples random. One sample per chunk, video and audio chunks interleaved in one mdat."""
    r = _rnd(seed)
    ftyp = box(b"ftyp", brand + struct.pack(">I", 0x200) + b"".join(compat))
    samples = []                      # (track, bytes)
    for i in range(nsamples):
        if video:
            n = r.randrange(300, 1500)
            nal = bytes([0x65 if i % 10 == 0 else 0x41]) + _payload(r, n - 1)
            samples.append(("v", struct.pack(">I", len(nal)) + nal))
        if audio:
            samples.append(("a", _payload(r, r.randrange(100, 300))))
    mdat_payload = b"".join(s for _, s in samples)
    avcc = box(b"avcC", bytes([1, 0x64, 0, 0x1F, 0xFF, 0xE1]) + struct.pack(">H", 4) + b"\x67\x64\x00\x1f"
               + b"\x01" + struct.pack(">H", 4) + b"\x68\xee\x3c\x80")
    vextra = bytes(16) + struct.pack(">HH", 320, 240) + bytes(50) + avcc
    aextra = bytes(8) + struct.pack(">HHHHI", 1, 16, 0, 0, 44100 << 16) + box(b"esds", bytes(30))

    def build_moov(mdat_data_off):
        offs = {"v": [], "a": []}
        sz = {"v": [], "a": []}
        p = mdat_data_off
        for t, s in samples:
            offs[t].append(p)
            sz[t].append(len(s))
            p += len(s)
        traks = b""
        if video:
            traks += _trak(b"vide", b"avc1", sz["v"], offs["v"], 1, vextra)
        if audio:
            traks += _trak(b"soun", b"mp4a", sz["a"], offs["a"], 1, aextra)
        mvhd = fbox(b"mvhd", struct.pack(">IIII", 0, 0, 1000, nsamples * 40) + bytes(80))
        return box(b"moov", mvhd + traks)

    mdat_hdr = 16 if mdat64 else 8
    if moov_first:
        moov_len = len(build_moov(0))
        data_off = len(ftyp) + moov_len + mdat_hdr
        moov = build_moov(data_off)
    else:
        data_off = len(ftyp) + mdat_hdr
        moov = build_moov(data_off)
    if mdat64:
        mdat = struct.pack(">I4sQ", 1, b"mdat", 16 + len(mdat_payload)) + mdat_payload
    elif mdat_size_zero:
        mdat = struct.pack(">I4s", 0, b"mdat") + mdat_payload
    else:
        mdat = box(b"mdat", mdat_payload)
    return ftyp + moov + mdat if moov_first else ftyp + mdat + moov


def heic(seed: int = 2, brand: bytes = b"heic") -> bytes:
    r = _rnd(seed)
    data = _payload(r, 6000)
    ftyp = box(b"ftyp", brand + bytes(4) + b"mif1" + brand)

    def meta(off):
        iloc = fbox(b"iloc", bytes([0x44, 0x00]) + struct.pack(">H", 1) + struct.pack(">HHHII", 1, 0, 1, off,
                                                                                      len(data)), version=0)
        ispe = fbox(b"ispe", struct.pack(">II", 640, 480))
        return fbox(b"meta", fbox(b"hdlr", struct.pack(">I4s", 0, b"pict") + bytes(12) + b"\x00")
                    + fbox(b"pitm", struct.pack(">H", 1)) + iloc
                    + box(b"iprp", box(b"ipco", ispe)))
    mlen = len(meta(0))
    off = len(ftyp) + mlen + 8
    return ftyp + meta(off) + box(b"mdat", data)


# ================================================================== RIFF / AIFF
def wav(seed: int = 3, seconds: float = 1.0, rate: int = 8000) -> bytes:
    r = _rnd(seed)
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(r.randbytes(int(rate * seconds) * 2))
    return b.getvalue()


def _chunk(cid: bytes, data: bytes) -> bytes:
    return cid + struct.pack("<I", len(data)) + data + (b"\x00" if len(data) & 1 else b"")


def avi(seed: int = 4, frames: int = 30) -> bytes:
    r = _rnd(seed)
    avih = struct.pack("<IIIIIIIIII", 40000, 0, 0, 0x10, frames, 0, 1, 0, 160, 120) + bytes(16)
    strh = b"vids" + b"MJPG" + bytes(48)
    strf = struct.pack("<IiiHHI", 40, 160, 120, 1, 24, 0) + bytes(20)
    hdrl = b"hdrl" + _chunk(b"avih", avih) + _chunk(b"LIST", b"strl" + _chunk(b"strh", strh) + _chunk(b"strf", strf))
    movi_items, idx = b"", b""
    for i in range(frames):
        d = _payload(r, r.randrange(500, 2000))
        idx += b"00dc" + struct.pack("<III", 0x10, 4 + len(movi_items), len(d))
        movi_items += _chunk(b"00dc", d)
    body = b"AVI " + _chunk(b"LIST", hdrl) + _chunk(b"LIST", b"movi" + movi_items) + _chunk(b"idx1", idx)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def aiff(seed: int = 5, frames: int = 8000) -> bytes:
    r = _rnd(seed)
    rate = b"\x40\x0b\xfa\x00\x00\x00\x00\x00\x00\x00"           # 8000.0 as 80-bit extended
    comm = struct.pack(">HIH", 1, frames, 16) + rate
    ssnd = struct.pack(">II", 0, 0) + r.randbytes(frames * 2)
    body = b"AIFF" + b"COMM" + struct.pack(">I", len(comm)) + comm + b"SSND" + struct.pack(">I", len(ssnd)) + ssnd
    return b"FORM" + struct.pack(">I", len(body)) + body


# ================================================================== Matroska / WebM
def _vsize(n: int) -> bytes:
    for k in range(1, 9):
        if n < (1 << (7 * k)) - 1:
            return ((1 << (7 * k)) | n).to_bytes(k, "big")
    raise ValueError(n)


def ebml(eid: int, data: bytes, unknown: bool = False) -> bytes:
    i = eid.to_bytes((eid.bit_length() + 7) // 8, "big")
    return i + (b"\x01\xff\xff\xff\xff\xff\xff\xff" if unknown else _vsize(len(data))) + data


def mkv(seed: int = 6, doctype: bytes = b"webm", live: bool = False, clusters: int = 5, video: bool = True) -> bytes:
    r = _rnd(seed)
    head = ebml(0x1A45DFA3, ebml(0x4286, b"\x01") + ebml(0x42F7, b"\x01") + ebml(0x4282, doctype)
                + ebml(0x4287, b"\x04") + ebml(0x4285, b"\x02"))
    info = ebml(0x1549A966, ebml(0x2AD7B1, b"\x0f\x42\x40") + ebml(0x4D80, b"synthetic"))
    te = ebml(0xAE, ebml(0xD7, b"\x01") + ebml(0x83, b"\x01" if video else b"\x02")
              + ebml(0x86, b"V_VP8" if video else b"A_OPUS"))
    tracks = ebml(0x1654AE6B, te)
    cl = b""
    for c in range(clusters):
        blocks = b"".join(ebml(0xA3, b"\x81" + struct.pack(">h", k * 40) + b"\x80" + _payload(r, r.randrange(200, 900)))
                          for k in range(8))
        cl += ebml(0x1F43B675, ebml(0xE7, struct.pack(">H", c * 320)) + blocks, unknown=live)
    seg = info + tracks + cl
    return head + ebml(0x18538067, seg, unknown=live)


# ================================================================== FLV
def flv(seed: int = 7, tags: int = 40, with_size: bool = True) -> bytes:
    r = _rnd(seed)
    out = bytearray(b"FLV\x01\x05" + struct.pack(">I", 9) + b"\x00\x00\x00\x00")

    def tag(t, data, ts):
        hdr = bytes([t]) + len(data).to_bytes(3, "big") + (ts & 0xFFFFFF).to_bytes(3, "big") + bytes([ts >> 24]) + bytes(3)
        return hdr + data + struct.pack(">I", 11 + len(data))
    bodies = [(9 if i % 2 else 8, _payload(r, r.randrange(100, 800))) for i in range(tags)]

    def meta(fs):
        amf = b"\x02" + struct.pack(">H", 10) + b"onMetaData" + b"\x08" + struct.pack(">I", 2)
        amf += struct.pack(">H", 8) + b"duration" + b"\x00" + struct.pack(">d", 4.0)
        amf += struct.pack(">H", 8) + b"filesize" + b"\x00" + struct.pack(">d", float(fs)) + b"\x00\x00\x09"
        return amf
    if with_size:
        total = len(out) + len(tag(18, meta(0), 0)) + sum(len(tag(t, d, 0)) for t, d in bodies)
        out += tag(18, meta(total), 0)
    for i, (t, d) in enumerate(bodies):
        out += tag(t, d, i * 40)
    return bytes(out)


# ================================================================== ASF (WMV / WMA)
def _g(s):
    return uuid.UUID(s).bytes_le


def asf(seed: int = 8, video: bool = True, packets: int = 12, psize: int = 1024) -> bytes:
    r = _rnd(seed)
    fileprop_len = 104
    stream = _g("B7DC0791-A9B7-11CF-8EE6-00C00C205365")
    stype = _g("BC19EFC0-5B4D-11CF-A8FD-00805F5C442B" if video else "F8699E40-5B4D-11CF-A8FD-00805F5C442B")
    sp = stream + struct.pack("<Q", 78) + stype + bytes(16) + bytes(8) + struct.pack("<IIH", 0, 0, 1) + bytes(4)
    data = _g("75B22636-668E-11CF-A6D9-00AA0062CE6C") + struct.pack("<Q", 50 + packets * psize) + bytes(16) + \
        struct.pack("<Q", packets) + b"\x01\x01" + b"".join(_payload(r, psize) for _ in range(packets))
    index = _g("33000890-E5B1-11CF-89F4-00A0C90349CB") + struct.pack("<Q", 56) + bytes(32)

    def header(fsize):
        fp = _g("8CABDCA1-A947-11CF-8EE4-00C00C205365") + struct.pack("<Q", fileprop_len) + bytes(16) + \
            struct.pack("<QQQQQQIIII", fsize, 0, packets, 0, 0, 0, 2, psize, psize, 100000)
        objs = fp + sp
        return _g("75B22630-668E-11CF-A6D9-00AA0062CE6C") + struct.pack("<QI", 30 + len(objs), 2) + b"\x01\x02" + objs
    total = len(header(0)) + len(data) + len(index)
    return header(total) + data + index


# ================================================================== MPEG audio / ADTS / AMR
def mp3_frames(seed: int = 9, n: int = 60) -> bytes:
    """MPEG-1 Layer III, 128 kbit/s, 44.1 kHz frames (417/418 bytes)."""
    r = _rnd(seed)
    out = b""
    acc = 0
    for i in range(n):
        acc += 128000 * 144 % 44100
        pad = 1 if acc >= 44100 else 0
        acc -= 44100 if pad else 0
        ln = 128000 * 144 // 44100 + pad
        out += bytes([0xFF, 0xFB, 0x90 | (pad << 1), 0x64]) + _payload(r, ln - 4)
    return out


def mp3(seed: int = 9, n: int = 60, id3: bool = True, id3v1: bool = True, xing: int | None = None) -> bytes:
    frames = mp3_frames(seed, n)
    if xing is not None:                              # an info frame with the Xing frame count first
        f = bytearray(frames[:417])
        f[2] &= 0xFD
        f[4:4 + 32] = bytes(32)
        f[36:48] = b"Xing" + struct.pack(">II", 1, xing)
        frames = bytes(f) + frames
    tag = b""
    if id3:
        body = b"TIT2" + struct.pack(">I", 12) + b"\x00\x00" + b"\x03Synthetic\x00\x00"
        sz = len(body) + 20                           # with padding
        ss = bytes([(sz >> 21) & 0x7F, (sz >> 14) & 0x7F, (sz >> 7) & 0x7F, sz & 0x7F])
        tag = b"ID3\x03\x00\x00" + ss + body + bytes(20)
    v1 = (b"TAG" + b"synthetic".ljust(125, b"\x00")) if id3v1 else b""
    return tag + frames + v1


def adts(seed: int = 10, n: int = 40) -> bytes:
    r = _rnd(seed)
    out = b""
    for _ in range(n):
        flen = r.randrange(200, 400)
        h = bytearray(7)
        h[0], h[1] = 0xFF, 0xF1
        h[2] = (1 << 6) | (4 << 2) | 0                # AAC LC, 44.1 kHz
        h[3] = (2 << 6) | ((flen >> 11) & 3)          # 2 channels
        h[4] = (flen >> 3) & 0xFF
        h[5] = ((flen & 7) << 5) | 0x1F
        h[6] = 0xFC
        out += bytes(h) + _payload(r, flen - 7)
    return out


def amr(seed: int = 11, n: int = 150, wb: bool = False) -> bytes:
    r = _rnd(seed)
    if wb:
        out, ft, sz = b"#!AMR-WB\n", 8, 61
    else:
        out, ft, sz = b"#!AMR\n", 7, 32
    for i in range(n):
        if i % 50 == 49:
            out += bytes([(15 << 3) | 4])             # NO_DATA frame
        else:
            out += bytes([(ft << 3) | 4]) + r.randbytes(sz - 1)
    return out


# ================================================================== Ogg (Opus) with reference CRC
def _ogg_crc_ref(data: bytes) -> int:
    c = 0
    for x in data:
        c ^= x << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if c & 0x80000000 else (c << 1) & 0xFFFFFFFF
    return c


def ogg_page(serial: int, seq: int, granule: int, htype: int, packet: bytes) -> bytes:
    segs = []
    n = len(packet)
    while n >= 255:
        segs.append(255)
        n -= 255
    segs.append(n)
    hdr = b"OggS\x00" + bytes([htype]) + struct.pack("<qII", granule, serial, seq) + b"\x00\x00\x00\x00" + \
        bytes([len(segs)]) + bytes(segs)
    page = hdr + packet
    crc = _ogg_crc_ref(page)
    return page[:22] + struct.pack("<I", crc) + page[26:]


def opus(seed: int = 12, pages: int = 20, eos: bool = True, serial: int = 0x1234ABCD) -> bytes:
    r = _rnd(seed)
    head = b"OpusHead\x01\x01" + struct.pack("<HIhB", 312, 48000, 0, 0)
    tags = b"OpusTags" + struct.pack("<I", 9) + b"synthetic" + struct.pack("<I", 0)
    out = ogg_page(serial, 0, 0, 2, head) + ogg_page(serial, 1, 0, 0, tags)
    for i in range(pages):
        last = eos and i == pages - 1
        out += ogg_page(serial, 2 + i, 312 + 960 * 10 * (i + 1), 4 if last else 0, r.randbytes(r.randrange(100, 900)))
    return out


# ================================================================== FLAC with reference CRCs
def _crc8_ref(data):
    c = 0
    for x in data:
        c ^= x
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def _crc16_ref(data):
    c = 0
    for x in data:
        c ^= x << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x8005) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def flac(seed: int = 13, frames: int = 12, blocksize: int = 4096, rate: int = 44100) -> bytes:
    r = _rnd(seed)
    total = blocksize * (frames - 1) + 1000
    si = struct.pack(">HH", blocksize, blocksize) + (0).to_bytes(3, "big") + (0).to_bytes(3, "big")
    x = (rate << 44) | (1 << 41) | (15 << 36) | total            # 2 channels, 16 bit
    si += x.to_bytes(8, "big") + bytes(16)
    out = b"fLaC" + bytes([0x80]) + len(si).to_bytes(3, "big") + si
    for i in range(frames):
        last = i == frames - 1
        bs_code = 0x7 if last else 0xC                           # last frame: 16-bit block size follows
        hdr = bytes([0xFF, 0xF8, (bs_code << 4) | 0x9, (0x1 << 4) | (0x4 << 1)]) + bytes([i])
        if last:
            hdr += struct.pack(">H", 1000 - 1)
        hdr += bytes([_crc8_ref(hdr)])
        body = hdr + _payload(r, r.randrange(3000, 6000))
        out += body + struct.pack(">H", _crc16_ref(body))
    return out


# ================================================================== MPEG-PS / TS
def mpeg_ps(seed: int = 14, packs: int = 30, end_code: bool = True) -> bytes:
    r = _rnd(seed)
    out = b""
    for i in range(packs):
        out += b"\x00\x00\x01\xba" + bytes([0x44, 0, 4, 0, 4, 1, 1, 0x89, 0xC3, 0xF8])
        for sid in (0xE0, 0xC0):
            d = _payload(r, r.randrange(300, 900)).replace(b"\x00\x00\x01", b"\x00\x01\x01")
            out += b"\x00\x00\x01" + bytes([sid]) + struct.pack(">H", len(d)) + d
    return out + (b"\x00\x00\x01\xb9" if end_code else b"")


def mpeg_ts(seed: int = 15, packets: int = 200, m2ts: bool = False) -> bytes:
    r = _rnd(seed)
    out = b""
    for i in range(packets):
        pid = 0 if i % 50 == 0 else (0x1000 if i % 50 == 1 else 0x100)
        pkt = bytes([0x47, 0x40 | (pid >> 8), pid & 0xFF, 0x10 | (i & 15)]) + _payload(r, 184).replace(b"\x47", b"\x48")
        out += (struct.pack(">I", i * 1000) if m2ts else b"") + pkt
    return out


# ================================================================== pictures
def _gradient(w=96, h=64):
    from PIL import Image
    im = Image.new("RGB", (w, h))
    im.putdata([((x * 3) % 256, (y * 4) % 256, (x * y) % 256) for y in range(h) for x in range(w)])
    return im


def pil_bytes(fmt: str, **kw) -> bytes:
    b = io.BytesIO()
    _gradient().save(b, fmt, **kw)
    return b.getvalue()


def _ifd_bytes(entries, base: int, nxt: int = 0) -> bytes:
    """Little-endian IFD at offset base: entries (tag, type, count, value bytes); out-of-line values follow it."""
    body = struct.pack("<H", len(entries))
    extra = b""
    data_off = base + 2 + 12 * len(entries) + 4
    for tag, typ, cnt, val in sorted(entries):
        if len(val) <= 4:
            body += struct.pack("<HHI", tag, typ, cnt) + val.ljust(4, b"\x00")
        else:
            body += struct.pack("<HHII", tag, typ, cnt, data_off + len(extra))
            extra += val + (b"\x00" if len(val) & 1 else b"")
    return body + struct.pack("<I", nxt) + extra


def tiff_with_exif(make: str = "NIKON CORPORATION", gps: tuple | None = None, w: int = 64, h: int = 48) -> bytes:
    """Uncompressed RGB TIFF with Make/Model, an Exif IFD and (optionally) a GPS IFD - a decodable stand-in for a
    TIFF-based camera file."""
    L = lambda v: struct.pack("<I", v)  # noqa: E731
    mk = make.encode() + b"\x00"

    def rat3(v):
        d = int(v)
        m = int((v - d) * 60)
        sec = round(((v - d) * 60 - m) * 60 * 100)
        return struct.pack("<IIIIII", d, 1, m, 1, sec, 100)
    pixels = bytes(((x * 4) % 256, (y * 5) % 256, 128)[c] for y in range(h) for x in range(w) for c in range(3))
    for _ in range(2):
        e0 = [(256, 3, 1, struct.pack("<H", w)), (257, 3, 1, struct.pack("<H", h)), (258, 3, 3, struct.pack("<HHH", 8, 8, 8)),
              (259, 3, 1, b"\x01\x00"), (262, 3, 1, b"\x02\x00"), (271, 2, len(mk), mk), (272, 2, 11, b"TEST MODEL\x00"),
              (273, 4, 1, L(0)), (277, 3, 1, b"\x03\x00"), (278, 3, 1, struct.pack("<H", h)),
              (279, 4, 1, L(len(pixels))), (34665, 4, 1, L(0))]
        if gps:
            e0.append((34853, 4, 1, L(0)))
        b0 = _ifd_bytes(e0, 8)
        exif_off = 8 + len(b0)
        bex = _ifd_bytes([(36867, 2, 20, b"2024:01:02 03:04:05\x00")], exif_off)
        gps_off = exif_off + len(bex)
        bgps = _ifd_bytes([(1, 2, 2, b"N\x00"), (2, 5, 3, rat3(gps[0])), (3, 2, 2, b"E\x00"), (4, 5, 3, rat3(gps[1]))],
                          gps_off) if gps else b""
        strip = gps_off + len(bgps)
        e0 = [(t, ty, c, L(strip) if t == 273 else L(exif_off) if t == 34665 else L(gps_off) if t == 34853 else v)
              for t, ty, c, v in e0]
        b0 = _ifd_bytes(e0, 8)
    return b"II*\x00" + L(8) + b0 + bex + bgps + pixels


def tiff_raw(kind: str = "nef", seed: int = 16, strip_len: int = 20000) -> bytes:
    """Little-endian TIFF-based raw-like file: IFD0 (Make, preview strip), Exif IFD, SubIFD with a 'raw' strip
    placed last; kind = nef | arw | dng | cr2."""
    r = _rnd(seed)
    make = {"nef": b"NIKON CORPORATION\x00", "arw": b"SONY\x00", "dng": b"Canon\x00", "cr2": b"Canon\x00"}[kind]
    preview = _payload(r, 3000)
    raw = _payload(r, strip_len)
    hdr_len = 16 if kind == "cr2" else 8

    def ifd(entries, nxt, base):
        """entries: (tag, type, count, value bytes); returns (ifd bytes, extra data) with offsets from base."""
        n = len(entries)
        extra = b""
        body = struct.pack("<H", n)
        data_off = base + 2 + 12 * n + 4
        for tag, typ, cnt, val in sorted(entries):
            if len(val) <= 4:
                body += struct.pack("<HHI", tag, typ, cnt) + val.ljust(4, b"\x00")
            else:
                body += struct.pack("<HHI", tag, typ, cnt) + struct.pack("<I", data_off + len(extra))
                extra += val + (b"\x00" if len(val) & 1 else b"")
        return body + struct.pack("<I", nxt) + extra
    # layout: header | IFD0(+data) | ExifIFD | SubIFD | preview | raw
    L = lambda v: struct.pack("<I", v)  # noqa: E731
    ifd0_off = hdr_len
    # sizes are fixed by entry counts; two passes
    for _ in range(2):
        e0 = [(256, 4, 1, L(96)), (257, 4, 1, L(64)), (259, 3, 1, b"\x06\x00"), (271, 2, len(make), make),
              (273, 4, 1, L(0)), (279, 4, 1, L(len(preview))), (34665, 4, 1, L(0)), (330, 4, 1, L(0))]
        if kind == "dng":
            e0.append((50706, 1, 4, b"\x01\x04\x00\x00"))
        b0 = ifd(e0, 0, ifd0_off)
        exif_off = ifd0_off + len(b0)
        bex = ifd([(36867, 2, 20, b"2024:01:02 03:04:05\x00")], 0, exif_off)
        sub_off = exif_off + len(bex)
        bsub = ifd([(256, 4, 1, L(160)), (257, 4, 1, L(120)), (273, 4, 1, L(0)), (279, 4, 1, L(len(raw)))], 0, sub_off)
        prev_off = sub_off + len(bsub)
        raw_off = prev_off + len(preview)
        e0 = [(t, ty, c, (L(prev_off) if t == 273 else L(exif_off) if t == 34665 else L(sub_off) if t == 330 else v))
              for t, ty, c, v in e0]
        b0 = ifd(e0, 0, ifd0_off)
        bsub = ifd([(256, 4, 1, L(160)), (257, 4, 1, L(120)), (273, 4, 1, L(raw_off)), (279, 4, 1, L(len(raw)))],
                   0, sub_off)
    head = b"II*\x00" + L(ifd0_off)
    if kind == "cr2":
        head += b"CR\x02\x00" + L(sub_off)
    return head + b0 + bex + bsub + preview + raw


def psd(w: int = 40, h: int = 30) -> bytes:
    hdr = b"8BPS" + struct.pack(">H", 1) + bytes(6) + struct.pack(">HIIHH", 3, h, w, 8, 3)
    data = b"".join(bytes([(c * 80 + x + y) % 256 for y in range(h) for x in range(w)]) for c in range(3))
    return hdr + struct.pack(">I", 0) + struct.pack(">I", 0) + struct.pack(">I", 0) + struct.pack(">H", 0) + data
