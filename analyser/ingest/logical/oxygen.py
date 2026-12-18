"""Oxygen Forensic backups (``.ofb`` Extractor backup, ``.ofbx`` Detective backup, ``.ofbr`` "important data"
backup) - container expander.

STATUS: REVERSE-ENGINEERED FROM PUBLIC DESCRIPTIONS ONLY. There is no public specification of these formats and no
real Oxygen backup has been examined while writing this module. Everything below is a best-effort reading of what is
publicly said, plus defensive handling of the layouts such a backup can plausibly hold. It must be validated on real
Oxygen backups before results from it are relied on (docs/validation/oxygen-backup.md lists what to check).

Public facts used (sources in docs/validation/oxygen-backup.md):

* Magnet Forensics, "Loading Oxygen images into AXIOM": OFB files are ZIP-compatible (rename to .zip and browse);
  a physical extraction holds ONE raw/binary image file that can be taken out and loaded in other tools; for iOS,
  Oxygen stores the files an iTunes backup would contain "within the .OFB in their own format", so some databases
  are harder to read.
* FileInfo: ``.ofbx`` is the Detective backup format for sharing with other Detective users (opens in the free
  Oxygen Forensic Viewer); ``.ofbr`` is an "important data" backup (selected sections only).

What this expander does with a ZIP-form backup (sniff kind ``ofb``, container ``oxygen_backup``):

1. Wrapper folder. When every member sits under one top folder that is not itself a device path (``data/``,
   ``private/`` ...), that folder is treated as a wrapper and dropped from mapped paths.
2. Layout classification (several can coexist; each member is mapped by the first rule that applies):
   a. **iTunes-style backup** (a folder with ``Manifest.plist`` + ``Manifest.db``/``Manifest.mbdb``): handed to the
      iTunes backup reader (analyser/ingest/logical/itunes_backup.py) -> ``<Domain>/<relativePath>``.
   b. **iOS domain layout** (top folders named like backup domains: ``HomeDomain``, ``AppDomain-<bundle>``,
      ``AppDomainGroup-<group>``, ``MediaDomain`` ...): kept as ``<Domain>/<relativePath>`` - the same logical path
      the iTunes reader produces, so the iOS parsers see the same names. ``meta.ios_domain`` /
      ``meta.ios_relative_path`` are set. This is the most plausible reading of "in their own format" but is an
      ASSUMPTION.
   c. **Device file system** (``data/data/<pkg>/``, ``data/user/<n>/``, ``system/build.prop``,
      ``private/var/mobile/``, ``System/Library/``): the folder that holds the device root is found and members are
      re-rooted to their device path (``data/data/com.whatsapp/databases/msgstore.db``).
   d. Anything else (Oxygen's own descriptor / database files, reports, unknown folders) keeps its path in the ZIP.
      SQLite databases among them are ordinary children: no built-in parser claims them, so App Finder
      (analyser/extract/app_finder) offers candidate chats / calls / contacts from them.
3. **Physical images** (a member with a partition-table / file-system signature - MBR, GPT, ext4, F2FS, APFS,
   HFS+, Android sparse - or a ``.bin``/``.img``/``.dd``/``.raw``/``.001`` member of at least 16 MiB): expanded as a
   child like any other member and flagged with ``meta.oxygen_physical_image`` (signature, size, action
   ``add_as_disk_image``). The container meta lists them. The feature analyser/features/oxygen_images.py extracts
   one into the case's ``exports`` folder and registers it as disk-image evidence on request (examiner action;
   audited). Disk images are not opened automatically inside a container.
4. **Device record**: ONE ``device.info`` artifact (analyser/ingest/logical/mobile_detect.record): fields from the
   iTunes plists when present, else platform detection on the expanded tree, then any small descriptor file
   (XML / JSON / INI / plist / text) whose keys look like device / extraction fields (model, manufacturer, IMEI,
   serial, OS, extraction type, Oxygen version, dates). Which file each value came from is recorded in
   ``meta.oxygen.descriptor_sources``. Descriptor harvesting is heuristic.
5. **Encryption**: standard ZIP encryption only - ZipCrypto through ``zipfile`` and WinZip AES (AE-1 / AE-2) by the
   reader below (published WinZip AES specification; PBKDF2-HMAC-SHA1, AES-CTR, HMAC-SHA1 via ``cryptography``),
   with the passwords of the case password list. Proprietary encryption is never attacked: a non-ZIP backup that
   looks encrypted (high entropy, no known header) is reported with status ``encrypted`` and the note
   ENCRYPTED_NOTE.

A non-ZIP ``.ofb``/``.ofbx``/``.ofbr`` is identified (identify_blob) and reported; SQLite / 7z / RAR content is
named so the examiner knows what it is (a SQLite one is left to the normal SQLite handling by the sniffer).
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import math
import os
import plistlib
import re
import struct
import zipfile
import zlib

from ..containers import ChildSink, LimitReached, Source, _dt_to_epoch
from . import mobile_detect

FORMAT_VERSION = "oxygen-ofb/0.1 (reverse-engineered, unvalidated)"
OXYGEN_EXTS = ("ofb", "ofbx", "ofbr")
EXT_LABEL = {"ofb": "Oxygen Forensic Extractor backup (.ofb)", "ofbx": "Oxygen Forensic Detective backup (.ofbx)",
             "ofbr": "Oxygen Forensic important-data backup (.ofbr)"}
ENCRYPTED_NOTE = ("export from Oxygen without password or as a file-system ZIP/UFDR")
UNVALIDATED_NOTE = ("Oxygen backup layout is reverse-engineered from public descriptions (no public specification); "
                    "validate paths and device details against the Oxygen report.")
SAMPLE = 200
DESCRIPTOR_MAX = 1 << 20          # descriptor files read for device fields: at most 1 MiB each
DESCRIPTOR_EXTS = (".xml", ".json", ".ini", ".txt", ".plist", ".info", ".cfg", ".properties", ".ofbinfo", "")
IMAGE_EXTS = ("bin", "img", "dd", "raw", "001", "image", "dump", "ext4", "sparse")
IMAGE_MIN = 16 * 1024 * 1024
HEAD = 8192

IOS_DOMAIN = re.compile(
    r"^(?:AppDomain|AppDomainGroup|AppDomainPlugin|SysContainerDomain|SysSharedContainerDomain)-[^/]+$|"
    r"^(?:HomeDomain|MediaDomain|CameraRollDomain|RootDomain|SystemPreferencesDomain|WirelessDomain|KeychainDomain|"
    r"ManagedPreferencesDomain|DatabaseDomain|MobileDeviceDomain|KeyboardDomain|HealthDomain|InstallDomain|"
    r"BooksDomain|TonesDomain|NetworkDomain|ProtectedDomain|HomeKitDomain)$")
# device file-system roots: group 1 = folder that holds the device root
_FS_ROOT = re.compile(r"^(.*?/)?(?:data/(?:data|user|user_de|app|media|system|misc)/|system/build\.prop$|"
                      r"system/(?:app|priv-app|framework)/|private/var/(?:mobile|root|wireless|containers)/|"
                      r"System/Library/CoreServices/)")
_DEVICE_TOPS = {"data", "system", "vendor", "private", "var", "system", "sdcard", "storage", "cache", "product",
                "odm", "apex", "mnt", "applications", "library"}
_OXY_NAME = re.compile(r"oxygen[\s_\-]?(?:forensic|software|extractor|detective)", re.I)


# ================================================================================================ identification
def entropy(b: bytes) -> float:
    if not b:
        return 0.0
    counts = [0] * 256
    for x in b:
        counts[x] += 1
    n = len(b)
    return -sum(c / n * math.log2(c / n) for c in counts if c)


def identify_blob(head: bytes) -> dict:
    """What a NON-ZIP Oxygen backup file is: {kind, label, entropy, encrypted_guess}."""
    e = round(entropy(head[:65536]), 3)
    sigs = ((b"SQLite format 3\x00", "sqlite", "SQLite database"), (b"7z\xbc\xaf\x27\x1c", "7z", "7-Zip archive"),
            (b"Rar!\x1a\x07", "rar", "RAR archive"), (b"\x1f\x8b", "gzip", "GZIP stream"),
            (b"PK\x03\x04", "zip", "ZIP archive"), (b"PK\x05\x06", "zip", "empty ZIP archive"),
            (b"PK\x07\x08", "zip", "spanned ZIP archive"), (b"bplist00", "plist", "binary property list"),
            (b"<?xml", "xml", "XML document"), (b"\x01\x00\x00\x00ELIT", "fb", "Firebird database"))
    for sig, kind, label in sigs:
        if head.startswith(sig):
            return {"kind": kind, "label": label, "entropy": e, "encrypted_guess": False}
    if len(head) >= 512 and head[510:512] == b"\x55\xaa" or image_signature(head):
        return {"kind": "image", "label": f"raw disk image ({image_signature(head) or 'MBR'})", "entropy": e,
                "encrypted_guess": False}
    enc = e >= 7.9 and len(head) >= 4096
    return {"kind": "encrypted" if enc else "unknown",
            "label": ("no known header and near-random content: encrypted (or proprietary-compressed) data" if enc
                      else "no known header"), "entropy": e, "encrypted_guess": enc}


def image_signature(head: bytes) -> str | None:
    """Partition table / file-system signature at the start of a member (needs >= 4.5 KiB of head)."""
    if head[:4] == b"\x3a\xff\x26\xed":
        return "android-sparse"
    if head[:8] == b"ANDROID!":
        return "android-boot"
    if len(head) >= 520 and head[512:520] == b"EFI PART":
        return "gpt"
    if len(head) >= 4104 and head[4096:4104] == b"EFI PART":
        return "gpt-4k"
    if len(head) >= 1082 and head[1080:1082] == b"\x53\xef":
        return "ext4"
    if len(head) >= 1028 and head[1024:1028] == b"\x10\x20\xf5\xf2":
        return "f2fs"
    if len(head) >= 36 and head[32:36] == b"NXSB":
        return "apfs"
    if len(head) >= 1026 and head[1024:1026] in (b"H+", b"HX"):
        return "hfs+"
    if len(head) >= 512 and head[510:512] == b"\x55\xaa":
        if head[3:11] in (b"NTFS    ", b"EXFAT   ") or b"FAT" in head[54:62] or b"FAT32" in head[82:90]:
            return "boot-sector"
        parts = [head[446 + 16 * i:462 + 16 * i] for i in range(4)]
        if any(p[4] != 0 and p[0] in (0, 0x80) for p in parts):
            return "mbr"
    return None


def oxygen_zip_kind(names: list[str], ext: str, opener=None) -> str | None:
    """'ofb' when a ZIP is an Oxygen backup: the extension .ofb/.ofbx/.ofbr, or (renamed file) a member whose path
    names Oxygen Forensic, or a small root descriptor whose text names Oxygen Forensic."""
    if (ext or "").lower() in OXYGEN_EXTS:
        return "ofb"
    if any(_OXY_NAME.search(n) for n in names[:20000]):
        return "ofb"
    if opener is None:
        return None
    roots = [n for n in names if "/" not in n.strip("/") and os.path.splitext(n)[1].lower() in
             (".xml", ".json", ".ini", ".info", ".ofbinfo")][:6]
    if not roots:
        return None
    try:
        with opener() as f, zipfile.ZipFile(f) as zf:
            for n in roots:
                zi = zf.getinfo(n)
                if zi.file_size > 256 * 1024 or zi.flag_bits & 1:
                    continue
                with zf.open(zi) as r:
                    b = r.read(256 * 1024)
                t = _text(b)
                if t and _OXY_NAME.search(t):
                    return "ofb"
    except Exception:  # noqa: BLE001
        return None
    return None


# ================================================================================================ WinZip AES
class WrongPassword(ValueError):
    pass


def _aes_extra(extra: bytes) -> dict | None:
    """0x9901 extra field: {version (1=AE-1, 2=AE-2), strength (1..3), method}."""
    i = 0
    while i + 4 <= len(extra):
        hid, ln = struct.unpack("<HH", extra[i:i + 4])
        if hid == 0x9901 and ln >= 7:
            ver, vid, strength, method = struct.unpack("<H2sBH", extra[i + 4:i + 11])
            return {"version": ver, "vendor": vid, "strength": strength, "method": method}
        i += 4 + ln
    return None


class AesZipReader:
    """Streaming decryptor + decompressor of one WinZip-AES member (published WinZip AES specification).

    ``read(n)`` returns plaintext; after the last byte ``auth_ok`` tells whether the HMAC-SHA1 authentication code
    matched (False -> the content is NOT trustworthy; the child is marked)."""

    def __init__(self, fh, zi: zipfile.ZipInfo, password: str):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        ax = _aes_extra(zi.extra)
        if ax is None:
            raise ValueError("AES-encrypted member without the 0x9901 extra field")
        if ax["strength"] not in (1, 2, 3):
            raise ValueError(f"unknown AES strength {ax['strength']}")
        self.method = ax["method"]
        if self.method not in (0, 8, 12, 14):
            raise NotImplementedError(f"compression method {self.method} inside AES member")
        klen = 8 * ax["strength"] + 8
        slen = klen // 2
        fh.seek(zi.header_offset)
        lh = fh.read(30)
        if lh[:4] != b"PK\x03\x04":
            raise ValueError("bad local header")
        nlen, xlen = struct.unpack("<HH", lh[26:30])
        fh.seek(zi.header_offset + 30 + nlen + xlen)
        salt = fh.read(slen)
        pv = fh.read(2)
        dk = hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), salt, 1000, 2 * klen + 2)
        if dk[2 * klen:] != pv:
            raise WrongPassword("password verification value does not match")
        self._ecb = Cipher(algorithms.AES(dk[:klen]), modes.ECB()).encryptor()
        self._mac = hmac.new(dk[klen:2 * klen], digestmod=hashlib.sha1)
        self._fh = fh
        self._left = zi.compress_size - slen - 2 - 10
        if self._left < 0:
            raise ValueError("AES member shorter than its header")
        self._ctr = 1
        self._ks = b""
        self._out = b""
        self._eof = False
        self.auth_ok: bool | None = None
        self.ae_version = ax["version"]
        if self.method == 8:
            self._dec = zlib.decompressobj(-15)
        elif self.method == 12:
            import bz2
            self._dec = bz2.BZ2Decompressor()
        elif self.method == 14:
            self._dec = None   # LZMA in ZIP: 4-byte header + props; handled in _lzma
            self._lzma_hdr = b""
        else:
            self._dec = None

    def _keystream(self, n: int) -> bytes:
        while len(self._ks) < n:
            blocks = max(1, (n - len(self._ks) + 15) // 16)
            ctr = b"".join((self._ctr + i).to_bytes(16, "little") for i in range(blocks))
            self._ctr += blocks
            self._ks += self._ecb.update(ctr)
        ks, self._ks = self._ks[:n], self._ks[n:]
        return ks

    def _decrypt_chunk(self, n: int) -> bytes:
        c = self._fh.read(min(n, self._left))
        self._left -= len(c)
        if not c:
            return b""
        self._mac.update(c)
        ks = self._keystream(len(c))
        return (int.from_bytes(c, "little") ^ int.from_bytes(ks, "little")).to_bytes(len(c), "little")

    def _finish(self):
        code = self._fh.read(10)
        self.auth_ok = hmac.compare_digest(self._mac.digest()[:10], code)
        self._eof = True

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = 1 << 62
        while len(self._out) < n and not self._eof:
            p = self._decrypt_chunk(1 << 20)
            if not p:
                self._finish()
                if self.method == 8:
                    self._out += self._dec.flush()
                break
            if self.method == 8:
                self._out += self._dec.decompress(p)
            elif self.method == 12:
                self._out += self._dec.decompress(p)
            elif self.method == 14:
                self._out += self._lzma(p)
            else:
                self._out += p
        out, self._out = self._out[:n], self._out[n:]
        return out

    def _lzma(self, p: bytes) -> bytes:
        import lzma
        if self._dec is None:
            self._lzma_hdr += p
            if len(self._lzma_hdr) < 4:
                return b""
            psize = struct.unpack("<H", self._lzma_hdr[2:4])[0]
            if len(self._lzma_hdr) < 4 + psize:
                return b""
            props = self._lzma_hdr[4:4 + psize]
            filt = lzma._decode_filter_properties(lzma.FILTER_LZMA1, props)   # noqa: SLF001 - stdlib helper
            self._dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[filt])
            p, self._lzma_hdr = self._lzma_hdr[4 + psize:], b""
        try:
            return self._dec.decompress(p)
        except EOFError:
            return b""


# ================================================================================================ member access
class _Members:
    """Opens members of the backup ZIP: plain, ZipCrypto (zipfile) or WinZip AES (AesZipReader), trying the case
    passwords; remembers the one that worked."""

    def __init__(self, f, zf: zipfile.ZipFile, passwords: list[str]):
        self.f = f
        self.zf = zf
        self.passwords = [p for p in passwords if isinstance(p, str)]
        self.good: str | None = None
        self.stats = {"encrypted_members": 0, "zipcrypto": 0, "aes": 0, "decrypted": 0, "not_decrypted": 0,
                      "aes_auth_failed": 0}

    def _order(self):
        return ([self.good] if self.good is not None else []) + [p for p in self.passwords if p != self.good]

    def opener(self, zi: zipfile.ZipInfo):
        """-> (read callable or None, close callable, AesZipReader|None, why-not)."""
        if not zi.flag_bits & 1:
            r = self.zf.open(zi)
            return r.read, r.close, None, None
        if zi.compress_type == 99:
            for pw in self._order():
                fh = open(self.f.name, "rb") if hasattr(self.f, "name") and isinstance(self.f.name, str) \
                    else _SharedView(self.f)
                try:
                    rd = AesZipReader(fh, zi, pw)
                except WrongPassword:
                    fh.close()
                    continue
                except Exception:
                    fh.close()
                    raise
                self.good = pw
                return rd.read, fh.close, rd, None
            return None, None, None, ("none of the case passwords worked" if self.passwords else
                                      "password required (add it to the case password list)")
        for pw in self._order():
            try:
                r = self.zf.open(zi, pwd=pw.encode("utf-8"))
            except RuntimeError:
                continue
            self.good = pw
            return r.read, r.close, None, None
        return None, None, None, ("none of the case passwords worked" if self.passwords else
                                  "password required (add it to the case password list)")

    def head(self, zi: zipfile.ZipInfo, n: int = HEAD) -> bytes:
        rd, close, _a, _w = self.opener(zi)
        if rd is None:
            return b""
        try:
            out = b""
            while len(out) < n:
                b = rd(n - len(out))
                if not b:
                    break
                out += b
            return out
        except Exception:  # noqa: BLE001
            return b""
        finally:
            close()


class _SharedView:
    """Independent read position over an in-memory source (BytesIO) for the AES reader."""

    def __init__(self, f):
        f.seek(0)
        self._b = io.BytesIO(f.getvalue() if hasattr(f, "getvalue") else f.read())

    def seek(self, *a):
        return self._b.seek(*a)

    def read(self, n=-1):
        return self._b.read(n)

    def close(self):
        self._b.close()


# ================================================================================================ layout
def wrapper_prefix(names: list[str]) -> str:
    """'X/' when every member is under one top folder that is not a device-path folder or a backup domain."""
    tops = {n.split("/", 1)[0] for n in names if n}
    if len(tops) != 1 or not all("/" in n for n in names if n):
        return ""
    t = next(iter(tops))
    if t.lower() in _DEVICE_TOPS or IOS_DOMAIN.match(t):
        return ""
    return t + "/"


def fs_roots(rel_names: list[str]) -> list[str]:
    """Folders (relative to the wrapper, '' = top) that hold a device file-system root, most members first."""
    cnt: dict[str, int] = {}
    for n in rel_names:
        m = _FS_ROOT.match(n)
        if m:
            cnt[m.group(1) or ""] = cnt.get(m.group(1) or "", 0) + 1
    return [k for k, _v in sorted(cnt.items(), key=lambda kv: (-len(kv[0]), -kv[1]))]


def classify(names: list[str]) -> dict:
    """Layout of a backup from its member names (no content read)."""
    from .itunes_backup import backup_roots
    files = [n for n in names if n and not n.endswith("/")]
    wrap = wrapper_prefix(files)
    rel = [n[len(wrap):] for n in files]
    domains = sorted({r.split("/", 1)[0] for r in rel if "/" in r and IOS_DOMAIN.match(r.split("/", 1)[0])})
    return {"wrapper": wrap, "itunes_roots": backup_roots(files), "ios_domains": domains, "fs_roots": fs_roots(rel)}


def map_member(name: str, layout: dict) -> tuple[str, str, dict]:
    """ZIP member -> (child path, mapping rule, extra meta)."""
    wrap = layout["wrapper"]
    rel = name[len(wrap):] if wrap and name.startswith(wrap) else name
    top = rel.split("/", 1)[0]
    if "/" in rel and top in layout["ios_domains"]:
        return rel, "ios-domain", {"ios_domain": top, "ios_relative_path": rel.split("/", 1)[1]}
    for root in layout["fs_roots"]:
        if rel.startswith(root) and _FS_ROOT.match(rel[len(root):] if root else rel):
            return rel[len(root):], "device-fs", {}
        if root and rel.startswith(root):
            dev = rel[len(root):]
            if dev.split("/", 1)[0].lower() in _DEVICE_TOPS:
                return dev, "device-fs", {}
    return name, "zip-path", {}


# ================================================================================================ descriptors
def _text(b: bytes) -> str | None:
    if not b:
        return None
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if b.startswith(bom):
            return b[len(bom):].decode(enc, "replace")
    if b[1:2] == b"\x00" and b[3:4] == b"\x00":
        return b.decode("utf-16-le", "replace")
    if b"\x00" in b[:4096]:
        return None
    return b.decode("utf-8", "replace")


# normalised key -> device field (keys lower-cased with spaces / _ / - removed)
_DEV_KEYS = {
    "model": "model", "devicemodel": "model", "phonemodel": "model", "modelname": "model",
    "manufacturer": "make", "vendor": "make", "make": "make", "brand": "brand",
    "imei": "imei", "imei1": "imei", "imei2": "imei", "meid": "meid",
    "serial": "serial", "serialnumber": "serial", "sn": "serial",
    "os": "os", "ostype": "os", "platform": "os", "operatingsystem": "os",
    "osversion": "os_version", "version.os": "os_version", "firmware": "os_version", "productversion": "os_version",
    "devicename": "device_name", "name.device": "device_name",
    "phonenumber": "phone_numbers", "msisdn": "phone_numbers", "iccid": "iccid", "imsi": "imsi",
    "udid": "udid", "uniqueidentifier": "udid", "androidid": "android_id",
}
_EXT_KEYS = {
    "extractiontype": "extraction_type", "extractionmethod": "extraction_type", "acquisitiontype": "extraction_type",
    "acquisitionmethod": "extraction_type", "connectiontype": "connection_type",
    "extractiondate": "extraction_start", "extractionstart": "extraction_start", "starttime": "extraction_start",
    "acquisitiondate": "extraction_start", "datecreated": "extraction_start", "created": "extraction_start",
    "extractionend": "extraction_end", "endtime": "extraction_end",
    "softwareversion": "tool_version", "programversion": "tool_version", "productversion.tool": "tool_version",
    "extractorversion": "tool_version", "oxygenversion": "tool_version", "appversion": "tool_version",
    "examiner": "examiner", "investigator": "examiner", "casenumber": "case_number", "case": "case_number",
}


def _norm(k: str) -> str:
    return re.sub(r"[\s_\-]", "", str(k)).lower()


def _kv_pairs(text: str, raw: bytes, ext: str):
    """(key, value) pairs of a descriptor: plist / JSON / XML (elements + attributes) / INI or 'key: value' text."""
    if raw.startswith(b"bplist00") or (ext == ".plist" or b"<plist" in raw[:2048]):
        pl = mobile_detect.load_plist(raw)
        if isinstance(pl, dict):
            yield from _walk(pl)
            return
    t = text.lstrip()
    if t[:1] in "{[":
        try:
            yield from _walk(json.loads(t))
            return
        except ValueError:
            pass
    if t.startswith("<"):
        try:
            import xml.etree.ElementTree as ET
            root = ET.fromstring(t.encode("utf-8"))
            for el in root.iter():
                tag = el.tag.rsplit("}", 1)[-1]
                for ak, av in el.attrib.items():
                    yield ak.rsplit("}", 1)[-1], av
                # <Property name="Model" value="..."/> / <item key="Model">value</item>
                nm = el.attrib.get("name") or el.attrib.get("key") or el.attrib.get("Name")
                val = el.attrib.get("value") or el.attrib.get("Value") or (el.text or "").strip()
                if nm and val:
                    yield nm, val
                if (el.text or "").strip() and len(el) == 0:
                    yield tag, el.text.strip()
            return
        except Exception:  # noqa: BLE001 - not well-formed: fall through to line parsing
            pass
    for line in t.splitlines()[:2000]:
        m = re.match(r"^\s*([A-Za-z][\w .\-]{0,40}?)\s*[:=]\s*(.+?)\s*$", line)
        if m:
            yield m.group(1), m.group(2)


def _walk(o, depth=0):
    if depth > 6:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            if isinstance(v, (dict, list)):
                yield from _walk(v, depth + 1)
            elif v not in (None, ""):
                yield str(k), v
    elif isinstance(o, list):
        for v in o[:500]:
            yield from _walk(v, depth + 1)


_IMEI = re.compile(r"^\d{14,16}$")


def harvest(raw: bytes, member: str) -> tuple[dict, dict, bool]:
    """Device / extraction fields from one descriptor file -> (device, extraction, names Oxygen)."""
    text = _text(raw[:DESCRIPTOR_MAX])
    if text is None and not raw.startswith(b"bplist00"):
        return {}, {}, False
    ext = os.path.splitext(member)[1].lower()
    dev: dict = {}
    ex: dict = {}
    oxy = bool(text and _OXY_NAME.search(text))
    for k, v in _kv_pairs(text or "", raw, ext):
        nk = _norm(k)
        if isinstance(v, bytes):
            continue
        sv = v.isoformat() if hasattr(v, "isoformat") else str(v).strip()
        if not sv or len(sv) > 300:
            continue
        f = _DEV_KEYS.get(nk)
        if f:
            if f == "imei":
                if _IMEI.match(sv.replace(" ", "")):
                    dev.setdefault("imei", [])
                    if sv not in dev["imei"]:
                        dev["imei"].append(sv.replace(" ", ""))
            elif f in ("phone_numbers", "iccid", "imsi"):
                dev.setdefault(f, [])
                if sv not in dev[f]:
                    dev[f].append(sv)
            else:
                dev.setdefault(f, sv)
            continue
        f = _EXT_KEYS.get(nk)
        if f:
            ex.setdefault(f, sv)
        elif nk in ("version", "productversion") and oxy:
            ex.setdefault("tool_version", sv)
    return dev, ex, oxy


def _platform(dev: dict) -> str | None:
    s = " ".join(str(dev.get(k) or "") for k in ("os", "make", "model")).lower()
    if any(x in s for x in ("ios", "iphone", "ipad", "apple")):
        return "ios"
    if any(x in s for x in ("android", "samsung", "xiaomi", "redmi", "oppo", "vivo", "realme", "oneplus", "pixel",
                            "motorola", "huawei", "honor", "nokia", "lenovo", "google")):
        return "android"
    return None


def _is_descriptor(name: str, size: int, rule: str) -> bool:
    if rule != "zip-path" or size > DESCRIPTOR_MAX or size == 0:
        return False
    base = name.rsplit("/", 1)[-1].lower()
    ext = os.path.splitext(base)[1]
    if ext not in DESCRIPTOR_EXTS:
        return False
    return name.count("/") <= 2


# ================================================================================================ physical images
def physical_image(zi: zipfile.ZipInfo, head: bytes) -> dict | None:
    sig = image_signature(head) if head else None
    ext = os.path.splitext(zi.filename)[1].lower().lstrip(".")
    if sig is None and not (ext in IMAGE_EXTS and zi.file_size >= IMAGE_MIN):
        return None
    if sig == "android-boot":
        return None       # boot partition image: no user data file system; indexed as a file only
    note = ("physical image inside the Oxygen backup - add it as a disk image to examine its partitions and file "
            "systems (action 'add as disk image': POST /api/cases/{case}/oxygen/physical-images/{item}/extract, or "
            "export the file and use Add disk image)")
    if sig == "android-sparse":
        note += "; Android sparse image: convert with simg2img before adding (the disk engine reads raw images)"
    return {"signature": sig or f"none (.{ext}, {zi.file_size} bytes)", "size": zi.file_size,
            "zip_path": zi.filename, "action": "add_as_disk_image", "note": note}


# ================================================================================================ expander
def expand_oxygen(src: Source, sink: ChildSink, outer_name: str = ""):
    ext = os.path.splitext(outer_name or src.path or "")[1].lower().lstrip(".")
    summary: dict = {"format": FORMAT_VERSION, "label": EXT_LABEL.get(ext, "Oxygen Forensic backup"),
                     "note": UNVALIDATED_NOTE}
    sink.item_meta["oxygen"] = summary
    f = src.open()
    head = f.read(65536)
    f.seek(0)
    try:
        zf = zipfile.ZipFile(f)
    except zipfile.BadZipFile:
        f.close()
        _not_zip(head, sink, summary)
        return
    with f, zf:
        _expand_zip(f, zf, sink, summary)


def _not_zip(head: bytes, sink: ChildSink, summary: dict):
    ident = identify_blob(head)
    summary["form"] = "not a ZIP"
    summary["identified_as"] = ident
    if ident["kind"] == "encrypted":
        summary["encryption"] = "proprietary / unknown encryption: not attempted"
        sink.set_status("encrypted", f"Oxygen backup is not a ZIP and looks encrypted (entropy {ident['entropy']} "
                                     f"bits/byte): {ENCRYPTED_NOTE}")
    else:
        sink.set_status("unsupported", f"Oxygen backup is not a ZIP: {ident['label']}. This form is not read yet; "
                                       f"{ENCRYPTED_NOTE}")


def _expand_zip(f, zf: zipfile.ZipFile, sink: ChildSink, summary: dict):
    infos = [i for i in zf.infolist()]
    names = [i.filename for i in infos]
    layout = classify(names)
    summary.update({"form": "ZIP", "members": len(infos), "wrapper": layout["wrapper"] or None,
                    "layouts": [], "mapped": {"itunes-backup": 0, "ios-domain": 0, "device-fs": 0, "zip-path": 0},
                    "folders": 0, "physical_images": [], "databases_unclaimed": 0})
    if layout["itunes_roots"]:
        summary["layouts"].append("iTunes-style backup (Manifest.plist + Manifest.db)")
    if layout["ios_domains"]:
        summary["layouts"].append(f"iOS backup domains ({len(layout['ios_domains'])} domain folders) - ASSUMED "
                                  "mapping Domain/relativePath")
    if layout["fs_roots"]:
        summary["layouts"].append("device file system (re-rooted at "
                                  + ", ".join(repr(r or "/") for r in layout["fs_roots"][:4]) + ")")
    mem = _Members(f, zf, list(sink.passwords))
    files = [i for i in infos if not i.is_dir()]
    summary["folders"] = len(infos) - len(files)
    enc = [i for i in files if i.flag_bits & 1]
    mem.stats["encrypted_members"] = len(enc)
    mem.stats["aes"] = sum(1 for i in enc if i.compress_type == 99)
    mem.stats["zipcrypto"] = len(enc) - mem.stats["aes"]
    summary["encryption"] = mem.stats
    if enc:
        probe = enc[0]
        rd, close, _a, why = mem.opener(probe)
        if rd is None:
            summary["encryption_status"] = f"standard ZIP encryption: {why}"
            if len(enc) == len(files):
                sink.set_status("encrypted", f"password-protected Oxygen backup (standard ZIP encryption): {why}. "
                                             f"Add the password to the case password list, or {ENCRYPTED_NOTE}")
        else:
            close()
            summary["encryption_status"] = "standard ZIP encryption: decrypted with a case password"
            summary["password_index"] = mem.passwords.index(mem.good) if mem.good in mem.passwords else None
    used: set = set()
    descriptors: list[tuple[str, bytes]] = []
    itunes_summaries: list = []
    try:
        if layout["itunes_roots"] and not enc:
            from . import itunes_backup as IT
            for r in layout["itunes_roots"]:
                n0 = len(sink.children)
                s = IT._process(IT._ZipStore(zf, r), sink, "", used, f" (inside Oxygen backup: {r or 'root'})")
                itunes_summaries.append(s)
                summary["mapped"]["itunes-backup"] += len(sink.children) - n0
                for ch in sink.children[n0:]:
                    ch.setdefault("meta", {})
                    if isinstance(ch["meta"], dict):
                        ch["meta"]["oxygen_mapping"] = "itunes-backup"
        for zi in files:
            if zi.filename in used:
                continue
            _member(zi, mem, sink, layout, summary, descriptors)
    except LimitReached:
        _finish(sink, summary, descriptors, itunes_summaries, zf, mem, layout)
        raise
    _finish(sink, summary, descriptors, itunes_summaries, zf, mem, layout)


def _member(zi, mem: _Members, sink: ChildSink, layout: dict, summary: dict, descriptors: list):
    path, rule, extra = map_member(zi.filename, layout)
    mtime = _dt_to_epoch(zi.date_time)
    rd, close, aes, why = mem.opener(zi)
    if rd is None:
        mem.stats["not_decrypted"] += 1
        sink.add_placeholder(path, "encrypted", f"encrypted ZIP member: {why}", size=zi.file_size, mtime=mtime)
        return
    if zi.flag_bits & 1:
        mem.stats["decrypted"] += 1
    head = b""
    n_before = len(sink.children)
    try:
        # a small look-ahead (signature of physical images / databases) without a second read of the member
        head = _read_exact(rd, HEAD)
        first = [head]

        def reader(n, _first=first):
            if _first:
                return _first.pop()
            return rd(n)
        sink.add_stream(path, reader, mtime=mtime, comp_size=zi.compress_size, declared=zi.file_size)
    finally:
        close()
    summary["mapped"][rule] += 1
    if len(sink.children) <= n_before:
        return
    ch = sink.children[-1]
    meta = {"oxygen_zip_path": zi.filename, "oxygen_mapping": rule, **extra}
    if aes is not None:
        meta["zip_encryption"] = f"WinZip AES (AE-{aes.ae_version})"
        if aes.auth_ok is False:
            mem.stats["aes_auth_failed"] += 1
            meta["integrity_warning"] = "WinZip AES authentication code did NOT match: content may be altered"
    elif zi.flag_bits & 1:
        meta["zip_encryption"] = "ZipCrypto"
    img = physical_image(zi, head)
    if img is not None:
        meta["oxygen_physical_image"] = img
        if len(summary["physical_images"]) < SAMPLE:
            summary["physical_images"].append({"path": path, **img})
    elif head.startswith(b"SQLite format 3\x00") and rule == "zip-path":
        summary["databases_unclaimed"] += 1
        meta["oxygen_note"] = ("SQLite database outside the device file system (possibly Oxygen's own parsed-data "
                               "database): left to App Finder for candidate records")
    if ch.get("status") is None:
        ch["meta"] = meta
    if _is_descriptor(zi.filename, zi.file_size, rule) and ch.get("status") is None:
        b = mobile_detect.child_bytes(ch, DESCRIPTOR_MAX)
        if b:
            descriptors.append((zi.filename, b))


def _read_exact(rd, n: int) -> bytes:
    out = b""
    while len(out) < n:
        b = rd(n - len(out))
        if not b:
            break
        out += b
    return out


def _finish(sink, summary, descriptors, itunes_summaries, zf, mem, layout):
    try:
        _record_device(sink, summary, descriptors, itunes_summaries, zf, mem, layout)
    except Exception as e:  # noqa: BLE001 - the device record must never break the expansion
        summary["device_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    if not summary.get("physical_images"):
        summary.pop("physical_images", None)


def _record_device(sink, summary, descriptors, itunes_summaries, zf, mem, layout):
    info: dict = {}
    ext: dict = {"tool": "Oxygen Forensic", "container_format": summary.get("label")}
    sources: dict = {}
    for s in itunes_summaries:
        if s.get("device"):
            info.update(s["device"])
            for k, v in (s.get("backup") or {}).items():
                if k not in ("tool", "extraction_type"):
                    ext.setdefault(k, v)
            ext["extraction_type"] = "Logical (iTunes-style backup inside Oxygen backup)"
            sources["device"] = "iTunes Info.plist / Manifest.plist"
            break
    kids = sink.children
    if sink.status == "limit":
        names = [i.filename for i in zf.infolist() if not i.is_dir()]
        kids = kids + mobile_detect.pseudo_children(names, lambda n: mem.head(zf.getinfo(n), mobile_detect.MAX_READ),
                                                    lambda n: map_member(n, layout)[0])
    det = mobile_detect.detect(kids) or {}
    for k, v in det.items():
        info.setdefault(k, v)
    if not descriptors and sink.status == "limit":   # descriptors not reached before the limit
        for zi in zf.infolist():
            if not zi.is_dir() and _is_descriptor(zi.filename, zi.file_size, map_member(zi.filename, layout)[1]):
                b = mem.head(zi, DESCRIPTOR_MAX)
                if b:
                    descriptors.append((zi.filename, b))
            if len(descriptors) >= 20:
                break
    oxy_named = False
    for name, raw in sorted(descriptors, key=lambda x: x[0])[:50]:
        dev, ex, oxy = harvest(raw, name)
        oxy_named = oxy_named or oxy
        for k, v in dev.items():
            if k not in info:
                info[k] = v
                sources[k] = name
        for k, v in ex.items():
            if k not in ext or k == "tool_version" and ext.get(k) in (None, ""):
                ext[k] = v
                sources[k] = name
    if info.get("platform") is None:
        p = _platform(info) or ("ios" if layout["ios_domains"] or layout["itunes_roots"] else None)
        if p:
            info["platform"] = p
    if "extraction_type" not in ext:
        if summary.get("physical_images"):
            ext["extraction_type"] = "Physical (image inside Oxygen backup)"
        elif layout["ios_domains"]:
            ext["extraction_type"] = "Logical / backup (iOS domains inside Oxygen backup)"
        elif layout["fs_roots"]:
            ext["extraction_type"] = "File system (inside Oxygen backup)"
    ext["oxygen_layout_note"] = UNVALIDATED_NOTE
    if sources:
        summary["descriptor_sources"] = sources
    summary["names_oxygen"] = oxy_named
    info.setdefault("extraction_source", summary.get("label") or "Oxygen Forensic backup")
    mobile_detect.record(sink, info, "oxygen_backup", f"oxygen:{info.get('platform') or 'unknown'}:device",
                         extraction=ext)


# ================================================================================================ probe
def probe(path: str, passwords: list | None = None) -> dict:
    """Quick look for the evidence wizard (analyser/ingest/file_evidence.py): layout, encryption, device fields from
    descriptors. Reads names + small descriptor files only."""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    out: dict = {"label": EXT_LABEL.get(ext, "Oxygen Forensic backup"), "note": UNVALIDATED_NOTE}
    with open(path, "rb") as f:
        head = f.read(65536)
        f.seek(0)
        try:
            zf = zipfile.ZipFile(f)
        except zipfile.BadZipFile:
            ident = identify_blob(head)
            msg = (f"Not a ZIP: {ident['label']}. Proprietary encryption is not attempted: {ENCRYPTED_NOTE}."
                   if ident["encrypted_guess"] else f"Not a ZIP: {ident['label']}. This form is not read yet: "
                   f"{ENCRYPTED_NOTE}.")
            out.update({"encrypted": ident["encrypted_guess"], "password_needed": False, "message": msg,
                        "identified_as": ident})
            return out
        with zf:
            infos = zf.infolist()
            names = [i.filename for i in infos]
            layout = classify(names)
            files = [i for i in infos if not i.is_dir()]
            out["members"] = len(files)
            enc = [i for i in files if i.flag_bits & 1]
            mem = _Members(f, zf, list(passwords or []))
            if enc:
                out["encrypted"] = True
                rd, close, _a, _w = mem.opener(enc[0])
                out["password_needed"] = rd is None
                out["password_ok"] = rd is not None if passwords else None
                if rd is not None:
                    close()
            dev: dict = {}
            ex: dict = {}
            for zi in files:
                rule = map_member(zi.filename, layout)[1]
                if _is_descriptor(zi.filename, zi.file_size, rule):
                    b = mem.head(zi, DESCRIPTOR_MAX)
                    d, e, _o = harvest(b, zi.filename)
                    for k, v in d.items():
                        dev.setdefault(k, v)
                    for k, v in e.items():
                        ex.setdefault(k, v)
            p = _platform(dev) or ("ios" if layout["ios_domains"] or layout["itunes_roots"] else None)
            if p is None and layout["fs_roots"]:
                p = "android" if any(re.search(r"(^|/)data/(data|user)/", n) for n in names[:50000]) else "ios"
            if p:
                dev.setdefault("platform", p)
                out["platform"] = p
            out["device"] = dev
            out["extraction"] = ex
            imgs = [i.filename for i in files if os.path.splitext(i.filename)[1].lower().lstrip(".") in IMAGE_EXTS
                    and i.file_size >= IMAGE_MIN]
            parts = []
            if layout["itunes_roots"]:
                parts.append("iTunes-style backup")
            if layout["ios_domains"]:
                parts.append("iOS backup domains")
            if layout["fs_roots"]:
                parts.append("device file system")
            if imgs:
                parts.append(f"{len(imgs)} physical image file(s)")
            out["layout"] = parts
            if out.get("password_needed"):
                out["message"] = ("Password-protected (standard ZIP encryption): add the password to the case "
                                  f"password list, or {ENCRYPTED_NOTE}.")
            else:
                out["message"] = ("Contents: " + (", ".join(parts) if parts else "no recognised layout (kept as ZIP "
                                  "paths)") + ". " + UNVALIDATED_NOTE)
    return out


__all__ = ["expand_oxygen", "probe", "oxygen_zip_kind", "identify_blob", "image_signature", "classify",
           "map_member", "harvest", "AesZipReader", "OXYGEN_EXTS", "ENCRYPTED_NOTE"]
