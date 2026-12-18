"""iTunes / Finder iOS backups (a backup folder, or a ZIP of one) - container expander.

A backup folder holds ``Info.plist``, ``Manifest.plist``, ``Status.plist``, the file catalogue (``Manifest.db``
SQLite since iOS 10, ``Manifest.mbdb`` binary before) and the files themselves under hashed names
(``<xx>/<sha1(domain-relativePath)>`` since iOS 10, ``<sha1>`` at the top before).

Expansion maps every catalogued file to its LOGICAL path ``<Domain>/<relativePath>`` (e.g.
``AppDomain-net.whatsapp.WhatsApp/Documents/ChatStorage.sqlite``) with the times the catalogue records
(LastModified -> mtime, Birth -> ctime column; status-change time, mode, uid/gid, inode, protection class and the
backup file id go to the child's meta). Symbolic links and folders are counted, not emitted.

Two entry points:

* ZIP of a backup (sniff kind ``itunes_zip``): the ZIP itself is the container. Members under each backup folder
  are mapped; the descriptor files (``Info.plist`` ...) and anything the catalogue does not describe keep their
  path in the ZIP.
* Backup FOLDER as evidence: ``Manifest.plist`` is the container (sniff kind ``itunes_manifest``, recognised by its
  keys). When it is a real evidence file, the catalogue and the hashed files are read from beside it. The hashed
  files are ALSO items of the evidence under their hashed names (the folder scan adds them; see docs/MOBILE.md).
  A Manifest.plist found inside another container without its folder: metadata only.

Encrypted backups (``IsEncrypted``): ``Manifest.plist`` ``BackupKeyBag`` is unlocked with each case password
(PBKDF2-HMAC-SHA256 with DPSL/DPIC (iOS 10.2+), then PBKDF2-HMAC-SHA1 with SALT/ITER; class keys AES-unwrapped,
RFC 3394), ``ManifestKey`` decrypts ``Manifest.db`` (AES-256-CBC, zero IV) and every file has its own key in its
catalogue record (``EncryptionKey``, wrapped with its protection class key; content AES-256-CBC, zero IV,
truncated to the recorded size). Legacy ``Manifest.mbdb`` backups carry the wrapped key in the record. Only the
``cryptography`` package is used. When no password works the container status is 'encrypted' with a clear note.

The container gets ``meta.itunes_backup`` and ONE device record (``meta.mobile_device`` + ``device.info``) from
Info.plist / Manifest.plist (Lockdown) / Status.plist.
"""
from __future__ import annotations

import hashlib
import os
import plistlib
import sqlite3
import struct
import tempfile
import zipfile

from ..containers import ChildSink, LimitReached, Source, _dt_to_epoch
from . import mobile_detect

FLAG_FILE, FLAG_DIR, FLAG_LINK = 1, 2, 4
WRAP_PASSCODE = 2
SAMPLE = 200
DESCRIPTORS = ("info.plist", "manifest.plist", "status.plist", "manifest.db", "manifest.mbdb", "manifest.mbdx",
               "manifest.db-wal", "manifest.db-shm")


class BackupError(ValueError):
    pass


class WrongPassword(BackupError):
    pass


# ================================================================================================ crypto
def _aes_unwrap(kek: bytes, wrapped: bytes) -> bytes:
    from cryptography.hazmat.primitives.keywrap import InvalidUnwrap, aes_key_unwrap
    try:
        return aes_key_unwrap(kek, wrapped)
    except (InvalidUnwrap, ValueError) as e:
        raise WrongPassword("key unwrap failed (wrong password)") from e


def parse_keybag(data: bytes) -> tuple[dict, dict]:
    """BackupKeyBag TLV -> (header attributes, {class: {CLAS WRAP KTYP WPKY UUID}})."""
    attrs: dict = {}
    classes: dict = {}
    cur = None
    off = 0
    while off + 8 <= len(data):
        tag = data[off:off + 4].decode("ascii", "replace")
        ln = struct.unpack(">I", data[off + 4:off + 8])[0]
        val = data[off + 8:off + 8 + ln]
        off += 8 + ln
        v = struct.unpack(">I", val)[0] if ln == 4 else val
        if tag == "UUID":
            if "UUID" not in attrs:
                attrs["UUID"] = v
                continue
            if cur is not None and "CLAS" in cur:
                classes[cur["CLAS"] & 0xF] = cur
            cur = {"UUID": v}
        elif cur is not None and tag in ("CLAS", "WRAP", "KTYP", "WPKY"):
            cur[tag] = v
        else:
            attrs.setdefault(tag, v)
    if cur is not None and "CLAS" in cur:
        classes[cur["CLAS"] & 0xF] = cur
    return attrs, classes


