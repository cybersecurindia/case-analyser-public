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

Vendor-prefixed streams (Xiaomi MIUI ``.bak``): some phone backup apps write a short text header and THEN a standard
``ANDROID BACKUP`` stream. ``find_stream_offset`` accepts such a file when the magic line starts a line within the
first 8 KiB, everything before it is printable text, and the three lines after it are a valid ADB header (version
1..5, compression 0/1, encryption none/AES-256). The header lines are recorded as written (``meta.adb_backup.
vendor_header``); field names are only picked out where a line is ``key=value`` / ``key: value`` or a package name.
The MIUI header layout is NOT publicly documented (John the Ripper's ``androidbackup2john.py`` simply skips lines
until the magic): confirm against real samples before relying on the parsed fields. Plain ``.ab`` files are read
exactly as before (offset 0).
"""
from __future__ import annotations

import hashlib
import os
import re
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


_PRINTABLE = re.compile(rb"^[\x20-\x7e\t\r\n\x80-\xff]*$")
_PKG = re.compile(r"^[A-Za-z][\w]*(\.[A-Za-z_][\w]*)+$")
PREFIX_MAX = 8192


def find_stream_offset(head: bytes) -> int | None:
    """Offset of the ``ANDROID BACKUP`` stream: 0 for a plain .ab, the offset after a short vendor text header (MIUI
    .bak), or None."""
    if head.startswith(MAGIC):
        return 0
    i = head.find(b"\n" + MAGIC, 0, PREFIX_MAX)
    if i < 0:
        return None
    pre = head[:i + 1]
    if not pre.strip() or b"\x00" in pre or not _PRINTABLE.match(pre):
        return None
    rest = head[i + 1 + len(MAGIC):i + 1 + len(MAGIC) + 64].split(b"\n")
    if len(rest) < 4:
        return None
    try:
        ver = int(rest[0].strip())
    except ValueError:
        return None
    if not 1 <= ver <= 5 or rest[1].strip() not in (b"0", b"1") or \
            rest[2].strip().upper() not in (b"NONE", b"AES-256"):
        return None
    return i + 1


def is_adb_head(head: bytes) -> bool:
    return find_stream_offset(head) is not None


def parse_vendor_header(raw: bytes) -> dict:
    """Text lines before the ADB magic -> {'vendor', 'lines', fields picked out where unambiguous}."""
    lines = [ln.decode("utf-8", "replace").strip() for ln in raw.splitlines()][:32]
    lines = [ln[:200] for ln in lines if ln]
    out: dict = {"lines": lines,
                 "vendor": "Xiaomi MIUI" if any("miui" in ln.lower() or "xiaomi" in ln.lower() for ln in lines)
                 else "unknown (text header before ANDROID BACKUP)"}
    fields: dict = {}
    for ln in lines:
        m = re.match(r"^([A-Za-z][\w .-]{0,40}?)\s*[:=]\s*(.+)$", ln)
        if m:
            fields.setdefault(m.group(1).strip().lower().replace(" ", "_"), m.group(2).strip())
            continue
        for tok in ln.split():
            if _PKG.match(tok) and "package" not in fields:
                fields["package"] = tok
                lbl = ln.replace(tok, "", 1).strip()
                if lbl:
                    fields.setdefault("app_label", lbl)
    if fields:
        out["fields"] = fields
    return out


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
    first = f.read(len(MAGIC))
    vendor = None
    if first != MAGIC:
        rest = f.read(PREFIX_MAX + 64)
        off = find_stream_offset(first + rest)
        if not off:
            raise AdbError("not an Android backup (magic missing)")
        vendor = parse_vendor_header((first + rest)[:off])
        vendor["stream_offset"] = off
        f.seek(off + len(MAGIC))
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
    if vendor is not None:
        h["vendor_header"] = vendor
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
        if h.get("vendor_header"):
            meta["vendor_header"] = h["vendor_header"]
            desc = _miui_descriptor(src)
            if desc:
                meta["vendor_descriptor"] = desc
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


_DESC_KEYS = {"device": "device", "devicename": "device", "model": "device", "miuiversion": "miui_version",
              "version": "miui_version", "romversion": "miui_version", "date": "date", "backuptime": "date",
              "time": "date", "packagename": "package", "package": "package"}


def _miui_descriptor(src) -> dict | None:
    """Fields of a MIUI backup descriptor (``descript.xml``) beside the .bak, as written (layout unverified)."""
    p = getattr(src, "path", None)
    if not p:
        return None
    d = os.path.dirname(os.path.abspath(p))
    try:
        names = [n for n in os.listdir(d) if n.lower() in ("descript.xml", "description.xml")]
    except OSError:
        return None
    if not names:
        return None
    try:
        with open(os.path.join(d, names[0]), "rb") as fh:
            raw = fh.read(256 * 1024)
        import xml.etree.ElementTree as ET
        root = ET.fromstring(raw)
    except Exception:  # noqa: BLE001 - not XML / damaged
        return None
    out: dict = {"file": names[0]}
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1].lower().replace("_", "")
        key = _DESC_KEYS.get(tag)
        val = (el.text or "").strip()
        if key and val and key not in out:
            out[key] = val[:200]
    return out if len(out) > 1 else None


def _device(sink: ChildSink, meta: dict, pkgs: set):
    vh = meta.get("vendor_header") or {}
    desc = meta.get("vendor_descriptor") or {}
    miui = vh.get("vendor") == "Xiaomi MIUI"
    info = {"platform": "android", "os": "Android", "backed_up_packages": len(pkgs) or None,
            "extraction_source": "Xiaomi MIUI backup (.bak: MIUI header + ADB backup stream)" if miui
            else ("Android backup with a vendor text header" if vh else "Android ADB backup (.ab)")}
    if miui:
        info["make"] = "Xiaomi"
        if desc.get("device"):
            info["model"] = desc["device"]
        if desc.get("miui_version"):
            info["os_build"] = f"MIUI {desc['miui_version']}"
    ext = {"tool": "Xiaomi MIUI Backup" if miui else "adb backup",
           "extraction_type": "Logical (MIUI backup)" if miui else "Logical (ADB backup)",
           "encrypted": meta.get("encryption", "none").lower() != "none",
           "container_version": meta.get("version")}
    if desc.get("date"):
        ext["backup_date_as_written"] = desc["date"]
    mobile_detect.record(sink, {k: v for k, v in info.items() if v is not None}, "adb_backup",
                         "adb:android:device", extraction=ext)


def annotate_adb_tar_children(sink, min_share: float = 0.5) -> int:
    """A plain TAR in the ``adb backup`` member layout (``apps/<pkg>/<token>/...``, e.g. Magnet ACQUIRE's
    ``adb-data.tar`` or an .ab converted with abe): add the package and on-device path to each child's meta, as
    ``expand_adb_backup`` does. Only when most file members use the layout. Returns the number annotated."""
    kids = [c for c in sink.children if c.get("member")]
    hits = [(c, device_path(c["member"].lstrip("/"))) for c in kids]
    good = [(c, pd) for c, pd in hits if pd[0]]
    if not good or len(good) < min_share * len(kids):
        return 0
    pkgs = set()
    for c, (pkg, dev) in good:
        cm = dict(c.get("meta") or {})
        cm["android_package"] = pkg
        if dev:
            cm["android_device_path"] = dev
        c["meta"] = cm
        pkgs.add(pkg)
    sink.item_meta["adb_tar"] = {"layout": "adb backup (apps/<package>/<token>/...)", "members": len(good),
                                 "packages": sorted(pkgs)[:500], "package_count": len(pkgs)}
    return len(good)


__all__ = ["expand_adb_backup", "read_header", "master_key", "is_adb_head", "device_path", "MAGIC",
           "find_stream_offset", "parse_vendor_header", "annotate_adb_tar_children"]
