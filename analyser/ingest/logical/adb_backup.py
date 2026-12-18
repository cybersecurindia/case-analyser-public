"""Android ADB backups (``adb backup`` -> ``.ab``) - container expander.

Format (AOSP frameworks/base BackupManagerService / PerformAdbBackupTask, documented behaviour)::

    ANDROID BACKUP\\n
    <version>\\n            1 .. 5
    <compressed>\\n         1 = zlib (deflate with zlib header) stream, 0 = none
    <encryption>\\n         none | AES-256
    [AES-256 only]
    <user password salt, hex>\\n
    <master key checksum salt, hex>\\n
    <PBKDF2 rounds>\\n
    <user key IV, hex>\\n
    <master key blob, hex>\\n       AES-256-CBC(userKey, IV) of: len|IV  len|master key  len|checksum
    <payload>                        [AES-256-CBC(master key, IV)] -> [zlib] -> tar (POSIX ustar / pax)

userKey = PBKDF2-HMAC-SHA1(password, user salt, rounds, 256 bit). The password is UTF-8 for version >= 2 and the
low 8 bits of each character for version 1 ("PBKDF2WithHmacSHA1And8bit").
Master-key checksum quirk: AOSP computes the checksum as PBKDF2(master key bytes converted to a Java char[] by
SIGN-EXTENSION, so bytes >= 0x80 become U+FF80..U+FFFF and are UTF-8 encoded as 3 bytes for version >= 2) - the
checksum is compared both ways (quirk and plain bytes) so that both writer generations are accepted.

Tar members keep their backup paths ``apps/<package>/<token>/...`` (tokens: ``a`` APK, ``f`` files, ``db``
databases, ``sp`` shared_prefs, ``r`` root of the data dir, ``c`` cache, ``nb`` no_backup, ``ef`` external files,
``obb``, ``k`` key/value, ``_manifest``) with the tar times; the child's meta records the on-device path
(``/data/data/<package>/databases/...``) and the package. The container gets ``meta.adb_backup`` (header,
encryption, packages) and ONE device record (platform android, packages; the backup holds no model / IMEI).
"""
from __future__ import annotations

import hashlib
import tarfile
import zlib

from ..containers import ChildSink, LimitReached, Source
from . import mobile_detect

MAGIC = b"ANDROID BACKUP\n"
_TOKENS = {"a": "/data/app/{pkg}/base.apk", "f": "/data/data/{pkg}/files", "db": "/data/data/{pkg}/databases",
           "sp": "/data/data/{pkg}/shared_prefs", "r": "/data/data/{pkg}", "c": "/data/data/{pkg}/cache",
           "nb": "/data/data/{pkg}/no_backup", "ef": "/sdcard/Android/data/{pkg}/files",
           "obb": "/sdcard/Android/obb/{pkg}", "k": "(key/value backup data of {pkg})",
           "d_f": "/data/user_de/0/{pkg}/files", "d_db": "/data/user_de/0/{pkg}/databases",
           "d_sp": "/data/user_de/0/{pkg}/shared_prefs", "d_r": "/data/user_de/0/{pkg}",
           "d_nb": "/data/user_de/0/{pkg}/no_backup", "d_c": "/data/user_de/0/{pkg}/cache"}


class AdbError(ValueError):
    pass


class AdbPasswordError(AdbError):
    pass


def is_adb_head(head: bytes) -> bool:
    return head.startswith(MAGIC)


def _line(f) -> bytes:
    out = bytearray()
    while len(out) < 4096:
        c = f.read(1)
        if not c:
            raise AdbError("truncated ADB backup header")
        if c == b"\n":
            return bytes(out)
        out += c
    raise AdbError("ADB backup header line too long")


def read_header(f) -> dict:
    if f.read(len(MAGIC)) != MAGIC:
        raise AdbError("not an Android backup (magic missing)")
    h = {"version": int(_line(f).strip() or b"0"), "compressed": _line(f).strip() == b"1",
         "encryption": _line(f).strip().decode("ascii", "replace")}
    if h["encryption"].upper() == "AES-256":
        h["user_salt"] = bytes.fromhex(_line(f).decode())
        h["ck_salt"] = bytes.fromhex(_line(f).decode())
        h["rounds"] = int(_line(f))
        h["user_iv"] = bytes.fromhex(_line(f).decode())
        h["mk_blob"] = bytes.fromhex(_line(f).decode())
    elif h["encryption"].lower() != "none":
        raise AdbError(f"unknown ADB backup encryption {h['encryption']!r}")
    return h


