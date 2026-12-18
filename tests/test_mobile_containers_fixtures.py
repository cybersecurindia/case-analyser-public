"""SYNTHETIC fixture generators for mobile extraction containers (no real device data anywhere).

Used by tests/test_mobile_containers.py; also runnable to write samples for manual checks:

    python -m tests.test_mobile_containers_fixtures <out_dir>

* build_clbx       Cellebrite CLBX ZIP as the public spec (github.com/cellebrite-labs/clbx README 0.3.0) describes it
* ufd_text / ufdx_text   Cellebrite .ufd (INI) / .ufdx (XML) descriptors shaped like UFED 7.x output (UfdVer 1.2)
* build_itunes_backup    iTunes/Finder backup folder: Manifest.db (iOS 10+) or Manifest.mbdb (iOS 5-9), plain or
                          ENCRYPTED (BackupKeyBag with PBKDF2-SHA256 DPSL/DPIC + PBKDF2-SHA1 SALT/ITER, RFC 3394
                          wrapped class keys, ManifestKey, per-file EncryptionKey, AES-256-CBC zero IV)
* build_adb        Android adb backup (.ab): plain / zlib / AES-256 (AOSP master-key checksum quirk)
* fs_zip           phone full-file-system dump ZIP / TAR (Android build.prop tree or iOS SystemVersion.plist tree)

Iteration counts are tiny so the tests stay fast; the real values (ITER 10000, DPIC 10,000,000, ADB 10000 rounds)
take the same code path.
"""
from __future__ import annotations

import hashlib
import io
import os
import plistlib
import sqlite3
import struct
import tarfile
import zipfile
import zlib

T0 = 1_700_000_000          # 2023-11-14T22:13:20Z


# ===================================================================================================== MessagePack
def mp_pack(o) -> bytes:
    if o is None:
        return b"\xc0"
    if o is True:
        return b"\xc3"
    if o is False:
        return b"\xc2"
    if isinstance(o, int):
        if 0 <= o <= 0x7F:
            return bytes([o])
        if -32 <= o < 0:
            return struct.pack(">b", o)
        if 0 <= o <= 0xFFFFFFFF:
            return b"\xce" + struct.pack(">I", o)
        if 0 <= o < 1 << 64 and o >= 0:
            return b"\xcf" + struct.pack(">Q", o)
        return b"\xd3" + struct.pack(">q", o)
    if isinstance(o, float):
        return b"\xcb" + struct.pack(">d", o)
    if isinstance(o, str):
        b = o.encode("utf-8")
        if len(b) < 32:
            return bytes([0xA0 | len(b)]) + b
        if len(b) < 256:
            return b"\xd9" + bytes([len(b)]) + b
        return b"\xda" + struct.pack(">H", len(b)) + b
    if isinstance(o, (bytes, bytearray)):
        if len(o) < 256:
            return b"\xc4" + bytes([len(o)]) + bytes(o)
        return b"\xc5" + struct.pack(">H", len(o)) + bytes(o)
    if isinstance(o, (list, tuple)):
        head = bytes([0x90 | len(o)]) if len(o) < 16 else b"\xdc" + struct.pack(">H", len(o))
        return head + b"".join(mp_pack(x) for x in o)
    if isinstance(o, dict):
        head = bytes([0x80 | len(o)]) if len(o) < 16 else (b"\xde" + struct.pack(">H", len(o)) if len(o) < 65536
                                                            else b"\xdf" + struct.pack(">I", len(o)))
        return head + b"".join(mp_pack(k) + mp_pack(v) for k, v in o.items())
    raise TypeError(type(o))


def _zinfo(name: str, t: float, mode: int | None = None) -> zipfile.ZipInfo:
    import time as _t
    zi = zipfile.ZipInfo(name, date_time=_t.gmtime(t)[:6])
    if mode is not None:
        zi.external_attr = (mode & 0xFFFF) << 16
    return zi