class Keybag:
    """Backup keybag unlocked with a password (derivation runs once per password)."""

    def __init__(self, blob: bytes, password: str):
        self.attrs, self.classes = parse_keybag(blob)
        if "SALT" not in self.attrs or "ITER" not in self.attrs:
            raise BackupError("keybag has no SALT/ITER")
        pw = password.encode("utf-8")
        if "DPSL" in self.attrs and "DPIC" in self.attrs:
            pw = hashlib.pbkdf2_hmac("sha256", pw, self.attrs["DPSL"], int(self.attrs["DPIC"]), 32)
        self.passcode_key = hashlib.pbkdf2_hmac("sha1", pw, self.attrs["SALT"], int(self.attrs["ITER"]), 32)
        self.keys: dict[int, bytes] = {}
        # verify on the first passcode-wrapped class key: a wrong password fails the RFC 3394 integrity check
        tried = False
        for c, ck in sorted(self.classes.items()):
            if "WPKY" in ck and int(ck.get("WRAP", 0)) & WRAP_PASSCODE:
                self.keys[c] = _aes_unwrap(self.passcode_key, ck["WPKY"])
                tried = True
                break
        if not tried:
            raise BackupError("keybag has no passcode-wrapped class key")

    def class_key(self, c: int) -> bytes:
        c &= 0xF
        if c not in self.keys:
            ck = self.classes.get(c)
            if not ck or "WPKY" not in ck:
                raise BackupError(f"no class key {c} in the keybag")
            self.keys[c] = _aes_unwrap(self.passcode_key, ck["WPKY"])
        return self.keys[c]

    def unwrap(self, cls: int, wrapped: bytes) -> bytes:
        return _aes_unwrap(self.class_key(cls), wrapped)


def unlock(manifest: dict, passwords: list) -> tuple[Keybag | None, int | None, list]:
    """(keybag, index of the password that worked, errors) - keybag None when no password works."""
    blob = manifest.get("BackupKeyBag")
    if not isinstance(blob, (bytes, bytearray)):
        raise BackupError("Manifest.plist has no BackupKeyBag")
    errs = []
    for i, pw in enumerate(passwords):
        try:
            kb = Keybag(bytes(blob), pw)
            mk = manifest.get("ManifestKey")
            if isinstance(mk, (bytes, bytearray)) and len(mk) > 4:
                kb.unwrap(struct.unpack("<I", mk[:4])[0], bytes(mk[4:]))   # must also unwrap
            return kb, i, errs
        except WrongPassword:
            continue
        except BackupError as e:
            errs.append(str(e))
            break
    return None, None, errs


def cbc_decrypt(key: bytes, data: bytes, size: int | None = None) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    d = Cipher(algorithms.AES(key), modes.CBC(b"\x00" * 16)).decryptor()
    n = len(data) - len(data) % 16
    out = d.update(data[:n]) + d.finalize()
    if size is not None:
        return out[:size]
    p = out[-1] if out else 0
    if 1 <= p <= 16 and out[-p:] == bytes([p]) * p:
        return out[:-p]
    return out


