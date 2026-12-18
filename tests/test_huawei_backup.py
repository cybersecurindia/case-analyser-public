"""Huawei HiSuite / KoBackup backups (analyser/ingest/logical/huawei_backup.py) and the Huawei "clone" database decoder
(analyser/extract/parsers/mobile/android/huawei.py).

Every backup here is SYNTHETIC: ``build_huawei_backup`` writes info.xml, the ``*_tb`` databases, app tars (whole and
PMS-split), an APK and media with the SAME scheme the expander implements (kobackupdec KoBackup v4: PBKDF2 ->
AES-GCM unwrapped backup key, checkMsg, per-file AES-256-CTR, AES-GCM split parts, AES-128-CTR Multimedia .enc;
HiSuite 11+: per-file AES-256-GCM with the password-derived key and checkMsgV3). These tests prove self-consistency
with that published scheme - NOT compatibility with real HiSuite / KoBackup output (docs/validation/huawei-backup.md).
"""
from __future__ import annotations

import hashlib
import hmac
import io
import os
import sqlite3
import tarfile
import zipfile

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from analyser.extract import sniff
from analyser.extract.parsers.mobile import Ctx, run_sqlite
from analyser.ingest.containers import ChildSink, LimitReached, Source, expand
from analyser.ingest.logical import huawei_backup as HW
from analyser.ingest.options import normalise_options

T0 = 1_700_000_000
PKG = "com.example.chat"
BIG = "com.example.big"


def _det(label: str, n: int) -> bytes:
    """Deterministic 'random' bytes (tests must be reproducible)."""
    out = b""
    i = 0
    while len(out) < n:
        out += hashlib.sha256(f"{label}:{i}".encode()).digest()
        i += 1
    return out[:n]


# ===================================================================================================== fixtures
def _sqlite(path, script, rows):
    con = sqlite3.connect(path)
    con.executescript(script)
    for sql, vals in rows:
        con.executemany(sql, vals)
    con.commit()
    con.close()
    with open(path, "rb") as f:
        data = f.read()
    os.remove(path)
    return data


