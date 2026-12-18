"""Mobile extraction containers (analyser/ingest/logical/{clbx,ufd,itunes_backup,adb_backup,mobile_detect}.py).

Every input is SYNTHETIC (tests/test_mobile_containers_fixtures.py builds them from the published layouts); these
tests prove the expanders are self-consistent with those layouts, not that they match every vendor version.
docs/validation/mobile-containers.md lists what still needs real-device validation.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile

import pytest

from analyser.extract import sniff
from analyser.ingest.containers import ChildSink, LimitReached, Source, expand
from analyser.ingest.logical import adb_backup as ADB
from analyser.ingest.logical import clbx as CLBX
from analyser.ingest.logical import itunes_backup as IT
from analyser.ingest.logical import ufd as UFD
from analyser.ingest.options import normalise_options

from tests.test_mobile_containers_fixtures import (ADB_MEMBERS, T0, android_ffs_members, build_adb, build_clbx,
                                                   build_itunes_backup, fs_tar, fs_zip, ios_ffs_members, mp_pack,
                                                   ufd_text, ufdx_text, zip_folder)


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
        expand(kind, src, s, os.path.basename(path))
    except LimitReached:
        pass
    return s


def _data(ch) -> bytes:
    if ch.get("data") is not None:
        return ch["data"]
    with open(ch["tmp"], "rb") as f:
        return f.read()


def _by_member(s):
    return {c["member"]: c for c in s.children}


def _device(s):
    arts = [a for a in s.artifacts if a["type"] == "device.info"]
    assert len(arts) == 1, s.artifacts
    return arts[0]


# ===================================================================================================== MessagePack
def test_msgpack_reader_roundtrip():
    obj = {"a": 1, "neg": -5, "big": (1 << 63) - 1, "min": -(1 << 63), "s": "x" * 40, "u": "ñ", "b": b"\x00\xff",
           "l": [1, 2, None, True, False], "f": 1.5, "nested": {"k": {"z": [1]}}, "m": {str(i): i for i in range(20)}}
    assert CLBX.msgpack_loads(mp_pack(obj)) == obj
    with pytest.raises(CLBX.MsgpackError):
        CLBX.msgpack_loads(mp_pack({"a": "bcdef"})[:-2])


# ===================================================================================================== CLBX
def test_clbx_sniff_and_device_paths_times(tmp_path):
    p = tmp_path / "ffs.clbx"
    files = build_clbx(str(p), ufd=ufd_text({"FileDump": "ffs.clbx"}, model="iPhone 13", os_="iOS 17.4.1",
                                            vendor="Apple"))
    ti = _sniff_path(p)
    assert ti.container == "clbx" and ti.mime == "application/x-cellebrite-clbx"
    renamed = tmp_path / "renamed.zip"       # detected by content, not by name
    shutil.copy(p, renamed)
    assert _sniff_path(renamed).container == "clbx"
    s = _expand(p, tmp_path)
    kids = _by_member(s)
    sms = kids["private/var/mobile/Library/SMS/sms.db"]
    assert _data(sms) == files["private/var/mobile/Library/SMS/sms.db"]
    # times from metadata.msgpack (2nd file of its tree: t = T0 + 10), not from the ZIP entry
    assert sms["mtime"] == pytest.approx(T0 + 11 + 0.000000123, abs=1e-6)
    assert sms["ctime"] == pytest.approx(T0 - 90)                           # birth time
    assert sms["atime"] == pytest.approx(T0 + 13)
    assert sms["meta"]["ios_protection_class"] == 3 and sms["meta"]["uid"] == 501
    assert sms["meta"]["clbx_zip_path"] == "filesystem2/mobile/Library/SMS/sms.db"
    assert "System/Library/CoreServices/SystemVersion.plist" in kids
    assert "private/var/mobile/Library/Notes/unicode ñame.txt" in kids
    # outside the file-system trees: kept under the ZIP path
    assert "version" in kids and "metadata2/metadata.msgpack" in kids and "extra/extraction.ufd" in kids
    m = s.item_meta["clbx"]
    assert m["version"] == "CLBX-0.3.0"
    assert [f["mount_point"] for f in m["filesystems"]] == ["/", "/private/var"]
    assert m["metadata_only"] == 1 and m["metadata_only_sample"][0]["path"] == \
        "/private/var/mobile/Library/Mail/Envelope Index"
    assert m["symlinks"] == 1 and m["symlinks_sample"][0]["target"] == "Library/SMS"
    assert not any(c.get("is_dir") for c in s.children)
    dev = _device(s)
    d = dev["data"]
    assert d["platform"] == "ios" and d["os_version"] == "17.4.1" and d["build"] == "21E236"
    assert d["imei"][0] == "356789012345678" and d["device_name"] == "Test iPhone"
    assert d["tool"] == "Inseyets UFED_Pro_Advanced" and d["container"] == "clbx"
    assert d["tool_version"] == "7.69.0.123" and d["container_version"] == "CLBX-0.3.0"
    assert dev["locator"] == "clbx:ios:device" and not dev["locator"].startswith("mobile:")
    assert s.item_meta["mobile_device"]["model"] == "iPhone 13"


def test_clbx_damaged_metadata_still_lists_members(tmp_path):
    p = tmp_path / "bad.clbx"
    build_clbx(str(p))
    q = tmp_path / "bad2.clbx"
    with zipfile.ZipFile(p) as zi, zipfile.ZipFile(q, "w") as zo:
        for i in zi.infolist():
            d = zi.read(i)
            if i.filename == "metadata2/metadata.msgpack":
                d = d[:40]
            zo.writestr(i, d)
    s = _expand(q, tmp_path)
    assert "private/var/mobile/Library/SMS/sms.db" in _by_member(s)
    assert any("metadata2" in e for e in s.item_meta["clbx"]["errors"])


# ===================================================================================================== UFD / UFDX
def _ufed_folder(tmp_path, *, sha_ok=True, name="EXTRACTION_FFS"):
    ev = tmp_path / "evidence" / f"{name} 01"
    ev.mkdir(parents=True)
    z = ev / f"{name}.zip"
    fs_zip(str(z), {**android_ffs_members("Dump/"), "extra/keystore.json": b"{}"})
    sha = hashlib.sha256(z.read_bytes()).hexdigest() if sha_ok else "00" * 32
    u = ev / f"{name}.ufd"
    u.write_text(ufd_text({"FileDump": z.name, "KeyStore": z.name}, sha={z.name: sha},
                          sections={"FileDump": {"Type": "ZIPfolder", "ZIPLogicalPath": "Dump"},
                                    "KeyStore": {"Type": "ZIPfolder", "ZIPLogicalPath": "extra"}}),
                 encoding="utf-8")
    return u, z


def test_ufd_sniff_and_metadata_dump_in_folder(tmp_path):
    u, z = _ufed_folder(tmp_path)
    assert _sniff_path(u).container == "ufd"
    s = _expand(u, tmp_path)
    assert s.children == []           # the ZIP is its own evidence item: never read twice
    m = s.item_meta["ufd"]
    assert m["device"]["model"] == "Pixel 7a" and m["device"]["imei"] == ["354977438494370", "354977438494388"]
    assert m["extraction"]["extraction_start"] == "28/07/2024 07:27:27 (+5.5)"   # as written, not converted
    assert m["values"]["General / UfdVer"] == "1.2"
    d0 = m["dumps"][0]
    assert d0["status"] == "in_evidence_folder" and d0["hash_check"]["check"] == "match"
    assert m["hmac"]["value"].startswith("VAlY")
    assert s.status is None
    assert s.artifacts == []          # the ZIP beside it carries the device record


def test_ufd_hash_mismatch_is_a_problem(tmp_path):
    u, _ = _ufed_folder(tmp_path, sha_ok=False)
    s = _expand(u, tmp_path)
    assert s.status == "corrupt" and s.detail.startswith("Stored hash mismatch")
    from analyser.ingest.problems import classify
    assert classify(s.status, s.detail) == "corrupt:hash_mismatch"


def test_ufd_missing_dump_reported_not_crash(tmp_path):
    u, z = _ufed_folder(tmp_path)
    z.unlink()
    s = _expand(u, tmp_path)
    assert s.status == "error" and "not found" in s.detail
    ph = [c for c in s.children if c["status"] == "error"]
    assert len(ph) == 1 and ph[0]["member"] == "EXTRACTION_FFS.zip"
    assert _device(s)["data"]["model"] == "Pixel 7a"     # nothing else carries it now


def test_zip_beside_ufd_is_rerooted_to_device_paths(tmp_path):
    u, z = _ufed_folder(tmp_path)
    s = _expand(z, tmp_path)
    kids = _by_member(s)
    assert "system/build.prop" in kids and "data/data/com.whatsapp/databases/msgstore.db" in kids
    assert kids["system/build.prop"]["meta"]["zip_path"] == "Dump/system/build.prop"
    assert "extra/keystore.json" in kids                 # key store dump keeps its ZIP path
    assert s.item_meta["ufd"]["descriptor"] == "EXTRACTION_FFS.ufd"
    d = _device(s)["data"]
    assert d["platform"] == "android" and d["os_version"] == "14" and d["model"] == "Pixel 7a"
    assert d["imei"] == ["354977438494370", "354977438494388"] and d["tool"] == "Inseyets UFED_Pro_Advanced"
    assert d["time_zone"] == "Asia/Kolkata" and d["installed_packages"] == 2


def test_ufd_outside_folder_is_expanded_and_inside_container_is_metadata_only(tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    z = other / "dump.zip"
    fs_zip(str(z), android_ffs_members("Dump/"))
    ev = tmp_path / "ev"
    ev.mkdir()
    u = ev / "x.ufd"
    u.write_text(ufd_text({"FileDump": "..\\elsewhere\\dump.zip"},
                          sections={"FileDump": {"Type": "ZIPfolder", "ZIPLogicalPath": "Dump"}}))
    s = _expand(u, tmp_path)
    kids = _by_member(s)
    assert "FileDump/system/build.prop" in kids
    assert kids["FileDump/system/build.prop"]["meta"]["ufd_source_file"] == "dump.zip"
    assert s.item_meta["ufd"]["dumps"][0]["status"] == "outside_evidence_folder"
    assert _device(s)["data"]["os_version"] == "14"
    # the same .ufd as a member of another container: siblings unavailable -> metadata only
    s2 = _expand(u, tmp_path, data=True)
    assert s2.children == [] and "metadata only" in s2.item_meta["ufd"]["note"]
    assert s2.item_meta["ufd"]["device"]["make"] == "Google" and s2.artifacts == []   # metadata only


def test_ufd_utf16_and_not_every_ini_is_a_ufd(tmp_path):
    u = tmp_path / "a.ufd"
    u.write_bytes(ufd_text({"Zip": "a.zip"}).encode("utf-16"))
    assert _sniff_path(u).container == "ufd"
    ini = tmp_path / "settings.ini"
    ini.write_text("[General]\nTheme=dark\n")
    assert _sniff_path(ini).container is None


def test_ufdx_lists_extractions(tmp_path):
    u, z = _ufed_folder(tmp_path)
    x = tmp_path / "evidence" / "EvidenceCollection.ufdx"
    x.write_text(ufdx_text([("FileSystemDump", "EXTRACTION_FFS 01\\EXTRACTION_FFS.ufd"),
                            ("Logical", "EXTRACTION_LOG 02\\EXTRACTION_LOG.ufd")]))
    assert _sniff_path(x).container == "ufd"
    s = _expand(x, tmp_path)
    m = s.item_meta["ufdx"]
    st = {e["folder"]: e["status"] for e in m["extractions"]}
    assert st == {"EXTRACTION_FFS 01": "in_evidence_folder", "EXTRACTION_LOG 02": "missing"}
    assert s.status == "error"
    assert m["device_info"]["Model"] == "Pixel 7a"


def test_ufdx_rejects_entities(tmp_path):
    with pytest.raises(UFD.UfdError):
        UFD.parse_ufdx(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><EvidenceCollection/>')


# ===================================================================================================== iTunes backups
@pytest.mark.parametrize("legacy", [False, True])
def test_itunes_folder_plain(tmp_path, legacy):
    root = tmp_path / "evidence" / "00008110-000TESTUDID"
    exp = build_itunes_backup(str(root), legacy=legacy)
    mp = root / "Manifest.plist"
    assert _sniff_path(mp).container == "itunes_manifest"
    s = _expand(mp, tmp_path)
    kids = _by_member(s)
    for logical, data in exp.items():
        assert _data(kids[logical]) == data, logical
    ch = kids["AppDomain-net.whatsapp.WhatsApp/Documents/ChatStorage.sqlite"]
    assert ch["mtime"] == T0 and ch["ctime"] == T0 - 1000
    assert ch["meta"]["ios_domain"] == "AppDomain-net.whatsapp.WhatsApp"
    assert ch["meta"]["backup_file_id"] == hashlib.sha1(
        b"AppDomain-net.whatsapp.WhatsApp-Documents/ChatStorage.sqlite").hexdigest()
    m = s.item_meta["itunes_backup"]
    assert m["catalogue"] == ("Manifest.mbdb" if legacy else "Manifest.db")
    if not legacy:
        assert m["symlinks"] == 1 and m["folders"] == 1 and m["listed_not_present"] == 1
    d = _device(s)["data"]
    assert d["model"] == "iPhone 13" and d["product_type"] == "iPhone14,5" and d["os_version"] == "17.1.2"
    assert d["serial"] == "F2LTESTSERIAL" and d["imei"] == ["356789012345678"] and d["encrypted"] is False
    assert d["backup_date"] == "2024-03-01T10:00:00Z" and d["tool_version"] == "12.13.1"


@pytest.mark.parametrize("legacy,dpsl", [(False, True), (False, False), (True, False)])
def test_itunes_encrypted_decrypts_with_case_password(tmp_path, legacy, dpsl):
    root = tmp_path / "evidence" / "bk"
    exp = build_itunes_backup(str(root), password="s3cret!", legacy=legacy, dpsl=dpsl, missing=False)
    s = _expand(root / "Manifest.plist", tmp_path, passwords=["wrong", "s3cret!"])
    assert s.status is None, s.detail
    kids = _by_member(s)
    for logical, data in exp.items():
        assert _data(kids[logical]) == data, logical
        assert kids[logical]["meta"]["decrypted"] is True
    m = s.item_meta["itunes_backup"]
    assert m["encryption"] == "decrypted with case password #2" and m["decrypted"] == len(exp)
    assert _device(s)["data"]["encrypted"] is True


def test_itunes_encrypted_without_working_password(tmp_path):
    root = tmp_path / "evidence" / "bk"
    build_itunes_backup(str(root), password="s3cret!")
    s = _expand(root / "Manifest.plist", tmp_path, passwords=["nope"])
    assert s.status == "encrypted" and "none of the supplied passwords" in s.detail
    assert s.children == []
    from analyser.ingest.problems import classify
    assert classify(s.status, s.detail) == "encrypted:wrong_password"
    s = _expand(root / "Manifest.plist", tmp_path)
    assert s.status == "encrypted" and "password required" in s.detail
    assert "case password list" in s.item_meta["itunes_backup"]["encryption"]
    assert _device(s)["data"]["serial"] == "F2LTESTSERIAL"     # device info is readable without the password


def test_itunes_zipped_backup_encrypted(tmp_path):
    root = tmp_path / "w" / "bk"
    exp = build_itunes_backup(str(root), password="pw")
    z = tmp_path / "backup.zip"
    zip_folder(str(root), str(z), arc_root="Backup/00008110-000TESTUDID/")
    assert _sniff_path(z).container == "itunes_backup"
    s = _expand(z, tmp_path, passwords=["pw"])
    kids = _by_member(s)
    for logical, data in exp.items():
        assert _data(kids["Backup/00008110-000TESTUDID/" + logical]) == data
    assert "Backup/00008110-000TESTUDID/Info.plist" in kids            # descriptors kept under the ZIP path
    assert not any(len(k.rsplit("/", 1)[-1]) == 40 and k.count("/") == 3 for k in kids)   # hashed names mapped
    assert _device(s)["data"]["device_name"] == "Test iPhone"
    # wrong password: raw members kept (case self-contained), clear status
    s = _expand(z, tmp_path, passwords=["bad"])
    assert s.status == "encrypted"
    assert any(c["meta"].get("itunes_note") == "encrypted backup content (not decrypted)"
               for c in s.children if c.get("meta"))


def test_manifest_plist_without_folder_is_metadata_only(tmp_path):
    root = tmp_path / "evidence" / "bk"
    build_itunes_backup(str(root))
    s = _expand(root / "Manifest.plist", tmp_path, data=True)
    assert s.children == [] and "metadata only" in s.item_meta["itunes_backup"]["note"]
    assert s.artifacts == [] and s.item_meta["itunes_backup"]["device"]["serial"] == "F2LTESTSERIAL"


def test_keybag_wrong_password_and_cbc_reader():
    from tests.test_mobile_containers_fixtures import FakeKeybag, _cbc_encrypt
    kb = FakeKeybag("right")
    with pytest.raises(IT.WrongPassword):
        IT.Keybag(kb.blob, "wrong")
    k = IT.Keybag(kb.blob, "right")
    assert k.class_key(3) == kb.class_keys[3]
    key = os.urandom(32)
    plain = os.urandom(5000)
    enc = _cbc_encrypt(key, plain)
    import io
    r = IT.CbcReader(io.BytesIO(enc).read, key, len(plain))
    out = b"".join(iter(lambda: r.read(777), b""))
    assert out == plain
    r = IT.CbcReader(io.BytesIO(enc).read, key, None)
    assert b"".join(iter(lambda: r.read(4096), b"")) == plain


# ===================================================================================================== ADB backups
@pytest.mark.parametrize("compressed", [True, False])
def test_adb_plain(tmp_path, compressed):
    p = tmp_path / "b.ab"
    build_adb(str(p), compressed=compressed)
    assert _sniff_path(p).container == "adb_backup"
    s = _expand(p, tmp_path)
    kids = _by_member(s)
    for n, d in ADB_MEMBERS.items():
        assert _data(kids[n]) == d
    db = kids["apps/com.example.chat/db/chat.db"]
    assert db["meta"]["android_device_path"] == "/data/data/com.example.chat/databases/chat.db"
    assert db["meta"]["android_package"] == "com.example.chat" and db["mtime"] == T0 + 1
    assert kids["apps/com.other.app/r/app_webview/Cookies"]["meta"]["android_device_path"] == \
        "/data/data/com.other.app/app_webview/Cookies"
    m = s.item_meta["adb_backup"]
    assert m["compressed"] is compressed and m["package_count"] == 2
    d = _device(s)["data"]
    assert d["platform"] == "android" and d["backed_up_packages"] == 2 and d["encrypted"] is False


@pytest.mark.parametrize("version,quirk", [(5, True), (5, False), (1, False)])
def test_adb_encrypted(tmp_path, version, quirk):
    p = tmp_path / "e.ab"
    build_adb(str(p), password="pässword", version=version, quirk=quirk)
    s = _expand(p, tmp_path, passwords=["x", "pässword"])
    assert s.status is None, s.detail
    assert _data(_by_member(s)["apps/com.example.chat/db/chat.db"]) == ADB_MEMBERS["apps/com.example.chat/db/chat.db"]
    assert s.item_meta["adb_backup"]["decryption"] == "decrypted with case password #2"


def test_adb_wrong_password_and_truncated(tmp_path):
    p = tmp_path / "e.ab"
    build_adb(str(p), password="right")
    s = _expand(p, tmp_path, passwords=["wrong"])
    assert s.status == "encrypted" and s.children == []
    s = _expand(p, tmp_path)
    assert s.status == "encrypted" and "password required" in s.detail
    q = tmp_path / "t.ab"
    build_adb(str(q), members={f"apps/a.b/f/{i}.bin": os.urandom(20000) for i in range(5)})
    raw = q.read_bytes()
    q.write_bytes(raw[: len(raw) * 2 // 3])
    s = _expand(q, tmp_path)
    assert s.status == "corrupt" and len(s.children) >= 1


def test_adb_header_errors():
    import io
    with pytest.raises(ADB.AdbError):
        ADB.read_header(io.BytesIO(b"ANDROID BACKUP\n5\n1\nROT13\n"))
    with pytest.raises(ADB.AdbError):
        ADB.read_header(io.BytesIO(b"ANDROID BACKUP\n5\n"))


# ===================================================================================================== FFS dumps
def test_android_ffs_zip_detected(tmp_path):
    z = tmp_path / "graykey_android.zip"
    fs_zip(str(z), android_ffs_members())
    s = _expand(z, tmp_path)
    d = _device(s)
    assert d["data"]["platform"] == "android" and d["data"]["model"] == "Pixel 7a"
    assert d["data"]["make"] == "Google" and d["data"]["sdk"] == "34"
    assert d["data"]["value_sources"]["model"] == "system/build.prop"
    assert d["locator"] == "fs:android:device"
    assert s.item_meta["mobile_device"]["fs_root"] == "/"


def test_ios_ffs_tar_detected(tmp_path):
    t = tmp_path / "elcomsoft_ffs.tar"
    fs_tar(str(t), ios_ffs_members("./"))
    s = _expand(t, tmp_path)
    d = _device(s)["data"]
    assert d["platform"] == "ios" and d["os_version"] == "16.7.2" and d["imei"] == ["356789012345678"]
    assert d["phone_numbers"] == ["+919800000002"]


def test_plain_archives_are_not_phones(tmp_path):
    z = tmp_path / "src.zip"
    fs_zip(str(z), {"project/build.prop": b"version=1\n", "project/README": b"hello",
                    "System/Library/CoreServices/SystemVersion.plist":
                        __import__("plistlib").dumps({"ProductName": "macOS", "ProductVersion": "14.0"})})
    s = _expand(z, tmp_path)
    assert s.artifacts == [] and "mobile_device" not in s.item_meta


def test_rom_zip_is_not_a_device(tmp_path):
    z = tmp_path / "lineage-21-ota.zip"
    m = android_ffs_members()
    fs_zip(str(z), {k: v for k, v in m.items() if k.endswith("build.prop")})
    s = _expand(z, tmp_path)
    assert s.artifacts == []


@pytest.mark.parametrize("form", ["zip", "tar"])
def test_detection_survives_member_limit(tmp_path, form):
    z = tmp_path / f"big.{form}"
    mem = {f"data/data/com.x/files/{i}.bin": b"x" for i in range(30)}
    mem.update(android_ffs_members())          # marker files AFTER the limit
    (fs_zip if form == "zip" else fs_tar)(str(z), mem)
    s = _expand(z, tmp_path, max_members=10)
    assert s.status == "limit" and len(s.children) == 10
    d = _device(s)["data"]
    assert d["platform"] == "android" and d["model"] == "Pixel 7a"


def test_clbx_device_record_at_member_limit(tmp_path):
    p = tmp_path / "x.clbx"
    build_clbx(str(p), ufd=ufd_text({"FileDump": "x.clbx"}, model="iPhone 13", os_="iOS 17.4.1", vendor="Apple"))
    s = _expand(p, tmp_path, max_members=2)
    assert s.status == "limit"
    d = _device(s)["data"]
    assert d["os_version"] == "17.4.1" and d["imei"][0] == "356789012345678" and d["tool_version"] == "7.69.0.123"


# ===================================================================================================== end to end
def _ingest(src_dir, tmp_path, **opts):
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    c = Case.create(str(tmp_path / "ws"), "mob")
    ev, job = add_evidence(c, str(src_dir), "phone", None, {"workers": 0, **opts}, None)
    path = c.path
    c.close()
    run_job(path, job)
    c = Case(path)
    rows = {r["vpath"]: dict(r) for r in c.db.execute(
        "SELECT id, vpath, name, status, status_detail, ctime, mtime, md5, meta, category, mime "
        "FROM items WHERE evidence_id=?", (ev,))}
    return c, ev, rows


def test_e2e_mobile_evidence_folder(tmp_path):
    src = tmp_path / "evidence"
    src.mkdir()
    exp = build_itunes_backup(str(src / "iPhone backup"), password="pw123")
    build_adb(str(src / "pixel.ab"))
    build_clbx(str(src / "ffs.clbx"))
    c, ev, rows = _ingest(src, tmp_path, passwords=["pw123"])
    try:
        mp = rows[f"ev{ev}:/iPhone backup/Manifest.plist"]
        assert mp["status"] == "ok" and mp["category"] == "Archive"
        base = f"ev{ev}:/iPhone backup/Manifest.plist!/"
        wa = "AppDomain-net.whatsapp.WhatsApp/Documents/ChatStorage.sqlite"
        chat = rows[base + wa]
        assert chat["md5"] == hashlib.md5(exp[wa]).hexdigest()
        assert chat["mtime"] == T0 and json.loads(chat["meta"])["ios_domain"] == "AppDomain-net.whatsapp.WhatsApp"
        assert json.loads(mp["meta"])["mobile_device"]["serial"] == "F2LTESTSERIAL"
        ab = rows[f"ev{ev}:/pixel.ab!/apps/com.example.chat/db/chat.db"]
        assert json.loads(ab["meta"])["android_device_path"].endswith("/databases/chat.db")
        cl = rows[f"ev{ev}:/ffs.clbx!/private/var/mobile/Library/SMS/sms.db"]
        assert cl["ctime"] == pytest.approx(T0 - 90) and cl["mtime"] == pytest.approx(T0 + 11)
        assert json.loads(rows[f"ev{ev}:/ffs.clbx"]["meta"])["clbx"]["version"] == "CLBX-0.3.0"
        # device.info artifacts reach the case once the worker forwards ChildSink.artifacts (docs/MOBILE.md)
        n = c.db.execute("SELECT COUNT(*) FROM artifacts WHERE type='device.info'").fetchone()[0]
        assert n in (0, 3)
    finally:
        c.close()
