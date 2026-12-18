"""Picture / video / audio carvers (analyser/image/carve/carvers_media.py) and the scanner's offset signatures.

Samples are synthetic (tests/carve_media_samples.py): generated at test time, embedded in noise or zero filler at
sector-aligned offsets (deleted-file scenario); truncated / overwritten / fragmented variants check that damaged
files are flagged partial and that false positives are not produced."""
from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3

import pytest

from analyser.image.carve import carve_ranges, carvers
from analyser.image.carve import carvers_media as M
from analyser.image.carve import scanner as S
from analyser.image.carve.reader import Reader

from tests import carve_media_samples as G

LEAD = 16384


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _carve(buf: bytes, **opts):
    return carve_ranges(lambda o, n: buf[o:o + n], len(buf), [(0, len(buf))], opts)["files"]


def _embed(data: bytes, filler: str = "noise", lead: int = LEAD, tail: int = 40000, seed: int = 1) -> bytes:
    r = random.Random(seed)
    if filler == "noise":
        return r.randbytes(lead) + data + r.randbytes(tail)
    return bytes(lead) + data + bytes(tail)


def _pil_has(feature):
    try:
        from PIL import features
        return features.check(feature)
    except Exception:  # noqa: BLE001
        return False


def _pic(fmt, feature=None, **kw):
    def make():
        if feature and not _pil_has(feature):
            pytest.skip(f"Pillow without {feature}")
        return G.pil_bytes(fmt, **kw)
    return make


SAMPLES = {
    # name: (factory, expected type, carve options)
    "mp4 moov at end": (lambda: G.mp4(), "mp4", {}),
    "mp4 fast start": (lambda: G.mp4(moov_first=True), "mp4", {}),
    "mp4 64-bit mdat": (lambda: G.mp4(mdat64=True), "mp4", {}),
    "mp4 mdat to EOF": (lambda: G.mp4(moov_first=True, mdat_size_zero=True), "mp4", {}),
    "mov": (lambda: G.mp4(b"qt  ", compat=(b"qt  ",)), "mov", {}),
    "3gp phone video": (lambda: G.mp4(b"3gp4", compat=(b"isom", b"3gp4")), "3gp", {}),
    "3g2": (lambda: G.mp4(b"3g2a", compat=(b"3g2a",)), "3g2", {}),
    "m4a voice": (lambda: G.mp4(b"M4A ", video=False, compat=(b"M4A ", b"isom")), "m4a", {}),
    "mp4 audio only": (lambda: G.mp4(video=False), "m4a", {}),
    "cr3": (lambda: G.mp4(b"crx ", audio=False, compat=(b"crx ", b"isom")), "cr3", {}),
    "heic": (lambda: G.heic(), "heic", {}),
    "wav": (lambda: G.wav(), "wav", {}),
    "avi": (lambda: G.avi(), "avi", {}),
    "aiff": (lambda: G.aiff(), "aiff", {}),
    "webm": (lambda: G.mkv(), "webm", {}),
    "mkv": (lambda: G.mkv(doctype=b"matroska"), "mkv", {}),
    "webm live (unknown sizes)": (lambda: G.mkv(live=True), "webm", {}),
    "mka": (lambda: G.mkv(doctype=b"matroska", video=False), "mka", {}),
    "flv": (lambda: G.flv(), "flv", {}),
    "wmv": (lambda: G.asf(), "wmv", {}),
    "wma": (lambda: G.asf(video=False), "wma", {}),
    "mp3 id3": (lambda: G.mp3(), "mp3", {}),
    "mp3 xing": (lambda: G.mp3(xing=60, id3v1=False), "mp3", {}),
    "mp3 bare frames": (lambda: G.mp3(id3=False, id3v1=False), "mp3", {}),
    "aac adts": (lambda: G.adts(), "aac", {}),
    "amr": (lambda: G.amr(), "amr", {}),
    "amr-wb": (lambda: G.amr(wb=True), "awb", {}),
    "opus (WhatsApp voice note)": (lambda: G.opus(), "opus", {}),
    "flac": (lambda: G.flac(), "flac", {}),
    "mpeg-ps": (lambda: G.mpeg_ps(), "mpg", {"types": ["mpeg_ps"]}),
    "mpeg-ts": (lambda: G.mpeg_ts(), "ts", {"types": ["mpeg_ts"]}),
    "m2ts": (lambda: G.mpeg_ts(m2ts=True), "m2ts", {"types": ["mpeg_ts"]}),
    "bmp": (_pic("BMP"), "bmp", {}),
    "tiff": (_pic("TIFF"), "tiff", {}),
    "tiff big-endian": (lambda: _tiff_be(), "tiff", {}),
    "nef": (lambda: G.tiff_raw("nef"), "nef", {}),
    "arw": (lambda: G.tiff_raw("arw"), "arw", {}),
    "dng": (lambda: G.tiff_raw("dng"), "dng", {}),
    "cr2": (lambda: G.tiff_raw("cr2"), "cr2", {}),
    "webp": (_pic("WEBP", "webp"), "webp", {}),
    "ico": (_pic("ICO", sizes=[(16, 16), (32, 32)]), "ico", {}),
    "psd": (lambda: G.psd(), "psd", {}),
    "jp2": (_pic("JPEG2000", "jpg_2000"), "jp2", {}),
    "j2k": (_pic("JPEG2000", "jpg_2000", no_jp2=True), "j2k", {}),
    "avif": (_pic("AVIF", "avif"), "avif", {}),
}