# ===================================================================================================== CLBX
def build_clbx(path: str, *, version: str = "CLBX-0.3.0", ufd: str | None = None, metadata_only: bool = True,
               symlink: bool = True) -> dict:
    """Two file systems (System '/', Data '/private/var') of a made-up iPhone. Returns {device path: bytes}."""
    sysfs = {
        "System/Library/CoreServices/SystemVersion.plist": plistlib.dumps(
            {"ProductName": "iPhone OS", "ProductVersion": "17.4.1", "ProductBuildVersion": "21E236"}),
        "Applications/Notes.app/Info.plist": b"<plist/>",
    }
    datafs = {
        "mobile/Library/SMS/sms.db": b"SQLite format 3\x00" + b"\x00" * 200,
        "mobile/Media/DCIM/100APPLE/IMG_0001.JPG": b"\xff\xd8\xff\xe0" + os.urandom(500),
        "root/Library/Lockdown/data_ark.plist": plistlib.dumps({"-DeviceName": "Test iPhone", "-TimeZone":
                                                                "Asia/Kolkata"}),
        "wireless/Library/Preferences/com.apple.commcenter.device_specific_nobackup.plist": plistlib.dumps(
            {"imei": "356789012345678", "ReportedPhoneNumber": "+919800000001",
             "LastKnownICCID": "8991000000000000001"}),
        "mobile/Library/Notes/unicode ñame.txt": "नमस्ते".encode("utf-8"),
    }
    out = {}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        z.writestr("version", version)
        for suffix, mount, files in (("1", "/", sysfs), ("2", "/private/var", datafs)):
            meta = {}
            dirs = set()
            for i, (p, data) in enumerate(sorted(files.items())):
                t = T0 + i * 10
                parts = p.split("/")
                for k in range(1, len(parts)):
                    dirs.add("/".join(parts[:k]))
                z.writestr(_zinfo(f"filesystem{suffix}/{p}", t, 0o100644), data)
                meta[p] = {"mode": 0o100644, "uid": 501, "gid": 501, "size": len(data), "inode": 1000 + i,
                           "mtime": (t + 1) * 10 ** 9 + 123, "ctime": (t + 2) * 10 ** 9, "atime": (t + 3) * 10 ** 9,
                           "btime": (t - 100) * 10 ** 9, "links": 1, "prot": 3, "xattr": {}}
                dev = (mount.strip("/") + "/" + p).strip("/")
                out[dev] = data
            for d in sorted(dirs):
                z.writestr(_zinfo(f"filesystem{suffix}/{d}/", T0, 0o40755), b"")
                meta[d] = {"mode": 0o40755, "size": 96, "mtime": T0 * 10 ** 9, "ctime": T0 * 10 ** 9,
                           "atime": (1 << 63) - 1, "btime": T0 * 10 ** 9, "prot": 0, "xattr": {"k": b"\x00"}}
            if suffix == "2" and metadata_only:   # BFU: metadata, no content
                meta["mobile/Library/Mail/Envelope Index"] = {"mode": 0o100600, "size": 4096,
                                                              "mtime": T0 * 10 ** 9, "prot": 1}
            if suffix == "2" and symlink:
                z.writestr(_zinfo("filesystem2/mobile/link", T0, 0o120777), "Library/SMS")
                meta["mobile/link"] = {"mode": 0o120777, "size": 11, "mtime": T0 * 10 ** 9}
            z.writestr(f"metadata{suffix}/metadata.msgpack", mp_pack(meta))
            z.writestr(f"metadata{suffix}/filesystem.msgpack", mp_pack({"mount_point": mount}))
        if ufd:
            z.writestr("extra/extraction.ufd", ufd)
        z.writestr("extra/keychain.plist", plistlib.dumps({"items": []}))
    return out


