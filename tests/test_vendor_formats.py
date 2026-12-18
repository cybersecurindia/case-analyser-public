"""Vendor mobile formats: MIUI .bak, Magnet ACQUIRE, GrayKey / EIFT keychains and tool hints, compressed and split
TARs, and recognise-and-guide for formats that cannot be read (analyser/ingest/logical/{adb_backup,vendor_dumps,
split_tar,vendor_guide}.py).

Every input is SYNTHETIC, built from the public descriptions in docs/research/vendor-mobile-formats.md. They prove the
code is self-consistent with those descriptions, not that it matches real vendor files (none were available).
"""
from __future__ import annotations

import gzip
import hashlib
import io
import lzma
import bz2
import os
import plistlib
import tarfile
import zipfile

import pytest

from analyser.extract import sniff
from analyser.ingest.containers import ChildSink, LimitReached, Source, expand
from analyser.ingest.logical import adb_backup as ADB
from analyser.ingest.logical import split_tar as ST
from analyser.ingest.logical import vendor_dumps as VD
from analyser.ingest.logical.vendor_guide import BSA_NOTE, identify_vendor_file
from analyser.ingest.options import ARCHIVE_KINDS, normalise_options

from tests.test_mobile_containers_fixtures import ADB_MEMBERS, T0, android_ffs_members, build_adb, fs_tar, \
    ios_ffs_members


def _sink(tmp_path, **o):
    opts = normalise_options(o)
    d = tmp_path / "casetmp"
    d.mkdir(exist_ok=True)
    return ChildSink(str(d), opts, opts["max_expand_bytes"], 0)


def _sniff_path(p):
    with open(p, "rb") as f:
        head = f.read(65536)
    return sniff(head, os.path.basename(p), lambda: open(p, "rb"))


def _expand(path, tmp_path, kind=None, data=False, **o):
    s = _sink(tmp_path, **o)
    kind = kind or _sniff_path(path).container
    src = Source(data=open(path, "rb").read()) if data else Source(path=str(path))
    try:
        expand(kind, src, s, os.path.basename(str(path)))
    except LimitReached:
        pass
    return s


def _members(s):
    return {c["member"]: c for c in s.children}


# ============================================================================================ (a) Xiaomi MIUI .bak
MIUI_HEADER = b"MIUI BACKUP\n2\ncom.example.chat Chat\n-1\n0\n"


def _miui(tmp_path, name="Chat(com.example.chat).bak", header=MIUI_HEADER, **kw):
    ab = tmp_path / "plain.ab"
    build_adb(str(ab), **kw)
    p = tmp_path / name
    p.write_bytes(header + ab.read_bytes())
    return p, ab


def test_miui_bak_sniffed_and_expanded(tmp_path):
    p, _ = _miui(tmp_path)
    assert _sniff_path(p).container == "adb_backup"
    s = _expand(p, tmp_path)
    m = _members(s)
    assert "apps/com.example.chat/db/chat.db" in m
    assert m["apps/com.example.chat/db/chat.db"]["meta"]["android_device_path"] == \
        "/data/data/com.example.chat/databases/chat.db"
    vh = s.item_meta["adb_backup"]["vendor_header"]
    assert vh["vendor"] == "Xiaomi MIUI"
    assert vh["lines"][0] == "MIUI BACKUP"
    assert vh["fields"]["package"] == "com.example.chat"
    assert vh["stream_offset"] == len(MIUI_HEADER)
    dev = s.item_meta["mobile_device"]
    assert dev["make"] == "Xiaomi" and dev["tool"] == "Xiaomi MIUI Backup"


def test_miui_bak_encrypted_with_case_password(tmp_path):
    p, _ = _miui(tmp_path, password="pw1")
    s = _expand(p, tmp_path, passwords=["nope", "pw1"])
    assert s.item_meta["adb_backup"]["decryption"] == "decrypted with case password #2"
    assert "apps/com.example.chat/db/chat.db" in _members(s)