def _tiff_be():
    import io
    b = io.BytesIO()
    G._gradient().save(b, "TIFF")
    return _swap_tiff(b.getvalue())


def _swap_tiff(d: bytes) -> bytes:
    """Re-encode a little-endian baseline TIFF (one IFD, SHORT/LONG/RATIONAL/ASCII values) as big-endian."""
    import struct
    sz = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1}
    out = bytearray(d)
    out[:8] = b"MM\x00*" + struct.pack(">I", struct.unpack("<I", d[4:8])[0])
    ifd = struct.unpack("<I", d[4:8])[0]
    n = struct.unpack_from("<H", d, ifd)[0]
    struct.pack_into(">H", out, ifd, n)
    for i in range(n):
        p = ifd + 2 + 12 * i
        tag, typ, cnt = struct.unpack_from("<HHI", d, p)
        struct.pack_into(">HHI", out, p, tag, typ, cnt)
        nb = sz[typ] * cnt
        vp = p + 8 if nb <= 4 else struct.unpack_from("<I", d, p + 8)[0]
        if nb > 4:
            struct.pack_into(">I", out, p + 8, vp)
        if typ == 3:
            for k in range(cnt):
                struct.pack_into(">H", out, vp + 2 * k, struct.unpack_from("<H", d, vp + 2 * k)[0])
        elif typ in (4, 5):
            for k in range(cnt * (2 if typ == 5 else 1)):
                struct.pack_into(">I", out, vp + 4 * k, struct.unpack_from("<I", d, vp + 4 * k)[0])
    nxt = ifd + 2 + 12 * n
    struct.pack_into(">I", out, nxt, struct.unpack_from("<I", d, nxt)[0])
    return bytes(out)


@pytest.fixture(scope="module")
def samples():
    return {}


def _sample(samples, name):
    if name not in samples:
        samples[name] = SAMPLES[name][0]()
    return samples[name]


# ------------------------------------------------------------------------------------------- intact recovery
@pytest.mark.parametrize("filler", ["noise", "zeros"])
@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_intact_media_recovered_byte_identical(samples, name, filler):
    data = _sample(samples, name)
    _, typ, opts = SAMPLES[name]
    files = _carve(_embed(data, filler), **opts)
    f = next((x for x in files if x["offset"] == LEAD), None)
    assert f is not None, files
    assert f["type"] == typ, f
    assert f["length"] == len(data) and f["sha256"] == _sha(data), (f, len(data))
    assert f["validation"] == "valid", f
    assert f["method"] and f["mime"] and f["ext"]
    assert [x for x in files if x["offset"] != LEAD] == []          # nothing else (no false positives)


