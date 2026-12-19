"""NTFS listing from sequential $MFT reads (analyser/image/filesystems/ntfs_mft.py) must produce exactly the
entries of the libfsntfs directory walk (ntfs.py walk_libfsntfs). Synthetic / public test images only."""
from __future__ import annotations

import gzip
import os
import shutil
import struct

import pytest

pyfsntfs = pytest.importorskip("pyfsntfs")

from analyser.image import open_image  # noqa: E402
from analyser.image.filesystems import ntfs_mft  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images")


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    d = tmp_path_factory.mktemp("ntfs_mft")
    for src, name in ((os.path.join(FIX, "dfvfs"), "ntfs.raw.gz"), (os.path.join(FIX, "dfvfs"), "vss.raw.gz"),
                      (FIX, "synth_mbr.raw.gz")):
        with gzip.open(os.path.join(src, name), "rb") as g, open(d / name[:-3], "wb") as o:
            shutil.copyfileobj(g, o)
    shutil.copy(os.path.join(FIX, "synth_mbr.E01"), d / "synth_mbr.E01")
    return lambda n: str(d / n)


def _entries(path: str, mode: str, monkeypatch) -> dict:
    monkeypatch.setenv("CA_NTFS_WALK", mode)
    out = {}
    img = open_image(path)
    infos = []
    for vol in img.volumes():
        if vol.fs_type != "ntfs":
            continue
        fs = vol.open_fs()
        for e in fs.walk(include_deleted=True):
            k = (vol.id, e.path)
            assert k not in out, f"duplicate path {k}"
            out[k] = e.to_dict()
        infos.append(dict(fs.info))
    return out, infos


def _same(old: dict, new: dict) -> None:
    assert set(old) == set(new)
    for k, a in old.items():
        b = new[k]
        for f, v in a.items():
            if f == "owner_sid" and v is None and b[f]:
                continue      # libfsntfs cannot read a non-resident $Secure:$SII index; the MFT walk resolves it
            assert v == b[f], (k, f, v, b[f])


@pytest.mark.parametrize("image", ["ntfs.raw", "vss.raw", "synth_mbr.raw", "synth_mbr.E01"])
def test_mft_walk_equals_libfsntfs_walk(fx, monkeypatch, image):
    old, _ = _entries(fx(image), "libfsntfs", monkeypatch)
    new, infos = _entries(fx(image), "mft", monkeypatch)
    assert old, "fixture has NTFS entries"
    _same(old, new)
    assert all(i.get("walk") == "mft" for i in infos)


def test_parents_before_children(fx, monkeypatch):
    monkeypatch.setenv("CA_NTFS_WALK", "mft")
    img = open_image(fx("synth_mbr.raw"))
    for vol in img.volumes():
        if vol.fs_type != "ntfs":
            continue
        seen = {"/"}
        for e in vol.open_fs().walk():
            parent = e.path.rsplit("/", 1)[0] or "/"
            if not e.deleted:
                assert parent in seen, e.path
            if e.is_dir:
                seen.add(e.path)


def test_owner_sid_from_secure_stream(fx, monkeypatch):
    """vss.raw (Windows-made) keeps descriptors in $Secure:$SDS with a non-resident $SII: hash-checked lookup."""
    new, _ = _entries(fx("vss.raw"), "mft", monkeypatch)
    sids = {v["owner_sid"] for v in new.values()}
    assert "S-1-5-18" in sids or "S-1-5-32-544" in sids


def test_whole_volume_fallback_when_mft_unreadable(fx, monkeypatch):
    old, _ = _entries(fx("ntfs.raw"), "libfsntfs", monkeypatch)

    def boom(*a, **k):
        raise ntfs_mft.MftParseError("synthetic failure")
    monkeypatch.setattr(ntfs_mft, "MftLayout", boom)
    new, infos = _entries(fx("ntfs.raw"), "mft", monkeypatch)
    assert old == new
    assert infos[0]["walk"].startswith("libfsntfs (MFT walk failed")


def test_mid_walk_failure_finishes_without_duplicates(fx, monkeypatch):
    old, _ = _entries(fx("synth_mbr.raw"), "libfsntfs", monkeypatch)
    orig = ntfs_mft.MftWalker._deleted

    def broken(self):
        raise RuntimeError("synthetic failure after the allocated entries")
        yield from orig(self)
    monkeypatch.setattr(ntfs_mft.MftWalker, "_deleted", broken)
    new, _ = _entries(fx("synth_mbr.raw"), "mft", monkeypatch)
    assert set(old) == set(new)


def test_fixup_mismatch_falls_back_per_record(fx, monkeypatch, tmp_path):
    """Damage one record's update sequence: that record is built with libfsntfs, everything else still matches."""
    src = fx("ntfs.raw")
    dst = tmp_path / "ntfs_torn.raw"
    shutil.copy(src, dst)
    img = open_image(str(dst))
    vol = img.volumes()[0]
    lay = ntfs_mft.MftLayout(vol.source.read_at)
    victim = None
    for r in ntfs_mft.iter_mft(vol.source):
        if r.in_use and r.mft >= 64 and r.fns and not r.is_dir:
            victim = r.mft
            break
    assert victim is not None
    off = lay.mft_lcn * lay.cluster_size + victim * lay.rec_size + (vol.offset or 0) + 510
    with open(dst, "r+b") as f:     # break the sector-1 fixup check word only (the data stays libfsntfs-readable)
        f.seek(off)
        b = f.read(2)
        f.seek(off)
        f.write(bytes([b[0] ^ 0xFF, b[1]]))
    rec = ntfs_mft.parse_record(lay.record_raw(victim), victim, lay.rec_size)
    assert rec.fallback == "fixup mismatch"
    old, _ = _entries(str(dst), "libfsntfs", monkeypatch)
    new, infos = _entries(str(dst), "mft", monkeypatch)
    _same(old, new)
    assert infos[0]["walk_stats"]["libfsntfs_records"].get("fixup mismatch", 0) >= 1