def test_miui_descriptor_beside(tmp_path):
    p, _ = _miui(tmp_path)
    (tmp_path / "descript.xml").write_text("<?xml version='1.0'?><MIUI-backup><device>Redmi Note 99</device>"
                                           "<miuiVersion>V14.0.1</miuiVersion><date>1700000000000</date>"
                                           "</MIUI-backup>")
    s = _expand(p, tmp_path)
    d = s.item_meta["adb_backup"]["vendor_descriptor"]
    assert d["device"] == "Redmi Note 99" and d["miui_version"] == "V14.0.1"
    assert s.item_meta["mobile_device"]["model"] == "Redmi Note 99"


def test_plain_ab_unchanged(tmp_path):
    ab = tmp_path / "x.ab"
    build_adb(str(ab))
    s = _expand(ab, tmp_path)
    assert "vendor_header" not in s.item_meta["adb_backup"]
    assert s.item_meta["mobile_device"]["tool"] == "adb backup"
    with open(ab, "rb") as f:
        assert ADB.read_header(f)["version"] == 5


def test_text_mentioning_magic_is_not_adb():
    head = b"Notes\nANDROID BACKUP\nthis is a text file about backups\n" * 3
    assert ADB.find_stream_offset(head) is None
    assert sniff(head, "notes.txt").container is None
    bad = b"MIUI BACKUP\n\x00\x01binary\nANDROID BACKUP\n5\n1\nnone\n"
    assert ADB.find_stream_offset(bad) is None


# ============================================================================================ (b) Magnet ACQUIRE
IMAGE_INFO = (b"Magnet ACQUIRE Image Information\nACQUIRE Version: 2.70.0\nManufacturer: Samsung\nModel: SM-A000F\n"
              b"Serial Number: R58N000TEST\nAndroid Version: 13\nImage Type: Quick\nStart Time: 2026-01-02 10:00:00\n"
              b"End Time: 2026-01-02 10:20:00\nMD5: d41d8cd98f00b204e9800998ecf8427e\n")


def _acquire_zip(path, tmp_path):
    tb = io.BytesIO()
    with tarfile.open(fileobj=tb, mode="w") as t:
        for i, (n, d) in enumerate(ADB_MEMBERS.items()):
            ti = tarfile.TarInfo(n)
            ti.size = len(d)
            ti.mtime = T0 + i
            t.addfile(ti, io.BytesIO(d))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Samsung SM-A000F Quick Image/image_info.txt", IMAGE_INFO)
        z.writestr("Samsung SM-A000F Quick Image/activity_log.txt", b"started\nfinished\n")
        z.writestr("Samsung SM-A000F Quick Image/adb-data.tar", tb.getvalue())
        z.writestr("Samsung SM-A000F Quick Image/Agent Data/mmssms.db", b"SQLite format 3\x00" + b"\x00" * 200)
        z.writestr("Samsung SM-A000F Quick Image/sdcard/DCIM/Camera/IMG_1.jpg", b"\xff\xd8\xff\xe0jpeg")
    return tb.getvalue()


def test_magnet_acquire_zip(tmp_path):
    p = tmp_path / "acq.zip"
    tar_bytes = _acquire_zip(p, tmp_path)
    s = _expand(p, tmp_path)
    root = "Samsung SM-A000F Quick Image/"
    m = _members(s)
    assert m[root + "sdcard/DCIM/Camera/IMG_1.jpg"]["meta"]["android_device_path"] == "/sdcard/DCIM/Camera/IMG_1.jpg"
    agent = m[root + "Agent Data/mmssms.db"]["meta"]
    assert agent["acquire_agent_copy"] is True
    assert agent["android_device_path_inferred"].endswith("com.android.providers.telephony/databases/mmssms.db")
    dev = s.item_meta["mobile_device"]
    assert dev["make"] == "Samsung" and dev["model"] == "SM-A000F" and dev["serial"] == "R58N000TEST"
    assert dev["tool"] == "Magnet ACQUIRE 2.70.0" and dev["platform"] == "android"
    assert dev["value_sources"]["model"] == root + "image_info.txt"
    assert [a for a in s.artifacts if a["type"] == "device.info"]
    assert s.item_meta["magnet_acquire"]["adb_data_tar"] is True

    # the nested adb-data.tar: ADB layout -> package / device path on each member
    tp = tmp_path / "adb-data.tar"
    tp.write_bytes(tar_bytes)
    s2 = _expand(tp, tmp_path)
    mm = _members(s2)
    assert mm["apps/com.example.chat/db/chat.db"]["meta"]["android_device_path"] == \
        "/data/data/com.example.chat/databases/chat.db"
    assert s2.item_meta["adb_tar"]["source"].startswith("Magnet ACQUIRE")