def _pw_bytes(pw: str, version: int) -> bytes:
    if version >= 2:
        return pw.encode("utf-8")
    return bytes(ord(c) & 0xFF for c in pw)


def _mk_as_java_chars(mk: bytes) -> bytes:
    """Master key -> UTF-8 of the Java char[] made by casting each (signed) byte to char (AOSP quirk)."""
    return "".join(chr(b if b < 0x80 else 0xFF00 | b) for b in mk).encode("utf-8")


def _cbc(key: bytes, iv: bytes):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    return Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()


def _unpad(b: bytes) -> bytes:
    p = b[-1] if b else 0
    if not 1 <= p <= 16 or b[-p:] != bytes([p]) * p:
        raise AdbPasswordError("bad padding")
    return b[:-p]


def master_key(h: dict, password: str) -> tuple[bytes, bytes]:
    """(master key, payload IV) for a password, or AdbPasswordError."""
    uk = hashlib.pbkdf2_hmac("sha1", _pw_bytes(password, h["version"]), h["user_salt"], h["rounds"], 32)
    d = _cbc(uk, h["user_iv"])
    blob = d.update(h["mk_blob"]) + d.finalize()
    blob = _unpad(blob)
    try:
        n = blob[0]
        iv = blob[1:1 + n]
        o = 1 + n
        n = blob[o]
        mk = blob[o + 1:o + 1 + n]
        o += 1 + n
        n = blob[o]
        ck = blob[o + 1:o + 1 + n]
    except IndexError as e:
        raise AdbPasswordError("master key blob malformed (wrong password)") from e
    if len(iv) != 16 or len(mk) != 32:
        raise AdbPasswordError("master key blob malformed (wrong password)")
    cands = [_mk_as_java_chars(mk)] if h["version"] >= 2 else []
    cands.append(mk)
    for c in cands:
        if hashlib.pbkdf2_hmac("sha1", c, h["ck_salt"], h["rounds"], 32) == ck:
            return mk, iv
    raise AdbPasswordError("master key checksum mismatch (wrong password)")


class _Stream:
    """Raw payload -> [AES-CBC decrypt + unpad] -> [zlib inflate] as a read() stream for tarfile 'r|'."""

    def __init__(self, f, key: bytes | None, iv: bytes | None, compressed: bool):
        self.f = f
        self.dec = _cbc(key, iv) if key else None
        self.z = zlib.decompressobj() if compressed else None
        self.held = b""
        self.buf = b""
        self.eof = False
        self.done = False
        self.truncated = False
        self.consumed = 0

    def _raw(self) -> bytes:
        while True:
            c = self.f.read(1 << 20)
            self.consumed += len(c)
            if self.dec is None:
                return c
            if not c:
                if self.done:
                    return b""
                self.done = True
                try:
                    tail = self.held + self.dec.finalize()
                except ValueError:          # ciphertext not a whole number of AES blocks: truncated file
                    self.truncated = True
                    return self.held
                self.held = b""
                try:
                    return _unpad(tail) if tail else b""
                except AdbPasswordError:
                    return tail
            p = self.held + self.dec.update(c)
            if len(p) > 16:
                self.held = p[-16:]
                return p[:-16]
            self.held = p

    def read(self, n: int = -1) -> bytes:
        n = 1 << 20 if n is None or n < 0 else n
        while len(self.buf) < n and not self.eof:
            c = self._raw()
            if not c:
                if self.z is not None:
                    self.buf += self.z.flush()
                self.eof = True
                break
            self.buf += self.z.decompress(c) if self.z is not None else c
        out, self.buf = self.buf[:n], self.buf[n:]
        return out