# ===================================================================================================== UFD / UFDX
def ufd_text(dumps: dict, *, sha: dict | None = None, model="Pixel 7a", os_="Android 14", vendor="Google",
             extraction="FullFileSystem", sections: dict | None = None) -> str:
    """dumps {key: file}; sections {key: {Type, ZIPLogicalPath}}; sha {file: hex}."""
    lines = ["[DeviceInfo]", "IMEI1=354977438494370", "IMEI2=354977438494388", f"Model={model}", f"OS={os_}",
             f"Vendor={vendor}", "", "[Dumps]"]
    lines += [f"{k}={v}" for k, v in dumps.items()]
    lines += ["", "[ExtractionStatus]", "ExtractionStatus=Success", ""]
    for k, sec in (sections or {}).items():
        lines.append(f"[{k}]")
        lines += [f"{a}={b}" for a, b in sec.items()]
        lines.append("")
    lines += ["[General]", "AcquisitionTool=Inseyets UFED_Pro_Advanced", "Version=7.69.0.123",
              "Date=28/07/2024 07:27:27 (+5.5)", "EndTime=28/07/2024 08:38:16 (+5.5)", f"ExtractionType={extraction}",
              "UfdVer=1.2", "Machine=UFED-TEST-0001", ""]
    if sha:
        lines.append("[SHA256]")
        lines += [f"{k}={v}" for k, v in sha.items()]
        lines.append("")
    lines += ["[Hash]", "HMAC=VAlY9hB4f+5Y6GJuJifsQdVsjyWgvOxTPcUZqDNSQ/0=", ""]
    return "\r\n".join(lines)


def ufdx_text(paths: list[tuple[str, str]], vendor="Google", model="Pixel 7a") -> str:
    ex = "\n".join(f'    <Extraction TransferType="{t}" Path="{p}" />' for t, p in paths)
    return ('<?xml version="1.0" encoding="utf-8"?>\n<EvidenceCollection xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
            f'EvidenceID="45f159bd-0000">\n  <DeviceInfo Vendor="{vendor}" Model="{model}" Guid="98ec76e1" />\n'
            f"  <Extractions>\n{ex}\n  </Extractions>\n</EvidenceCollection>\n")


def android_ffs_members(prefix: str = "") -> dict:
    return {
        f"{prefix}system/build.prop": (
            "# begin build properties\nro.build.id=UQ1A.240205.004\nro.build.display.id=UQ1A.240205.004\n"
            "ro.build.version.sdk=34\nro.build.version.release=14\nro.build.version.security_patch=2024-02-05\n"
            "ro.build.fingerprint=google/lynx/lynx:14/UQ1A.240205.004/1:user/release-keys\n"
            "ro.product.system.brand=google\nro.product.system.manufacturer=Google\nro.product.system.model=Pixel 7a\n"
            "ro.product.system.device=lynx\n").encode(),
        f"{prefix}vendor/build.prop": b"ro.product.vendor.model=Pixel 7a\nro.product.vendor.manufacturer=Google\n",
        f"{prefix}data/system/packages.xml": (b"<?xml version='1.0'?>\n<packages>\n"
                                             b'<package name="com.whatsapp" codePath="/data/app/x" />\n'
                                             b'<package name="org.telegram.messenger" codePath="/data/app/y" />\n'
                                             b"</packages>\n"),
        f"{prefix}data/data/com.whatsapp/databases/msgstore.db": b"SQLite format 3\x00" + b"\x00" * 100,
        f"{prefix}data/property/persistent_properties": b"\n\x1c\n\x14persist.sys.timezone\x12\x0cAsia/Kolkata",
    }


def ios_ffs_members(prefix: str = "") -> dict:
    return {
        f"{prefix}System/Library/CoreServices/SystemVersion.plist": plistlib.dumps(
            {"ProductName": "iPhone OS", "ProductVersion": "16.7.2", "ProductBuildVersion": "20H115"}),
        f"{prefix}private/var/mobile/Library/SMS/sms.db": b"SQLite format 3\x00" + b"\x00" * 100,
        f"{prefix}private/var/wireless/Library/Preferences/com.apple.commcenter.device_specific_nobackup.plist":
            plistlib.dumps({"imeis": ["356789012345678"], "ReportedPhoneNumber": "+919800000002"}),
    }


def fs_zip(path: str, members: dict):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for i, (n, d) in enumerate(members.items()):
            z.writestr(_zinfo(n, T0 + i), d)


def fs_tar(path: str, members: dict):
    with tarfile.open(path, "w") as t:
        for i, (n, d) in enumerate(members.items()):
            ti = tarfile.TarInfo(n)
            ti.size = len(d)
            ti.mtime = T0 + i
            t.addfile(ti, io.BytesIO(d))


# ===================================================================================================== iTunes backup
def _cbc_encrypt(key: bytes, data: bytes, pad: bool = True) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    if pad:
        p = 16 - len(data) % 16
        data = data + bytes([p]) * p
    e = Cipher(algorithms.AES(key), modes.CBC(b"\x00" * 16)).encryptor()
    return e.update(data) + e.finalize()


