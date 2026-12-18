"""Carving engine: file slack, bifragment JPEG recovery, archive / system-record carvers (carvers_misc.py), user
signatures, whole-volume scope, NTFS change history ($LogFile records, $I30 slack) and the carving API / UI catalogue.

All inputs are synthetic (Pillow pictures, python archives, hand-built records) or the public sample files already
under tests/fixtures/windows; disk images are copies of tests/fixtures/images/synth_mbr.raw.gz modified at offsets
taken from an independent reading (the planted bytes are the ground truth)."""
from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
import lzma
import os
import pathlib
import random
import shutil
import sqlite3
import struct
import zlib

import pytest

from analyser.image.carve import carve_ranges, carve_slack, carvers, open_carved, runs_reader, type_catalogue
from analyser.image.carve import fragments as F
from analyser.image.carve import usersigs as U
from analyser.image.carve.reader import Reader

FIX = pathlib.Path(__file__).parent / "fixtures"
WIN = FIX / "windows"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _carve(buf: bytes, **o):
    return carve_ranges(lambda a, n: buf[a:a + n], len(buf), [(0, len(buf))], o)


def _embed(blob: bytes, lead: int = 8192, tail: int = 20000) -> bytes:
    return random.Random(1).randbytes(lead) + blob + random.Random(2).randbytes(tail)


def _win(name: str) -> bytes:
    p = WIN / name
    return p.read_bytes() if p.exists() else lzma.decompress((WIN / (name + ".xz")).read_bytes())


def _jpeg(seed: int, w: int = 480, h: int = 360, **kw) -> bytes:
    from PIL import Image
    r = random.Random(seed)
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = ((x * 3 + seed) % 256, (y * 5) % 256, (x * y >> 4) % 256) if (x // 40 + y // 40) % 2 else \
                (r.randrange(256), r.randrange(256), r.randrange(256))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=85, **kw)
    return b.getvalue()