def test_image_info_alone_is_not_acquire(tmp_path):
    p = tmp_path / "misc.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("image_info.txt", b"Width: 100\nHeight: 200\n")
        z.writestr("photo.jpg", b"\xff\xd8\xff")
    s = _expand(p, tmp_path)
    assert "magnet_acquire" not in s.item_meta and "mobile_device" not in s.item_meta


# ============================================================================================ (c)(d) keychains
KC = {
    "genp": [{"acct": "alice@example.org", "svce": "com.example.chat.token", "agrp": "ABCDE12345.com.example.chat",
              "v_Data": b"s3cret-token", "cdat": __import__("datetime").datetime(2025, 1, 2, 3, 4, 5),
              "mdat": __import__("datetime").datetime(2025, 2, 3, 4, 5, 6), "pdmn": "ak"}],
    "inet": [{"acct": "bob", "srvr": "mail.example.org", "ptcl": "imap", "agrp": "apple", "v_Data": b"hunter2"}],
    "cert": [{"labl": "Example CA", "agrp": "apple", "v_Data": b"\x30\x82\x01\x00"}],
}


def _kc_check(s, include):
    arts = [a for a in s.artifacts if a["type"] == "account.credential"]
    assert len(arts) == 3
    g = next(a for a in arts if a["data"]["keychain_class"] == "genp")
    assert g["data"]["service"] == "com.example.chat.token" and g["data"]["account"] == "alice@example.org"
    assert g["data"]["access_group"] == "ABCDE12345.com.example.chat"
    assert g["data"]["secret_sha256"] == hashlib.sha256(b"s3cret-token").hexdigest()
    assert g["data"]["secret_length"] == 12
    if include:
        assert g["data"]["secret"] == "s3cret-token"
    else:
        assert g["data"]["secret"] == VD.SECRET_MASK
        assert all("hunter2" not in repr(a) and "s3cret" not in repr(a) for a in arts)
    assert s.children == []
    return arts


@pytest.mark.parametrize("include", [False, True])
def test_graykey_keychain_plist(tmp_path, include):
    p = tmp_path / "keychain.plist"
    p.write_bytes(plistlib.dumps(KC, fmt=plistlib.FMT_BINARY))
    ti = _sniff_path(p)
    assert ti.container == "keychain" and "keychain" in ARCHIVE_KINDS   # never text-indexed
    s = _expand(p, tmp_path, include_secrets=include)
    arts = _kc_check(s, include)
    assert "GrayKey" in arts[0]["data"]["source_format"]
    assert ("INCLUDED" in s.item_meta["keychain"]["secrets"]) is include


def test_eift_keychain_xml(tmp_path):
    p = tmp_path / "keychain.xml"
    p.write_bytes(plistlib.dumps(KC))          # XML plist
    assert _sniff_path(p).container == "keychain"
    _kc_check(_expand(p, tmp_path), False)
    # generic (non-plist) XML export
    q = tmp_path / "sub"
    q.mkdir()
    x = q / "keychain.xml"
    x.write_text("<keychain><genp><acct>carol</acct><svce>svc.example</svce><agrp>grp</agrp>"
                 "<v_Data>cGFzcw==</v_Data></genp></keychain>")
    s = _expand(x, tmp_path)
    a = [a for a in s.artifacts if a["type"] == "account.credential"]
    assert len(a) == 1 and a[0]["data"]["account"] == "carol"
    assert a[0]["data"]["secret_sha256"] == hashlib.sha256(b"pass").hexdigest()


def test_keychain_name_without_items_is_plain_plist(tmp_path):
    p = tmp_path / "keychain-settings.plist"
    p.write_bytes(plistlib.dumps({"Enabled": True}))
    assert _sniff_path(p).container is None


