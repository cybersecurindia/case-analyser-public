"""Huawei / Honor HiSuite and KoBackup backups (a backup folder, or a ZIP of one) - container expander.

A backup folder (phone side ``Huawei/Backup/backupFiles1/<date>/``, PC side ``HiSuite/backup/<device>_<date>/``)
holds ``info.xml`` and the backed-up data:

* ``<module>.db``   Huawei's own "clone" databases of the system apps (``contact.db``, ``calllog.db``, ``sms.db``,
                    ``calendar.db``, ``Memo.db`` ...; tables named ``<provider table>_tb``)
* ``<pkg>.tar``     an app's private data (``/data/data/<pkg>``); newer versions split it into ``<pkg>.tar.0``,
                    ``<pkg>.tar.1`` ... ("PMS split")
* ``<pkg>.apk``     the app package
* media folders     pictures / video / audio / documents, possibly ``*.enc`` files described by a ``<module>.xml``
                    (``<Multimedia><File><Path/><Iv/></File>``) or ``*.tar.enc`` archives (HiSuite 14)

``info.xml`` (root element ``<info.xml>``, ``<row table="..."><column name="..."><value String|Integer|Long|Boolean|
Null="..."/></column></row>``) names the device (``BackupFilePhoneInfo``), the backup time and format
(``HeaderInfo``, ``BackupFileVersionInfo``), the encryption parameters (``BackupFilesTypeInfo``) and one row per
module (``BackupFileModuleInfo*``: name, ``encMsgV3`` = 32-byte salt + 16-byte IV/nonce, ``checkMsgV3``,
``recordTotal``, ``isPmsSplit``, ``copyFilePath``).

Encryption (a user password chosen in KoBackup / HiSuite). The scheme is ported from **kobackupdec**
(https://github.com/RealityNet/kobackupdec, MIT, Copyright (c) 2019 Francesco "dfirfpi" Picasso, Reality Net System
Solutions) and cross-checked against the published description of **hisuite-backup-decrypt**
(https://github.com/YacoobPL/hisuite-backup-decrypt, MIT, Copyright (c) 2026 YacoobPL) for HiSuite 11+; see
docs/THIRD_PARTY.md. Only the ``cryptography`` package is used:

* backup key (KoBackup "v4"): ``K = PBKDF2-HMAC-SHA256(password, pwkey_salt[:16], 5000, 32)``;
  ``bkey = AES-256-GCM(K, nonce = pwkey_salt[16:32]).decrypt(e_perbackupkey[:32])`` (tag ``e_perbackupkey[32:]``).
  The password is confirmed by the GCM tag or by ``checkMsg`` (``PBKDF2(bkey, checkMsg[32:], 5000) ==
  checkMsg[:32]``). Without ``e_perbackupkey`` ("v3") the password itself is the backup key.
  A 10 000-iteration variant of the first PBKDF2 (reported by one recovery write-up) is tried when 5000 does not
  confirm the password.
* module files: ``key = PBKDF2(bkey, encMsgV3[:32], 5000, 32)``, AES-256-CTR with the 128-bit counter starting at
  ``encMsgV3[32:48]`` (kobackupdec, KoBackup / HiSuite <= 10), or AES-256-GCM with ``key = PBKDF2(password,
  encMsgV3[:32], 5000)``, nonce ``encMsgV3[32:48]`` and the 16-byte tag at the end of the file (HiSuite 11+). The
  tag authenticates the GCM form; the CTR form has no tag and is accepted only when the decrypted header is the
  expected one (``SQLite format 3`` for a .db, ``ustar`` for a .tar, ``PK`` for an .apk).
* PMS split parts ``<pkg>.tar.N``: AES-256-GCM per part, ``key = PBKDF2(bkey, encMsgV3[:32], 10000)``, nonce
  ``encMsgV3[32:48]``, 16-byte trailing tag; parts are joined in order into one tar.
* ``*.enc`` media described by a Multimedia XML: AES-128-CTR with ``SHA-256(bkey)[:16]`` and the file's ``<Iv>``
  (kobackupdec), or AES-256-CTR with ``scrypt(SHA-256(password), backupinfo.ini derivedSalt, N=2^15, r=8, p=2)``
  (HiSuite 14, header-checked). Media folders named by a ``BackupFileModuleInfo_Media`` row: as module files.

Passwords come ONLY from the case password list (``sink.passwords``), each tried once through the fixed scheme
variants above - nothing is guessed or brute-forced. When no password works the container status is 'encrypted'
with a clear note and the device record is still written.

Output members (device-like paths): ``data/data/<pkg>/...`` from the app tars, ``data/app/<pkg>-1/base.apk``,
``storage/...`` for media, and Huawei's own databases under ``huawei_backup/db/<name>.db`` (decoded by
analyser/extract/parsers/mobile/android/huawei.py). The container gets ``meta.huawei_backup`` and ONE
``device.info`` artifact (``meta.mobile_device``).

Entry points:

* ZIP of a backup (sniff kind ``huawei_zip``): every backup folder inside is mapped; files the backup does not
  describe (and encrypted files that could not be decrypted) keep their path in the ZIP.
* Backup FOLDER as evidence: ``info.xml`` is the container (sniff kind ``huawei_info``). When it is a real file of
  the evidence the backup is read from beside it. To avoid decoding the same data twice, only files that NEEDED
  decryption are emitted (plaintext .db / .tar / .apk files are already items of the evidence folder, and the
  ordinary tar expander opens plaintext tars). An ``info.xml`` found inside another container without its folder:
  metadata + device record only.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import os
import re
import tarfile
import tempfile
import zipfile

from ..containers import ChildSink, LimitReached, Source, _dt_to_epoch

KDF_ITER = 5000
SPLIT_ITER = 10000
TAG = 16
SAMPLE = 200
MAX_WALK = 500000
DB_PREFIX = "huawei_backup/db/"
DESCRIPTORS = ("info.xml", "backupinfo.ini", "cinfoset.dat")
MEDIA_ALIAS = {"movies": "video", "pictures": "photo", "audios": "audio"}
TOOL = "Huawei HiSuite / KoBackup backup"

_ROW = re.compile(r'<row\s+table="([^"]*)"\s*>(.*?)</row>', re.S)
_COL = re.compile(r'<column\s+name="([^"]*)"\s*>\s*<value\s+(\w+)="([^"]*)"\s*/?>', re.S)
_MM_FILE = re.compile(r"<File>(.*?)</File>", re.S | re.I)


class BackupError(ValueError):
    pass


# ================================================================================================ info.xml
def is_info_xml(data: bytes | None) -> bool:
    """True for a Huawei backup ``info.xml`` (by content, not name)."""
    if not data:
        return False
    h = data[:65536]
    return (b"<info.xml" in h[:4096] and b"<row" in h) or \
        (b'table="HeaderInfo"' in h and b'table="BackupFile' in h) or b'table="BackupFilePhoneInfo"' in h


def _val(typ: str, raw: str):
    t = typ.lower()
    if t == "null":
        return None
    s = html.unescape(raw)
    if t in ("integer", "long", "short", "byte"):
        try:
            return int(s)
        except ValueError:
            return s
    if t == "boolean":
        return s.strip().lower() == "true"
    if t in ("double", "float"):
        try:
            return float(s)
        except ValueError:
            return s
    return s


def parse_info_xml(data: bytes) -> list[tuple[str, dict]]:
    """Rows ``(table, {column: value})`` in document order. Tolerant: each complete ``<row>`` is read on its own, so
    a truncated or slightly malformed file still yields the rows before the damage."""
    text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
    out = []
    for table, body in _ROW.findall(text):
        out.append((table, {n: _val(t, v) for n, t, v in _COL.findall(body)}))
    return out


def parse_multimedia_xml(data: bytes) -> list[tuple[str, bytes]]:
    """``<Multimedia><File><Path>..</Path><Iv>..</Iv></File>`` -> [(path, iv)]."""
    text = data.decode("utf-8", "replace")
    if "<Multimedia" not in text[:4096]:
        return []
    out = []
    for body in _MM_FILE.findall(text):
        p = re.search(r"<Path>(.*?)</Path>", body, re.S | re.I)
        iv = re.search(r"<Iv>\s*([0-9a-fA-F]{32})\s*</Iv>", body, re.S | re.I)
        if p and iv:
            out.append((html.unescape(p.group(1).strip()), bytes.fromhex(iv.group(1))))
    return out


def parse_ini(data: bytes | None) -> dict:
    """backupinfo.ini (HiSuite 11+; UTF-16 with BOM or UTF-8) -> {'section.key': value} (lower-case keys)."""
    if not data:
        return {}
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    else:
        text = data.decode("utf-8-sig", "replace")
    out, sec = {}, ""
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln[0] in ";#":
            continue
        if ln.startswith("[") and ln.endswith("]"):
            sec = ln[1:-1].strip().lower()
            continue
        k, sep, v = ln.partition("=")
        if sep:
            out[f"{sec}.{k.strip().lower()}" if sec else k.strip().lower()] = v.strip()
    return out


def _unhex(v, n: int | None = None) -> bytes | None:
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        b = bytes.fromhex(v.strip())
    except ValueError:
        return None
    return b if n is None or len(b) == n else None


class Info:
    """Parsed info.xml: device rows, encryption parameters, modules."""

    def __init__(self, data: bytes):
        self.rows = parse_info_xml(data)
        self.first: dict[str, dict] = {}
        for t, c in self.rows:
            self.first.setdefault(t, c)
        types = self.first.get("BackupFilesTypeInfo") or {}
        self.e_perbackupkey = _unhex(types.get("e_perbackupkey"), 48)
        self.pwkey_salt = _unhex(types.get("pwkey_salt"), 32)
        self.check_msg = _unhex(types.get("checkMsg"), 64)
        self.type_attch = types.get("type_attch")
        self.modules: dict[str, dict] = {}        # name -> row (+ '_table')
        self.media: dict[str, dict] = {}
        self.folders: dict[str, dict] = {}        # copyFilePath -> row
        for t, c in self.rows:
            if not t.startswith("BackupFileModuleInfo") or not c.get("name"):
                continue
            row = dict(c, _table=t)
            name = str(c["name"])
            if t == "BackupFileModuleInfo_Media":
                self.media.setdefault(name, row)
            else:
                self.modules.setdefault(name, row)
                cfp = c.get("copyFilePath")
                if t == "BackupFileModuleInfo_SystemData" and isinstance(cfp, str) and cfp.startswith("/"):
                    self.folders.setdefault(cfp, row)

    @property
    def encrypted(self) -> bool:
        if self.e_perbackupkey or self.pwkey_salt or self.check_msg or self.type_attch == 3:
            return True
        return any(_unhex(r.get("encMsgV3"), 48) for r in list(self.modules.values()) + list(self.media.values()))

    def module(self, stem: str) -> dict | None:
        r = self.modules.get(stem)
        if r is None:
            low = stem.lower()
            r = next((v for k, v in self.modules.items() if k.lower() == low), None)
        return r

    def media_module(self, folder: str) -> dict | None:
        for n in (folder, MEDIA_ALIAS.get(folder.lower())):
            if n and n in self.media:
                return self.media[n]
        low = folder.lower()
        return next((v for k, v in self.media.items() if k.lower() == low), None)


_VER_COL = re.compile(r"(?i)^(emui|harmony|magic|rom|os)_?(os_?)?version$|^emuiversion$|^romversion$")


def device_info(info: Info, ini: dict | None = None) -> tuple[dict, dict]:
    """(device fields, extraction fields) - names as analyser/features/devices.py and mobile_detect use them."""
    ph = info.first.get("BackupFilePhoneInfo") or {}
    hd = info.first.get("HeaderInfo") or {}
    vi = info.first.get("BackupFileVersionInfo") or {}
    ini = ini or {}

    def g(*vals):
        for v in vals:
            if v not in (None, "", []):
                return v
        return None
    emui = None
    for _t, c in info.rows:
        for k, v in c.items():
            if v not in (None, "") and _VER_COL.match(k):
                emui = emui or str(v)
    disp = g(ph.get("displayId"))
    os_name = "HarmonyOS" if re.search(r"(?i)harmony", " ".join(str(x) for x in (disp, emui) if x)) else "Android"
    dev = {
        "platform": "android",
        "make": g(ph.get("productManufacturer"), ph.get("productBrand")),
        "brand": ph.get("productBrand"),
        "model": g(ph.get("productModel"), ini.get("headerinfo.devicename"), ini.get("headerinfo.productmodel")),
        "device": ph.get("productDeviceId"),
        "device_name": g(ini.get("headerinfo.devicename"), ini.get("headerinfo.phonename")),
        "os": os_name,
        "os_version": ph.get("versionRelease"),
        "sdk": ph.get("versionSdk"),
        "build": disp,
        "emui_version": emui,
        "board_platform": ph.get("boardPlatform"),
        "serial_hash": ph.get("snHash"),
    }
    from . import mobile_detect
    ts = None
    dt = hd.get("dateTime")
    if isinstance(dt, (int, float)) and dt > 0:
        ts = dt / 1000.0 if dt > 1e11 else float(dt)
    tool_v = g(ini.get("headerinfo.hisuiteversion"), ini.get("headerinfo.version"), ini.get("headerinfo.appversion"),
               vi.get("softVersion"))
    apps = [n for n in info.modules if "." in n]
    ext = {
        "tool": TOOL, "tool_version": str(tool_v) if tool_v is not None else None,
        "extraction_type": "Logical (Huawei HiSuite / KoBackup backup)",
        "extraction_start": ts, "backup_date": mobile_detect.iso(ts),
        "encrypted": info.encrypted,
        "backup_version": hd.get("version"), "backup_min_version": hd.get("miniVersion"),
        "backup_db_version": vi.get("dbVersion"), "backup_soft_version": vi.get("softVersion"),
        "auto_backup": hd.get("autoBackup"), "selected_data_size": hd.get("selectDataSize"),
        "modules": len(info.modules) + len(info.media) or None,
        "installed_apps": len(apps) or None,
    }
    return ({k: v for k, v in dev.items() if v not in (None, "", [])},
            {k: v for k, v in ext.items() if v not in (None, "", [])})


# ================================================================================================ crypto
def _pbkdf2(pw: bytes, salt: bytes, it: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", pw, salt, it, 32)


def _ctr(key: bytes, iv: bytes):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    return Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()


def _gcm(key: bytes, nonce: bytes, tag: bytes | None):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    return Cipher(algorithms.AES(key), modes.GCM(nonce, tag, min_tag_length=TAG) if tag else
                  modes.GCM(nonce)).decryptor()


def gcm_open(key: bytes, nonce: bytes, ct: bytes, tag: bytes) -> tuple[bytes, bool]:
    """(plaintext, tag valid). The plaintext is returned even when the tag does not verify (kobackupdec ignores the
    tag of e_perbackupkey; the password is then confirmed by checkMsg)."""
    from cryptography.exceptions import InvalidTag
    d = _gcm(key, nonce, tag)
    pt = d.update(ct)
    try:
        d.finalize()
        return pt, True
    except InvalidTag:
        return pt, False


def checkmsg_ok(bkey: bytes, check: bytes | None) -> bool:
    if not check or len(check) != 64:
        return False
    return hmac.compare_digest(_pbkdf2(bkey, check[32:], KDF_ITER), check[:32])


def checkmsg_v3_ok(pw: bytes, check_hex, read_file) -> bool:
    """HiSuite 11+ per-module check: HMAC-SHA256(hex(PBKDF2(pw, cm[32:], 5000)) as ASCII, encrypted file) == cm[:32]."""
    cm = _unhex(check_hex, 64)
    if cm is None:
        return False
    k = _pbkdf2(pw, cm[32:], KDF_ITER).hex().encode("ascii")
    h = hmac.new(k, digestmod=hashlib.sha256)
    for chunk in read_file():
        h.update(chunk)
    return hmac.compare_digest(h.digest(), cm[:32])


class Keys:
    """Keys of an unlocked backup (derivations are cached; PBKDF2 runs once per module salt)."""

    def __init__(self, pw: bytes, bkey: bytes, how: str, kdf_iter: int | None = None):
        self.pw, self.bkey, self.how, self.kdf_iter = pw, bkey, how, kdf_iter
        self._c: dict = {}
        self.verified = how != "unconfirmed"

    def k(self, which: str, salt: bytes, it: int = KDF_ITER) -> bytes:
        key = (which, salt, it)
        if key not in self._c:
            self._c[key] = _pbkdf2(self.bkey if which == "bkey" else self.pw, salt, it)
        return self._c[key]

    @property
    def media_sha(self) -> bytes:
        return hashlib.sha256(self.bkey).digest()[:16]

    def media_scrypt(self, salt: bytes) -> bytes:
        key = ("scrypt", salt)
        if key not in self._c:
            self._c[key] = hashlib.scrypt(hashlib.sha256(self.pw).digest(), salt=salt, n=2 ** 15, r=8, p=2,
                                          maxmem=64 * 1024 * 1024, dklen=32)
        return self._c[key]


def unlock(info: Info, passwords: list, probe=None) -> tuple[Keys | None, int | None, list]:
    """Try each case password once through the documented scheme variants. ``probe(pw_bytes) -> bool`` confirms a
    password on a module file when info.xml carries no verifier. Returns (keys, password index, notes)."""
    notes: list = []
    eper, salt, check = info.e_perbackupkey, info.pwkey_salt, info.check_msg
    for i, pw in enumerate(passwords):
        pwb = str(pw).encode("utf-8")
        if eper and salt:
            for it in (KDF_ITER, SPLIT_ITER):
                bkey, tag_ok = gcm_open(_pbkdf2(pwb, salt[:16], it), salt[16:], eper[:32], eper[32:])
                if tag_ok:
                    return Keys(pwb, bkey, "e_perbackupkey GCM tag", it), i, notes
                if checkmsg_ok(bkey, check):
                    return Keys(pwb, bkey, "checkMsg", it), i, notes
            continue
        if check:
            if checkmsg_ok(pwb, check):
                return Keys(pwb, pwb, "checkMsg (password as backup key)"), i, notes
            continue
        if probe is not None:
            how = probe(pwb)
            if how:
                return Keys(pwb, pwb, how), i, notes
    if eper and not salt:
        notes.append("e_perbackupkey without pwkey_salt in info.xml")
    return None, None, notes


# ================================================================================================ signatures
def file_sig(head: bytes) -> str | None:
    """Plaintext content signature of a backup file / decrypted head."""
    if head.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "tar"
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "zip"
    for magic, k in ((b"\xff\xd8\xff", "jpeg"), (b"\x89PNG", "png"), (b"GIF8", "gif"), (b"%PDF", "pdf"),
                     (b"RIFF", "riff"), (b"OggS", "ogg"), (b"ID3", "mp3"), (b"#!AMR", "amr"), (b"\x1f\x8b", "gzip"),
                     (b"<?xml", "xml"), (b"BM", "bmp")):
        if head.startswith(magic):
            return k
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "mp3"
    return None


def _expect(name: str) -> str | None:
    low = name.lower()
    if low.endswith((".db", ".db.enc")):
        return "sqlite"
    if re.search(r"\.tar(\.\d+)?(\.enc)?$", low):
        return "tar"
    if low.endswith(".apk"):
        return "zip"
    return None


# ================================================================================================ storage
def _has_own_info(d: str) -> bool:
    """A sub-folder that is a backup of its own (e.g. ``media/`` with its own info.xml): expanded by that info.xml."""
    try:
        hit = next((n for n in os.listdir(d) if n.lower() == "info.xml"), None)
        if hit is None:
            return False
        with open(os.path.join(d, hit), "rb") as f:
            return is_info_xml(f.read(65536))
    except OSError:
        return False


class _DirStore:
    def __init__(self, root: str):
        self.root = root
        self.files: list[str] = []
        for dp, dns, fns in os.walk(root):
            dns[:] = sorted(d for d in dns if not _has_own_info(os.path.join(dp, d)))
            for fn in sorted(fns):
                rel = os.path.relpath(os.path.join(dp, fn), root).replace(os.sep, "/")
                self.files.append(rel)
                if len(self.files) >= MAX_WALK:
                    return

    def path(self, rel: str) -> str:
        return os.path.join(self.root, *rel.split("/"))

    def local(self, rel: str, sink) -> tuple[str, bool]:
        return self.path(rel), False

    def size(self, rel: str) -> int:
        return os.path.getsize(self.path(rel))

    def mtime(self, rel: str):
        try:
            return os.path.getmtime(self.path(rel))
        except OSError:
            return None

    def head(self, rel: str, n: int = 4096) -> bytes:
        with open(self.path(rel), "rb") as f:
            return f.read(n)

    def read(self, rel: str, limit: int = 64 * 1024 * 1024) -> bytes | None:
        hit = next((f for f in self.files if f.lower() == rel.lower()), None)
        if hit is None:
            return None
        with open(self.path(hit), "rb") as f:
            return f.read(limit)


class _ZipStore:
    def __init__(self, zf: zipfile.ZipFile, root: str, nested: tuple = ()):
        self.zf, self.root = zf, root
        inner = tuple(n for n in nested if n != root and n.startswith(root))
        self.infos = {i.filename[len(root):]: i for i in zf.infolist()
                      if not i.is_dir() and i.filename.startswith(root)
                      and not (inner and i.filename.startswith(inner))}
        self.files = sorted(self.infos)

    def zipname(self, rel: str) -> str:
        return self.root + rel

    def local(self, rel: str, sink) -> tuple[str, bool]:
        fd, tmp = tempfile.mkstemp(prefix="hw-", suffix=".enc", dir=sink.tmp_dir)
        with os.fdopen(fd, "wb") as out, self.zf.open(self.infos[rel]) as src:
            while True:
                b = src.read(1 << 20)
                if not b:
                    break
                out.write(b)
        return tmp, True

    def size(self, rel: str) -> int:
        return self.infos[rel].file_size

    def mtime(self, rel: str):
        return _dt_to_epoch(self.infos[rel].date_time)

    def head(self, rel: str, n: int = 4096) -> bytes:
        with self.zf.open(self.infos[rel]) as f:
            return f.read(n)

    def read(self, rel: str, limit: int = 64 * 1024 * 1024) -> bytes | None:
        hit = next((f for f in self.files if f.lower() == rel.lower()), None)
        if hit is None:
            return None
        with self.zf.open(self.infos[hit]) as f:
            return f.read(limit)


def backup_roots(names) -> list[str]:
    """Folder prefixes ('' or 'a/b/') inside a ZIP that hold an info.xml next to backup data (.db / .tar / .apk /
    a sub-folder). Content is confirmed by the caller (is_info_xml)."""
    by_dir: dict[str, set] = {}
    for n in names:
        d, _, base = n.rpartition("/")
        by_dir.setdefault(d, set()).add(base.lower())
    out = []
    for d, s in by_dir.items():
        if "info.xml" not in s:
            continue
        pre = d + "/" if d else ""
        data_beside = any(re.search(r"\.(db|apk|tar(\.\d+)?|enc)$", b) for b in s) or \
            any(n.startswith(pre) and "/" in n[len(pre):] for n in names)
        if data_beside:
            out.append(pre)
    return sorted(out)


# ================================================================================================ decryption
def _tmpfile(sink) -> str:
    fd, p = tempfile.mkstemp(prefix="hw-", suffix=".bin", dir=sink.tmp_dir)
    os.close(fd)
    return p


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def _ctr_head(path: str, key: bytes, iv: bytes, n: int = 4096) -> bytes:
    with open(path, "rb") as f:
        return _ctr(key, iv).update(f.read(n))


def _ctr_file(path: str, key: bytes, iv: bytes, out: str):
    d = _ctr(key, iv)
    with open(path, "rb") as f, open(out, "wb") as o:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            o.write(d.update(b))
        o.write(d.finalize())


def _gcm_file(path: str, key: bytes, nonce: bytes, out: str, append: bool = False) -> bool:
    """Decrypt ``ciphertext || tag`` into ``out`` (appending when asked); False (and nothing kept) on a bad tag."""
    from cryptography.exceptions import InvalidTag
    size = os.path.getsize(path)
    if size < TAG:
        return False
    with open(path, "rb") as f:
        f.seek(size - TAG)
        tag = f.read(TAG)
        f.seek(0)
        d = _gcm(key, nonce, tag)
        start = os.path.getsize(out) if append and os.path.exists(out) else 0
        with open(out, "ab" if append else "wb") as o:
            left = size - TAG
            while left > 0:
                b = f.read(min(1 << 20, left))
                if not b:
                    break
                left -= len(b)
                o.write(d.update(b))
            try:
                d.finalize()
                return True
            except InvalidTag:
                o.truncate(start)
                return False


def decrypt_module_file(path: str, name: str, row: dict, keys: Keys, sink) -> tuple[str | None, str | None, bool]:
    """(temp plaintext path, scheme, content verified) for a module file; (None, reason, False) when it fails."""
    enc = _unhex(row.get("encMsgV3"), 48)
    if enc is None:
        return None, "no encMsgV3 for this module in info.xml", False
    seed, iv = enc[:32], enc[32:]
    want = _expect(name)
    ctr_keys = [("bkey", keys.k("bkey", seed))]
    if keys.bkey != keys.pw:
        ctr_keys.append(("password", keys.k("pw", seed)))
    for which, k in ctr_keys:
        sig = file_sig(_ctr_head(path, k, iv))
        if want is not None and sig == want or (want is None and sig is not None):
            out = _tmpfile(sink)
            _ctr_file(path, k, iv, out)
            return out, f"AES-256-CTR (PBKDF2 of the {'backup key' if which == 'bkey' else 'password'})", True
    out = _tmpfile(sink)
    for which, k in (("password", keys.k("pw", seed)), ("bkey", keys.k("bkey", seed))):
        if which == "bkey" and keys.bkey == keys.pw:
            continue
        if _gcm_file(path, k, iv, out):
            src = "password" if which == "password" else "backup key"
            return out, f"AES-256-GCM, tag verified (PBKDF2 of the {src})", True
    _rm(out)
    if want is None and keys.verified:    # media without a recognisable header: kobackupdec CTR, not verifiable
        out = _tmpfile(sink)
        _ctr_file(path, ctr_keys[0][1], iv, out)
        return out, "AES-256-CTR (unauthenticated; content header not recognised)", False
    return None, "no scheme produced the expected content (unsupported backup version?)", False


def decrypt_split(paths: list[str], row: dict, keys: Keys, sink) -> tuple[str | None, str | None]:
    enc = _unhex(row.get("encMsgV3"), 48)
    if enc is None:
        return None, "no encMsgV3 for this module in info.xml"
    seed, iv = enc[:32], enc[32:]
    variants = [("bkey", SPLIT_ITER), ("bkey", KDF_ITER), ("pw", SPLIT_ITER), ("pw", KDF_ITER)]
    out = _tmpfile(sink)
    for which, it in variants:
        if which == "pw" and keys.pw == keys.bkey:
            continue
        k = keys.k(which, seed, it)
        open(out, "wb").close()
        if all(_gcm_file(p, k, iv, out, append=True) for p in paths):
            return out, f"AES-256-GCM per part, tag verified (PBKDF2 x{it} of the " \
                        f"{'backup key' if which == 'bkey' else 'password'})"
    _rm(out)
    return None, "split parts did not authenticate with the confirmed password"


def decrypt_media_enc(path: str, iv: bytes, keys: Keys, ini: dict, sink) -> tuple[str | None, str | None, bool]:
    cands = [("AES-128-CTR, SHA-256(backup key) (kobackupdec)", keys.media_sha)]
    salt = _unhex(ini.get("headerinfo.derivedsalt"))
    if salt:
        cands.append(("AES-256-CTR, scrypt key (HiSuite 14)", keys.media_scrypt(salt)))
    for how, k in cands:
        if file_sig(_ctr_head(path, k, iv)):
            out = _tmpfile(sink)
            _ctr_file(path, k, iv, out)
            return out, how, True
    if keys.verified and not salt:
        out = _tmpfile(sink)
        _ctr_file(path, cands[0][1], iv, out)
        return out, cands[0][0] + " (unauthenticated; content header not recognised)", False
    return None, "media file did not decrypt to a recognisable format", False


# ================================================================================================ mapping
def tar_member_path(name: str, pkg: str) -> str | None:
    p = name.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    p = p.lstrip("/")
    if not p or p == ".":
        return None
    if re.match(r"(data/(data|user|user_de|app|misc|media)/|storage/|sdcard/)", p):
        return p
    first = p.split("/", 1)[0]
    if first == pkg:
        return "data/data/" + p
    return f"data/data/{pkg}/{p}"


def media_member_path(rel: str, xml_path: str | None = None) -> str:
    if xml_path:
        x = xml_path.replace("\\", "/")
        if re.match(r"/?(storage|sdcard|data)/", x) and not re.match(r"[A-Za-z]:", xml_path):
            return x.lstrip("/")
    top, _, rest = rel.partition("/")
    rest = rest or top
    if rest.endswith(".enc"):
        rest = rest[:-4]
    return rest if rest.startswith(("storage/", "sdcard/", "data/")) else "storage/" + rest


# ================================================================================================ expansion
def _new_summary(prefix: str) -> dict:
    return {"root": prefix or "/", "files": 0, "decrypted": 0, "decrypt_failed": 0, "tar_members": 0,
            "tar_dirs_links": 0, "plaintext_in_folder": 0, "not_described": 0}


def _note_fail(summary, rel, reason):
    summary["decrypt_failed"] += 1
    fs = summary.setdefault("decrypt_failed_sample", [])
    if len(fs) < SAMPLE:
        fs.append({"file": rel, "reason": reason})


def _emit_file(sink, member, path, temp, mtime, meta, summary):
    n_before = len(sink.children)
    if temp:
        sink.add_file(member, path, mtime=mtime)
    else:
        with open(path, "rb") as fh:
            sink.add_stream(member, fh.read, mtime=mtime, declared=os.path.getsize(path))
    summary["files"] += 1
    if len(sink.children) > n_before and sink.children[-1].get("status") is None:
        sink.children[-1]["meta"] = meta


def _emit_tar(sink, path, pkg, prefix, meta, summary, label):
    try:
        with tarfile.open(path, "r:*") as tf:
            for m in tf:
                if not m.isfile():
                    summary["tar_dirs_links"] += 1
                    continue
                dest = tar_member_path(m.name, pkg)
                if dest is None:
                    continue
                fh = tf.extractfile(m)
                if fh is None:
                    continue
                n_before = len(sink.children)
                with fh:
                    sink.add_stream(prefix + dest, fh.read, mtime=float(m.mtime) if m.mtime else None,
                                    declared=m.size)
                summary["tar_members"] += 1
                if len(sink.children) > n_before and sink.children[-1].get("status") is None:
                    sink.children[-1]["meta"] = dict(meta, tar_member=m.name, mode=oct(m.mode),
                                                     uid=m.uid, gid=m.gid)
    except LimitReached:
        raise
    except (tarfile.TarError, OSError, EOFError) as e:
        _note_fail(summary, label, f"tar: {e}")


def _process(store, sink: ChildSink, prefix: str, used: set | None, folder_form: bool) -> dict:
    """One backup root. ``used`` (ZIP form) collects the store paths that were mapped."""
    summary = _new_summary(prefix)
    raw = store.read("info.xml")
    if raw is None or not is_info_xml(raw):
        summary["error"] = "info.xml missing or not a Huawei backup descriptor"
        return summary
    info = Info(raw)
    ini_raw = store.read("backupinfo.ini")
    ini = parse_ini(ini_raw)
    dev, ext = device_info(info, ini)
    summary["device"], summary["backup"] = dev, ext
    summary["modules"] = sorted(list(info.modules) + list(info.media))[:SAMPLE]
    summary["module_records"] = {n: r.get("recordTotal") for n, r in info.modules.items()
                                 if isinstance(r.get("recordTotal"), int) and "." not in n} or None
    encrypted = info.encrypted
    summary["encrypted"] = encrypted
    files = [f for f in store.files if not os.path.basename(f).startswith("._")
             and os.path.basename(f).lower() not in (".ds_store", "thumbs.db")]
    # multimedia XMLs (path -> iv)
    mm: dict[str, tuple[str, bytes]] = {}
    for f in files:
        b = os.path.basename(f).lower()
        if b.endswith(".xml") and b != "info.xml":
            data = store.read(f, 32 * 1024 * 1024) or b""
            for p, iv in parse_multimedia_xml(data):
                norm = p.replace("\\", "/").lstrip("/").lower()
                mm.setdefault(norm, (p, iv))
                mm.setdefault("@" + norm.rsplit("/", 1)[-1], (p, iv))

    keys = None
    if encrypted:
        pws = list(sink.passwords)
        if not pws:
            summary["encryption"] = ("encrypted backup: password required (add the KoBackup / HiSuite backup "
                                     "password to the case password list and re-process)")
            sink.set_status("encrypted", "encrypted Huawei HiSuite / KoBackup backup: password required")
        else:
            keys, idx, notes = unlock(info, pws, _prober(store, info, files, sink))
            if keys is None:
                summary["encryption"] = "encrypted backup: none of the supplied passwords worked"
                if notes:
                    summary["encryption_notes"] = notes
                sink.set_status("encrypted", "encrypted Huawei HiSuite / KoBackup backup: none of the supplied "
                                             "passwords worked")
            else:
                summary["encryption"] = f"decrypted with case password #{idx + 1} (confirmed by {keys.how})"
                summary["password_index"] = idx
                if keys.kdf_iter:
                    summary["password_kdf_iterations"] = keys.kdf_iter

    # group split parts
    splits: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for f in files:
        m = re.match(r"(.*)\.tar\.(\d+)$", f)
        if m and "/" not in f:
            splits.setdefault((m.group(1), ""), []).append((int(m.group(2)), f))
    split_files = {f for parts in splits.values() for _, f in parts}

    def mark(rel):
        if used is not None:
            used.add(rel)

    base_meta = {"huawei_backup": True}
    for (pkg, _), parts in sorted(splits.items()):
        parts.sort()
        rels = [f for _, f in parts]
        row = info.module(pkg) or {}
        heads = [store.head(r, 4096) for r in rels[:1]]
        plain = heads and file_sig(heads[0]) == "tar"
        nums = [n for n, _ in parts]
        meta = dict(base_meta, backup_file=", ".join(rels), package=pkg)
        if nums != list(range(len(nums))):
            _note_fail(summary, rels[0], f"split parts missing / out of order: {nums}")
            continue
        if not plain and keys is None:
            continue
        tmp = _tmpfile(sink)
        locs = []
        try:
            for r in rels:
                locs.append(store.local(r, sink))
            if plain:
                with open(tmp, "wb") as o:
                    for p, _t in locs:
                        with open(p, "rb") as i:
                            while True:
                                b = i.read(1 << 20)
                                if not b:
                                    break
                                o.write(b)
                how = None
            else:
                _rm(tmp)
                tmp, how = decrypt_split([p for p, _t in locs], row, keys, sink)
                if tmp is None:
                    _note_fail(summary, rels[0], how)
                    continue
                summary["decrypted"] += 1
                meta.update(decrypted=True, decryption=how)
            _emit_tar(sink, tmp, pkg, prefix, meta, summary, rels[0])
            for r in rels:
                mark(r)
        finally:
            for p, t in locs:
                if t:
                    _rm(p)
            if tmp:
                _rm(tmp)

    for rel in files:
        if rel in split_files:
            continue
        base = os.path.basename(rel)
        low = base.lower()
        if low in DESCRIPTORS or low.endswith(".xml"):
            continue
        top_level = "/" not in rel
        stem = os.path.splitext(base)[0] if low.endswith((".db", ".tar", ".apk")) else base
        try:
            head = store.head(rel, 4096)
        except OSError as e:
            _note_fail(summary, rel, str(e))
            continue
        sig = file_sig(head)
        row = info.module(stem) if low.endswith((".db", ".tar")) else None
        if low.endswith(".enc") and not top_level:
            key_rel = rel.split("/", 1)[1][:-4].lower()
            hit = mm.get(key_rel) or mm.get("@" + base[:-4].lower())
            if hit is not None:
                _do_media(store, sink, rel, hit, keys, ini, prefix, summary, mark, base_meta)
                continue
        if low.endswith(".db") and (top_level or row is not None):
            kind, dest = "db", DB_PREFIX + base
        elif low.endswith(".tar") and (top_level or row is not None):
            kind, dest = "tar", None
        elif low.endswith(".apk") and top_level:
            kind, dest = "apk", f"data/app/{stem}-1/base.apk"
        elif top_level:
            summary["not_described"] += 1
            continue
        else:
            kind, dest = "media", media_member_path(rel)
            top = rel.split("/", 1)[0]
            row = info.media_module(top)
            if row is None:
                parent = "/" + rel.split("/", 1)[1].rsplit("/", 1)[0] if rel.count("/") > 1 else "/"
                row = info.folders.get(parent)
        meta = dict(base_meta, backup_file=rel)
        if kind == "tar":
            meta["package"] = stem
        expected = _expect(base)
        plaintext = (sig is not None and (expected is None or sig == expected)) or \
            (not encrypted and kind != "media") or (kind == "media" and (row is None or not encrypted))
        if plaintext:
            if folder_form:
                summary["plaintext_in_folder"] += 1
                continue
            path, temp = store.local(rel, sink)
            mtime = store.mtime(rel)
            try:
                if kind == "tar":
                    _emit_tar(sink, path, stem, prefix, meta, summary, rel)
                else:
                    _emit_file(sink, prefix + dest, path, temp, mtime, meta, summary)
                    temp = False
                mark(rel)
            finally:
                if temp:
                    _rm(path)
            continue
        if keys is None:
            continue           # encrypted, no working password: counted in the status; ZIP keeps the original
        if row is None:
            _note_fail(summary, rel, "no decryption parameters for this file in info.xml")
            continue
        path, temp = store.local(rel, sink)
        out = None
        try:
            out, how, verified = decrypt_module_file(path, base, row, keys, sink)
            if out is None:
                _note_fail(summary, rel, how)
                continue
            summary["decrypted"] += 1
            meta.update(decrypted=True, decryption=how, decrypt_content_verified=verified)
            if kind == "tar":
                _emit_tar(sink, out, stem, prefix, meta, summary, rel)
            else:
                _emit_file(sink, prefix + dest, out, True, store.mtime(rel), meta, summary)
                out = None
            mark(rel)
        finally:
            if temp:
                _rm(path)
            if out:
                _rm(out)
    if summary.get("decrypt_failed") and keys is not None:
        sink.set_status("error", f"Huawei backup: {summary['decrypt_failed']} file(s) could not be decrypted with "
                                 "the confirmed password (see meta.huawei_backup.decrypt_failed_sample)")
    return summary


def _do_media(store, sink, rel, hit, keys, ini, prefix, summary, mark, base_meta):
    xml_path, iv = hit
    if keys is None:
        return
    path, temp = store.local(rel, sink)
    out = None
    try:
        out, how, verified = decrypt_media_enc(path, iv, keys, ini, sink)
        if out is None:
            _note_fail(summary, rel, how)
            return
        summary["decrypted"] += 1
        meta = dict(base_meta, backup_file=rel, original_path=xml_path, decrypted=True, decryption=how,
                    decrypt_content_verified=verified)
        _emit_file(sink, prefix + media_member_path(rel, xml_path), out, True, store.mtime(rel), meta, summary)
        out = None
        mark(rel)
    finally:
        if temp:
            _rm(path)
        if out:
            _rm(out)


def _prober(store, info: Info, files: list, sink):
    """Password confirmation when info.xml has no checkMsg / e_perbackupkey: checkMsgV3 of the smallest module
    file, else a decryption of its header."""
    cands = []
    for f in files:
        b = os.path.basename(f)
        if b.lower().endswith((".db", ".tar")):
            row = info.module(os.path.splitext(b)[0])
            if row is not None and _unhex(row.get("encMsgV3"), 48) and file_sig(store.head(f, 4096)) is None:
                cands.append((store.size(f), f, row))
    cands.sort(key=lambda x: (x[0], x[1]))
    if not cands:
        return None
    _size, rel, row = cands[0]

    def probe(pwb: bytes):
        if row.get("checkMsgV3"):
            def chunks():
                path, temp = store.local(rel, sink)
                try:
                    with open(path, "rb") as fh:
                        while True:
                            b = fh.read(1 << 20)
                            if not b:
                                break
                            yield b
                finally:
                    if temp:
                        _rm(path)
            if checkmsg_v3_ok(pwb, row["checkMsgV3"], chunks):
                return "checkMsgV3"
        k = Keys(pwb, pwb, "unconfirmed")
        path, temp = store.local(rel, sink)
        try:
            out, how, verified = decrypt_module_file(path, os.path.basename(rel), row, k, sink)
        finally:
            if temp:
                _rm(path)
        if out:
            _rm(out)
            if verified:
                return f"decryption of {os.path.basename(rel)} ({how})"
        return None
    return probe


def _record_device(sink: ChildSink, summaries: list[dict]):
    from . import mobile_detect
    for s in summaries:
        if s.get("device") or s.get("backup"):
            info = dict(s.get("device") or {"platform": "android"})
            info["extraction_source"] = TOOL + (" (encrypted)" if s.get("encrypted") else "")
            mobile_detect.record(sink, info, "huawei_backup", "huawei:android:device", extraction=s.get("backup"))
            return


def expand_huawei_zip(src: Source, sink: ChildSink):
    f = src.open()
    try:
        zf = zipfile.ZipFile(f)
    except zipfile.BadZipFile:
        f.close()
        raise
    with f, zf:
        names = [i.filename for i in zf.infolist() if not i.is_dir()]
        roots = []
        for r in backup_roots(names):
            try:
                with zf.open(r + "info.xml") as fh:
                    if is_info_xml(fh.read(65536)):
                        roots.append(r)
            except (KeyError, RuntimeError, zipfile.BadZipFile):
                continue
        summaries: list[dict] = []
        meta = {"form": "zip", "backups": summaries}
        sink.item_meta["huawei_backup"] = meta
        used: set = set()
        if sink.passwords:
            zf.setpassword(sink.passwords[0].encode("utf-8"))
        try:
            for r in roots:
                st = _ZipStore(zf, r, tuple(roots))
                ru: set = set()
                summaries.append(_process(st, sink, r, ru, folder_form=False))
                used.update(r + x for x in ru)
            n_other = 0
            for zi in zf.infolist():
                if zi.is_dir() or zi.filename in used:
                    continue
                n_other += 1
                mtime = _dt_to_epoch(zi.date_time)
                if zi.flag_bits & 1 and not sink.passwords:
                    sink.add_placeholder(zi.filename, "encrypted", "encrypted ZIP member (password required)",
                                         size=zi.file_size, mtime=mtime)
                    continue
                n_before = len(sink.children)
                with zf.open(zi) as fh:
                    sink.add_stream(zi.filename, fh.read, mtime, zi.compress_size, zi.file_size)
                root = next((r for r in roots if zi.filename.startswith(r)), None)
                if len(sink.children) > n_before and root is not None and sink.children[-1].get("status") is None:
                    base = zi.filename.rsplit("/", 1)[-1].lower()
                    if base not in DESCRIPTORS and not base.endswith(".xml"):
                        s = next((x for x in summaries if x.get("root") == (root or "/")), {})
                        locked = s.get("encrypted") and s.get("password_index") is None
                        sink.children[-1]["meta"] = {"huawei_note": "encrypted backup content (not decrypted)"
                                                     if locked else "kept at its path in the ZIP"}
            meta["kept_zip_path"] = n_other
        finally:
            _record_device(sink, summaries)


def expand_huawei_folder(src: Source, sink: ChildSink, outer_name: str = ""):
    """info.xml of a backup folder (an evidence file): read the backup from beside it."""
    from .ufd import _is_real
    with src.open() as f:
        raw = f.read(64 * 1024 * 1024)
    meta: dict = {"form": "folder"}
    sink.item_meta["huawei_backup"] = meta
    if not is_info_xml(raw):
        meta["note"] = "not a Huawei backup info.xml"
        return
    if not _is_real(src.path, sink):
        dev, ext = device_info(Info(raw))
        meta.update({"device": dev, "backup": ext, "encrypted": ext.get("encrypted"),
                     "note": "info.xml inside a container without its backup folder: metadata only (add the "
                             "backup folder, or a ZIP of it, as evidence to decode its content)"})
        _record_device(sink, [meta])
        return
    root = os.path.dirname(os.path.abspath(src.path))
    s = None
    try:
        s = _process(_DirStore(root), sink, "", None, folder_form=True)
        meta.update(s)
        meta["note"] = ("decrypted content is listed under device paths (data/data/<pkg>, data/app, storage, "
                        f"{DB_PREFIX}); plaintext backup files are items of the evidence folder and are not "
                        "duplicated")
    finally:
        if s is not None:
            _record_device(sink, [s])


def probe_folder(folder: str, passwords: list | None = None) -> dict:
    """Cheap description for the Add-evidence wizard: device, backup, encryption and whether a password works."""
    st = _DirStore(folder)
    raw = st.read("info.xml")
    if raw is None or not is_info_xml(raw):
        return {"supported": False}
    info = Info(raw)
    dev, ext = device_info(info, parse_ini(st.read("backupinfo.ini")))
    out = {"supported": True, "platform": "android", "device": dev, "extraction": ext,
           "encrypted": info.encrypted, "modules": len(info.modules) + len(info.media)}
    if info.encrypted:
        pws = [p for p in (passwords or []) if p]
        out["password_required"] = True
        if pws:
            keys, idx, _n = unlock(info, pws)
            out["password_ok"] = keys is not None if (info.check_msg or info.e_perbackupkey) else None
            if keys is not None:
                out["password_index"] = idx
    return out


__all__ = ["expand_huawei_zip", "expand_huawei_folder", "is_info_xml", "parse_info_xml", "parse_multimedia_xml",
           "parse_ini", "Info", "device_info", "unlock", "Keys", "backup_roots", "decrypt_module_file",
           "decrypt_split", "decrypt_media_enc", "tar_member_path", "media_member_path", "probe_folder",
           "file_sig", "LimitReached"]