class CbcReader:
    """Streaming AES-256-CBC (zero IV) decryption of a backup file; output truncated to ``size`` (or PKCS#7-unpadded
    when the size is not recorded)."""

    def __init__(self, read, key: bytes, size: int | None):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        self._read = read
        self._dec = Cipher(algorithms.AES(key), modes.CBC(b"\x00" * 16)).decryptor()
        self.size = size
        self.out = 0
        self.held = b""
        self.pending = b""
        self.carry = b""
        self.eof = False
        self.trailing = 0      # ciphertext bytes that were not a whole AES block (damaged / truncated file)

    def _fill(self):
        c = self._read(1 << 20)
        if not c:
            self.trailing = len(self.carry)
            tail = self.held + self._dec.finalize()
            if self.size is None and tail:
                p = tail[-1]
                if 1 <= p <= 16 and tail[-p:] == bytes([p]) * p:
                    tail = tail[:-p]
            self.pending += tail
            self.held = b""
            self.eof = True
            return
        c = self.carry + c
        n = len(c) - len(c) % 16
        self.carry = c[n:]
        p = self.held + self._dec.update(c[:n])
        if len(p) > 16:
            self.pending += p[:-16]
            self.held = p[-16:]
        else:
            self.held = p

    def read(self, n: int = -1) -> bytes:
        n = 1 << 20 if n is None or n < 0 else n
        while len(self.pending) < n and not self.eof:
            self._fill()
        out, self.pending = self.pending[:n], self.pending[n:]
        if self.size is not None:
            out = out[:max(self.size - self.out, 0)]
        self.out += len(out)
        return out


# ================================================================================================ catalogue
def _uid(v):
    return isinstance(v, plistlib.UID)


def mbfile(blob: bytes | None) -> dict:
    """Files.file (NSKeyedArchiver MBFile) -> plain dict (RelativePath, Size, LastModified, Birth, LastStatusChange,
    Mode, UserID, GroupID, InodeNumber, ProtectionClass, Flags, EncryptionKey (bytes), Target, ...)."""
    if not blob:
        return {}
    try:
        pl = plistlib.loads(blob)
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(pl, dict) or "$objects" not in pl:
        return pl if isinstance(pl, dict) else {}
    objs = pl["$objects"]

    def res(v, depth=0):
        if depth > 8:
            return None
        if _uid(v):
            try:
                v = objs[v.data]
            except (IndexError, TypeError):
                return None
        if v == "$null":
            return None
        if isinstance(v, dict):
            if "NS.data" in v:
                return res(v["NS.data"], depth + 1)
            if "NS.string" in v:
                return res(v["NS.string"], depth + 1)
        return v
    top = (pl.get("$top") or {}).get("root")
    root = res(top)
    if not isinstance(root, dict):
        return {}
    return {k: res(v) for k, v in root.items() if k != "$class"}


def read_manifest_db(path: str):
    """Rows (fileID, domain, relativePath, flags, file blob) of a plaintext Manifest.db on disk."""
    con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(Files)")}
        if not {"fileID", "domain", "relativePath"} <= cols:
            raise BackupError("Manifest.db has no Files table")
        sel = ", ".join(c if c in cols else "NULL" for c in ("fileID", "domain", "relativePath", "flags", "file"))
        for r in con.execute(f"SELECT {sel} FROM Files ORDER BY domain, relativePath"):
            yield r
    finally:
        con.close()


def _mbdb_str(b: bytes, off: int) -> tuple[bytes | None, int]:
    n = struct.unpack(">H", b[off:off + 2])[0]
    off += 2
    if n == 0xFFFF:
        return None, off
    return b[off:off + n], off + n


def parse_mbdb(b: bytes):
    """Manifest.mbdb (iOS 5-9) records: dict(domain, path, target, digest, enckey, mode, inode, uid, gid, mtime,
    atime, ctime, size, prot, props, file_id)."""
    if not b.startswith(b"mbdb\x05\x00"):
        raise BackupError("not a Manifest.mbdb (bad magic)")
    off = 6
    while off < len(b):
        try:
            dom, off = _mbdb_str(b, off)
            path, off = _mbdb_str(b, off)
            target, off = _mbdb_str(b, off)
            digest, off = _mbdb_str(b, off)
            enc, off = _mbdb_str(b, off)
            mode, inode, uid, gid, mt, at, ct, size, prot, nprop = struct.unpack(">HQIIIIIQBB", b[off:off + 40])
            off += 40
            props = {}
            for _ in range(nprop):
                k, off = _mbdb_str(b, off)
                v, off = _mbdb_str(b, off)
                if k is not None:
                    props[k.decode("utf-8", "replace")] = v
        except struct.error as e:
            raise BackupError(f"Manifest.mbdb truncated at offset {off}") from e
        d = (dom or b"").decode("utf-8", "replace")
        p = (path or b"").decode("utf-8", "replace")
        yield {"domain": d, "path": p, "target": (target or b"").decode("utf-8", "replace") or None,
               "enckey": enc, "mode": mode, "inode": inode, "uid": uid, "gid": gid, "mtime": mt, "atime": at,
               "ctime": ct, "size": size, "prot": prot, "props": props,
               "file_id": hashlib.sha1(f"{d}-{p}".encode("utf-8")).hexdigest()}