def test_graykey_and_eift_tool_hints(tmp_path):
    d = tmp_path / "gk"
    d.mkdir()
    zp = d / "files_full.zip"
    with zipfile.ZipFile(zp, "w") as z:
        for n, b in ios_ffs_members("filesystem1/").items():
            z.writestr(n, b)
        z.writestr("filesystem1/keychain.plist", plistlib.dumps(KC))
    s = _expand(zp, tmp_path)
    assert s.item_meta["mobile_device"]["platform"] == "ios"
    assert s.item_meta["mobile_device"]["tool"].startswith("GrayKey")
    assert s.item_meta["keychain_members"] == ["filesystem1/keychain.plist"]

    mz = d / "mem.zip"    # beside files_full.zip
    with zipfile.ZipFile(mz, "w") as z:
        z.writestr("pid_123.dmp", b"\x00" * 10)
    assert _expand(mz, tmp_path).item_meta["graykey"]["part"] == "memory"

    e = tmp_path / "eift"
    e.mkdir()
    fs_tar(str(e / "data.tar"), {**ios_ffs_members(""), **{"root/Library/Lockdown/data_ark.plist":
                                                           plistlib.dumps({"-DeviceName": "Test iPhone"})}})
    (e / "keychain.xml").write_bytes(plistlib.dumps(KC))
    s2 = _expand(e / "data.tar", tmp_path)
    assert s2.item_meta["mobile_device"]["tool"].startswith("Elcomsoft iOS Forensic Toolkit")
    assert s2.item_meta["eift"]["part"] == "user data"


# ============================================================================================ (e) tar variants
@pytest.mark.parametrize("ext,comp", [(".tar.gz", gzip.compress), (".tgz", gzip.compress),
                                      (".tar.xz", lzma.compress), (".tar.bz2", bz2.compress)])
def test_compressed_tar_dump_detects_device(tmp_path, ext, comp):
    raw = tmp_path / "raw.tar"
    fs_tar(str(raw), android_ffs_members())
    p = tmp_path / f"dump{ext}"
    p.write_bytes(comp(raw.read_bytes()))
    s = _expand(p, tmp_path)
    assert "system/build.prop" in _members(s)
    assert s.item_meta["mobile_device"]["platform"] == "android"
    assert s.item_meta["mobile_device"]["model"] == "Pixel 7a"


def _split(raw: bytes, d, stem, n, start, width):
    step = len(raw) // n + 1
    paths = []
    for i in range(n):
        idx = str(start + i).zfill(width)
        p = d / f"{stem}.{idx}"
        p.write_bytes(raw[i * step:(i + 1) * step])
        paths.append(p)
    return paths


@pytest.mark.parametrize("start,width", [(0, 1), (1, 3)])
def test_split_tar_reassembled(tmp_path, start, width):
    d = tmp_path / "parts"
    d.mkdir()
    raw = tmp_path / "x.tar"
    fs_tar(str(raw), android_ffs_members())
    parts = _split(raw.read_bytes(), d, "dump.tar", 3, start, width)
    assert all(_sniff_path(p).container == "split" for p in parts)
    s = _expand(parts[0], tmp_path)
    assert "system/build.prop" in _members(s)
    assert s.item_meta["split_tar"]["parts"] == [p.name for p in parts]
    assert s.item_meta["mobile_device"]["platform"] == "android"
    s2 = _expand(parts[1], tmp_path)
    assert s2.children == [] and s2.item_meta["split_volume_of"] == parts[0].name


def test_split_tar_missing_part(tmp_path):
    d = tmp_path / "parts"
    d.mkdir()
    raw = tmp_path / "x.tar"
    fs_tar(str(raw), {f"f{i}.bin": os.urandom(3000) for i in range(6)})
    parts = _split(raw.read_bytes(), d, "big.tar", 4, 0, 1)
    parts[2].unlink()
    s = _expand(parts[0], tmp_path)
    assert s.status == "corrupt"
    assert s.item_meta["split_tar"]["missing_parts"] == [2]
    assert s.item_meta["split_tar"]["unused_parts"] == ["big.tar.3"]
    assert s.children   # what was read before the gap is kept


def test_split_tar_names():
    assert ST.tar_split_name("a/b/dump.tar.001") == ("dump.tar", 1, "001")
    assert ST.tar_split_name("dump.tar.gz.2") == ("dump.tar.gz", 2, "2")
    assert ST.tar_split_name("dump.tar") is None and ST.tar_split_name("x.001") is None


