"""Volume systems: Linux md RAID, LVM2, Windows dynamic disks (LDM), Storage Spaces detection, VeraCrypt /
TrueCrypt, hardware-RAID parameter reconstruction and multi-image array evidence (docs/validation/volume-systems.md).

All images are synthetic (tests/volsys_builders.py) except dfVFS lvm.raw (Apache-2.0). Where a reference tool is
available in the environment it is used as an independent cross-check (mdadm --examine, cryptsetup tcryptDump,
libvslvm); those checks are skipped when the tool is missing.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import volsys_builders as B  # noqa: E402

from analyser.image import arrays, open_image, open_locator, raidmap, set_default_keys, veracrypt  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images", "dfvfs")
FILES = B.sample_files("vsys")
FS = B.fat16(FILES)


@pytest.fixture(autouse=True)
def _fast_kdf(monkeypatch):
    """The synthetic VeraCrypt volumes use PBKDF2-SHA512/SHA-256 with a small PIM; skip the other (slow) KDFs."""
    monkeypatch.setattr(veracrypt, "ENABLED_PRFS", ("sha512", "sha256"))
    veracrypt._CACHE.clear()


def _write(tmp_path, name: str, data: bytes) -> str:
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def _files(v) -> dict[str, bytes] | None:
    fs = v.open_fs()
    if fs is None:
        return None
    return {e.name: e.open().read() for e in fs.walk() if not e.is_dir and not e.virtual}


def _array(tmp_path, name: str, desc: dict) -> str:
    return arrays.write(str(tmp_path / f"{name}{arrays.EXT}"), desc)


# =========================================================================================== md RAID

@pytest.mark.parametrize("level,n", [("0", 3), ("1", 2), ("5", 3), ("5", 4), ("10", 4)])
def test_md_array_from_member_images_any_order(tmp_path, level, n):
    mem, _ = B.md_array(level, FS, n, chunk=65536, seed=f"md{level}{n}")
    paths = [_write(tmp_path, f"m{k}.raw", m) for k, m in enumerate(mem)]
    desc = _array(tmp_path, "a", {"name": "srv", "kind": "auto", "members": [{"image": p} for p in reversed(paths)]})
    with open_image(desc) as img:
        assert img.format == "array"
        acq = img.acquisition()
        assert acq["array"]["level"] == level and acq["array"]["metadata_version"] == "1.2"
        assert len(acq["members"]) == n
        (v,) = img.volumes()
        assert _files(v) == FILES
        assert img.read(0, len(FS)) == FS


@pytest.mark.parametrize("missing", [0, 1, 2])
def test_md_raid5_degraded_each_member(tmp_path, missing):
    mem, _ = B.md_array("5", FS, 3, chunk=16384, seed="deg")
    present = [_write(tmp_path, f"m{k}.raw", m) for k, m in enumerate(mem) if k != missing]
    desc = _array(tmp_path, "d", {"kind": "md", "members": [{"image": p} for p in present]})
    with open_image(desc) as img:
        rep = img.acquisition()["array"]
        assert rep["missing_roles"] == [missing] and rep["degraded"]
        assert img.read(0, len(FS)) == FS
        assert _files(img.volumes()[0]) == FILES


def test_md_090_superblock_and_layouts(tmp_path):
    for layout in (0, 1, 2, 3):
        mem, _ = B.md_array("5", FS, 3, chunk=65536, layout=layout, seed=f"lay{layout}")
        paths = [_write(tmp_path, f"l{layout}_{k}.raw", m) for k, m in enumerate(mem)]
        with open_image(_array(tmp_path, f"l{layout}", {"kind": "md", "members": [{"image": p} for p in paths]})) as img:
            assert img.read(0, len(FS)) == FS, layout
    mem, _ = B.md_array("5", FS, 3, chunk=65536, version="0.90", seed="v090")
    paths = [_write(tmp_path, f"o{k}.raw", m) for k, m in enumerate(mem)]
    with open_image(_array(tmp_path, "o", {"kind": "md", "members": [{"image": p} for p in paths[1:]]})) as img:
        rep = img.acquisition()["array"]
        assert rep["metadata_version"] == "0.90" and rep["checksum_ok"] and rep["missing_roles"] == [0]
        assert _files(img.volumes()[0]) == FILES


def test_md_too_many_missing_is_refused(tmp_path):
    mem, _ = B.md_array("5", FS, 3, seed="x")
    p = _write(tmp_path, "only.raw", mem[0])
    from analyser.image import ImageError
    with pytest.raises(ImageError):
        open_image(_array(tmp_path, "x", {"kind": "md", "members": [{"image": p}, {"image": None}]}))


def test_md_raid1_member_in_single_disk_image(tmp_path):
    """A RAID-1 member partition (0xFD) inside one disk image is readable on its own (degraded mirror)."""
    mem, uid = B.md_array("1", FS, 2, seed="r1")
    disk = B.mbr([(0xFD, 2048, len(mem[0]) // 512)], 2048 * 512 + len(mem[0]))
    disk[2048 * 512:] = mem[0]
    with open_image(_write(tmp_path, "disk.raw", bytes(disk))) as img:
        vols = img.volumes()
        assert [v.id for v in vols] == ["p1", "p1.md1"]
        assert vols[0].info["volume_system"]["type"] == "md_member"
        assert "md RAID member" in vols[0].display_name
        child = vols[1]
        assert child.display_name.startswith("md synth:0 RAID-1 degraded")
        assert _files(child) == FILES
        # locator round trip (the id must be stable across re-discovery)
        fs = child.open_fs()
        e = next(x for x in fs.walk() if not x.is_dir)
        assert open_locator(e.locator).read() == FILES[e.name]


def test_md_raid5_member_alone_explains(tmp_path):
    mem, _ = B.md_array("5", FS, 3, seed="alone")
    with open_image(_write(tmp_path, "m.raw", mem[1])) as img:
        (v,) = img.volumes()
        assert v.fs_type is None and "Add the other member images" in v.error


@pytest.mark.skipif(not shutil.which("mdadm"), reason="mdadm not installed")
def test_md_superblocks_cross_check_with_mdadm(tmp_path):
    for version in ("1.2", "0.90"):
        mem, _ = B.md_array("5", FS, 3, seed="mdadm" + version, version=version)
        p = _write(tmp_path, f"x{version}.raw", mem[1])
        out = subprocess.run(["mdadm", "--examine", p], capture_output=True, text=True).stdout
        assert "raid5" in out and "correct" in out and "left-symmetric" in out, out


# =========================================================================================== LVM2

def _lvm_meta(u1: str, u2: str) -> str:
    return f'''vg0 {{
id = "{B.dash(B.lvm_uuid('vg'))}"
seqno = 3
format = "lvm2"
status = ["RESIZEABLE", "READ", "WRITE"]
extent_size = 2048
physical_volumes {{
pv0 {{
id = "{B.dash(u1)}"
device = "/dev/sda2"
pe_start = 2048
pe_count = 19
}}
pv1 {{
id = "{B.dash(u2)}"
device = "/dev/sdb1"
pe_start = 2048
pe_count = 19
}}
}}
logical_volumes {{
root {{
id = "{B.dash(B.lvm_uuid('root'))}"
status = ["READ", "WRITE", "VISIBLE"]
creation_host = "synth"
creation_time = 1700000000 # comment
segment_count = 2
segment1 {{
start_extent = 0
extent_count = 3
type = "striped"
stripe_count = 1
stripes = [
"pv0", 5
]
}}
segment2 {{
start_extent = 3
extent_count = 1
type = "striped"
stripe_count = 1
stripes = [
"pv0", 1
]
}}
}}
data {{
id = "{B.dash(B.lvm_uuid('data'))}"
status = ["READ", "WRITE", "VISIBLE"]
segment_count = 1
segment1 {{
start_extent = 0
extent_count = 4
type = "striped"
stripe_count = 2
stripe_size = 128
stripes = [
"pv0", 10,
"pv1", 0
]
}}
}}
pool {{
id = "{B.dash(B.lvm_uuid('pool'))}"
status = ["READ", "WRITE", "VISIBLE"]
segment_count = 1
segment1 {{
start_extent = 0
extent_count = 1
type = "thin-pool"
metadata = "pool_tmeta"
pool = "pool_tdata"
}}
}}
}}
}}
contents = "Text Format Volume Group"
version = 1
'''


@pytest.fixture
def lvm_pair(tmp_path):
    fa, fb = B.sample_files("root"), B.sample_files("data")
    fsa, fsb = B.fat16(fa, label="ROOT"), B.fat16(fb, label="DATA")
    u1, u2 = B.lvm_uuid("pv1"), B.lvm_uuid("pv2")
    meta = _lvm_meta(u1, u2)
    ext, pe0, size = 1 << 20, 2048 * 512, 20 << 20
    pv1, pv2 = B.lvm_pv(size, u1, meta), B.lvm_pv(size, u2, meta)
    for le, pe in ((0, 5), (1, 6), (2, 7), (3, 1)):
        pv1[pe0 + pe * ext:pe0 + (pe + 1) * ext] = fsa[le * ext:(le + 1) * ext]
    m = B.raid_split("0", fsb, 2, 65536)
    pv1[pe0 + 10 * ext:pe0 + 10 * ext + len(m[0])] = m[0]
    pv2[pe0:pe0 + len(m[1])] = m[1]
    disk = B.mbr([(0x8E, 2048, size // 512)], size + 2048 * 512)
    disk[2048 * 512:] = pv1
    return _write(tmp_path, "lvm1.raw", bytes(disk)), _write(tmp_path, "lvm2.raw", bytes(pv2)), fa, fb


def test_lvm_single_disk(lvm_pair):
    d1, _d2, fa, _fb = lvm_pair
    with open_image(d1) as img:
        vols = {v.id: v for v in img.volumes()}
        assert list(vols) == ["p1", "p1.lv1", "p1.lv2", "p1.lv3"]
        assert vols["p1"].display_name == "Partition 1 (LVM physical volume)"
        root = vols["p1.lv3"]
        assert root.display_name == "LVM vg0-root (FAT)"
        assert _files(root) == fa        # two segments, second one placed BEFORE the first on the PV
        assert root.info["volume_system"]["logical_volume"]["creation_host"] == "synth"
        assert "not present in this evidence" in vols["p1.lv1"].error and "sdb1" in vols["p1.lv1"].error
        assert "thin pool" in vols["p1.lv2"].error


def test_lvm_volume_group_across_two_images(tmp_path, lvm_pair):
    d1, d2, fa, fb = lvm_pair
    desc = _array(tmp_path, "vg", {"kind": "auto", "members": [{"image": d2}, {"image": d1, "offset": 2048 * 512,
                                                                                  "volume": "p1"}]})
    with open_image(desc) as img:
        assert img.acquisition()["array_kind"] == "lvm"
        vols = {v.display_name: v for v in img.volumes()}
        assert _files(vols["LVM vg0-data (FAT)"]) == fb       # striped over both PVs
        assert _files(vols["LVM vg0-root (FAT)"]) == fa
        v = vols["LVM vg0-data (FAT)"]
        e = next(x for x in v.open_fs().walk() if not x.is_dir)
        assert open_locator(e.locator).read() == fb[e.name]


@pytest.fixture(scope="module")
def dfvfs_lvm(tmp_path_factory):
    p = tmp_path_factory.mktemp("lvm") / "lvm.raw"
    with gzip.open(os.path.join(FIX, "lvm.raw.gz"), "rb") as g:
        p.write_bytes(g.read())
    return str(p)


def test_lvm_dfvfs_fixture(dfvfs_lvm):
    with open_image(dfvfs_lvm) as img:
        vols = img.volumes()
        lvs = [v for v in vols if v.scheme == "lvm"]
        assert [v.label for v in lvs] == ["test_logical_volume1", "test_logical_volume2"]
        assert lvs[0].fs_type == "ext" and lvs[0].size == 4 << 20
        assert lvs[0].info["volume_system"]["vg_name"] == "test_volume_group"
        assert lvs[0].info["volume_system"]["metadata_crc_ok"] is True


def test_lvm_cross_check_with_libvslvm(dfvfs_lvm):
    pyvslvm = pytest.importorskip("pyvslvm")
    h = pyvslvm.handle()
    h.open(dfvfs_lvm)
    h.open_physical_volume_files([dfvfs_lvm])
    vg = h.get_volume_group()
    theirs = {}
    for i in range(vg.number_of_logical_volumes):
        lv = vg.get_logical_volume(i)
        theirs[lv.name] = (lv.size, lv.read_buffer_at_offset(65536, 0))
    with open_image(dfvfs_lvm) as img:
        ours = {v.label: (v.size, v.read(0, 65536)) for v in img.volumes() if v.scheme == "lvm"}
    assert ours == theirs


# =========================================================================================== Windows LDM

@pytest.fixture(scope="module")
def ldm_disks(tmp_path_factory):
    d = tmp_path_factory.mktemp("ldm")
    files = {k: B.sample_files("ldm" + k) for k in ("simple", "spanned", "striped", "mirrored", "raid5")}
    vols = {f"Vol{k}": (k, B.fat16(v, label=k.upper()[:11])) for k, v in files.items()}
    disks, _ = B.ldm_set(vols)
    paths = []
    for i, dk in enumerate(disks):
        p = d / f"dyn{i}.raw"
        p.write_bytes(bytes(dk))
        paths.append(str(p))
    return paths, files


def test_ldm_single_disk(ldm_disks):
    paths, files = ldm_disks
    with open_image(paths[0]) as img:
        vols = {v.id: v for v in img.volumes()}
        assert vols["p1"].fs_type is None and vols["p1"].info["fs_at_partition_start"] == "fat"
        assert vols["p1"].info["volume_system"]["disk_group"] == "SynthDg0"
        assert _files(vols["p1.dyn1"]) == files["simple"]
        assert _files(vols["p1.dyn4"]) == files["mirrored"]           # one half of a mirror is enough
        assert vols["p1.dyn2"].fs_type is None and "Disk2" in vols["p1.dyn2"].error
        assert "missing" in vols["p1.dyn5"].error


def test_ldm_disk_group_array(tmp_path, ldm_disks):
    paths, files = ldm_disks
    with open_image(_array(tmp_path, "dg", {"kind": "auto", "members": [{"image": p} for p in reversed(paths)]})) as img:
        got = {v.label: _files(v) for v in img.volumes() if v.scheme == "ldm"}
    assert got == {f"Vol{k}": v for k, v in files.items()}
    # RAID-5 with one disk missing is rebuilt from parity
    with open_image(_array(tmp_path, "dg2", {"kind": "ldm", "members": [{"image": paths[0]}, {"image": paths[2]}]})) as img:
        vols = {v.label: v for v in img.volumes()}
        assert _files(vols["Volraid5"]) == files["raid5"] and vols["Volraid5"].info["volume_system"]["degraded"]
        assert vols["Volstriped"].fs_type is None


# =========================================================================================== Storage Spaces

def test_storage_spaces_pool_member_is_reported():
    from analyser.image import storagespaces

    class S:
        size = 4 << 20

        def read_at(self, o, n):
            b = bytearray(n)
            if o == 0:
                b[0x1000:0x1007] = b"SPACEDB"
                b[0x2000:0x2004] = b"SDBC"
            return bytes(b)
    r = storagespaces.probe(S(), storagespaces.GPT_TYPE)
    assert r["type"] == "storage_spaces" and not r["reconstructed"] and r["spacedb_offset"] == 0x1000
    assert storagespaces.probe(S(), None)["sdbc_records"] == 1


# =========================================================================================== VeraCrypt

def _vc_disk(tmp_path, name, vol):
    disk = B.mbr([(0x07, 2048, len(vol) // 512)], 2048 * 512 + len(vol))
    disk[2048 * 512:] = vol
    return _write(tmp_path, name, bytes(disk))


def test_veracrypt_detect_and_decrypt(tmp_path):
    path = _vc_disk(tmp_path, "vc.raw", B.veracrypt_volume(FS, "Secret#1", pim=1, seed="vc1"))
    with open_image(path) as img:
        (v,) = img.volumes()
        assert v.fs_type is None and v.info["container_label"] == "possibly encrypted"
        assert "cannot be proven without the password" in v.error
        assert min(v.info["possibly_encrypted"]["entropy_bits_per_byte"]) > 7.99
    with open_image(path, passwords=["wrong", "Secret#1|pim=1"]) as img:
        (v,) = img.volumes()
        assert v.encrypted == "veracrypt" and v.unlocked
        enc = v.info["encryption"]
        assert enc["format"] == "VeraCrypt" and enc["kdf"] == "PBKDF2-HMAC-SHA512" and enc["header_cipher"] == "aes"
        assert enc["header_location"] == "normal" and v.display_name == "Partition 1 (FAT)"
        assert _files(v) == FILES
        e = next(x for x in v.open_fs().walk() if not x.is_dir)
        set_default_keys(path, passwords=["Secret#1|pim=1"])
        assert open_locator(e.locator).read() == FILES[e.name]
    with open_image(path, passwords=["nope|pim=1"]) as img:
        (v,) = img.volumes()
        assert not v.encrypted and "None of the 1 case password" in v.error


def test_veracrypt_camellia_keyfiles_hidden_backup(tmp_path):
    kf = _write(tmp_path, "key.jpg", B.prng("kf", 4000))
    cases = [
        (B.veracrypt_volume(FS, "pw", pim=2, cipher="camellia", seed="cam"), ["pw|pim=2"], FILES, "normal"),
        (B.veracrypt_volume(FS, "pw", pim=2, keyfiles=[kf], seed="kf"), [f"pw|pim=2|keyfiles={kf}"], FILES, "normal"),
    ]
    hfiles = B.sample_files("hid", 2)
    outer = B.fat16(B.sample_files("outer"), size=8 << 20)
    cases.append((B.veracrypt_volume(outer, "outer", pim=1, hidden=B.fat16(hfiles), hidden_password="inner",
                                     seed="hid"), ["inner|pim=1"], hfiles, "hidden"))
    damaged = bytearray(B.veracrypt_volume(FS, "pw", pim=1, seed="bk"))
    damaged[0:512] = b"\0" * 512                  # wiped primary header -> backup header at the end is used
    cases.append((bytes(damaged), ["pw|pim=1"], FILES, "backup"))
    for i, (vol, pws, expect, loc) in enumerate(cases):
        with open_image(_vc_disk(tmp_path, f"c{i}.raw", vol), passwords=pws) as img:
            (v,) = img.volumes()
            assert v.unlocked and v.encrypted == "veracrypt", i
            assert v.info["encryption"]["header_location"] == loc
            assert _files(v) == expect, i


def test_veracrypt_system_encryption(tmp_path):
    for partial in (None, 1 << 20):
        path = _write(tmp_path, "sys.raw", B.veracrypt_system_disk(FS, "boot", pim=3, partial=partial))
        with open_image(path) as img:
            (v,) = img.volumes()
            assert "system encryption, locked" in v.display_name
        with open_image(path, passwords=["boot|pim=3"]) as img:
            (v,) = img.volumes()
            assert _files(v) == FILES
            se = img.volsys_info["system_encryption"]
            assert se["unlocked"] and se["system_encryption"] and se.get("partially_encrypted", False) == bool(partial)


def test_veracrypt_keyfile_pool_and_secret_syntax():
    assert veracrypt.parse_secret("a|b|pim=7|keyfiles=x,y") == {"password": "a|b", "pim": 7, "keyfiles": ["x", "y"]}
    assert veracrypt.apply_keyfiles(b"pw", []) == b"pw"
    mixed = veracrypt.apply_keyfiles(b"pw", [b"\x01\x02\x03"])
    assert len(mixed) == 64 and mixed != veracrypt.apply_keyfiles(b"pw", [b"\x01\x02\x04"])
    # pool additions commute: keyfile order does not matter (as in VeraCrypt)
    assert veracrypt.apply_keyfiles(b"pw", [b"a", b"bc"]) == veracrypt.apply_keyfiles(b"pw", [b"bc", b"a"])


@pytest.mark.skipif(not shutil.which("cryptsetup"), reason="cryptsetup not installed")
def test_veracrypt_headers_cross_check_with_cryptsetup(tmp_path):
    kf = _write(tmp_path, "k.bin", B.prng("kf2", 3000))
    for name, vol, pw, args in (
            ("a", B.veracrypt_volume(FS, "Secret#1", pim=1, seed="cs1"), "Secret#1", ["--veracrypt-pim", "1"]),
            ("k", B.veracrypt_volume(FS, "pw", pim=2, keyfiles=[kf], seed="cs2"), "pw",
             ["--veracrypt-pim", "2", "--key-file", kf])):
        p = _write(tmp_path, f"{name}.hc", vol)
        r = subprocess.run(["cryptsetup", "tcryptDump", "--veracrypt", *args, p], input=pw, capture_output=True,
                           text=True)
        assert "VERACRYPT header information" in r.stdout and "aes" in r.stdout, r.stdout + r.stderr


def test_random_partition_flagged_not_proven(tmp_path):
    path = _vc_disk(tmp_path, "rnd.raw", B.prng("random", 1 << 20))
    with open_image(path) as img:
        (v,) = img.volumes()
        assert v.info.get("possibly_encrypted") and v.fs_type is None
    zero = _vc_disk(tmp_path, "zero.raw", bytes(1 << 20))
    with open_image(zero) as img:
        assert not img.volumes()[0].info.get("possibly_encrypted")


# =========================================================================================== hardware RAID

class _Mem:
    def __init__(self, b):
        self.b, self.size = b, len(b)

    def read_at(self, o, n):
        return bytes(self.b[o:o + n])


def _hw_disk():
    vol = B.ext_like()
    disk = B.mbr([(0x83, 2048, len(vol) // 512)], 2048 * 512 + len(vol))
    disk[2048 * 512:] = vol
    return bytes(disk)


def test_hardware_raid_parameter_ranking():
    disk = _hw_disk()
    mem = [_Mem(m) for m in B.raid_split("5", disk, 3, 65536, "left-symmetric")]
    shuffled = [mem[2], mem[0], mem[1]]
    r = raidmap.test_parameters(shuffled, offsets=(0,))
    top = r["candidates"][0]
    assert r["unique"] and (top["level"], top["chunk"], top["layout"], top["order"]) == ("5", 65536, "left-symmetric",
                                                                                         [1, 2, 0])
    rs = raidmap.RaidSource("5", [shuffled[i] for i in top["order"]], 65536, layout="left-symmetric")
    assert rs.read_at(0, len(disk)) == disk
    again = raidmap.test_parameters(shuffled, offsets=(0,))
    assert again == r                                           # deterministic
    deg = raidmap.test_parameters([mem[0], None, mem[2]], levels=("5",), chunks=(65536,))
    assert deg["candidates"][0]["order"] == [0, 1, 2]


@pytest.mark.parametrize("level,layout", [("0", "left-symmetric"), ("5", "right-asymmetric"), ("10", "-"),
                                          ("1", "-")])
def test_hardware_raid_descriptor(tmp_path, level, layout):
    mem = B.raid_split(level, FS, 4 if level == "10" else 3 if level != "1" else 2, 32768,
                       layout if layout != "-" else "left-symmetric")
    off = 4096
    paths = [_write(tmp_path, f"h{k}.raw", bytes(off) + bytes(m)) for k, m in enumerate(mem)]
    members = [{"image": p} for p in paths]
    if level in ("5", "1", "10"):
        members[1] = {"image": None, "label": "failed disk"}
    desc = _array(tmp_path, "hw", {"kind": "raid", "members": members, "raid": {
        "level": level, "chunk": 32768, "layout": layout if layout != "-" else "left-symmetric", "start_offset": off}})
    with open_image(desc) as img:
        assert img.read(0, len(FS)) == FS
        assert _files(img.volumes()[0]) == FILES
        assert img.acquisition()["array"]["type"] == "raid"


# =========================================================================================== ingest + API

def test_ingest_lvm_disk_creates_lv_vpaths(tmp_path, lvm_pair):
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    from analyser.ingest import image_ingest as ii
    ii.set_engine(None)
    d1, _d2, fa, _fb = lvm_pair
    case = Case.create(str(tmp_path / "ws"), "LVM", examiner="t")
    cp = case.path
    ev, job = add_evidence(case, d1, "Linux server", None, {"workers": 0}, "t", kind="image")
    case.close()
    run_job(cp, job)
    import sqlite3
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    names = {r[0] for r in con.execute("SELECT vpath FROM items WHERE is_dir=0")}
    for n in fa:
        assert f"ev{ev}:/LVM vg0-root (FAT)/{n}" in names
    vols = json.loads(con.execute("SELECT volumes FROM evidence_image WHERE evidence_id=?", (ev,)).fetchone()[0])
    disp = {v.get("display") for v in vols}
    assert "LVM vg0-data (not reconstructed)" in disp and "Partition 1 (LVM physical volume)" in disp
    con.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    ws = tmp_path / "ws"
    ws.mkdir()
    app = create_app(str(ws))
    with TestClient(app) as c:
        yield c


def test_api_scan_group_and_create_descriptor(tmp_path, client):
    mem, uid = B.md_array("5", FS, 3, seed="api")
    paths = [_write(tmp_path, f"api{k}.raw", m) for k, m in enumerate(mem)]
    r = client.post("/api/process/arrays/scan", json={"paths": paths[:2]})
    assert r.status_code == 200, r.text
    (g,) = r.json()["groups"]
    assert g["kind"] == "md" and not g["complete"] and g["missing"] == [2] and "degraded" in g["note"]
    cid = client.post("/api/cases", json={"name": "Arrays"}).json()["id"]
    r = client.post(f"/api/cases/{cid}/process/arrays", json={**g["suggested_descriptor"], "name": "Server RAID"},
                    headers={"X-Examiner": "IO Sharma"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["path"].endswith("Server-RAID.caarray") and res["probe"]["format"] == "array"
    assert res["probe"]["volumes"][0]["fs_type"] == "fat"
    lst = client.get(f"/api/cases/{cid}/process/arrays").json()["arrays"]
    assert [a["name"] for a in lst] == ["Server RAID"]
    t = client.post("/api/process/arrays/test-raid", json={"members": [{"image": p, "offset": 1 << 20} for p in paths],
                                                           "levels": ["5"], "chunks": [65536]})
    assert t.status_code == 200 and t.json()["tried"] == 4 * 6
    assert client.post("/api/process/arrays/scan", json={"paths": []}).status_code == 400


def test_reader_edition_blocks_array_tools():
    from analyser import edition
    assert edition._READER_RE.match("/process/arrays/scan")
    assert edition._READER_RE.match("/cases/x/process/arrays")