def huawei_dbs(tmp) -> dict:
    """Plaintext Huawei clone databases (published table / column names)."""
    os.makedirs(tmp, exist_ok=True)
    ms = T0 * 1000
    d = {}
    d["contact.db"] = _sqlite(os.path.join(tmp, "c.db"), """
        CREATE TABLE raw_contacts_tb(_id INTEGER PRIMARY KEY, contact_id INTEGER, deleted INTEGER, starred INTEGER,
            times_contacted INTEGER, last_time_contacted INTEGER, account_name TEXT, account_type TEXT);
        CREATE TABLE data_tb(_id INTEGER PRIMARY KEY, raw_contact_id INTEGER, mimetype TEXT, data1 TEXT, data2 TEXT,
            data3 TEXT, data4 TEXT, data5 TEXT);""", [
        ("INSERT INTO raw_contacts_tb VALUES (?,?,?,?,?,?,?,?)",
         [(1, 1, 0, 1, 3, ms, "Phone", "com.android.huawei.phone"), (2, 2, 1, 0, 0, 0, None, None)]),
        ("INSERT INTO data_tb VALUES (?,?,?,?,?,?,?,?)",
         [(1, 1, "vnd.android.cursor.item/name", "Ravi Kumar", "Ravi", "Kumar", None, None),
          (2, 1, "vnd.android.cursor.item/phone_v2", "+91 98765 43210", "2", None, None, None),
          (3, 1, "vnd.android.cursor.item/email_v2", "Ravi@Example.test", "1", None, None, None),
          (4, 2, "vnd.android.cursor.item/name", "Old Contact", None, None, None, None),
          (5, 2, "vnd.android.cursor.item/phone_v2", "+91 90000 00001", "2", None, None, None)])])
    d["calllog.db"] = _sqlite(os.path.join(tmp, "l.db"), """
        CREATE TABLE calls_tb(_id INTEGER PRIMARY KEY, number TEXT, date INTEGER, duration INTEGER, type INTEGER,
            name TEXT, countryiso TEXT, geocoded_location TEXT, subscription_id TEXT, features INTEGER,
            presentation INTEGER);""", [
        ("INSERT INTO calls_tb VALUES (?,?,?,?,?,?,?,?,?,?,?)",
         [(1, "+919876543210", ms + 1000, 65, 2, "Ravi Kumar", "IN", "Delhi", "1", 0, 1),
          (2, "+919000000002", ms + 2000, 0, 3, None, "IN", None, "1", 0, 1),
          (3, "+919000000003", ms + 3000, 12, 1, None, "IN", None, "2", 1, 1)])])
    d["sms.db"] = _sqlite(os.path.join(tmp, "s.db"), """
        CREATE TABLE sms_tb(thread_id INTEGER, address TEXT, date INTEGER, date_sent INTEGER, read INTEGER,
            status INTEGER, type INTEGER, body TEXT, service_center TEXT, sub_id INTEGER);
        CREATE TABLE pdu_tb(_id INTEGER PRIMARY KEY, thread_id INTEGER, date INTEGER, msg_box INTEGER, sub TEXT,
            m_type INTEGER, read INTEGER);
        CREATE TABLE part_tb(_id INTEGER PRIMARY KEY, mid INTEGER, seq INTEGER, ct TEXT, name TEXT, cl TEXT,
            text TEXT, _data TEXT);
        CREATE TABLE addr_tb(_id INTEGER PRIMARY KEY, msg_id INTEGER, address TEXT, type INTEGER);""", [
        ("INSERT INTO sms_tb VALUES (?,?,?,?,?,?,?,?,?,?)",
         [(1, "+919876543210", ms + 10000, ms + 9000, 1, -1, 1, "Meet at the station at 6", None, 1),
          (1, "+919876543210", ms + 20000, ms + 20000, 1, -1, 2, "OK, on my way", None, 1)]),
        ("INSERT INTO pdu_tb VALUES (?,?,?,?,?,?,?)", [(1, 2, T0 + 30, 1, "Photo", 132, 1)]),
        ("INSERT INTO part_tb VALUES (?,?,?,?,?,?,?,?)",
         [(1, 1, 0, "text/plain", None, None, "see attached", None),
          (2, 1, 1, "image/jpeg", "img1.jpg", "img1.jpg", None, "/data/user_de/0/x/app_parts/PART_1")]),
        ("INSERT INTO addr_tb VALUES (?,?,?,?)", [(1, 1, "+919000000004", 137), (2, 1, "insert-address-token", 151)])])
    d["calendar.db"] = _sqlite(os.path.join(tmp, "k.db"), """
        CREATE TABLE Events_tb(_id INTEGER PRIMARY KEY, title TEXT, dtstart INTEGER, dtend INTEGER, allDay INTEGER,
            eventLocation TEXT, description TEXT, rrule TEXT, deleted INTEGER, duration TEXT, eventTimezone TEXT);
        CREATE TABLE Reminds_tb(_id INTEGER PRIMARY KEY, event_id INTEGER, minutes INTEGER);""", [
        ("INSERT INTO Events_tb VALUES (?,?,?,?,?,?,?,?,?,?,?)",
         [(1, "Court hearing", ms + 86400000, ms + 90000000, 0, "District Court", "bring documents", None, 0, None,
           "Asia/Kolkata"),
          (2, "Removed meeting", ms + 172800000, None, 0, None, None, None, 1, None, None)]),
        ("INSERT INTO Reminds_tb VALUES (?,?,?)", [(1, 1, 30)])])
    d["Memo.db"] = _sqlite(os.path.join(tmp, "m.db"), """
        CREATE TABLE comhuaweiproviderNotePadbackupnote_items_tb(_id INTEGER PRIMARY KEY, content TEXT,
            created INTEGER, modified INTEGER, favorite TEXT, has_attachment TEXT);
        CREATE TABLE comhuaweiproviderNotePadbackupnote_items_new_tb(_id INTEGER PRIMARY KEY, html_content TEXT,
            delete_flag TEXT, has_todo TEXT);""", [
        ("INSERT INTO comhuaweiproviderNotePadbackupnote_items_tb VALUES (?,?,?,?,?,?)",
         [(1, "Text|Locker code 4471", ms, ms + 5000, "1", "0"), (2, "Text|old note", ms, ms, "0", "0")]),
        ("INSERT INTO comhuaweiproviderNotePadbackupnote_items_new_tb VALUES (?,?,?,?)",
         [(1, "<p>Locker code 4471</p>", "0", "0"), (2, "<p>old note</p>", "1", "0")])])
    return d