# ============================================================================================ recognise-and-guide
@pytest.mark.parametrize("name,head,vendor,by", [
    ("phone.xry", b"\x00" * 64, "MSAB XRY", "extension"),
    ("renamed.bin", b"XRY\x01\x00SEC/MET" + b"\x00" * 64, "MSAB XRY", "content"),
    ("case.xrycase", b"", "MSAB XRY", "extension"),
    ("x.ofbr", b"\x01\x02", "Oxygen Forensics", "extension"),
    ("Case.mfdb", b"SQLite format 3\x00" + b"\x00" * 84, "Magnet AXIOM", "extension + SQLite header"),
    ("phone.mobiledit", b"\x00\x01", "Compelson MOBILedit", "extension"),
    ("mobiledit_backup.xml", b"<?xml version='1.0'?><MobileditBackup/>", "Compelson MOBILedit", "file name"),
    ("Contact.spbm", b"\x00\x01", "Samsung Smart Switch", "extension"),
])
def test_identify_vendor_file(name, head, vendor, by):
    g = identify_vendor_file(head, name)
    assert g["vendor"] == vendor and g["supported"] is False
    assert g["detected_by"].startswith(by)
    assert BSA_NOTE in g["guidance"] and BSA_NOTE in g["steps"]
    assert "s.63" in g["guidance"] and "version" in g["guidance"]


def test_identify_paths_and_folders(tmp_path):
    x = tmp_path / "e.xry"
    x.write_bytes(b"\x00" * 10)
    assert identify_vendor_file(str(x))["vendor"] == "MSAB XRY"
    assert "Reflect original path" in " ".join(identify_vendor_file(str(x))["steps"])
    case = tmp_path / "Portable Case"
    case.mkdir()
    (case / "Case.mfdb").write_bytes(b"SQLite format 3\x00")
    assert identify_vendor_file(str(case))["format"] == "portable case folder"
    ss = tmp_path / "SmartSwitch" / "SM-X"
    ss.mkdir(parents=True)
    assert identify_vendor_file(str(ss))["vendor"] == "Samsung Smart Switch"
    op = tmp_path / "Android" / "data" / "com.coloros.backuprestore" / "Backup"
    op.mkdir(parents=True)
    assert identify_vendor_file(str(op))["guide"] == "oppo_vivo"
    vv = tmp_path / "com.vivo.easyshare"
    vv.mkdir()
    assert identify_vendor_file(str(vv))["vendor"] == "Vivo"
    plain = tmp_path / "plain.txt"
    plain.write_text("hello")
    assert identify_vendor_file(str(plain)) is None
    assert identify_vendor_file(b"PK\x03\x04", "x.zip") is None
    assert identify_vendor_file(b"", "dump.ofbx") is None   # owned by the Oxygen importer


def test_processing_marks_vendor_files_unsupported(tmp_path):
    p = tmp_path / "phone.xry"
    p.write_bytes(b"XRY\x00SEC/DAT" + os.urandom(2000))
    ti = _sniff_path(p)
    assert ti.container == "vendor_guide" and "vendor_guide" not in ARCHIVE_KINDS   # own analysis still runs
    s = _expand(p, tmp_path)
    assert s.status == "unsupported" and s.detail.startswith("Vendor mobile format - MSAB XRY")
    assert "Reflect original path" in s.detail and "s.63" in s.detail
    assert s.item_meta["vendor_format"]["vendor"] == "MSAB XRY"
    from analyser.ingest import problems
    assert problems.classify("unsupported", s.detail) == "unsupported:vendor"
    # AXIOM database keeps its SQLite type (indexed) and gets the guidance
    m = tmp_path / "Case.mfdb"
    import sqlite3
    con = sqlite3.connect(m)
    con.execute("CREATE TABLE t(x)")
    con.commit()
    con.close()
    tm = _sniff_path(m)
    assert tm.ext == "sqlite" and tm.container == "vendor_guide"
    # an ordinary .bk file is NOT flagged (only inside a Smart Switch folder)
    b = tmp_path / "notes.bk"
    b.write_bytes(os.urandom(100))
    assert _sniff_path(b).container is None