def _tlv(tag: str, v) -> bytes:
    if isinstance(v, int):
        v = struct.pack(">I", v)
    return tag.encode() + struct.pack(">I", len(v)) + v


class FakeKeybag:
    """Backup keybag with passcode-wrapped class keys 1..11 (only the classes the fixture uses matter)."""

    def __init__(self, password: str, *, iter_=5, dpic=7, dpsl=True):
        from cryptography.hazmat.primitives.keywrap import aes_key_wrap
        self.salt, self.dpsl = os.urandom(20), os.urandom(20)
        pw = password.encode()
        if dpsl:
            pw = hashlib.pbkdf2_hmac("sha256", pw, self.dpsl, dpic, 32)
        pk = hashlib.pbkdf2_hmac("sha1", pw, self.salt, iter_, 32)
        self.class_keys = {c: os.urandom(32) for c in range(1, 12)}
        blob = _tlv("VERS", 4) + _tlv("TYPE", 1) + _tlv("UUID", os.urandom(16)) + _tlv("HMCK", os.urandom(40)) + \
            _tlv("WRAP", 0) + _tlv("SALT", self.salt) + _tlv("ITER", iter_)
        if dpsl:
            blob += _tlv("DPWT", 1) + _tlv("DPIC", dpic) + _tlv("DPSL", self.dpsl)
        for c, k in self.class_keys.items():
            blob += _tlv("UUID", os.urandom(16)) + _tlv("CLAS", c) + _tlv("WRAP", 3 if c != 6 else 2) + \
                _tlv("KTYP", 0) + _tlv("WPKY", aes_key_wrap(pk, k))
        self.blob = blob

    def wrap(self, cls: int, key: bytes) -> bytes:
        from cryptography.hazmat.primitives.keywrap import aes_key_wrap
        return aes_key_wrap(self.class_keys[cls], key)


