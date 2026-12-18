"""Oxygen Forensic backups (.ofb / .ofbx / .ofbr) - analyser/ingest/logical/oxygen.py, analyser/features/oxygen_images.py.

Every input is SYNTHETIC: OFB-like ZIPs built from the PUBLIC descriptions of the format (ZIP-compatible archive;
a physical extraction holds one raw image; iOS backup files stored "in Oxygen's own format"). These tests prove the
expander is self-consistent with those assumptions, NOT that it matches real Oxygen backups -
docs/validation/oxygen-backup.md lists the real samples needed.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import time
import zipfile

import pytest

from analyser.extract import sniff
from analyser.ingest.containers import ChildSink, LimitReached, Source, expand
from analyser.ingest.logical import oxygen as OX
from analyser.ingest.options import normalise_options

from tests.test_mobile_containers_fixtures import android_ffs_members, build_itunes_backup, zip_folder

PW = "Case#2024"


# ================================================================================================ fixtures
def _sqlite_bytes(tmp_path, name: str, ddl: list[str]) -> bytes:
    p = tmp_path / f"{name}.sqlite"
    if p.exists():
        p.unlink()
    con = sqlite3.connect(str(p))
    for d in ddl:
        con.execute(d)
    con.commit()
    con.close()
    return p.read_bytes()


def _gpt_image(size: int = 1 << 20) -> bytes:
    b = bytearray(size)
    b[446:462] = bytes([0, 0, 2, 0, 0xEE, 0xFF, 0xFF, 0xFF, 1, 0, 0, 0]) + struct.pack("<I", size // 512 - 1)
    b[510:512] = b"\x55\xaa"
    b[512:520] = b"EFI PART"
    return bytes(b)


OXY_XML = ("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<OxygenForensicBackup Software=\"Oxygen Forensic Extractor\""
           " SoftwareVersion=\"1.2.3.4\">\n  <Device>\n    <Manufacturer>Google</Manufacturer>\n    <Model>Pixel 7a"
           "</Model>\n    <IMEI>356789012345670</IMEI>\n    <SerialNumber>SYN0001</SerialNumber>\n  </Device>\n"
           "  <Extraction>\n    <ExtractionType>Android file system</ExtractionType>\n    <ExtractionDate>"
           "2024-06-01T10:00:00Z</ExtractionDate>\n  </Extraction>\n</OxygenForensicBackup>\n")


def android_ofb(tmp_path, name="android.ofb") -> str:
    p = str(tmp_path / name)
    oxy_db = _sqlite_bytes(tmp_path, "oxy", ["CREATE TABLE Messages(id INTEGER PRIMARY KEY, sender TEXT, body TEXT, "
                                             "ts INTEGER)", "INSERT INTO Messages VALUES (1,'+919800000001','hi',"
                                             "1717236000)"])
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in android_ffs_members("Backup/FileSystem/").items():
            z.writestr(k, v)
        z.writestr("Backup/DeviceInfo.xml", OXY_XML)
        z.writestr("Backup/Parsed/oxygen_data.db", oxy_db)
    return p


IOS_FILES = {
    "HomeDomain/Library/SMS/sms.db": b"SQLite format 3\x00" + b"\x00" * 200,
    "AppDomain-net.whatsapp.WhatsApp/Documents/ChatStorage.sqlite": b"SQLite format 3\x00" + b"\x01" * 200,
    "MediaDomain/Media/DCIM/100APPLE/IMG_0001.JPG": b"\xff\xd8\xff\xe0" + b"\x00" * 64,
    "AppDomainGroup-group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite": b"SQLite format 3\x00" + b"\x02" * 99,
}


def ios_domain_ofb(tmp_path, name="ios.ofbx") -> str:
    p = str(tmp_path / name)
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in IOS_FILES.items():
            z.writestr(k, v)
        z.writestr("device.json", json.dumps({"Device": {"Manufacturer": "Apple", "Model": "iPhone 12",
                                                         "OS": "iOS", "OSVersion": "16.7.2",
                                                         "IMEI": "356789012345678"},
                                              "ExtractionType": "iTunes backup", "OxygenVersion": "15.0"}))
    return p


def physical_ofb(tmp_path, name="physical.ofb") -> tuple[str, bytes]:
    p = str(tmp_path / name)
    img = _gpt_image()
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Physical/userdata.bin", img)
        z.writestr("Physical/info.ini", "Model=Redmi Note 9\nManufacturer=Xiaomi\nExtractionType=Physical\n")
    return p, img


def _sink(tmp_path, **o):
    opts = normalise_options(o)
    d = tmp_path / "casetmp"
    d.mkdir(exist_ok=True)
    return ChildSink(str(d), opts, opts["max_expand_bytes"], 0)


def _sniff(p):
    with open(p, "rb") as f:
        head = f.read(65536)
    return sniff(head, os.path.basename(p), lambda: open(p, "rb"))


def _expand(p, tmp_path, **o):
    s = _sink(tmp_path, **o)
    ti = _sniff(p)
    try:
        expand(ti.container, Source(path=p), s, os.path.basename(p))
    except LimitReached:
        pass
    return s


def _data(ch) -> bytes:
    if ch.get("data") is not None:
        return ch["data"]
    with open(ch["tmp"], "rb") as f:
        return f.read()


def _by(s):
    return {c["member"]: c for c in s.children}


def _device(s):
    arts = [a for a in s.artifacts if a["type"] == "device.info"]
    assert len(arts) == 1
    return arts[0]["data"]


# ================================================================================================ detection
def test_sniff_by_extension_and_content(tmp_path):
    for n in ("a.ofb", "a.ofbx", "a.ofbr"):
        p = android_ofb(tmp_path, n)
        ti = _sniff(p)
        assert ti.ext == "ofb" and ti.container == "oxygen_backup" and not ti.ext_mismatch
    # renamed to .zip: recognised by the descriptor that names Oxygen Forensic
    p = str(tmp_path / "renamed.zip")
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("Backup.xml", OXY_XML)
        z.writestr("data/x.txt", "x")
    assert _sniff(p).container == "oxygen_backup"
    # an ordinary zip is not
    p2 = str(tmp_path / "plain.zip")
    with zipfile.ZipFile(p2, "w") as z:
        z.writestr("readme.txt", "oxygen is a gas")
    assert _sniff(p2).container == "zip"


def test_ofb_with_itunes_backup_is_oxygen_not_plain_itunes(tmp_path):
    root = tmp_path / "bk"
    build_itunes_backup(str(root))
    p = str(tmp_path / "iphone.ofb")
    zip_folder(str(root), p, "Backup/")
    assert _sniff(p).container == "oxygen_backup"
    s = _expand(p, tmp_path)
    m = _by(s)
    assert any(k.startswith("HomeDomain/") for k in m), sorted(m)[:10]
    mapped = [c for c in s.children if (c.get("meta") or {}).get("oxygen_mapping") == "itunes-backup"]
    assert mapped
    assert _device(s)["platform"] == "ios"
    assert s.item_meta["oxygen"]["mapped"]["itunes-backup"] == len(mapped)


def test_non_zip_blob_encrypted(tmp_path):
    p = str(tmp_path / "locked.ofbx")
    blob = b"".join(hashlib.sha256(i.to_bytes(4, "big")).digest() for i in range(4096))
    with open(p, "wb") as f:
        f.write(blob)
    ti = _sniff(p)
    assert ti.container == "oxygen_backup" and ti.encrypted
    s = _expand(p, tmp_path)
    assert s.status == "encrypted" and OX.ENCRYPTED_NOTE in s.detail
    assert s.item_meta["oxygen"]["identified_as"]["kind"] == "encrypted"
    assert not s.children
    pr = OX.probe(p)
    assert pr["encrypted"] and "without password" in pr["message"]


def test_non_zip_low_entropy_unsupported(tmp_path):
    p = str(tmp_path / "odd.ofb")
    with open(p, "wb") as f:
        f.write(b"\x00\x01OXYG" + b"\x00" * 9000)
    s = _expand(p, tmp_path)
    assert s.status == "unsupported" and "not a ZIP" in s.detail


def test_sqlite_named_ofb_stays_sqlite(tmp_path):
    p = tmp_path / "db.ofb"
    p.write_bytes(_sqlite_bytes(tmp_path, "x", ["CREATE TABLE t(a)"]))
    ti = _sniff(str(p))
    assert ti.container is None and ti.ext_mismatch
    assert OX.identify_blob(p.read_bytes()[:4096])["kind"] == "sqlite"


# ================================================================================================ layouts
def test_android_fs_layout_rerooted(tmp_path):
    p = android_ofb(tmp_path)
    s = _expand(p, tmp_path)
    m = _by(s)
    assert "system/build.prop" in m
    assert any(k.startswith("data/data/") for k in m), sorted(m)
    meta = m["system/build.prop"]["meta"]
    assert meta["oxygen_mapping"] == "device-fs" and meta["oxygen_zip_path"] == "Backup/FileSystem/system/build.prop"
    # descriptor + Oxygen's own database keep their ZIP path; the DB is left for App Finder
    assert "Backup/DeviceInfo.xml" in m
    db = m["Backup/Parsed/oxygen_data.db"]
    assert "App Finder" in db["meta"]["oxygen_note"] and "parser" not in db["meta"]
    summ = s.item_meta["oxygen"]
    assert summ["wrapper"] == "Backup/" and summ["databases_unclaimed"] == 1
    dev = _device(s)
    assert dev["platform"] == "android" and dev["model"] == "Pixel 7a"
    assert dev["container"] == "oxygen_backup"
    assert dev["extraction_type"] == "Android file system" and dev["tool_version"] == "1.2.3.4"
    assert "356789012345670" in (dev.get("imei") or [])
    assert summ["descriptor_sources"]["extraction_type"] == "Backup/DeviceInfo.xml"
    assert summ["names_oxygen"] is True


def test_ios_domain_layout(tmp_path):
    p = ios_domain_ofb(tmp_path)
    s = _expand(p, tmp_path)
    m = _by(s)
    for k, v in IOS_FILES.items():
        assert _data(m[k]) == v
        assert m[k]["meta"]["oxygen_mapping"] == "ios-domain"
    w = m["AppDomain-net.whatsapp.WhatsApp/Documents/ChatStorage.sqlite"]["meta"]
    assert w["ios_domain"] == "AppDomain-net.whatsapp.WhatsApp" and w["ios_relative_path"] == "Documents/ChatStorage.sqlite"
    dev = _device(s)
    assert dev["platform"] == "ios" and dev["model"] == "iPhone 12" and dev["os_version"] == "16.7.2"
    assert dev["tool_version"] == "15.0" and dev["extraction_type"] == "iTunes backup"
    assert any("ASSUMED" in x for x in s.item_meta["oxygen"]["layouts"])


def test_physical_image_flagged(tmp_path):
    p, img = physical_ofb(tmp_path)
    s = _expand(p, tmp_path)
    ch = _by(s)["Physical/userdata.bin"]
    assert _data(ch) == img
    pi = ch["meta"]["oxygen_physical_image"]
    assert pi["signature"] == "gpt" and pi["action"] == "add_as_disk_image" and pi["zip_path"] == "Physical/userdata.bin"
    assert s.item_meta["oxygen"]["physical_images"][0]["path"] == "Physical/userdata.bin"
    dev = _device(s)
    assert dev["model"] == "Redmi Note 9" and dev["extraction_type"] == "Physical"


def test_image_signatures():
    assert OX.image_signature(_gpt_image(8192)) == "gpt"
    ext4 = bytearray(4096)
    ext4[1080:1082] = b"\x53\xef"
    assert OX.image_signature(bytes(ext4)) == "ext4"
    assert OX.image_signature(b"\x3a\xff\x26\xed" + b"\x00" * 100) == "android-sparse"
    assert OX.image_signature(b"\x00" * 4096) is None


def test_member_limit_still_records_device(tmp_path):
    p = android_ofb(tmp_path)
    s = _expand(p, tmp_path, max_members=2)
    assert s.status == "limit"
    assert _device(s)["model"] == "Pixel 7a"


# ================================================================================================ encryption
def _zipcrypto(tmp_path, src_dir, out, pw):
    if not shutil.which("zip"):
        pytest.skip("zip CLI not available")
    subprocess.run(["zip", "-q", "-r", "-P", pw, out, "."], cwd=src_dir, check=True)


def _aes_zip(tmp_path, src_dir, out, pw, bits=256):
    z = shutil.which("7z") or shutil.which("7za") or shutil.which("7zz")
    if not z:
        pytest.skip("7-Zip CLI not available (needed to build a WinZip-AES fixture)")
    subprocess.run([z, "a", "-tzip", f"-mem=AES{bits}", f"-p{pw}", "-bd", "-y", out, "."], cwd=src_dir,
                   check=True, stdout=subprocess.DEVNULL)


def _tree(tmp_path) -> tuple[str, dict]:
    d = tmp_path / "tree"
    files = {"FileSystem/data/data/com.example/databases/a.db": b"SQLite format 3\x00" + b"A" * 5000,
             "FileSystem/system/build.prop": android_ffs_members("")["system/build.prop"],
             "Info.txt": b"Model: Galaxy S21\nManufacturer: Samsung\nOxygen Forensic Extractor\n"}
    for k, v in files.items():
        fp = d / k
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(v if isinstance(v, bytes) else v.encode())
    return str(d), files


@pytest.mark.parametrize("bits", [128, 256])
def test_winzip_aes_with_case_password(tmp_path, bits):
    d, files = _tree(tmp_path)
    out = str(tmp_path / f"aes{bits}.ofb")
    _aes_zip(tmp_path, d, out, PW, bits)
    s = _expand(out, tmp_path, passwords=["wrong", PW])
    m = _by(s)
    assert _data(m["data/data/com.example/databases/a.db"]) == files["FileSystem/data/data/com.example/databases/a.db"]
    meta = m["data/data/com.example/databases/a.db"]["meta"]
    assert meta["zip_encryption"].startswith("WinZip AES") and "integrity_warning" not in meta
    enc = s.item_meta["oxygen"]["encryption"]
    assert enc["aes"] == 3 and enc["decrypted"] == 3 and enc["aes_auth_failed"] == 0
    assert s.item_meta["oxygen"]["password_index"] == 1
    assert _device(s)["model"] == "Pixel 7a"   # build.prop (device file) wins over the descriptor


def test_winzip_aes_without_password(tmp_path):
    d, _files = _tree(tmp_path)
    out = str(tmp_path / "aes.ofb")
    _aes_zip(tmp_path, d, out, PW)
    s = _expand(out, tmp_path)
    assert s.status == "encrypted" and OX.ENCRYPTED_NOTE in s.detail
    assert all(c["status"] == "encrypted" for c in s.children)
    pr = OX.probe(out)
    assert pr["password_needed"] is True
    pr = OX.probe(out, [PW])
    assert pr["password_needed"] is False and pr["password_ok"] is True


def test_zipcrypto_with_case_password(tmp_path):
    d, files = _tree(tmp_path)
    out = str(tmp_path / "zc.ofb")
    _zipcrypto(tmp_path, d, out, PW)
    s = _expand(out, tmp_path, passwords=[PW])
    m = _by(s)
    bp = files["FileSystem/system/build.prop"]
    assert _data(m["system/build.prop"]) == (bp.encode() if isinstance(bp, str) else bp)
    assert m["system/build.prop"]["meta"]["zip_encryption"] == "ZipCrypto"
    s2 = _expand(out, tmp_path)
    assert s2.status == "encrypted"


def test_aes_tamper_detected(tmp_path):
    d, _files = _tree(tmp_path)
    out = str(tmp_path / "t.ofb")
    _aes_zip(tmp_path, d, out, PW)
    with zipfile.ZipFile(out) as zf:
        zi = next(i for i in zf.infolist() if i.filename.endswith("Info.txt"))
    raw = bytearray(open(out, "rb").read())
    lh = zi.header_offset
    nlen, xlen = struct.unpack("<HH", raw[lh + 26:lh + 30])
    pos = lh + 30 + nlen + xlen + 16 + 2 + 3       # salt(256-bit: 16) + verifier + 3 bytes into the data
    raw[pos] ^= 0x01
    open(out, "wb").write(bytes(raw))
    s = _expand(out, tmp_path, passwords=[PW])
    ch = next(c for c in s.children if c["member"].endswith("Info.txt"))
    if ch.get("status") is None:   # stored member: decrypts to altered text, flagged; deflated: may fail inflate
        assert "integrity_warning" in ch["meta"]
    assert s.item_meta["oxygen"]["encryption"]["aes_auth_failed"] >= (1 if ch.get("status") is None else 0)


# ================================================================================================ probe
def test_probe(tmp_path):
    p = android_ofb(tmp_path)
    pr = OX.probe(p)
    assert pr["platform"] == "android" and "device file system" in pr["layout"]
    assert pr["device"]["model"] == "Pixel 7a" and pr["extraction"]["extraction_type"] == "Android file system"
    assert "reverse-engineered" in pr["note"]
    p2, _img = physical_ofb(tmp_path)
    assert OX.probe(p2)["message"].startswith("Contents:")


# ================================================================================================ physical-image action
def test_extract_physical_image_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from analyser.api.app import create_app
    from analyser.core.case import Case
    p, img = physical_ofb(tmp_path)
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Oxygen", examiner="DC Test")
    db = case.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status, options) VALUES (1,'ofb',?,?, 'done',"
               " '{}')", (p, time.time()))
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, is_container, archive_depth, size, status) "
               "VALUES (1, 1, 'ev1:/', 'physical.ofb', 'ofb', 1, 0, ?, 'ok')", (os.path.getsize(p),))
    meta = {"oxygen_zip_path": "Physical/userdata.bin",
            "oxygen_physical_image": {"signature": "gpt", "zip_path": "Physical/userdata.bin",
                                      "action": "add_as_disk_image", "note": "n"}}
    db.execute("INSERT INTO items(id, evidence_id, parent_id, vpath, name, ext, archive_depth, size, sha256, stored, "
               "status, meta) VALUES (2, 1, 1, 'ev1:/!/Physical/userdata.bin', 'userdata.bin', 'bin', 1, ?, ?, 0, "
               "'ok', ?)", (len(img), hashlib.sha256(img).hexdigest(), json.dumps(meta)))
    db.commit()
    cid = case.id
    case.close()
    import analyser.api.routes.cases as RC
    monkeypatch.setattr(RC, "spawn_ingest", lambda path, job: 999999)
    with TestClient(create_app(str(ws))) as cl:
        lst = cl.get(f"/api/cases/{cid}/oxygen/physical-images").json()
        assert lst["items"][0]["id"] == 2 and lst["items"][0]["available"] and lst["items"][0]["extracted_path"] is None
        r = cl.post(f"/api/cases/{cid}/oxygen/physical-images/2/extract", json={})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["sha256"] == hashlib.sha256(img).hexdigest() and d["size"] == len(img)
        assert d["source"] == "Oxygen backup on disk" and open(d["path"], "rb").read() == img
        assert d["path"].startswith(str(ws))
        audit = cl.get(f"/api/cases/{cid}/audit").json()
        log = audit if isinstance(audit, list) else audit.get("items", [])
        assert any(e.get("action") == "oxygen.physical_image.extract" for e in log)
        assert cl.post(f"/api/cases/{cid}/oxygen/physical-images/1/extract", json={}).status_code == 400
        from analyser.ingest.image_ingest import engine_available
        if engine_available()[0]:
            r = cl.post(f"/api/cases/{cid}/oxygen/physical-images/2/extract", json={"add_as_image": True})
            assert r.status_code == 200, r.text
            assert r.json().get("evidence_id")
