"""analyser.image - image / volume / file-system layer (docs/IMAGES.md).

Fixtures: tests/fixtures/images (README.md there records source, licence and sha256 of each file).
Independent ground truth: dfVFS test files contain passwords.txt / another_file whose content is published in
dfVFS test_data (sha256 below); synthetic images are checked against synth_truth.json written by the builder.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import multiprocessing
import os
import pickle
import shutil
import struct
import threading
import tracemalloc

import pytest

pytest.importorskip("pyewf")
pytest.importorskip("pyfsntfs")

from analyser.image import (CorruptImageError, ImageError, ImageReadError, MissingSegmentError,  # noqa: E402
                            OperationCancelled, capabilities, open_image, open_locator, set_default_keys)
from analyser.image.filesystems import ORPHAN_DIR  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images")
PASSWORDS_SHA = "02a2a6af2f1ecf4720d7d49d640f0d0a269a7ec733e41973bdd34f09dad0e252"   # dfVFS test_data/password.txt
ANOTHER_SHA = "c7fbc0e821c0871805a99584c6a384533909f68a6bbe9a2a687d28d9f3b10c16"     # dfVFS test_data/another_file
A_FILE = b"This is a text file.\n\nWe should be able to parse it.\n"
EXT2_TREE = {"/lost+found", "/a_directory", "/a_directory/a_file", "/a_directory/another_file", "/passwords.txt",
             "/a_link"}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _file_sha(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    """Expand the gzip fixtures into a temp dir; return a path resolver."""
    d = tmp_path_factory.mktemp("images")
    for sub in ("", "dfvfs"):
        src = os.path.join(FIX, sub)
        for n in os.listdir(src):
            if n.endswith(".gz"):
                with gzip.open(os.path.join(src, n), "rb") as g, open(d / n[:-3], "wb") as o:
                    shutil.copyfileobj(g, o)
    shutil.copy(os.path.join(FIX, "synth_mbr.E01"), d / "synth_mbr.E01")
    return lambda name: str(d / name)


@pytest.fixture(scope="module")
def truth():
    with open(os.path.join(FIX, "synth_truth.json"), encoding="utf-8") as f:
        return json.load(f)


def _walk(img, vid=None, **kw):
    vols = img.volumes(**kw)
    v = vols[0] if vid is None else next(x for x in vols if x.id == vid)
    fs = v.open_fs()
    return v, fs, list(fs.walk())


# --------------------------------------------------------------------------------------------- containers

def test_capabilities_all_available():
    caps = capabilities()
    for k in ("ewf", "vmdk", "vhdi", "qcow", "vss", "bitlocker", "luks", "ntfs", "ext", "hfs", "apfs", "fat", "gpt",
              "mbr"):
        assert caps[k]["available"], k
    assert caps["apfs"]["maturity"] == "experimental"


@pytest.mark.parametrize("name,fmt,nseg", [("ext2.E01", "ewf", 1), ("ext2.split.E01", "ewf", 2),
                                           ("ext2.split.E02", "ewf", 2),   # later segment given -> finds first
                                           ("ext2.vmdk", "vmdk", 1), ("ext2.vhd", "vhdi", 1),
                                           ("ext2.vhdx", "vhdi", 1), ("ext2.qcow2", "qcow", 1),
                                           ("ext2.splitraw.000", "raw", 2), ("ext2.splitraw.001", "raw", 2)])
def test_container_formats_same_content(fx, name, fmt, nseg):
    with open_image(fx(name)) as img:
        assert img.format == fmt
        assert len(img.segments) == nseg
        assert img.size >= 4194304
        vols = img.volumes()
        assert len(vols) == 1 and vols[0].scheme == "none" and vols[0].fs_type == "ext"
        entries = {e.path: e for e in vols[0].open_fs().walk()}
        assert set(entries) == EXT2_TREE
        assert _sha(entries["/passwords.txt"].open().read()) == PASSWORDS_SHA
        assert _sha(entries["/a_directory/another_file"].open().read()) == ANOTHER_SHA
        assert entries["/a_directory/a_file"].open().read() == A_FILE
        assert entries["/a_link"].link_target == "a_directory/another_file"


def test_raw_and_ewf_media_identical(fx):
    raw = open_image(fx("ext2.splitraw.000"))
    ewf = open_image(fx("ext2.split.E01"))
    assert raw.size == ewf.size
    for off in (0, 1024, 512 * 4093, raw.size - 4096):
        assert raw.read(off, 4096) == ewf.read(off, 4096)
    assert raw.read(raw.size - 10, 100) == raw.read(raw.size - 10, 10)  # short only at end
    assert raw.read(raw.size, 10) == b""


def test_ewf_acquisition_and_verification(fx):
    img = open_image(fx("ext2.split.E01"))
    acq = img.acquisition()
    assert acq["md5"] == "196066add11fb71c4c49cf1bb50d6d24"
    assert acq["case_number"] == "case" and acq["examiner"] == "examiner" and acq["evidence_number"] == "evidence"
    assert acq["acquisition_software_version"] == "20140812" and acq["acquisition_os"] == "Linux"
    assert acq["sector_size"] == 512 and acq["segment_count"] == 2 and acq["error_ranges"] == []
    calls = []
    res = img.hash_stream(("md5", "sha1", "sha256"), progress=lambda d, t: calls.append((d, t)), chunk_size=1 << 20)
    assert res["md5"] == acq["md5"] and res["complete"] and res["bytes"] == img.size
    assert calls and calls[-1] == (img.size, img.size)
    assert open_image(fx("ext2.splitraw.000")).acquisition() == {}


def test_synthetic_e01_matches_raw_and_stored_hashes(fx, truth):
    t = truth["synth_mbr.raw"]
    e01 = fx("synth_mbr.E01")
    before = (os.path.getmtime(e01), _file_sha(e01))
    img = open_image(e01)
    acq = img.acquisition()
    assert acq["md5"] == t["md5"] and acq["sha1"] == t["sha1"]
    assert acq["case_number"] == "CASE-2023-001" and acq["evidence_number"] == "EV-01"
    assert acq["examiner"] == "Test Examiner" and acq["media_type"] == "fixed" and acq["media_flags"]["physical"]
    res = img.hash_stream(("md5", "sha1", "sha256"))
    assert (res["md5"], res["sha1"], res["sha256"]) == (t["md5"], t["sha1"], t["sha256"])
    # walk + read everything, then prove the evidence file was not modified
    for v in img.volumes():
        fs = v.open_fs()
        for e in fs.walk():
            if not e.is_dir and not e.virtual:
                e.open().read()
    img.close()
    assert (os.path.getmtime(e01), _file_sha(e01)) == before


def test_hash_cancel(fx):
    img = open_image(fx("synth_mbr.raw"))
    ev = threading.Event()
    n = []

    def prog(d, t):
        n.append(d)
        ev.set()
    with pytest.raises(OperationCancelled) as ei:
        img.hash_stream(("sha256",), progress=prog, cancel=ev, chunk_size=1 << 20)
    assert ei.value.offset is not None and ei.value.offset < img.size
    with pytest.raises(OperationCancelled):
        img.hash_stream(("md5",), cancel=lambda: True)


def test_thread_safe_reads(fx):
    img = open_image(fx("synth_mbr.E01"))
    raw = open(fx("synth_mbr.raw"), "rb").read()
    errors = []

    def worker(seed):
        import random
        r = random.Random(seed)
        for _ in range(200):
            off = r.randrange(0, img.size - 70000)
            n = r.randrange(1, 70000)
            if img.read(off, n) != raw[off:off + n]:
                errors.append((off, n))
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors


def test_missing_segment_and_corrupt(fx, tmp_path):
    shutil.copy(fx("ext2.split.E01"), tmp_path / "lonely.E01")
    with pytest.raises(ImageError) as ei:
        img = open_image(str(tmp_path / "lonely.E01"))
        img.read(img.size - 512, 512)
    assert isinstance(ei.value, (MissingSegmentError, CorruptImageError, ImageReadError))
    assert "lonely" in str(ei.value) or ei.value.offset is not None
    # truncated E01: header intact, data gone
    data = open(fx("synth_mbr.E01"), "rb").read()
    (tmp_path / "trunc.E01").write_bytes(data[:len(data) // 3])
    img = open_image(str(tmp_path / "trunc.E01"))
    assert any("truncated" in w for w in img.acquisition()["integrity_warnings"])
    with pytest.raises(ImageReadError) as ei:
        img.read(img.size - 65536, 65536)
    assert ei.value.offset == img.size - 65536
    res = img.hash_stream(("md5",), chunk_size=4 << 20)   # unreadable data is zero-filled and reported
    assert not res["complete"] and res["read_errors"] == [{"offset": 0, "length": img.size,
                                                           "error": res["read_errors"][0]["error"]}]
    assert res["md5"] != img.acquisition()["md5"]
    # garbage: opens as raw, no volumes with a file system, no crash
    (tmp_path / "junk.bin").write_bytes(os.urandom(100_000))
    img = open_image(str(tmp_path / "junk.bin"))
    assert img.format == "raw" and all(v.fs_type is None and v.open_fs() is None for v in img.volumes())
    with pytest.raises(ImageError):
        open_image(str(tmp_path / "does-not-exist.E01"))


def test_truncated_raw_reports_offsets(fx, tmp_path):
    src = fx("synth_mbr.raw")
    p = tmp_path / "trunc.raw"
    with open(src, "rb") as f:
        p.write_bytes(f.read(20 * 1024 * 1024 + 48 * 1024))   # cuts into the FAT16 data area (p5 starts at 20 MiB)
    img = open_image(str(p))
    vols = {v.id: v for v in img.volumes()}
    assert vols["p1"].fs_type == "ntfs"
    assert vols["p5"].size == 48 * 1024     # clipped to the end of media
    found_error = False
    try:
        for e in vols["p5"].open_fs().walk():
            if e.virtual and e.note:
                found_error = True
                continue
            if not e.is_dir:
                try:
                    e.open().read()
                except ImageReadError as ex:
                    assert ex.offset is not None
                    found_error = True
    except ImageError as ex:
        found_error = True
        assert ex.offset is not None or ex.path
    assert found_error


# --------------------------------------------------------------------------------------------- volumes

def test_mbr_extended_and_gpt(fx):
    import pyvsgpt
    vols = open_image(fx("mbr.raw")).volumes()
    assert [(v.id, v.scheme, v.fs_type) for v in vols] == [("p1", "mbr", "ext"), ("p5", "mbr", "ext")]
    vols = open_image(fx("gpt.raw")).volumes()
    assert [v.id for v in vols] == ["p1", "p2"] and all(v.scheme == "gpt" for v in vols)
    g = pyvsgpt.volume()
    g.open(fx("gpt.raw"))
    lib = [(g.get_partition(i).volume_offset, g.get_partition(i).size) for i in range(g.number_of_partitions)]
    assert [(v.offset, v.size) for v in vols] == lib
    assert vols[0].type == "0fc63daf-8483-4772-8e79-3d69d8477de4" and vols[0].guid
    nested = open_image(fx("gpt_in_mbr.raw")).volumes()
    assert nested[0].id == "p1.1" and nested[0].scheme == "gpt"


def test_synthetic_mbr_layout(fx, truth):
    t = truth["synth_mbr.raw"]
    vols = open_image(fx("synth_mbr.raw")).volumes()
    assert {v.id: v.fs_type for v in vols} == t["fs"]
    parts = [p for p in t["layout"]["partitions"] if p["type"] not in ("f", "5")]
    assert [(v.offset, v.size) for v in vols] == [(p["start"] * 512, p["size"] * 512) for p in parts]
    assert [v.display_name for v in vols][:2] == ["Partition 1 (NTFS)", "Partition 2 (ext)"]
    assert next(v for v in vols if v.id == "p7").label == "SYNTHFAT12"
    gv = open_image(fx("synth_gpt_fat32.raw")).volumes()
    assert gv[0].label == "Synth data" and gv[0].type == "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"


def test_vss_stores_as_volumes(fx):
    img = open_image(fx("vss.raw"))
    assert [v.id for v in img.volumes()] == ["p1"]
    vols = img.volumes(include_vss=True)
    assert [v.id for v in vols] == ["p1", "vss1", "vss2"]
    for v in vols[1:]:
        assert v.scheme == "vss" and v.fs_type == "ntfs" and v.parent == "p1" and v.offset is None
        assert v.info["created"] and v.display_name.startswith(f"VSS {v.id[3:]} (NTFS 20")
        paths = {e.path for e in v.open_fs().walk()}
        assert "/$MFT" in paths
    live = {e.path for e in vols[0].open_fs().walk()}
    snaps = [{e.path for e in v.open_fs().walk()} for v in vols[1:]]
    assert any(s != live for s in snaps)


def test_bitlocker_locked_and_unlocked(fx):
    v = open_image(fx("bdetogo_reduced.raw")).volumes()[0]
    assert v.encrypted == "bitlocker" and not v.unlocked and v.open_fs() is None
    assert "no recovery key" in v.error and "locked" in v.display_name
    v = open_image(fx("bdetogo_reduced.raw"), bitlocker_keys=["111111-111111-111111-111111-111111-111111-111111-111111",
                                                               "wrong"]).volumes()[0]
    assert not v.unlocked and "none of the 2" in v.error
    prot = {p["type"] for p in v.info["encryption"]["key_protectors"]}
    assert prot == {"password", "recovery password"}
    v = open_image(fx("bdetogo_reduced.raw"), bitlocker_keys=["bde-TEST"]).volumes()[0]
    assert v.unlocked and v.fs_type == "fat" and v.info["encryption"]["unlocked_with"] == "password"
    ents = {e.path: e for e in v.open_fs().walk()}
    assert _sha(ents["/passwords.txt"].open().read()) == PASSWORDS_SHA
    assert ents["/a_directory/a_file"].open().read() == A_FILE


def test_luks(fx):
    v = open_image(fx("luks1.raw")).volumes()[0]
    assert v.encrypted == "luks" and not v.unlocked
    v = open_image(fx("luks1.raw"), passwords=["nope", "luksde-TEST"]).volumes()[0]
    assert v.unlocked and v.fs_type == "ext"
    ents = {e.path: e for e in v.open_fs().walk()}
    assert set(ents) == EXT2_TREE and _sha(ents["/passwords.txt"].open().read()) == PASSWORDS_SHA


def test_hfs_and_apfs(fx):
    v, fs, ents = _walk(open_image(fx("hfsplus.raw")))
    assert v.fs_type == "hfs"
    by = {e.path: e for e in ents}
    assert _sha(by["/passwords.txt"].open().read()) == PASSWORDS_SHA
    rf = by["/a_directory/a_resourcefork"]
    assert rf.streams == ["rsrc"] and rf.open("rsrc").read()
    assert 1.6e9 < by["/passwords.txt"].times["modified"] < 1.7e9
    v, fs, ents = _walk(open_image(fx("apfs.raw")))
    assert v.fs_type == "apfs" and fs.experimental and v.label == "apfs_test"
    by = {e.path: e for e in ents}
    assert _sha(by["/passwords.txt"].open().read()) == PASSWORDS_SHA
    assert by["/a_directory/a_file"].open().read() == A_FILE


# --------------------------------------------------------------------------------------------- file systems vs truth

def _check_truth(fs, ents, expected, tol):
    by = {e.path: e for e in ents}
    for t in expected:
        if "*" in t["path"]:
            prefix = t["path"].split("*")[0]
            matches = [e for p, e in by.items() if p.startswith(prefix)]
            assert matches, t["path"]
            e = matches[0]
        else:
            assert t["path"] in by, (t["path"], sorted(by))
            e = by[t["path"]]
        assert e.is_dir == t["is_dir"], t["path"]
        assert e.deleted == t["deleted"] and e.allocated == (not t["deleted"]), t["path"]
        assert e.orphan == t.get("orphan", False), t["path"]
        if t["orphan"]:
            assert e.path.startswith("/" + ORPHAN_DIR + "/")
        if not t["is_dir"]:
            assert e.size == t["size"], t["path"]
            if t.get("sha256"):
                assert _sha(e.open().read()) == t["sha256"], t["path"]
        for name, digest in t.get("streams", {}).items():
            assert name in e.streams
            assert _sha(e.open(name).read()) == digest
        if t.get("mtime") is not None and not t["deleted"] and not t["is_dir"]:  # deletions touch dir mtimes
            assert abs(e.times["modified"] - t["mtime"]) <= tol, (t["path"], e.times)
        if "resident" in t:
            assert e.resident == t["resident"]
        if "link_target" in t:
            assert e.link_target == t["link_target"]
    paths = [e.path for e in ents]
    assert len(paths) == len(set(paths)), "paths must be unique"


@pytest.mark.parametrize("image,vid,tol", [("synth_mbr.raw", "p1", 0), ("synth_mbr.raw", "p2", 0),
                                           ("synth_mbr.raw", "p5", 2), ("synth_mbr.raw", "p6", 2),
                                           ("synth_mbr.raw", "p7", 2), ("synth_gpt_fat32.raw", "p1", 2),
                                           ("synth_mbr.E01", "p1", 0)])
def test_synthetic_ground_truth(fx, truth, image, vid, tol):
    key = "synth_mbr.raw" if image.endswith(".E01") else image
    v, fs, ents = _walk(open_image(fx(image)), vid)
    _check_truth(fs, ents, truth[key]["volumes"][vid], tol)
    live = [e.path for e in fs.walk(include_deleted=False)]
    assert not any(e.deleted for e in fs.walk(include_deleted=False))
    assert len(live) < len(ents)


def test_ntfs_details(fx):
    v, fs, ents = _walk(open_image(fx("synth_mbr.raw")), "p1")
    by = {e.path: e for e in ents}
    notes = by["/Users/Ravi/Documents/notes.txt"]
    assert notes.ids["mft_entry"] >= 64 and notes.ids["mft_sequence"] >= 1 and notes.ids["parent_ref"] >= 64
    assert notes.times["fn_created"] and notes.times["created"] and notes.times["changed"]
    assert notes.owner_sid and notes.owner_sid.startswith("S-1-")
    assert by["/Users/Ravi/small.txt"].resident and not by["/Users/Ravi/Documents/report.docx"].resident
    assert by["/$MFT"].size > 0 and by["/$Extend"].is_dir
    child = by["/Users/Ravi/OldDir/child.txt"]
    assert child.deleted and child.ids["parent_ref"] == by["/Users/Ravi/OldDir"].ids["mft_entry"]
    assert by["/" + ORPHAN_DIR].virtual and by["/" + ORPHAN_DIR].is_dir
    # deleted entries come after the live tree; deleted folders before their children
    order = [e.path for e in ents]
    assert order.index("/Users/Ravi/OldDir") < order.index("/Users/Ravi/OldDir/child.txt")
    assert order.index("/" + ORPHAN_DIR) < order.index(f"/{ORPHAN_DIR}/orphan_me.txt")


def test_fat_crosscheck_with_libfsfat(fx):
    import pyfsfat
    for name, vid in (("fat12.raw", None), ("synth_mbr.raw", "p5"), ("synth_mbr.raw", "p7"),
                      ("synth_gpt_fat32.raw", "p1")):
        img = open_image(fx(name))
        v, fs, ents = _walk(img, vid)
        ours = {e.path: (e.is_dir, e.size, e.open().read() if not e.is_dir else None) for e in ents if not e.deleted}
        lib = {}
        vol = pyfsfat.volume()
        with open(fx(name), "rb") as f:
            f.seek(v.offset)
            from analyser.image._io import LibyalFileObject
            vol.open_file_object(LibyalFileObject(v.source))

            def rec(d, p):
                for i in range(d.number_of_sub_file_entries):
                    s = d.get_sub_file_entry(i)
                    path = (p.rstrip("/") + "/" + s.name)
                    isdir = bool(s.file_attribute_flags & 0x10)
                    lib[path] = (isdir, 0 if isdir else s.size, None if isdir else s.read_buffer(s.size))
                    if isdir:
                        rec(s, path)
            rec(vol.root_directory, "/")
        assert ours == lib, name


def test_ext_deleted_inode_and_ids(fx):
    v, fs, ents = _walk(open_image(fx("synth_mbr.raw")), "p2")
    by = {e.path: e for e in ents}
    a = by["/home/ravi/a.txt"]
    assert a.ids["inode"] and a.ids["parent_ref"] == by["/home/ravi"].ids["inode"] and a.extra["mode"] & 0o100000
    orph = [e for e in ents if e.deleted]
    assert orph and all(e.orphan and e.extra.get("deleted_time") for e in orph)
    assert fs.info["variant"] == "ext4"


# --------------------------------------------------------------------------------------------- unallocated

def test_unallocated_ranges(fx):
    img = open_image(fx("synth_mbr.raw"))
    for v in img.volumes():
        fs = v.open_fs()
        runs = list(fs.unallocated_ranges())
        assert runs, v.id
        last = -1
        for off, ln in runs:
            assert off > last and ln > 0 and off + ln <= v.size
            last = off + ln
    # the first cluster of a deleted FAT file is unallocated
    fs = next(v for v in img.volumes() if v.id == "p5").open_fs()
    gone = next(e for e in fs.walk() if e.path == "/_ONE.TXT")
    off = fs.cluster_offset(gone.ids["first_cluster"])
    assert any(o <= off < o + n for o, n in fs.unallocated_ranges())


# --------------------------------------------------------------------------------------------- locators

def _read_locator(args):
    loc, keys = args
    if keys:
        set_default_keys(loc["image"], bitlocker_keys=keys)
    with open_locator(loc) as f:
        return hashlib.sha256(f.read()).hexdigest()


def test_locator_in_worker_process(fx):
    img = open_image(fx("synth_mbr.E01"))
    want, locs = {}, []
    for v in img.volumes():
        for e in v.open_fs().walk():
            if not e.is_dir and not e.virtual and e.size:
                locs.append((pickle.loads(pickle.dumps(e.locator)), None))
                want[len(locs) - 1] = _sha(e.open().read())
                for s in e.streams:
                    locs.append((e.locator_for(s), None))
                    want[len(locs) - 1] = _sha(e.open(s).read())
    json.dumps([loc for loc, _ in locs])  # JSON-able too
    bde = open_image(fx("bdetogo_reduced.raw"), bitlocker_keys=["bde-TEST"])
    e = next(x for x in bde.volumes()[0].open_fs().walk() if x.path == "/passwords.txt")
    locs.append((e.locator, ["bde-TEST"]))
    want[len(locs) - 1] = PASSWORDS_SHA
    assert "bde-TEST" not in json.dumps(e.locator)
    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(2) as pool:
        got = pool.map(_read_locator, locs)
    assert got == [want[i] for i in range(len(locs))]


# --------------------------------------------------------------------------------------------- streaming

def make_fat32(path: str, ndirs: int, files_per_dir: int) -> int:
    """Minimal FAT32 image: ndirs folders, each with files_per_dir empty files (8.3 names). Returns entry count."""
    bps, spc = 512, 8
    cs = bps * spc
    per_cluster = cs // 32
    dir_clusters = -(-(files_per_dir + 2) // per_cluster)
    root_clusters = -(-ndirs // per_cluster) or 1
    nclusters = root_clusters + ndirs * dir_clusters + 16
    fatsz = -(-((nclusters + 2) * 4) // bps)
    reserved = 32
    total = reserved + 2 * fatsz + nclusters * spc
    total = max(total, reserved + 2 * fatsz + 65600 * spc)
    bs = bytearray(512)
    bs[0:3] = b"\xEB\x58\x90"
    bs[3:11] = b"MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", bs, 11, bps, spc, reserved, 2, 0, 0, 0xF8, 0, 63, 255, 0, total)
    struct.pack_into("<IHHI", bs, 36, fatsz, 0, 0, 2)
    bs[82:90] = b"FAT32   "
    bs[510:512] = b"\x55\xaa"
    fat = bytearray(fatsz * bps)
    struct.pack_into("<II", fat, 0, 0x0FFFFFF8, 0x0FFFFFFF)
    heap = reserved + 2 * fatsz
    with open(path, "wb") as f:
        f.truncate(total * bps)
        f.write(bs)

        def chain(first, n):
            for i in range(n):
                struct.pack_into("<I", fat, (first + i) * 4, first + i + 1 if i < n - 1 else 0x0FFFFFFF)

        def ent(name, attr, clus):
            e = bytearray(32)
            e[0:11] = name
            e[11] = attr
            struct.pack_into("<HH", e, 20, clus >> 16, 0)
            struct.pack_into("<H", e, 26, clus & 0xFFFF)
            return e
        chain(2, root_clusters)
        root = bytearray()
        nxt = 2 + root_clusters
        for d in range(ndirs):
            first = nxt
            nxt += dir_clusters
            chain(first, dir_clusters)
            root += ent(b"D%07d   " % d, 0x10, first)
            data = ent(b".          ", 0x10, first) + ent(b"..         ", 0x10, 0)
            for i in range(files_per_dir):
                data += ent(b"F%07dTXT" % i, 0x20, 0)
            f.seek((heap + (first - 2) * spc) * bps)
            f.write(data)
        f.seek(heap * bps)
        f.write(root)
        for k in range(2):
            f.seek((reserved + k * fatsz) * bps)
            f.write(fat)
    return ndirs * (files_per_dir + 1)


def test_walk_streams_with_flat_memory(tmp_path):
    peaks = []
    for nd, nf in ((20, 500), (100, 1000)):
        p = str(tmp_path / f"many_{nd}.raw")
        expected = make_fat32(p, nd, nf)
        fs = open_image(p).volumes()[0].open_fs()
        tracemalloc.start()
        n = sum(1 for _ in fs.walk())
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
        assert n == expected
    # 10x more entries must not mean (anywhere near) 10x more memory
    assert peaks[1] < peaks[0] * 3 + 2_000_000, peaks