def _mbfile(rel: str, size: int, t: int, prot: int, enc: bytes | None, mode=0o100644) -> bytes:
    UID = plistlib.UID
    objs = ["$null", None, rel, {"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]}]
    root = {"$class": UID(3), "RelativePath": UID(2), "LastModified": t, "Birth": t - 1000, "LastStatusChange": t + 5,
            "Size": size, "Mode": mode, "UserID": 501, "GroupID": 501, "InodeNumber": 4242, "ProtectionClass": prot,
            "Flags": 0}
    if enc is not None:
        objs.append({"NS.data": enc, "$class": UID(5)})
        objs.append({"$classname": "NSMutableData", "$classes": ["NSMutableData", "NSData", "NSObject"]})
        root["EncryptionKey"] = UID(4)
    objs[1] = root
    return plistlib.dumps({"$version": 100000, "$archiver": "NSKeyedArchiver", "$top": {"root": UID(1)},
                           "$objects": objs}, fmt=plistlib.FMT_BINARY)


ITUNES_FILES = {
    ("AppDomain-net.whatsapp.WhatsApp", "Documents/ChatStorage.sqlite"): b"SQLite format 3\x00" + b"W" * 300,
    ("HomeDomain", "Library/SMS/sms.db"): b"SQLite format 3\x00" + b"S" * 1000,
    ("CameraRollDomain", "Media/DCIM/100APPLE/IMG_0001.HEIC"): b"\x00\x00\x00\x18ftypheic" + b"H" * 77,
    ("HomeDomain", "Library/Notes/empty.txt"): b"",
}


def build_itunes_backup(root: str, *, password: str | None = None, legacy: bool = False, files: dict | None = None,
                        missing: bool = True, dpsl: bool = True) -> dict:
    """Write a backup folder at ``root``. Returns {logical path: plaintext bytes}."""
    files = dict(files or ITUNES_FILES)
    os.makedirs(root, exist_ok=True)
    kb = FakeKeybag(password, dpsl=dpsl) if password is not None else None
    expected = {}
    info = {"Device Name": "Test iPhone", "Display Name": "Test iPhone", "Product Type": "iPhone14,5",
            "Product Name": "iPhone 13", "Product Version": "17.1.2", "Build Version": "21B101",
            "Serial Number": "F2LTESTSERIAL", "IMEI": "356789012345678", "Phone Number": "+91 98000 00003",
            "ICCID": "8991000000000000003", "Unique Identifier": "00008110-000TESTUDID",
            "Last Backup Date": __import__("datetime").datetime(2024, 3, 1, 10, 0, 0), "iTunes Version": "12.13.1"}
    with open(os.path.join(root, "Info.plist"), "wb") as f:
        plistlib.dump(info, f)
    with open(os.path.join(root, "Status.plist"), "wb") as f:
        plistlib.dump({"IsFullBackup": False, "Version": "3.3", "SnapshotState": "finished", "UUID": "X"}, f,
                      fmt=plistlib.FMT_BINARY)
    manifest = {"IsEncrypted": password is not None, "Version": "10.0", "WasPasscodeSet": True,
                "Lockdown": {"DeviceName": "Test iPhone", "ProductType": "iPhone14,5", "ProductVersion": "17.1.2",
                             "BuildVersion": "21B101", "SerialNumber": "F2LTESTSERIAL",
                             "UniqueDeviceID": "00008110-000TESTUDID"},
                "Applications": {"net.whatsapp.WhatsApp": {"CFBundleIdentifier": "net.whatsapp.WhatsApp"}}}
    if kb:
        manifest["BackupKeyBag"] = kb.blob
    rows = []
    mbdb = bytearray(b"mbdb\x05\x00")

    def s16(b: bytes | None) -> bytes:
        return b"\xff\xff" if b is None else struct.pack(">H", len(b)) + b
    for i, ((dom, rel), data) in enumerate(files.items()):
        fid = hashlib.sha1(f"{dom}-{rel}".encode()).hexdigest()
        t = T0 + 100 * i
        prot = 3
        enc_entry = None
        payload = data
        if kb:
            fk = os.urandom(32)
            enc_entry = struct.pack("<I", prot) + kb.wrap(prot, fk)
            payload = _cbc_encrypt(fk, data)
        sub = root if legacy else os.path.join(root, fid[:2])
        os.makedirs(sub, exist_ok=True)
        with open(os.path.join(sub, fid), "wb") as f:
            f.write(payload)
        expected[f"{dom}/{rel}"] = data
        rows.append((fid, dom, rel, 1, _mbfile(rel, len(data), t, prot, enc_entry)))
        mbdb += s16(dom.encode()) + s16(rel.encode()) + s16(None) + s16(hashlib.sha1(data).digest()) + s16(enc_entry)
        mbdb += struct.pack(">HQIIIIIQBB", 0o100644, 4242, 501, 501, t, t + 1, t - 1000, len(data), prot, 0)
    # a folder, a symlink, and a catalogued file whose content is absent
    rows.append((hashlib.sha1(b"HomeDomain-Library").hexdigest(), "HomeDomain", "Library", 2,
                 _mbfile("Library", 0, T0, 0, None, mode=0o40755)))
    rows.append((hashlib.sha1(b"HomeDomain-Library/link").hexdigest(), "HomeDomain", "Library/link", 4,
                 _mbfile("Library/link", 0, T0, 0, None, mode=0o120755)))
    if missing:
        rows.append((hashlib.sha1(b"HomeDomain-Library/gone.db").hexdigest(), "HomeDomain", "Library/gone.db", 1,
                     _mbfile("Library/gone.db", 10, T0, 3, None)))
    if legacy:
        with open(os.path.join(root, "Manifest.mbdb"), "wb") as f:
            f.write(bytes(mbdb))
    else:
        p = os.path.join(root, "Manifest.db.tmp")
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, "
                    "file BLOB)")
        con.execute("CREATE TABLE Properties (key TEXT PRIMARY KEY, value BLOB)")
        con.executemany("INSERT INTO Files VALUES (?,?,?,?,?)", rows)
        con.commit()
        con.close()
        with open(p, "rb") as f:
            db = f.read()
        os.remove(p)
        if kb:
            mk = os.urandom(32)
            manifest["ManifestKey"] = struct.pack("<I", 4) + kb.wrap(4, mk)
            db = _cbc_encrypt(mk, db)
        with open(os.path.join(root, "Manifest.db"), "wb") as f:
            f.write(db)
    with open(os.path.join(root, "Manifest.plist"), "wb") as f:
        plistlib.dump(manifest, f, fmt=plistlib.FMT_BINARY)
    return expected


def zip_folder(folder: str, out: str, arc_root: str = ""):
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for d, _, fs in os.walk(folder):
            for n in sorted(fs):
                p = os.path.join(d, n)
                rel = os.path.relpath(p, folder).replace(os.sep, "/")
                z.write(p, (arc_root + rel) if arc_root else rel)


# ===================================================================================================== ADB backup
ADB_MEMBERS = {
    "apps/com.example.chat/_manifest": b"1\ncom.example.chat\n100\n34\nAndroid\n0\n0\n",
    "apps/com.example.chat/db/chat.db": b"SQLite format 3\x00" + b"C" * 500,
    "apps/com.example.chat/sp/prefs.xml": b"<?xml version='1.0'?><map><string name='u'>alice</string></map>",
    "apps/com.example.chat/f/notes/a.txt": "हिन्दी notes".encode(),
    "apps/com.other.app/r/app_webview/Cookies": b"SQLite format 3\x00" + b"K" * 50,
}


def _java_chars_utf8(b: bytes) -> bytes:
    return "".join(chr(x if x < 0x80 else 0xFF00 | x) for x in b).encode("utf-8")


def build_adb(path: str, *, password: str | None = None, compressed: bool = True, version: int = 5,
              members: dict | None = None, rounds: int = 7, quirk: bool = True) -> dict:
    members = dict(members or ADB_MEMBERS)
    tb = io.BytesIO()
    with tarfile.open(fileobj=tb, mode="w", format=tarfile.PAX_FORMAT) as t:
        for i, (n, d) in enumerate(members.items()):
            ti = tarfile.TarInfo(n)
            ti.size = len(d)
            ti.mtime = T0 + i
            ti.mode = 0o600
            t.addfile(ti, io.BytesIO(d))
    payload = tb.getvalue()
    if compressed:
        payload = zlib.compress(payload)
    header = b"ANDROID BACKUP\n" + f"{version}\n{1 if compressed else 0}\n".encode()
    if password is None:
        header += b"none\n"
    else:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        us, cs = os.urandom(64), os.urandom(64)
        mk = bytes([0x80 | (x & 0x7F) for x in os.urandom(32)])   # high bytes: exercises the char[] quirk
        miv, uiv = os.urandom(16), os.urandom(16)
        pwb = password.encode() if version >= 2 else bytes(ord(c) & 0xFF for c in password)
        uk = hashlib.pbkdf2_hmac("sha1", pwb, us, rounds, 32)
        ckin = _java_chars_utf8(mk) if (version >= 2 and quirk) else mk
        ck = hashlib.pbkdf2_hmac("sha1", ckin, cs, rounds, 32)
        blob = bytes([16]) + miv + bytes([32]) + mk + bytes([32]) + ck
        p = 16 - len(blob) % 16
        blob += bytes([p]) * p
        e = Cipher(algorithms.AES(uk), modes.CBC(uiv)).encryptor()
        mkblob = e.update(blob) + e.finalize()
        header += b"AES-256\n" + us.hex().upper().encode() + b"\n" + cs.hex().upper().encode() + b"\n" + \
            str(rounds).encode() + b"\n" + uiv.hex().upper().encode() + b"\n" + mkblob.hex().upper().encode() + b"\n"
        p = 16 - len(payload) % 16
        e = Cipher(algorithms.AES(mk), modes.CBC(miv)).encryptor()
        payload = e.update(payload + bytes([p]) * p) + e.finalize()
    with open(path, "wb") as f:
        f.write(header + payload)
    return members


if __name__ == "__main__":   # write one sample of everything
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "mobile-samples"
    os.makedirs(out, exist_ok=True)
    build_clbx(os.path.join(out, "sample.clbx"))
    build_itunes_backup(os.path.join(out, "itunes-plain"))
    build_itunes_backup(os.path.join(out, "itunes-encrypted"), password="test1234")
    build_adb(os.path.join(out, "sample.ab"), password="test1234")
    fs_zip(os.path.join(out, "android-ffs.zip"), android_ffs_members("Dump/"))
    print("written to", out)