def test_default_types_exclude_transport_streams():
    assert {"mp4", "m4a", "heic", "raw", "tiff", "wav", "mp3", "amr", "ogg", "flac", "mkv", "avi"} <= \
        set(carvers.DEFAULT_TYPES)
    assert "mpeg_ps" not in carvers.DEFAULT_TYPES and "mpeg_ts" not in carvers.DEFAULT_TYPES
    assert {"mpeg_ps", "mpeg_ts"} <= set(carvers.ALL_TYPES)
    assert _carve(_embed(G.mpeg_ts())) == [] and _carve(_embed(G.mpeg_ps())) == []


def test_type_selection_by_class(samples):
    """ftyp / RIFF / TIFF share magics: the carver classifies and honours the selected types."""
    video, voice = G.mp4(), G.mp4(b"M4A ", video=False, compat=(b"M4A ",))
    buf = _embed(video + bytes(-len(video) % 4096) + voice)
    off2 = LEAD + len(video) + (-len(video) % 4096)
    assert {(f["offset"], f["type"]) for f in _carve(buf)} == {(LEAD, "mp4"), (off2, "m4a")}
    assert {f["type"] for f in _carve(buf, types=["m4a"])} == {"m4a"}
    assert {f["type"] for f in _carve(buf, types=["mp4"])} == {"mp4"}
    nef, tif = G.tiff_raw("nef"), G.pil_bytes("TIFF")
    buf = _embed(nef + bytes(-len(nef) % 512) + tif)
    assert {f["type"] for f in _carve(buf, types=["raw"])} == {"nef"}
    assert {f["type"] for f in _carve(buf, types=["tiff"])} == {"tiff"}


# ------------------------------------------------------------------------------------------- damaged files
def _cut(data, frac=0.6, filler="noise"):
    cut = int(len(data) * frac) // 512 * 512
    tail = random.Random(9).randbytes(60000) if filler == "noise" else bytes(60000)
    return cut, bytes(LEAD) + data[:cut] + tail


@pytest.mark.parametrize("filler", ["noise", "zeros"])
@pytest.mark.parametrize("name", ["mp4 moov at end", "mp4 fast start", "3gp phone video", "webm", "avi", "flv",
                                  "opus (WhatsApp voice note)", "flac", "mp3 xing", "wmv", "mkv"])
def test_truncated_media_flagged_partial(samples, name, filler):
    """Overwritten after 60 %: chains / CRCs / sample tables / declared sizes expose the damage."""
    data = _sample(samples, name)
    cut, buf = _cut(data, filler=filler)
    files = _carve(buf, **SAMPLES[name][2])
    f = next(x for x in files if x["offset"] == LEAD)
    assert f["validation"] == "partial", f
    k = min(f["length"], cut)
    assert k >= cut // 2 and buf[LEAD:LEAD + k] == data[:k]


@pytest.mark.parametrize("name", ["nef", "cr2", "dng", "tiff", "bmp", "heic", "wav", "aiff", "psd", "webp", "ico",
                                  "m4a voice", "wma", "amr", "aac adts", "mp3 id3", "mpeg-ps", "mpeg-ts"])
def test_cut_by_end_of_unallocated_range(samples, name):
    """The unallocated run ends inside the file (the rest is allocated to another file): partial, carved to the
    end of the run. (Raw / uncompressed payloads overwritten *inside* the declared size cannot be detected by
    structure: see docs/validation/carving-media.md.)"""
    data = _sample(samples, name)
    cut = int(len(data) * 0.7)
    buf = bytes(LEAD) + data[:cut]
    files = _carve(buf, **SAMPLES[name][2])
    f = next(x for x in files if x["offset"] == LEAD)
    assert f["validation"] == "partial" and f["length"] <= cut, f
    assert buf[LEAD:LEAD + f["length"]] == data[:f["length"]]


def test_moov_at_end_lost_is_partial_media_only():
    data = G.mp4()
    cut, buf = _cut(data, 0.7)
    f = next(x for x in _carve(buf) if x["offset"] == LEAD)
    assert f["validation"] == "partial" and "moov" in f["detail"]