# ================================================================================================ device info
def device_info(info: dict | None, manifest: dict | None, status: dict | None) -> tuple[dict, dict]:
    info = info if isinstance(info, dict) else {}
    manifest = manifest if isinstance(manifest, dict) else {}
    status = status if isinstance(status, dict) else {}
    lock = manifest.get("Lockdown") if isinstance(manifest.get("Lockdown"), dict) else {}

    def g(*vals):
        for v in vals:
            if v not in (None, ""):
                return v
        return None
    ptype = g(info.get("Product Type"), lock.get("ProductType"))
    dev = {
        "platform": "ios", "make": "Apple",
        "model": g(info.get("Product Name"), ptype), "product_type": ptype,
        "device_name": g(info.get("Device Name"), info.get("Display Name"), lock.get("DeviceName")),
        "os": "iPadOS" if str(ptype or "").startswith("iPad") else "iOS",
        "os_version": g(info.get("Product Version"), lock.get("ProductVersion")),
        "build": g(info.get("Build Version"), lock.get("BuildVersion")),
        "serial": g(info.get("Serial Number"), lock.get("SerialNumber")),
        "imei": [str(x) for x in (info.get("IMEI"), info.get("IMEI 2")) if x] or None,
        "meid": info.get("MEID"),
        "phone_numbers": [str(x) for x in (info.get("Phone Number"), info.get("Phone Number 2")) if x] or None,
        "iccid": [str(x) for x in (info.get("ICCID"), info.get("ICCID 2")) if x] or None,
        "udid": g(info.get("Unique Identifier"), info.get("Target Identifier"), lock.get("UniqueDeviceID")),
    }
    last = mobile_detect.epoch(g(info.get("Last Backup Date"), status.get("Date"), manifest.get("Date")))
    ext = {
        "tool": "iTunes / Finder backup", "tool_version": info.get("iTunes Version"),
        "extraction_type": "Logical (iTunes / Finder backup)",
        "extraction_start": last, "backup_date": mobile_detect.iso(last),
        "encrypted": bool(manifest.get("IsEncrypted")),
        "backup_version": g(manifest.get("Version"), status.get("Version")),
        "full_backup": status.get("IsFullBackup"), "snapshot_state": status.get("SnapshotState"),
        "passcode_set": manifest.get("WasPasscodeSet"),
        "installed_apps": len(manifest.get("Applications") or {}) or None,
    }
    return ({k: v for k, v in dev.items() if v not in (None, "", [])},
            {k: v for k, v in ext.items() if v not in (None, "", [])})


def is_manifest_plist(data: bytes) -> bool:
    pl = mobile_detect.load_plist(data)
    return isinstance(pl, dict) and ("BackupKeyBag" in pl or isinstance(pl.get("Lockdown"), dict)) \
        and ("IsEncrypted" in pl or "Lockdown" in pl)


def backup_roots(names) -> list[str]:
    """Folder prefixes ('' or 'a/b/') inside a ZIP that hold a backup (Manifest.plist + Manifest.db/mbdb)."""
    by_dir: dict[str, set] = {}
    for n in names:
        d, _, base = n.rpartition("/")
        by_dir.setdefault(d, set()).add(base.lower())
    out = []
    for d, s in by_dir.items():
        if "manifest.plist" in s and ("manifest.db" in s or "manifest.mbdb" in s):
            out.append(d + "/" if d else "")
    return sorted(out)


# ================================================================================================ storage
class _ZipStore:
    def __init__(self, zf: zipfile.ZipFile, root: str):
        self.zf, self.root = zf, root
        self.names = {i.filename: i for i in zf.infolist() if not i.is_dir()}

    def find(self, fid: str):
        for n in (f"{self.root}{fid[:2]}/{fid}", f"{self.root}{fid}"):
            if n in self.names:
                return n
        return None

    def open(self, key):
        return self.zf.open(self.names[key])

    def size(self, key):
        zi = self.names[key]
        return zi.file_size, zi.compress_size

    def read(self, rel: str) -> bytes | None:
        for n, zi in self.names.items():
            if n.lower() == (self.root + rel).lower():
                with self.zf.open(zi) as f:
                    return f.read()
        return None