def test_parser_units():
    # data runs: 0x21 = 1-byte length, 2-byte offset
    assert ntfs_mft.decode_runs(bytes([0x21, 0x08, 0x00, 0x01, 0x11, 0x04, 0x10, 0x00]), 0, 8) == [(8, 256), (4, 272)]
    assert ntfs_mft.decode_runs(bytes([0x01, 0x05, 0x00]), 0, 3) == [(5, None)]           # sparse
    assert ntfs_mft.count_runs(bytes([0x21, 0x08, 0x00, 0x01, 0x00]), 0, 5) == 1
    sd = struct.pack("<IIII", 1, 2, 3, 4)
    h = 0
    for w in (1, 2, 3, 4):
        h = ((((h << 3) | (h >> 29)) & 0xFFFFFFFF) + w) & 0xFFFFFFFF
    assert ntfs_mft.sd_hash(sd) == h
    sub = "\\??\\C:\\x".encode("utf-16-le")
    body = struct.pack("<HHHHI", 0, len(sub), len(sub), 0, 0) + sub
    rp = struct.pack("<IHH", 0xA000000C, len(body), 0) + body
    assert ntfs_mft.reparse_link_target(rp) == "\\??\\C:\\x"
    assert ntfs_mft.reparse_link_target(struct.pack("<IHH", 0xA0000003, 0, 0) + bytes(8)) is None


def test_walk_mode_env(monkeypatch):
    monkeypatch.delenv("CA_NTFS_WALK", raising=False)
    assert ntfs_mft.walk_mode() == "mft"
    monkeypatch.setenv("CA_NTFS_WALK", "libfsntfs")
    assert ntfs_mft.walk_mode() == "libfsntfs"


# ------------------------------------------------------------------------------------- progress hook / cancel
def _ntfs_fs(path):
    img = open_image(path)
    return next(v for v in img.volumes() if v.fs_type == "ntfs").open_fs()


def test_progress_hook_called_during_pass1(fx, monkeypatch):
    """Pass 1 reads the whole $MFT before the first entry: the hook reports progress during it (here with 64 KiB
    blocks so the small fixture gives several blocks)."""
    monkeypatch.setenv("CA_NTFS_WALK", "mft")
    monkeypatch.setattr(ntfs_mft, "BLOCK_BYTES", 64 << 10)
    monkeypatch.setattr(ntfs_mft.MftWalker.__init__, "__defaults__", (64 << 10, 32 << 20))
    fs = _ntfs_fs(fx("synth_mbr.E01"))
    calls, yielded = [], [0]
    fs.on_walk_progress = lambda p: calls.append((p["phase"], p["records"], p["total"], yielded[0]))
    for _e in fs.walk(include_deleted=True):
        yielded[0] += 1
    assert yielded[0] and fs.info["walk"] == "mft"
    pass1 = [c for c in calls if c[0] == "Reading file table (MFT)" and c[3] == 0]
    assert len(pass1) >= 2, calls                          # before the first entry, one call per block
    assert [c[1] for c in pass1] == sorted(c[1] for c in pass1) and pass1[-1][1] == pass1[-1][2] > 0
    assert any(c[0] == "Listing files" for c in calls)


def test_cancel_from_hook_stops_walk_without_fallback(fx, monkeypatch):
    from analyser.ingest.job import Cancelled
    from analyser.image.filesystems import ntfs as ntfs_mod
    monkeypatch.setenv("CA_NTFS_WALK", "mft")
    fallback = []
    monkeypatch.setattr(ntfs_mod.NtfsFileSystem, "walk_libfsntfs",
                        lambda self, include_deleted=True: fallback.append(1) or iter(()))
    for when in ("Reading file table (MFT)", "Listing files"):     # during pass 1 and after entries came out
        fs = _ntfs_fs(fx("synth_mbr.raw"))

        def hook(p, when=when):
            if p["phase"] == when:
                raise Cancelled()
        fs.on_walk_progress = hook
        got = []
        with pytest.raises(Cancelled):
            for e in fs.walk(include_deleted=True):
                got.append(e.path)
        assert not fallback, "a cancel must not restart the listing with the libfsntfs walk"
        assert not str(fs.info.get("walk", "")).startswith("libfsntfs")
        if when == "Reading file table (MFT)":
            assert got == []


def test_walk_unchanged_with_and_without_hook(fx, monkeypatch):
    monkeypatch.setenv("CA_NTFS_WALK", "mft")
    for image in ("synth_mbr.raw", "ntfs.raw"):
        plain = [e.to_dict() for e in _ntfs_fs(fx(image)).walk(include_deleted=True)]
        fs = _ntfs_fs(fx(image))
        n = [0]
        fs.on_walk_progress = lambda p: n.__setitem__(0, n[0] + 1)
        hooked = [e.to_dict() for e in fs.walk(include_deleted=True)]
        assert plain == hooked and plain and n[0] >= 2
