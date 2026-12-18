"""APFS: built-in reader, snapshots, recovered objects, unallocated space (analyser/image/filesystems/apfs*.py).

Uses a hand-built synthetic container (tests/apfs_synth.py) and the dfvfs apfs.raw fixture (Apache-2.0, made by
Apple's newfs_apfs). The FileVault test downloads dfvfs' apfs_encrypted.dmg at test time (Apache-2.0) and is
skipped when offline.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
import sys
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import apfs_synth  # noqa: E402

from analyser.image import open_image, open_locator  # noqa: E402
from analyser.image.filesystems import apfs_raw as R  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "images", "dfvfs")


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    img, info = apfs_synth.build()
    p = tmp_path_factory.mktemp("apfs") / "synth_apfs.raw"
    p.write_bytes(img)
    return str(p), info


@pytest.fixture(params=["libfsapfs", "builtin"])
def mode(request, monkeypatch):
    if request.param == "builtin":
        monkeypatch.setitem(sys.modules, "pyfsapfs", None)
    elif not _have_libfsapfs():
        pytest.skip("libfsapfs-python not installed")
    return request.param


def _have_libfsapfs():
    try:
        import pyfsapfs  # noqa: F401
        return True
    except ImportError:
        return False


def _walk(path, **kw):
    v = open_image(path, **kw).volumes()[0]
    fs = v.open_fs()
    return v, fs, {e.path: e for e in fs.walk()}


C = apfs_synth.CONTENT


def test_live_tree(synth, mode):
    v, fs, ents = _walk(synth[0])
    assert v.fs_type == "apfs" and v.label == "Synthetic"
    assert fs.info["reader"] == ("libfsapfs" if mode == "libfsapfs" else "built-in")
    live = {p for p, e in ents.items() if not p.startswith("/[")}
    assert live == {"/Documents", "/Documents/secret.txt", "/photo.jpg", "/link", "/new.txt", "/static",
                    "/static/keep.txt"}
    assert ents["/Documents/secret.txt"].open().read() == C["secret_v2"]
    assert ents["/photo.jpg"].open().read() == C["photo"]
    assert ents["/link"].link_target == "Documents/secret.txt"
    assert ents["/new.txt"].times["modified"] == pytest.approx(apfs_synth.T0 / 1e9 + 5)
    assert not any(e.deleted for p, e in ents.items() if p in live)


def test_snapshot_virtual_root(synth, mode):
    _v, fs, ents = _walk(synth[0])
    assert fs.info["snapshots"] == [{"name": "snap-before", "xid": 3, "created": apfs_synth.T0 / 1e9 + 3}]
    base = "/[APFS snapshots]/snap-before (xid 3)"
    snap = {p[len(base):]: e for p, e in ents.items() if p.startswith(base + "/")}
    assert set(snap) == {"/Documents", "/Documents/secret.txt", "/old_deleted.doc", "/photo.jpg", "/link",
                         "/static", "/static/keep.txt"}
    assert snap["/Documents/secret.txt"].open().read() == C["secret_v1"]     # the older version
    assert snap["/old_deleted.doc"].open().read() == C["old_deleted"]
    assert snap["/old_deleted.doc"].extra["snapshot_xid"] == 3
    assert not snap["/old_deleted.doc"].deleted
    assert ents[base].is_dir and ents["/[APFS snapshots]"].is_dir


def test_recovered_objects(synth, mode):
    _v, fs, ents = _walk(synth[0])
    rec = {p: e for p, e in ents.items() if p.startswith("/[Recovered APFS objects]/") and not e.is_dir}
    assert set(rec) == {"/[Recovered APFS objects]/xid 1/ancient.txt",
                        "/[Recovered APFS objects]/xid 3/old_deleted.doc",
                        "/[Recovered APFS objects]/xid 4/Documents/tmp_deleted.txt"}
    tmp = rec["/[Recovered APFS objects]/xid 4/Documents/tmp_deleted.txt"]
    assert tmp.deleted and not tmp.allocated
    assert tmp.open().read() == C["tmp_deleted"]
    assert "older checkpoint (transaction 4)" in tmp.note and "currently unallocated" in tmp.note
    anc = rec["/[Recovered APFS objects]/xid 1/ancient.txt"]
    assert anc.open().read() == C["ancient"] and "stale B-tree node" in anc.note
    old = rec["/[Recovered APFS objects]/xid 3/old_deleted.doc"]
    assert old.open().read() == C["old_deleted"]
    assert "now allocated" in old.note          # its blocks are still held by the snapshot
    st = fs.info["recovery"]
    assert st["older_checkpoints"] == 2 and st["stale_nodes"] >= 1
    # live-only walk lists neither snapshots nor recovered objects
    assert not [e for e in fs.walk(include_deleted=False) if e.path.startswith("/[")]


def test_copy_on_write_subtrees_are_skipped(synth):
    path, info = synth
    c = R.Container(_Src(path))
    cur = c.volume(0)
    old_c = R.Container(_Src(path), checkpoint_xid=4)
    old = old_c.volume(0)
    from analyser.image.filesystems.apfs import ApfsFileSystem
    oids = {R.jkey_split(k)[0] for k, _v in ApfsFileSystem._changed_records(None, old, cur)}
    assert 21 in oids and 40 not in oids and 41 not in oids   # leaf 1032 (static/) is shared -> never read


def test_unallocated_matches_spaceman_and_slack(synth, mode):
    path, info = synth
    _v, fs, ents = _walk(path)
    un = list(fs.unallocated_ranges())
    blocks = {o // 4096 + i for o, n in un for i in range(n // 4096)}
    assert len(blocks) == info["free_blocks"]
    assert info["data_blocks"]["tmp_deleted"] in blocks and info["data_blocks"]["ancient"] in blocks
    assert not blocks & set(info["used"])
    sl = fs.entry_slack(ents["/photo.jpg"])
    assert sl == [(info["data_blocks"]["photo"][2] * 4096 + 9006 - 2 * 4096, 3 * 4096 - 9006)]


def test_locators_reopen(synth, mode):
    _v, fs, ents = _walk(synth[0])
    for p in ("/[APFS snapshots]/snap-before (xid 3)/Documents/secret.txt",
              "/[Recovered APFS objects]/xid 4/Documents/tmp_deleted.txt", "/new.txt"):
        loc = json.loads(json.dumps(ents[p].locator))
        assert open_locator(loc).read() == ents[p].open().read()


def test_deterministic(synth):
    a = [(e.path, e.size, e.note) for e in _walk(synth[0])[1].walk()]
    b = [(e.path, e.size, e.note) for e in _walk(synth[0])[1].walk()]
    assert a == b


def test_builtin_reader_matches_libfsapfs_on_apple_image(tmp_path, monkeypatch):
    p = tmp_path / "apfs.raw"
    with gzip.open(os.path.join(FIX, "apfs.raw.gz"), "rb") as g, open(p, "wb") as o:
        shutil.copyfileobj(g, o)
    if not _have_libfsapfs():
        pytest.skip("libfsapfs-python not installed")
    ref = {e.path: (e.is_dir, e.size, None if e.is_dir or e.link_target else e.open().read())
           for e in _walk(str(p))[1].walk(include_deleted=False)}
    monkeypatch.setitem(sys.modules, "pyfsapfs", None)
    _v, fs, ents = _walk(str(p))
    assert fs.info["reader"] == "built-in" and fs.info["case_insensitive"]
    got = {e.path: (e.is_dir, e.size, None if e.is_dir or e.link_target else e.open().read())
           for e in fs.walk(include_deleted=False)}
    assert got == ref


def test_corrupt_container_raises_cleanly():
    class S:
        def read_at(self, o, n):
            b = bytearray(n)
            if o == 0:
                b[32:36] = b"NXSB"
                b[36:40] = (4096).to_bytes(4, "little")
            return bytes(b)
    with pytest.raises(R.ApfsError):
        R.Container(S())


def test_filevault_volume_with_password(tmp_path):
    url = "https://raw.githubusercontent.com/log2timeline/dfvfs/main/test_data/apfs_encrypted.dmg"
    if not _have_libfsapfs():
        pytest.skip("libfsapfs-python not installed")
    p = tmp_path / "apfs_encrypted.dmg"
    try:
        with urllib.request.urlopen(url, timeout=20) as r, open(p, "wb") as o:   # Apache-2.0 (dfvfs test data)
            shutil.copyfileobj(r, o)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"test image not downloadable here: {e}")
    v = open_image(str(p)).volumes()[0]
    assert v.encrypted == "apfs" and not v.unlocked
    v, fs, ents = _walk(str(p), passwords=["wrong", "apfs-TEST"])
    assert v.unlocked
    assert ents["/passwords.txt"].open().read().startswith(b"place,user,password")
    assert "software-encrypted" in fs.info.get("snapshots_error", "")
    assert fs.entry_slack(ents["/passwords.txt"]) == []      # slack of an encrypted volume is ciphertext


class _Src:
    def __init__(self, path):
        self.f = open(path, "rb")

    def read_at(self, o, n):
        self.f.seek(o)
        return self.f.read(n)