class _DirStore:
    def __init__(self, root: str):
        self.root = root

    def find(self, fid: str):
        for p in (os.path.join(self.root, fid[:2], fid), os.path.join(self.root, fid)):
            if os.path.isfile(p):
                return p
        return None

    def open(self, key):
        return open(key, "rb")

    def size(self, key):
        s = os.path.getsize(key)
        return s, None

    def _path(self, rel: str) -> str | None:
        p = os.path.join(self.root, rel)
        if os.path.isfile(p):
            return p
        try:
            hit = next((e for e in os.listdir(self.root) if e.lower() == rel.lower()), None)
        except OSError:
            hit = None
        return os.path.join(self.root, hit) if hit else None

    def exists(self, rel: str) -> bool:
        return self._path(rel) is not None

    def read(self, rel: str) -> bytes | None:
        p = self._path(rel)
        if p is None:
            return None
        with open(p, "rb") as f:
            return f.read()


# ================================================================================================ expansion
def _entries(store, sink: ChildSink, manifest: dict, kb: Keybag | None, summary: dict):
    """Catalogue entries as dicts: fid, domain, rel, flags, size, times, enc (class, wrapped) ..."""
    db = store.read("Manifest.db")
    if db is not None:
        summary["catalogue"] = "Manifest.db"
        if not db.startswith(b"SQLite format 3\x00"):
            mk = manifest.get("ManifestKey")
            if kb is None or not isinstance(mk, (bytes, bytearray)):
                raise BackupError("Manifest.db is encrypted")
            key = kb.unwrap(struct.unpack("<I", mk[:4])[0], bytes(mk[4:]))
            db = cbc_decrypt(key, db)
            if not db.startswith(b"SQLite format 3\x00"):
                raise BackupError("Manifest.db did not decrypt to SQLite (wrong ManifestKey?)")
            summary["catalogue_decrypted"] = True
        fd, tmp = tempfile.mkstemp(prefix="mdb-", suffix=".db", dir=sink.tmp_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(db)
            del db
            for fid, dom, rel, flags, blob in read_manifest_db(tmp):
                f = mbfile(blob)
                ek = f.get("EncryptionKey")
                yield {"fid": fid, "domain": dom or "", "rel": rel or "", "flags": flags,
                       "size": f.get("Size"), "mtime": f.get("LastModified"), "btime": f.get("Birth"),
                       "ctime": f.get("LastStatusChange"), "mode": f.get("Mode"), "uid": f.get("UserID"),
                       "gid": f.get("GroupID"), "inode": f.get("InodeNumber"), "prot": f.get("ProtectionClass"),
                       "target": f.get("Target"),
                       "enc": (f.get("ProtectionClass"), ek[4:]) if isinstance(ek, (bytes, bytearray)) else None}
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        return
    mb = store.read("Manifest.mbdb")
    if mb is None:
        raise BackupError("no Manifest.db or Manifest.mbdb in the backup folder")
    summary["catalogue"] = "Manifest.mbdb"
    for r in parse_mbdb(mb):
        m = r["mode"] & 0xF000
        flags = FLAG_DIR if m == 0x4000 else FLAG_LINK if m == 0xA000 else FLAG_FILE
        enc = (r["prot"], r["enckey"][4:]) if r["enckey"] and len(r["enckey"]) > 4 else None
        yield {"fid": r["file_id"], "domain": r["domain"], "rel": r["path"], "flags": flags, "size": r["size"],
               "mtime": r["mtime"], "btime": r["ctime"], "ctime": None, "mode": r["mode"], "uid": r["uid"],
               "gid": r["gid"], "inode": r["inode"], "prot": r["prot"], "target": r["target"], "enc": enc}


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _emit_backup(store, sink: ChildSink, prefix: str, summary: dict, used: set | None,
                 manifest: dict, kb: Keybag | None):
    links = []
    missing = []
    for e in _entries(store, sink, manifest, kb, summary):
        if e["flags"] == FLAG_DIR:
            summary["folders"] += 1
            continue
        logical = f"{e['domain']}/{e['rel']}" if e["rel"] else e["domain"]
        if e["flags"] == FLAG_LINK:
            summary["symlinks"] += 1
            if len(links) < SAMPLE:
                links.append({"path": logical, "target": e.get("target")})
            continue
        key = store.find(e["fid"])
        if key is None:
            summary["listed_not_present"] += 1
            if len(missing) < SAMPLE:
                missing.append(logical)
            continue
        if used is not None:
            used.add(key)
        mtime = _num(e.get("mtime"))
        member = prefix + logical
        size, comp = store.size(key)
        meta = {"ios_domain": e["domain"], "ios_relative_path": e["rel"], "backup_file_id": e["fid"]}
        for k in ("mode", "uid", "gid", "inode"):
            if e.get(k) is not None:
                meta[k] = oct(e[k]) if k == "mode" else e[k]
        if e.get("prot") is not None:
            meta["ios_protection_class"] = e["prot"]
        if _num(e.get("ctime")):
            meta["status_change_time"] = mobile_detect.iso(_num(e["ctime"]))
        n_before = len(sink.children)
        if e.get("enc") and kb is not None:
            try:
                fkey = kb.unwrap(int(e["enc"][0] or 0), bytes(e["enc"][1]))
            except BackupError as ex:
                summary["decrypt_failed"] += 1
                sink.add_placeholder(member, "encrypted", f"file key could not be unwrapped: {ex}",
                                     size=e.get("size"), mtime=mtime)
                continue
            with store.open(key) as fh:
                rd = CbcReader(fh.read, fkey, e.get("size") if isinstance(e.get("size"), int) else None)
                sink.add_stream(member, rd.read, mtime=mtime, comp_size=comp, declared=e.get("size") or size)
            summary["decrypted"] += 1
            meta["decrypted"] = True
            if rd.trailing:
                meta["decrypt_note"] = f"{rd.trailing} trailing ciphertext bytes were not a whole AES block"
        elif e.get("enc"):
            sink.add_placeholder(member, "encrypted", "encrypted backup file (no working password)",
                                 size=e.get("size"), mtime=mtime)
            continue
        else:
            with store.open(key) as fh:
                sink.add_stream(member, fh.read, mtime=mtime, comp_size=comp, declared=size)
        summary["files"] += 1
        if len(sink.children) > n_before:
            ch = sink.children[-1]
            ch["ctime"] = _num(e.get("btime"))
            if ch.get("status") is None:
                ch["meta"] = meta
    if links:
        summary["symlinks_sample"] = links
    if missing:
        summary["listed_not_present_sample"] = missing


def _plists(store) -> tuple[dict | None, dict | None, dict | None]:
    return tuple(mobile_detect.load_plist(store.read(n)) for n in ("Info.plist", "Manifest.plist", "Status.plist"))


def _process(store, sink: ChildSink, prefix: str, used: set | None, label: str) -> dict:
    info, manifest, status = _plists(store)
    summary = {"root": prefix or "/", "files": 0, "folders": 0, "symlinks": 0, "listed_not_present": 0,
               "decrypted": 0, "decrypt_failed": 0}
    if not isinstance(manifest, dict):
        summary["error"] = "Manifest.plist missing or unreadable"
        return summary
    dev, ext = device_info(info, manifest, status)
    summary["device"] = dev
    summary["backup"] = ext
    encrypted = bool(manifest.get("IsEncrypted"))
    summary["encrypted"] = encrypted
    kb = None
    if encrypted:
        pws = list(sink.passwords)
        if not pws:
            summary["encryption"] = "encrypted backup: password required (add the backup password to the case " \
                                    "password list and re-process)"
            sink.set_status("encrypted", f"encrypted iTunes/Finder backup{label}: password required")
            return summary
        kb, idx, errs = unlock(manifest, pws)
        if kb is None:
            summary["encryption"] = "encrypted backup: none of the supplied passwords worked"
            if errs:
                summary["encryption_errors"] = errs
            sink.set_status("encrypted", f"encrypted iTunes/Finder backup{label}: none of the supplied passwords "
                                         "worked")
            return summary
        summary["encryption"] = f"decrypted with case password #{idx + 1}"
        summary["password_index"] = idx
    try:
        _emit_backup(store, sink, prefix, summary, used, manifest, kb)
    except LimitReached:
        raise
    except BackupError as e:
        summary["error"] = str(e)
        sink.set_status("corrupt" if "truncated" in str(e) else "error", f"iTunes backup{label}: {e}")
    except sqlite3.DatabaseError as e:
        summary["error"] = f"Manifest.db: {e}"
        sink.set_status("corrupt", f"iTunes backup{label}: Manifest.db: {e}")
    return summary


def _record_device(sink: ChildSink, summaries: list[dict]):
    for s in summaries:
        if s.get("device"):
            info = dict(s["device"])
            info["extraction_source"] = "iTunes / Finder backup" + (" (encrypted)" if s.get("encrypted") else "")
            mobile_detect.record(sink, info, "itunes_backup", "itunes:ios:device", extraction=s.get("backup"))
            return


def expand_itunes_zip(src: Source, sink: ChildSink):
    f = src.open()
    try:
        zf = zipfile.ZipFile(f)
    except zipfile.BadZipFile:
        f.close()
        raise
    with f, zf:
        names = [i.filename for i in zf.infolist() if not i.is_dir()]
        roots = backup_roots(names)
        summaries = []
        meta = {"form": "zip", "backups": summaries}
        sink.item_meta["itunes_backup"] = meta
        used: set = set()
        if sink.passwords:
            zf.setpassword(sink.passwords[0].encode("utf-8"))
        try:
            for r in roots:
                summaries.append(_process(_ZipStore(zf, r), sink, r, used, f" ({r.rstrip('/') or 'ZIP root'})"))
            # descriptors and everything the catalogues do not describe: kept under the ZIP path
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
                if len(sink.children) > n_before and root is not None:
                    base = zi.filename.rsplit("/", 1)[-1].lower()
                    if base not in DESCRIPTORS:
                        locked = any(x.get("root") == (root or "/") and x.get("encrypted")
                                     and x.get("password_index") is None for x in summaries)
                        sink.children[-1]["meta"] = {"itunes_note": "encrypted backup content (not decrypted)"
                                                     if locked else "not described by the backup catalogue"}
            meta["kept_zip_path"] = n_other
        finally:
            _record_device(sink, summaries)


def expand_itunes_folder(src: Source, sink: ChildSink, outer_name: str = ""):
    """Manifest.plist of a backup folder (an evidence file): read the catalogue and files from beside it."""
    from .ufd import _is_real
    with src.open() as f:
        raw = f.read(64 * 1024 * 1024)
    manifest = mobile_detect.load_plist(raw)
    meta: dict = {"form": "folder"}
    sink.item_meta["itunes_backup"] = meta
    if not _is_real(src.path, sink):
        dev, ext = device_info(None, manifest, None)
        meta.update({"device": dev, "backup": ext, "note": "Manifest.plist inside a container without its backup "
                     "folder: metadata only"})
        return       # no device record: the container that holds it (e.g. a zipped backup) carries its own
    root = os.path.dirname(os.path.abspath(src.path))
    store = _DirStore(root)
    if not (store.exists("Manifest.db") or store.exists("Manifest.mbdb")):
        dev, ext = device_info(mobile_detect.load_plist(store.read("Info.plist")), manifest,
                               mobile_detect.load_plist(store.read("Status.plist")))
        meta.update({"device": dev, "backup": ext, "note": "no Manifest.db / Manifest.mbdb beside Manifest.plist"})
        sink.set_status("error", "iTunes backup catalogue (Manifest.db / Manifest.mbdb) not found beside "
                                 "Manifest.plist")
        _record_device(sink, [{"device": dev, "backup": ext, "encrypted": ext.get("encrypted")}])
        return
    s = None
    try:
        s = _process(store, sink, "", None, "")
        meta.update(s)
        meta["note"] = ("files are listed under their logical Domain/relativePath; the hashed originals remain items "
                        "of the evidence folder")
    finally:
        if s is not None:
            _record_device(sink, [s])


__all__ = ["expand_itunes_zip", "expand_itunes_folder", "Keybag", "parse_keybag", "unlock", "mbfile", "parse_mbdb",
           "is_manifest_plist", "backup_roots", "device_info", "CbcReader", "cbc_decrypt", "LimitReached"]