def test_overwritten_video_samples_detected():
    """moov-first MP4 whose middle was overwritten (or that was fragmented on disk): sample tables point at data
    that is not H.264 NAL units -> partial, with the position."""
    data = bytearray(G.mp4(moov_first=True, nsamples=80))
    mid = len(data) // 2 // 512 * 512
    data[mid:mid + 8192] = random.Random(3).randbytes(8192)
    f = next(x for x in _carve(_embed(bytes(data))) if x["offset"] == LEAD)
    assert f["validation"] == "partial" and "NAL" in f["detail"] and f["length"] == len(data)


def test_sample_tables_beyond_carved_end():
    data = G.mp4(moov_first=True, mdat_size_zero=True)
    cut, buf = _cut(data, 0.6, "zeros")
    f = next(x for x in _carve(buf) if x["offset"] == LEAD)
    assert f["validation"] == "partial"


def test_avi_movi_chain_break():
    data = bytearray(G.avi(frames=40))
    mid = len(data) // 2
    data[mid:mid + 2048] = bytes(2048)
    f = next(x for x in _carve(_embed(bytes(data))) if x["offset"] == LEAD)
    assert f["validation"] == "partial" and "movi" in f["detail"]


def test_ogg_crc_mismatch_and_sequence_gap():
    data = bytearray(G.opus(pages=10))
    p = data.find(b"OggS", 200)
    data[p + 40] ^= 0xFF                                   # damage a page body
    f = next(x for x in _carve(_embed(bytes(data))) if x["offset"] == LEAD)
    assert f["validation"] == "partial" and "CRC" in f["detail"] and f["length"] == p
    pages = G.opus(pages=6)
    a = pages.find(b"OggS", 200)
    b = pages.find(b"OggS", a + 4)
    gap = pages[:a] + pages[b:]                            # one page missing
    f = next(x for x in _carve(_embed(gap)) if x["offset"] == LEAD)
    assert f["validation"] == "partial" and "gap" in f["detail"]


def test_ogg_crc_matches_reference():
    r = random.Random(4)
    for n in (0, 1, 27, 300, 5000):
        d = r.randbytes(n)
        assert M.ogg_crc(d) == G._ogg_crc_ref(d)


def test_flac_missing_frames_partial():
    data = G.flac(frames=12)
    f = next(x for x in _carve(_embed(data)) if x["offset"] == LEAD)
    assert f["validation"] == "valid" and "matches STREAMINFO" in f["detail"]
    # drop the last two frames: the chain ends cleanly (CRC-16) but STREAMINFO declares more samples
    cut = data.rfind(b"\xff\xf8")
    cut = data.rfind(b"\xff\xf8", 0, cut)
    f = next(x for x in _carve(_embed(data[:cut])) if x["offset"] == LEAD)
    assert f["validation"] == "partial" and f["length"] == cut


def test_mp3_frame_sync_needs_a_chain_and_no_mid_stream_starts():
    frames = G.mp3_frames(n=M.MIN_SYNC_FRAMES - 1)
    assert _carve(_embed(frames)) == []                    # too few frames for a bare frame-sync start
    data = G.mp3(id3=False, id3v1=False, n=200)
    files = _carve(_embed(data, "zeros"), alignment=1)
    assert [(f["offset"], f["length"]) for f in files] == [(LEAD, len(data))]


def test_ts_mid_stream_and_minimum_packets():
    ts = G.mpeg_ts(packets=400)
    buf = bytes(4096) + ts + bytes(4096)
    files = _carve(buf, types=["mpeg_ts"], alignment=1)
    assert [(f["offset"], f["length"]) for f in files] == [(4096, len(ts))]
    assert _carve(_embed(G.mpeg_ts(packets=M.TS_MIN_PACKETS - 1)), types=["mpeg_ts"]) == []


def test_amr_stops_at_foreign_data():
    data = G.amr(n=200)
    for filler in ("noise", "zeros"):
        f = next(x for x in _carve(_embed(data, filler)) if x["offset"] == LEAD)
        assert f["length"] - len(data) <= 32 and f["validation"] == "valid"   # at most one garbage frame