# ------------------------------------------------------------------------------------------- bifragment JPEG
@pytest.mark.parametrize("restart", [0, 4])
def test_bifragment_jpeg_reassembled_exactly(restart):
    j = _jpeg(3, **({"restart_marker_blocks": restart} if restart else {}))
    cs = 4096
    k = (len(j) // cs) // 2 * cs
    other = _jpeg(9)[2048:2048 + 3 * cs]                 # scan data of ANOTHER jpeg in the gap (hard decoy)
    rnd = random.Random(1)
    disk = bytes(2 * cs) + j[:k] + rnd.randbytes(2 * cs) + other + j[k:]
    disk += bytes(-len(disk) % cs) + rnd.randbytes(4 * cs)
    rep = carve_ranges(lambda a, n: disk[a:a + n], len(disk), [(0, len(disk))], {"cluster_size": cs})
    f = next(x for x in rep["files"] if x["offset"] == 2 * cs)
    assert f["method"] == "bifragment" and f["validation"] == "valid" and f["sha256"] == _sha(j)
    gap = 2 * cs + len(other)
    assert f["runs"] == [(2 * cs, k), (2 * cs + k + gap, len(j) - k)]
    assert rep["stats"]["fragmented"] == 1
    data = runs_reader(lambda a, n: disk[a:a + n], f["runs"])(0, f["length"])
    assert data == j
    # deterministic: same input -> same result
    rep2 = carve_ranges(lambda a, n: disk[a:a + n], len(disk), [(0, len(disk))], {"cluster_size": cs})
    assert [(x["offset"], x.get("runs"), x["sha256"]) for x in rep2["files"]] == \
        [(x["offset"], x.get("runs"), x["sha256"]) for x in rep["files"]]


def test_bifragment_needs_the_real_continuation():
    j = _jpeg(4)
    cs = 4096
    k = (len(j) // cs) // 2 * cs
    disk = bytes(cs) + j[:k] + random.Random(3).randbytes(20 * cs)      # second fragment overwritten
    rep = carve_ranges(lambda a, n: disk[a:a + n], len(disk), [(0, len(disk))], {"cluster_size": cs})
    f = next(x for x in rep["files"] if x["offset"] == cs)
    assert f["validation"] == "partial" and not f.get("runs")
    off = carve_ranges(lambda a, n: disk[a:a + n], len(disk), [(0, len(disk))], {"fragments": False})
    assert not any(x.get("runs") for x in off["files"])


def test_bifragment_continuation_must_be_in_carved_space():
    j = _jpeg(5)
    cs = 4096
    k = (len(j) // cs) // 2 * cs
    disk = bytes(cs) + j[:k] + random.Random(4).randbytes(2 * cs) + j[k:] + bytes(8 * cs)
    r = Reader(lambda a, n: disk[a:a + n], len(disk))
    assert F.bifragment_jpeg(r, cs, {"cluster_size": cs})
    assert F.bifragment_jpeg(r, cs, {"cluster_size": cs, "_unalloc": [(0, cs + k + 2 * cs)]}) is None


def test_decoder_validates_intact_jpeg_and_rejects_progressive():
    j = _jpeg(6)
    r = Reader(lambda a, n: j[a:a + n], len(j))
    h = F.parse_headers(r, 0, len(j))
    st, end = F.Decoder(h, [10 ** 8]).run(F._Virtual(r))
    assert st == "ok" and end == len(j)
    p = _jpeg(6, progressive=True)
    assert F.parse_headers(Reader(lambda a, n: p[a:a + n], len(p)), 0, len(p)) is None


# ------------------------------------------------------------------------------------------- misc carvers
def _rar4(files) -> bytes:
    out = b"Rar!\x1a\x07\x00"
    body = struct.pack("<BHH", 0x73, 0, 13) + bytes(6)
    out += struct.pack("<H", zlib.crc32(body) & 0xFFFF) + body
    for name, data in files:
        hdr = struct.pack("<BHHIIBIIBBHI", 0x74, 0x8000, 32 + len(name), len(data), len(data), 2,
                          zlib.crc32(data) & 0xFFFFFFFF, 0, 29, 0x30, len(name), 0x20) + name
        out += struct.pack("<H", zlib.crc32(hdr) & 0xFFFF) + hdr + data
    end = struct.pack("<BHH", 0x7B, 0x4000, 7)
    return out + struct.pack("<H", zlib.crc32(end) & 0xFFFF) + end


def _vint(v: int) -> bytes:
    o = bytearray()
    while True:
        b, v = v & 0x7F, v >> 7
        o.append(b | (0x80 if v else 0))
        if not v:
            return bytes(o)


def _rar5() -> bytes:
    def blk(typ, flags, extra=b"", data=b""):
        h = _vint(typ) + _vint(flags | (2 if data else 0)) + (_vint(len(data)) if data else b"") + extra
        hs = _vint(len(h)) + h
        return struct.pack("<I", zlib.crc32(hs) & 0xFFFFFFFF) + hs + data
    file_extra = _vint(0) + _vint(500) + _vint(0) + _vint(0) + _vint(0) + _vint(5) + b"a.txt"
    return b"Rar!\x1a\x07\x01\x00" + blk(1, 0, _vint(0)) + blk(2, 0, file_extra, b"x" * 500) + blk(5, 0, _vint(0))


def _wal() -> bytes:
    import tempfile
    d = tempfile.mkdtemp()
    db = os.path.join(d, "w.db")
    c = sqlite3.connect(db)
    c.execute("pragma journal_mode=wal")
    c.execute("pragma wal_autocheckpoint=0")
    c.execute("create table t(a)")
    for i in range(40):
        c.execute("insert into t values(?)", ("x" * 300 + str(i),))
    c.commit()
    with open(db + "-wal", "rb") as f:
        data = f.read()
    c.close()
    shutil.rmtree(d, ignore_errors=True)
    return data


def _payload() -> bytes:
    return random.Random(3).randbytes(20000) + b"ledger entry 42 cash " * 2000


MISC = {
    "gzip": lambda: (gzip.compress(_payload()), "gzip", None),
    "bzip2": lambda: (bz2.compress(_payload()), "bzip2", None),
    "xz": lambda: (lzma.compress(_payload()), "xz", None),
    "rar4": lambda: (_rar4([(b"a.txt", b"hello" * 100), (b"b.txt", b"world" * 50)]), "rar", None),
    "rar5": lambda: (_rar5(), "rar", None),
    "wal": lambda: (_wal(), "sqlite_wal", None),
    "evtx": lambda: (_win("Security.evtx"), "evtx", 4096 + 26 * 65536),
    "evtx_chunk": lambda: (_win("Security.evtx")[4096 + 3 * 65536:4096 + 4 * 65536], "evtx_chunk", None),
    "regf": lambda: (_win("SAM"), "regf", 32768),
    "hbin": lambda: (_win("NTUSER.DAT")[4096 + 8192:4096 + 8192 + 65536], "hbin", None),
    "lnk": lambda: (_win("NeroInfoTool.lnk"), "lnk", None),
    "prefetch17": lambda: (_win("CMD.EXE-087B4001.pf"), "prefetch", None),
    "recycle_v1": lambda: (_win("$II3DF3L.zip"), "recycle_i", None),
    "recycle_v2": lambda: (_win("$I103S5F.jpg"), "recycle_i", None),
    "usn": lambda: (_win("$J"), "usn", None),
}


@pytest.mark.parametrize("name", sorted(MISC))
def test_misc_carver_exact_end(name):
    blob, typ, expect_len = MISC[name]()
    files = _carve(_embed(blob))["files"]
    f = next(x for x in files if x["offset"] == 8192)
    assert f["type"] == typ and f["validation"] == "valid", f
    n = expect_len or len(blob)
    assert f["length"] == n and f["sha256"] == _sha(blob[:n]), f
    assert len([x for x in files if 8192 <= x["offset"] < 8192 + n]) == 1      # nothing carved inside it


def test_7z_and_cab_from_tools(tmp_path):
    import subprocess
    p = tmp_path / "a.txt"
    p.write_bytes(_payload())
    out = {}
    if shutil.which("7z"):
        subprocess.run(["7z", "a", "-bd", "-y", str(tmp_path / "x.7z"), str(p)], capture_output=True, check=True)
        out["7z"] = (tmp_path / "x.7z").read_bytes()
    if shutil.which("gcab"):
        subprocess.run(["gcab", "-c", "-z", str(tmp_path / "x.cab"), "a.txt"], capture_output=True, check=True,
                       cwd=tmp_path)
        out["cab"] = (tmp_path / "x.cab").read_bytes()
    if not out:
        pytest.skip("7z / gcab not installed")
    for typ, blob in out.items():
        f = next(x for x in _carve(_embed(blob))["files"] if x["offset"] == 8192)
        assert f["type"] == typ and f["validation"] == "valid" and f["sha256"] == _sha(blob)


def test_prefetch_mam_compressed_parses():
    blob = _win("NOTEPAD.EXE-D8414F97.pf")
    f = next(x for x in _carve(_embed(blob))["files"] if x["offset"] == 8192)
    assert f["type"] == "prefetch" and f["validation"] == "valid" and "NOTEPAD.EXE" in f["detail"]
    assert len(blob) - 16 <= f["length"] <= len(blob)       # MAM: compressed size is not stored (documented)


def test_truncated_archives_are_partial():
    blob = gzip.compress(_payload())
    cut = len(blob) * 6 // 10 // 512 * 512
    f = next(x for x in _carve(bytes(8192) + blob[:cut] + random.Random(9).randbytes(30000))["files"]
             if x["offset"] == 8192)
    assert f["type"] == "gzip" and f["validation"] == "partial"
    ev = _win("Security.evtx")[:4096 + 10 * 65536]
    f = next(x for x in _carve(_embed(ev))["files"] if x["offset"] == 8192)
    assert f["type"] == "evtx" and f["validation"] == "partial" and "fewer chunks" in f["detail"]


def test_no_false_positives_on_decoy_magics():
    r = random.Random(5)
    buf = bytearray(r.randbytes(4 << 20))
    mags = [b"\x1f\x8b\x08\x00", b"BZh91AY&SY", b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00",
            b"7z\xbc\xaf\x27\x1c\x00\x04", b"MSCF\0\0\0\0", b"ElfChnk\0", b"ElfFile\0", b"regf", b"hbin",
            b"\x01" + bytes(7), b"\x02" + bytes(7), b"\x37\x7f\x06\x82", b"\x60\x00\x00\x00\x02\x00\x00\x00",
            b"MAM\x04", b"\x1e\x00\x00\x00SCCA", carvers_misc_lnk()]
    for i in range(0, len(buf), 512 * 3):
        m = mags[(i // 1536) % len(mags)]
        buf[i:i + len(m)] = m
    rep = _carve(bytes(buf))
    assert rep["files"] == [], [(f["type"], f["detail"]) for f in rep["files"][:5]]


def carvers_misc_lnk() -> bytes:
    from analyser.image.carve.carvers_misc import LNK_HDR
    return LNK_HDR


def test_windows_parsers_read_carved_records():
    from analyser.extract import analyse, sniff
    from analyser.extract.model import AnalyseOptions

    def run(name, b):
        ti = sniff(b[:65536], name, lambda: io.BytesIO(b))
        return analyse(lambda: io.BytesIO(b), name, len(b), ti, AnalyseOptions())
    ch = _win("Security.evtx")[4096 + 2 * 65536:4096 + 3 * 65536]
    a = run("Carved_123.evtx", ch)
    assert a.meta["windows_artifact"] == "evtx_chunk" and a.artifacts and "synthetic file header" in \
        a.meta["support_note"]
    a = run("Carved_99.usn", _win("$J"))
    assert a.meta["usn_records"] == 19
    a = run("Carved_7.ri", _win("$II3DF3L.zip"))
    assert [x["type"] for x in a.artifacts] == ["win.recycle"]


# ------------------------------------------------------------------------------------------- user signatures
def test_user_signature_validation_and_import():
    ok, errs = U.validate({"name": "Tally", "ext": "tbk", "group": "Financial", "header": "54 42 ?? 4B 00 01 02",
                           "max_size": 4096, "end_mode": "max_size"})
    assert not errs and ok["header"] == "54 42 ?? 4B 00 01 02"
    _, errs = U.validate({"name": "", "ext": "", "header": "5?", "max_size": 1, "end_mode": "footer"})
    assert len(errs) >= 4
    _, errs = U.validate({"name": "x", "ext": "x", "header": "41 ?? 42 ?? 43", "max_size": 4096})
    assert any("3 fixed bytes" in e for e in errs)
    sigs = U.parse_text("name,ext,group,header,header_offset,footer,max_size,end_mode,enabled\n"
                        "Doc,dx,Documents,44 4F 43 58,0,45 4E 44,8192,footer,1\n")
    v, errs = U.validate_list(sigs)
    assert not errs and v[0]["footer"] == "45 4E 44"
    assert U.parse_text(json.dumps({"signatures": v})) == v
    assert U.library_digest(v) == U.library_digest(json.loads(json.dumps(v)))


def test_user_signatures_carve_with_each_end_mode():
    sigs = [{"name": "Footer doc", "ext": "fdoc", "group": "Documents", "header": "46 44 4F 43 ?? 01", "footer":
             "45 4E 44 21", "max_size": 65536, "end_mode": "footer"},
            {"name": "Fixed blob", "ext": "fixb", "group": "Other", "header": "46 49 58 42", "max_size": 2048,
             "end_mode": "max_size"},
            {"name": "Next hdr", "ext": "nh", "group": "Other", "header": "4E 58 48 44 52", "max_size": 65536,
             "end_mode": "next_header"},
            {"name": "At offset", "ext": "ato", "group": "Other", "header": "4D 41 47 49 43", "header_offset": 8,
             "max_size": 1024, "end_mode": "max_size"}]
    r = random.Random(8)
    doc = b"FDOC\x07\x01" + r.randbytes(3000) + b"END!"
    buf = bytearray(r.randbytes(64 * 1024))
    buf[4096:4096 + len(doc)] = doc
    buf[12288:12292] = b"FIXB"
    buf[16384:16389] = b"NXHDR"
    buf[20480:20485] = b"NXHDR"
    buf[24576 + 8:24576 + 13] = b"MAGIC"
    rep = _carve(bytes(buf), types=["pdf"], user_signatures=sigs)
    got = {f["offset"]: f for f in rep["files"]}
    assert got[4096]["type"] == "user:footer_doc" and got[4096]["length"] == len(doc)
    assert got[4096]["validation"] == "valid" and got[4096]["method"] == "user signature: Footer doc"
    assert got[12288]["length"] == 2048 and got[12288]["validation"] == "partial"
    assert got[16384]["length"] == 4096 and "next header" in got[16384]["detail"]
    assert got[24576]["type"] == "user:at_offset" and got[24576]["length"] == 1024


def test_signature_library_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "data"))
    import analyser.runtime as rt
    monkeypatch.setattr(rt, "data_dir", lambda create=True: str(tmp_path / "data"))
    g = [{"name": "A", "ext": "a", "header": "41 41 41", "max_size": 4096}]
    c = [{"name": "a", "ext": "b", "header": "42 42 42", "max_size": 4096},
         {"name": "C", "ext": "c", "header": "43 43 43", "max_size": 4096, "enabled": False}]
    U.save_global(g)
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    U.save_case(str(case_dir), c)
    eff = U.effective(str(case_dir))
    assert [(s["name"], s["ext"], s["scope"]) for s in eff] == [("a", "b", "case")]       # case overrides, C off
    with pytest.raises(ValueError):
        U.save_global([{"name": "bad"}])


# ------------------------------------------------------------------------------------------- min sizes / scope
def test_min_size_filter_and_stats():
    from validation import image_validation as iv
    png = iv.png(3)
    buf = _embed(png)
    assert _carve(buf)["files"][0]["type"] == "png"
    rep = _carve(buf, min_sizes={"png": len(png) + 1})
    assert rep["files"] == [] and rep["stats"]["too_small_dropped"] == 1


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    d = tmp_path_factory.mktemp("synth")
    p = d / "synth_mbr.raw"
    with gzip.open(FIX / "images" / "synth_mbr.raw.gz", "rb") as g, open(p, "wb") as o:
        shutil.copyfileobj(g, o)
    return p


def test_whole_volume_scope_skips_allocated_files(synth, tmp_path):
    from analyser.image import open_image
    from analyser.image.carve import carve_volume
    from validation import image_validation as iv
    dst = tmp_path / "alloc.raw"
    shutil.copy(synth, dst)
    vol = next(v for v in open_image(str(dst)).volumes() if v.id == "p5")
    fs = vol.open_fs()
    photo = next(e for e in fs.walk(False) if e.path.endswith(".jpg"))
    start = fs.cluster_offset(fs._file_runs(photo)[0][0])
    png = iv.png(2)
    assert len(png) < photo.size
    with open(dst, "r+b") as f:                       # the allocated file now holds a real PNG
        f.seek(vol.offset + start)
        f.write(png)
    vol = next(v for v in open_image(str(dst)).volumes() if v.id == "p5")
    whole = carve_volume(vol, options={"scope": "volume", "skip_allocated": False, "types": ["png"]})
    assert any(f["offset"] == start for f in whole["files"])
    assert whole["stats"]["options"]["scope"] == "volume"
    skip = carve_volume(vol, options={"scope": "volume", "types": ["png"]})
    assert not any(f["offset"] == start for f in skip["files"])
    unalloc = carve_volume(vol, options={"types": ["png"]})
    assert not any(f["offset"] == start for f in unalloc["files"])


# ------------------------------------------------------------------------------------------- file slack
def _plant_slack(src: pathlib.Path, dst: pathlib.Path):
    """Copy the image and write a PNG + text into the slack of one file per volume. Returns the plan."""
    from analyser.image import open_image
    shutil.copy(src, dst)
    img = open_image(str(dst))
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (6, 6), (200, 30, 30)).save(b, "PNG")
    png = b.getvalue()
    text = b"Payment to the courier of 4,50,000 rupees on Friday night via the harbour office"
    plan = []
    for v in img.volumes():
        fs = v.open_fs()
        if fs is None:
            continue
        for off, n, path in fs.slack_ranges():
            a = off + (-off % 512)
            if a - off < len(text) + 4:
                a += 512
            if path.startswith("/$") or a + len(png) > off + n:
                continue
            e = next(x for x in fs.walk(False) if x.path == path)
            before = e.open().read()
            plan.append({"vol": v.id, "voff": v.offset, "off": off, "n": n, "path": path, "png_at": a, "before": before})
            break
    with open(dst, "r+b") as f:
        for p in plan:
            f.seek(p["voff"] + p["off"])
            f.write(text)
            f.seek(p["voff"] + p["png_at"])
            f.write(png)
    return plan, png, text


def test_file_slack_objects_and_text(synth, tmp_path):
    from analyser.image import open_image
    plan, png, text = _plant_slack(synth, tmp_path / "slack.raw")
    assert {p["vol"] for p in plan} >= {"p1", "p5", "p7"}           # NTFS + FAT16 + FAT12 at least
    img = open_image(str(tmp_path / "slack.raw"))
    vols = {v.id: v for v in img.volumes()}
    for p in plan:
        vol = vols[p["vol"]]
        fs = vol.open_fs()
        e = next(x for x in fs.walk(False) if x.path == p["path"])
        assert e.open().read() == p["before"]                       # logical content untouched: really slack
        rep = carve_slack(vol, {})
        objs = [f for f in rep["files"] if f["type"] == "png"]
        assert len(objs) == 1 and objs[0]["offset"] == p["png_at"] and objs[0]["sha256"] == _sha(png)
        assert objs[0]["source"] == "slack" and objs[0]["slack_of"] == p["path"]
        txt = [f for f in rep["files"] if f["type"] == "slack_text"]
        assert len(txt) == 1 and txt[0]["offset"] == p["off"] and text.decode() in " ".join(txt[0]["strings"])
    rep = carve_slack(vols["p1"], {"slack_strings": False, "types": ["pdf"]})
    assert rep["files"] == []


def test_slack_ranges_match_independent_fat_math(synth):
    from analyser.image import open_image
    img = open_image(str(synth))
    vol = next(v for v in img.volumes() if v.id == "p5")
    fs = vol.open_fs()
    raw = vol.read(0, 512)
    bps, spc = struct.unpack_from("<HB", raw, 11)
    rsv, nfat = struct.unpack_from("<HB", raw, 14)
    rootn = struct.unpack_from("<H", raw, 17)[0]
    fatsz = struct.unpack_from("<H", raw, 22)[0]
    heap = (rsv + nfat * fatsz) * bps + rootn * 32
    cs = bps * spc
    for off, n, path in fs.slack_ranges():
        e = next(x for x in fs.walk(False) if x.path == path)
        assert (off - heap) % cs == e.size % cs and n == cs - e.size % cs


# ------------------------------------------------------------------------------------------- NTFS history
def _logfile(seq_bits: int = 0x2C) -> tuple[bytes, list]:
    """Minimal $LogFile: 2 restart pages + 2 RCRD pages; records at positions matching their LSNs."""
    ps = 4096

    def mst(b: bytearray, usa_ofs: int, count: int) -> bytearray:
        b[4:8] = struct.pack("<HH", usa_ofs, count)
        b[usa_ofs:usa_ofs + 2] = b"\x01\x00"
        for i in range(1, count):
            e = i * 512 - 2
            b[usa_ofs + 2 * i:usa_ofs + 2 * i + 2] = b[e:e + 2]
            b[e:e + 2] = b"\x01\x00"
        return b

    rs = bytearray(ps)
    rs[:4] = b"RSTR"
    struct.pack_into("<QIIHHH", rs, 8, 0, ps, ps, 0x30, 1, 1)
    struct.pack_into("<QHHHHIHHQIHH", rs, 0x30, 0, 1, 0xFFFF, 0, 2, seq_bits, 0x40, 0x40, 4 * ps, 0, 0x30, 0x40)
    rs = mst(rs, 0x28, 9)

    def fn_value(name: str, parent: int, t: int) -> bytes:
        nm = name.encode("utf-16-le")
        return struct.pack("<QQQQQQQII", parent | (5 << 48), t, t, t, t, 4096, 100, 0x20, 0) + \
            bytes([len(name), 1]) + nm

    def index_entry(mft: int, name: str, t: int) -> bytes:
        v = fn_value(name, 5, t)
        ln = (16 + len(v) + 7) & ~7
        return struct.pack("<QHHI", mft | (3 << 48), ln, len(v), 0) + v + bytes(ln - 16 - len(v))

    def lsn_for(off: int) -> int:
        return (off << (seq_bits - 3)) >> seq_bits | (1 << (64 - seq_bits))

    t = 133_000_000_000_000_000
    recs = [(0x0E, 0x0F, "secret plan.docx", 77), (0x0F, 0x0E, "old ledger.xlsx", 78)]
    page = bytearray(ps)
    page[:4] = b"RCRD"
    pos = 0x40
    out = []
    for redo, undo, name, mft in recs:
        ent = index_entry(mft, name, t)
        cl = bytearray(0x20 + len(ent))
        if redo == 0x0E:
            struct.pack_into("<HHHHHH", cl, 0, redo, undo, 0x20, len(ent), 0x20, 0)
        else:
            struct.pack_into("<HHHHHH", cl, 0, redo, undo, 0x20, 0, 0x20, len(ent))
        cl[0x20:] = ent
        file_off = 2 * ps + pos
        lsn = lsn_for(file_off)
        hdr = struct.pack("<QQQIIIIH6x", lsn, 0, 0, len(cl), 0, 1, 7, 0)
        page[pos:pos + 0x30 + len(cl)] = hdr + cl
        out.append((lsn, name, mft, redo))
        pos += (0x30 + len(cl) + 7) & ~7
    struct.pack_into("<QIHHH", page, 8, out[-1][0], 0, 1, 1, pos)
    page = mst(page, 0x28, 9)
    empty = bytearray(ps)
    empty[:4] = b"RCRD"
    empty = mst(empty, 0x28, 9)
    return bytes(rs) + bytes(rs) + bytes(page) + bytes(empty), out


def test_logfile_records_decoded():
    from analyser.extract.parsers.windows import ntfs_history as H
    data, recs = _logfile()
    r = H.logfile(lambda: io.BytesIO(data), "$LogFile", len(data))
    m = r["meta"]
    assert m["logfile_restart"]["seq_number_bits"] == 0x2C and m["logfile_record_pages"] == 2
    got = [(a["data"]["lsn"], a["data"]["name"], a["data"]["mft_entry"], a["data"]["operation"]) for a in r["artifacts"]]
    assert got == [(lsn, name, mft, H.OPS[op]) for lsn, name, mft, op in recs]
    assert r["artifacts"][1]["data"]["action"] == "name removed from a folder index"
    assert all(a["type"] == "fs.logfile" and a["data"]["parent_entry"] == 5 for a in r["artifacts"])
    # corrupt LSN -> record rejected (position check)
    bad = bytearray(data)
    bad[2 * 4096 + 0x40] ^= 0x08
    r2 = H.logfile(lambda: io.BytesIO(bytes(bad)), "$LogFile", len(bad))
    assert len(r2["artifacts"]) == 1


def _indx(entries: list[bytes], used_extra: bytes = b"", size: int = 4096) -> bytes:
    b = bytearray(size)
    b[:4] = b"INDX"
    body = b"".join(entries)
    end = struct.pack("<QHHI", 0, 16, 0, 2)
    eo = 0x40 - 0x18
    used = eo + len(body) + len(end)
    struct.pack_into("<III", b, 0x18, eo, used, size - 0x18)
    b[0x40:0x40 + len(body) + len(end)] = body + end
    b[0x40 + len(body) + len(end):0x40 + len(body) + len(end) + len(used_extra)] = used_extra
    b[4:8] = struct.pack("<HH", 0x28, 9)
    b[0x28:0x2A] = b"\x07\x00"
    for i in range(1, 9):
        e = i * 512 - 2
        b[0x28 + 2 * i:0x28 + 2 * i + 2] = b[e:e + 2]
        b[e:e + 2] = b"\x07\x00"
    return bytes(b)


def _ie(mft: int, name: str, parent: int = 40) -> bytes:
    t = 132_500_000_000_000_000
    nm = name.encode("utf-16-le")
    v = struct.pack("<QQQQQQQII", parent | (2 << 48), t, t, t, t, 8192, 5000, 0x20, 0) + bytes([len(name), 1]) + nm
    ln = (16 + len(v) + 7) & ~7
    return struct.pack("<QHHI", mft | (4 << 48), ln, len(v), 0) + v + bytes(ln - 16 - len(v))


def test_i30_slack_deleted_entry_found_live_copies_ignored():
    from analyser.extract.parsers.windows import ntfs_history as H
    live = [_ie(100, "keep.txt"), _ie(101, "zeta.txt")]
    deleted = _ie(102, "deleted evidence.pdf")
    stale_live = _ie(101, "zeta.txt")                      # node split leftover of a live entry
    buf = _indx(live, used_extra=deleted + stale_live)
    got = H.indx_slack(buf)
    assert [(fn["name"], fn["mft_entry"], fn["size"]) for _o, fn in got] == [("deleted evidence.pdf", 102, 5000)]
    arts = H.i30_artifacts("/Users/Ravi", got, "p1")
    assert arts[0]["type"] == "fs.i30_slack" and arts[0]["data"]["folder"] == "/Users/Ravi"


@pytest.mark.skipif(not (shutil.which("mkntfs") and shutil.which("ntfscp")), reason="ntfsprogs not installed")
def test_i30_slack_on_real_ntfs_index(tmp_path):
    """mkntfs + ntfscp build a folder with a multi-node $I30; one entry is then removed the way NTFS does (entries
    shifted left, used size reduced, bytes left in node slack)."""
    import subprocess
    from analyser.extract.parsers.windows import ntfs_history as H
    from analyser.image import open_image
    img = tmp_path / "n.img"
    with open(img, "wb") as f:
        f.truncate(16 << 20)
    subprocess.run(["mkntfs", "-F", "-Q", "-q", "-c", "4096", str(img)], capture_output=True, check=True)
    src = tmp_path / "f.txt"
    src.write_bytes(b"content\n")
    for i in range(60):
        subprocess.run(["ntfscp", "-q", str(img), str(src), f"/document_number_{i:04d}_long_name.txt"],
                       capture_output=True, check=True)
    vol = open_image(str(img)).volumes()[0]
    assert list(H.i30_slack_volume(vol.open_fs())) == []            # node-split leftovers are not reported
    # delete the last entry of the first leaf INDX node the way NTFS does: the end entry moves over its header and
    # the used size shrinks; the $FILE_NAME key stays in node slack (independent byte edit of the image)
    data = bytearray(img.read_bytes())
    p = data.find(b"INDX")
    while p >= 0 and p % 4096:
        p = data.find(b"INDX", p + 1)
    rec = bytearray(H.fixup(bytes(data[p:p + 4096])))
    eo, used = struct.unpack_from("<II", rec, 0x18)
    q = 0x18 + eo
    entries = []
    while True:
        elen, _kl, fl = struct.unpack_from("<HHI", rec, q + 8)
        entries.append((q, elen, fl))
        if fl & 2:
            break
        q += elen
    (lq, llen, _), (eq, elen_end, _) = entries[-2], entries[-1]
    victim = H.parse_index_entry(bytes(rec), lq)["name"]
    end_entry = bytes(rec[eq:eq + elen_end])
    rec[lq:lq + elen_end] = end_entry
    struct.pack_into("<I", rec, 0x1C, used - llen)
    uo, uc = struct.unpack_from("<HH", rec, 4)
    for i in range(1, uc):                                  # re-apply the update sequence
        e = i * 512 - 2
        rec[uo + 2 * i:uo + 2 * i + 2] = rec[e:e + 2]
        rec[e:e + 2] = rec[uo:uo + 2]
    data[p:p + 4096] = rec
    img.write_bytes(bytes(data))
    vol = open_image(str(img)).volumes()[0]
    found = [fn["name"] for _d, _m, ents in H.i30_slack_volume(vol.open_fs()) for _o, fn in ents]
    assert found == [victim]


# ------------------------------------------------------------------------------------------- API / catalogue
def test_type_catalogue_lists_extension_modules():
    cat = type_catalogue()
    types = {t["type"]: t for t in cat["types"]}
    assert set(carvers.ALL_TYPES) == set(types)
    assert types["evtx"]["group"] == "System" and types["rar"]["group"] == "Archives"
    assert types["jpeg"]["group"] == "Pictures" and types["eml"]["group"] == "Mail"
    assert cat["groups"][0] == "Documents" and "System" in cat["groups"]


def test_end_to_end_slack_fragments_and_api(tmp_path, monkeypatch, synth):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.api.routes import cases as cases_routes
    from analyser.ingest import run_job
    import analyser.runtime as rt
    monkeypatch.setattr(rt, "data_dir", lambda create=True: str(tmp_path / "data"))
    monkeypatch.setattr(cases_routes, "spawn_ingest", lambda case_path, job_id: None)
    plan, png, text = _plant_slack(synth, tmp_path / "e2e.raw")
    from analyser.image import open_image
    from analyser.image.carve import volume_ranges
    v1 = next(v for v in open_image(str(tmp_path / "e2e.raw")).volumes() if v.id == "p1")
    ua_off = volume_ranges(v1)[0][0][0]
    with open(tmp_path / "e2e.raw", "r+b") as f:       # a "Tally-like" record only a user signature knows
        f.seek(v1.offset + ua_off)
        f.write(b"LEDGERDB" + bytes(range(256)) * 8)
    ws = tmp_path / "ws"
    ws.mkdir()
    with TestClient(create_app(str(ws))) as c:
        cat = c.get("/api/carve/types").json()
        assert {"jpeg", "evtx", "rar"} <= {t["type"] for t in cat["types"]} and "Financial" in cat["signature_groups"]
        r = c.put("/api/carve/signatures", json={"signatures": [{"name": "bad"}]})
        assert r.status_code == 400
        r = c.put("/api/carve/signatures", json={"signatures": [
            {"name": "Ledger db", "ext": "ldg", "group": "Financial", "header": "4C 45 44 47 45 52 ?? 42",
             "max_size": 4096, "end_mode": "max_size"}]})
        assert r.status_code == 200, r.text
        v = c.post("/api/carve/signatures/validate", json={"text": "name,ext,header,max_size\nX,x,41 42 43,4096\n"}).json()
        assert v["errors"] == [] and v["signatures"][0]["name"] == "X"
        cid = c.post("/api/cases", json={"name": "Carve e2e"}).json()["id"]
        r = c.post(f"/api/cases/{cid}/evidence", json={"kind": "image", "path": str(tmp_path / "e2e.raw"),
                                                       "label": "Disk", "options": {"workers": 0, "image_profile": "triage"}})
        ev, job = r.json()["evidence_id"], r.json()["job_id"]
        cp = next(os.path.join(str(ws), d) for d in os.listdir(ws) if d.endswith(".case"))
        run_job(cp, job)
        sig = c.get(f"/api/cases/{cid}/carve/signatures").json()
        assert len(sig["effective"]) == 1 and sig["sha256"]
        assert c.post(f"/api/cases/{cid}/evidence/{ev}/carve", json={"scope": "bogus"}).status_code == 400
        r = c.post(f"/api/cases/{cid}/evidence/{ev}/carve", json={"types": ["png", "jpeg"]})
        assert r.status_code == 200, r.text
        run_job(cp, r.json()["id"])
        g = c.get(f"/api/cases/{cid}/evidence/{ev}/carve").json()
        s = g["summary"]
        assert s["status"] == "complete" and s["user_signatures"]["count"] == 1 and s["user_signatures"]["sha256"]
        assert s["by_source"]["slack"]["found"] >= 2 * len(plan)
        con = sqlite3.connect(os.path.join(cp, "case.db"))
        con.row_factory = sqlite3.Row
        slack = [r for r in con.execute("SELECT * FROM items WHERE vpath LIKE '%/[File slack]/%'")]
        pngs = [r for r in slack if r["ext"] == "png"]
        assert len(pngs) == len(plan) and all(r["sha256"] == _sha(png) for r in pngs)
        for r in pngs:
            m = json.loads(r["meta"])["carved"]
            assert m["source"] == "slack" and m["slack_of"] in {p["path"] for p in plan} and m["complete"]
            assert r["name"] == f"Slack_{m['source_offset'] // 512}.png"
        txt = [r for r in slack if r["ext"] == "slack"]
        assert txt and con.execute("SELECT COUNT(*) FROM fts_items WHERE fts_items MATCH 'courier'").fetchone()[0] >= 1
        ud = [r for r in con.execute("SELECT * FROM items WHERE vpath LIKE '%/[Carved files]/%' AND ext='ldg'")]
        assert ud and json.loads(ud[0]["meta"])["carved"]["method"] == "user signature: Ledger db"
        assert json.loads(ud[0]["meta"])["carved"]["source_offset"] == ua_off
        # virtual unallocated-clusters item: listed, not processed, readable in the hex viewer
        ua = con.execute("SELECT * FROM items WHERE name='[Unallocated clusters]' ORDER BY id LIMIT 1").fetchone()
        assert ua is not None and ua["status"] == "unsupported" and ua["sha256"] is None and ua["stored"] == 0
        h = c.get(f"/api/cases/{cid}/items/{ua['id']}/hex", params={"offset": 0, "length": 64}).json()
        assert h["total"] == ua["size"] and h["length"] == 64


# ------------------------------------------------------------------------------------------- core JPEG / PNG fixes
def test_mpo_multi_picture_carved_to_last_image():
    from PIL import Image
    ims = [Image.new("RGB", (64, 48), c) for c in ((200, 10, 10), (10, 200, 10))]
    b = io.BytesIO()
    ims[0].save(b, "MPO", save_all=True, append_images=ims[1:])
    mpo = b.getvalue()
    f = next(x for x in _carve(_embed(mpo))["files"] if x["offset"] == 8192)
    assert f["length"] == len(mpo) and f["sha256"] == _sha(mpo) and "MPO" in f["detail"], f


def test_motion_photo_video_included():
    from PIL import Image
    xmp = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta GCamera:MotionPhoto=\"1\" GCamera:MicroVideo=\"1\"/>"
    b = io.BytesIO()
    Image.new("RGB", (64, 48), (1, 2, 3)).save(b, "JPEG")
    j = b.getvalue()
    j = j[:2] + b"\xff\xe1" + struct.pack(">H", len(xmp) + 2) + xmp + j[2:]
    mdat = random.Random(4).randbytes(3000)
    mp4 = struct.pack(">I4s4sI4s4s", 24, b"ftyp", b"isom", 512, b"isom", b"mp42") + \
        struct.pack(">I4s", 8 + len(mdat), b"mdat") + mdat + struct.pack(">I4s", 16, b"free") + bytes(8)
    blob = j + mp4
    f = next(x for x in _carve(_embed(blob, tail=4096) + bytes(8192))["files"] if x["offset"] == 8192)
    assert f["length"] == len(blob) and "motion photo" in f["detail"] and f["validation"] == "valid", f
    plain = next(x for x in _carve(_embed(b.getvalue() + mp4, tail=4096) + bytes(8192))["files"]
                 if x["offset"] == 8192)
    assert plain["length"] == len(b.getvalue())                 # no motion-photo XMP: JPEG ends at EOI


def test_cgbi_png_valid_by_structure():
    from validation import image_validation as iv
    png = iv.png(5)
    cg = b"\x50\x00\x20\x02"
    chunk = struct.pack(">I", len(cg)) + b"CgBI" + cg + struct.pack(">I", zlib.crc32(b"CgBI" + cg) & 0xFFFFFFFF)
    blob = png[:8] + chunk + png[8:]
    f = next(x for x in _carve(_embed(blob))["files"] if x["offset"] == 8192)
    assert f["validation"] == "valid" and f["length"] == len(blob) and "CgBI" in f["detail"]


# ------------------------------------------------------------------------------------------- ext2 pointer blocks
def _ext2_layout(data: bytes, first_block: int, bs: int = 1024) -> bytes:
    """Lay a file out the way ext2 allocates it contiguously: 12 data blocks, IND, P blocks, DIND, IND, P blocks ..."""
    P = bs // 4
    blocks = [data[i:i + bs].ljust(bs, b"\x00") for i in range(0, len(data), bs)]
    out, bno, i = [], first_block, 0

    def put_data(n):
        nonlocal bno, i
        for _ in range(n):
            if i < len(blocks):
                out.append(blocks[i])
                i += 1
                bno += 1

    def ptrs(vals):
        nonlocal bno
        out.append(struct.pack(f"<{len(vals)}I", *vals).ljust(bs, b"\x00"))
        bno += 1

    put_data(12)
    if i < len(blocks):
        ptrs(list(range(bno + 1, bno + 1 + min(P, len(blocks) - i))))
        put_data(P)
    if i < len(blocks):
        nind = -(-(len(blocks) - i) // P)
        ptrs([bno + 1 + k * (P + 1) for k in range(nind)])
        for _ in range(nind):
            ptrs(list(range(bno + 1, bno + 1 + min(P, len(blocks) - i))))
            put_data(P)
    return b"".join(out)


@pytest.mark.parametrize("size", [40_000, 700_000])
def test_ext2_indirect_blocks_skipped(size):
    blob = gzip.compress(random.Random(7).randbytes(size), compresslevel=0)
    bs = 1024
    start_block = 64
    disk = bytes(start_block * bs) + _ext2_layout(blob, start_block, bs) + bytes(16 * bs)
    f = next(x for x in _carve(disk)["files"] if x["offset"] == start_block * bs)
    assert f["validation"] == "valid" and "indirect-block skip" in f["method"], f
    assert f["length"] == len(blob) and f["sha256"] == _sha(blob)
    assert f["runs"][0] == (start_block * bs, 12 * bs) and f["runs"][1][0] == (start_block + 13) * bs


def test_linearized_pdf_uses_declared_length():
    body = b"%PDF-1.4\n1 0 obj <</Linearized 1/L {L}/O 3/E 100/N 1/T 50/H [10 20]>>\nendobj\n" \
           b"xref\n0 1\n0000000000 65535 f \ntrailer <<>>\nstartxref\n0\n%%EOF\n"
    tail = b"\n2 0 obj <<>> endobj\n" * 200 + b"startxref\n9\n%%EOF\n"
    L = len(body.replace(b"{L}", b"0000")) + len(tail)
    pdf = body.replace(b"{L}", str(L).encode()) + tail
    assert len(pdf) == L
    f = next(x for x in _carve(_embed(pdf))["files"] if x["offset"] == 8192)
    assert f["length"] == L and "/L" in f["method"]