def device_path(member: str) -> tuple[str | None, str | None]:
    """apps/<pkg>/<token>/<rest> -> (package, on-device path)."""
    parts = member.split("/")
    if len(parts) < 3 or parts[0] != "apps":
        return None, None
    pkg, tok, rest = parts[1], parts[2], "/".join(parts[3:])
    if tok == "_manifest":
        return pkg, None
    tpl = _TOKENS.get(tok)
    if tpl is None:
        return pkg, None
    base = tpl.format(pkg=pkg)
    if tok == "a":
        return pkg, f"/data/app/{pkg}/{rest}" if rest else base
    return pkg, f"{base}/{rest}" if rest and not base.startswith("(") else base


def expand_adb_backup(src: Source, sink: ChildSink):
    total = src.size()
    with src.open() as f:
        h = read_header(f)
        meta = {"version": h["version"], "compressed": h["compressed"], "encryption": h["encryption"]}
        sink.item_meta["adb_backup"] = meta
        key = iv = None
        if h["encryption"].upper() == "AES-256":
            meta["pbkdf2_rounds"] = h["rounds"]
            pws = list(sink.passwords)
            if not pws:
                meta["note"] = "encrypted ADB backup: password required (add it to the case password list)"
                sink.set_status("encrypted", "encrypted ADB backup (AES-256): password required")
                _device(sink, meta, set())
                return
            for i, pw in enumerate(pws):
                try:
                    key, iv = master_key(h, pw)
                    meta["decryption"] = f"decrypted with case password #{i + 1}"
                    break
                except AdbPasswordError:
                    continue
            if key is None:
                meta["note"] = "encrypted ADB backup: none of the supplied passwords worked"
                sink.set_status("encrypted", "encrypted ADB backup (AES-256): none of the supplied passwords worked")
                _device(sink, meta, set())
                return
        stream = _Stream(f, key, iv, h["compressed"])
        pkgs: set[str] = set()
        n = 0
        try:
            with tarfile.open(fileobj=stream, mode="r|*") as tf:
                limit_total = (max(int(sink.max_ratio * max(total, 1)), sink.ratio_min)
                               if sink.max_ratio > 0 else None)
                produced = 0
                for ti in tf:
                    pkg, dev = device_path(ti.name)
                    if pkg:
                        pkgs.add(pkg)
                    if not ti.isfile():
                        continue
                    if limit_total is not None and produced + ti.size > limit_total:
                        sink.add_placeholder(ti.name, "limit", f"archive expansion ratio exceeds "
                                             f"{sink.max_ratio:g}:1 (backup {total} bytes)", size=ti.size,
                                             mtime=float(ti.mtime))
                        sink.set_status("limit", f"expansion ratio exceeds {sink.max_ratio:g}:1")
                        continue
                    m = tf.extractfile(ti)
                    if m is None:
                        continue
                    nb = len(sink.children)
                    sink.add_stream(ti.name, m.read, float(ti.mtime) if ti.mtime else None, comp_size=None,
                                    declared=ti.size)
                    produced += ti.size
                    n += 1
                    if len(sink.children) > nb:
                        cm = {"android_package": pkg} if pkg else {}
                        if dev:
                            cm["android_device_path"] = dev
                        if ti.mode:
                            cm["mode"] = oct(ti.mode)
                        if cm:
                            sink.children[-1]["meta"] = cm
        except LimitReached:
            raise
        except (tarfile.TarError, zlib.error, EOFError) as e:
            meta["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            if key is not None and n == 0:
                sink.set_status("encrypted", "ADB backup did not decrypt to a tar stream (wrong password?)")
            else:
                sink.set_status("corrupt", f"ADB backup payload damaged / truncated: {type(e).__name__}: {e}")
        finally:
            meta["members"] = n
            meta["packages"] = sorted(pkgs)[:500]
            meta["package_count"] = len(pkgs)
            _device(sink, meta, pkgs)


def _device(sink: ChildSink, meta: dict, pkgs: set):
    info = {"platform": "android", "os": "Android", "backed_up_packages": len(pkgs) or None,
            "extraction_source": "Android ADB backup (.ab)"}
    ext = {"tool": "adb backup", "extraction_type": "Logical (ADB backup)",
           "encrypted": meta.get("encryption", "none").lower() != "none",
           "container_version": meta.get("version")}
    mobile_detect.record(sink, {k: v for k, v in info.items() if v is not None}, "adb_backup",
                         "adb:android:device", extraction=ext)


__all__ = ["expand_adb_backup", "read_header", "master_key", "is_adb_head", "device_path", "MAGIC"]