# ------------------------------------------------------------------------------------------- false positives
@pytest.mark.parametrize("align", [512, 1])
def test_no_false_positives_in_filler(align):
    r = random.Random(11)
    text = (b"The courier meets the agent at the harbour with ledgers, invoices and free samples. "
            b"BM ID3 RIFF FORM OggS fLaC #!AMR ftyp moov mdat wide free skip\n") * 4000
    buf = r.randbytes(2 << 20) + bytes(1 << 20) + b"\xff" * (1 << 20) + text[:1 << 20]
    files = _carve(buf, types=list(M.ALL_TYPES), alignment=align)
    assert [f for f in files if f["validation"] != "invalid"] == []


def test_decoy_headers_rejected():
    r = random.Random(12)
    decoys = [b"\x00\x00\x00\x18ftypisom", b"RIFF\x10\x00\x00\x00WAVEfmt ", b"\x1a\x45\xdf\xa3\x84\x42\x82\x84webm",
              b"OggS\x00\x02" + bytes(20), b"fLaC\x00\x00\x00\x22", b"ID3\x03\x00\x00\x00\x00\x01\x00",
              b"BM\x00\x10\x00\x00\x00\x00\x00\x00\x36\x00\x00\x00\x28\x00\x00\x00", b"II*\x00\x08\x00\x00\x00",
              b"\x00\x00\x01\x00\x01\x00\x10\x10", b"8BPS\x00\x01" + bytes(6), b"#!AMR\n", b"FLV\x01\x05\x00\x00\x00\x09",
              M.ASF_HEADER + b"\x00\x10" + bytes(6), b"\xff\xfb\x90\x64" + bytes(20)]
    buf = b"".join(d + r.randbytes(4096 - len(d)) for d in decoys) + r.randbytes(4096)
    files = _carve(buf, types=list(M.ALL_TYPES))
    assert [f for f in files if f["validation"] != "invalid"] == [], files


# ------------------------------------------------------------------------------------------- scanner
def test_offset_signatures_unaligned_and_aligned():
    data = G.mp4(moov_first=True)
    buf = random.Random(2).randbytes(1001) + data + random.Random(3).randbytes(5000)
    assert _carve(buf) == []                                # not sector-aligned
    files = _carve(buf, alignment=1)
    assert [(f["offset"], f["length"], f["type"]) for f in files] == [(1001, len(data), "mp4")]


def test_unaligned_hits_match_regex_path():
    o = S.normalise({"types": list(carvers.ALL_TYPES), "alignment": 1})
    sigs = S._signatures(o)
    r = random.Random(5)
    buf = bytearray(r.randbytes(1 << 19))
    for s in sigs:
        p = r.randrange(16, len(buf) - 64)
        buf[p:p + len(s[1])] = s[1]
    buf = bytes(buf)
    fast = S._candidates(buf, 0, o, sigs)
    np_ = S._np
    try:
        S._np = None
        slow = S._candidates(buf, 0, o, sigs)
    finally:
        S._np = np_
    assert set(slow) <= set(fast) and len(fast) >= len(sigs)
    assert fast == sorted(fast, key=lambda c: c[0])


def test_sector_mask_with_zero_leading_magics():
    """0x00-leading magics (ICO, MPEG-PS, JP2) and offset magics never select zero / 0xFF sectors."""
    import numpy as np
    o = S.normalise({"types": list(carvers.ALL_TYPES)})
    sigs = S._signatures(o)
    buf = bytes(512 * 64) + b"\xff" * (512 * 64)
    arr = np.frombuffer(buf, dtype=np.uint8).reshape(-1, 512)
    assert not S._sector_mask(arr, sigs).any()


def test_reader_based_carvers_never_raise_on_garbage():
    r = random.Random(6)
    for _ in range(300):
        for typ, magic, fn, *at in M.SIGNATURES:
            at = at[0] if at else 0
            data = r.randbytes(at) + magic + r.randbytes(r.randrange(0, 600))
            rd = Reader(lambda o, n, d=data: d[o:o + n], len(data))
            res = fn(rd, 0, len(data), {})
            assert res is None or (res["length"] > 0 and res["validation"] in ("valid", "partial", "invalid"))