def _tar(members: dict) -> bytes:
    bio = io.BytesIO()
    with tarfile.open(fileobj=bio, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data in members.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mtime = T0
            ti.mode = 0o660
            tf.addfile(ti, io.BytesIO(data))
    return bio.getvalue()


def _apk() -> bytes:
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as z:
        z.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00synthetic")
        z.writestr("classes.dex", b"dex\n035\x00synthetic")
    return bio.getvalue()


JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"synthetic-jpeg" * 20 + b"\xff\xd9"


def _ctr(key, iv, data):
    e = Cipher(algorithms.AES(key), modes.CTR(iv)).encryptor()
    return e.update(data) + e.finalize()


def _pb(pw, salt, it=5000):
    return hashlib.pbkdf2_hmac("sha256", pw, salt, it, 32)


def _col(name, v):
    if v is None:
        return f'<column name="{name}"><value Null="true" /></column>'
    if isinstance(v, bool):
        return f'<column name="{name}"><value Boolean="{str(v).lower()}" /></column>'
    if isinstance(v, int):
        return f'<column name="{name}"><value {"Long" if v > 2**31 else "Integer"}="{v}" /></column>'
    return f'<column name="{name}"><value String="{v}" /></column>'


def _row(table, cols: dict):
    return f'<row table="{table}">' + "".join(_col(k, v) for k, v in cols.items()) + "</row>"


def build_huawei_backup(root, password: str | None = None, scheme: str = "v4", with_media: bool = True) -> dict:
    """Write a synthetic backup folder. scheme: 'v4' (kobackupdec KoBackup: e_perbackupkey + checkMsg, CTR files,
    GCM split parts) or 'gcm' (HiSuite 11+: per-file GCM with the password key + checkMsgV3). Returns the
    plaintexts written (for comparison)."""
    os.makedirs(root, exist_ok=True)
    dbs = huawei_dbs(os.path.join(str(root), "..", "dbtmp"))
    app_db = huawei_dbs(os.path.join(str(root), "..", "dbtmp2"))["calllog.db"]     # any SQLite file
    chat_tar = _tar({f"{PKG}/databases/chat.db": app_db, f"{PKG}/shared_prefs/prefs.xml": b"<map/>"})
    big_tar = _tar({"databases/big.db": app_db, "files/readme.txt": b"split payload " * 200})
    apk = _apk()
    pwb = password.encode() if password else None
    bkey = _det("bkey", 32)
    rows = [
        _row("HeaderInfo", {"selectDataSize": 4500294, "autoBackup": False, "dateTime": T0 * 1000, "version": 3,
                            "miniVersion": 1}),
        _row("BackupFilePhoneInfo", {"productManufacturer": "HUAWEI", "productBrand": "HUAWEI",
                                     "productModel": "ELE-L29", "productDeviceId": "HWELE", "versionRelease": "10",
                                     "versionSdk": 29, "displayId": "ELE-L29 10.1.0.150(C636E2R1P12)",
                                     "boardPlatform": "kirin980", "snHash": "abc123hash", "romVersion": "EMUI 10.1.0"}),
        _row("BackupFileVersionInfo", {"softVersion": 100100300, "dbVersion": 1}),
    ]
    files: dict[str, bytes] = {}
    plain = {"contact.db": dbs["contact.db"], "calllog.db": dbs["calllog.db"], "sms.db": dbs["sms.db"],
             "calendar.db": dbs["calendar.db"], "Memo.db": dbs["Memo.db"], f"{PKG}.tar": chat_tar}
    v4 = pwb is not None and scheme == "v4"
    if v4:
        salt = _det("pwkey_salt", 32)
        eper = AESGCM(_pb(pwb, salt[:16])).encrypt(salt[16:], bkey, None)
        cs = _det("checkmsg", 32)
        rows.append(_row("BackupFilesTypeInfo", {"e_perbackupkey": eper.hex(), "pwkey_salt": salt.hex(), "type": 3,
                                                 "type_attch": 3, "checkMsg": (_pb(bkey, cs) + cs).hex(),
                                                 "promptMsg": None}))
    elif pwb is not None:
        rows.append(_row("BackupFilesTypeInfo", {"type": 3, "type_attch": 3}))
    for name, data in plain.items():
        stem = name.rsplit(".", 1)[0]
        table = "BackupFileModuleInfo" if name.endswith(".tar") else "BackupFileModuleInfo_SystemData"
        cols = {"name": stem, "recordTotal": 3, "type": 1}
        if pwb is None:
            files[name] = data
        else:
            enc = _det("enc:" + stem, 48)
            cols["encMsgV3"] = enc.hex()
            if v4:
                files[name] = _ctr(_pb(bkey, enc[:32]), enc[32:], data)
            else:
                files[name] = AESGCM(_pb(pwb, enc[:32])).encrypt(enc[32:], data, None)
                cs = _det("cm3:" + stem, 32)
                hk = _pb(pwb, cs).hex().encode()
                cols["checkMsgV3"] = (hmac.new(hk, files[name], hashlib.sha256).digest() + cs).hex()
        rows.append(_row(table, cols))
    # PMS split app (two parts)
    half = len(big_tar) // 2
    parts = [big_tar[:half], big_tar[half:]]
    cols = {"name": BIG, "type": 1, "isPmsSplit": True}
    if pwb is not None:
        enc = _det("enc:" + BIG, 48)
        cols["encMsgV3"] = enc.hex()
        k = _pb(bkey if v4 else pwb, enc[:32], 10000)
        parts = [AESGCM(k).encrypt(enc[32:], p, None) for p in parts]
    rows.append(_row("BackupFileModuleInfo", cols))
    for i, p in enumerate(parts):
        files[f"{BIG}.tar.{i}"] = p
    files[f"{PKG}.apk"] = apk
    media_plain = {}
    if with_media:
        # media folder named by a BackupFileModuleInfo_Media row (module-file scheme)
        if pwb is not None and v4:
            enc = _det("enc:photo", 48)
            rows.append(_row("BackupFileModuleInfo_Media", {"name": "photo", "encMsgV3": enc.hex()}))
            files["photo/DCIM/Camera/IMG_0001.jpg"] = _ctr(_pb(bkey, enc[:32]), enc[32:], JPEG)
            # Multimedia XML + .enc (AES-128-CTR, SHA-256(bkey)[:16])
            iv = _det("iv:doc", 16)
            files["document/Documents/report.pdf.enc"] = _ctr(hashlib.sha256(bkey).digest()[:16], iv,
                                                               b"%PDF-1.4 synthetic")
            files["document.xml"] = (
                "<?xml version='1.0' encoding='UTF-8' ?><Multimedia><File><Path>/storage/emulated/0/Documents/"
                f"report.pdf</Path><Iv>{iv.hex()}</Iv></File></Multimedia>").encode()
            media_plain["storage/emulated/0/Documents/report.pdf"] = b"%PDF-1.4 synthetic"
        else:
            files["photo/DCIM/Camera/IMG_0001.jpg"] = JPEG
        media_plain["storage/DCIM/Camera/IMG_0001.jpg"] = JPEG
    info = ("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><info.xml>" + "".join(rows) + "</info.xml>")
    files["info.xml"] = info.encode()
    for rel, data in files.items():
        p = os.path.join(str(root), *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
    return {"dbs": dbs, "chat_db": app_db, "apk": apk, "media": media_plain, "big_tar": big_tar}


def zip_dir(src, dst, prefix=""):
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for dp, _dns, fns in sorted(os.walk(src)):
            for fn in sorted(fns):
                p = os.path.join(dp, fn)
                z.write(p, prefix + os.path.relpath(p, src).replace(os.sep, "/"))


# ===================================================================================================== helpers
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


def _decode(db: bytes, tmp_path, name="x.db"):
    p = tmp_path / ("dec-" + name)
    p.write_bytes(db)
    con = sqlite3.connect(f"file:{p}?mode=ro&immutable=1", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return run_sqlite(con, tables, 1000, Ctx(name=name))
    finally:
        con.close()


# ===================================================================================================== tests
def test_info_xml_parse_and_device_fields(tmp_path):
    build_huawei_backup(tmp_path / "bk", password="Secret#1")
    raw = (tmp_path / "bk" / "info.xml").read_bytes()
    assert HW.is_info_xml(raw) and not HW.is_info_xml(b"<?xml version='1.0'?><info><a/></info>")
    info = HW.Info(raw)
    assert info.encrypted and info.e_perbackupkey and len(info.pwkey_salt) == 32
    dev, ext = HW.device_info(info)
    assert dev["make"] == "HUAWEI" and dev["model"] == "ELE-L29" and dev["os_version"] == "10"
    assert dev["emui_version"] == "EMUI 10.1.0" and dev["build"].startswith("ELE-L29 10.1.0.150")
    assert dev["serial_hash"] == "abc123hash" and "serial" not in dev       # a hash is not a serial number
    assert ext["extraction_start"] == T0 and ext["backup_date"] == "2023-11-14T22:13:20Z"
    assert ext["tool_version"] == "100100300" and ext["encrypted"] is True


def test_truncated_info_xml_keeps_complete_rows():
    rows = HW.parse_info_xml(b'<info.xml><row table="HeaderInfo"><column name="version"><value Integer="3" />'
                             b'</column></row><row table="BackupFilePhoneInfo"><column name="productMo')
    assert rows == [("HeaderInfo", {"version": 3})]


def test_folder_v4_encrypted_decrypts_with_case_password(tmp_path):
    root = tmp_path / "bk"
    exp = build_huawei_backup(root, password="Secret#1")
    info = root / "info.xml"
    assert _sniff_path(info).container == "huawei_backup_info"
    s = _expand(info, tmp_path, passwords=["wrong", "Secret#1"])
    m = s.item_meta["huawei_backup"]
    assert s.status is None, (s.status, s.detail, m.get("decrypt_failed_sample"))
    assert "case password #2" in m["encryption"] and "GCM tag" in m["encryption"]
    kids = _by_member(s)
    for name in ("contact.db", "calllog.db", "sms.db", "calendar.db", "Memo.db"):
        ch = kids[HW.DB_PREFIX + name]
        assert _data(ch) == exp["dbs"][name]
        assert ch["meta"]["decrypted"] and ch["meta"]["decrypt_content_verified"]
    assert _data(kids[f"data/data/{PKG}/databases/chat.db"]) == exp["chat_db"]
    assert _data(kids[f"data/data/{PKG}/shared_prefs/prefs.xml"]) == b"<map/>"
    # PMS split parts joined, authenticated, mapped under data/data/<pkg>
    assert _data(kids[f"data/data/{BIG}/databases/big.db"]) == exp["chat_db"]
    assert "GCM per part" in kids[f"data/data/{BIG}/files/readme.txt"]["meta"]["decryption"]
    # media: module-file scheme and Multimedia XML .enc
    assert _data(kids["storage/DCIM/Camera/IMG_0001.jpg"]) == exp["media"]["storage/DCIM/Camera/IMG_0001.jpg"]
    pdf = kids["storage/emulated/0/Documents/report.pdf"]
    assert _data(pdf) == b"%PDF-1.4 synthetic" and pdf["meta"]["original_path"].startswith("/storage/")
    # the plaintext APK is an item of the evidence folder: not duplicated
    assert f"data/app/{PKG}-1/base.apk" not in kids and m["plaintext_in_folder"] >= 1
    # one device record
    dev = [a for a in s.artifacts if a["type"] == "device.info"]
    assert len(dev) == 1 and dev[0]["data"]["model"] == "ELE-L29" and dev[0]["data"]["platform"] == "android"
    assert s.item_meta["mobile_device"]["container"] == "huawei_backup"


def test_folder_encrypted_without_password(tmp_path):
    root = tmp_path / "bk"
    build_huawei_backup(root, password="Secret#1")
    s = _expand(root / "info.xml", tmp_path)
    assert s.status == "encrypted" and "password required" in s.detail
    assert "case password list" in s.item_meta["huawei_backup"]["encryption"]
    assert s.children == []
    assert [a["data"]["extraction_source"] for a in s.artifacts] == [HW.TOOL + " (encrypted)"]


def test_folder_wrong_passwords_only(tmp_path):
    root = tmp_path / "bk"
    build_huawei_backup(root, password="Secret#1")
    s = _expand(root / "info.xml", tmp_path, passwords=["secret#1", "Secret#2"])
    assert s.status == "encrypted" and "none of the supplied passwords" in s.detail
    assert s.children == []


def test_unlock_tries_each_password_once(monkeypatch, tmp_path):
    """No brute force: one derivation chain per supplied password, nothing generated."""
    build_huawei_backup(tmp_path / "bk", password="Secret#1")
    info = HW.Info((tmp_path / "bk" / "info.xml").read_bytes())
    seen = []
    real = HW._pbkdf2
    monkeypatch.setattr(HW, "_pbkdf2", lambda pw, salt, it: (seen.append(pw), real(pw, salt, it))[1])
    keys, idx, _ = HW.unlock(info, ["a", "b"])
    assert keys is None and idx is None
    assert {p for p in seen if p in (b"a", b"b")} == {b"a", b"b"}
    assert all(p in (b"a", b"b") or len(p) == 32 for p in seen)    # only the supplied passwords (or derived keys)


def test_folder_hisuite_gcm_scheme(tmp_path):
    root = tmp_path / "bk"
    exp = build_huawei_backup(root, password="pass 1234", scheme="gcm", with_media=False)
    s = _expand(root / "info.xml", tmp_path, passwords=["pass 1234"])
    m = s.item_meta["huawei_backup"]
    assert s.status is None, (s.status, s.detail, m)
    assert "checkMsgV3" in m["encryption"]
    kids = _by_member(s)
    ch = kids[HW.DB_PREFIX + "sms.db"]
    assert _data(ch) == exp["dbs"]["sms.db"] and "GCM, tag verified" in ch["meta"]["decryption"]
    assert _data(kids[f"data/data/{PKG}/databases/chat.db"]) == exp["chat_db"]
    assert f"data/data/{BIG}/files/readme.txt" in kids


def test_zip_plain_backup_maps_device_paths(tmp_path):
    root = tmp_path / "Huawei" / "Backup" / "backupFiles1" / "2023-11-14_22-13-20"
    exp = build_huawei_backup(root)
    z = tmp_path / "huawei.zip"
    zip_dir(tmp_path / "Huawei", z, prefix="Huawei/")
    assert _sniff_path(z).container == "huawei_backup"
    s = _expand(z, tmp_path)
    assert s.status is None, s.detail
    kids = _by_member(s)
    pre = "Huawei/Backup/backupFiles1/2023-11-14_22-13-20/"
    assert _data(kids[pre + HW.DB_PREFIX + "contact.db"]) == exp["dbs"]["contact.db"]
    assert _data(kids[pre + f"data/data/{PKG}/databases/chat.db"]) == exp["chat_db"]
    assert _data(kids[pre + f"data/app/{PKG}-1/base.apk"]) == exp["apk"]
    assert _data(kids[pre + "storage/DCIM/Camera/IMG_0001.jpg"]) == exp["media"]["storage/DCIM/Camera/IMG_0001.jpg"]
    assert pre + "info.xml" in kids                       # descriptor kept at its ZIP path
    assert pre + "contact.db" not in kids                  # mapped, not duplicated
    assert [a["data"]["model"] for a in s.artifacts if a["type"] == "device.info"] == ["ELE-L29"]
    assert s.item_meta["huawei_backup"]["backups"][0]["encrypted"] is False


def test_zip_encrypted_backup_without_password_keeps_zip_paths(tmp_path):
    root = tmp_path / "bk"
    build_huawei_backup(root, password="Secret#1")
    z = tmp_path / "bk.zip"
    zip_dir(root, z)
    s = _expand(z, tmp_path)
    assert s.status == "encrypted"
    kids = _by_member(s)
    assert kids["contact.db"]["meta"]["huawei_note"] == "encrypted backup content (not decrypted)"
    s2 = _expand(z, tmp_path, data=True, passwords=["Secret#1"])
    assert s2.status is None and HW.DB_PREFIX + "contact.db" in _by_member(s2)


def test_info_xml_inside_container_is_metadata_only(tmp_path):
    root = tmp_path / "bk"
    build_huawei_backup(root, password="Secret#1")
    s = _expand(root / "info.xml", tmp_path, kind="huawei_backup_info", data=True)
    m = s.item_meta["huawei_backup"]
    assert s.children == [] and "metadata only" in m["note"]
    assert m["device"]["model"] == "ELE-L29"
    assert len([a for a in s.artifacts if a["type"] == "device.info"]) == 1


def test_plain_folder_not_duplicated(tmp_path):
    root = tmp_path / "bk"
    build_huawei_backup(root)
    s = _expand(root / "info.xml", tmp_path)
    m = s.item_meta["huawei_backup"]
    assert s.status is None and m["encrypted"] is False
    # only the split app (its parts are not a whole tar on their own) is expanded; the rest are evidence items
    assert all(c["member"].startswith(f"data/data/{BIG}/") for c in s.children)
    assert m["plaintext_in_folder"] >= 7


def test_nested_media_backup_is_separate(tmp_path):
    root = tmp_path / "bk"
    build_huawei_backup(root)
    build_huawei_backup(root / "media", with_media=False)
    st = HW._DirStore(str(root))
    assert not any(f.startswith("media/") for f in st.files)


def test_tar_member_mapping():
    assert HW.tar_member_path("com.a/databases/x.db", "com.a") == "data/data/com.a/databases/x.db"
    assert HW.tar_member_path("./databases/x.db", "com.a") == "data/data/com.a/databases/x.db"
    assert HW.tar_member_path("/data/data/com.a/f", "com.a") == "data/data/com.a/f"
    assert HW.tar_member_path("storage/emulated/0/a.jpg", "com.a") == "storage/emulated/0/a.jpg"


# ----------------------------------------------------------------------------------------------- decoder
def test_decoder_contacts(tmp_path):
    r = _decode(huawei_dbs(str(tmp_path / "d"))["contact.db"], tmp_path, "contact.db")
    arts, comms, meta = r
    assert meta["decoder"] == "mobile:android:huawei_backup"
    names = {a["data"].get("name"): a for a in arts if a["type"] == "contact"}
    ravi = names["Ravi Kumar"]["data"]
    assert ravi["phones"] == ["+919876543210"] and ravi["emails"] == ["ravi@example.test"]
    assert ravi["source_format"] == HW.TOOL.replace(" backup", "") + " backup"
    assert names["Old Contact"]["data"]["deleted"] is True


def test_decoder_calllog_and_comms(tmp_path):
    arts, comms, meta = _decode(huawei_dbs(str(tmp_path / "d"))["calllog.db"], tmp_path, "calllog.db")
    calls = [a for a in arts if a["type"] == "phone.call"]
    assert [c["data"]["call_type"] for c in calls] == ["outgoing", "missed", "incoming"]
    assert calls[0]["ts"] == T0 + 1 and calls[0]["data"]["duration_s"] == 65
    assert len(comms) == 3 and all(arts[c["artifact_index"]]["type"] == "phone.call" for c in comms)


def test_decoder_sms_mms(tmp_path):
    arts, comms, meta = _decode(huawei_dbs(str(tmp_path / "d"))["sms.db"], tmp_path, "sms.db")
    msgs = [a for a in arts if a["type"] == "chat.message"]
    texts = [m["data"]["text"] for m in msgs]
    assert "Meet at the station at 6" in texts and "OK, on my way" in texts and "see attached" in texts
    out = next(m for m in msgs if m["data"]["text"] == "OK, on my way")
    assert out["data"]["direction"] == "out" and out["data"]["source_table"].startswith("sms_tb")
    mms = next(m for m in msgs if m["data"]["text"] == "see attached")
    assert mms["ts"] == T0 + 30 and mms["data"]["attachment"] == ["img1.jpg"]
    assert len(comms) == 3 and all(arts[c["artifact_index"]]["type"] == "chat.message" for c in comms)


def test_decoder_calendar_and_notes(tmp_path):
    dbs = huawei_dbs(str(tmp_path / "d"))
    arts, _c, meta = _decode(dbs["calendar.db"], tmp_path, "calendar.db")
    ev = {a["data"]["summary"]: a for a in arts}
    assert ev["Court hearing"]["type"] == "calendar.event" and ev["Court hearing"]["ts"] == T0 + 86400
    assert ev["Court hearing"]["data"]["reminders_min"] == [30] and ev["Court hearing"]["data"]["location"] == \
        "District Court"
    assert ev["Removed meeting"]["data"]["deleted"] is True
    arts, _c, meta = _decode(dbs["Memo.db"], tmp_path, "Memo.db")
    notes = {a["data"]["text"]: a for a in arts}
    assert notes["Locker code 4471"]["type"] == "note" and notes["Locker code 4471"]["data"]["favorite"] is True
    assert notes["old note"]["data"]["deleted"] is True


def test_decoder_ignores_aosp_databases(tmp_path):
    p = tmp_path / "mmssms.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE sms(_id INTEGER PRIMARY KEY, address TEXT, body TEXT, date INTEGER, type INTEGER)")
    con.execute("INSERT INTO sms VALUES (1, '+911', 'x', ?, 1)", (T0 * 1000,))
    con.commit()
    con.close()
    r = _decode(p.read_bytes(), tmp_path, "mmssms.db")
    assert r[2]["decoder"] != "mobile:android:huawei_backup"


# ----------------------------------------------------------------------------------------------- end to end
def test_ingest_encrypted_backup_folder_end_to_end(tmp_path):
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    src = tmp_path / "evidence" / "HiSuite" / "backup" / "ELE-L29_2023-11-14"
    build_huawei_backup(src, password="Secret#1")
    case = Case.create(str(tmp_path / "ws"), "huawei e2e")
    cp = case.path
    _ev, job = add_evidence(case, str(tmp_path / "evidence"), "Phone", None,
                            {"workers": 0, "passwords": ["Secret#1"]}, "tester")
    case.close()
    run_job(cp, job)
    c = Case(cp)
    try:
        db = c.db
        vp = [r[0] for r in db.execute("SELECT vpath FROM items WHERE vpath LIKE '%huawei_backup/db/sms.db'")]
        assert vp, [r[0] for r in db.execute("SELECT vpath FROM items")][:40]
        types = {r[0]: r[1] for r in db.execute("SELECT type, count(*) FROM artifacts GROUP BY type")}
        assert types.get("device.info") == 1
        assert types.get("phone.call", 0) >= 3 and types.get("contact", 0) >= 2
        assert types.get("calendar.event", 0) >= 2 and types.get("note", 0) >= 2
        msgs = [r[0] for r in db.execute("SELECT title FROM artifacts WHERE type='chat.message'")]
        assert any("Meet at the station" in t for t in msgs)
        assert db.execute("SELECT count(*) FROM items WHERE vpath LIKE '%data/data/com.example.chat/databases/chat.db'"
                          ).fetchone()[0] == 1
    finally:
        c.close()