# ------------------------------------------------------------------------------------------- processing pipeline
def test_carved_media_processed_like_other_items(tmp_path):
    """A raw image (no file system: the whole volume is carved) with planted media: carved items get the normal
    media metadata (duration, EXIF), Audio/Video categories (picked up by transcription), no original names."""
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    r = random.Random(7)
    plants = {"wav": G.wav(seconds=2.0), "mp4": G.mp4(moov_first=True), "opus": G.opus(),
              "nef": G.tiff_with_exif(make="NIKON CORPORATION", gps=(28.6139, 77.2090)), "mp3": G.mp3(n=120),
              "amr": G.amr()}
    parts, where = [r.randbytes(65536)], {}
    pos = 65536
    for k, d in plants.items():
        where[k] = pos
        pad = r.randbytes(-len(d) % 4096 + 4096)
        parts.append(d + pad)
        pos += len(d) + len(pad)
    path = tmp_path / "media.raw"
    path.write_bytes(b"".join(parts) + r.randbytes(65536))
    case = Case.create(str(tmp_path / "ws"), "Carve media", examiner="tester")
    cp = case.path
    ev, job = add_evidence(case, str(path), "Disk", None, {"workers": 0, "ocr": False, "image_profile": "full_carve"},
                           "tester", kind="image")
    case.close()
    run_job(cp, job)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    rows = {json.loads(x["meta"])["carved"]["source_offset"]: x
            for x in con.execute("SELECT * FROM items WHERE json_extract(meta, '$.carved') IS NOT NULL")}
    for k, off in where.items():
        row = rows[off]
        m = json.loads(row["meta"])
        assert m["carved"]["validation"] == "valid" and row["sha256"] == _sha(plants[k]), (k, m)
        assert "unknown" in m["carved"]["name_note"]
    assert rows[where["wav"]]["category"] == "Audio" and json.loads(rows[where["wav"]]["meta"])["duration_s"] == 2.0
    assert rows[where["mp4"]]["category"] == "Video"
    assert rows[where["opus"]]["category"] == "Audio" and rows[where["amr"]]["category"] == "Audio"
    assert rows[where["mp3"]]["category"] == "Audio"
    nef = json.loads(rows[where["nef"]]["meta"])
    assert rows[where["nef"]]["category"] == "Picture" and nef.get("exif", {}).get("Make", "").startswith("NIKON")
    assert rows[where["nef"]]["ext"] == "nef" and "28.61" in json.dumps(nef), nef      # EXIF GPS of a carved photo
    from analyser.extract import transcribe as T
    for k in ("wav", "opus", "amr", "mp3", "mp4"):
        row = rows[where[k]]
        assert T.is_media(row["ext"], row["mime"], row["category"]), k


def test_adjacent_quicktime_files_without_ftyp_not_merged():
    m = G.mp4(b"qt  ", compat=(b"qt  ",))
    head = 20                                             # the ftyp box: replaced by 'wide' + 'free' of equal size
    qt = b"\x00\x00\x00\x08wide" + struct_box_free(head - 8) + m[head:]
    pad = bytes(-len(qt) % 512)
    buf = bytes(4096) + qt + pad + qt + pad + bytes(8192)
    files = _carve(buf)
    assert [(f["offset"], f["length"], f["type"], f["validation"]) for f in files] == [
        (4096, len(qt), "mov", "valid"), (4096 + len(qt) + len(pad), len(qt), "mov", "valid")]


def struct_box_free(n: int) -> bytes:
    return n.to_bytes(4, "big") + b"free" + bytes(n - 8)


def test_flac_behind_an_id3_tag():
    fl = G.flac()
    tag = b"ID3\x03\x00\x00\x00\x00\x00\x10" + bytes(16)
    f = next(x for x in _carve(_embed(tag + fl)) if x["offset"] == LEAD)
    assert (f["type"], f["length"], f["validation"]) == ("flac", len(tag) + len(fl), "valid")
